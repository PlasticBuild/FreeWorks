# SPDX-License-Identifier: LGPL-2.1-or-later
"""Close loft: a loft that runs on from its last profile into the first one, and a loft along a closed centerline.

FreeCAD's own closed loft matches each profile to the one before it. Where they stand far across each other (three or
five profiles round a ring) it can match the first profile, reached again at the end, the wrong way round: a third of
the ring is missing or turned inside out, and the shape still counts as valid. It has a crease at the first profile too.
Here every point of the first profile runs through its partners on the others and back to itself on one smooth curve.
With a closed centerline the sections in between stand square to it, as they do in a loft with an open one."""
import math

import FreeCAD as App
import numpy as np
import Part

from . import leastturn, loftends

V = App.Vector
TANGENT = math.radians(0.6)     # edges that meet within this run on smoothly
ACROSS = 2e-5                   # how far a face may be from the profiles it runs through
SAME = 5e-4                     # corners of two profiles this close together, by the way round, are joined to each other
THIN = 0.5                      # halfway between two profiles less than this part of the smaller one's area: the page tells
ALONG = 1e-4                    # how far it may be from its sections between two of those it is built through


def param(edge, point):
    """The parameter of the edge at this point on it. A circle counts from 0 to a full turn, an arc of it can run on past
    that."""
    low, high = edge.ParameterRange
    on = edge.Curve.parameter(point)
    if edge.Curve.isPeriodic():
        turn = edge.Curve.LastParameter - edge.Curve.FirstParameter
        on += turn * round(((low + high) / 2.0 - on) / turn)
    return min(max(on, low), high)


def up_to(edge, point):
    """The length of the edge from the low end of its range to this point on it."""
    low, on = edge.FirstParameter, param(edge, point)
    return edge.Curve.length(low, on) if on > low else 0.0


def corner(line, share):
    """Whether the outline has a corner here."""
    a, b, c = line.at((share - 2e-6) % 1.0 if line.closed else share - 2e-6), line.at(share), line.at((share + 2e-6) % 1.0)
    return (b - a).Length > 1e-12 and (c - b).Length > 1e-12 and (b - a).getAngle(c - b) > TANGENT


class Centerline:
    """A closed centerline by the length along it, from its own start."""

    def __init__(self, wire):
        self.wire, self.edges, self.joints = wire, [], [0.0]
        for edge in wire.OrderedEdges:
            low, high = edge.ParameterRange
            self.edges.append((edge, low, high) if edge.Orientation != "Reversed" else (edge, high, low))
        for (a, _low, high), (b, low, _high) in zip(self.edges, self.edges[1:] + self.edges[:1]):
            if (a.valueAt(high) - b.valueAt(low)).Length > 1e-4:
                raise ValueError("The centerline's edges don't follow each other.")
            self.joints.append(self.joints[-1] + a.Length)
        self.length, self.back = self.joints[-1], False
        for joint in self.joints[1:]:
            if self._spot(joint, 1e-6)[1].getAngle(self._spot(joint, -1e-6)[1]) > TANGENT:
                raise ValueError("The centerline has a sharp corner. Round it off with a Sketch Fillet first")

    def _spot(self, along, side=0.0):
        along = (along + side) % self.length
        k = max(0, min(len(self.edges) - 1, sum(1 for j in self.joints[1:-1] if j <= along)))
        edge, first, last = self.edges[k]
        part = min(max(along - self.joints[k], 0.0), edge.Length)
        on = edge.getParameterByLength(part if last > first else edge.Length - part)
        way = V(edge.tangentAt(on)).normalize()
        return edge.valueAt(on), way if last > first else way * -1.0

    def at(self, along):
        """(the point, the way the centerline runs there)."""
        point, way = self._spot(-along if self.back else along)
        return point, way * -1.0 if self.back else way

    def nearest(self, point):
        """The length at which it passes nearest to this point."""
        best = None
        for (edge, first, last), start in zip(self.edges, self.joints):
            away, pairs, _info = edge.distToShape(Part.Vertex(point))
            if best is None or away < best[0] - 1e-9:
                part = up_to(edge, pairs[0][0])
                best = away, start + (part if last > first else edge.Length - part)
        return (-best[1] if self.back else best[1]) % self.length

    def turned(self):
        self.back = not self.back

    def places(self, profiles, closed):
        """The lengths at which the profiles stand, from the first one on, in the order they are picked. Between two
        profiles of an open loft it is the shorter way round."""
        from . import surfacepms as sp
        middles = [Part.Face(p).CenterOfMass if p.isClosed() else sp._centre(p) for p in profiles]
        for _way in (0, 1):
            first = self.nearest(middles[0])
            out = [(self.nearest(m) - first) % self.length for m in middles]
            out[0] = 0.0
            near = 1e-6 * self.length
            if (all(b - a > near for a, b in zip(out, out[1:])) and self.length - out[-1] > near
                    and (closed or len(out) > 2 or out[1] <= 0.5 * self.length + near)):
                return first, out
            self.turned()
        raise ValueError("Pick the profiles in the order in which they stand along the centerline")

    def part(self, first, length):
        """The centerline from here on for this length, as a wire."""
        if self.back:
            first = (-first - length) % self.length
        first, pieces, left = first % self.length, [], length
        k = max(0, min(len(self.edges) - 1, sum(1 for j in self.joints[1:-1] if j <= first)))
        start = first - self.joints[k]
        while left > 1e-7:
            edge, low, high = self.edges[k]
            stop = min(edge.Length, start + left)
            if stop - start > 1e-7:
                ends = [edge.getParameterByLength(x if high > low else edge.Length - x) for x in (start, stop)]
                pieces.append(edge.Curve.toShape(*sorted(ends)))
            left -= stop - start
            k, start = (k + 1) % len(self.edges), 0.0
        return Part.Wire(pieces)


def _matrix(turn):
    return np.array([list(turn.multVec(axis)) for axis in (V(1, 0, 0), V(0, 1, 0), V(0, 0, 1))])


def _smooth(x):
    return x * x * x * (x * (6.0 * x - 15.0) + 10.0)


def _slopes(params, rows):
    """The slopes at rows of the smooth closed curve through them. params: one more than rows, back at the first."""
    n, h = len(rows), np.diff(params)
    left, right = np.zeros((n, n)), np.zeros_like(rows)
    for i in range(n):
        a, b = h[i - 1], h[i]
        left[i, (i - 1) % n] += b
        left[i, i] += 2.0 * (a + b)
        left[i, (i + 1) % n] += a
        right[i] = 3.0 * ((rows[i] - rows[i - 1]) * (b / a) + (rows[(i + 1) % n] - rows[i]) * (a / b))
    return np.linalg.solve(left, right.reshape(n, -1)).reshape(rows.shape)


class _Turns:
    """The planes across a closed way: they turn with it and not about it. What is left when it is back at its start (a
    way that doesn't lie in a plane) is spread evenly over it."""

    def __init__(self, ways, lengths):
        """ways: the direction at each of lengths; the last one is the first again."""
        self.ways, self.lengths, self.turns = ways, lengths, [leastturn.onto(V(0, 0, 1), ways[0])]
        for a, b in zip(ways, ways[1:]):
            self.turns.append(leastturn.onto(a, b) * self.turns[-1])
        x = (self.turns[0].inverted() * self.turns[-1]).multVec(V(1, 0, 0))
        self.over = math.degrees(math.atan2(x.y, x.x))

    def at(self, along, way):
        k = max(0, min(len(self.lengths) - 1, int(np.searchsorted(self.lengths, along + 1e-9)) - 1))
        turn = leastturn.onto(self.ways[k], way) * self.turns[k]
        return turn * App.Rotation(V(0, 0, 1), -self.over * along / self.lengths[-1])


class _Profiles:
    """The profiles as outlines that start at matching places and run the same way round. at(u) gives the points u of the
    way round on all of them; corners go to corners where the profiles have as many of them."""

    def __init__(self, profiles, places, merge):
        self.closed = profiles[0].isClosed()
        self.sharp = [self.closed and len(p.OrderedEdges) == 1 and self._corner(loftends._Outline(p), 0.0) for p in profiles]
        most = max(len(p.OrderedEdges) for p in profiles)
        leads = [i for i, p in enumerate(profiles) if len(p.OrderedEdges) == most]
        if any(self.sharp[i] for i in leads):
            leads = [i for i in leads if self.sharp[i]]
        tries = [(i, self._matched(profiles, places, i)) for i in leads[:8]]
        if len(tries) > 1:          # the one that leaves the least twist all the way round, whichever is picked first
            tries.sort(key=lambda row: round(self._twist(row[1], places), 6))
        lead, self.lines = tries[0]
        self._shares(most, self.lines[lead], merge)

    def _matched(self, profiles, places, lead):
        first, count = loftends._Outline(profiles[lead]), len(profiles[lead].OrderedEdges)
        spots = range(16 if self.closed else 17)
        ways, lines = [places[lead].inverse().multVec(first.at(k / 16.0)) for k in spots], []
        turning = _turning(ways)
        for i, profile in enumerate(profiles):
            line, into = loftends._Outline(profile), places[i].inverse()
            if i == lead:
                line = first
            elif not self.closed:
                line = min((loftends._Outline(profile, back) for back in (False, True)),
                           key=lambda o: sum((into.multVec(o.at(k / 16.0)) - ways[k]).Length for k in spots))
            else:
                fixed = self.sharp[i] and self.sharp[lead]
                back = _turning([into.multVec(line.at(k / 16.0)) for k in spots]) * turning < 0
                start = 0.0 if fixed else loftends._match((line, places[i]), ways, len(line.legs) == count > 1, back)[1]
                # the best start is often a corner, found to a millionth: without this a face a millionth wide is left there
                start = min(line.joints[:-1], key=lambda j: _round(j - start)) if any(
                    _round(j - start) < 1e-5 for j in line.joints[:-1]) else start
                line = loftends._Outline(profile, back)
                line.shift = (1.0 - start) % 1.0 if back else start
            lines.append(line)
        return lines

    def _twist(self, lines, places):
        rows = [[place.inverse().multVec(line.at(k / 16.0)) for k in range(16)] for line, place in zip(lines, places)]
        rows = [[q * (16.0 / max(sum(w.Length for w in row), 1e-9)) for q in row] for row in rows]
        return sum((a - b).Length for i, row in enumerate(rows) for a, b in zip(rows[i - 1], row))

    def _corner(self, line, share):
        return corner(line, share)

    def _shares(self, count, first, merge):
        """marks: where a face ends, by u; joints: where edges meet, corners or not; maps: from u to each outline."""
        whole = _from_start(first.marks)
        self.maps, found = [None] * len(self.lines), {}
        rows = [(i, line, _from_start(line.marks)) for i, line in enumerate(self.lines)]
        alike = [len(line.legs) == count > 1 and own[0] < 1e-6 for _i, line, own in rows]
        for i, line, own in sorted(rows, key=lambda row: not alike[row[0]]):
            seam = [(1.0 - line.shift) % 1.0] if self.sharp[i] else []
            corners = own[:-1] if len(line.legs) > 1 else seam
            if alike[i]:
                keys, self.maps[i] = whole[:-1], (whole, own)
            else:                       # its corners stand where the faces end, so that the faces meet there
                if self.closed and 0.0 in found:
                    corners = sorted(m - 1.0 if m > 1.0 - SAME else m for m in corners)
                keys = [min((x for x in found if abs(x - m) < SAME), key=lambda x: abs(x - m), default=m) for m in corners]
                if any(b <= a for a, b in zip(keys, keys[1:])):
                    keys = corners = own[:-1]
                ends = {0.0: 0.0, **dict(zip(keys, corners))}
                self.maps[i] = [*ends, 1.0], [*ends.values(), 1.0 + ends[0.0]]
            for key, m in zip(keys, corners):
                found[key] = found.get(key, False) or not merge or bool(seam) or self._corner(line, m)
        inner = sorted(found)
        if self.closed:
            self.marks = [u for u in inner if found[u]]
            if self.marks:
                self.marks.append(self.marks[0] + 1.0)
        else:
            self.marks = sorted({0.0, 1.0, *(u for u in inner if found[u])})
        self.joints = inner

    def at(self, u, side=0.0):
        out = []
        for line, (whole, own) in zip(self.lines, self.maps):
            v = u % 1.0 if self.closed and not (u == 1.0 and side <= 0) else u
            if self.closed and side < 0 and v < 1e-12:
                v = 1.0
            out.append(list(line.at(float(np.interp(v, whole, own)), side)))
        return np.array(out)

    def straight(self, a, b):
        if any(a + 1e-9 < u + n < b - 1e-9 for u in self.joints for n in (0.0, 1.0)):
            return False                # more than one edge, such as the round corners and the line between them
        middle = ((a + b) / 2.0) % 1.0
        return all(line.straight(*2 * [float(np.interp(middle, whole, own))]) for line, (whole, own) in zip(self.lines, self.maps))

    def grid(self, a, b, straight):
        """(the shares, the points of every profile at them) from a to b, close enough together for a smooth curve through
        them; a full turn without a corner runs on into itself."""
        ring = b is None
        a, b = (0.0, 1.0) if ring else (a, b)
        if straight and self.straight(a, b):
            return [a, b], np.stack([self.at(a, 1.0), self.at(b, -1.0)], 1)
        inner = [u + n for u in self.joints for n in (0.0, 1.0) if a + 1e-6 < u + n < b - 1e-6]
        count = 16 if ring else max(4, int(math.ceil(16 * (b - a))))
        shares = [a, *inner, b]
        shares = sorted(shares + [s for s in (a + (b - a) * k / count for k in range(1, count))
                                  if min(abs(s - t) for t in shares) > 0.2 * (b - a) / count])
        known = {}

        def points(u):
            if u not in known:
                known[u] = self.at(u, 1.0 if u == a and not ring else -1.0 if u == b and not ring else 0.0)
            return known[u]
        while True:
            rows = np.stack([points(u) for u in (shares[:-1] if ring else shares)], 1)
            curves = [_through([V(*q) for q in row], shares, ring) for row in rows]
            middles = [(u + v) / 2.0 for u, v in zip(shares, shares[1:])]
            off = [max(_beside(curve.value(m) - V(*q), curve.tangent(m)[0]) for curve, q in zip(curves, points(m)))
                   for m in middles]
            if max(off) <= ACROSS or len(shares) > 240:
                break
            shares = _halved(shares, [x > ACROSS / 4.0 for x in off])
        return shares, rows


def _outlines(profiles, places, joined, merge):
    if not joined:
        return _Profiles(profiles, places, merge)
    from . import loftjoin
    return loftjoin.Joined(profiles, places, joined, merge)


def _round(way):
    """How far apart two places on an outline are, by a part of the way round it."""
    return abs((way + 0.5) % 1.0 - 0.5)


def _from_start(marks):
    """An outline's marks with the one it starts at as 0: a start on a corner can come out as 0.9999999999999999."""
    return sorted({0.0 if m > 1.0 - 1e-9 else m for m in marks}) + [1.0] if marks else [0.0, 1.0]


def _beside(off, way):
    """How far this is off to the side of the way a line runs; along it the line stays the same."""
    return (off - way * (off.dot(way) / max(way.dot(way), 1e-12))).Length


def _turning(points):
    """Over 0 where these points run counterclockwise in the plane they stand in."""
    return sum(a.x * b.y - a.y * b.x for a, b in zip(points, points[1:] + points[:1]))


def _halved(stops, wide):
    """The stops with the wide stretches halved, and any stretch much wider than the one beside it."""
    out = [stops[0]]
    for i, (a, b) in enumerate(zip(stops, stops[1:])):
        out += [(a + b) / 2.0, b] if wide[i] else [b]
    more = [True]
    while any(more):
        steps = [b - a for a, b in zip(out, out[1:])]
        more = [s > 4.01 * min(steps[i - 1], steps[(i + 1) % len(steps)]) for i, s in enumerate(steps)]
        out = sorted(out + [(out[i] + out[i + 1]) / 2.0 for i, m in enumerate(more) if m])
    return out


def _through(points, shares, ring):
    curve = Part.BSplineCurve()
    if ring:
        curve.interpolate(Points=points, PeriodicFlag=True, Parameters=shares)
        curve.setNotPeriodic()
    else:
        curve.interpolate(Points=points, Parameters=shares)
    return curve


def _poles(rows, slopes, params):
    """The poles, a row each, of the smooth closed curves through rows with these slopes: simple knots at params."""
    return _lines(np.concatenate([rows, rows[:1]]), np.concatenate([slopes, slopes[:1]]), params)


def _lines(ends, bends, params):
    """The poles of the smooth curves through ends, a row for each of params, with these slopes."""
    count = len(ends) - 1
    knots, out = [params[0]] * 4 + list(params[1:-1]) + [params[-1]] * 4, []
    for j in range(count + 3):
        around = knots[j + 1:j + 4]
        k = min(max(int(np.searchsorted(params, around[1], "right")) - 1, 0), count - 1)
        a, h = params[k], params[k + 1] - params[k]
        points = [ends[k], ends[k] + bends[k] * (h / 3.0), ends[k + 1] - bends[k + 1] * (h / 3.0), ends[k + 1]]
        for knot in around:         # the curve's own polar form at the three knots
            f = (knot - a) / h
            points = [p * (1.0 - f) + q * f for p, q in zip(points, points[1:])]
        out.append(points[0])
    return out


def _face(rows, slopes, params, shares, ring):
    """The face whose lines round the ring are the smooth curves through rows with these slopes."""
    lines = _poles(rows, slopes, params)
    if len(shares) == 2:
        poles, mults, knots, degree = [[V(*line[k]) for line in lines] for k in (0, 1)], [2, 2], [0.0, 1.0], 1
    else:
        curves = [_through([V(*q) for q in line], shares, ring) for line in lines]
        one = curves[0]
        poles = [[curve.getPole(k + 1) for curve in curves] for k in range(one.NbPoles)]
        mults, knots, degree = one.getMultiplicities(), one.getKnots(), one.Degree
    surface = Part.BSplineSurface()
    surface.buildFromPolesMultsKnots(poles, mults, [4] + [1] * (len(params) - 2) + [4], knots, [float(p) for p in params],
                                     False, False, degree, 3)
    return surface.toShape()


def _shell(faces):
    shell = Part.makeShell(faces)
    if len(faces) > 1:
        shell.sewShape(1e-5)
        shell = shell if shell.ShapeType == "Shell" else shell.Shells[0] if len(shell.Shells) == 1 else Part.makeShell(faces)
    return shell.reversed() if shell.isClosed() and shell.Volume < 0 else shell      # its outside faces out


def _strips(profiles, straight):
    """The stretches of the way round that get a face each: (shares, points on every profile, whether it is a full turn)."""
    if not profiles.marks:
        yield profiles.grid(0.0, None, False) + (True,)
        return
    for a, b in zip(profiles.marks, profiles.marks[1:]):
        yield profiles.grid(a, b, straight) + (False,)


def _check(profiles, line):
    if any(isinstance(p, Part.Vertex) for p in profiles):
        raise ValueError("Close loft takes profiles only, no points")
    if len({p.isClosed() for p in profiles}) > 1:
        raise ValueError("Close loft takes closed profiles or open ones, not both")
    if len(profiles) < (2 if line else 3):
        raise ValueError("Close loft needs three profiles or more")


def _area(points):
    """The area inside this closed run of points, looked at from where it is widest."""
    arms = points - points.mean(0)
    return float(np.linalg.norm(np.cross(arms, np.roll(arms, -1, 0)).sum(0))) / 2.0


def _thin(rows, slopes, params):
    """The two profiles that a loft gets thin between, by their numbers, None for any other. The lines from profile to profile
    don't know of a ring's middle: where two profiles face away from each other, they cross over to the other side of it."""
    gaps, after = np.diff(params)[:, None, None], (np.arange(len(rows)) + 1) % len(rows)
    middles = 0.5 * (rows + rows[after]) + gaps / 8.0 * (slopes - slopes[after])
    ends = [_area(row) for row in rows]
    parts = [_area(middle) / max(min(ends[i], ends[k]), 1e-12) for i, (middle, k) in enumerate(zip(middles, after))]
    i = int(np.argmin(parts))
    return (i, int(after[i])) if parts[i] < THIN else None


def closed(profiles, line=None, guides=None, influence="Global", sections=12, joined=(), merge=True, tell=None):
    """The skin of the closed loft through these profiles. line: a closed centerline; guides: curves the sections along it
    cross on the way; sections: how many of them at least; joined: the connectors, a point on each profile for each of them
    (loftjoin); merge: edges that meet smoothly give one face; tell: is called with the two profiles between which
    it gets thin."""
    _check(profiles, line)
    from . import surfacepms as sp
    if line is not None:
        return _along(profiles, line, guides, influence, sections, joined, merge)
    middles, count = [V(sp._centre(p)) for p in profiles], len(profiles)
    params = np.cumsum([0.0] + [max((middles[(i + 1) % count] - middles[i]).Length, 1e-9) for i in range(count)])
    ways = []
    for i, profile in enumerate(profiles):
        ahead = middles[(i + 1) % count] - middles[i - 1]
        way = _square(profile, ahead)
        if way.Length < 1e-9:
            raise ValueError("Two profiles of this closed loft stand in the same place")
        ways.append(way.normalize())
    turns = _Turns(ways + ways[:1], params)
    places = [App.Placement(m, turns.at(s, w)) for m, s, w in zip(middles, params, ways)]
    outlines, strips = _outlines(profiles, places, joined, merge), []
    for shares, rows, ring in _strips(outlines, True):
        strips.append((rows, _slopes(params, rows), shares, ring))
    if tell and outlines.closed:
        pair = _thin(*(np.concatenate([strip[k] for strip in strips], 1) for k in (0, 1)), params)
        if pair:
            tell(*pair)
    return _shell([_face(rows, slopes, params, shares, ring) for rows, slopes, shares, ring in strips])


def _square(profile, ahead):
    """The direction square to the profile, on the side the loft goes on to."""
    plane = profile.findPlane()
    way = V(plane.Axis) if plane is not None else V(ahead)
    return way * -1.0 if way.dot(ahead) < 0 else way


def _along(profiles, line, guides, influence, sections, joined, merge):
    from . import surfacepms as sp
    first, places = line.places(profiles, True)
    whole, count = line.length, len(profiles)
    spots = [line.at(first + s) for s in places]
    table = np.linspace(0.0, whole, 961)
    turns = _Turns([line.at(first + s)[1] for s in table[:-1]] + [spots[0][1]], table)
    ends, gaps = places + [whole], [b - a for a, b in zip(places, places[1:] + [whole])]
    level = [turns.at(s, way) for s, (_p, way) in zip(places, spots)]
    tilts = [level[k].inverted().multVec(_square(p, spots[k][1]).normalize()) for k, p in enumerate(profiles)]

    def frame(s):
        """(the point, the turn) of the section at s: a profile's own there, square to the centerline from half way on."""
        point, way = line.at(first + s)
        lean = V(0, 0, 1)
        k = max(0, min(count - 1, int(np.searchsorted(ends, s + 1e-9)) - 1))
        for tilt, away in ((tilts[k], s - ends[k]), (tilts[(k + 1) % count], ends[k + 1] - s)):
            lean += (tilt - V(0, 0, 1)) * (1.0 - _smooth(min(1.0, 2.0 * max(away, 0.0) / gaps[k])))
        turn = turns.at(s, way)
        return point, turn * leastturn.onto(V(0, 0, 1), lean.normalize()) if (lean - V(0, 0, 1)).Length > 1e-12 else turn
    frames = [frame(s) for s in places]
    outlines = _outlines(profiles, [App.Placement(p, turn) for p, turn in frames], joined, merge)
    strips = list(_strips(outlines, not guides or influence == "Global" and len(guides) < 3))
    grid = np.concatenate([rows for _shares, rows, _ring in strips], 1)
    local = np.stack([(row - np.array(list(p))) @ _matrix(turn).T for row, (p, turn) in zip(grid, frames)])
    pull = None
    if guides:
        flat = [[V(*q) for q in row] for row in local]
        pull = sp._CenterlineGuides(profiles, [(s, [row], turn, p) for s, row, (p, turn) in zip(places, flat, frames)],
                                    guides, influence, True)
        local = np.concatenate([local, np.array([[list(q) for q in row] for row in pull.hits])], 1)
    ringed = np.array(ends)
    bends = _slopes(ringed, local)
    known = {}

    def section(s):
        if s in known:
            return known[s]
        k = max(0, min(count - 1, int(np.searchsorted(ends, s + 1e-9)) - 1))
        h = gaps[k]
        f, after = (s - ends[k]) / h, (k + 1) % count
        row = (local[k] * ((1 + 2 * f) * (1 - f) ** 2) + bends[k] * (h * f * (1 - f) ** 2)
               + local[after] * (f * f * (3 - 2 * f)) - bends[after] * (h * f * f * (1 - f)))
        point, turn = frame(s)
        if pull is not None:
            if min(f, 1 - f) * h > 1e-7:
                pull.near = [None] * len(guides)
                row = np.array([list(q) for q in pull.moved([V(*q) for q in row], point, turn)])
            else:
                row = row[:-len(guides)]
        known[s] = np.array(list(point)) + row @ _matrix(turn), np.array(list(turn.multVec(V(0, 0, 1))))
        return known[s]
    stops = sorted({round(s, 9) for s in (j if not line.back else -j for j in line.joints[:-1]) for s in [(s - first) % whole]
                    if min(abs(s - e) for e in ends) > 1e-4 * whole} | set(ends))
    fine = whole / max(int(sections), 4 * count)
    stops = [a + (b - a) * i / n for a, b in zip(stops, stops[1:]) for n in [int(math.ceil((b - a) / fine - 1e-6))]
             for i in range(n)] + [whole]
    allowed = max(ALONG, 1e-6 * whole)
    while True:
        rows = np.stack([section(s)[0] for s in stops[:-1]])
        slopes, h = _slopes(np.array(stops), rows), np.diff(stops)[:, None, None]
        half = 0.5 * (rows + np.roll(rows, -1, 0)) + h / 8.0 * (slopes - np.roll(slopes, -1, 0))
        true = np.stack([section((a + b) / 2.0)[0] for a, b in zip(stops, stops[1:])])
        way = slopes + np.roll(slopes, -1, 0)
        off = half - true
        off -= way * ((off * way).sum(2) / np.maximum((way * way).sum(2), 1e-12))[:, :, None]       # beside the line only
        off = np.linalg.norm(off, axis=2).max(1)
        if off.max() <= allowed or len(stops) > 300:
            break
        stops = _halved(stops, off > allowed / 4.0)
    square = np.stack([section(s)[1] for s in stops[:-1]])
    if (np.einsum("ijk,ik->ij", slopes, square) <= 0).any():
        raise ValueError("The profiles are too wide for the centerline's bends: the loft would run into itself")
    faces, start = [], 0
    for shares, points, ring in strips:
        stop = start + points.shape[1]
        faces.append(_face(rows[:, start:stop], slopes[:, start:stop], np.array(stops), shares, ring))
        start = stop
    return _shell(faces)


def stretch(profiles, line):
    """The part of a closed centerline an open loft follows, from its first profile to the last one."""
    first, places = line.places(profiles, False)
    return line.part(first, places[-1])
