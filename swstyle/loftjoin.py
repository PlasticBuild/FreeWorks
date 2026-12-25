# SPDX-License-Identifier: LGPL-2.1-or-later
"""A loft's connectors: points picked on its profiles that are joined to each other.

A connector is one point on each profile, at a corner or anywhere along an edge. The loft runs from one to the next along
a line of its own; the stretches between two connectors go with each other, and so do the corners in them where every
profile has as many. Where nothing has a corner the faces run on smoothly through the connector.

The feature keeps the points in Connectors, the first one of every profile, then the second one of every profile. A point
along an edge has that edge there and its place on it, a part of the edge's length, in ConnectorAt: one number for each
edge in Connectors, in the same order."""
import math

import FreeCAD as App
import numpy as np
import Part

from . import loftends, loftring

V = App.Vector
ON = 1e-3               # how far a picked point may be from the profile it is on
DEGREE = 5              # of the faces along the profiles
EXACT = 2e-8            # how far a face may be from the profiles: more than this leaves slivers in the next feature
APART = 0.02            # sides that cross this far from each other, as a part of the way round: the loft runs through itself
EVEN = 1e-6             # how far the weights may be from their own curve
SPANS = 64              # the most pieces between two corners
CROSS = "The connectors cross: put them in the same order round every profile."
FOLDS = ("The loft runs through itself between the profiles. Move the points of a connector so that they lie more across from "
         "each other, or use Reset Connectors.")


# --------------------------------------------------------------------------- the picks
def _is_edge(sub):
    from . import surfacepms as sp
    return sp._kind(sub) == "Edge"


def _picks(obj):
    from . import surfacepms as sp
    return sp.items(getattr(obj, "Connectors", None))


def points(obj):
    """The picked points, in their order."""
    from . import surfacepms as sp
    places, out = list(getattr(obj, "ConnectorAt", None) or []), []
    picks = _picks(obj)
    if sum(1 for _source, sub in picks if _is_edge(sub)) not in (0, len(places)):
        raise ValueError("A connector has lost its place on an edge. Use Reset Connectors and set them again.")
    for source, sub in picks:
        try:
            shape = sp._shape(source, sub)
        except Exception:
            raise ValueError("A connector's point on %s is gone. Use Reset Connectors, or pick another one." % source.Label)
        out.append(along(shape, places.pop(0)) if _is_edge(sub) else V(shape.Point))
    return out


def along(edge, part):
    """The point this part of the edge's length from its start."""
    return edge.valueAt(edge.getParameterByLength(min(max(part, 0.0), 1.0) * edge.Length))


def locate(source, point):
    """(the element of a picked object at this point, its place on it): (Vertex2, None) or (Edge3, 0.25)."""
    from . import surfacepms as sp
    shape = sp._whole(source)
    for i, vertex in enumerate(shape.Vertexes):
        if (vertex.Point - point).Length < 1e-6:
            return "Vertex%d" % (i + 1), None
    away, i = min((edge.distToShape(Part.Vertex(point))[0], i) for i, edge in enumerate(shape.Edges))
    if away > ON:
        raise ValueError("This point is not on %s." % source.Label)
    return "Edge%d" % (i + 1), part_of(shape.Edges[i], point)


def part_of(edge, point):
    """The part of the edge's length from its start to the place nearest to this point."""
    return min(loftring.up_to(edge, edge.distToShape(Part.Vertex(point))[1][0][0]) / edge.Length, 1.0)


def removed(obj, row):
    """The page takes the pick at this row out of Connectors: its place on an edge goes with it."""
    subs = [sub for _source, sub in _picks(obj)]
    places = list(getattr(obj, "ConnectorAt", None) or [])
    if 0 <= row < len(subs) and _is_edge(subs[row]):
        i = sum(1 for sub in subs[:row] if _is_edge(sub))
        obj.ConnectorAt = places[:i] + places[i + 1:]


def write(obj, rows):
    """Sets the connectors: for each of them (the picked object, its element, its place or None) on every profile."""
    picks = [pick for row in rows for pick in row]
    places = [float(at) for _source, _sub, at in picks if at is not None]
    if places and not hasattr(obj, "ConnectorAt"):
        obj.addProperty("App::PropertyFloatList", "ConnectorAt", "SWStyle", "", 4)
    if hasattr(obj, "ConnectorAt"):
        obj.ConnectorAt = places
    obj.Connectors = [(source, [sub]) for source, sub, _at in picks]


def chains(obj, profiles):
    """[[a point on each profile], ...]: the connectors, [] without any."""
    return [[point for point, _pick in chain] for chain in rows(obj, profiles)]


def rows(obj, profiles):
    """[[(a point, (the picked object, its element, its place on it or None)) for each profile], ...], as write() takes
    the picks."""
    found = points(obj)
    if not found or len(profiles) < 2 or len(profiles) == 2 and any(isinstance(p, Part.Vertex) for p in profiles):
        return []
    if any(isinstance(p, Part.Vertex) for p in profiles):
        raise ValueError("A loft that ends in a point takes no connectors. Use Reset Connectors.")
    own, places = [[] for _profile in profiles], list(getattr(obj, "ConnectorAt", None) or [])
    for point, (source, sub) in zip(found, _picks(obj)):
        away, i = min((p.distToShape(Part.Vertex(point))[0], i) for i, p in enumerate(profiles))
        if away > ON:
            raise ValueError("A connector's point is not on a profile. Use Reset Connectors, or pick another one.")
        own[i].append((point, (source, sub, places.pop(0) if _is_edge(sub) else None)))
    if len({len(row) for row in own}) > 1:
        raise ValueError("A connector needs a point on each profile: there are %s of them."
                         % " and ".join(str(len(row)) for row in own))
    return [list(chain) for chain in zip(*own)]


def nearest(outline, share, step, off):
    """The place on this outline, within a step of share, where off(point) is least."""
    low, high = (share - step, share + step) if outline.closed else (max(share - step, 0.0), min(share + step, 1.0))

    def at(s):
        return outline.at(s % 1.0 if outline.closed else s)
    for _step in range(40):
        a, b = low + (high - low) * 0.382, high - (high - low) * 0.382
        low, high = (low, b) if off(at(a)) <= off(at(b)) else (a, high)
    return at((low + high) / 2.0)


def _partner(profiles, places, i, j, point, taken):
    """The point on profile j that lies the same way from its middle as this point of profile i, a corner for a corner."""
    way, back = places[i].inverse().multVec(point), places[j].inverse()

    def off(q):
        q = back.multVec(q)
        return q.getAngle(way) if min(q.Length, way.Length) > 1e-9 else 0.0
    if any((v.Point - point).Length < 1e-6 for v in _corners(profiles[i])):
        there = [V(v.Point) for v in _corners(profiles[j]) if all((v.Point - q).Length > 1e-6 for q in taken)]
        if there:
            return min(there, key=off)
    outline = loftends._Outline(profiles[j])
    share = min((k / 360.0 for k in range(360 if outline.closed else 361)), key=lambda s: off(outline.at(s)))
    return nearest(outline, share, 1.0 / 360, off)


def follow(obj, profiles, sources):
    """After the list of profiles has changed: the connectors' points on a profile that isn't there any more go, and a new
    profile gets a point for each connector. True when the connectors were changed."""
    own, places = [[] for _profile in profiles], list(getattr(obj, "ConnectorAt", None) or [])
    if not profiles or any(isinstance(p, Part.Vertex) for p in profiles):
        return False
    try:
        for point, (source, sub) in zip(points(obj), _picks(obj)):
            at = places.pop(0) if _is_edge(sub) else None
            away, i = min((p.distToShape(Part.Vertex(point))[0], i) for i, p in enumerate(profiles))
            if away <= ON:
                own[i].append((point, (source, sub, at)))
    except ValueError:
        return False            # the page says why
    count, levels = max(len(row) for row in own), loftends.level(profiles)
    full = [i for i, row in enumerate(own) if len(row) == count]
    if any(0 < len(row) < count for row in own):
        return False
    for j, row in enumerate(own):
        i = min(full, key=lambda i: abs(i - j))
        for point, _pick in own[i] if not row else ():
            to = _partner(profiles, levels, i, j, point, [q for q, _pick in row])
            row.append((to, (sources[j],) + locate(sources[j], to)))
    old = [(source.Name, sub) for source, sub in _picks(obj)]
    new = [[pick for _point, pick in chain] for chain in zip(*own)]
    if sorted(old) == sorted((source.Name, sub) for chain in new for source, sub, _at in chain):
        return False
    write(obj, new)
    return True


_built = {}             # (document, feature): the skin of the loft before its faces were merged, its profiles


def note(obj, skin, profiles):
    """Keeps what a loft without connectors was made of, for the lines that show how its profiles go with each other."""
    if getattr(obj, "Grown", None):         # the walls of a Thin Feature
        return
    while len(_built) > 3:
        _built.pop(next(iter(_built)))
    _built[obj.Document.Name, obj.Name] = skin, profiles


def forget(obj):
    _built.pop((obj.Document.Name, obj.Name), None)


def built(obj):
    return _built.get((obj.Document.Name, obj.Name))


def rails(skin, profiles, start=None):
    """[[a point on each profile], ...]: the edges of the skin that run from profile to profile. start: only the one that
    passes nearest to this point."""
    out, edges = [], list(skin.Edges)
    if start is not None:
        near = Part.Vertex(start)
        edges.sort(key=lambda e: round(e.distToShape(near)[0], 7))
    for edge in edges:
        low, high = edge.ParameterRange
        spots = [edge.valueAt(low + (high - low) * part) for part in (0.0, 0.31, 0.5, 1.0)]
        if any(all(p.distToShape(Part.Vertex(q))[0] < 1e-4 for q in spots) for p in (profiles[0], profiles[-1])):
            continue            # an edge of a profile
        row = [edge.distToShape(p) for p in profiles]
        if max(away for away, _pairs, _info in row) > ON:
            continue
        row = [V(pairs[0][1]) for _away, pairs, _info in row]
        if not any(all((p - q).Length < 1e-5 for p, q in zip(row, known)) for known in out):
            out.append(row)
        if start is not None:
            break
    return out


def of(obj, profiles):
    """The connectors of a loft that is being built through these profiles: a solid Loft hands over its own."""
    given = getattr(obj, "Joined", None)
    return chains(obj, profiles) if given is None else given


def moved(joined, profiles, grown):
    """The connectors on the profiles grown or shrunk for Thin Feature: a corner goes to its corner."""
    out = []
    for chain in joined:
        row = []
        for point, old, new in zip(chain, profiles, grown):
            if new is old:
                row.append(point)
                continue
            corner = any((v.Point - point).Length < 1e-6 for v in _corners(old))
            there = _corners(new) if corner else []
            row.append(V(min(there, key=lambda v: (v.Point - point).Length).Point) if there
                       else new.distToShape(Part.Vertex(point))[1][0][0])
        out.append(row)
    return out


def _corners(wire):
    return list(wire.OrderedVertexes) if len(wire.OrderedEdges) > 1 else []


# --------------------------------------------------------------------------- the way round
def share(line, point):
    """Where on the outline this point is, a part of the way from its first edge's start."""
    best = None
    for (edge, forward), a, b in zip(line.legs, line.joints, line.joints[1:]):
        away = edge.distToShape(Part.Vertex(point))[0]
        if best is not None and away > best[0] - 1e-9:
            continue
        part = part_of(edge, point)
        part = part if forward else 1.0 - part
        near = 1e-7 / edge.Length
        best = away, a if part < near else b if part > 1.0 - near else a + (b - a) * part
    return best[1] % 1.0 if line.closed else best[1]


class Joined(loftring._Profiles):
    """The profiles as outlines that go with each other from connector to connector. u: 0 to 1 round all of them.
    guided: joined are the places of guide curves, where no face ends unless a profile has a joint there."""

    def __init__(self, profiles, places, joined, merge, guided=False):
        self.closed = profiles[0].isClosed()
        if any(p.isClosed() != self.closed for p in profiles):
            raise ValueError("Connectors need closed profiles or open ones, not both.")
        self.merge, self.guided = merge, guided
        self.lines = self._lines(profiles, places, joined)
        found = [[share(line, chain[i]) for chain in joined] for i, line in enumerate(self.lines)]
        if self.closed:
            for line, row in zip(self.lines, found):
                line.shift = row[0]
            found = [[(s - row[0]) % 1.0 for s in row] for row in found]
        order = sorted(range(len(joined)), key=lambda k: found[0][k])
        rows = [[row[k] for row in found] for k in order]
        ends = [[0.0] * len(profiles), [1.0] * len(profiles)]
        if self.closed:
            rows = rows + ends[1:]
        else:
            rows = ends[:1] + [r for r in rows if max(r) > 1e-9 and min(r) < 1.0 - 1e-9] + ends[1:]
        if any(b - a < 1e-9 for before, after in zip(rows, rows[1:]) for a, b in zip(before, after)):
            raise ValueError(CROSS)
        self._rows(rows)

    def _lines(self, profiles, places, joined):
        first = loftends._Outline(profiles[0])
        spots, out, self.turned = range(16 if self.closed else 17), [first], [False]
        ways = [places[0].inverse().multVec(first.at(k / 16.0)) for k in spots]
        for i, profile in enumerate(profiles[1:], 1):
            into, line = places[i].inverse(), loftends._Outline(profile)
            back = loftends._Outline(profile, True)
            if self.closed:
                turned = loftring._turning(ways) * loftring._turning([into.multVec(line.at(k / 16.0)) for k in spots]) < 0
            elif len(joined) > 1:
                a, b = (sorted(range(len(joined)), key=lambda k: share(o, joined[k][n])) for o, n in ((first, 0), (line, i)))
                turned = a != b
            else:
                off = [sum((into.multVec(o.at(k / 16.0)) - w).Length for k, w in zip(spots, ways)) for o in (line, back)]
                turned = off[1] < off[0]
            out.append(back if turned else line)
            self.turned.append(turned)
        return out

    def _ends(self, i):
        """[(where an edge of this outline ends, whether it is a corner)], from the first connector on."""
        line = self.lines[i]
        if len(line.legs) == 1:
            joints = [(1.0 - line.shift) % 1.0] if self.closed and self._corner(line, (1.0 - line.shift) % 1.0) else []
        else:
            joints = [m % 1.0 if self.closed else m for m in line.marks]
        joints = [0.0 if m > 1.0 - 1e-9 and self.closed else m for m in joints]
        if not self.closed:
            joints = [m for m in joints if 1e-9 < m < 1.0 - 1e-9]
        return sorted((m, self._corner(line, m)) for m in joints)

    def _rows(self, rows):
        """rows: where each outline is at the connectors. Adds every corner; whole and own: u and the outlines' places."""
        count = len(self.lines)
        ends = [self._ends(i) for i in range(count)]
        out, sharp = [], []
        for before, after in zip(rows, rows[1:]):
            inside = [[(m, corner) for m, corner in ends[i] if before[i] + 1e-9 < m < after[i] - 1e-9] for i in range(count)]
            # as many edges on every profile: a round corner to a round corner. If not, only the corners count
            every = len({len(row) for row in inside}) == 1
            inside = [[m for m, corner in row if corner or every] for row in inside]
            here = [before]
            sizes = {len(row) for row in inside}
            if len(sizes) == 1:                     # as many corners on every profile: one to the other
                here += [list(row) for row in zip(*inside)]
            else:
                here += self._by_length(before, after, inside)
            out += here
        for row in out:
            meet = [corner for i, s in enumerate(row) for m, corner in ends[i] if abs(m - s) < 1e-9]
            sharp.append(any(meet) or not self.closed and row is out[0] or not self.merge and (bool(meet) or not self.guided))
        out.append(rows[-1])
        sharp.append(sharp[0] if self.closed else True)
        self.own = np.array(out)
        self.whole = self.own.mean(1)
        self.whole[0], self.whole[-1] = 0.0, 1.0
        self.slopes = self._runs(sharp)
        smooth = sorted({round(self._back_from(i, m), 12) for i in range(count) for m, corner in ends[i] if not corner})
        smooth = [u for u in smooth if min(abs(u - w) for w in self.whole) > 1e-9]
        self.marks = [float(u) for u, s in zip(self.whole, sharp) if s] + ([] if self.merge else smooth)
        if self.closed:
            self.marks = sorted(u for u in self.marks if u < 1.0)
            self.marks += [self.marks[0] + 1.0] if self.marks else []
        else:
            self.marks.sort()
        self.joints = sorted({*map(float, self.whole[:-1]), *smooth})

    def _by_length(self, before, after, inside):
        """Corners that have no partner of their own: across from them is the same part of the stretch."""
        known = sorted(((m - before[i]) / (after[i] - before[i]), i, m) for i, row in enumerate(inside) for m in row)
        out, group = [], []
        for part, i, m in known:
            if group and (part - group[0][0] > loftring.SAME or i in [g[1] for g in group]):
                out.append(group)
                group = []
            group.append((part, i, m))
        if group:
            out.append(group)
        rows = []
        for group in out:
            part, own = sum(g[0] for g in group) / len(group), {i: m for _part, i, m in group}
            rows.append([own.get(i, a + (b - a) * part) for i, (a, b) in enumerate(zip(before, after))])
        return rows

    def _runs(self, sharp):
        """How fast each outline goes just after and just before each row: the same on both sides where no profile has a
        corner, so that the faces run on smoothly there."""
        steps = np.diff(self.own, axis=0) / np.diff(self.whole)[:, None]
        after, before = np.concatenate([steps, steps[:1]]), np.concatenate([steps[-1:], steps])
        for k, corner in enumerate(sharp):
            if not corner:
                after[k] = before[k] = 2.0 * after[k] * before[k] / (after[k] + before[k])
        return after, before

    def _place(self, u):
        """Where each outline is at u."""
        k = max(0, min(len(self.whole) - 2, int(np.searchsorted(self.whole, u, "right")) - 1))
        h = self.whole[k + 1] - self.whole[k]
        f = (u - self.whole[k]) / h
        a, b, after, before = self.own[k], self.own[k + 1], self.slopes[0][k], self.slopes[1][k + 1]
        if f <= 0.0 or f >= 1.0:
            return a if f <= 0.0 else b
        return (a * ((1 + 2 * f) * (1 - f) ** 2) + after * (h * f * (1 - f) ** 2)
                + b * (f * f * (3 - 2 * f)) - before * (h * f * f * (1 - f)))

    def _back_from(self, i, m):
        """The u at which outline i is at m."""
        k = max(0, min(len(self.whole) - 2, int(np.searchsorted(self.own[:, i], m, "right")) - 1))
        low, high = float(self.whole[k]), float(self.whole[k + 1])
        for _step in range(60):
            u = (low + high) / 2.0
            low, high = (u, high) if self._place(u)[i] < m else (low, u)
        return (low + high) / 2.0

    def at(self, u, side=0.0):
        v = u % 1.0 if self.closed and not (u == 1.0 and side <= 0) else u
        if self.closed and side < 0 and v < 1e-12:
            v = 1.0
        return np.array([list(line.at(float(s), side)) for line, s in zip(self.lines, self._place(v))])

    def straight(self, a, b):
        if any(a + 1e-9 < u + n < b - 1e-9 for u in self.joints for n in (0.0, 1.0)):
            return False                # more than one edge, such as the round corners and the line between them
        middle = self._place(((a + b) / 2.0) % 1.0)
        ends = self._place(a % 1.0), self._place(b if b <= 1.0 else b % 1.0)
        return (all(line.straight(*2 * [float(s)]) for line, s in zip(self.lines, middle))
                and np.allclose(middle - ends[0], ends[1] - middle, atol=1e-9))

    def points(self):
        """[[a point on each profile], ...] of every line along which two faces meet."""
        return [[V(*q) for q in self.at(u % 1.0 if self.closed else u)] for u in self.marks[:-1 if self.closed else None]]


def split(profiles, joined):
    """The profiles cut at the connectors and at the partners of every corner: as many edges each, that go with each
    other in their order from the first connector on."""
    outlines = Joined(profiles, loftends.level(profiles), joined, False)
    stops = sorted({*outlines.joints, 1.0} if outlines.closed else {0.0, *outlines.joints, 1.0})
    shares = np.array([outlines._place(u) for u in stops])
    out = []
    for i, (profile, line) in enumerate(zip(profiles, outlines.lines)):
        if outlines.closed and len(line.legs) == 1:         # one edge all the way round: it starts at the connector
            back = outlines.turned[i]
            start = (1.0 - line.shift) % 1.0 if back else line.shift
            line = loftends._Outline(loftends._restarted(profile, loftends._Outline(profile), start, back) or profile)
        out.append(Part.Wire([_piece(line, a, b) for a, b in zip(shares[:, i], shares[1:, i])]))
    return out


def _piece(line, a, b):
    """The outline from a to b, one edge or a part of it."""
    middle = (a + b) / 2.0 + line.shift
    k = line._leg(middle % 1.0 if line.closed else middle)
    turn = math.floor(middle) if line.closed else 0
    edge, forward = line.legs[k]
    low, high = line.joints[k], line.joints[k + 1]
    parts = [min(max((s + line.shift - turn - low) / (high - low), 0.0), 1.0) for s in (a, b)]
    if max(parts) - min(parts) > 1.0 - 1e-9:
        piece = edge.Curve.toShape(*edge.ParameterRange)
    else:
        parts = parts if forward else [1.0 - s for s in parts]
        ends = [edge.ParameterRange[0] if s < 1e-9 else edge.ParameterRange[1] if s > 1.0 - 1e-9
                else edge.getParameterByLength(s * edge.Length) for s in sorted(parts)]
        piece = edge.Curve.toShape(*ends)
    return piece if forward else piece.reversed()


# --------------------------------------------------------------------------- the faces
def _knots(a, b, inner, count):
    """Clamped knots from a to b, count pieces between two of inner, where a line may bend at once."""
    out, stops = [a] * (DEGREE + 1), [a, *inner, b]
    for low, high in zip(stops, stops[1:]):
        out += [low + (high - low) * k / count for k in range(1, count)]
        out += [high] * (DEGREE + 1 if high == b else DEGREE - 1)
    return np.array(out)


def _weights(knots, x):
    """The weight of every pole at each of x."""
    x = np.asarray(x, float)
    last = np.flatnonzero(knots[:-1] < knots[1:])[-1]
    k = np.minimum(np.searchsorted(knots, x, "right") - 1, last)
    out = np.zeros((len(x), len(knots) - 1))
    out[np.arange(len(x)), k] = 1.0
    for d in range(1, DEGREE + 1):
        left = knots[d:-1] - knots[:-1 - d]
        right = knots[d + 1:] - knots[1:-d]
        with np.errstate(divide="ignore", invalid="ignore"):
            a = np.where(left > 0, (x[:, None] - knots[None, :-1 - d]) / left, 0.0)
            b = np.where(right > 0, (knots[None, d + 1:] - x[:, None]) / right, 0.0)
        out = a * out[:, :-1] + b * out[:, 1:]
    return out


class _Stretch:
    """The points of every profile from a to b, as the poles of curves through them. weights: numbers the points are moved
    by, a row of them for the shares it is given, when the faces have to follow those too."""

    def __init__(self, joined, a, b, weights=None):
        self.a, self.b = a, b
        self.inner = sorted(u + n for u in joined.joints for n in (0.0, 1.0) if a + 1e-9 < u + n < b - 1e-9)
        count, known = 1 if self.inner else 2, {}

        def rows(shares):
            for u in shares:
                if u not in known:
                    known[u] = joined.at(u, 1.0 if u == a else -1.0 if u == b else 0.0)
            return np.stack([known[u] for u in shares], 1)
        while True:
            self.knots = _knots(a, b, self.inner, count)
            self.shares = [float(sum(self.knots[k + 1:k + DEGREE + 1]) / DEGREE) for k in range(len(self.knots) - DEGREE - 1)]
            self.shares[0], self.shares[-1] = a, b
            self.system = _weights(self.knots, self.shares)
            self.rows = rows(self.shares)
            between = [(u + v) / 2.0 for u, v in zip(self.shares, self.shares[1:])]
            want, got = rows(between), _weights(self.knots, between) @ self.poles(self.rows)
            off = got - want
            way = np.gradient(want, axis=1) if len(between) > 1 else np.zeros_like(want)
            size = np.maximum((way * way).sum(2, keepdims=True), 1e-18)
            off = np.linalg.norm(off - way * ((off * way).sum(2, keepdims=True) / size), axis=2).max()
            if weights is not None:
                got = _weights(self.knots, between) @ np.linalg.solve(self.system, weights(np.array(self.shares)).T)
                off = max(off, abs(got.T - weights(np.array(between))).max() * EXACT / EVEN)
            if off < EXACT or count >= SPANS:
                break
            count *= 2

    def poles(self, rows):
        """The poles of the curves that go through rows at the shares."""
        return np.linalg.solve(self.system, rows)

    def shape(self, lines, params):
        """The face with these lines of poles from profile to profile."""
        knots = sorted(set(self.knots))
        mults = [int(np.count_nonzero(self.knots == k)) for k in knots]
        across = ([2, 2], [params[0], params[-1]], 1) if len(lines) == 2 else (
            [4] + [1] * (len(params) - 2) + [4], list(params), 3)
        surface = Part.BSplineSurface()
        surface.buildFromPolesMultsKnots([[V(*line[k]) for line in lines] for k in range(len(lines[0]))], mults, across[0],
                                         knots, [float(p) for p in across[1]], False, False, DEGREE, across[2])
        return surface.toShape()


class _Flat:
    """A stretch that is one straight edge on every profile."""

    def __init__(self, joined, a, b):
        self.shares, self.rows = [a, b], np.stack([joined.at(a, 1.0), joined.at(b, -1.0)], 1)

    def poles(self, rows):
        return rows

    def shape(self, lines, params):
        across = ([2, 2], [params[0], params[-1]], 1) if len(lines) == 2 else (
            [4] + [1] * (len(params) - 2) + [4], list(params), 3)
        surface = Part.BSplineSurface()
        surface.buildFromPolesMultsKnots([[V(*line[k]) for line in lines] for k in (0, 1)], [2, 2], across[0], [0.0, 1.0],
                                         [float(p) for p in across[1]], False, False, 1, across[2])
        return surface.toShape()


def _slopes(params, rows, first, last):
    """The slopes at rows of the smooth curves through them; first, last: the slopes at an end, None for no bend there."""
    n, h = len(rows), np.diff(params)
    left, right = np.zeros((n, n)), np.zeros_like(rows)
    rise = np.diff(rows, axis=0) / h[:, None, None]
    for i in range(1, n - 1):
        left[i, i - 1:i + 2] = h[i], 2.0 * (h[i - 1] + h[i]), h[i - 1]
        right[i] = 3.0 * (rise[i - 1] * h[i] + rise[i] * h[i - 1])
    left[0, :2], right[0] = ((1.0, 0.0), first) if first is not None else ((2.0, 1.0), 3.0 * rise[0])
    left[-1, -2:], right[-1] = ((0.0, 1.0), last) if last is not None else ((1.0, 2.0), 3.0 * rise[-1])
    return np.linalg.solve(left, right.reshape(n, -1)).reshape(rows.shape)


def _legs(hold, end, params, stretch):
    """The slopes the end's constraint asks for on this stretch, None where the loft is free."""
    kind, first = hold.kinds[end], end == "Start"
    if kind == "None" and not getattr(hold.obj, "NaturalEnds", False):      # a Lofted Surface's None
        kind = "Default"
    rows = stretch.rows if first else stretch.rows[::-1]
    way = params if first else params[-1] - params[::-1]
    if kind == "None" or kind == "Default" and len(params) < 3:
        return None
    sign = 1.0 if first else -1.0
    if kind == "Default":           # the parabola through the first three profiles
        h, g = way[1], way[2]
        return sign * ((rows[1] - rows[0]) * (g / (h * (g - h))) - (rows[2] - rows[0]) * (h / (g * (g - h))))
    legs = hold.legs(end, [V(*q) for q in rows[0]], way[1])
    return np.array([list(w) for w in legs]) * (sign * 3.0 / way[1])


def _even(legs):
    return legs is None or np.allclose(legs, legs[:1], rtol=0.0, atol=1e-12)


def skin(maker, obj, profiles, joined, merge):
    """The skin of the loft through these profiles with these connectors."""
    places = loftends.level(profiles)
    middles = [place.Base for place in places]
    params = np.cumsum([0.0] + [max((b - a).Length, 1e-9) for a, b in zip(middles, middles[1:])])
    outlines, hold = Joined(profiles, places, joined, merge), loftends.Hold(maker, obj, profiles)
    marks = outlines.marks or [0.0, 1.0]
    faces = []
    for a, b in zip(marks, marks[1:]):
        stretch = _Stretch(outlines, a, b)
        first, last = (_legs(hold, end, params, stretch) for end in ("Start", "End"))
        if outlines.straight(a, b) and _even(first) and _even(last):
            stretch = _Flat(outlines, a, b)
            first, last = (leg if leg is None else leg[[0, -1]] for leg in (first, last))
        if len(profiles) == 2 and (first is None) != (last is None):    # the free end: straight on to the other profile
            rise = (stretch.rows[1] - stretch.rows[0]) / params[-1]
            first, last = (rise if leg is None else leg for leg in (first, last))
        if len(profiles) == 2 and first is None and last is None:
            lines = [stretch.poles(stretch.rows)[k] for k in (0, 1)]
        else:
            lines = [stretch.poles(line) for line in
                     loftring._lines(stretch.rows, _slopes(params, stretch.rows, first, last), list(params))]
        faces.append(stretch.shape(lines, params))
    shell = _shell(faces)
    if outlines.closed and _folds([face.Surface for face in faces], params):
        raise ValueError(FOLDS)
    return shell


def uneven(maker, obj, profiles):
    """The skin through two closed profiles with a start or end constraint whose edges don't go together one to one: some
    corners are round and their faces merge, or the profiles have different numbers of edges. Corner to corner, as with a
    connector there. None: another case."""
    from . import surfacepms
    if len(profiles) != 2 or obj.Close or any(isinstance(p, Part.Vertex) or not p.isClosed() for p in profiles) or all(
            getattr(obj, end + "Constraint", "None") in ("None", "Default") for end in ("Start", "End")):
        return None
    merge = bool(obj.MergeTangent)
    runs = [surfacepms.merge_tangent_chains(p) for p in profiles] if merge else list(profiles)
    counts = [len(run.Edges) for run in runs]
    if max(counts) < 2 or counts[0] == counts[1] and counts == [len(p.Edges) for p in profiles]:
        return None
    if not merge:
        runs = [surfacepms.merge_tangent_chains(p) for p in profiles]
    places = loftends.level(profiles)
    # sharp corner to sharp corner, unless the loft turns a good deal less with the round ones counted as well
    full = loftends._outlines(list(profiles))
    ways = [_corner_pairs(loftends._outlines(runs), places), _corner_pairs(full, places, [line.marks for line in full])]
    if len(full[0].legs) != len(full[1].legs):      # as many edges: one to one, as with Merge tangent faces off
        ways.append(_corner_pairs(full, places, [_bends(line) for line in full]))
    best = turned = None
    for pairs in ways:
        turns = _turned(profiles, places, pairs, merge)
        if best is None or turns < 0.8 * turned:
            best, turned = pairs, turns
    return skin(maker, obj, profiles, best, merge)


def _bends(line):
    """The corners of an outline, a round one by its middle."""
    if len(line.legs) == 1:
        return []
    out = [m for m in line.marks if loftring.corner(line, m)]
    for (edge, _forward), a, b in zip(line.legs, line.joints, line.joints[1:]):
        ends = [(m - line.shift) % 1.0 for m in (a, b)]
        if edge.Curve.TypeId != "Part::GeomLine" and not any(loftring.corner(line, m) for m in ends):
            out.append(((a + b) / 2.0 - line.shift) % 1.0)
    return sorted(out)


def _turned(profiles, places, pairs, merge):
    """How far two profiles are from each other, point by point, as they lie over each other at the same size."""
    try:
        joined = Joined(profiles, places, pairs, merge)
    except ValueError:
        return math.inf
    rows = np.stack([joined.at(k / 64.0, 0.0) for k in range(64)], 1)
    flat = [np.array([list(place.inverse().multVec(V(*q))) for q in row]) for place, row in zip(places, rows)]
    flat = [row / np.linalg.norm(row, axis=1).mean() for row in flat]
    return float(np.linalg.norm(flat[0] - flat[1], axis=1).mean())


def _corner_pairs(lines, places, where=None):
    """Which corner of one outline goes to which one of the other, as connectors: the nearest ones as the profiles lie over
    each other at the same size, in their order. where: where they are, when not simply where the edges meet or when there
    are as many on both and the first ones needn't go together."""
    marks = where or [line.marks for line in lines]
    if where is None and len(marks[0]) == len(marks[1]) or not all(marks):
        return [[line.at(0.0) for line in lines]]
    corners = []
    for line, own, place in zip(lines, marks, places):
        into = place.inverse()
        size = sum(into.multVec(line.at(k / 32.0)).Length for k in range(32)) / 32.0
        corners.append([into.multVec(line.at(m)) * (1.0 / size) for m in own])
    few, many = sorted((0, 1), key=lambda i: len(marks[i]))
    count, best = len(marks[many]), None
    for start in range(count):              # the first of the few goes to this one of the many, the others after it in turn
        off = [[(a - corners[many][(start + k) % count]).Length for k in range(count)] for a in corners[few]]
        rows = [{0: (off[0][0], [0])}]
        for row in off[1:]:
            here, so_far = {}, None
            for k in range(1, count):
                if k - 1 in rows[-1] and (so_far is None or rows[-1][k - 1][0] < so_far[0]):
                    so_far = rows[-1][k - 1]
                if so_far is not None:
                    here[k] = so_far[0] + row[k], so_far[1] + [k]
            rows.append(here)
        found = min(rows[-1].values(), key=lambda x: x[0])
        if best is None or found[0] < best[0] - 1e-9:
            best = found[0], [(start + k) % count for k in found[1]]
    out = []
    for own, k in enumerate(best[1]):
        pair = {few: lines[few].at(marks[few][own]), many: lines[many].at(marks[many][k])}
        out.append([pair[0], pair[1]])
    return out


def _folds(sides, params):
    """Whether the loft between closed profiles runs through itself, which its solid doesn't tell: FreeCAD calls it valid.
    sides: its surfaces, in their order round the profiles. On the way from profile to profile two sides of a section cross
    then, or it turns inside out, or it shrinks to a point and opens again."""
    def section(v, count):
        points = []
        for side in sides:
            knots = side.getUKnots()
            pieces = max(1, math.ceil(count / (len(knots) - 1))) if side.UDegree > 1 else 1
            points += [list(side.value(a + (b - a) * k / pieces, v)) for a, b in zip(knots, knots[1:]) for k in range(pieces)]
        points = np.array(points)
        return points - points.mean(0)
    before = way = None
    for v in [a + (b - a) * k / 20.0 for a, b in zip(params, params[1:]) for k in range(20)] + [params[-1]]:
        ring = section(v, 12)
        size, axes = np.linalg.svd(ring, full_matrices=False)[1:]
        if size[2] > 0.2 * size[1]:
            before = None               # it lies in no plane
            continue
        turn = np.cross(ring, np.roll(ring, -1, 0)).sum(0) / size[0] ** 2       # twice its area, along its normal
        if before is not None and ((ring * before).sum() < 0 or way @ turn < 0 and min(abs(way @ way), abs(turn @ turn)) > 1e-12):
            return True
        before, way = ring, turn
        if v not in params and _crossing(ring, axes) and _crossing(section(v, 200), axes):
            return True
    return _meets(sides, params, 21, 12) and _meets(sides, params, 63, 36)


def _meets(sides, params, high, wide, along=None):
    """The same for sections that lie in no plane, such as those of narrow profiles that lean against each other: whether
    two triangles of the sides cross that lie apart from each other on the way round. Close together they only touch, as
    beside a small round corner. high: rows of triangles between two profiles, an odd number, for half a turn leaves no
    more than a point in the middle. wide: about how many of them go across a side. along: for a loft that can turn back on
    its way, how far apart two that cross there lie on it, as a part of the way from one profile to the next."""
    import Mesh
    stops = [a + (b - a) * k / high for a, b in zip(params, params[1:]) for k in range(high)] + [params[-1]]
    rows = [[] for _stop in stops]
    for side in sides:
        knots = side.getUKnots()
        pieces = max(1, math.ceil(wide / (len(knots) - 1)))
        across = [a + (b - a) * k / pieces for a, b in zip(knots, knots[1:]) for k in range(pieces)]
        for row, v in zip(rows, stops):
            row += [side.value(u, v) for u in across]
    count, triangles = len(rows[0]), []
    for low, top in zip(rows, rows[1:]):
        for k in range(count):
            on = (k + 1) % count
            triangles += [(low[k], low[on], top[on]), (low[k], top[on], top[k])]
    mesh = Mesh.Mesh(triangles)
    if not mesh.hasSelfIntersections() or mesh.CountFacets != len(triangles):
        return False
    points = np.array([[list(q) for q in row] for row in rows])
    steps = np.linalg.norm(np.roll(points, -1, 1) - points, axis=2)
    round_ = (np.cumsum(steps, 1) - steps / 2.0) / np.maximum(steps.sum(1, keepdims=True), 1e-12)
    for one, two, *_line in mesh.getSelfIntersections():
        off = abs(round_[one // 2 // count, one // 2 % count] - round_[two // 2 // count, two // 2 % count])
        if min(off, 1.0 - off) > APART or along and abs(one // 2 // count - two // 2 // count) > along * high:
            return True
    return False


def _crossing(ring, axes):
    """Whether two sides of this closed run of points cross, seen along the last of axes."""
    flat = ring @ axes[:2].T
    to = np.roll(flat, -1, 0)
    step, least = to - flat, 1e-9 * (flat ** 2).sum() / len(ring)

    def side(q):
        """On which side of each line each point lies."""
        off = q[None, :, :] - flat[:, None, :]
        return step[:, None, 0] * off[..., 1] - step[:, None, 1] * off[..., 0]
    one, two = side(flat), side(to)
    apart = (one > least) & (two < -least) | (one < -least) & (two > least)
    return bool((apart & apart.T).any())


def _shell(faces):
    shell = Part.Shell(faces)
    if len(faces) > 1:
        shell.sewShape()
        shell = shell if shell.ShapeType == "Shell" else shell.Shells[0] if len(shell.Shells) == 1 else Part.makeShell(faces)
    return shell
