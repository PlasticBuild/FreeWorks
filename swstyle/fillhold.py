# SPDX-License-Identifier: LGPL-2.1-or-later
"""Filled Surface: a patch that really meets its neighbours the way the Edge settings ask.

OpenCascade's plate gives up the tangency without a word where the faces round the opening carry on steeply (a
cylinder's end, a cone, a boss): the patch comes back flat, or up to 20 degrees off. Here every patch is measured
along its held edges.
- Tangent: when the patch is off, it is domed out through a point over the middle of the opening, at the height that
  holds the edges best.
- Curvature: points on the neighbours' own surfaces, a little way past the edges, bend the patch the way they bend.
  It is taken only when it stays near the opening, stays tangent and bends more like them than the Tangent patch.
- Edges that cannot be held (two walls that meet in a sharp corner have no tangent plane in common there) are only
  touched, and the page says so.
"""

from math import degrees

import FreeCAD as App
import Part

V = App.Vector
GOOD = 0.5                          # degrees: a patch this close to tangent is taken
HELD = 3.0                          # degrees: past this the edge counts as not held
RINGS = ((0.08, 0.16), (0.08,))     # of the points past the edges for Curvature, in parts of the opening's size
HEIGHTS = (0.7, 0.9, 0.5, 0.3)      # of the point over the opening, in parts of the opening's reach
ENDS = 0.06                         # the part of an edge at each end that is not measured (corners)


class Patch:
    """A patch and how it meets its neighbours. off: for every edge (the usual angle to the neighbour, the largest
    one) in degrees, None where the edge only has Contact. Beside a sharp corner the patch can leave the tangent
    while it holds the rest of the edge."""

    def __init__(self, face, off, dome=None):
        self.face, self.off, self.dome = face, off, dome

    @property
    def worst(self):
        return max([a[1] for a in self.off if a is not None] or [0.0])

    @property
    def score(self):
        return max([a[0] for a in self.off if a is not None] or [0.0]) + 0.1 * self.worst

    @property
    def loose(self):
        """The edges the patch does not hold."""
        return [i for i, a in enumerate(self.off) if a is not None and a[0] > HELD]


def _away(face, edge, t):
    """At the edge's parameter t: the direction in the face, square to the edge, that leads off the face."""
    from . import surfacefeatures as surf
    return surf._out_at(face, edge, t)


def off_by(face, edge, owner, turn=False, count=7):
    """(the middle one, the largest) of the angles along the edge between the patch and the face it is held to, in
    degrees. A patch that folds back over the face is 180 degrees off; turned to the other side (Reverse surface) that
    is what it does."""
    first, last = edge.FirstParameter, edge.LastParameter
    angles = []
    for k in range(count):
        t = first + (last - first) * (ENDS + (1.0 - 2.0 * ENDS) * (k + 0.5) / count)
        try:
            angle = degrees((_away(face, edge, t) * -1).getAngle(_away(owner, edge, t)))
        except Exception:
            continue            # a point of the edge where one of the two has no direction (a cone's tip)
        angles.append(min(angle, 180.0 - angle) if turn else angle)
    angles.sort()
    return (angles[len(angles) // 2], angles[-1]) if angles else (0.0, 0.0)


def measured(face, edges, owners, levels, dome=None, turn=False):
    return Patch(face, [off_by(face, e, f, turn) if lv and f is not None else None
                        for e, f, lv in zip(edges, owners, levels)], dome)


def _over(edges, owners, levels):
    """(the middle of the held edges, the way their faces carry on past them, the opening's reach), or None when the
    faces lean every way (a flat flange): the patch has no side to dome to."""
    aims, rim = V(), []
    for e, f, lv in zip(edges, owners, levels):
        if not lv or f is None:
            continue
        for k in (0.125, 0.375, 0.625, 0.875):
            t = e.FirstParameter + k * (e.LastParameter - e.FirstParameter)
            try:
                aims += _away(f, e, t) * e.Length
            except Exception:
                continue
            rim.append((e.valueAt(t), e.Length))
    if len(rim) < 3:
        return None
    weight = sum(w for _p, w in rim)
    aim = aims * (1.0 / weight)
    if aim.Length < 0.3:
        return None
    middle = V()
    for p, w in rim:
        middle += p * (w / weight)
    return middle, V(aim).normalize(), sum((p - middle).Length * w for p, w in rim) / weight


def _size(edges):
    return Part.Compound(list(edges)).BoundBox.DiagonalLength


def _bounded(face, edges):
    """The patch stays near its opening. (Points beside the rim can make the plate shoot up to hundreds of metres.)"""
    middle, reach = Part.Compound(list(edges)).BoundBox.Center, _size(edges)
    if not face.isValid() or face.Area > 8.0 * reach * reach:
        return False
    u0, u1, v0, v1 = face.ParameterRange
    for i in range(1, 10):
        for j in range(1, 10):
            p = face.valueAt(u0 + (u1 - u0) * i / 10.0, v0 + (v1 - v0) * j / 10.0)
            if (p - middle).Length > 1.5 * reach and face.isInside(p, 1e-6, True):
                return False
    return True


def tangent(plate, edges, owners, levels, light, turn=False, domes=True):
    """The best patch tangent to its held edges, or None. plate(points, light): OpenCascade's patch through the
    points, or None. light: Optimize surface asks for a light patch, but it has to hold the edges first.
    turn: dome to the other side. domes: a point over the opening may be added."""
    best = None
    weights = (True, False) if light else (False,)

    def tried(top, coarse):
        nonlocal best
        face = plate([] if top is None else [top], coarse)
        if face is None or not _bounded(face, edges):
            return False
        made = measured(face, edges, owners, levels, top, turn)
        if best is None or made.score < best.score - 1e-3:
            best = made
        return best.worst <= GOOD
    if not turn and any(tried(None, coarse) for coarse in weights):
        return best
    over = _over(edges, owners, levels) if domes else None
    if over is None:
        return best
    middle, aim, reach = over
    for height in HEIGHTS:          # a light patch seldom holds a dome
        if tried(middle + aim * ((-height if turn else height) * reach), False):
            break
    return best


def _bend(face, edge, t, way):
    """(the normal curvature of the face at the edge's parameter t, across the edge, its normal there)."""
    s = face.Surface
    u, v = s.parameter(edge.valueAt(t))
    su, sv = s.getDN(u, v, 1, 0), s.getDN(u, v, 0, 1)
    e, f, g = su.dot(su), su.dot(sv), sv.dot(sv)
    a, b = way.dot(su), way.dot(sv)
    det = e * g - f * f
    x, y = (a * g - b * f) / det, (b * e - a * f) / det
    n = su.cross(sv).normalize()
    step = su * x + sv * y
    return (n.dot(s.getDN(u, v, 2, 0)) * x * x + 2.0 * n.dot(s.getDN(u, v, 1, 1)) * x * y +
            n.dot(s.getDN(u, v, 0, 2)) * y * y) / step.dot(step), n


def bends_off(face, edges, owners, levels, size, count=5):
    """The largest difference between the bending of the patch and of its neighbours across the Curvature edges, in
    parts of a curve as round as the opening is wide."""
    worst = 0.0
    for e, f, lv in zip(edges, owners, levels):
        if lv < 2 or f is None:
            continue
        for k in range(count):
            t = e.FirstParameter + (e.LastParameter - e.FirstParameter) * (ENDS + (1.0 - 2.0 * ENDS) * (k + 0.5) / count)
            try:
                way = _away(f, e, t)
                (a, n), (b, m) = _bend(f, e, t, way), _bend(face, e, t, way)
            except Exception:
                continue
            worst = max(worst, abs(a - (b if n.dot(m) > 0 else -b)) * 0.5 * size)
    return worst


def _past(edges, owners, levels, size, part):
    """Points past the Curvature edges, on their neighbours' own surfaces."""
    out = []
    for e, f, lv in zip(edges, owners, levels):
        if lv < 2 or f is None:
            continue
        count = max(6, int(10.0 * e.Length / size))
        for i in range(count):
            t = e.FirstParameter + (e.LastParameter - e.FirstParameter) * (i + 0.5) / count
            try:
                p = e.valueAt(t)
                q = f.Surface.value(*f.Surface.parameter(p + _away(f, e, t) * (size * part)))
            except Exception:
                continue
            if (q - p).Length > 0.25 * size * part and not f.isInside(q, size * 1e-4, True):
                out.append(q)       # a point back on the face itself (a surface that ends at the edge) is no way on
    return out


def curved(plate, edges, owners, levels, held, light):
    """The patch that also bends the way its Curvature edges' neighbours bend, or None. held: the Tangent patch."""
    size = _size(edges)
    was = bends_off(held.face, edges, owners, levels, size)
    if was < 0.01:
        return held                 # it bends that way already (a plane's opening)
    ways = [[p for part in rings for p in _past(edges, owners, levels, size, part)] for rings in RINGS]
    for coarse in ((True, False) if light else (False,)):
        for points in ways:
            if not points:
                return None
            face = plate(points + ([held.dome] if held.dome is not None else []), coarse)
            if face is None or not _bounded(face, edges):
                continue
            made = measured(face, edges, owners, levels, held.dome)
            if made.worst <= max(2.0 * GOOD, held.worst) and \
                    bends_off(face, edges, owners, levels, size) < 0.7 * was:
                return made
    return None


def patch(plate, edges, owners, levels, light, turn=False, free=True):
    """(the patch, the levels its edges are held with, the page's note). plate(points, light, levels) as above.
    turn: Reverse surface. free: no constraint curves or points."""
    levels = [lv if f is not None else 0 for lv, f in zip(levels, owners)]
    text = ""
    for _round in range(2):
        if not any(levels):
            break

        def held_plate(points, coarse, now=tuple(min(1, lv) for lv in levels)):
            return plate(points, coarse, now)
        best = tangent(held_plate, edges, owners, levels, light, turn, free)
        if best is not None and not best.loose:
            if any(lv > 1 for lv in levels):
                more = None if turn else curved(held_plate, edges, owners, levels, best, light)
                if more is None:
                    text = text or CURVATURE
                best = more or best
            if best.worst > HELD:
                text = (text + " " if text else "") + ("Beside its corners the patch is up to %.0f\u00b0 off tangent." %
                                                       best.worst)
            return best.face, levels, text
        text = told(best, levels)
        levels = [0 if best is None or i in best.loose else lv for i, lv in enumerate(levels)]
    levels = [0] * len(levels)
    face = flat(edges) if free else None
    if face is None:
        face = plate([], light, levels) or plate([], False, levels)
    return face, levels, text


CURVATURE = "Curvature cannot be held at this opening. The patch is tangent there."


def told(best, levels):
    """The page's note about edges the patch could not hold. best: the best patch, None when there was none."""
    held = sum(1 for lv in levels if lv)
    loose = held if best is None else len(best.loose)
    where = "this edge" if held == 1 else ("these edges" if loose == held else "%d of the edges" % loose)
    return ("The patch cannot be tangent at %s. The faces there do not lead into one smooth patch, because of a sharp "
            "corner or a wall that leans outward. The patch only touches %s." % (where, "it" if loose == 1 else "them"))


def flat(edges):
    """The plane face inside the edges, when they lie in one plane; else None."""
    try:
        wire = Part.Wire(Part.__sortEdges__(list(edges)))
        if wire.findPlane() is None:
            return None
        face = Part.Face(wire)
        return face if face.isValid() and face.Area > 1e-9 else None
    except Exception:
        return None
