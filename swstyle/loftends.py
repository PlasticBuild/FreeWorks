# SPDX-License-Identifier: LGPL-2.1-or-later
"""How a loft leaves its first and last profiles when it is built from sections.

Two profiles with a Start/End constraint are built exactly in surfacepms (SurfaceLoft._held_loft). A loft
with guide curves or a centerline is built from sections between the profiles, and those ran straight from
one profile to the next: its Start/End constraints were on the page and did nothing. Hold bends each point's
way from profile to profile into the cubic the constraint asks for, and the sections are taken along it.

through() is a loft of three or more profiles that leaves its ends as they ask: "None" with no curvature,
"Default" along the parabola through the last three profiles (both Default: the plain loft, which does that),
a constraint exactly along its direction.
"""

import math

import FreeCAD as App
import Part

V = App.Vector
FREE = ("None", "Default")


def _solve(a, b, f):
    """u where the cubic with control heights 0, a, 1 - b, 1 reaches the height f (a, b in 0..1)."""
    low, high = 0.0, 1.0
    for _i in range(48):
        u = (low + high) / 2.0
        w = 1.0 - u
        if 3 * u * w * w * a + 3 * u * u * w * (1 - b) + u * u * u < f:
            low = u
        else:
            high = u
    return (low + high) / 2.0


def _bezier(p0, p1, p2, p3, u):
    w = 1.0 - u
    return p0 * (w * w * w) + p1 * (3 * u * w * w) + p2 * (3 * u * u * w) + p3 * (u * u * u)


class Columns:
    """The way each point goes from one profile to the next. legs1 and legs2: how far, and which way, each
    point is led off its profile (None: straight for the other profile); rises1 and rises2: how much of the
    way up that is (0..1)."""

    def __init__(self, first, last, legs1=None, rises1=None, legs2=None, rises2=None):
        self.rows = []
        third = 1.0 / 3.0
        for i, (p, q) in enumerate(zip(first, last)):
            p1, a = (p + legs1[i], rises1[i]) if legs1 is not None else (p + (q - p) * third, third)
            p2, b = (q + legs2[i], rises2[i]) if legs2 is not None else (q + (p - q) * third, third)
            self.rows.append((p, p1, p2, q, a, b))
        self.straight = legs1 is None and legs2 is None

    def at(self, f):
        if self.straight:
            return [p * (1 - f) + q * f for p, _p1, _p2, q, _a, _b in self.rows]
        known = {}
        out = []
        for p, p1, p2, q, a, b in self.rows:
            key = (round(a, 9), round(b, 9))
            if key not in known:
                known[key] = _solve(a, b, f)
            out.append(_bezier(p, p1, p2, q, known[key]))
        return out


class Hold:
    """The Start/End constraints of a loft with guide curves or a centerline."""

    def __init__(self, maker, obj, ps):
        self.maker, self.obj, self.ps = maker, obj, ps
        self.kinds = {end: getattr(obj, end + "Constraint", "None") or "None" for end in ("Start", "End")}

    def on(self, end):
        return self.kinds[end] not in FREE

    @property
    def active(self):
        return self.on("Start") or self.on("End")

    def _ends(self, end):
        from . import surfacepms as sp
        p, q = (self.ps[0], self.ps[1]) if end == "Start" else (self.ps[-1], self.ps[-2])
        return p, V(sp._centre(p)), V(sp._centre(q))

    def legs(self, end, pts, gap=None):
        """The first leg of each point's way off the end profile, the size surfacepms' exact build uses."""
        from . import surfacepms as sp
        kind, obj = self.kinds[end], self.obj
        profile, here, there = self._ends(end)
        if gap is None:
            gap = (there - here).Length
        if kind in ("Normal To Profile", "Direction Vector"):       # one direction for the whole profile
            ways = self.maker._ways(obj, end, kind, profile.discretize(Number=48), here, there)[:1] * len(pts)
        else:
            ways = self.maker._ways(obj, end, kind, pts, here, there)
        ways = self.maker._drafted(obj, end, kind, ways, pts, here)
        size = gap * self.maker.HANDLE.get(kind, 0.4) * (-1.0 if getattr(obj, end + "Reverse") else 1.0)
        return [w * (size * max(k, 1e-6)) for w, k in zip(ways, sp.point_lengths(obj, end, profile, pts))]

    def _back(self, end):
        return ValueError("The %s constraint sends the loft backwards, away from the next profile. Clear Reverse "
                          "direction or pick another direction vector." % end.lower())

    def straight_run(self, first, last, axis, starts, ends):
        """Columns between two profiles whose sections stay square to axis (a loft with guide curves).
        starts, ends: this stretch begins at the first profile, ends at the last one."""
        parts = {"Start": (None, None), "End": (None, None)}
        for end, here, there, sign in (("Start", first, last, 1.0), ("End", last, first, -1.0)):
            if not (starts if end == "Start" else ends) or not self.on(end):
                continue
            legs, rises = [], []
            for p, q, w in zip(here, there, self.legs(end, here)):
                whole = (q - p).dot(axis) * sign
                rise = w.dot(axis) * sign / whole if whole > 1e-9 else 0.0
                if rise < 1e-7:
                    raise self._back(end)
                if rise > 1.0:              # longer than the stretch: as far as it goes without turning back
                    w, rise = w * (1.0 / rise), 1.0
                legs.append(w)
                rises.append(rise)
            parts[end] = (legs, rises)
        return Columns(first, last, *(parts["Start"] + parts["End"]))

    def bent_run(self, first, last, frame, length, starts, ends):
        """Columns between two profiles in the frames that follow a centerline. first, last: the profiles'
        points in their own frames; frame(f): (point, turn) of the section a part f of the way; length: the
        centerline's between the two."""
        parts = {"Start": (None, None), "End": (None, None)}
        step = 1e-3
        for end, pts, f, near in (("Start", first, 0.0, step), ("End", last, 1.0, 1.0 - step)):
            if not (starts if end == "Start" else ends) or not self.on(end):
                continue
            (origin, turn), (p1, turn1) = frame(f), frame(near)
            back, m = turn.inverted(), turn.multVec(V(0, 0, 1.0 if end == "Start" else -1.0))
            world = [origin + turn.multVec(q) for q in pts]
            legs, rises = [], []
            for q, w in zip(pts, self.legs(end, world, length)):
                rise = w.dot(m)
                # how the point is carried by the frames alone, per mm along the centerline
                carried = ((p1 + turn1.multVec(q)) - (origin + turn.multVec(q))) * (1.0 / (step * length))
                along = carried.dot(m)
                if rise < 1e-7 * length or along < 1e-6:
                    raise self._back(end)
                side = (w - m * rise) * (along / rise)
                far = min(rise / along, length)
                legs.append(back.multVec(side - (carried - m * along)) * far)
                rises.append(far / length)
            parts[end] = (legs, rises)
        return Columns(first, last, *(parts["Start"] + parts["End"]))

    def steps(self, per, starts, ends):
        """The parts of the way with a section on them. One more goes close to a constrained end: the surface through
        the sections leaves the end the way the constraint says only when it is led there."""
        first = [0.25 / per] if starts and self.on("Start") else []
        last = [1.0 - 0.25 / per] if ends and self.on("End") else []
        return first + [k / per for k in range(1, per)] + last

    @staticmethod
    def near(count, marks, closed):
        """How near each of count points along a profile is to a guide curve: 1 at one, 0 a quarter of the way
        round from it (count points, guides at marks)."""
        reach, out = max(count * 0.25, 1.0), []
        for i in range(count):
            away = min(min(abs(i - m), count - abs(i - m)) if closed else abs(i - m) for m in marks)
            out.append(0.5 + 0.5 * math.cos(math.pi * min(1.0, away / reach)))
        return out

    def eased(self, near, weights, f, starts, ends):
        """How much of the guide curves' pull each point takes a part f of the way: all of it at a guide; away
        from the guides, none at a constrained end (the constraint sets the way there), all of it half way on."""
        s = 1.0
        for end, there, x in (("Start", starts, f), ("End", ends, 1.0 - f)):
            if there and self.on(end):
                x = min(1.0, 2.0 * x)
                s *= (x * x * (3.0 - 2.0 * x)) ** 2
        return [(weights[i] if weights is not None else 1.0) * (n + (1.0 - n) * s) for i, n in enumerate(near)]


def hold(maker, obj, ps):
    """The loft's Hold, or None when neither end has a constraint."""
    if getattr(obj, "Close", False):
        return None
    h = Hold(maker, obj, ps)
    if not h.active:
        return None
    for end in ("Start", "End"):
        if h.on(end) and isinstance(h._ends(end)[0], Part.Vertex):
            raise ValueError("A point at the %s can't take a constraint." % end.lower())
    return h


# --------------------------------------------------------------------------- three or more profiles
def _slopes(params, values, first, last):
    """The slopes at values of the smooth cubic through them; first, last: the slope at an end, None for no
    curvature there."""
    n = len(params)
    h = [max(b - a, 1e-12) for a, b in zip(params, params[1:])]
    rise = [(values[i + 1] - values[i]) * (1.0 / h[i]) for i in range(n - 1)]
    rows = [(0.0, 1.0, 0.0, first) if first is not None else (0.0, 2.0, 1.0, rise[0] * 3.0)]
    for i in range(1, n - 1):
        rows.append((h[i], 2.0 * (h[i - 1] + h[i]), h[i - 1], (rise[i - 1] * h[i] + rise[i] * h[i - 1]) * 3.0))
    rows.append((0.0, 1.0, 0.0, last) if last is not None else (1.0, 2.0, 0.0, rise[-1] * 3.0))
    over, right = [], []
    for low, mid, up, r in rows:
        if over:
            mid, r = mid - low * over[-1], r - right[-1] * low
        over.append(up / mid)
        right.append(r * (1.0 / mid))
    out = [right[-1]]
    for k, r in zip(reversed(over[:-1]), reversed(right[:-1])):
        out.append(r - out[-1] * k)
    return out[::-1]


def _parabola_slope(params, values):
    """The slope at the first value of the parabola through the first three (SolidWorks' Default)."""
    h, g = params[1] - params[0], params[2] - params[0]
    return (values[1] - values[0]) * (g / (h * (g - h))) - (values[2] - values[0]) * (h / (g * (g - h)))


class _Outline:
    """A profile measured along its edges: at(0) its start, at(1) its end. shift: where a closed one starts
    (a part of its length from its start vertex); back: the other way round."""

    def __init__(self, wire, back=False):
        edges, verts = list(wire.OrderedEdges), [v.Point for v in wire.OrderedVertexes]
        self.wire, self.closed, self.shift = wire, wire.isClosed(), 0.0
        if self.closed and len(verts) == len(edges):
            verts = verts + verts[:1]
        legs = []
        for e, p in zip(edges, verts):
            forward = (e.valueAt(e.FirstParameter) - p).Length <= (e.valueAt(e.LastParameter) - p).Length
            if len(edges) == 1 and self.closed:
                forward = e.Orientation != "Reversed"
            legs.append((e, forward))
        self.legs = [(e, not forward) for e, forward in reversed(legs)] if back else legs
        total, self.joints = sum(e.Length for e, _f in legs), [0.0]
        for e, _forward in self.legs:
            self.joints.append(self.joints[-1] + e.Length / total)
        self.joints[-1] = 1.0

    @property
    def marks(self):
        """Where its edges meet, from its start."""
        if len(self.legs) == 1:
            return [] if self.closed else [0.0, 1.0]
        return sorted((m - self.shift) % 1.0 for m in self.joints[:-1]) + ([] if self.closed else [1.0])

    def _leg(self, f):
        return max(0, min(len(self.legs) - 1, sum(1 for m in self.joints[1:-1] if m <= f)))

    def at(self, f, side=0.0):
        """The point a part f of the way along; side: which of two edges to ask at a joint (+1 the next one)."""
        g = f + self.shift
        i = self._leg((g + 1e-7 * side) % 1.0 if self.closed else g + 1e-7 * side)
        if self.closed:                 # the end of the last edge, not the start of the first
            g = min((g % 1.0 + k for k in (-1.0, 0.0, 1.0)), key=lambda x: abs(x - (self.joints[i] + self.joints[i + 1]) / 2.0))
        e, forward = self.legs[i]
        part = min(max((g - self.joints[i]) / max(self.joints[i + 1] - self.joints[i], 1e-12), 0.0), 1.0)
        if not forward:
            part = 1.0 - part
        if part < 1e-9 or part > 1.0 - 1e-9:
            return e.valueAt(e.FirstParameter if part < 0.5 else e.LastParameter)
        return e.valueAt(e.getParameterByLength(part * e.Length))

    def run(self, a, b, n):
        return [self.at(a, 1.0)] + [self.at(a + (b - a) * k / (n - 1.0)) for k in range(1, n - 1)] + [self.at(b, -1.0)]

    def straight(self, a, b):
        middle = (a + b) / 2.0 + self.shift
        return type(self.legs[self._leg(middle % 1.0)][0].Curve).__name__ in ("Line", "LineSegment")


def level(ps):
    """Where each profile lies: a placement at its centre, turned with the loft and never about it, so that
    the profiles can be compared in the placements' own planes."""
    from . import leastturn, surfacepms as sp
    centres, out = [V(sp._centre(p)) for p in ps], []
    for i, p in enumerate(ps):
        ahead = centres[min(i + 1, len(ps) - 1)] - centres[max(i - 1, 0)]
        plane = None if isinstance(p, Part.Vertex) else p.findPlane()
        way = V(plane.Axis) if plane is not None else (V(ahead) if ahead.Length > 1e-9 else V(0, 0, 1))
        if way.dot(ahead) < 0:
            way = way * -1.0
        turn = out[-1][1] if out else (V(0, 0, 1), App.Rotation())
        out.append((centres[i], (way, leastturn.onto(turn[0], way) * turn[1])))
    return [App.Placement(c, turn) for c, (_way, turn) in out]


def _match(line, ways, corners, back):
    """(how far off, where it starts): the start on this outline, taken one way round, that best matches the
    points ways of another profile. line: (outline, its placement)."""
    o, place = line
    into, n = place.inverse(), len(ways)
    size = max(sum(w.Length for w in ways) / n, 1e-9)
    sign = -1.0 if back else 1.0

    def off(start, known=None):
        here = known or [into.multVec(o.at((start + sign * k / float(n)) % 1.0)) for k in range(n)]
        scale = size / max(sum(w.Length for w in here) / n, 1e-9)
        return sum((w * scale - v).Length for w, v in zip(here, ways)) / (n * size)
    if corners:
        return min(((off(m), m) for m in o.joints[:-1]), key=lambda x: x[0])
    ring = [into.multVec(o.at(k / 96.0)) for k in range(96)]
    leap = 96 // n
    start = min(range(96), key=lambda s: off(0, [ring[int(s + sign * k * leap) % 96] for k in range(n)]))
    low, high = (start - 1) / 96.0, (start + 1) / 96.0
    for _i in range(24):
        a, b = low + (high - low) * 0.382, high - (high - low) * 0.382
        if off(a) <= off(b):
            high = b
        else:
            low = a
    start = (low + high) / 2.0
    return off(start), start % 1.0


def _outlines(ps):
    """The profiles as outlines that start at matching places and run the same way round."""
    if not ps[0].isClosed():
        out = [_Outline(ps[0])]
        for p in ps[1:]:
            ways = [_Outline(p), _Outline(p, True)]
            out.append(min(ways, key=lambda o: (o.at(0.0) - out[-1].at(0.0)).Length + (o.at(1.0) - out[-1].at(1.0)).Length))
        return out
    lead = max(range(len(ps)), key=lambda i: (len(ps[i].Edges), -i))      # the one with the most corners
    places, first, out = level(ps), _Outline(ps[lead]), []
    ways = [places[lead].inverse().multVec(first.at(k / 16.0)) for k in range(16)]
    for i, p in enumerate(ps):
        if i == lead:
            out.append(first)
            continue
        o = _Outline(p)
        # no corner for each corner: it may start between two of them
        alike = len(o.legs) == len(first.legs) > 1
        forward, backward = (_match((o, places[i]), ways, alike, back) for back in (False, True))
        o = _Outline(p, backward[0] < forward[0] - 1e-9)
        o.shift = forward[1] if backward[0] >= forward[0] - 1e-9 else (1.0 - backward[1]) % 1.0
        out.append(o)
    return out


def matched(wire, before, place, there, started=False):
    """The closed profile wire, made to start and run round like the profile before it, so that a loft built
    from matching points doesn't twist or fold in. place, there: placements in which the two compare; started:
    where it starts is picked (a connector), only the way round is free. The wire itself when it fits already."""
    try:
        first, o = _Outline(before), _Outline(wire)
        ways = [there.inverse().multVec(first.at(k / 16.0)) for k in range(16)]
        corners = len(o.legs) > 1
        now = _match((_Fixed(o), place), ways, True, False)[0]
        if started:
            tries = [_match((_Fixed(o), place), ways, True, back) + (back,) for back in (False, True)]
        else:
            tries = [_match((o, place), ways, corners, back) + (back,) for back in (False, True)]
        off, start, back = min(tries, key=lambda x: x[0])
        if off > now - 0.01:
            return wire
        return _restarted(wire, o, start, back) or wire
    except Exception as _fw_err:
        App.Console.PrintLog("FreeCAD loftends.py:matched: %s\n" % _fw_err)
        return wire


def fitted(ps):
    """The profiles, each made to start and run round like the one before it (see matched)."""
    if any(isinstance(p, Part.Vertex) or not p.isClosed() for p in ps):
        return ps
    places, out = level(ps), [ps[0]]
    for i in range(1, len(ps)):
        out.append(matched(ps[i], out[-1], places[i], places[i - 1]))
    return out


class _Fixed:
    """An outline that may only start where it starts."""

    def __init__(self, outline):
        self.at, self.joints = outline.at, [0.0, 1.0]


def _restarted(wire, o, start, back):
    """The closed wire starting a part start of the way along it, the other way round with back."""
    edges = list(wire.OrderedEdges)
    if len(edges) > 1:
        k = min(range(len(edges)), key=lambda i: abs(o.joints[i] - start))
        run = edges[k:] + edges[:k]
        if back:
            run = [e.reversed() for e in reversed(run)]
        new, want = Part.Wire(run), wire.OrderedVertexes[k].Point
        after = wire.OrderedVertexes[(k - 1 if back else k + 1) % len(edges)].Point
        ends = [v.Point for v in new.OrderedVertexes[:2]]
        return new if (ends[0] - want).Length < 1e-4 and (ends[1] - after).Length < 1e-4 else None
    edge, seam = edges[0], o.at(start)
    curve = edge.Curve
    if isinstance(curve, Part.Circle):
        axis = V(curve.Axis) * (-1.0 if (edge.Orientation == "Reversed") != back else 1.0)
        circle = Part.Circle(curve.Center, axis, curve.Radius)
        circle.XAxis = seam - curve.Center
        return Part.Wire(circle.toShape())
    low, high = edge.ParameterRange
    spline = curve.toBSpline(low, high)
    at = spline.parameter(seam)
    if min(at - low, high - at) < 1e-6 * (high - low):
        if not back:
            return None
    else:
        spline.setPeriodic()
        spline.insertKnot(at, 1, 0.0)
        knots = spline.getKnots()
        spline.setOrigin(min(range(len(knots)), key=lambda i: abs(knots[i] - at)) + 1)
        spline.setNotPeriodic()
    if (edge.Orientation == "Reversed") != back:
        spline.reverse()
    return Part.Wire(spline.toShape())


def _skin(rows, params, closed):
    """The surface whose rows of poles across the profiles are the curves through rows."""
    line = list(rows[0]) + ([rows[0][0]] if closed else [])
    u = [0.0]
    for p, q in zip(line, line[1:]):
        u.append(u[-1] + max((q - p).Length, 1e-9))
    u = [x / u[-1] for x in u]
    curves = []
    for row in rows:
        c = Part.BSplineCurve()
        if closed:
            c.interpolate(Points=list(row), PeriodicFlag=True, Parameters=u)
            c.setNotPeriodic()
        else:
            c.interpolate(Points=list(row), Parameters=u)
        curves.append(c)
    one = curves[0]
    span = params[-1] - params[0]
    knots = [(p - params[0]) / span for p in params]
    surf = Part.BSplineSurface()
    surf.buildFromPolesMultsKnots([[c.getPole(i + 1) for c in curves] for i in range(one.NbPoles)], one.getMultiplicities(),
                                  [4] + [2] * (len(params) - 2) + [4], one.getKnots(), knots, False, False, one.Degree, 3)
    for k in range(len(params) - 1, 1, -1):
        surf.removeVKnot(k, 1, 1e-7)
    return surf


def through(maker, obj, ps):
    """A loft through three or more profiles whose ends are not both Default: the smooth cubic through the
    matching points of the profiles, leaving each end profile as its constraint says (None: with no curvature).
    None when it is not that case: the plain loft does it."""
    from . import surfacepms as sp
    kinds = [getattr(obj, end + "Constraint", "None") for end in ("Start", "End")]
    if (len(ps) < 3 or kinds == ["Default", "Default"] or obj.Close or getattr(obj, "Connectors", None)
            or any(isinstance(p, Part.Vertex) for p in ps) or len(set(p.isClosed() for p in ps)) != 1):
        return None
    centres = [place.Base for place in level(ps)]
    params = [0.0]
    for a, b in zip(centres, centres[1:]):
        params.append(params[-1] + max((b - a).Length, 1e-9))
    ends = Hold(maker, obj, ps)
    lines = _outlines(ps)
    marks = [0.0]
    for m in sorted(m for line in lines for m in line.marks):
        if 1e-6 < m - marks[-1] and m < 1.0 - 1e-6:
            marks.append(m)
    marks.append(1.0)
    ring = lines[0].closed and not any(line.marks for line in lines)        # one smooth edge round every profile
    best = None
    for count in (24, 48, 96, 192):
        faces = [_strip(ends, lines, params, a, b, count, ring) for a, b in zip(marks, marks[1:])]
        off = max(_stray(surf, params, lines, a, b) for surf, a, b in zip(faces, marks, marks[1:]))
        if best is None or off < best[0]:
            best = (off, faces)
        if off < 1e-6:
            break
    shell = Part.Shell([surf.toShape() for surf in best[1]])
    if len(best[1]) > 1:
        try:
            shell.sewShape()
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD loftends.py:sew: %s\n" % _fw_err)
    return shell


def _strip(ends, lines, params, a, b, count, ring):
    """The loft's surface over the part a..b of the profiles."""
    n = count if ring else max(4, int(count * (b - a)) + 1)
    if ring:
        grid = [[line.at(k / float(n)) for k in range(n)] for line in lines]
    else:
        grid = [line.run(a, b, n) for line in lines]
    slopes = {}
    for end, first in (("Start", True), ("End", False)):
        kind = ends.kinds[end]
        way, ps = (params, grid) if first else ([params[-1] - p for p in reversed(params)], grid[::-1])
        if kind == "None":
            slopes[end] = None
        elif kind == "Default":
            slopes[end] = [_parabola_slope(way[:3], [r[k] for r in ps[:3]]) for k in range(n)]
        else:
            slopes[end] = [w * (3.0 / way[1]) for w in ends.legs(end, ps[0])]
        if slopes[end] is not None and not first:
            slopes[end] = [w * -1.0 for w in slopes[end]]
    columns = []
    for k in range(n):
        at = [r[k] for r in grid]
        m = _slopes(params, at, slopes["Start"][k] if slopes["Start"] else None, slopes["End"][k] if slopes["End"] else None)
        poles = [at[0]]
        for i in range(len(at) - 1):
            third = (params[i + 1] - params[i]) / 3.0
            poles += [at[i] + m[i] * third, at[i + 1] - m[i + 1] * third]
        columns.append(poles + [at[-1]])
    if not ring and all(line.straight(a, b) for line in lines):
        # straight all along every row: two poles are enough
        x, y = columns[0], columns[-1]
        if all((c - (p + (q - p) * (k / (n - 1.0)))).Length < 1e-7
               for k, column in enumerate(columns) for c, p, q in zip(column, x, y)):
            columns = [x, y]
    return _skin([list(row) for row in zip(*columns)], params, ring)


def _stray(surf, params, lines, a, b):
    """How far the surface's crossings with the profiles are from the profiles."""
    span, worst = params[-1] - params[0], 0.0
    for p, line in zip(params, lines):
        iso = surf.vIso((p - params[0]) / span)
        low, high = iso.FirstParameter, iso.LastParameter
        edges = [e for e, _f in line.legs]
        for k in range(24):
            q = iso.value(low + (high - low) * (k + 0.5) / 24.0)
            worst = max(worst, min(e.distToShape(Part.Vertex(q))[0] for e in edges))
    return worst
