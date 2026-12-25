# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mates that hold by more than their two faces keep holding when a part changes.

A Width is FreeCAD's Distance with its two joint frames moved to the middle of the groove and of the tab, a Hinge a
Revolute with its frames moved onto the two flat faces, a Slot two hidden joints with their frames on the slot's middle
plane, a Lock a Fixed joint with its second frame turned and moved so that the two components stay where they were.
Those moves were worked out when the mate was made, and never again: a groove made wider was no longer centred on its
tab, and a part made longer moved the component locked to it. Here they are worked out before each solve from the faces
as they are now (0.5.5 reliable edits)."""
import FreeCAD as App

from . import asmcore as ac

SWITCH = "MateFramesFollow"
POSE = "FwLockPose"         # Lock: the first component's place seen from the second one
SIGN = "FwFrameSign"        # Slot, Width: which way FreeCAD counts a round face's radius off the flat face's frame
START = "FwSlotEnd"         # Slot: the end the distance is counted from ("which reference, round face")
_POSES = {}                 # (document, mate) -> the same for a Lock from an older file, written when it is saved
_SEEN = {}                  # (document, mate) -> [picks and value, state of the parts, may it be worked out again]
_BUSY = []


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def _log(site, err):
    App.Console.PrintLog("FreeCAD: asmhold %s: %s\n" % (site, err))


# ---------------------------------------------------------------- frames
def _raw(j, k):
    """The mate's frame on its reference k (1, 2) in its component, without the mate's own offset."""
    plc = j.Proxy.findPlacement(j, getattr(j, "Reference%d" % k), k - 1)
    return plc.multiply(getattr(j, "Offset%d" % k).inverse())


def _at(j, comp):
    """1 or 2: the reference on this component (FreeCAD puts the fixed component first)."""
    return 1 if j.Reference1[0] is comp else 2


def _along(j, k, comp, normal, s):
    """The offset that moves frame k by s along normal (in the assembly), the frame's own z either way."""
    z = ac._seat(getattr(j, "Reference%d" % k)).multiply(_raw(j, k)).Rotation.multVec(App.Vector(0, 0, 1))
    return App.Placement(App.Vector(0, 0, s if z.dot(normal) > 0 else -s), App.Rotation())


def _on_plane(j, k, comp, normal, point=None, radius=0.0, sign=1):
    """The offset asmcore._plane_frame gives frame k (_square_frame without a point); the one it has when that is on
    the same plane already (its turn in the plane, and where on it, are as good as any)."""
    frame, n = ac._seat(getattr(j, "Reference%d" % k)).multiply(_raw(j, k)).inverse(), App.Vector(normal).normalize()
    z, up = frame.Rotation.multVec(n), App.Vector(0, 0, 1)
    base = App.Vector() if point is None else frame.multVec(point - n * (radius * sign))
    now = getattr(j, "Offset%d" % k)
    if (now.Rotation.multVec(up) - z).Length < 1e-9 and (point is None or abs((now.Base - base).dot(z)) < 1e-7):
        return now
    return App.Placement(base, App.Rotation(up, z))


def _same(a, b):
    return ac.same_place(a, b, 1e-7)


# ---------------------------------------------------------------- what each kind of mate should have
def _width(j):
    data = ac.width_values(j)
    if data is None or data[2] == "free":
        return None
    width, tab, mode, value, flip = data
    k = _at(j, width[0][0])
    refs = (j.Reference1, j.Reference2)
    if refs[k - 1][1][0] != width[0][1] or refs[2 - k][1][0] != tab[0][1] or not ac.width_ok(width, tab):
        return None             # the picks it keeps as text are not the faces it holds by
    s1, s2 = ac.width_offsets(width, tab, mode, value, flip)
    if ac.round_tab(tab):
        r, a = ac.geometry(ac.element(*tab[0]))[3], ac.geometry(ac.element(*width[0]))
        if getattr(j, SIGN, 0):
            return {"Offset%d" % k: _on_plane(j, k, width[0][0], a[2], a[1] + App.Vector(a[2]).normalize() * s1, r,
                                              getattr(j, SIGN))}
        if not _same(getattr(j, "Offset%d" % k), App.Placement()):
            return None         # being made
        d = s1 - r if s1 >= 0 else s1 + r
        now = float(j.Distance)
        d = d if (now >= 0) == (s1 >= 0) else -d        # the sign the solver took when the mate was made
        return {"Distance": d if abs(d) > 1e-7 else 1e-7}
    n1, n2 = ac.geometry(ac.element(*width[0]))[2], ac.geometry(ac.element(*tab[0]))[2]
    return {"Offset%d" % k: _along(j, k, width[0][0], n1, s1),
            "Offset%d" % (3 - k): _along(j, 3 - k, tab[0][0], n2, s2)}


def _hinge(j):
    picks = [t.split(" ", 1) for t in list(getattr(j, ac.HINGE_PICKS_PROP, None) or [])]
    if len(picks) != 4:
        return None
    out = {}
    for k, ref in ((1, j.Reference1), (2, j.Reference2)):
        faces = [e for name, e in picks[2:] if name == ref[0].Name]
        if len(faces) != 1:
            return None
        g, p = ac.geometry(ac.element(ref[0], ref[1][0])), ac.geometry(ac.element(ref[0], faces[0]))
        if g is None or p is None or p[0] != "plane" or p[2].cross(g[2]).Length > 1e-6 * g[2].Length:
            return None
        n = App.Vector(g[2]).normalize()
        out["Offset%d" % k] = _along(j, k, ref[0], n, (p[1] - g[1]).dot(n))
    return out


def _lock(j):
    rel = getattr(j, POSE, None) or _POSES.get((j.Document.Name, j.Name))
    if rel is None:
        return None
    return {"Offset2": _raw(j, 2).inverse().multiply(rel).multiply(_raw(j, 1)).multiply(j.Offset1)}


_KINDS = {"Width": _width, "Hinge": _hinge, "Lock": _lock}


# ---------------------------------------------------------------- Lock
def note_pose(j):
    """Lock: how the two components stand to each other, from the mate's two frames as they are."""
    _POSES.pop((j.Document.Name, j.Name), None)
    _keep_pose(j, j.Placement2.multiply(j.Placement1.inverse()))


def _keep_pose(j, pose):
    if POSE not in j.PropertiesList:
        j.addProperty("App::PropertyPlacement", POSE, "FreeWorks", "Lock: the first component seen from the second")
        j.setPropertyStatus(POSE, "Hidden")
    if not _same(getattr(j, POSE), pose):
        setattr(j, POSE, pose)


def _relock(j):
    """A Lock holds two components, not two faces: when the face it was made on goes, any other one does."""
    from . import asmpersist, asmtrail
    for prop in ("Reference1", "Reference2"):
        comp, subs = getattr(j, prop)
        if not asmtrail._lost(subs):
            continue
        path = asmtrail.split(subs[0])[0]
        target, shape = asmtrail.leaf(comp, subs[0])
        if target is None or shape is None or shape.isNull() or not shape.Faces:
            continue
        asmtrail.picked(j, prop, ours=True)
        asmpersist.forget_key((j.Document.Name, j.Name, prop))
        asmtrail._set(j, prop, comp, [path + "Face1"] * 2)
        asmtrail.follow(j, prop)


# ---------------------------------------------------------------- Slot
def slot_end(j):
    """The round face of the slot a Distance or Percent Along Slot is counted from, or None."""
    text = str(getattr(j, START, "") or "")
    return text.split(" ", 1)[1] if " " in text else None


def note_sign(j, sign):
    if SIGN not in j.PropertiesList:
        j.addProperty("App::PropertyInteger", SIGN, "FreeWorks", "Side of the mate's frame the round face's axis is on")
        j.setPropertyStatus(SIGN, "Hidden")
    setattr(j, SIGN, sign)


def new_slot(j):
    """The Slot mate is about to take other picks."""
    if getattr(j, START, ""):
        setattr(j, START, "")


def note_slot(j, which, face, signs):
    """What a Slot mate was solved with: the end it counts from, and each hidden joint's sign."""
    if START not in j.PropertiesList:
        j.addProperty("App::PropertyString", START, "FreeWorks", "Slot: the end the distance is counted from")
        j.setPropertyStatus(START, "Hidden")
    setattr(j, START, "%d %s" % (which, face))
    for part, sign in signs:        # +-1: on the slot's middle plane, +-2: across the slot
        note_sign(part, sign)


def _slot(asm, j):
    found = ac.slot_refs([(r[0], r[1][0]) for r in (j.Reference1, j.Reference2)], slot_end(j))
    if found is None:
        return 0
    pin, pick, info = found
    g = ac.geometry(ac.element(*pin))
    mode, value = ac.slot_values(j)
    target, along, n, comp = ac.slot_target(info, mode, value), info["along"], 0, pick[0]
    for part in ac._part_for(asm, j):
        sign = getattr(part, SIGN, 0)
        if any("?" in str(x) for r in (part.Reference1, part.Reference2) if r for x in r[1]):
            continue
        k = _at(part, comp)
        if part.JointType == "Perpendicular":
            want = _on_plane(part, k, comp, along)
        elif abs(sign) == 2 and target is not None:
            want = _on_plane(part, k, comp, along, target, g[3], sign // 2)
        elif sign:
            want = _on_plane(part, k, comp, info["depth"].cross(along), info["start"], g[3], sign)
        else:
            continue
        if not _same(want, getattr(part, "Offset%d" % k)):
            setattr(part, "Offset%d" % k, want)
            part.Proxy.updateJCSPlacements(part)
            n += 1
    return n


def lay(asm, start):
    """After FreeCAD's solver did not get there from start: the components of Slot mates and of Width mates with a
    round tab that do not hold are put where they do. False when there are none."""
    ac._restore_placements(asm, start)
    n = 0
    for j in ac.mates(asm):
        kind = getattr(j, ac.MATE_PROP, "")
        if kind not in ("Slot", "Width") or getattr(j, "Suppressed", False) or ac.satisfied(j):
            continue
        try:
            if kind == "Width":
                width, tab, mode, value, flip = ac.width_values(j)
                if mode != "free" and ac.round_tab(tab):
                    ac._round_lay(asm, width, tab, ac.width_offsets(width, tab, mode, value, flip)[0])
                    n += 1
                continue
            found = ac.slot_refs([(r[0], r[1][0]) for r in (j.Reference1, j.Reference2)], slot_end(j))
            if found is not None:
                ac._slot_lay(asm, found[0], found[1][0], found[2], ac.slot_target(found[2], *ac.slot_values(j)))
                n += 1
        except Exception as err:
            _log(j.Label, err)
    return n > 0


# ---------------------------------------------------------------- before each solve
def _state(j):
    """The state of the parts the mate is on; None when it cannot be told."""
    from . import asmgen, asmtrail
    out = []
    for ref in (j.Reference1, j.Reference2):
        target, _shape = asmtrail.leaf(ref[0], ref[1][0])
        if target is None:
            return None
        out.append((target.Document.Name, target.Name, asmgen.gen(target.Document)))
    return out if all(g >= 0 for _d, _n, g in out) else None


def _values(j, kind):
    text = [str(getattr(j, p, "")) for p in (ac.WIDTH_PROP, ac.HINGE_PICKS_PROP, ac.SLOT_PROP, START, SIGN)]
    return [kind, getattr(j, "JointType", "")] + text + [(r[0].Name, list(r[1])) for r in (j.Reference1, j.Reference2)]


def _lost(j):
    refs = (j.Reference1, j.Reference2)
    return any(not r or r[0] is None or not r[1] or any("?" in str(x) for x in r[1]) for r in refs)


def _agrees(j, want):
    """The mate holds by what its picks say now."""
    if "Distance" in want:
        return abs(abs(float(j.Distance)) - abs(want["Distance"])) < 1e-6
    return all(_same(getattr(j, p), v) for p, v in want.items())


def read(j):
    """A Lock just read from a file made before 0.5.5: its two frames, as saved, say how it holds."""
    key = (j.Document.Name, j.Name)
    if _slides(j):
        _SEEN.setdefault(key, _edge(j))
    if getattr(j, ac.MATE_PROP, "") == "Lock" and POSE not in j.PropertiesList and key not in _POSES:
        _POSES[key] = j.Placement2.multiply(j.Placement1.inverse())


def _slides(j):
    """The hidden Slider under a Rack Pinion."""
    return bool(getattr(j, ac.PART_OF_PROP, "")) and getattr(j, "JointType", "") == "Slider" and ac.whole(j)


def _edge(j):
    return App.Placement(getattr(j, "Placement%d" % ac.rack_side(j)))


def _rack(j):
    """The rack's edge is somewhere else in the part now: the rack stays, the Slider goes to the edge."""
    key = (j.Document.Name, j.Name)
    was, now = _SEEN.get(key), _edge(j)
    _SEEN[key] = now
    if was is None or _same(was, now):
        return 0
    ac._rack_seat(j)
    return 1


def note(j):
    """A mate just made, or just read from a file: from here on its frames follow its faces."""
    sync_mate(None, j, learn=True)


def store(doc):
    """Before the assembly is saved."""
    for (dname, jname) in [k for k in _POSES if k[0] == doc.Name]:
        pose, j = _POSES.pop((dname, jname)), doc.getObject(jname)
        if j is not None and POSE not in j.PropertiesList:
            _keep_pose(j, pose)


def sync(asm):
    """Before a solve. Returns the number of mates whose frames moved."""
    if not on() or _BUSY:
        return 0
    n = 0
    for j in ac.rack_slides(asm):
        n += _rack(j)
    for j in ac.mates(asm):
        n += sync_mate(asm, j)
    return n


def sync_mate(asm, j, learn=False):
    from . import asmtrail
    kind = getattr(j, ac.MATE_PROP, "")
    if kind not in _KINDS and kind != "Slot":
        return 0
    key = (j.Document.Name, j.Name)
    try:
        if kind == "Lock" and _lost(j) and not learn:
            _relock(j)
        if _lost(j) or asmtrail.lost_pick(j) or getattr(j, "Detach1", False) or getattr(j, "Detach2", False):
            return 0
        values, state, seen = _values(j, kind), _state(j), _SEEN.get(key)
        if seen is not None and state is not None and seen[0] == values and seen[1] == state:
            return 0
        if kind == "Slot":
            n = 0
            if asm is not None and hasattr(j, START):
                with ac._frames_only():
                    n = _slot(asm, j)
            _SEEN[key] = [None if learn else values, state, True]
            return 1 if n else 0
        want = _KINDS[kind](j)
        if want is None:
            return 0
        same = _agrees(j, want)
        # a mate from an older file: its frames may be from before an edit, or its picks. It is left as it is until
        # both say the same (or its file says what the picks are)
        trust = same or kind == "Lock" or (seen is not None and seen[2]) or asmtrail.known(j)
        _SEEN[key] = [None if learn else values, state, trust]
        if same or not trust or learn:
            return 0
        _BUSY.append(1)
        try:
            with ac._frames_only():
                for prop, v in want.items():
                    setattr(j, prop, v)
                j.Proxy.updateJCSPlacements(j)
        finally:
            _BUSY.pop()
        App.Console.PrintLog("FreeCAD: mate %s follows its faces: %s\n" % (j.Label, want))
        return 1
    except Exception as err:
        _log(j.Label, err)
        return 0


def forget(doc=None):
    for d in (_SEEN, _POSES):
        for k in [k for k in d if doc is None or k[0] == doc.Name]:
            d.pop(k, None)
