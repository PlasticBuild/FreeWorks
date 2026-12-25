# SPDX-License-Identifier: LGPL-2.1-or-later
"""Link dimensions: Distance or Angle mates that share one value. The Mate page's multiple mate mode links what it
makes (Create multi-mate folder > Link dimensions), a mate's menu has Link Values and Unlink Value. A change to one of
them, on whatever way it comes (the page, a configuration, the mate controller, the property list), goes to the others.

Kept on the mate: LINK_PROP "kind|name|number" (the same on all of them) and AT_PROP, the value they last shared: the
one that differs from it is the one that was changed. The number keeps two sets of one name apart when a subassembly
is dissolved into an assembly that has a set of that name."""
import uuid

import FreeCAD as App

from . import asmcore as ac

LINK_PROP = "FwLinkedValue"
AT_PROP = "FwLinkedAt"
FLIP_PROP = "FwLinkedFlip"      # the side the mate was on before the value they share went to 0
KINDS = ("Distance", "Angle")
TOL = 1e-7

_busy = [False]     # the linked mates are being put to their value one after the other


def value(joint):
    """The number they share: a Distance without its side (Flip dimension stays each mate's own)."""
    if ac.mate_type(joint) == "Distance":
        return abs(ac.distance_value(joint))
    v = getattr(joint, "Angle", 0.0)
    return float(getattr(v, "Value", v))


def _own_way(joint, v):
    """v as asmcore.set_value takes it for this mate."""
    if ac.mate_type(joint) == "Distance" and _flipped(joint):
        return -v
    return v


def _flipped(joint):
    return ac.distance_value(joint) < 0 if value(joint) > TOL else getattr(joint, FLIP_PROP, False)


def _note(joint, v):
    """v is the value it shares now. Its side is kept with it: at 0 the mate has none."""
    if FLIP_PROP not in joint.PropertiesList:
        joint.addProperty("App::PropertyBool", FLIP_PROP, "FreeCAD", "Its Flip dimension while the value is 0")
        joint.setPropertyStatus(FLIP_PROP, "Hidden")
    if ac.mate_type(joint) == "Distance":
        setattr(joint, FLIP_PROP, bool(_flipped(joint)))
    setattr(joint, AT_PROP, v)


def tag(joint):
    """What links the mate to others, "" when nothing does (a mate that became another kind since is not linked)."""
    text = getattr(joint, LINK_PROP, "") if joint is not None else ""
    return text if text and text.split("|")[0] == ac.mate_type(joint) else ""


def name_of(joint):
    text = tag(joint)
    return text.split("|")[1] if text else ""


def linked(asm, joint):
    """The mates that share joint's value, joint among them; [] when it is not linked."""
    text = tag(joint)
    return [j for j in ac.mates(asm) if tag(j) == text] if text else []


def names(asm, kind):
    """{name: tag} of the assembly's linked values of a kind."""
    out = {}
    for j in ac.mates(asm):
        text = tag(j)
        if text and text.split("|")[0] == kind:
            out.setdefault(text.split("|")[1], text)
    return out


def give(joint, text):
    """Puts the mate on a linked value ("" takes it off); its own value stays."""
    if joint is None or not text and not getattr(joint, LINK_PROP, ""):
        return
    if LINK_PROP not in joint.PropertiesList:
        joint.addProperty("App::PropertyString", LINK_PROP, "FreeCAD", "The value this mate shares with others")
        joint.setPropertyStatus(LINK_PROP, "Hidden")
        joint.addProperty("App::PropertyFloat", AT_PROP, "FreeCAD", "The value they shared last")
        joint.setPropertyStatus(AT_PROP, "Hidden")
    setattr(joint, LINK_PROP, text)
    if text:
        _note(joint, value(joint))


def same(joint, made):
    """A mate made again in place of joint shares the same value. Returns it."""
    if made is not None:
        give(made, tag(joint))
    return made


def link(asm, joints, name):
    """Links the mates under a name. A new name takes the first mate's value, a name in use gives them its value."""
    joints = [j for j in joints if ac.mate_type(j) in KINDS]
    if not joints:
        return
    kind = ac.mate_type(joints[0])
    if any(ac.mate_type(j) != kind for j in joints) or name in names(asm, KINDS[1 - KINDS.index(kind)]):
        raise ValueError("Lengths and angles cannot share the linked value %s." % name)
    text = names(asm, kind).get(name)
    lead = next((j for j in ac.mates(asm) if tag(j) == text and j not in joints), None) if text else None
    text = text or "%s|%s|%s" % (kind, name, uuid.uuid4().hex[:8])
    for j in joints:
        give(j, text)
    share(asm, lead or joints[0])


def unlink(joints):
    """Each mate keeps its value and goes its own way."""
    for j in joints:
        give(j, "")


def _together(asm, a, b):
    """Both between the same two components: neither value can change without the other."""
    return {r[0] for r in (a.Reference1, a.Reference2)} == {r[0] for r in (b.Reference1, b.Reference2)}


def _set(joint, v):
    with ac._no_creation_solve():
        ac.set_value(joint, ac.mate_type(joint), _own_way(joint, v))


def waits(joint):
    return not _busy[0] and bool(tag(joint))


def change(asm, joint, kind, wanted, run):
    """asmcore.change_mate on a linked mate: run() changes it, then the others are put to its value. The ones between
    the same two components get the value first: none of them can change alone."""
    if kind == ac.mate_type(joint):
        v = abs(float(wanted or 0.0)) if kind == "Distance" else float(wanted or 0.0)
        for j in linked(asm, joint):
            if j != joint and abs(value(j) - v) > TOL and _together(asm, j, joint):
                _set(j, v)
    _busy[0] = True
    try:
        ok = run()
    finally:
        _busy[0] = False
    share(asm, joint)
    return ok if ac.mate_type(joint) not in KINDS else not ac.mate_error(joint)


def share(asm, lead):
    """The others take lead's value, each put onto it as if it was typed for it."""
    group = linked(asm, lead)
    if _busy[0] or not group:
        return
    v = value(lead)
    _busy[0] = True
    try:
        for j in group:
            if j != lead and (abs(value(j) - v) > TOL or
                              not getattr(j, "Suppressed", False) and (ac.mate_error(j) or not ac.satisfied(j))):
                if getattr(j, "Suppressed", False) and not ac.mate_error(j):
                    _set(j, v)          # a suppressed mate stays suppressed, with the new value
                else:
                    ac.change_mate(asm, j, ac.mate_type(j), _own_way(j, v), editing=True)
        left = len(group) + 1
        stuck = [j for j in group if ac.mate_error(j)]
        while stuck and len(stuck) < left:      # other mates tie them together: one can go once another has gone
            left = len(stuck)
            for j in stuck:
                ac.change_mate(asm, j, ac.mate_type(j), _own_way(j, v), editing=True)
            stuck = [j for j in stuck if ac.mate_error(j)]
        for j in group:
            _note(j, v)
    finally:
        _busy[0] = False


def stuck_message(asm, joint):
    """For the Mate page: the linked mates that have the new value but cannot hold it, for the mates they have."""
    if joint is None:
        return ""
    stuck = [j.Label for j in linked(asm, joint) if j != joint and ac.mate_error(j)]
    if not stuck:
        return ""
    return "%s shares this value but cannot hold it with the other mates." % stuck[0] if len(stuck) == 1 else \
        "%s share this value but cannot hold it with the other mates." % ", ".join(stuck)


def follow(asm):
    """Before a solve: a linked mate whose value was changed some other way gives it to the others."""
    if _busy[0]:
        return
    sets = {}
    for j in ac.mates(asm):
        text = tag(j)
        if text:
            sets.setdefault(text, []).append(j)
    for group in sets.values():
        lead = next((j for j in group if abs(value(j) - getattr(j, AT_PROP)) > TOL), None)
        if lead is None:
            continue
        v = value(lead)
        for j in group:
            if j != lead and abs(value(j) - v) > TOL:
                _set(j, v)
            _note(j, v)


def edited(asm, joint):
    """OK on an edited mate: another kind now is no longer linked, other picks gave it its value anew."""
    if getattr(joint, LINK_PROP, "") and not tag(joint):
        give(joint, "")
    elif tag(joint):
        share(asm, joint)


def _transaction(doc, title, run):
    from PySide import QtWidgets
    import FreeCADGui as Gui
    from . import asmmenu
    doc.openTransaction(title)
    try:
        run()
        doc.recompute()
        doc.commitTransaction()
    except ValueError as error:
        doc.abortTransaction()
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), title, str(error))
    asmmenu._refresh()


def link_dialog(joints):
    """Link Values on a mate: the Shared Values box, as on a sketch dimension."""
    from PySide import QtWidgets
    import FreeCADGui as Gui
    asm = ac.assembly_of(joints[0].Document)
    have = sorted(names(asm, ac.mate_type(joints[0])))
    now = name_of(joints[0])
    name, ok = QtWidgets.QInputDialog.getItem(Gui.getMainWindow(), "Shared Values", "Name:", have or [""],
                                              have.index(now) if now in have else 0, True)
    name = (name or "").replace("|", "").strip()
    if ok and name:
        _transaction(asm.Document, "Link Values", lambda: link(asm, joints, name))


def unlink_command(joints):
    _transaction(joints[0].Document, "Unlink Value", lambda: unlink(joints))
