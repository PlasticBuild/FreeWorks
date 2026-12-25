# SPDX-License-Identifier: LGPL-2.1-or-later
"""A lost pick is never read as another face or edge that has its number now.

When the sketch of a boss is drawn anew, or a pattern copy goes, FreeCAD marks the picks that were on it: "?Face6".
Its own features then stop with an error. FreeWorks' features read such a pick by its number, which is right after a
reorder: the face is still the 6th one, only its name changed. But when the edit gave the part one face more, the 6th
face is another one: a Dome went from the top of a boss to its bottom, without a message.

So the number counts only while the element that has it is where the picked one was (picksgeo remembers that at every
good rebuild; for a pick that is lost it is saved with the feature). Otherwise the feature fails and the pick has to be
made again, as in SOLIDWORKS. A pick nothing is known of (lost in a file of an older version) is read as before.
"""

import json

import FreeCAD as App

_PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
SWITCH = "LostPicksStop"        # off: always by its number, as before
PLACES = "FwPickPlaces"         # on a feature saved with a lost pick: where its picks were
_known = set()                  # documents whose picks were remembered before their first rebuild
_from_file = set()              # (document, feature) with a pick that was lost in the file, nobody knows where it was


def on():
    return App.ParamGet(_PARAMS).GetBool(SWITCH, True)


def check(obj, field, source, name):
    """Raise when name, the number of a lost pick on source in obj's box field, is another element now."""
    if not on():
        return
    before_rebuild(obj.Document)
    if is_another(obj, field, source, name):
        raise ValueError("The %s picked for %s is missing. Edit the feature and pick it again."
                         % ("edge" if name.startswith("Edge") else "face", obj.Label))


def is_another(obj, field, source, name):
    """True when source's element name is not where the one picked was, the last time obj was built."""
    from . import picksgeo
    kept = picksgeo._links_good.get(_key(obj), {}).get(field, ())
    was = [item for item in kept if item[0] == source.Name and item[1] == name]
    try:
        shape = source.Shape
        return bool(was) and not any(_there(shape.getElement(name), item[2]) or _is_it(shape, name, item) for item in was)
    except Exception:
        return bool(was)        # there is no element with that number any more


def _is_it(shape, name, item):
    """The element's history says that it is the one picked, moved by a change of size (and no other piece of it is there)."""
    from . import lostrefs
    history = item[4] if len(item) > 4 else None
    if not history or lostrefs.same(history, shape, name) is not True:
        return False
    kind = name.rstrip("0123456789")
    count = len(shape.Faces if kind == "Face" else shape.Edges)
    return sum(lostrefs.same(history, shape, "%s%d" % (kind, i + 1)) is True for i in range(count)) == 1


def lost_in_file(obj):
    """obj was opened with a lost pick, saved by a version that said nothing about it."""
    before_rebuild(obj.Document)        # (a curve is worked out once as its file opens, before any rebuild)
    return _key(obj) in _from_file


def _key(obj):
    return obj.Document.Name, obj.Name


def _there(element, sig):
    """element holds the middle of the remembered one, and runs or looks the same way there."""
    import Part
    kind, point, direction, _size = sig
    if element.ShapeType != kind or element.distToShape(Part.Vertex(point))[0] > max(element.BoundBox.DiagonalLength, 1.0) * 1e-5:
        return False
    if kind == "Edge":
        way = element.tangentAt(element.Curve.parameter(point))
        return abs(way.dot(direction)) > 0.999
    return element.normalAt(*element.Surface.parameter(point)).dot(direction) > 0.999


def _has_lost(obj):
    from . import picksgeo
    return any("?" in sub for prop, _kind in picksgeo._link_props(obj) for _o, sub in picksgeo._pairs(getattr(obj, prop)))


def before_rebuild(doc):
    """The first rebuild since the file was opened: its picks are still those of the shapes in it."""
    if doc.Name in _known:
        for key in [k for k in _from_file if k[0] == doc.Name]:
            obj = doc.getObject(key[1])
            if obj is None or not _has_lost(obj):
                _from_file.discard(key)     # picked again: from now on a lost pick is told
        return
    _known.add(doc.Name)
    from . import picksgeo
    whole = []
    for obj in doc.Objects:
        if _key(obj) in picksgeo._links_good:
            continue
        rows = list(getattr(obj, PLACES, []) or [])
        if rows:
            picksgeo._links_good[_key(obj)] = {row[0]: [_read(item) for item in row[1]] for row in map(json.loads, rows)}
        elif _has_lost(obj):
            _from_file.add(_key(obj))
        else:
            whole.append(obj)
    picksgeo.remember_links(whole)


def saving(doc):
    """Keep with each feature that has a lost pick where its picks were, for when the file is opened again."""
    from . import picksgeo
    for obj in doc.Objects:
        kept = picksgeo._links_good.get(_key(obj))
        if PLACES not in obj.PropertiesList and not kept:
            continue
        rows = []
        if kept and _has_lost(obj) and not lost_in_file(obj):
            rows = [json.dumps([prop, [_written(item) for item in items]]) for prop, items in sorted(kept.items())]
        if PLACES not in obj.PropertiesList:
            if not rows:
                continue
            obj.addProperty("App::PropertyStringList", PLACES, "Base",
                            "Where the picks of this feature were, to know a missing one from another (FreeWorks)", 24, False, True)
        if list(getattr(obj, PLACES)) != rows:
            setattr(obj, PLACES, rows)


def _written(item):
    name, sub, (kind, point, direction, size), rel, history = item
    return [name, sub, [kind, list(point), list(direction), size], list(rel), history]


def _read(item):
    name, sub, (kind, point, direction, size), rel, history = item
    return name, sub, (kind, App.Vector(*point), App.Vector(*direction), size), tuple(rel), history


def forget(name):
    """The document called name was closed."""
    _known.discard(name)
    for key in [k for k in _from_file if k[0] == name]:
        _from_file.discard(key)
