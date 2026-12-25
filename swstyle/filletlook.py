# SPDX-License-Identifier: LGPL-2.1-or-later
"""The arcs a Sketch Fillet will make, for the yellow preview at its corners (sketchfillet.py). Nothing is changed in the
sketch: the arc is worked out from the two lines or arcs that meet at the corner, and drawn by pagelook.py."""

import math

import FreeCAD as App

STEPS = 24      # straight pieces of the drawn arc
SMALL = 1e-9


class _Way:
    """One of the corner's two curves, seen from the corner: where it goes, and how far."""

    def __init__(self, sketch, geo, end):
        curve = sketch.Geometry[geo]
        self.p = App.Vector(sketch.getPoint(geo, end))
        self.centre = None
        if hasattr(curve, "Radius"):
            self.centre, self.radius = App.Vector(curve.Location), curve.Radius
            self.turn = 1.0 if end == 1 else -1.0       # an arc runs counterclockwise from its start to its end
            self.length = abs(curve.LastParameter - curve.FirstParameter)
            out = self.p - self.centre
            self.dir = App.Vector(-out.y, out.x, 0) * (self.turn / self.radius)
        else:
            far = App.Vector(sketch.getPoint(geo, 3 - end)) - self.p
            self.length = far.Length
            self.dir = far / self.length if self.length > SMALL else far

    def beside(self, other, r):
        """The curve moved by r to the side the other one leaves on: (point, direction) or (centre, radius)."""
        n = other.dir - self.dir * other.dir.dot(self.dir)
        if n.Length < 1e-6:
            return None         # they go on straight, or lie on each other: no corner
        self.side = n.normalize()
        if self.centre is None:
            return self.p + self.side * r, self.dir
        outward = 1.0 if self.side.dot(self.p - self.centre) > 0 else -1.0
        size = self.radius + outward * r
        return (self.centre, size) if size > SMALL else None

    def touch(self, c):
        """Where a fillet with its centre at c touches this curve, and how far along it that is (None: past its end)."""
        if self.centre is None:
            along = (c - self.p).dot(self.dir)
            at = self.p + self.dir * along
        else:
            v = c - self.centre
            if v.Length < SMALL:
                return None
            at = self.centre + v * (self.radius / v.Length)
            a, b = self.p - self.centre, at - self.centre
            along = self.turn * math.atan2(a.x * b.y - a.y * b.x, a.x * b.x + a.y * b.y) % (2 * math.pi)
        return (at, along) if SMALL < along < self.length - SMALL else None


def _meet(a, b):
    """The crossings of two moved curves."""
    line_a, line_b = isinstance(a[1], App.Vector), isinstance(b[1], App.Vector)
    if line_a and line_b:
        d = a[1].x * b[1].y - a[1].y * b[1].x
        if abs(d) < SMALL:
            return []
        w = b[0] - a[0]
        return [a[0] + a[1] * ((w.x * b[1].y - w.y * b[1].x) / d)]
    if line_b:
        a, b, line_a = b, a, True
    if line_a:
        (p, u), (c, r) = a, b
        foot = p + u * (c - p).dot(u)
        h = r * r - (foot - c).Length ** 2
        return [foot + u * s for s in (math.sqrt(h), -math.sqrt(h))] if h > 0 else []
    (c, r), (e, q) = a, b
    w = e - c
    d = w.Length
    if d < SMALL:
        return []
    x = (d * d + r * r - q * q) / (2 * d)
    h = r * r - x * x
    if h <= 0:
        return []
    u = w / d
    return [c + u * x + App.Vector(-u.y, u.x, 0) * s for s in (math.sqrt(h), -math.sqrt(h))]


def arc(sketch, ends, radius):
    """(centre, end on the first curve, end on the second) of the fillet between ends = [(geo, end), (geo, end)] in the
    sketch's coordinates; None where that radius does not fit."""
    a, b = (_Way(sketch, g, p) for g, p in ends)
    moved = a.beside(b, radius), b.beside(a, radius)
    if None in moved:
        return None
    best = None
    for c in _meet(*moved):
        on_a, on_b = a.touch(c), b.touch(c)
        if on_a and on_b:
            far = (c - a.p).Length
            if best is None or far < best[0]:
                best = far, c, on_a[0], on_b[0]
    return best[1:] if best else None


def _cut(old, end, at):
    """The parameters of an arc from its start to its end, with the place where it is cut between them."""
    angle = lambda q: math.atan2(q.y - old.Location.y, q.x - old.Location.x)
    first, last = old.FirstParameter, old.LastParameter
    cut = first + (angle(at) - angle(old.StartPoint)) % (2 * math.pi)
    return ((cut, last), (first, cut)) if end == 1 else ((first, cut), (cut, last))


def settle(sketch, before, ends, fillet, where, kept=False):
    """Puts the two trimmed curves and the new arc exactly where they belong, and all others back where they were.
    FreeCAD trims an arc a little beside the fillet, and its solver then moves the far ends of the lines (up to 0.1 mm)
    and the curves beyond them: the next corner is no longer found where it was picked.
    kept: the corner stays, so its two curves are now the short pieces up to it, and the trimmed curves are new."""
    now = sketch.Geometry
    if len(now) != fillet + (3 if kept else 1):
        return
    two = [g for g, _end in ends]
    if any(hasattr(before[g], "Radius") and (before[g].Axis.z < 0 or now[g].Axis.z < 0) for g in two):
        return                          # an arc from elsewhere, drawn from below: left as FreeCAD made it
    for g, old in enumerate(before):
        if g not in two:
            now[g] = old
    for k, ((g, end), at) in enumerate(zip(ends, where[1:])):
        old, new = before[g], now[fillet + 1 + k if kept else g]
        for piece, curve in ((0, new), (1, now[g]))[:2 if kept else 1]:
            if hasattr(old, "Radius"):
                curve.Location, curve.Radius = old.Location, old.Radius
                curve.setParameterRange(*_cut(old, end, at)[piece])
            elif (end == 1) == (piece == 0):
                curve.StartPoint, curve.EndPoint = at, old.EndPoint
            else:
                curve.StartPoint, curve.EndPoint = old.StartPoint, at
    c, p, q = where
    arc_ = now[fillet]
    a, b = math.atan2(p.y - c.y, p.x - c.x), math.atan2(q.y - c.y, q.x - c.x)
    if (b - a) % (2 * math.pi) > math.pi:
        a, b = b, a
    arc_.Location, arc_.Radius = c, (p - c).Length
    arc_.setParameterRange(a, a + (b - a) % (2 * math.pi))
    sketch.Geometry = now
    sketch.solve()


def points(sketch, ends, radius):
    """The same arc as points to draw, [] when there is none."""
    found = arc(sketch, ends, radius)
    if found is None:
        return []
    c, p, q = found
    v, w = p - c, q - c
    turn = math.atan2(v.x * w.y - v.y * w.x, v.x * w.x + v.y * w.y)
    start = math.atan2(v.y, v.x)
    return [App.Vector(c.x + radius * math.cos(start + turn * k / STEPS), c.y + radius * math.sin(start + turn * k / STEPS), 0)
            for k in range(STEPS + 1)]
