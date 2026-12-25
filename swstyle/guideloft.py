# SPDX-License-Identifier: LGPL-2.1-or-later
"""A loft between two closed profiles along guide curves that turn, as SOLIDWORKS makes it.

surfacepms cuts the guides with planes between the two profiles, which can't work where the profiles stand across each
other (an elbow).  Here every point of the first profile runs to its partner on the second, the one at the same share of
the way round from guide to guide, and it leaves the straight line between them by what the guides leave theirs: all of
it at a guide, fading to the next one by 3 t^2 - 2 t^3.  Measured on the stored faces of a part with two such lofts, where
that is right to a ten-thousandth: each is a cubic from profile to profile, with a corner line for every corner of either
profile.  Not measured: two profiles that both have corners; as many of them between two guides run corner to corner."""
import math

import FreeCAD as App
import Part

from . import guidegrid, loftring

REACH = 1e-3        # how far from a profile a guide may end
CLOSE = 5e-8        # how far from its profiles the loft may end


class _Round:
    """A closed profile by the share of the way round it, from a point on it."""

    def __init__(self, wire, start, flip):
        self.edges = []
        for edge in wire.OrderedEdges:
            first, last = edge.FirstParameter, edge.LastParameter
            if edge.Orientation == "Reversed":
                first, last = last, first
            self.edges.append((edge, first, last, edge.Length))
        for before, after in zip(self.edges, self.edges[1:] + self.edges[:1]):
            if (before[0].valueAt(before[2]) - after[0].valueAt(after[1])).Length > 1e-4:
                raise ValueError("A profile of this loft has edges that don't follow each other.")
        self.length = sum(row[3] for row in self.edges)
        self.flip, self.start = flip, 0.0
        self.start = self.share(start)

    def _raw(self, along):
        along %= self.length
        for edge, first, last, length in self.edges:
            if along <= length or edge is self.edges[-1][0]:        # rounding: not past the last edge, to its start
                break
            along -= length
        along = min(along, length)
        return edge.valueAt(edge.getParameterByLength(along if last > first else length - along))

    def at(self, share):
        return self._raw(self.start * self.length + (-share if self.flip else share) * self.length)

    def share(self, point):
        """The share of the way round of the point of the profile that is nearest to this one."""
        best, passed = None, 0.0
        for edge, first, last, length in self.edges:
            away, pairs, _info = edge.distToShape(Part.Vertex(point))
            if best is None or away < best[0] - 1e-9:
                part = loftring.up_to(edge, pairs[0][0])
                best = away, passed + (part if last > first else length - part)
            passed += length
        share = (best[1] / self.length - self.start) % 1.0
        share = (1.0 - share) % 1.0 if self.flip else share
        return 0.0 if share > 1.0 - 1e-9 else share

    def corners(self):
        if len(self.edges) == 1:
            return []
        return [self.share(edge.valueAt(first)) for edge, first, _last, _length in self.edges]


def _winding(profile, run):
    """Whether this profile turns about this direction."""
    points = [profile.at(i / 32.0) for i in range(32)]
    middle = sum(points, App.Vector()) * (1.0 / len(points))
    return sum(((a - middle).cross(b - middle) for a, b in zip(points, points[1:] + points[:1])), App.Vector()).dot(run) > 0


class _Guide:
    """The part of a guide between the two profiles, by the share of its length."""

    def __init__(self, wire, profiles, reach):
        edges = [edge for group in Part.sortEdges(wire.Edges) for edge in group]
        self.edges, ends = edges, []
        for profile in profiles:
            away, pairs, _info = wire.distToShape(profile)
            if away > reach:
                raise ValueError("Each guide curve must cross every profile.")
            ends.append(self._along(pairs[0][0]))
            self.__dict__.setdefault("hits", []).append(pairs[0][1])
        self.first, self.last = ends
        if abs(self.last - self.first) < 1e-6:
            raise ValueError("A guide curve does not run from one profile to the other.")

    def _ends(self, edge):
        first, last = edge.FirstParameter, edge.LastParameter
        return (last, first) if edge.Orientation == "Reversed" else (first, last)

    def _along(self, point):
        best, passed = None, 0.0
        for edge in self.edges:
            away, pairs, _info = edge.distToShape(Part.Vertex(point))
            if best is None or away < best[0] - 1e-9:
                first, last = self._ends(edge)
                part = loftring.up_to(edge, pairs[0][0])
                best = away, passed + (part if last > first else edge.Length - part)
            passed += edge.Length
        return best[1]

    def at(self, share, after=True):
        """(the point, the way it goes per unit of share); after: of two edges that meet there the one that follows."""
        run = self.last - self.first
        along, forward = self.first + share * run, after == (run > 0)
        for number, edge in enumerate(self.edges):
            final = number == len(self.edges) - 1
            if along < edge.Length - 1e-7 or final or not forward and along <= edge.Length + 1e-7:
                break
            along -= edge.Length
        along = min(max(along, 0.0), edge.Length)
        first, last = self._ends(edge)
        on = edge.getParameterByLength(along if last > first else edge.Length - along)
        way = App.Vector(edge.tangentAt(on)).normalize() * (1.0 if last > first else -1.0)
        return edge.valueAt(on), way * run

    def corners(self):
        """The shares at which one of its edges ends."""
        ends, passed = [], 0.0
        for edge in self.edges[:-1]:
            passed += edge.Length
            share = (passed - self.first) / (self.last - self.first)
            if 1e-6 < share < 1 - 1e-6:
                ends.append(share)
        return sorted(ends)


def _cubic(p0, t0, p1, t1, f):
    return (p0 * ((1 + 2 * f) * (1 - f) ** 2) + t0 * (f * (1 - f) ** 2)
            + p1 * (f * f * (3 - 2 * f)) - t1 * (f * f * (1 - f)))


def _steps(guides):
    """The shares between which one cubic follows every guide."""
    stops = sorted({0.0, 1.0, *(round(c, 9) for guide in guides for c in guide.corners())})
    out = [0.0]
    for low, high in zip(stops, stops[1:]):
        for count in (1, 2, 3, 4, 6, 8, 12, 16):
            cuts = [low + (high - low) * i / count for i in range(count + 1)]
            off = 0.0
            for a, b in zip(cuts, cuts[1:]):
                for guide in guides:
                    (p0, t0), (p1, t1) = guide.at(a), guide.at(b, False)
                    off = max([off] + [(_cubic(p0, t0 * (b - a), p1, t1 * (b - a), f)
                                        - guide.at(a + (b - a) * f)[0]).Length for f in (0.25, 0.5, 0.75)])
            if off < 5e-5 * abs(guides[0].last - guides[0].first):
                break
        out += cuts[1:]
    return out


def _shares(marks, u):
    """What each guide has to say at u: all at its own mark, fading smoothly to the next one on either side."""
    if len(marks) == 1:
        return [1.0]
    out = [0.0] * len(marks)
    for j, mark in enumerate(marks):
        after = marks[(j + 1) % len(marks)] + (1.0 if j == len(marks) - 1 else 0.0)
        if mark - 1e-12 <= u <= after + 1e-12:
            part = (u - mark) / (after - mark)
            part = part * part * (3.0 - 2.0 * part)
            out[j] += 1.0 - part
            out[(j + 1) % len(marks)] += part
            break
    return out


def blended(profiles, guides, reach=REACH, held=None, check=True):
    """The faces of the loft between these two closed wires along these guide wires, as a shell. held: the profiles the
    guides cross, when these ones are grown or shrunk from them (the walls of a Thin Feature). check: refuse it when it goes
    through itself."""
    if len(profiles) != 2 or not guides or not all(isinstance(p, Part.Wire) and p.isClosed() for p in profiles):
        raise ValueError("This way of lofting along guide curves takes two closed profiles.")
    guides = [_Guide(guide, held or profiles, reach) for guide in guides]
    if held:
        for guide in guides:
            guide.hits = [p.distToShape(Part.Vertex(hit))[1][0][0] for p, hit in zip(profiles, guide.hits)]
    middles = [sum(p.discretize(33)[:-1], App.Vector()) * (1.0 / 32) for p in profiles]
    # the way through each profile, not from one to the other: across an elbow that says nothing about the turn
    ways = [sum((guide.at(share, after)[1] for guide in guides), App.Vector()) for share, after in ((0.0, True), (1.0, False))]
    if min(way.Length for way in ways) < 1e-9 or (middles[1] - middles[0]).Length < 1e-9:
        raise ValueError("These guide curves don't show the way from one profile to the other.")
    rounds = [_Round(p, guides[0].hits[k], False) for k, p in enumerate(profiles)]
    for profile, way in zip(rounds, ways):
        profile.flip = not _winding(profile, way)
    rows = sorted(((r0, r1, guide) for guide in guides
                   for r0, r1 in [[rounds[k].share(guide.hits[k]) for k in (0, 1)]]), key=lambda row: row[0])
    if any(b[0] - a[0] < 1e-6 or b[1] - a[1] < 1e-6 for a, b in zip(rows, rows[1:])):
        raise ValueError("Two of the guide curves meet or cross each other: pick other guides.")
    guides = [row[2] for row in rows]
    marks = [0.5 * (row[0] + row[1]) for row in rows]
    stops = [(a, b) for a, b, _guide in rows] + [(1.0, 1.0)]
    for low, high in zip(stops[:], stops[1:]):
        # as many corners on both profiles from this guide to the next: each runs to its own partner, not to the same share
        inside = [sorted(c for c in rounds[k].corners() if low[k] + 1e-6 < c < high[k] - 1e-6) for k in (0, 1)]
        if len(inside[0]) == len(inside[1]):
            stops += zip(*inside)
    stops = [(0.5 * (a + b), a, b) for a, b in sorted(stops)]

    def share(u, k):
        """The share of the way round profile k that belongs to u."""
        for low, high in zip(stops, stops[1:]):
            if u <= high[0] + 1e-12:
                return low[1 + k] + (u - low[0]) / (high[0] - low[0]) * (high[1 + k] - low[1 + k])
        return 1.0

    def back(part, k):
        for low, high in zip(stops, stops[1:]):
            if part <= high[1 + k] + 1e-12:
                return low[0] + (part - low[1 + k]) / (high[1 + k] - low[1 + k]) * (high[0] - low[0])
        return 1.0
    corners = sorted(back(part, k) for k in (0, 1) for part in rounds[k].corners())
    corners = [c for i, c in enumerate(corners) if (not i or c - corners[i - 1] > 1e-6) and c < 1.0 - 1e-6] or [0.0]
    steps = _steps(guides)

    def off(guide, share_, after):
        """How far the guide is off the straight line between its two ends, and the way that changes."""
        (start, _w), (end, _x) = guide.at(0.0), guide.at(1.0, False)
        point, way = guide.at(share_, after)
        return point - start * (1 - share_) - end * share_, way - (end - start)
    bends = [[(off(guide, a, True), off(guide, b, False)) for guide in guides] for a, b in zip(steps, steps[1:])]

    def section(u):
        """The poles of the line that starts at u, from profile to profile."""
        u = u - 1.0 if u > 1.0 + 1e-12 else u
        p0, p1 = rounds[0].at(share(u, 0)), rounds[1].at(share(u, 1))
        pull, poles = _shares(marks, u % 1.0), []
        for (a, b), ends in zip(zip(steps, steps[1:]), bends):
            points = []
            for at, side in ((a, 0), (b, 1)):
                point, way = p0 * (1 - at) + p1 * at, p1 - p0
                for w, end in zip(pull, ends):
                    point, way = point + end[side][0] * w, way + end[side][1] * w
                points.append((point, way * (b - a)))
            (q0, t0), (q1, t1) = points
            poles += [q0, q0 + t0 / 3.0, q1 - t1 / 3.0] + ([q1] if b == steps[-1] else [])
        return poles
    faces = []
    for low, high in zip(corners, corners[1:] + [corners[0] + 1.0]):
        # the guides' pull has a bend at each guide: a knot there
        inner = sorted(m + n for m in marks for n in (0.0, 1.0) if low + 1e-6 < m + n < high - 1e-6)
        cuts = [low, *inner, high]
        for dense in (48, 96, 192, 384):
            at = []
            for a, b in zip(cuts, cuts[1:]):
                count = max(8, int(math.ceil(dense * (b - a))))
                at += [a + (b - a) * i / count for i in range(count)]
            at.append(high)
            lines = [section(u) for u in at]
            curves = []
            for row in range(len(lines[0])):
                curve = Part.BSplineCurve()
                curve.interpolate(Points=[line[row] for line in lines], Parameters=at)
                curves.append(curve)
            # its ends have to lie on the profiles, or a feature that goes on from there leaves slivers between
            if all((curve.value(u) - rounds[k].at(share(u % 1.0, k))).Length < CLOSE for k, curve in ((0, curves[0]), (1, curves[-1]))
                   for u in [0.5 * (one + other) for one, other in zip(at, at[1:])]):
                break
        surface = Part.BSplineSurface()
        surface.buildFromPolesMultsKnots(
            [[curve.getPole(i + 1) for curve in curves] for i in range(curves[0].NbPoles)],
            curves[0].getMultiplicities(), [4] + [3] * (len(steps) - 2) + [4], curves[0].getKnots(), steps,
            False, False, curves[0].Degree, 3)
        faces.append(surface.toShape())
    shell = Part.makeShell(faces)
    if len(faces) > 1:
        shell.sewShape(1e-4)
        shell = shell if shell.ShapeType == "Shell" else shell.Shells[0] if len(shell.Shells) == 1 else Part.makeShell(faces)
    if check and guidegrid.through_itself(shell, [faces], [0.0, 1.0], []):
        raise guidegrid.Crossed(guidegrid.ITSELF)
    return shell


def renew(obj):
    """Gives a loft the hidden FwGuideRule: skin() makes it. A loft made by an older version has none and keeps its shape
    until it is edited. True when that can change its shape now."""
    if getattr(obj, "FwGuideRule", False):
        return False
    if not hasattr(obj, "FwGuideRule"):
        obj.addProperty("App::PropertyBool", "FwGuideRule", "SWStyle", "", 4)
    obj.FwGuideRule = True
    return any(getattr(obj, name, None) for name in ("Guides", "Close", "Centerline", "Connectors"))


def skin(obj, profiles, guides, tangency, sections, held=None, smooth=None):
    """The skin of a loft along guide curves. blended() is used where it is known to give what SOLIDWORKS gives (two closed
    profiles, two guides or more, To Next Guide, no other options). smooth() builds the others: guidegrid. Where that can't,
    sections(steady) builds it from sections across the way from profile to profile, and where no such section meets every
    guide, an elbow, it is blended() again. held: as in blended()."""
    gap = getattr(obj, "FwGuideGap", None)      # a loft from a SOLIDWORKS file: how far its guides may end from the profiles
    if gap is None and not getattr(obj, "FwGuideRule", False):
        return sections(False)
    influence = getattr(obj, "GuideInfluence", None) or "Global"
    plain = (len(profiles) == 2 and all(isinstance(p, Part.Wire) and p.isClosed() for p in profiles) and not obj.Close
             and not tangency and all(getattr(obj, end + "Constraint") in ("Default", "None") for end in ("Start", "End")))
    first = plain and influence == "To Next Guide" and (gap is not None or len(guides) > 1)
    error = None
    if first:
        try:
            shape = blended(profiles, guides, REACH if gap is None else float(gap), held, gap is None)
            if shape.isValid():
                return shape
        except Exception as said:
            error = said
    if smooth is not None and getattr(obj, "FwGuideRule", False) and not obj.Close:
        try:
            return smooth()
        except guidegrid.Crossed:
            raise
        except ValueError:
            pass                    # the ways below say what is wrong, or can do it
        except Exception as said:
            from .surfacepms import _fw_log
            _fw_log("guideloft.py:smooth", said)
    try:
        return sections(True)
    except Exception as said:
        if error is not None:
            raise error
        if first or not plain:
            raise
        error = said
    try:
        shape = blended(profiles, guides, held=held)
    except guidegrid.Crossed:
        raise
    except Exception:
        raise error
    if influence not in ("To Next Guide", "Global"):
        raise ValueError("The profiles stand too far across each other for this Guide curves influence. Choose To Next "
                         "Guide or Global.")
    return shape
