# SPDX-License-Identifier: LGPL-2.1-or-later
"""Intersection curves (Parasolid type 38) next to a resized Fillet or Chamfer.

An intersection curve is stored as the two surfaces it lies on plus a chart: points along the curve (40 hvec), the
(u, v) of each point on each surface (204 values, four per point), the start and end points (41), and two error
bounds. When a surface moves, the curve is recomputed from the new surfaces: each chart point is solved onto both
surfaces (the ends are the edge's vertices, solved onto all their faces), its (u, v) are worked out the way
Parasolid parameterises planes, cylinders and cones, and the error bounds are measured as SOLIDWORKS stores them:
chordal_error = the longest of (chord length x the larger angle between chord and curve at its ends), angular_error
= the largest sum of those two angles over one chord. Only planes, cylinders and cones are handled; anything else refuses.
"""
from math import atan2, acos, pi, sqrt

from . import native_pad_stretch as ps
from .native_pad_stretch import Refused, require

PLANE, CYLINDER, CONE, TORUS, SPHERE = 50, 51, 52, 54, 53
INTERSECTION = 38
KINDS = (PLANE, CYLINDER, CONE)


def _add(a, b):
    return [x + y for x, y in zip(a, b)]


def _mul(a, s):
    return [x * s for x in a]


def _unit(a):
    n = ps._norm(a)
    require(n > 1e-15, "A zero direction in an intersection curve")
    return [x / n for x in a]


def value(solid, s, p):
    """Signed implicit value of surface s at p (metres; zero on the surface)."""
    g = lambda f: solid.get(s, f)
    k = solid.k(s)
    if k == PLANE:
        return ps._dot(ps._sub(p, g("pvec")), _unit(g("normal")))
    if k == CYLINDER:
        a = _unit(g("axis"))
        return ps._norm(ps._cross(ps._sub(p, g("pvec")), a)) - g("radius")
    if k == CONE:
        a = _unit(g("axis"))
        v = ps._sub(p, g("pvec"))
        h = ps._dot(v, a)
        return ps._norm(ps._cross(v, a)) - (g("radius") + h * g("sin_half_angle") / g("cos_half_angle"))
    if k == TORUS:
        a = _unit(g("axis"))
        v = ps._sub(p, g("centre"))
        h = ps._dot(v, a)
        return sqrt((ps._norm(ps._cross(v, a)) - g("major_radius")) ** 2 + h * h) - g("minor_radius")
    if k == SPHERE:
        return ps._norm(ps._sub(p, g("centre"))) - g("radius")
    raise Refused("An intersection curve lies on a surface this writer cannot place (Parasolid type %d)" % k)


def gradient(solid, s, p, h=1e-7):
    out = []
    for i in range(3):
        q1, q2 = list(p), list(p)
        q1[i] += h
        q2[i] -= h
        out.append((value(solid, s, q1) - value(solid, s, q2)) / (2 * h))
    return out


def _solve3(m, r):
    """x with m x = r (3x3, Cramer)."""
    det = lambda a: (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                     + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))
    d = det(m)
    require(abs(d) > 1e-300, "Surfaces meet too flatly to place a point")
    out = []
    for i in range(3):
        c = [row[:] for row in m]
        for j in range(3):
            c[j][i] = r[j]
        out.append(det(c) / d)
    return out


def solve(solid, conditions, guess, steps=50):
    """A point where every condition is zero, by Newton from guess. A condition is a surface node or a plane given as
    (point, unit normal). Three conditions (more are checked afterwards)."""
    def f(c, p):
        if isinstance(c, tuple):
            return ps._dot(ps._sub(p, c[0]), c[1])
        return value(solid, c, p)

    def g(c, p):
        return list(c[1]) if isinstance(c, tuple) else gradient(solid, c, p)
    p = list(guess)
    three = conditions[:3]
    for _ in range(steps):
        r = [f(c, p) for c in three]
        if max(abs(x) for x in r) <= 1e-15:
            break
        p = ps._sub(p, _solve3([g(c, p) for c in three], r))
    worst = max(abs(f(c, p)) for c in conditions)
    require(worst <= 1e-10, "A corner of the resized face could not be placed on all its faces")
    require(ps._norm(ps._sub(p, guess)) <= 1e-2, "A corner of the resized face would jump")
    return p


def tangent(solid, c, p):
    s1, s2 = [solid.node(r) for r in solid.get(c, "surface")]
    t = _unit(ps._cross(gradient(solid, s1, p), gradient(solid, s2, p)))
    return t if solid.get(c, "sense") == "+" else _mul(t, -1.)


def uv(solid, s, p, near=None):
    """Parasolid (u, v) of p on a plane, cylinder or cone (u near `near` for angles)."""
    g = lambda f: solid.get(s, f)
    k = solid.k(s)
    if k == PLANE:
        x = _unit(g("x_axis"))
        y = ps._cross(_unit(g("normal")), x)
        v = ps._sub(p, g("pvec"))
        return [ps._dot(v, x), ps._dot(v, y)]
    require(k in (CYLINDER, CONE), "An intersection curve lies on a surface this writer cannot place (type %d)" % k)
    a, x = _unit(g("axis")), _unit(g("x_axis"))
    y = ps._cross(a, x)
    v = ps._sub(p, g("pvec"))
    u = atan2(ps._dot(v, y), ps._dot(v, x))
    if u < 0:
        u += 2 * pi
    if near is not None:
        while u - near > pi:
            u -= 2 * pi
        while near - u > pi:
            u += 2 * pi
    return [u, ps._dot(v, a)]


def _angle(a, b):
    return acos(max(-1., min(1., abs(ps._dot(_unit(a), _unit(b))))))


def errors(solid, c, points):
    chordal = angular = 0.
    tangents = [tangent(solid, c, p) for p in points]
    for (p, tp), (q, tq) in zip(zip(points, tangents), zip(points[1:], tangents[1:])):
        chord = ps._sub(q, p)
        ends = _angle(tp, chord), _angle(tq, chord)
        chordal = max(chordal, ps._norm(chord) * max(ends))
        angular = max(angular, sum(ends))
    return chordal, angular


def around(solid, c, p, points=None):
    """For a closed intersection loop: the plane through p and the axis of the round face it winds about (a point
    keeps its angle round that axis, so a resize and its undo give the same points)."""
    from math import atan2
    if points is None:
        points = [list(q) for q in solid.get(solid.node(solid.get(c, "chart")), "hvec")]
    best = None
    for s in (solid.node(r) for r in solid.get(c, "surface")):
        if solid.k(s) not in (CYLINDER, CONE):
            continue
        a, o = _unit(solid.get(s, "axis")), solid.get(s, "pvec")
        x = _unit(solid.get(s, "x_axis"))
        y = ps._cross(a, x)
        turn, last = 0., None
        for q in points + points[:1]:
            v = ps._sub(q, o)
            ang = atan2(ps._dot(v, y), ps._dot(v, x))
            if last is not None:
                step = (ang - last + pi) % (2 * pi) - pi
                turn += step
            last = ang
        if abs(abs(turn) - 2 * pi) <= 1e-3:
            best = (a, o)
    require(best is not None, "A closed intersection curve does not wind round a round face")
    a, o = best
    v = ps._sub(p, o)
    radial = ps._sub(v, [x * ps._dot(v, a) for x in a])
    return (list(p), _unit(ps._cross(a, radial)))


def chart(solid, c, ends=None):
    """(hvec, uv values, chordal, angular) of intersection curve c on the solid's current surfaces. The chart keeps its
    point count; end points are given (solved vertices) or solved; inner points are solved on the plane square to the
    chord through their old place."""
    s1, s2 = [solid.node(r) for r in solid.get(c, "surface")]
    require(solid.k(s1) in KINDS and solid.k(s2) in KINDS,
            "An intersection curve lies on a surface this writer cannot place")
    node = solid.node(solid.get(c, "chart"))
    old = [list(p) for p in solid.get(node, "hvec")]
    require(len(old) >= 2, "An intersection curve has no chart")
    first, last = (ends or (None, None))
    a = first if first is not None else old[0]
    b = last if last is not None else old[-1]
    pts = [a]
    chord = ps._sub(old[-1], old[0])
    closed = ps._norm(chord) <= 1e-9
    for p in old[1:-1]:
        # square to the chord; on a closed loop (no chord) at the same angle round the axis it winds about
        plane = around(solid, c, p, old) if closed else (p, _unit(chord))
        pts.append(solve(solid, [s1, s2, plane], p))
    pts.append(b)
    values = solid.get(solid.node(solid.get(c, "intersection_data")), "values")
    out = []
    for i, p in enumerate(pts):
        out += uv(solid, s1, p, values[4 * i] if solid.k(s1) != PLANE else None)
        out += uv(solid, s2, p, values[4 * i + 2] if solid.k(s2) != PLANE else None)
    chordal, angular = errors(solid, c, pts)
    return pts, out, chordal, angular
