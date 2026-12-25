# SPDX-License-Identifier: LGPL-2.1-or-later
"""Misaligned Concentric mates: which of the two takes the offset, as in SolidWorks.

Two parts with two holes each, a little further apart in one than in the other: both pairs cannot be
concentric. SolidWorks links the second Concentric to the first and offers

- Align this mate: this one is exact, the linked one takes the offset,
- Align linked mate: the other way round,
- Symmetric: each takes half,

with the Maximum deviation from Document Properties > Mates, or the mate's own.

The offset is worked out from the two parts alone: the distance between the two axes on one part less that on
the other. It goes into the mates' own frames (Offset1 / Offset2), so both stay in FreeCAD's solve and keep the
part from turning. sync() works it out again before every solve, so a hole that moves is followed.
"""

import FreeCAD as App

from . import asmcore as ac

V = App.Vector

LINKED_PROP = "FwMisalignLinked"        # on the second mate: the name of the first
ALIGN_PROP = "FwMisalignAlign"          # on the second mate: one of ALIGN, seen from it
MAXIMUM_PROP = "FwMisalignMaximum"      # on the second mate: its own Maximum deviation (mm); 0: the document's
SHIFT_PROP = "FwMisalignShift"          # on both: how far its frame is moved off its axis (mm)

THIS, LINKED, SYMMETRIC = ALIGN = ("Align this mate", "Align linked mate", "Symmetric")
SHARE = {THIS: 0.0, LINKED: 1.0, SYMMETRIC: 0.5}        # the second mate's part of the offset
OTHER = {THIS: LINKED, LINKED: THIS, SYMMETRIC: SYMMETRIC}

PAGE, DEFAULT_ROW, MAXIMUM_ROW = "Mates", "Default misalignment", "Maximum deviation"
DEFAULTS = {"Align first concentric mate": LINKED, "Align second concentric mate": THIS, "Symmetric": SYMMETRIC}


def document_maximum(doc):
    from . import optionspages
    return float(optionspages.doc_value(doc, PAGE, MAXIMUM_ROW, 12.7))


def document_align(doc):
    from . import optionspages
    return DEFAULTS.get(optionspages.doc_value(doc, PAGE, DEFAULT_ROW, "Align first concentric mate"), LINKED)


def _set(joint, prop, kind, value, tip):
    if prop not in joint.PropertiesList:
        joint.addProperty(kind, prop, "FreeCAD", tip)
        joint.setPropertyStatus(prop, "Hidden")
    if getattr(joint, prop) != value:
        setattr(joint, prop, value)


def linked(joint):
    """The mate a second, misaligned Concentric is linked to; None for any other mate."""
    name = getattr(joint, LINKED_PROP, "")
    return joint.Document.getObject(name) if name else None


def second(asm, joint):
    """The misaligned mate linked to this one, if any."""
    return next((j for j in ac.mates(asm) if getattr(j, LINKED_PROP, "") == joint.Name), None)


def pair(asm, joint):
    """(second mate, first mate) of the pair this mate is in; (None, None)."""
    if joint is None:
        return None, None
    if linked(joint) is not None:
        return joint, linked(joint)
    two = second(asm, joint)
    return (two, joint) if two is not None else (None, None)


def align(asm, joint):
    """The pair's choice, seen from this mate; None outside a pair."""
    two, _one = pair(asm, joint)
    if two is None:
        return None
    how = getattr(two, ALIGN_PROP, "") or LINKED
    return how if two is joint else OTHER[how]


def maximum(joint, doc=None):
    """(the Maximum deviation in force, whether it is the document's)."""
    own = float(getattr(joint, MAXIMUM_PROP, 0.0) or 0.0)
    return (own, False) if own > 0 else (document_maximum(doc or joint.Document), True)


def shifted(joint):
    """True for a mate of a pair: it is in the solve, with its frame where the choice puts it."""
    return linked(joint) is not None or float(getattr(joint, SHIFT_PROP, 0.0) or 0.0) > 0


def deviation(asm, joint):
    """The offset between the pair's axes that the two mates share (mm)."""
    two, one = pair(asm, joint)
    return sum(float(getattr(j, SHIFT_PROP, 0.0) or 0.0) for j in (two, one) if j is not None)


# ------------------------------------------------------------------------------ the frames
def _sides(joint, comp):
    """This mate's references, comp's own last: [(number of its side, component, element)]."""
    refs = [(k + 1, r[0], r[1][0]) for k, r in enumerate((joint.Reference1, joint.Reference2))]
    return sorted(refs, key=lambda r: r[1] is comp)


def _shared(asm, one, two):
    """The component both mates hold: the free one (the others are one part, or fixed)."""
    fixed = set(ac.grounded(asm))
    first = [r[0] for r in (one.Reference1, one.Reference2)]
    both = [c for c in (two.Reference2[0], two.Reference1[0]) if c in first]
    return next((c for c in both if c not in fixed), both[0] if both else None)


def _offset(asm, one, two):
    """(the shared component, direction, mm): how much further apart the two axes are on the other side than
    on the shared component, and the direction there from the first axis to the second."""
    comp = _shared(asm, one, two)
    if comp is None:
        return None
    axes = [[ac.geometry(ac.element(c, e)) for _k, c, e in _sides(j, comp)] for j in (one, two)]
    if any(g is None or g[0] not in ("axis", "line") for pair_ in axes for g in pair_):
        return None
    apart = []
    for (a, b) in zip(*axes):
        u, d = V(a[2]).normalize(), b[1] - a[1]
        apart.append(d - u * d.dot(u))
    if min(d.Length for d in apart) < 1e-3:
        return None
    return comp, V(apart[1]).normalize(), apart[0].Length - apart[1].Length


def _frame(joint, k):
    """This mate's frame on its side k (1 | 2), with its shift, in the assembly."""
    import UtilsAssembly
    at = UtilsAssembly.getJcsGlobalPlc(getattr(joint, "Placement%d" % k), getattr(joint, "Reference%d" % k))
    asm = joint.Proxy.getAssembly(joint)
    return at if asm is None else asm.getGlobalPlacement().inverse().multiply(at)


def _move_frame(joint, comp, shift):
    """This mate's frame on comp moved off its axis by shift (in the assembly); back onto it with None."""
    k = _sides(joint, comp)[1][0]
    size = shift.Length if shift is not None else 0.0
    JO = ac._ja()
    presolve = JO.Joint.preSolve
    JO.Joint.preSolve = lambda *a: True         # FreeCAD's own moves the part and ends a mate's Suppressed
    try:
        for n in (1, 2):
            old = getattr(joint, "Offset%d" % n)
            base = V()
            if n == k and size > 1e-9:
                frame = _frame(joint, n).multiply(old.inverse())
                base = frame.Rotation.inverted().multVec(shift)
            if (old.Base - base).Length > 1e-9:
                setattr(joint, "Offset%d" % n, App.Placement(base, old.Rotation))
    finally:
        JO.Joint.preSolve = presolve
    joint.Proxy.updateJCSPlacements(joint)
    _set(joint, SHIFT_PROP, "App::PropertyFloat", size if size > 1e-9 else 0.0, "Misaligned Concentric: this mate's part of the offset (mm)")


def _active(joint):
    return not getattr(joint, "Suppressed", False) and not ac.mate_error(joint)


def _place(asm, one, two):
    """Both frames where the choice puts them. False when the two axes are further off than allowed."""
    both = one is not None and _active(one) and _active(two)
    found = _offset(asm, one, two) if both else None
    if both and found is None:
        return True         # a reference is lost: the frames stay as they are until it is picked again
    how = SHARE.get(getattr(two, ALIGN_PROP, ""), 1.0)
    for joint, share in ((two, how), (one, how - 1.0)):
        if joint is None:
            continue
        comp = found[0] if found else joint.Reference2[0]
        _move_frame(joint, comp, found[1] * (found[2] * share) if found else None)
    return found is None or abs(found[2]) <= maximum(two)[0] + 1e-6


def sync(asm):
    """Before a solve: every pair's frames from where the holes are now; a mate whose partner is gone or
    suppressed is an exact Concentric again."""
    rows = [j for j in ac.mates(asm) if getattr(j, LINKED_PROP, "") or float(getattr(j, SHIFT_PROP, 0.0) or 0.0) > 0]
    if not rows:
        return
    with ac._frames_only():
        names = {getattr(j, LINKED_PROP, "") for j in rows}
        for joint in rows:
            if getattr(joint, LINKED_PROP, ""):
                one = linked(joint)
                if one is None or ac.mate_type(one) not in ("Concentric", "Coincident", "Hinge"):
                    unlink(joint)
                elif not _place(asm, one, joint):
                    ac._mark(joint, False)      # further off than Maximum deviation allows: over defining
                    _place(asm, one, joint)
            elif joint.Name not in names:
                _move_frame(joint, joint.Reference2[0], None)


_KEPT = set()       # (document, mate): misaligned mates of an older file that do not make a pair


def adopt(asm):
    """Before a solve: a misaligned Concentric saved before 0.5.5 was left out of the solve (moved, the components
    lost it and nothing said so). It is linked to the mate it is off now, the first one exact, as it was."""
    for joint in ac.mates(asm):
        off = float(getattr(joint, ac.MISALIGNED_PROP, 0.0) or 0.0)
        key = (joint.Document.Name, joint.Name, round(off, 6))
        if off <= 0 or key in _KEPT or getattr(joint, "FwUserSuppressed", False) or ac.mate_error(joint):
            continue
        _KEPT.add(key)          # (the solve below comes here again)
        before = ac._save_placements(asm)
        for one, _p, _u in ac._shared_axes(asm, joint):
            if getattr(one, ac.LOCK_PROP, False) or shifted(one) or second(asm, one) is not None or not _active(one):
                continue
            found = _offset(asm, one, joint)
            if found is None or abs(abs(found[2]) - off) > 1e-3:
                continue        # it was made where a third mate holds the turn
            _set(joint, LINKED_PROP, "App::PropertyString", one.Name, "Misaligned Concentric: the mate it is linked to")
            _set(joint, ALIGN_PROP, "App::PropertyString", LINKED, "Misaligned Concentric: which mate is exact")
            _set(joint, MAXIMUM_PROP, "App::PropertyFloat", 0.0 if off <= document_maximum(asm.Document) else off,
                 "Misaligned Concentric: Maximum deviation (mm), 0: the document's")
            setattr(joint, ac.MISALIGNED_PROP, 0.0)
            joint.Suppressed = False
            if ac.solve(asm, before) and ac.satisfied(joint) and ac.satisfied(one):
                _KEPT.discard(key)
                break
            unlink(joint)
            with ac._no_creation_solve():
                _move_frame(one, joint.Reference2[0], None)
            setattr(joint, ac.MISALIGNED_PROP, off)
            joint.Suppressed = True
            ac._restore_placements(asm, before)


def unlink(joint):
    """This second mate is an ordinary Concentric again."""
    if getattr(joint, LINKED_PROP, ""):
        setattr(joint, LINKED_PROP, "")
    if float(getattr(joint, SHIFT_PROP, 0.0) or 0.0) > 0:
        with ac._no_creation_solve():
            _move_frame(joint, joint.Reference2[0], None)


def holds(joint, tol):
    """A mate of a pair holds: its two frames are on one axis."""
    f1, f2 = _frame(joint, 1), _frame(joint, 2)
    u = f1.Rotation.multVec(V(0, 0, 1))
    return u.cross(f2.Rotation.multVec(V(0, 0, 1))).Length < tol and (f2.Base - f1.Base).cross(u).Length < tol * 10


def geometry(joint, k, g):
    """A pick's geometry with the mate's frame shift in it: where the solve wants the other one."""
    if float(getattr(joint, SHIFT_PROP, 0.0) or 0.0) <= 0:
        return g
    off = getattr(joint, "Offset%d" % (k + 1))
    frame = _frame(joint, k + 1).multiply(off.inverse())
    return (g[0], g[1] + frame.Rotation.multVec(off.Base)) + tuple(g[2:])


# ------------------------------------------------------------------------------ made and changed
def link(asm, joint, before, how=None, most=None):
    """A second Concentric whose axis is off, on components that turn about the first one's axis (turned
    already until it is as near as it gets): linked to that one. None when there is no such pair here; False
    when the two are further apart than Maximum deviation, or the choice does not go with the other mates."""
    for one, _p, _u in ac._shared_axes(asm, joint):
        if getattr(one, ac.LOCK_PROP, False) or shifted(one) or second(asm, one) is not None:
            continue
        found = _offset(asm, one, joint)
        if found is None or abs(abs(found[2]) - ac.misalignment(joint)) > 1e-3:
            continue        # something else keeps it from turning to the nearest place
        _set(joint, LINKED_PROP, "App::PropertyString", one.Name, "Misaligned Concentric: the mate it is linked to")
        _set(joint, ALIGN_PROP, "App::PropertyString", how or document_align(asm.Document), "Misaligned Concentric: which mate is exact")
        _set(joint, MAXIMUM_PROP, "App::PropertyFloat", float(most or 0.0), "Misaligned Concentric: Maximum deviation (mm), 0: the document's")
        if abs(found[2]) <= maximum(joint)[0] + 1e-6 and ac.solve(asm, before):
            return True
        unlink(joint)
        with ac._no_creation_solve():
            _move_frame(one, joint.Reference2[0], None)
        ac._restore_placements(asm, before)
        return False
    return None


def apart(asm, joint):
    """How far off another one a Concentric with an error is, where only Maximum deviation keeps the two from
    being a pair (mm); None for any other mate."""
    from . import asmoptions
    if joint is None or ac.mate_type(joint) != "Concentric" or not asmoptions.misaligned():
        return None
    for one, _p, _u in ac._shared_axes(asm, joint):
        if getattr(one, ac.LOCK_PROP, False) or shifted(one) or second(asm, one) is not None:
            continue
        found = _offset(asm, one, joint)
        if found is not None and abs(found[2]) > maximum(joint)[0] + 1e-6:
            return abs(found[2])
    return None


def around(asm, two, one, joint, change):
    """One mate of a pair changed: the pair is undone, change(choice) changes the mate, and the pair is made
    again where both are still on one axis each. two: the second mate, one: the first."""
    keep = choice(two)
    part(asm, two)
    two.Suppressed = True           # the first one alone holds the two while either changes
    if joint is two:
        ac.solve(asm)
        two.Suppressed = False
        return change(keep)
    ok = change(None)
    two.Suppressed = False
    _again(asm, two, keep)
    return ok


def part(asm, joint):
    """The pair this mate is in is undone: both are exact Concentric mates again."""
    two, one = pair(asm, joint)
    if two is not None:
        unlink(two)
        with ac._no_creation_solve():
            _move_frame(one, one.Reference2[0], None)


def _again(asm, two, keep):
    """The second mate made again on what the first one is now, as add_mate makes one."""
    from . import asmpose
    ac._turn_onto(asm, two)
    before = ac._save_placements(asm)
    if ac._held_by_concentric(asm, two) and ac._misaligned(asm, two, before, keep):
        ok = True
    elif asmpose.contradicts(asm, two, before):
        ok = False
    else:
        ok = ac.solve(asm, before) or ac._misaligned(asm, two, before, keep)
    ac._mark(two, ok)


def choose(asm, joint, how, most):
    """The page's choice for this mate's pair, seen from this mate; most: its own Maximum deviation, None for the
    document's. False, with nothing changed, when it does not go with the other mates."""
    two, _one = pair(asm, joint)
    if two is None:
        return False
    how = how if two is joint else OTHER[how]
    old = getattr(two, ALIGN_PROP), getattr(two, MAXIMUM_PROP)
    before = ac._save_placements(asm)
    setattr(two, ALIGN_PROP, how)
    setattr(two, MAXIMUM_PROP, float(most or 0.0))
    if ac.solve(asm, before) and not ac.mate_error(two):
        return True
    setattr(two, ALIGN_PROP, old[0])
    setattr(two, MAXIMUM_PROP, old[1])
    if ac.mate_error(two):
        ac._mark(two, True)
    ac._restore_placements(asm, before)
    ac.solve(asm, before)
    return False


def seen(asm, joint):
    """(how, most) of the pair this mate is in, seen from it; None outside a pair."""
    two, _one = pair(asm, joint)
    return None if two is None else (align(asm, joint), choice(two)[1])


def choice(joint):
    """(how, most) of a second mate, for one made again elsewhere; None for any other mate."""
    if linked(joint) is None:
        return None
    return getattr(joint, ALIGN_PROP) or LINKED, float(getattr(joint, MAXIMUM_PROP, 0.0) or 0.0)
