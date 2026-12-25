# SPDX-License-Identifier: LGPL-2.1-or-later
"""Tangent types on a boundary's end curves when it has curves in both directions, or three or more
curves in one (Boundary Surface, Boundary Boss/Base and Boundary Cut).

The surface through the curves alone (boundarysurface.net, or a spline across the curves of one
direction) passes through every curve, but leaves its outer curves any way it likes. Here it is turned
near an outer curve so that it leaves it as the Tangent Type says, all along the curve:

    S(u, v) + h(s) C(u) + g(s) E(u)        s = the way in from the outer curve

h starts with slope 1 and is back to nothing at the next curve (sooner with a smaller Tangent
Influence), so every curve stays on the surface. C takes away the part of the surface's slope that sticks
out of the wanted tangent plane; E does the same for the bend (Curvature To Face). Where a curve of the
other direction meets the outer curve the surface has to follow that curve, so it must itself leave the
wanted way there: if it does not, the feature says which curve is off, and by how much.

The result is written as one bicubic spline through a grid of points, with the exact slopes at its four
sides (_spline).
"""

import math

import FreeCAD as App
import Part

V = App.Vector
OFF = 1.0              # degrees a crossing curve may be off the wanted way
STEP = 1e-4            # step of the one-sided differences, in units of the range
INFLUENCED = ("Global", "To Next Sharp")     # Direction curves influence kinds with a Tangent Influence


def _unit(v, what="direction"):
    if v.Length < 1e-12:
        raise RuntimeError("The surface has no %s at its end curve" % what)
    return v * (1.0 / v.Length)


class Hold:
    """The Tangent Type of one outer curve: way(p) is the unit way the surface leaves it at p."""

    def __init__(self, kind, name, way, draft=0.0, influence=1.0, length=None, centre=None, bend=None, run=None):
        self.kind, self.name, self._way = kind, name, way
        self.draft, self.influence, self.length = float(draft), influence, length
        self.centre = centre        # Draft narrows towards it
        self.bend = bend            # Curvature To Face: bend(p, way, normal) of the face there
        self.run = run              # the curve's own way at a point: the side a straight curve's draft takes
        self.side = None

    def way(self, p, along):
        """along: the surface's way along the curve at p (Draft turns about it)."""
        w = V(self._way(p))
        if abs(self.draft) > 1e-9:
            side = _unit(along.cross(w), "width") * (self.side or 1.0)
            a = math.radians(self.draft)
            w = w * math.cos(a) + side * math.sin(a)
        return _unit(w)

    def settle(self, points, alongs):
        """Which side Draft leans to: the inside of a curved outline, else a fixed side of the curve."""
        if abs(self.draft) <= 1e-9:
            return
        size = max(p.distanceToPoint(q) for p, q in zip(points, points[1:])) * len(points)
        total = 0.0
        for p, t in zip(points, alongs):
            total += _unit(t.cross(self._way(p)), "width").dot((self.centre or p) - p)
        if abs(total) / len(points) > 1e-3 * size:
            self.side = 1.0 if total > 0 else -1.0
        elif self.run is not None:
            k = len(points) // 2
            self.side = 1.0 if self.run(points[k]).dot(alongs[k]) >= 0 else -1.0


# --------------------------------------------------------------------------- the surface as a function
class Through:
    """A value carried through values at params (one: held, two: straight, more: by the influence)."""

    def __init__(self, values, params, mode="Global"):
        from . import boundarysurface as bs
        self.bs, self.values, self.params, self.mode = bs, values, params, mode
        self.spline = bs._splines(values, params) if mode == "Global" and len(values) > 2 else None

    def at(self, t):
        if len(self.values) > 2 and self.spline is None:
            return self.bs._influenced(self.values, self.params, t, self.mode)
        return self.bs._at(self.spline, self.values, self.params, t)


class Curves:
    """S(u, v) through the curves alone: the Direction 1 curves across v, plus the Direction 2 curves
    across u, less the crossings (boundarysurface.net's surface, at any u and v)."""

    def __init__(self, first, second, lay, influence1, influence2):
        self.first, self.second, self.lay = first, second, lay
        self.influence1, self.influence2 = influence1, influence2
        self._u, self._v = {}, {}
        if second:
            self.across = [Through([lay.X[i][j] for i in range(len(first))], lay.Vc, influence1)
                           for j in range(len(second))]

    def __call__(self, u, v):
        lay = self.lay
        a = self._u.get(u)
        if a is None:
            a = self._u[u] = Through([c.point(lay.map1(i, u)) for i, c in enumerate(self.first)], lay.Vc,
                                     self.influence1)
        out = a.at(v)
        if not self.second:
            return out
        b = self._v.get(v)
        if b is None:
            b = self._v[v] = (Through([c.point(lay.map2(j, v)) for j, c in enumerate(self.second)], lay.Uc,
                                      self.influence2),
                              Through([t.at(v) for t in self.across], lay.Uc, self.influence2))
        return out + b[0].at(u) - b[1].at(u)


class Across:
    """The layout of curves of one direction only: each walked end to end, spaced by their middles."""

    def __init__(self, first):
        at = [0.0]
        middles = [c.source.CenterOfMass for c in first]
        for a, b in zip(middles, middles[1:]):
            at.append(at[-1] + max((b - a).Length, 1e-9))
        self.Vc, self.Uc = [x / at[-1] for x in at], []
        self.u0, self.u1, self.v0, self.v1 = 0.0, 1.0, 0.0, 1.0
        self.map1 = lambda i, u: u


class Side:
    """One outer curve of the sheet: at(w, s) is the point s in from it, w along it."""

    def __init__(self, axis, last, lay, count):
        self.axis, self.last = axis, last
        self.lo, self.hi = (lay.v0, lay.v1) if axis == "v" else (lay.u0, lay.u1)
        self.w0, self.w1 = (lay.u0, lay.u1) if axis == "v" else (lay.v0, lay.v1)
        own, self.cross = (lay.Vc, lay.Uc) if axis == "v" else (lay.Uc, lay.Vc)
        self.next = (own[-1] - own[-2]) if last else (own[1] - own[0])      # as far as the next curve
        self.span = self.hi - self.lo

    def uv(self, w, s):
        t = self.hi - s if self.last else self.lo + s
        return (w, t) if self.axis == "v" else (t, w)

    def ws(self, u, v):
        w, t = (u, v) if self.axis == "v" else (v, u)
        return w, (self.hi - t if self.last else t - self.lo)


def _slope(f, e):
    """df/dx at 0 from f at 0, e and 2e."""
    return (f(0.0) * -3.0 + f(e) * 4.0 - f(2 * e)) * (1.0 / (2 * e))


def _bend(f, e):
    return (f(0.0) * 2.0 - f(e) * 5.0 + f(2 * e) * 4.0 - f(3 * e)) * (1.0 / (e * e))


def _along(sheet, side, w):
    """The surface's way along the outer curve at w."""
    e = STEP * (side.w1 - side.w0)
    f = lambda d: sheet(*side.uv(w + d, 0.0))
    if w - e < side.w0:
        return _slope(f, e)
    if w + e > side.w1:
        return _slope(lambda d: f(-d), e) * -1.0
    return (f(e) - f(-e)) * (1.0 / (2 * e))


def _fade(s, reach):
    return (1.0 - s / reach) ** 3 if 0.0 <= s < reach else 0.0


class Turned:
    """sheet, turned near one side to leave it as hold says. before: the sides already turned, whose
    slopes the change must not touch (it is taken off them near the shared corners)."""

    def __init__(self, sheet, side, hold, before=(), names=()):
        self.sheet, self.side, self.hold, self.before = sheet, side, hold, before
        self.names = names
        self.reach = side.next * min(max(hold.influence, 0.05), 1.0)
        self._c, self._base = {}, []
        n = 9
        ws = [side.w0 + (side.w1 - side.w0) * k / (n - 1.0) for k in range(n)]
        hold.settle([sheet(*side.uv(w, 0.0)) for w in ws], [_along(sheet, side, w) for w in ws])
        # what is left at the crossing curves (within the tolerance) is spread out, so they stay on the surface
        self._base = [self._raw(w) for w in side.cross]
        for w, (c, e, slope, bend) in zip(side.cross, self._base):
            self._check(w, c, e, slope, bend)
        # the change's own slope along the curve at the shared corners
        self._corners = []
        for other in before:
            at = side.w1 if other.side.last else side.w0
            sign = -1.0 if other.side.last else 1.0
            d = STEP * 4 * (side.w1 - side.w0)
            c = [_slope(lambda x, k=k: self._change(at + sign * x)[k], d) for k in (0, 1)]
            self._corners.append((other, at, c))

    def _raw(self, w):
        side, hold = self.side, self.hold
        p = self.sheet(*side.uv(w, 0.0))
        slope = _slope(lambda s: self.sheet(*side.uv(w, s)), STEP * side.span)
        along = _along(self.sheet, side, w)
        way = hold.way(p, along)
        normal = _unit(along.cross(way), "width")
        if side.cross:
            change = normal * -slope.dot(normal)
            if (slope + change).dot(way) < -0.05 * slope.Length:
                raise RuntimeError("%s: the surface would turn back on itself at %s. Pick a different "
                                   "Tangent Type there" % (hold.kind, hold.name))
        else:
            change = way * (3.0 * hold.length / side.next) - slope
        bent, bend = V(), None
        if hold.bend is not None:
            leaves = slope + change
            bend = _bend(lambda s: self.sheet(*side.uv(w, s)), 40 * STEP * side.span)
            now = bend.dot(normal) - 6.0 / self.reach * change.dot(normal)
            want = hold.bend(p, _unit(leaves), normal) * leaves.dot(leaves)
            bent = normal * (want - now)
            bend = (now / leaves.dot(leaves), want / leaves.dot(leaves))
        return change, bent, slope, bend

    def _check(self, w, change, bent, slope, bend):
        off = math.degrees(math.asin(min(1.0, change.Length / max(slope.Length, 1e-12))))
        k = self.side.cross.index(w)
        name = self.names[k] if k < len(self.names) else "A crossing curve"
        if off > OFF:
            raise RuntimeError("%s does not leave %s the way %s asks for (%.1f\u00b0 off). Make the curve "
                               "tangent there, or set Tangent Type to None" % (name, self.hold.name,
                                                                               self.hold.kind, off))
        if bend is not None:
            now, want = bend
            size = max(abs(now), abs(want))
            if abs(now - want) > max(0.1 * size, 1e-3 / max(self.sheet(*self.side.uv(w, 0.0)).distanceToPoint(
                    self.sheet(*self.side.uv(w, self.side.span))), 1e-6) * 50):
                raise RuntimeError("%s does not bend like the face at %s (curvature %.4g, the face's is %.4g). "
                                   "Use Tangency To Face, or make the curve curvature continuous there"
                                   % (name, self.hold.name, now, want))

    def _change(self, w):
        got = self._c.get(w)
        if got is None:
            c, e = self._raw(w)[:2]
            if self._base:
                near = min(max(w, self.side.cross[0]), self.side.cross[-1])
                c = c - _straight([b[0] for b in self._base], self.side.cross, near)
                e = e - _straight([b[1] for b in self._base], self.side.cross, near)
            got = self._c[w] = (c, e)
        return got

    def __call__(self, u, v):
        out = self.sheet(u, v)
        w, s = self.side.ws(u, v)
        f = _fade(s, self.reach)
        if f == 0.0 or s == 0.0:
            return out
        c, e = self._change(w)
        for other, at, (c1, e1) in self._corners:
            t = abs(w - at)
            g = _fade(t, other.reach)
            if g and t > 0.0:
                a, b = s / self.side.span, t / (self.side.w1 - self.side.w0)
                k = g * t * a * a / (a * a + b * b)
                c, e = c - c1 * k, e - e1 * k
        return out + c * (s * f) + e * (0.5 * s * s * f)


def _straight(values, params, t):
    if len(values) == 1:
        return V(values[0])
    for k in range(len(params) - 1):
        if t <= params[k + 1] or k == len(params) - 2:
            s = (t - params[k]) / ((params[k + 1] - params[k]) or 1.0)
            return values[k] * (1 - s) + values[k + 1] * s


# --------------------------------------------------------------------------- the spline
def _basis(x, knots, i, p, d=0):
    """The i-th B-spline of degree p on knots at x (its d-th slope)."""
    if d:
        a = knots[i + p] - knots[i]
        b = knots[i + p + 1] - knots[i + 1]
        return ((p / a * _basis(x, knots, i, p - 1, d - 1)) if a > 0 else 0.0) - \
               ((p / b * _basis(x, knots, i + 1, p - 1, d - 1)) if b > 0 else 0.0)
    if p == 0:
        end = knots[-1]
        return 1.0 if knots[i] <= x < knots[i + 1] or (x == end and knots[i] < knots[i + 1] == end) else 0.0
    a, b = knots[i + p] - knots[i], knots[i + p + 1] - knots[i + 1]
    return ((x - knots[i]) / a * _basis(x, knots, i, p - 1) if a > 0 else 0.0) + \
           ((knots[i + p + 1] - x) / b * _basis(x, knots, i + 1, p - 1) if b > 0 else 0.0)


def _solver(xs):
    """The inverse of "values at xs, slopes at both ends" for a cubic spline with knots at xs."""
    import numpy
    knots = [xs[0]] * 3 + list(xs) + [xs[-1]] * 3
    n = len(xs) + 2
    rows = [[_basis(x, knots, i, 3) if knots[i] <= x <= knots[i + 4] else 0.0 for i in range(n)] for x in xs]
    rows.append([_basis(xs[0], knots, i, 3, 1) for i in range(n)])
    rows.append([_basis(xs[-1], knots, i, 3, 1) for i in range(n)])
    return numpy.linalg.inv(numpy.array(rows))


def _spline(sheet, us, vs):
    """The bicubic spline through sheet at us x vs, with sheet's slopes at its four sides."""
    import numpy
    eu, ev = STEP * (us[-1] - us[0]), STEP * (vs[-1] - vs[0])

    def row(f):
        """f at vs, then its slopes at the two ends."""
        return [f(v) for v in vs] + [_slope(lambda d: f(vs[0] + d), ev), _slope(lambda d: f(vs[-1] - d), ev) * -1.0]
    rows = [row(lambda v, u=u: sheet(u, v)) for u in us]
    steps = {}

    def at(u):
        if u not in steps:
            steps[u] = row(lambda v: sheet(u, v))
        return steps[u]
    rows.append([_slope(lambda d, k=k: (rows[0] if d == 0.0 else at(us[0] + d))[k], eu) for k in range(len(vs) + 2)])
    rows.append([_slope(lambda d, k=k: (rows[len(us) - 1] if d == 0.0 else at(us[-1] - d))[k], eu) * -1.0
                 for k in range(len(vs) + 2)])
    data = numpy.array([[(p.x, p.y, p.z) for p in r] for r in rows])
    poles = numpy.einsum("ia,abk,jb->ijk", _solver(us), data, _solver(vs))
    surface = Part.BSplineSurface()
    surface.buildFromPolesMultsKnots([[V(*[float(x) for x in p]) for p in r] for r in poles],
                                     [4] + [1] * (len(us) - 2) + [4], [4] + [1] * (len(vs) - 2) + [4],
                                     list(us), list(vs), False, False, 3, 3)
    return surface


def _grid(lo, hi, marks, count, fine=()):
    """count even steps from lo to hi, with lines on the marks (the curves) and closer lines where the
    surface turns quickly (fine: the reach at either end)."""
    out = [lo + (hi - lo) * k / (count - 1.0) for k in range(count)]
    for at, reach in fine:
        out += [at + reach * k / 8.0 for k in range(1, 8)]
    step = (hi - lo) / (count - 1.0)
    keep = sorted(set([lo, hi] + [m for m in marks if lo < m < hi]))
    for x in sorted(out):
        if all(abs(x - y) > 0.2 * min(step, 1.0) for y in keep):
            keep.append(x)
            keep.sort()
    return keep


def _spline1(run, xs):
    """The spline _spline makes of one line of the sheet: through run at xs, with its slopes at both ends."""
    import numpy
    e = STEP * (xs[-1] - xs[0])
    values = [run(x) for x in xs] + [_slope(lambda d: run(xs[0] + d), e), _slope(lambda d: run(xs[-1] - d), e) * -1.0]
    poles = _solver(xs) @ numpy.array([(p.x, p.y, p.z) for p in values])
    curve = Part.BSplineCurve()
    curve.buildFromPolesMultsKnots([V(*[float(x) for x in p]) for p in poles], [4] + [1] * (len(xs) - 2) + [4], list(xs), False, 3)
    return curve


def _close(xs, runs, most=100):
    """More lines where a run (function, tolerance) turns too quickly for the ones there are: the spline through
    them strayed 0.003 mm from a picked curve beside a tight bend, and a drafted end 0.1 degrees."""
    left = [(run, tol, None) for run, tol in runs]
    for _k in range(6):
        add, again = set(), []
        for run, tol, spans in left:
            curve, off = _spline1(run, xs), []
            for a, b in zip(xs, xs[1:]):
                m = (a + b) / 2.0
                if spans is not None and not any(lo <= m <= hi for lo, hi in spans):
                    continue
                if (curve.value(m) - run(m)).Length > tol:
                    off.append((a, b))
            if off:
                add.update((a + b) / 2.0 for a, b in off)
                span = [max(b - a for a, b in off) * 2.0] * 2
                again.append((run, tol, [(a - span[0], b + span[1]) for a, b in off]))
        if not add or len(xs) + len(add) > most:
            break
        xs, left = sorted(set(xs) | add), again
    return xs


FINE = 2e-4         # mm between the surface and a picked curve
TURN = 2e-4         # radians the way along a held side may stray between the lines


def _runs(sheet, axis, lay, turned):
    """What the lines across axis have to follow: the picked curves that run along it, and the ways the surface
    leaves its held sides with."""
    at = (lambda x, y: sheet(x, y)) if axis == "u" else (lambda x, y: sheet(y, x))
    lo, hi, marks = (lay.v0, lay.v1, lay.Vc) if axis == "u" else (lay.u0, lay.u1, lay.Uc)
    ys = sorted(set([lo, hi] + [m for m in marks if lo < m < hi]))
    out = [(lambda x, y=y: at(x, y), FINE) for y in ys]
    for t in turned:
        side = t.side
        if (side.axis == "v") != (axis == "u"):
            continue
        e = STEP * side.span
        run = lambda w, side=side: _slope(lambda d: sheet(*side.uv(w, d)), e)
        out.append((run, TURN * max(run((side.w0 + side.w1) / 2.0).Length, 1e-9)))
    return out


def surface(first, second, lay, influence1="Global", influence2="Global", count=33):
    """The boundary's face with the holds of its outer curves kept."""
    sheet = Curves(first, second, lay, influence1, influence2)
    turned, fine = [], {"u": [], "v": []}
    for axis, chain, other in (("v", first, second), ("u", second, first)):
        if len(chain) < 2:
            continue
        for last, curve in ((False, chain[0]), (True, chain[-1])):
            hold = getattr(curve, "hold", None)
            if hold is None:
                continue
            side = Side(axis, last, lay, len(chain))
            before = [t for t in turned if t.side.axis != axis]
            sheet = Turned(sheet, side, hold, before, [c.name for c in other])
            turned.append(sheet)
            fine[axis].append((side.hi, -sheet.reach) if last else (side.lo, sheet.reach))
    us = _grid(lay.u0, lay.u1, lay.Uc, count, fine["u"])
    vs = _grid(lay.v0, lay.v1, lay.Vc, count, fine["v"])
    us, vs = _close(us, _runs(sheet, "u", lay, turned)), _close(vs, _runs(sheet, "v", lay, turned) if second else [])
    return _spline(sheet, us, vs).toShape()
