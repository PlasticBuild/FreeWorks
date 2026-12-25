# SPDX-License-Identifier: LGPL-2.1-or-later
"""fullroundrev-050: Full Round fillet on round parts (a tube's rim, a disc's edge, a boss's lip).

SolidWorks' Full Round fillet takes any side / center / side faces: on a tube, picking the outside,
the end face and the inside rounds the rim into a half torus; on a disc, top, rim and bottom round
its edge. FreeWorks' full round (filletkinds.full_round) worked only with three FLAT faces running
the same way (a straight rib) and refused round parts: "Full Round fillet here needs flat side and
center faces".

With this on, when the three faces are not all flat but are all turned about one axis with straight
lines in their section (flat faces square to the axis, cylinders, cones round that axis), the round
is worked out in the section through the axis, as for a rib, and turned round the axis (all the way
for a full rim, or over the center face's own angle). Three flat faces still go to the rib case as
before; anything else is still refused with the same message.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/FullRoundRevolved (bool; read at start-up).
filletkinds.py is not edited: its full_round is wrapped at start-up (filletkinds._full_round looks it up at each call).
"""
import math

import FreeCAD as App
from .facemerge import tidy

PARAM = "FullRoundRevolved"
ORIGINAL = {}
FAR = 1e4
V = App.Vector


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- the section (plain 2D math)
def _solve3(m, k):
    """3 x 3 linear system by Cramer's rule."""
    def det(a):
        return (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))
    d = det(m)
    if abs(d) < 1e-12:
        raise RuntimeError("The side faces are the same line in the section")
    out = []
    for i in range(3):
        mi = [row[:] for row in m]
        for j in range(3):
            mi[j][i] = k[j]
        out.append(det(mi) / d)
    return out


def _meet(pa, na, pb, nb):
    """Where line a (point, normal) meets line b."""
    det = na[0] * nb[1] - na[1] * nb[0]
    if abs(det) < 1e-12:
        raise RuntimeError("A side face runs parallel to the center face")
    ka = na[0] * pa[0] + na[1] * pa[1]
    kb = nb[0] * pb[0] + nb[1] * pb[1]
    return ((ka * nb[1] - kb * na[1]) / det, (na[0] * kb - nb[0] * ka) / det)


def section(side1, center, side2):
    """side1 / center / side2: (point, inward unit normal) of each face's line in the section (2D).
    The circle touching all three: {"c": centre, "r": radius, "s": +1 rib (material inside, cut) or -1
    slot end (filled), "k1", "k2": the side lines' corners with the center line, "t1", "t2": the touch points
    on the side lines}."""
    (p1, n1), (pc, nc), (p2, n2) = side1, center, side2
    s = 1.0 if n1[0] * (p2[0] - p1[0]) + n1[1] * (p2[1] - p1[1]) > 0 else -1.0
    rows, k = [], []
    for p, n in ((p1, n1), (p2, n2), (pc, nc)):
        rows.append([n[0], n[1], -s])           # n.(c - p) = s r
        k.append(n[0] * p[0] + n[1] * p[1])
    cx, cy, r = _solve3(rows, k)
    if r <= 1e-9:
        raise RuntimeError("Full round fillet: no round touches the three faces")
    t1 = (cx - n1[0] * s * r, cy - n1[1] * s * r)
    t2 = (cx - n2[0] * s * r, cy - n2[1] * s * r)
    return {"c": (cx, cy), "r": r, "s": s, "k1": _meet(p1, n1, pc, nc), "k2": _meet(p2, n2, pc, nc), "t1": t1, "t2": t2}


def corner_area(r):
    """The section area a full round takes off a square-cornered rib end: (2 - pi/2) r^2."""
    return (2.0 - math.pi / 2.0) * r * r


# --------------------------------------------------------------------------- the part
def _axis_of(faces):
    """The common axis (point, unit direction) of the faces, or None. Planes must be square to it."""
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
        if type(f.Surface).__name__ == "Plane":
            n = f.normalAt(0, 0)
            if abs(abs(n.dot(axis[1])) - 1.0) > 1e-7:
                return None
    return axis


def _point_on(face):
    u0, u1, v0, v1 = face.ParameterRange
    steps = (0.5, 0.25, 0.75, 0.1, 0.9, 0.4, 0.6, 0.05, 0.95)       # the middle first; a ring's middle is its hole
    for fu in steps:
        for fv in steps:
            p = face.valueAt(u0 + (u1 - u0) * fu, v0 + (v1 - v0) * fv)
            if face.isInside(p, 1e-6, False):
                return p
    return face.valueAt(0.5 * (u0 + u1), 0.5 * (v0 + v1))


def _line_in(face, frame, base):
    """The face's line in the section half-plane: (point2d, inward normal2d)."""
    import Part
    A, a, e, nh = frame
    cut = Part.Plane(A, nh).toShape(-FAR, FAR, -FAR, FAR)
    sec = face.section(cut)
    best = None
    for ed in sec.Edges:
        if "Line" not in ed.Curve.TypeId:
            continue
        a0, a1 = ed.Vertexes[0].Point, ed.Vertexes[-1].Point
        x0, x1 = (a0 - A).dot(e), (a1 - A).dot(e)
        if max(x0, x1) <= 1e-9:
            continue                    # the other half of the section
        if x0 > x1:
            a0, a1, x0, x1 = a1, a0, x1, x0
        if x0 < 0:                      # a disc's face runs across the axis: only its e side
            a0 = a0 + (a1 - a0) * (-x0 / (x1 - x0))
        piece = (a1 - a0).Length
        if best is None or piece > best[2]:
            best = (a0, a1, piece)
    if best is None or best[2] < 1e-9:
        return None
    q0, q1 = best[0], best[1]
    mid = (q0 + q1) * 0.5
    d2 = ((q1 - q0).dot(e), (q1 - q0).dot(a))
    ln = math.hypot(*d2)
    n2 = (-d2[1] / ln, d2[0] / ln)
    n3 = e * n2[0] + a * n2[1]
    if not base.isInside(mid + n3 * 1e-3, 1e-7, True):
        n2 = (-n2[0], -n2[1])
    return ((mid - A).dot(e), (mid - A).dot(a)), n2


def _span(center, frame, rho_len):
    """(start angle from e, sweep) in degrees of the center face round the axis."""
    A, a, e, nh = frame
    full = 2.0 * math.pi * rho_len
    if full <= 1e-12 or center.Area >= 0.999 * full:
        return 0.0, 360.0
    sweep = 360.0 * center.Area / full
    angs = []
    for v in center.Vertexes:
        d = v.Point - A
        x, y = d.dot(e), d.dot(nh)
        if math.hypot(x, y) > 1e-9:
            angs.append(math.degrees(math.atan2(y, x)))
    for start in sorted(angs):
        if start <= 1e-6 and start + sweep >= -1e-6:      # the section (angle 0) inside [start, start + sweep]
            return start, sweep
    return (min(angs) if angs else 0.0), sweep


def revolved(base, side1, center, side2):
    """The full round on faces turned about one axis; None when they are not such faces."""
    import Part
    axis = _axis_of((side1, center, side2))
    if axis is None:
        return None
    A, a = axis
    P = _point_on(center)
    e = (P - A) - a * (P - A).dot(a)
    if e.Length < 1e-9:
        return None
    e.normalize()
    nh = a.cross(e)
    nh.normalize()
    frame = (A, a, e, nh)
    lines = [_line_in(f, frame, base) for f in (side1, center, side2)]
    if any(x is None for x in lines):
        return None
    sec = section(lines[0], lines[1], lines[2])

    def p3(q):
        return A + e * q[0] + a * q[1]
    r = sec["r"]
    poly = Part.Face(Part.makePolygon([p3(sec["t1"]), p3(sec["k1"]), p3(sec["k2"]), p3(sec["t2"]), p3(sec["t1"])]))
    disc = Part.Face(Part.Wire(Part.makeCircle(r, p3(sec["c"]), nh)))
    profile = poly.cut(disc)
    if not profile.Faces:
        raise RuntimeError("Full round fillet: the section came out empty")
    pieces = list(profile.Faces)          # the two corners: a rect minus the circle falls in two
    # the center face's angle round the axis: its section length times 2 pi rho (Pappus) is a full turn
    q0, q1 = sec["k1"], sec["k2"]
    rho_len = math.hypot(q1[0] - q0[0], q1[1] - q0[1]) * 0.5 * (q0[0] + q1[0])
    start, sweep = _span(center, frame, rho_len)
    if abs(start) > 1e-9:
        for f in pieces:
            f.rotate(A, a, start)
    solids = [f.revolve(A, a, sweep) for f in pieces]
    removed = solids[0] if len(solids) == 1 else solids[0].fuse(solids[1:])
    result = base.cut(removed) if sec["s"] > 0 else base.fuse(removed)
    try:
        result = tidy(result)
    except Exception:
        pass
    if len(result.Solids) == 1:
        result = result.Solids[0]
    return result, removed


def _planar(face):
    return type(face.Surface).__name__ == "Plane"


def full_round(base, side1, center, side2):
    if all(_planar(f) for f in (side1, center, side2)):
        return ORIGINAL["full_round"](base, side1, center, side2)
    out = revolved(base, side1, center, side2)
    if out is None:
        return ORIGINAL["full_round"](base, side1, center, side2)     # its own message
    return out


def install():
    """Wrap filletkinds.full_round; True when on."""
    if not enabled():
        return False
    from . import filletkinds
    if filletkinds.full_round is not full_round:
        ORIGINAL.setdefault("full_round", filletkinds.full_round)
        filletkinds.full_round = full_round
    return True
