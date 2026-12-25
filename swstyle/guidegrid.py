# SPDX-License-Identifier: LGPL-2.1-or-later
"""The skin of a loft along guide curves, smooth through every profile.

The loft without its guides comes first: the smooth curves through the profiles, the way loftjoin makes them, with the
Start and End constraints in their first and last slopes. The profiles go with each other from guide to guide, as they do
from connector to connector. At every part of the way each guide then says how far it is from the point of that loft it
belongs to, across the way, and takes the loft along: the whole section when the influence is Global, less and less up to
the next guide, sharp corner or edge otherwise. Both parts are smooth where the loft passes a profile, so the faces are
too; before, the loft was a straight blend from profile to profile and had a bend at every one of them. A guide that
turns back on its way can't be met across it: there the section goes with the point as far along the guide, by length.

The sections are worked out at as many places as it takes for the faces between them to be right to ALONG, and the faces
are written down from there. A guide with a corner in it ends the faces at that corner."""
import bisect
import math

import FreeCAD as App
import numpy as np
import Part

from . import loftends, loftjoin, loftring

V = App.Vector
REACH = 1e-3            # how far from a profile a guide may end
ALONG = 1e-4            # how far the faces may be from the sections between two of those they are built through
FOLD = 0.1              # two rows of the skin this far apart on the way to the next profile that cross: it folds through itself
ELBOW = 0.5             # two profiles that turn more than 60 degrees: guideloft.blended does those
MISSED = "Each guide curve must cross every profile."
ITSELF = "These guide curves lead the loft through itself. Pick other guides, or another Guide curves influence."
MEET = "Two of the guide curves meet or cross each other: pick other guides."


def _fade(x):
    """1 at 0, 0 from 1 on."""
    x = np.minimum(np.abs(x), 1.0)
    return 1.0 - x * x * (3.0 - 2.0 * x)


def _array(vector):
    return np.array([vector.x, vector.y, vector.z])


# --------------------------------------------------------------------------- the guides
class _Back(ValueError):
    """Sections across the way don't meet the guides once each."""


class Crossed(ValueError):
    """There is no such loft, however it is built."""


class _Guide:
    """A guide curve by the edge and the part of its parameter range: 1.25 is a quarter into the second edge."""

    def __init__(self, wire, profiles):
        self.edges = []
        for edge in (e for group in Part.sortEdges(wire.Edges) for e in group):
            first, last = edge.FirstParameter, edge.LastParameter
            self.edges.append((edge, last, first) if edge.Orientation == "Reversed" else (edge, first, last))
        self.hits, on = [], []
        for profile in profiles:
            away, pairs, _info = wire.distToShape(profile)
            if away > REACH:
                raise ValueError(MISSED)
            on.append(self._place(pairs[0][0]))
            self.hits.append(pairs[0][1])
        self.ends = on
        steps = np.diff(on)
        if wire.isClosed():
            raise ValueError("A guide curve that is closed goes both ways from one profile to the next.")
        if not ((steps > 1e-9).all() or (steps < -1e-9).all()):
            raise ValueError("A guide curve does not run from one profile to the next.")
        self.gaps = [_array(hit) - self.at(place) for hit, place in zip(self.hits, on)]

    def _place(self, point):
        best = None
        for i, (edge, first, last) in enumerate(self.edges):
            away = edge.distToShape(Part.Vertex(point))[0]
            if best is None or away < best[0] - 1e-9:
                best = away, i + (loftring.param(edge, point) - first) / (last - first)
        return best[1]

    def at(self, place):
        i = max(0, min(len(self.edges) - 1, int(math.floor(place))))
        edge, first, last = self.edges[i]
        return _array(edge.valueAt(first + (last - first) * (place - i)))

    def crossing(self, k, part, point, across):
        """Where the guide goes through the plane square to across at point, a part of the way from profile k to the next.
        The guide starts and ends on its profiles here, also when it is drawn a hair beside them."""
        low, high = self.ends[k], self.ends[k + 1]
        fade = float(_fade(part))
        gap = self.gaps[k] * fade + self.gaps[k + 1] * (1.0 - fade) - point

        def off(place):
            found = self.at(place) + gap
            return float(found @ across), found
        (a, near), (b, far) = off(low), off(high)
        size = max(abs(a), abs(b), 1e-9)
        if a >= 0.0 or b <= 0.0:
            if min(abs(a), abs(b)) > 1e-7 * size:
                raise _Back("A guide curve turns back between two profiles.")
            return (near if abs(a) < abs(b) else far) + point
        for _step in range(100):                # false position, the end that stays put weighed less each time
            place = high - b * (high - low) / (b - a)
            c, found = off(place)
            if abs(c) < 1e-13 * size or abs(high - low) < 1e-15:
                break
            if c * b < 0.0:
                low, a = high, b
            else:
                a *= 0.5
            high, b = place, c
        return found + point

    def turns(self, way, j):
        """Whether it goes through a section across the way more than once, or back past a profile it comes from or goes to."""
        for k, (low, high) in enumerate(zip(self.ends, self.ends[1:])):
            points = np.stack([self.at(low + (high - low) * (1.0 - math.cos(math.pi * i / 96.0)) / 2.0) for i in range(97)])
            behind, past = (points - points[0]) @ way.plane(k, 0.0), (points - points[-1]) @ way.plane(k, 1.0)
            if behind.min() < -1e-6 or past.max() > 1e-6:
                return True
            for f in np.arange(1, 24) / 24.0:
                off = (points - way.on(way.hits, k, f)[j]) @ way.plane(k, f)
                if np.count_nonzero(np.diff(off > 0.0)) > 1:
                    return True
        return False

    def measure(self, params):
        """Gets it ready for met(): how far along it is at every profile, and how fast that changes there."""
        self.sizes = [edge.Length for edge, _first, _last in self.edges]
        self.before = np.concatenate([[0.0], np.cumsum(self.sizes)])
        self.params, self.far = params, np.array([self._length(place) for place in self.ends])
        rise = np.diff(self.far) / np.diff(params)          # smooth, and never back
        inner = 2.0 * rise[:-1] * rise[1:] / (rise[:-1] + rise[1:])
        self.rates = np.concatenate([[rise[0]], inner, [rise[-1]]])
        if len(rise) > 1:
            self.rates[[0, -1]] = [1.5 * rise[0] - 0.5 * inner[0], 1.5 * rise[-1] - 0.5 * inner[-1]]

    def _length(self, place):
        i = max(0, min(len(self.edges) - 1, int(math.floor(place))))
        edge, first, last = self.edges[i]
        at = first + (last - first) * (place - i)
        return self.before[i] + (edge.Curve.length(*sorted((first, at))) if abs(at - first) > 1e-12 * abs(last - first) else 0.0)

    def reached(self, k, f):
        """How far along it the loft is, a part f of the way from profile k to the next."""
        h = self.params[k + 1] - self.params[k]
        return (self.far[k] * ((1 + 2 * f) * (1 - f) ** 2) + self.rates[k] * (h * f * (1 - f) ** 2)
                + self.far[k + 1] * (f * f * (3 - 2 * f)) - self.rates[k + 1] * (h * f * f * (1 - f)))

    def met(self, k, f):
        """The point of the guide that goes with a part f of the way from profile k to the next, by the guide's length."""
        far = min(max(self.reached(k, f), 0.0), self.before[-1])
        i = max(0, min(len(self.edges) - 1, int(np.searchsorted(self.before, far, "right")) - 1))
        edge, first, last = self.edges[i]
        part = min(max(far - self.before[i], 0.0), self.sizes[i])
        at = edge.getParameterByLength(part if last > first else self.sizes[i] - part)
        fade = float(_fade(f))
        return _array(edge.valueAt(at)) + self.gaps[k] * fade + self.gaps[k + 1] * (1.0 - fade)

    def joints(self):
        """[(the place where two of its edges meet, between the first profile and the last, whether that is a corner)]."""
        out, (low, high) = [], sorted((self.ends[0], self.ends[-1]))
        for i in range(1, len(self.edges)):
            if low + 1e-9 < i < high - 1e-9:
                (before, _f, end), (after, start, _l) = self.edges[i - 1], self.edges[i]
                ways = [V(edge.tangentAt(at)) * (1.0 if last > first else -1.0)
                        for (edge, first, last), at in ((self.edges[i - 1], end), (self.edges[i], start))]
                out.append((float(i), ways[0].getAngle(ways[1]) > loftring.TANGENT))
        return out


# --------------------------------------------------------------------------- how far round each guide pulls
def _circular(u, mark, closed):
    """How far u is from the mark, the short way round."""
    d = np.asarray(u, float) - mark
    return (d + 0.5) % 1.0 - 0.5 if closed else d


def _gaps(mark, stops, closed):
    """How far it is from this mark to the next stop, back and on; None without one."""
    off = [s - mark for s in stops]
    if closed:
        off = [d % 1.0 for d in off]
        on = [d for d in off if 1e-9 < d < 1.0 - 1e-9]
        return (1.0 - max(on), min(on)) if on else (None, None)
    back, on = [-d for d in off if d < -1e-9], [d for d in off if d > 1e-9]
    return min(back, default=None), min(on, default=None)


def _pull(u, mark, stops, closed):
    """What a guide has to say at each of u: all at its mark, less and less up to the next stop on either side."""
    back, on = _gaps(mark, stops, closed)
    if back is None and on is None:
        return np.ones(len(u))
    d = np.asarray(u, float) - mark
    if closed:                          # the way on from the mark; what is past the stop is on its way back to the mark
        d = d % 1.0
        d = np.where(d > 1.0 - 1e-12, 0.0, d)
        return np.where(d <= on, _fade(d / on), np.where(d >= 1.0 - back, _fade((1.0 - d) / back), 0.0))
    return np.where(d >= 0.0, 1.0 if on is None else _fade(d / (on or 1.0)), 1.0 if back is None else _fade(d / (back or 1.0)))


def _between(u, marks):
    """What each guide has to say at each of u on open profiles: the moves of all of them, smoothly from one's to the next
    one's, and the outer ones' beyond them."""
    order = np.argsort(marks)
    at, out = np.array(marks, float)[order], np.zeros((len(marks), len(u)))
    x = np.clip(np.asarray(u, float), at[0], at[-1])
    k = np.clip(np.searchsorted(at, x, "right") - 1, 0, len(at) - 2)
    h = np.diff(at)[k]
    f = (x - at[k]) / h
    rows = np.eye(len(at))[:, None, :]              # one curve through 1 at its own guide and 0 at the others
    slopes = loftjoin._slopes(at, rows, None, None)[:, 0]
    values = (np.eye(len(at))[k] * ((1 + 2 * f) * (1 - f) ** 2)[:, None] + slopes[k] * (h * f * (1 - f) ** 2)[:, None]
              + np.eye(len(at))[k + 1] * (f * f * (3 - 2 * f))[:, None] - slopes[k + 1] * (h * f * f * (1 - f))[:, None])
    out[order] = values.T
    return out


class _Reach:
    """How much of each guide's move every point takes, by its share of the way round."""

    def __init__(self, outlines, marks, influence, held):
        self.closed, self.marks = outlines.closed, marks
        ends = [[(outlines._back_from(i, m), corner) for m, corner in outlines._ends(i)] for i in range(len(outlines.lines))]
        stops = [] if influence == "Global" else [
            u for row in ends for u, corner in row if influence != "To Next Guide" and (corner or influence != "To Next Sharp")]
        if not self.closed and influence in ("To Next Sharp", "To Next Edge"):
            stops += [0.0, 1.0]
        # one guide, or two that take the whole section with them: the section is turned and scaled about its middle
        at_end = not self.closed and len(marks) == 1 and min(marks[0], 1.0 - marks[0]) < 1e-9
        self.whole = len(marks) < 2 or influence == "Global" and len(marks) == 2 if self.closed else at_end
        self.stops = stops if self.whole or not self.closed else stops + marks
        if not self.closed and len(marks) > 1 and not any(min(marks) + 1e-9 < s < max(marks) - 1e-9 for s in stops):
            self.inside = min(marks), max(marks)        # held by a guide on either side
        else:
            self.inside = None
        if held:
            self.near = [[min(0.25, 0.25 if gap is None else gap / 2.0) for gap in _gaps(m, marks, self.closed)] for m in marks]
        else:
            self.near = None

    def knots(self):
        """Where the pull changes its rule: the faces need a joint there."""
        out = list(self.marks) + list(self.stops)
        for mark, sides in zip(self.marks, self.near or []):
            out += [mark - sides[0], mark + sides[1]]
        out = [u % 1.0 for u in out] if self.closed else [u for u in out if 1e-9 < u < 1.0 - 1e-9]
        return [u for u in out if u < 1.0 - 1e-9]

    def fades(self, u):
        """How much of the moves is left, for the ways that move the whole section."""
        out = np.zeros(len(u))
        for mark in self.marks:
            out = np.maximum(out, _pull(u, mark, self.stops, self.closed))
        if self.inside:
            out = np.where((u >= self.inside[0]) & (u <= self.inside[1]), 1.0, out)
        return out

    def shares(self, u):
        """A row for each guide: how much of its own move each point takes; None when the whole section moves."""
        if self.whole:
            return None
        if self.closed:
            return np.stack([_pull(u, mark, self.stops, True) for mark in self.marks])
        if len(self.marks) == 1:
            return self.fades(u)[None]
        return _between(u, self.marks) * self.fades(u)

    def parts(self, u):
        """Every number a point is moved by, a row for each of them."""
        out = self.fades(u)[None] if self.whole else self.shares(u)
        if self.near:
            near = self.close_by(u)
            out = np.concatenate([out * near, out * (1.0 - near)])
        return out

    def close_by(self, u):
        """How near each point is to a guide: 1 there, 0 a quarter of the way round from it, or half way to the next."""
        out = np.zeros(len(u))
        for mark, (back, on) in zip(self.marks, self.near):
            d = _circular(u, mark, self.closed)
            out = np.maximum(out, np.where(d >= 0.0, _fade(d / on), _fade(d / back)))
        return out


# --------------------------------------------------------------------------- the sections
class _Points:
    """Points on every profile that go with each other: rows[profile][point]."""

    def __init__(self, rows):
        self.rows = rows


class _Way:
    """The smooth curves through the profiles and how the guides change them."""

    def __init__(self, hold, params, places, centres, guides, reach, rules):
        self.hold, self.params, self.guides, self.reach, self.rules = hold, params, guides, reach, rules
        self.count, self.by_length, self.closed = len(params), False, reach.closed
        across = np.array([list(place.Rotation.multVec(V(0, 0, 1))) for place in places])
        self.across = across, loftjoin._slopes(params, across[:, None], None, None)[:, 0]
        self.centres = centres, loftjoin._slopes(params, centres[:, None], None, None)[:, 0]
        self.hits = self.through(_Points(np.stack([[_array(guide.hits[k]) for guide in guides] for k in range(self.count)])))
        self.opposite = False
        if reach.whole and len(guides) == 2:
            self.opposite = any(self._opposite(*(self.hits[0][k] - centres[k]), across[k]) for k in range(self.count))

    @staticmethod
    def _opposite(a, b, across):
        a, b = (w - across * (w @ across) for w in (a, b))
        return a @ b < 0.0 and np.linalg.norm(np.cross(a, b)) < 0.5 * np.linalg.norm(a) * np.linalg.norm(b)

    def through(self, stretch):
        """(the points on the profiles, their slopes there) of the loft without its guides."""
        rows, legs = stretch.rows, []
        for end in ("Start", "End"):
            leg = loftjoin._legs(self.hold, end, self.params, stretch)
            if leg is not None and self.hold.on(end):
                leg = self._forward(end, rows, leg)
            legs.append(leg)
        if self.count == 2 and (legs[0] is None) != (legs[1] is None):      # the free end: straight on to the other profile
            rise = (rows[1] - rows[0]) / self.params[-1]
            legs = [rise if leg is None else leg for leg in legs]
        return rows, loftjoin._slopes(self.params, rows, *legs)

    def _forward(self, end, rows, legs):
        """The slopes a constraint asks for; refused when they go backwards, and no longer than the way to the next
        profile."""
        first = end == "Start"
        across, step = self.across[0][0 if first else -1], np.diff(self.params)[0 if first else -1]
        whole = (rows[1] - rows[0] if first else rows[-1] - rows[-2]) @ across
        rise = legs @ across * (step / 3.0)
        if (rise < 1e-7 * np.maximum(whole, 1e-9)).any():
            raise self.hold._back(end)
        return legs * np.minimum(1.0, np.maximum(whole, 0.0) / rise)[:, None]

    def leg(self, s):
        """(the profile before s, the part of the way from it to the next)."""
        k = max(0, min(self.count - 2, int(np.searchsorted(self.params, s, "right")) - 1))
        return k, min(max((s - self.params[k]) / (self.params[k + 1] - self.params[k]), 0.0), 1.0)

    def on(self, curves, k, f):
        rows, slopes = curves
        h = self.params[k + 1] - self.params[k]
        return (rows[k] * ((1 + 2 * f) * (1 - f) ** 2) + slopes[k] * (h * f * (1 - f) ** 2)
                + rows[k + 1] * (f * f * (3 - 2 * f)) - slopes[k + 1] * (h * f * f * (1 - f)))

    def plane(self, k, f):
        across = self.on(self.across, k, f)
        return across / np.linalg.norm(across)

    def eased(self, k, f):
        """How much of the guides' pull is left away from them, next to an end with a constraint: none at that end."""
        out = 1.0
        for end, there, x in (("Start", k == 0, f), ("End", k == self.count - 2, 1.0 - f)):
            if there and self.hold.on(end):
                out *= float(1.0 - _fade(2.0 * x)) ** 2
        return out

    def moved(self, columns, s):
        """The section at s: every point of columns, taken along by the guides."""
        k, f = self.leg(s)
        rows = self.on(columns.curves, k, f)
        if min(f, 1.0 - f) * (self.params[k + 1] - self.params[k]) < 1e-10:
            return rows, self.plane(k, f)
        across, own = self.plane(k, f), self.on(self.hits, k, f)
        moves = np.stack([(guide.met(k, f) if self.by_length else guide.crossing(k, f, q, across)) - q
                          for guide, q in zip(self.guides, own)])
        if self.reach.whole:
            step = self._map(rows, own, moves, across, self.on(self.centres, k, f)) * columns.fades[:, None]
        else:
            step = columns.shares.T @ moves
        if columns.close is not None:
            ease = self.eased(k, f)
            step = step * (columns.close + (1.0 - columns.close) * ease)[:, None]
        return self._bent(rows + step, own + moves, columns, across, k, f), across

    def _map(self, rows, own, moves, across, centre):
        """How far each point goes when the section turns and grows with one guide, or with two."""
        one = _array(V(*across).cross(V(1, 0, 0) if abs(across[0]) < 0.9 else V(0, 1, 0)).normalize())
        two = np.cross(across, one)
        flat = lambda q: (q @ one) + 1j * (q @ two)
        z, a, c = flat(rows - centre), flat(own - centre), flat(own + moves - centre)
        if len(own) == 1:
            if abs(a[0]) < 1e-9:                # the guide runs through the middle: it takes the section along
                return np.repeat(moves, len(rows), 0)
            new = z * (c[0] / a[0])
        elif self.opposite:                     # either side of the section: moved, turned and grown evenly
            if abs(a[0] - a[1]) < 1e-9:
                raise ValueError("The two guide curves cross the profile at the same point: pick other guides.")
            grow = (c[0] - c[1]) / (a[0] - a[1])
            new = c[0] + (z - a[0]) * grow
        else:
            both = np.array([a.real, a.imag])
            if abs(np.linalg.det(both)) < 1e-9 * max(1.0, float((abs(a) ** 2).sum())):
                raise ValueError("The two guide curves cross the profile at the same point: pick other guides.")
            grow = np.array([c.real, c.imag]) @ np.linalg.inv(both)
            x, y = grow @ np.array([z.real, z.imag])
            new = x + 1j * y
        ahead = moves @ across                  # none, unless the guides are met by their length
        if len(own) == 2 and abs(a[1] - a[0]) > 1e-9:
            ahead = ahead[0] + (ahead[1] - ahead[0]) * ((z - a[0]) / (a[1] - a[0])).real
        else:
            ahead = np.full(len(rows), ahead[0])
        return np.outer((new - z).real, one) + np.outer((new - z).imag, two) + np.outer(ahead, across)

    def _bent(self, rows, crossed, columns, across, k, f):
        """The section turned where it crosses a guide with a tangency: along a direction or a face beside the guide."""
        from . import surfacepms as sp
        ways = [(4.0 * rows[first] - 3.0 * crossed[j] - rows[first + 1]) / (2.0 * eps) for j, _s, first, eps, *_more in columns.bends]
        for (j, side, _first, _eps, bump, steady), way in zip(columns.bends, ways):
            other = next((V(*w * bend[1]) for w, bend in zip(ways, columns.bends) if bend[0] == j and bend[1] != side), None)
            want = sp._held_way(self.rules[j], V(*crossed[j]), V(*across), V(*way * side), other)
            if want is None:
                continue
            turn = _array(want) * (np.linalg.norm(way) * side) - way
            for there, x in zip(steady[k:k + 2], (f, 1.0 - f)):
                if not there:                   # the profile itself runs another way there
                    turn = turn * (1.0 - float(_fade(12.0 * x)))
            rows = rows + np.outer(bump, turn)
        return rows


class _Columns:
    """Every point the faces need of a section, and the ones that tell which way it runs at a guide with a tangency."""

    def __init__(self, way, outlines, stretches):
        self.way, reach = way, way.reach
        shares = [np.array(stretch.shares) for stretch in stretches]
        curves = [way.through(stretch) for stretch in stretches]
        self.size = sum(len(row) for row in shares)
        probes = self._probes(outlines) if way.rules else []
        for _j, _side, ups, _eps in probes:
            shares.append(np.array(ups))
            curves.append(way.through(_Points(np.stack([outlines.at(u) for u in ups], 1))))
        u = np.concatenate(shares)
        self.curves = tuple(np.concatenate([curve[i] for curve in curves], 1) for i in (0, 1))
        self.fades = reach.fades(u) if reach.whole else None
        self.shares = reach.shares(u)
        self.close = reach.close_by(u) if reach.near else None
        self.bends, first = [], self.size
        for j, side, ups, eps in probes:
            self.bends.append((j, side, first, eps, self._bump(u, j, side, outlines), self._steady(j, side, first, eps)))
            first += len(ups)

    def _probes(self, outlines):
        """(the guide, on or back from it, two places just beside it, how far apart) for every guide with a tangency."""
        out, eps = [], 1e-4
        for j, mark in enumerate(self.way.reach.marks):
            if self.way.rules[j] is None:
                continue
            for side in (1.0, -1.0):
                ups = [mark + side * eps * k for k in (1, 2)]
                if outlines.closed or 0.0 <= min(ups) and max(ups) <= 1.0:
                    out.append((j, side, [u % 1.0 for u in ups] if outlines.closed else ups, eps))
        return out

    def _bump(self, u, j, side, outlines):
        """No change of place at the guide, a slope of one there, nothing left at the next joint on this side."""
        mark = self.way.reach.marks[j]
        back, on = _gaps(mark, outlines.joints + ([] if outlines.closed else [1.0]), outlines.closed)
        room = (on if side > 0 else back) or 0.5
        d = _circular(u, mark, outlines.closed) * side
        d = np.where(d < -0.5 + 1e-12, 0.5, d)
        return np.where((d > 0.0) & (d < room), d * (1.0 - np.minimum(d / room, 1.0)) ** 2, 0.0)

    def _steady(self, j, side, first, eps):
        """For each profile, whether it runs the way the tangency asks for already."""
        from . import surfacepms as sp
        out = []
        for k in range(self.way.count):
            hit, across = self.way.hits[0][k][j], self.way.across[0][k]
            near, far = self.curves[0][k][first], self.curves[0][k][first + 1]
            way = (4.0 * near - 3.0 * hit - far) / (2.0 * eps)
            want = sp._section_tangent(self.way.rules[j], V(*hit), V(*across), V(*way * side))
            out.append(want is None or np.linalg.norm(_array(want) * side - way / np.linalg.norm(way)) < 1e-3)
        return out


# --------------------------------------------------------------------------- the faces
def _breaks(way):
    """([where a guide has a corner], [where its edges meet without one]) on the way through the profiles."""
    sharp, smooth = set(), set()
    for j, guide in enumerate(way.guides):
        for place, corner in guide.joints():
            k = next(k for k, (a, b) in enumerate(zip(guide.ends, guide.ends[1:])) if min(a, b) - 1e-9 <= place <= max(a, b) + 1e-9)
            low, high = way.params[k], way.params[k + 1]
            point = guide.at(place)
            if min(abs(place - guide.ends[k]), abs(place - guide.ends[k + 1])) < 1e-6:
                found = low if abs(place - guide.ends[k]) < 1e-6 else high
            else:
                for _step in range(60):
                    s = (low + high) / 2.0
                    leg, f = way.leg(s)
                    if way.by_length:
                        ahead = (guide._length(place) - guide.reached(leg, f)) * (guide.far[-1] - guide.far[0]) > 0.0
                    else:
                        ahead = (point - way.on(way.hits, leg, f)[j]) @ way.plane(leg, f) > 0.0
                    low, high = (s, high) if ahead else (low, s)
                found = (low + high) / 2.0
            (sharp if corner else smooth).add(float(found))
    return sharp, smooth


def _run(way, columns, low, high, inner):
    """(the places along the way, the sections there, their slopes) from low to high: enough of them for the smooth curves
    through them to be right in between."""
    known = {}

    def section(s):
        if s not in known:
            known[s] = way.moved(columns, s)
        return known[s][0]
    step = 1e-4 * (high - low)
    ends = [(4.0 * section(a + d) - 3.0 * section(a) - section(a + 2.0 * d)) / (2.0 * d) for a, d in ((low, step), (high, -step))]
    stops = [low, *sorted(s for s in inner if low + 1e-6 * (high - low) < s < high - 1e-6 * (high - low)), high]
    stops = [a + (b - a) * i / 4.0 for a, b in zip(stops, stops[1:]) for i in range(4)] + [high]
    allowed = max(ALONG, 1e-6 * (high - low))
    while True:
        at = np.array(stops)
        rows = np.stack([section(s) for s in stops])
        slopes, h = loftjoin._slopes(at, rows, *ends), np.diff(at)[:, None, None]
        half = 0.5 * (rows[:-1] + rows[1:]) + h / 8.0 * (slopes[:-1] - slopes[1:])
        off = half - np.stack([section((a + b) / 2.0) for a, b in zip(stops, stops[1:])])
        line = slopes[:-1] + slopes[1:]
        off -= line * ((off * line).sum(2) / np.maximum((line * line).sum(2), 1e-12))[:, :, None]       # beside the line only
        off = np.linalg.norm(off, axis=2).max(1)
        if off.max() <= allowed:
            break
        if len(stops) > 200:
            raise _Back("The guide curves bend too sharply for this loft.")
        stops = loftring._halved(stops, off > allowed / 4.0)
    ahead = np.stack([known[s][1] for s in stops])
    if not way.by_length and (np.einsum("ijk,ik->ij", slopes[:, :columns.size], ahead) <= 0.0).any():
        raise _Back("The guide curves lead this loft back into itself.")
    return at, rows[:, :columns.size], slopes[:, :columns.size]


def _plain(outlines, way, a, b):
    """Whether the loft has straight lines from a to b on every section: straight edges, moved evenly."""
    if not outlines.straight(a, b) or way.rules:
        return False
    u = np.linspace(a, b, 9)
    parts = way.reach.parts(u)
    if way.reach.whole and np.ptp(parts, axis=1).max() > 1e-12:
        return False
    return np.allclose(parts, parts[:, :1] + (parts[:, -1:] - parts[:, :1]) * np.linspace(0.0, 1.0, 9), atol=1e-12)


def _flat(outlines, way, a, b):
    if not _plain(outlines, way, a, b):
        return None
    flat = loftjoin._Flat(outlines, a, b)
    rows, slopes = way.through(loftjoin._Stretch(outlines, a, b))
    return flat if np.allclose(slopes - slopes[:, :1], (slopes[:, -1:] - slopes[:, :1])
                               * np.linspace(0.0, 1.0, slopes.shape[1])[None, :, None], atol=1e-9) or \
        np.allclose(slopes, slopes[:, :1], atol=1e-9) else None


def skin(maker, obj, profiles, guides, influence="Global", rules=None, merge=True, held=None, joined=(), capped=False):
    """The skin of the loft through these profiles along these guide wires. maker, obj: as in loftends.Hold. rules: a guide
    tangency or None for each guide. held: the profiles the guides cross, when these ones are grown or shrunk from them (the
    walls of a Thin Feature). joined: the connectors, a point on each profile. capped: as in through_itself()."""
    if any(isinstance(p, Part.Vertex) for p in profiles):
        raise ValueError("Guide curves need profiles at both ends, not points.")
    guides, own = [_Guide(wire, held or profiles) for wire in guides], held or profiles
    places = loftends.level(own)
    if len(profiles) == 2 and places[0].Rotation.multVec(V(0, 0, 1)).dot(places[1].Rotation.multVec(V(0, 0, 1))) < ELBOW:
        raise ValueError("The profiles stand too far across each other.")
    centres = np.stack([_array(place.Base) for place in places])
    params = np.cumsum([0.0] + [max(float(np.linalg.norm(b - a)), 1e-9) for a, b in zip(centres, centres[1:])])
    chains = [guide.hits if held is None else [V(p.distToShape(Part.Vertex(hit))[1][0][0]) for p, hit in zip(profiles, guide.hits)]
              for guide in guides]
    try:
        outlines = loftjoin.Joined(profiles, loftends.level(profiles), chains + list(joined), merge, True)
    except ValueError as said:
        raise ValueError(MEET) if str(said) == loftjoin.CROSS and not joined else said
    marks = [_mark(outlines, chain) for chain in chains]
    hold = loftends.Hold(maker, obj, profiles)
    reach = _Reach(outlines, marks, influence or "Global", hold.active)
    outlines.joints = _apart(outlines.joints + reach.knots())
    way = _Way(hold, params, places, centres, guides, reach, rules)
    way.capped = capped
    cuts = outlines.marks or [0.0, 1.0]
    stretches = [_flat(outlines, way, a, b) or loftjoin._Stretch(outlines, a, b, reach.parts) for a, b in zip(cuts, cuts[1:])]
    columns = _Columns(way, outlines, stretches)
    if not any(guide.turns(way, j) for j, guide in enumerate(guides)):
        try:
            return _built(way, columns, stretches)
        except _Back:
            pass
    for guide in guides:
        guide.measure(params)
    way.by_length = True
    return _built(way, columns, stretches)


class _Side:
    """The faces of one stretch, one after the other along the way, as one surface."""

    def __init__(self, faces, ends):
        self.surfaces, self.ends = [face.Surface for face in faces], ends
        self.getUKnots = self.surfaces[0].getUKnots

    def value(self, u, v):
        return self.surfaces[max(0, min(len(self.surfaces), bisect.bisect_right(self.ends, v)) - 1)].value(u, v)


def through_itself(shape, rows, ends, params, closed=True, capped=False):
    """Whether a skin goes through itself, which its solid doesn't tell: FreeCAD calls it valid. rows: its faces, a row
    from the first to the last one round the profiles for each part of the way; ends: where those begin and end. capped:
    its ends are closed by flat faces."""
    if closed:
        sides, stops = [_Side(faces, ends) for faces in zip(*rows)], _apart([*ends, *params])
        return (loftjoin._meets(sides, stops, 21, 12, FOLD) and loftjoin._meets(sides, stops, 63, 36, FOLD)
                or capped and _through_an_end(sides, stops))
    import Mesh                 # along a line it takes many triangles; two or three touch at the crest of a fold
    mesh = Mesh.Mesh(shape.tessellate(max(shape.BoundBox.DiagonalLength, 1e-6) / 100.0))
    return mesh.hasSelfIntersections() and len(mesh.getSelfIntersections()) > 30


def _through_an_end(sides, stops):
    """Whether the skin comes back through the flat face at one of its ends, next to a guide that starts the other way."""
    stops = [a + (b - a) * k / 42.0 for a, b in zip(stops, stops[1:]) for k in range(42)] + [stops[-1]]
    across = [(side, a + (b - a) * k / 24.0) for side in sides for a, b in [(side.getUKnots()[0], side.getUKnots()[-1])]
              for k in range(24)]
    points = np.array([[list(side.value(u, v)) for side, u in across] for v in stops])
    for end, rest in ((points[0], points[1:]), (points[-1], points[-2::-1])):
        middle = end.mean(0)
        size, axes = np.linalg.svd(end - middle, full_matrices=False)[1:]
        high = (rest - middle) @ axes[2]
        if size[2] > 1e-6 * size[0] or high.min() > -ALONG or high.max() < ALONG:
            continue
        row, k = np.nonzero(high[:-1] * high[1:] < 0.0)
        part = high[row, k] / (high[row, k] - high[row + 1, k])
        hits = (rest[row, k] + (rest[row + 1, k] - rest[row, k]) * part[:, None] - middle) @ axes[:2].T
        ring = (end - middle) @ axes[:2].T
        run, off = np.roll(ring, -1, 0) - ring, hits[:, None] - ring[None]
        over = (off[..., 1] < 0.0) != (off[..., 1] < run[:, 1])
        with np.errstate(divide="ignore", invalid="ignore"):
            left = off[..., 0] < run[:, 0] * off[..., 1] / run[:, 1]
        inside = (over & left).sum(1) % 2 == 1
        along = np.clip((off * run).sum(2) / np.maximum((run * run).sum(1), 1e-18), 0.0, 1.0)
        away = np.linalg.norm(off - along[..., None] * run, axis=2).min(1)
        if (inside & (away > 1e-3 * np.ptp(ring, axis=0).max())).any():
            return True
    return False


def _built(way, columns, stretches):
    sharp, smooth = _breaks(way)
    ends = _apart([0.0, float(way.params[-1]), *(s for s in sharp if 1e-6 < s < way.params[-1] - 1e-6)])
    faces = []
    for low, high in zip(ends, ends[1:]):
        at, rows, slopes = _run(way, columns, low, high, _apart([*map(float, way.params), *smooth]))
        lines, start = loftring._lines(rows, slopes, list(at)), 0
        faces.append([])
        for stretch in stretches:
            stop = start + len(stretch.shares)
            faces[-1].append(stretch.shape([stretch.poles(line[start:stop]) for line in lines], at))
            start = stop
    shape = loftjoin._shell([face for row in faces for face in row])
    if not shape.isValid():
        raise ValueError("The loft along these guide curves runs into itself.")
    if (way.by_length or way.closed) and through_itself(shape, faces, ends, way.params, way.closed, way.capped):
        raise Crossed(ITSELF)
    return shape


def _mark(outlines, chain):
    """Where a guide is on the way round."""
    found = [loftjoin.share(line, point) for line, point in zip(outlines.lines, chain)]
    if not outlines.closed:
        return float(np.mean(found))
    found = [(s - line.shift) % 1.0 for s, line in zip(found, outlines.lines)]
    found = [0.0 if s > 1.0 - 1e-9 else s for s in found]
    return float(np.mean(found))


def _apart(places):
    """In their order, without those that are there twice."""
    out = []
    for place in sorted(places):
        if not out or place - out[-1] > 1e-9:
            out.append(place)
    return out
