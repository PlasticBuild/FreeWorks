# SPDX-License-Identifier: LGPL-2.1-or-later
"""One rule for every place FreeCAD loses a pick and FreeWorks looks for it again (candidate 1096).

SolidWorks: when the face or edge a feature, sketch, plane, mate or drawing dimension points at is
deleted, the item shows an error (missing reference, dangling) and waits for the user to pick again.
It never moves to a look-alike face nearby. It does keep the pick when the same face only moved or
changed size (a pocket made deeper, a hole made bigger).

FreeCAD's element names tell those two cases apart. Each face and edge of a PartDesign shape carries
a mapped name with its history, for example

    Face5;:H-7c9,F;:H7c9,F;:H7ca,F       (pocket A's floor: born from face 5 of feature 0x7c9)
    #10:2;:M;CUT;:H-ae4:7,F              (the 2nd circle of a sketch, cut by feature 0xae4)

The BIRTH of an element is the part before the first history step (its own element in the feature
that made it: "Face5", "#10:2") and the feature tag of that first step (0x7c9). A face that only
moved or changed size keeps its birth; another pocket's floor, or another circle of the same sketch,
has another one. So:

- same birth            -> the same element: re-binding is fine (resize, move, suppress and back,
                           reorder, a renumbered base);
- another birth         -> a different element: REFUSE, leave the pick lost so the feature errors;
- no history either side -> not known: only an exact geometric match may re-bind (the caller says
                           whether its match is exact); a nearest-look-alike guess is refused.

Refusals are counted in `refused` (for the checks) and written to the Report view as a warning once
per pick, so they are not only in the log.
"""

import re

import FreeCAD as App

_TAG = re.compile(r";:H-?([0-9a-fA-F]+)(?::[0-9a-fA-F]+)?")
_COPY = re.compile(r";(_\d+|D\d+)(?=[;:,]|$)")

_gone_at = {}       # (F12) birth -> {document: [(middle, tolerance)]}: that element went (a pattern copy after a count change,
                    #  a split piece); an element with its birth elsewhere is not it. Set by persistrefs.
refused = []        # (where, owner label, property, old sub, candidate sub, why): the last 200, for the checks
_told = set()


def _short(sub):
    sub = sub or ""
    if "." in sub and (";" in sub or sub.startswith("?")):
        sub = sub.rsplit(".", 1)[-1]
    return sub.lstrip("?")


def mapped(shape, sub):
    """The mapped (history) name of shape's sub-element, or None when the shape has no history for it."""
    try:
        name = shape.getElementMappedName(_short(sub))
    except Exception:
        return None
    if isinstance(name, (tuple, list)):
        name = name[0] if name else None
    if not name or not isinstance(name, str) or ";:" not in name:
        return None
    return name


def _top_tag(name):
    """(1098) The first feature tag outside brackets. A face or edge made from another one ("Face1;:G2(Face6
    ;:H83f:4,F);CUT;:H-840:1d,E", a hole's rim generated from the plate's top face) carries the source's tag
    inside the brackets: every hole's rim on that face had the plate's tag, so all looked "the same"."""
    depth, i = 0, 0
    while i < len(name):
        c = name[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(depth - 1, 0)
        elif depth == 0 and name.startswith(";:H", i):
            m = _TAG.match(name, i)
            if m is not None:
                return m
        i += 1
    return _TAG.search(name)


def birth(name):
    """What tells an element from its siblings, from a mapped name, or None: the part of the name up to
    and with the first history step that names a feature (own element, split/modify marker such as
    ";:M2", the feature tag and its index ":7"), the feature tag, and any copy markers ("_2" of a
    pattern copy, "D1" of a duplicate) further on. Two pieces of one split edge, or one hole's rim
    and its pattern copy, have different births."""
    if not name or ";:" not in name:
        return None
    m = _top_tag(name)
    if m is None or not name.split(";:", 1)[0]:
        return None
    return (name[:m.end()], int(m.group(1), 16), tuple(_COPY.findall(name)))


def same(old_name, shape, sub):
    """True: shape's sub is the element old_name was. False: it is another element. None: not known
    (no history on one side)."""
    a = birth(old_name)
    b = birth(mapped(shape, sub))
    if a is None or b is None:
        return None
    if a == b and a in _gone_at and not _at(shape, sub, [p for ps in _gone_at[a].values() for p in ps]):
        return False        # FreeCAD gave the gone element's name to another one (pattern copy renumbered)
    return a == b


def _at(shape, sub, places):
    try:
        el = shape.getElement(_short(sub))
        p, q = el.ParameterRange
        m = el.valueAt((p + q) / 2.0)
    except Exception:
        return False
    return any((m - mid).Length <= tol for mid, tol in places)


def gone_at(old_name, middle, tol, doc=""):
    """(F12) old_name's element went; FreeCAD may now give its name to another element. Only the element
    at middle (where it was) is it until cleared (back, or forget_doc when doc closes)."""
    b = birth(old_name)
    if b is not None:
        _gone_at.setdefault(b, {})[doc] = [(middle, tol)]


def back(old_name, doc=""):
    b = birth(old_name)
    if b is not None and b in _gone_at:
        _gone_at[b].pop(doc, None)
        if not _gone_at[b]:
            del _gone_at[b]


def forget_doc(doc):
    """(F12 r2) doc closed: its gone elements say nothing about a later document with the same name."""
    for b in list(_gone_at):
        _gone_at[b].pop(doc, None)
        if not _gone_at[b]:
            del _gone_at[b]


def allow(old_name, shape, sub, exact=False, where="", owner="", prop="", old_sub=""):
    """May a lost or moved pick (remembered as old_name) be bound to shape's sub? exact: the caller's
    geometric match is exact (the remembered point lies on sub and it runs the same way), not a
    nearest look-alike. Logs and records each refusal."""
    verdict = same(old_name, shape, sub)
    if verdict is True:
        return True
    if verdict is None and exact:
        return True
    why = "another element (history differs)" if verdict is False else "no history to prove it is the same element"
    refuse(where, owner, prop, old_sub, sub, why)
    return False


def refuse(where, owner, prop, old_sub, candidate, why):
    refused.append((where, owner, prop, old_sub, candidate, why))
    del refused[:-200]
    key = (where, owner, prop, old_sub)
    if key in _told:
        return
    _told.add(key)
    try:
        App.Console.PrintWarning(
            "FreeCAD: %s %s lost its reference %s; not moved to %s (%s). Select the reference again.\n"
            % (owner, prop, _short(old_sub) or "?", candidate, why))
    except Exception:
        pass


def forget(owner_label=None):
    """A new pick by the user: its refusals may be told again."""
    if owner_label is None:
        _told.clear()
        return
    for k in [k for k in _told if k[1] == owner_label]:
        _told.discard(k)
