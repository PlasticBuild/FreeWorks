# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Cam mate, in Python: a follower (a vertex, or a round face: a roller) kept
touching the cam's faces as the cam turns.

FreeCAD has no cam joint. After each solve and while a component is dragged, the follower is
moved the way its own mates let it move (in a bore, along the faces it lies on, about the pivot
of its arm) until it touches the cam; with no such mate, it is moved the shortest way onto the
cam."""
import math

import FreeCAD as App

from . import asmcore as ac

V = App.Vector
KIND = "Cam"


def refs_of(joint):
    """(cam face (comp, element), follower (comp, element))."""
    return (joint.Reference1[0], joint.Reference1[1][0]), (joint.Reference2[0], joint.Reference2[1][0])


PATH_PROP = "CamPath"      # the other faces of the cam path (Select Tangency), as element names


def path_of(joint):
    """The cam path's other faces (Select Tangency), as element names; () when only the picked face."""
    return tuple(getattr(joint, PATH_PROP, None) or ())


def tangent_chain(comp, sub, tol=1e-3):
    """The picked face and every face joined to it through tangent edges (SOLIDWORKS's Select Tangency on
    the cam path), as element names, the picked face first. A face meeting it at an angle (a cam's flat
    top and bottom) is not taken."""
    try:
        shape = comp.getLinkedObject(True).Shape
    except Exception:
        return [sub]
    if not sub.startswith("Face"):
        return [sub]
    faces = shape.Faces
    try:
        start = int(sub[4:]) - 1
        faces[start]
    except (ValueError, IndexError):
        return [sub]
    edge_faces = {}
    for i, f in enumerate(faces):
        for e in f.Edges:
            edge_faces.setdefault(e.hashCode(), []).append(i)
    edges = {e.hashCode(): e for f in faces for e in f.Edges}

    def tangent(i, j, e):
        try:
            p = e.valueAt(0.5 * (e.FirstParameter + e.LastParameter))
            ni = faces[i].normalAt(*faces[i].Surface.parameter(p))
            nj = faces[j].normalAt(*faces[j].Surface.parameter(p))
            return abs(ni.dot(nj)) > 1.0 - tol
        except Exception:
            return False
    seen, todo = [start], [start]
    while todo:
        i = todo.pop()
        for e in faces[i].Edges:
            h = e.hashCode()
            for j in edge_faces.get(h, ()):
                if j not in seen and tangent(i, j, edges[h]):
                    seen.append(j)
                    todo.append(j)
    return ["Face%d" % (k + 1) for k in seen]


def set_path(joint, names):
    """Store the cam path's other faces on the mate (names past the picked face); [] clears it."""
    if PATH_PROP not in joint.PropertiesList:
        if not names:
            return
        joint.addProperty("App::PropertyStringList", PATH_PROP, "FreeCAD", "Cam path: the other faces (Select Tangency)")
    joint.CamPath = list(names)


def is_cam(ref):
    s = ac.element(*ref)
    return s is not None and s.ShapeType == "Face" and s.Surface.TypeId != "Part::GeomPlane"


def follower_kind(ref):
    """'point' (a vertex), 'roller' (a round face or circular edge: its axis and radius), 'plane'
    (a flat face: SolidWorks' cam follower may be a cylinder, a plane or a point) or None."""
    s = ac.element(*ref)
    if s is None:
        return None
    if s.ShapeType == "Vertex":
        return "point"
    if _flat(s):
        return "plane"
    g = ac.geometry(s)
    if g is not None and g[0] == "axis" and len(g) > 3 and g[3] > 0:
        return "roller"
    return None


def _flat(s):
    """A flat face: a plane follower (asmpkg355)."""
    return s.ShapeType == "Face" and s.Surface.TypeId == "Part::GeomPlane"


def _plane_of(s):
    """A flat follower face: (a point on it, its outward normal: the side the cam is on)."""
    u0, u1, v0, v1 = s.ParameterRange
    u, v = (u0 + u1) / 2.0, (v0 + v1) / 2.0
    return V(s.valueAt(u, v)), V(s.normalAt(u, v)).normalize()


def _plane_gap(solid, p, n):
    """How far the cam is in front of the flat follower (< 0: into it): the least x . n over the
    cam, less p . n, measured exactly against a wide face set well behind the cam."""
    import Part
    bb = solid.BoundBox
    far = bb.DiagonalLength + abs((bb.Center - p).dot(n)) + 1.0
    at = bb.Center - n * ((bb.Center - p).dot(n) + far)
    wall = Part.Face(Part.Wire(Part.makeCircle(bb.DiagonalLength * 4 + 10.0, at, n)))
    return solid.distToShape(wall)[0] - far


def make(asm, cam, follower, joint=None):
    """Returns (mate, message)."""
    if not is_cam(cam) or follower_kind(follower) is None:
        return None, "Pick a curved face of the cam, then the follower's vertex, flat face or round face."
    if cam[0] is follower[0]:
        return None, "The cam and the follower are two components."
    if joint is None:
        joint = ac.joint_group(asm).newObject("App::FeaturePython", "CamMate")
        for prop, t, doc in ((ac.MATE_PROP, "App::PropertyString", "Mate type"),
                             (ac.ERROR_PROP, "App::PropertyBool", "The mate over defines the assembly"),
                             ("Suppressed", "App::PropertyBool", "Suppressed"),
                             ("Reference1", "App::PropertyXLinkSubHidden", "Cam path"),
                             ("Reference2", "App::PropertyXLinkSubHidden", "Cam follower")):
            joint.addProperty(t, prop, "FreeCAD", doc)
        setattr(joint, ac.MATE_PROP, KIND)
        stem = "CamMateCoincident" if follower_kind(follower) == "point" else "CamMateTangent"
        taken = {o.Label.split(" (")[0] for o in asm.Document.Objects}
        n = 1
        while "%s%d" % (stem, n) in taken:
            n += 1
        joint.Label = "%s%d" % (stem, n)     # SolidWorks: CamMateTangent1 (a roller), CamMateCoincident1
        if App.GuiUp and joint.ViewObject is not None:
            joint.ViewObject.Proxy = 0
    joint.Reference1 = (cam[0], [cam[1]])
    joint.Reference2 = (follower[0], [follower[1]])
    ok = ac.solve(asm)
    return joint, (None if ac._mark(joint, ok) else ac.OVER_MESSAGE)


def cams(asm):
    return [j for j in ac.mates(asm) if ac.mate_type(j) == KIND and not getattr(j, "Suppressed", False)]


_SLABS = {}     # (component, face, placement) -> the cam's own solid


def _whole(comp):
    s = comp.Shape
    return s.Solids[0] if s.Solids else s


def _profile_axis(face):
    """The direction a cam's side face runs across the cam's thickness (it is a profile swept
    straight): the normals at points spread over the face all lie square to it. None otherwise."""
    try:
        u0, u1, v0, v1 = face.ParameterRange
        ns = [face.normalAt(u0 + (u1 - u0) * a, v0 + (v1 - v0) * b) for a in (0.1, 0.37, 0.63, 0.9) for b in (0.25, 0.75)]
    except Exception:
        return None
    axis = None
    for n in ns[1:]:
        c = ns[0].cross(n)
        if c.Length > 1e-3:
            axis = c.normalize()
            break
    if axis is None or any(abs(n.dot(axis)) > 1e-3 for n in ns):
        return None
    return axis


def _cam_solid(cam, path=()):
    """The cam's own solid: the slab of the component across the cam path's faces (the picked one, and
    the faces Select Tangency added)."""
    import Part
    comp, sub = cam
    key = (comp.Document.Name, comp.Name, sub, tuple(path))
    pl = App.Placement(comp.Placement)
    hit = _SLABS.get(key)
    try:
        src = comp.getLinkedObject(True).Shape.hashCode()      # the part rebuilt: worked out again
    except Exception:
        src = None
    if hit is not None and hit[2] == src:
        if hit[0].isSame(pl, 1e-12) if hasattr(hit[0], "isSame") else hit[0] == pl:
            return hit[1]
        moved = hit[1].copy()       # worked out once: moved with the cam as it turns
        moved.Placement = pl.multiply(hit[0].inverse()).multiply(moved.Placement)
        return moved
    solid = _whole(comp)
    out = solid
    try:
        face = ac.element(comp, sub)
        axis = _profile_axis(face) if face is not None else None
        if axis is not None and solid.ShapeType == "Solid":
            more = [ac.element(comp, n) for n in path if n != sub]
            ts = [v.Point.dot(axis) for f in [face] + [m for m in more if m is not None] for v in f.Vertexes]
            ts = ts or [face.BoundBox.Center.dot(axis)]
            lo, hi = min(ts), max(ts)
            if hi - lo > 1e-6:
                c = solid.BoundBox.Center
                base = c + axis * (lo - c.dot(axis))
                disc = Part.Face(Part.Wire(Part.makeCircle(solid.BoundBox.DiagonalLength * 2, base, axis)))
                slab = solid.common(disc.extrude(axis * (hi - lo)))
                mid = face.CenterOfMass
                own = [x for x in slab.Solids if x.distToShape(Part.Vertex(mid))[0] < 1e-6]
                if own and own[0].Volume < solid.Volume - 1e-6:
                    out = own[0]
    except Exception as error:
        App.Console.PrintLog("FreeCAD: cam profile: %s\n" % error)
    if len(_SLABS) > 64:
        _SLABS.clear()
    _SLABS[key] = (pl, out, src)
    return out


def _cam_middle(solid, axis):
    """How far the middle of the cam's thickness is along its axis."""
    at = [v.Point.dot(axis) for v in solid.Vertexes] or [solid.CenterOfMass.dot(axis)]
    return (min(at) + max(at)) / 2.0


def _sides(cam, solid):
    """The cam's faces without its two end faces, and how far those are along its axis: (faces, axis, low, high)."""
    import Part
    face = ac.element(*cam)
    axis = _profile_axis(face) if face is not None else None
    side, ends = [], []
    for f in solid.Faces:
        end = axis is not None and _flat(f) and abs(abs(_plane_of(f)[1].dot(axis)) - 1) < 1e-9
        (ends if end else side).append(f)
    at = [f.CenterOfMass.dot(axis) for f in ends]
    return Part.Compound(side or solid.Faces), axis, min(at, default=0.0), max(at, default=0.0)


def _gap(joint, shift=V()):
    """How far the follower (moved by shift, a vector or a placement) is from touching the cam: < 0 inside it."""
    import Part
    cam, fol = refs_of(joint)
    solid = _cam_solid(cam, path_of(joint))
    s = ac.element(*fol)
    move = shift if isinstance(shift, App.Placement) else App.Placement(shift, App.Rotation())
    if follower_kind(fol) == "point":
        p = move.multVec(V(s.Point))
        side, axis, lo, hi = _sides(cam, solid)
        if hi > lo and lo - 1e-6 <= p.dot(axis) <= hi + 1e-6:
            p = p + axis * ((lo + hi) / 2.0 - p.dot(axis))      # level with an end face it is on no side of the cam
        d = side.distToShape(Part.Vertex(p))[0]     # to the skin (a solid is 0 inside)
        return -d if solid.isInside(p, 1e-7, False) else d
    if follower_kind(fol) == "plane":
        p, n = _plane_of(s)
        return _plane_gap(solid, move.multVec(p), move.Rotation.multVec(n))
    g = ac.geometry(s)
    c, axis, r = move.multVec(V(g[1])), move.Rotation.multVec(V(g[2]).normalize()), g[3]
    # the roller's axis across the cam's thickness: a segment through the cam's bounding box
    bb = solid.BoundBox
    half = bb.DiagonalLength
    seg = Part.LineSegment(c - axis * half, c + axis * half).toShape()
    d = solid.distToShape(seg)[0]
    if d < 1e-9:
        # the axis runs through the cam: how deep, from the nearest point of the cam's side faces
        return -_sides(cam, solid)[0].distToShape(seg)[0] - r
    return d - r


def slide_axis(asm, comp):
    """The direction the component's own mates let it slide (a Concentric/Slider to another
    component), or None."""
    for j in ac.joint_group(asm).Group:
        if getattr(j, "JointType", None) not in ("Slider", "Cylindrical") or getattr(j, "Suppressed", False):
            continue
        for r in (getattr(j, "Reference1", None), getattr(j, "Reference2", None)):
            if r and r[0] is comp:
                for sub in r[1]:
                    g = ac.geometry(ac.element(comp, sub))
                    if g is not None and g[0] in ("axis", "line"):
                        return V(g[2]).normalize()
    return None


def _held(asm, group):
    """What the mates of these components with others leave them, moved as one: ([directions they cannot go in],
    [(point, direction) of the axes they can turn about], [directions they can only turn about], the others) or None
    when there is a mate that this does not know."""
    square, pivots, about, others = [], [], [], []
    for j in ac.mates(asm):
        refs = [r for r in (getattr(j, "Reference1", None), getattr(j, "Reference2", None)) if r and r[0] is not None and r[1]]
        mine = [r for r in refs if r[0] in group]
        kind = ac.mate_type(j)
        if len(refs) != 2 or len(mine) != 1 or kind == KIND or kind in ac.LIMITS or getattr(j, "Suppressed", False) \
                or ac.mate_error(j):
            continue
        its = refs[1] if refs[0] is mine[0] else refs[0]
        if its[0] not in others:
            others.append(its[0])
        if kind == "Lock":
            square += [V(1, 0, 0), V(0, 1, 0), V(0, 0, 1)]
            about += square[-3:]
            continue
        g, h = (ac.geometry(ac.element(r[0], r[1][0])) for r in (mine[0], its))
        if g is None or h is None:
            return None
        flat, long = g[0] == h[0] == "plane", all(x[0] in ("axis", "line") for x in (g, h))
        if kind in ("Coincident", "Distance") and flat:
            square.append(V(g[2]).normalize())
            about.append(square[-1])
        elif long and kind in ("Concentric", "Coincident", "Hinge"):
            d = V(g[2]).normalize()
            a = d.cross(V(1, 0, 0) if abs(d.x) < 0.7 else V(0, 1, 0)).normalize()
            square += [a, d.cross(a)] + ([d] if kind == "Hinge" else [])
            about.append(d)
            if not getattr(j, ac.LOCK_PROP, False) and getattr(j, "JointType", "") != "Slider":
                pivots.append((V(g[1]), d))
            else:
                about += [a, d]     # no turn at all
        elif kind == "Parallel" and (flat or long):
            about.append(V(g[2]).normalize())
        else:
            return None
    return square, pivots, about, others


def _toward(joint):
    """The way from the follower to the cam."""
    import Part
    cam, fol = refs_of(joint)
    s, kind = ac.element(*fol), follower_kind(fol)
    if kind == "plane":
        return _plane_of(s)[1]
    p = V(s.Point) if kind == "point" else V(ac.geometry(s)[1])
    to = _cam_solid(cam, path_of(joint)).CenterOfMass - p
    if kind == "roller":
        d = V(ac.geometry(s)[2]).normalize()
        to = to - d * to.dot(d)
    return to.normalize() if to.Length > 1e-9 else V(1, 0, 0)


def _moves(joint, held):
    """The motions that these mates leave, along the faces and bores first, then about a pivot: (a function of one
    length, how fast the gap can change with it)."""
    square, pivots, about, _others = held
    base = []
    for n in square:
        for b in base:
            n = n - b * n.dot(b)
        if n.Length > 1e-4:
            base.append(V(n).normalize())
    if len(base) == 2:
        d = base[0].cross(base[1])
        yield (lambda t: App.Placement(d * t, App.Rotation())), 1.0
    elif len(base) == 1:
        to = _toward(joint)
        to = to - base[0] * to.dot(base[0])
        if to.Length > 0.05:
            to.normalize()
            yield (lambda t: App.Placement(to * t, App.Rotation())), 1.0
    if pivots and (len(base) == 3 or len(base) == 2):
        at, d = pivots[0]
        if all(n.cross(d).Length < 1e-6 for n in about) and \
                all((p - at).cross(d).Length < 1e-4 for p, _d in pivots):
            cam, fol = refs_of(joint)
            s, kind = ac.element(*fol), follower_kind(fol)
            q = V(s.Point) if kind == "point" else V(ac.geometry(s)[1]) if kind == "roller" else V(s.CenterOfMass)
            arm = (q - at).cross(d).Length
            if arm > 1e-3:
                box = _cam_solid(cam, path_of(joint)).BoundBox
                speed = 1.0 if kind != "plane" else max(1.0, (box.DiagonalLength + (box.Center - at).Length) / arm)
                yield (lambda t: App.Placement(V(), App.Rotation(d, math.degrees(t / arm)), at)
                       if abs(t) <= math.pi * arm else None), speed


def _nearest(f, gap0, reach, speed=1.0, steps=64):
    """The motion's smallest length at which the follower touches, or None. speed: the gap changes by no more than
    this for each mm of it, so that a wide gap is crossed in one step."""
    best, least = None, reach / steps
    ways = sorted((1, -1), key=lambda sign: abs(f(sign * least * 0.01) or 0.0))
    for sign in ways:
        t, gap, far = 0.0, gap0, reach if best is None else abs(best)
        while t < far:
            to = min(t + max(least, abs(gap) / speed), far)
            now = f(sign * to)
            if now is None:
                break
            if abs(now) < 1e-9 or (now < 0) != (gap < 0):
                best = sign * to if abs(now) < 1e-9 else _root(f, sign * t, sign * to)
                break
            t, gap = to, now
    return best


def _guided(asm, joint, fixed, gap0):
    """The follower on its cam the way its mates leave it, together with the arm it is on. False when they leave none."""
    cam, fol = refs_of(joint)
    group = [fol[0]]
    box, at = _cam_solid(cam, path_of(joint)).BoundBox, ac.element(*fol).BoundBox.Center
    reach = box.DiagonalLength + (at - box.Center).Length + 1.0     # as far as the cam is
    while len(group) < 6:
        held = _held(asm, group)
        if held is None or not held[0]:
            return False
        for move, speed in _moves(joint, held):
            f = lambda t: None if move(t) is None else _gap(joint, move(t))
            straight = speed == 1.0 and follower_kind(fol) == "plane" and move(1.0).Rotation.isSame(App.Rotation(), 1e-12)
            if straight:        # a flat face moved straight: worked out at once
                rate = move(1.0).Base.dot(_plane_of(ac.element(*fol))[1])
                best = gap0 / rate if abs(rate) > 1e-6 and abs(gap0 / rate) <= reach else None
            else:
                best = _nearest(f, gap0, reach, speed)
            if best is not None:
                for comp in group:
                    comp.Placement = move(best).multiply(comp.Placement)
                return True
        more = [c for c in held[3] if c not in fixed and c is not cam[0] and c not in group and c in ac.components(asm)]
        if not more:
            return False
        group += more
    return False


def _root(f, lo, hi, n=60):
    """Where f is 0 between lo and hi (false position, halving when one end stays)."""
    flo, fhi = f(lo), f(hi)
    if (flo < 0) == (fhi < 0):
        return lo if abs(flo) < abs(fhi) else hi
    side = 0
    for i in range(n):
        mid = (lo * fhi - hi * flo) / (fhi - flo) if i % 4 != 3 else (lo + hi) / 2.0
        fm = f(mid)
        if abs(fm) < 1e-10 or abs(hi - lo) < 1e-12:
            return mid
        if (fm < 0) == (flo < 0):
            lo, flo = mid, fm
            fhi = fhi / 2.0 if side == 1 else fhi
            side = 1
        else:
            hi, fhi = mid, fm
            flo = flo / 2.0 if side == -1 else flo
            side = -1
    return (lo + hi) / 2.0


def touch(asm, joint, fixed):
    cam, fol = refs_of(joint)
    comp = fol[0]
    if comp in fixed:
        return False
    gap0 = _gap(joint)
    if abs(gap0) < 1e-6:
        return False
    if _guided(asm, joint, fixed, gap0):
        return True
    d = slide_axis(asm, comp)
    if d is not None:
        bb = _cam_solid(cam, path_of(joint)).BoundBox
        at = ac.element(*fol)
        kind = follower_kind(fol)
        at = V(at.Point) if kind == "point" else _plane_of(at)[0] if kind == "plane" else V(ac.geometry(at)[1])
        reach = bb.DiagonalLength + (at - bb.Center).Length + 1.0     # as far as the cam is
        f = lambda t: _gap(joint, d * t)
        best = _nearest(f, gap0, reach)
        if best is None:
            return False
        shift = d * best
    elif follower_kind(fol) == "plane":
        shift = _plane_of(ac.element(*fol))[1] * gap0     # straight on along its normal: the face meets the cam
    else:
        import Part
        s = ac.element(*fol)
        solid = _cam_solid(cam, path_of(joint))
        side, axis, _lo, _hi = _sides(cam, solid)
        p = V(s.Point) if follower_kind(fol) == "point" else V(ac.geometry(s)[1])
        if axis is not None:
            p = p + axis * (_cam_middle(solid, axis) - p.dot(axis))
        n = V(side.distToShape(Part.Vertex(p))[1][0][0]) - p
        n = n - axis * n.dot(axis) if axis is not None else n
        n = n.normalize() if n.Length > 1e-9 else _toward(joint)
        reach = solid.BoundBox.DiagonalLength + abs(gap0) + 1.0
        best = _nearest(lambda t: _gap(joint, n * t), gap0, reach)
        if best is None:
            return False
        shift = n * best
    comp.Placement = App.Placement(comp.Placement.Base + shift, comp.Placement.Rotation)
    return True


def follow(asm):
    """After a solve or a drag step: each follower back on its cam. True when one moved."""
    fixed = set(ac.grounded(asm))
    moved = False
    for joint in cams(asm):
        try:
            moved |= touch(asm, joint, fixed)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: cam: %s\n" % error)
    return moved


def follow_frames(asm, frames, n):
    """A motion study's frames with each cam follower back on its cam (FreeCAD's simulation moves
    only its own joints). frames: the study's held frames ({component: placement} per frame) or
    None (FreeCAD's own frames, read with updateForFrame). None when there is no cam."""
    if not cams(asm):
        return None
    comps = ac.components(asm)
    start = {c.Name: App.Placement(c.Placement) for c in comps}
    if not frames:
        frames = []
        for k in range(n):
            try:
                asm.updateForFrame(k)
            except Exception:
                break
            frames.append({c.Name: App.Placement(c.Placement) for c in comps})
    out = []
    try:
        for frame in frames:
            for c in comps:
                if c.Name in frame:
                    c.Placement = frame[c.Name]
            for _ in range(3):
                if not follow(asm):
                    break
            out.append({c.Name: App.Placement(c.Placement) for c in comps})
    finally:
        for c in comps:
            c.Placement = start[c.Name]
    return out


def holds(joint, tol=1e-3):
    try:
        return abs(_gap(joint)) < tol * 10
    except Exception:
        return True


def is_cam_shape(s):
    return s.ShapeType == "Face" and s.Surface.TypeId != "Part::GeomPlane"


def follower_shape(s):
    if s.ShapeType == "Vertex" or _flat(s):
        return True
    g = ac.geometry(s)
    return g is not None and g[0] == "axis" and len(g) > 3 and g[3] > 0
