# SPDX-License-Identifier: LGPL-2.1-or-later
"""gapfilletrev-050: Face Fillet between faces that do not meet, on round parts.

SolidWorks' Face Fillet rounds two faces that do not touch: the round takes the place of whatever
lies between them (a chamfer, a small face, a groove), touching both faces. On a shaft, picking the
end face and the cylinder rounds the end over its chamfer; at a shoulder, the floor and the boss's
side are rounded over a filler. FreeWorks (filletkinds.gap_fillet) did this only for two FLAT
faces and refused round parts: "Faces that do not meet can only be rounded here when both are flat".

With this on, when the two faces turn about one axis with straight lines in their section (flat
faces square to the axis, cylinders, cones round that axis), the round is worked out in the section
through the axis, as for flat faces (outside corner: material taken off; inside corner: added), and
turned round the axis: all the way when both faces go all round, else over their common angle.
Two flat faces go to the old code as before; anything else is refused with the old message.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/GapFilletRevolved (bool; read at start-up).
filletkinds.py is not edited: gap_fillet is wrapped at start-up (filletkinds._face_fillet looks it up at each call).
"""
import math

import FreeCAD as App
from .facemerge import tidy

PARAM = "GapFilletRevolved"
ORIGINAL = {}
FAR = 1e4
V = App.Vector


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- the section (plain 2D math)
def _meet(pa, na, pb, nb, oa=0.0, ob=0.0):
    """Where the line n.(x - p) = o of a meets that of b."""
    det = na[0] * nb[1] - na[1] * nb[0]
    if abs(det) < 1e-12:
        raise RuntimeError("The two faces are parallel: use Full Round Fillet")
    ka = na[0] * pa[0] + na[1] * pa[1] + oa
    kb = nb[0] * pb[0] + nb[1] * pb[1] + ob
    return ((ka * nb[1] - kb * na[1]) / det, (na[0] * kb - nb[0] * ka) / det)


def section(face1, face2, r):
    """face1 / face2: (point, inward unit normal, (end a, end b)) of each face's line in the section.
    {"convex": outside corner (take off) or inside (add), "c": the round's centre, "x": the sharp corner the two
    lines make, "t1", "t2": the touch points}. Raises when the touch point is off a face (radius too large)."""
    (p1, n1, s1), (p2, n2, s2) = face1, face2
    # outside corner: face 2 lies on the material side of face 1's line (as filletkinds.gap_fillet: behind its plane)
    mid2 = (0.5 * (s2[0][0] + s2[1][0]), 0.5 * (s2[0][1] + s2[1][1]))
    convex = n1[0] * (mid2[0] - p1[0]) + n1[1] * (mid2[1] - p1[1]) > 0
    s = 1.0 if convex else -1.0
    c = _meet(p1, n1, p2, n2, s * r, s * r)
    x = _meet(p1, n1, p2, n2)
    t1 = (c[0] - n1[0] * s * r, c[1] - n1[1] * s * r)
    t2 = (c[0] - n2[0] * s * r, c[1] - n2[1] * s * r)
    for t, (a, b) in ((t1, s1), (t2, s2)):
        dx, dy = b[0] - a[0], b[1] - a[1]
        u = ((t[0] - a[0]) * dx + (t[1] - a[1]) * dy) / (dx * dx + dy * dy)
        if u < -1e-6 or u > 1 + 1e-6:
            raise RuntimeError("The radius is too large: the round would touch a face beyond the ones picked")
    return {"convex": convex, "c": c, "x": x, "t1": t1, "t2": t2, "r": r}


def spandrel_centroid(r):
    """How far a corner piece (a square corner less its quarter round) has its centroid from each side."""
    return r * (10 - 3 * math.pi) / (12 - 3 * math.pi)


# --------------------------------------------------------------------------- the part
def _axis_of(faces):
    axis = None
    for f in faces:
        t = type(f.Surface).__name__
        if t in ("Cylinder", "Cone"):
            a = V(f.Surface.Axis)
            a.normalize()
            p = V(f.Surface.Center) if t == "Cylinder" else V(f.Surface.Apex)
            if axis is None:
                axis = (p, a)
            else:
                if abs(abs(a.dot(axis[1])) - 1.0) > 1e-7:
                    return None
                off = p - axis[0]
                if (off - axis[1] * off.dot(axis[1])).Length > 1e-6:
                    return None
        elif t != "Plane":
            return None
    if axis is None:
        return None
    for f in faces:
        if type(f.Surface).__name__ == "Plane" and abs(abs(f.normalAt(0, 0).dot(axis[1])) - 1.0) > 1e-7:
            return None
    return axis


def _point_on(face, axis):
    """A point inside the face, off the axis (a disc's middle is on it: no section direction there)."""
    A, a = axis
    u0, u1, v0, v1 = face.ParameterRange
    steps = (0.5, 0.25, 0.75, 0.1, 0.9, 0.4, 0.6, 0.05, 0.95)
    for fu in steps:
        for fv in steps:
            p = face.valueAt(u0 + (u1 - u0) * fu, v0 + (v1 - v0) * fv)
            off = (p - A) - a * (p - A).dot(a)
            if off.Length > 1e-6 and face.isInside(p, 1e-6, False):
                return p
    return None


def _line_in(face, frame, base):
    """The face's line in the section half-plane: (point, inward normal, (end a, end b)) in 2D, or None."""
    import Part
    A, a, e, nh = frame
    sec = face.section(Part.Plane(A, nh).toShape(-FAR, FAR, -FAR, FAR))
    best = None
    for ed in sec.Edges:
        if "Line" not in ed.Curve.TypeId:
            continue
        a0, a1 = ed.Vertexes[0].Point, ed.Vertexes[-1].Point
        x0, x1 = (a0 - A).dot(e), (a1 - A).dot(e)
        if max(x0, x1) <= 1e-9:
            continue
        if x0 > x1:
            a0, a1, x0, x1 = a1, a0, x1, x0
        if x0 < 0:
            a0 = a0 + (a1 - a0) * (-x0 / (x1 - x0))
        if best is None or (a1 - a0).Length > (best[1] - best[0]).Length:
            best = (a0, a1)
    if best is None or (best[1] - best[0]).Length < 1e-9:
        return None
    q0, q1 = best
    mid = (q0 + q1) * 0.5
    d2 = ((q1 - q0).dot(e), (q1 - q0).dot(a))
    ln = math.hypot(*d2)
    n2 = (-d2[1] / ln, d2[0] / ln)
    if not base.isInside(mid + (e * n2[0] + a * n2[1]) * 1e-3, 1e-7, True):
        n2 = (-n2[0], -n2[1])

    def two(p):
        return ((p - A).dot(e), (p - A).dot(a))
    return two(mid), n2, (two(q0), two(q1))


def _span(face, frame, seg):
    """(start angle from e, sweep) in degrees of the face round the axis (Pappus: a full turn's area)."""
    A, a, e, nh = frame
    (x0, y0), (x1, y1) = seg
    full = 2.0 * math.pi * math.hypot(x1 - x0, y1 - y0) * 0.5 * (x0 + x1)
    if full <= 1e-12 or face.Area >= 0.999 * full:
        return 0.0, 360.0
    sweep = 360.0 * face.Area / full
    angs = []
    for v in face.Vertexes:
        d = v.Point - A
        x, y = d.dot(e), d.dot(nh)
        if math.hypot(x, y) > 1e-9:
            angs.append(math.degrees(math.atan2(y, x)))
    for start in sorted(angs):
        if start <= 1e-6 and start + sweep >= -1e-6:
            return start, sweep
    return (min(angs) if angs else 0.0), sweep


def _turn(shape, A, a, start, sweep):
    pieces = list(shape.Faces)
    if not pieces:
        return None
    out = []
    for f in pieces:
        if abs(start) > 1e-9:
            f.rotate(A, a, start)
        out.append(f.revolve(A, a, sweep))
    return out[0] if len(out) == 1 else out[0].fuse(out[1:])


def revolved(base, f1, f2, r):
    """The round between two turned faces that do not meet; None when they are not such faces."""
    import Part
    axis = _axis_of((f1, f2))
    if axis is None:
        return None
    A, a = axis
    P = _point_on(f1, axis) or _point_on(f2, axis)
    if P is None:
        return None
    e = (P - A) - a * (P - A).dot(a)
    if e.Length < 1e-9:
        return None
    e.normalize()
    nh = a.cross(e)
    nh.normalize()
    frame = (A, a, e, nh)
    l1, l2 = _line_in(f1, frame, base), _line_in(f2, frame, base)
    if l1 is None or l2 is None:
        return None
    sec = section(l1, l2, r)
    sp1, sp2 = _span(f1, frame, l1[2]), _span(f2, frame, l2[2])
    if abs(sp1[1] - sp2[1]) > 1e-3 or (sp1[1] < 360.0 and abs(sp1[0] - sp2[0]) > 1e-3):
        raise RuntimeError("The two faces do not run alongside each other")
    start, sweep = sp1

    def p3(q):
        return A + e * q[0] + a * q[1]
    quad = Part.Face(Part.makePolygon([p3(q) for q in (sec["c"], sec["t1"], sec["x"], sec["t2"], sec["c"])]))
    disc = Part.Face(Part.Wire(Part.makeCircle(r, p3(sec["c"]), nh)))
    keep2d = quad.common(disc) if sec["convex"] else quad.cut(disc)
    region = _turn(quad, A, a, start, sweep)
    keep = _turn(keep2d, A, a, start, sweep)
    out = base.cut(region)
    if keep is not None:
        out = out.fuse(keep)
    try:
        clean = tidy(out)
        if clean.isValid():
            out = clean
    except Exception:
        pass
    if not out.isValid() or not out.Solids:
        raise RuntimeError("The faces could not be rounded across the gap")
    if len(out.Solids) == 1:
        out = out.Solids[0]
    return out


def gap_fillet(base, set1, set2, r):
    flat = len(set1) == 1 and len(set2) == 1 and all(type(f.Surface).__name__ == "Plane" for f in (set1[0], set2[0]))
    if flat or len(set1) != 1 or len(set2) != 1:
        return ORIGINAL["gap_fillet"](base, set1, set2, r)
    out = revolved(base, set1[0], set2[0], r)
    if out is None:
        return ORIGINAL["gap_fillet"](base, set1, set2, r)      # its own message
    return out


def install():
    """Wrap filletkinds.gap_fillet; True when on."""
    if not enabled():
        return False
    from . import filletkinds
    if filletkinds.gap_fillet is not gap_fillet:
        ORIGINAL.setdefault("gap_fillet", filletkinds.gap_fillet)
        filletkinds.gap_fillet = gap_fillet
    return True
