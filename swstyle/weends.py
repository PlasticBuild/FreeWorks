# SPDX-License-Identifier: LGPL-2.1-or-later
"""The two ends of a bent member: one on an arc, or one merged of straight and bent members.

A straight member's ends are found along its line. These have a path of several lines and arcs, one after the other,
and an end lies wherever that path stops. End 2 is an arc's start and end 3 its other end; those of a merged member
are 4 and 5 (0 and 1 are the ends of a straight member; older files have them for a cap on a merged member too, and
those keep what they had).
"""
import json
import math

import FreeCAD as App

from . import wearctrim, wecut, wecutlist, weplace, werebuild, wetrim
from .facemerge import tidy

START, END = 2, 3
MERGED = 2              # added to them for a merged member: with its merging off, the first of its parts can be an arc
ALONG = 0.3         # a flat face that looks along the path at least this much lies across it
TOL = 1e-6


def under(body):
    """The bent or merged member under a body's trims and cuts, or None for a straight one."""
    while body is not None and not hasattr(body, "Target"):
        if getattr(body, "Merged", False) or type(getattr(body, "Proxy", None)).__name__ == "ArcMember":
            return body
        body = getattr(body, "TrimmedBody", None)
    return None


def profile(body):
    """The profile that a bent member was made of; of a merged one, the first."""
    member = under(body)
    while getattr(member, "Merged", False):
        first = member.Parts[0]
        member = under(first) or wetrim.base_of(first)
    return getattr(member, "Source", None) or member


class _Line:
    def __init__(self, a, b):
        self.start, self.way, self.length = a, (b - a).normalize(), (b - a).Length

    def near(self, p):
        return (p - self.start).dot(self.way)

    def point(self, s):
        return self.start + self.way * s

    def along(self, _s):
        return App.Vector(self.way)


class _Bend:
    def __init__(self, edge, back):
        self.path, self.back = wearctrim._Path(edge), back
        self.length = self.path.length * self.path.radius

    def _turn(self, s):
        return (self.length - s if self.back else s) / self.path.radius

    def near(self, p):
        s = self.path.turn(p) * self.path.radius
        return self.length - s if self.back else s

    def point(self, s):
        return self.path.point(self._turn(s))

    def along(self, s):
        return self.path.along(self._turn(s)) * (-1 if self.back else 1)


class Way:
    """The path of a bent member by how far along it a place is, in mm."""
    def __init__(self, body):
        member, place = under(body), wetrim.moved(body)
        self.pieces, self.closed = [], False
        if not getattr(member, "Merged", False):
            edge = wearctrim._arc(body)
            self.pieces, self.closed = [_Bend(edge, False)], edge.isClosed()
            return
        found = []
        for part in member.Parts:
            edge = wearctrim._arc(part)
            if edge is None:
                a, b = wetrim.line_at(part)
            else:
                edge = weplace.placed(edge, place)
                a, b = edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)
            found.append((edge, a, b) if edge is not None else (None, place.multVec(a), place.multVec(b)))
        ordered = _in_a_row(found)
        for edge, a, b, back in ordered:
            self.pieces.append(_Bend(edge, back) if edge is not None else _Line(b, a) if back else _Line(a, b))
        self.closed = len(found) > 1 and (self.pieces[0].point(0.0) - self.pieces[-1].point(self.pieces[-1].length)).Length < 1e-4

    def where(self, p):
        """How far along the path the point p is; before its start and past its end the path goes on straight."""
        best, before = None, 0.0
        for k, piece in enumerate(self.pieces):
            s = piece.near(p)
            on = min(max(s, 0.0), piece.length)
            off = (p - piece.point(on)).Length
            if best is None or off < best[0] - TOL:
                past = (p - piece.point(on)).dot(piece.along(on)) if (s < 0 and k == 0) or \
                    (s > piece.length and k == len(self.pieces) - 1) else 0.0
                best = (off, before + on + past)
            before += piece.length
        return best[1]

    @property
    def length(self):
        return sum(piece.length for piece in self.pieces)

    def frame(self, s):
        """(the point, the direction) at s."""
        for k, piece in enumerate(self.pieces):
            if s <= piece.length or k == len(self.pieces) - 1:
                on = min(max(s, 0.0), piece.length)
                along = piece.along(on)
                return piece.point(on) + along * (s - on), along
            s -= piece.length


def _in_a_row(found):
    """[(edge, a, b, whether it runs backwards)] of the parts, one after the other from a free end."""
    left, row = list(found), []

    def meet(p, q):
        return (p - q).Length < 1e-4
    first = next((k for k, (_e, a, b) in enumerate(left) for p in (a, b)
                  if not any(meet(p, q) for j, other in enumerate(left) if j != k for q in other[1:])), 0)
    edge, a, b = left.pop(first)
    back = any(meet(a, q) for other in left for q in other[1:]) and not any(meet(b, q) for other in left for q in other[1:])
    row.append((edge, a, b, back))
    at = a if back else b
    while left:
        k = min(range(len(left)), key=lambda k: min((left[k][1] - at).Length, (left[k][2] - at).Length))
        edge, a, b = left.pop(k)
        back = (b - at).Length < (a - at).Length
        row.append((edge, a, b, back))
        at = a if back else b
    return row


CHANGED = "%s was merged or taken apart. Edit the feature and select its end faces again."


def stands(body, end):
    """Whether a bent member's end is one of this body: a merged member's ends aren't those of its first arc alone."""
    member = under(body)
    return member is not None and bool(getattr(member, "Merged", False)) == (end >= START + MERGED)


def straightened(cap):
    """An end cap stands on an end that its member doesn't have now (its merging was turned off or on)."""
    return any(end >= START and not stands(body, end) for (_ref, end), body in zip(json.loads(cap.Used or "[]"), cap.Sources))


def face(body, end):
    """(the flat face at a bent member's end, the path's direction out of the member there), or (None, None)."""
    if not stands(body, end):
        raise RuntimeError("End Cap: " + CHANGED % body.Label)
    way = Way(body)
    best = None
    if not way.closed:
        for f in body.Shape.Faces:
            if f.Surface.TypeId != "Part::GeomPlane":
                continue
            s = way.where(f.CenterOfMass)
            along = way.frame(s)[1]
            if abs(f.normalAt(0, 0).dot(along)) < ALONG:
                continue
            rank = (round(s if end % 2 else -s, 6), f.Area)
            if best is None or rank > best[0]:
                best = (rank, f, along)
    return (best[1], best[2] * (1 if end % 2 else -1)) if best else (None, None)


def end_of(body, picked):
    """The end that a picked face is, or None."""
    more = MERGED if getattr(under(body), "Merged", False) else 0
    for end in (START + more, END + more):
        f = face(body, end)[0]
        if f is not None and f.isSame(picked):
            return end
    return None


def back(body, end, distance):
    """What takes something from a bent member's end to the place that far back along its path."""
    way = Way(body)
    s = way.where(face(body, end)[0].CenterOfMass)
    p, along = way.frame(s)
    q, there = way.frame(s - distance if end % 2 else s + distance)
    turn = App.Rotation(along, there)
    return App.Placement(q - turn.multVec(p), turn)


def length(body, whole):
    """The cut list's length of a merged member after trims and cuts. whole: that of all its parts together, where a
    mitred corner counts twice (each part is as long as its outer side)."""
    member = under(body)
    if member is body:
        return whole
    way = Way(body)
    if way.closed:
        return whole

    def reach(shape):
        at = [way.where(p) for e in shape.Edges for p in ([v.Point for v in e.Vertexes] if e.Curve.TypeId == "Part::GeomLine"
                                                         else e.discretize(33))]
        return min(at), max(at)
    (a, b), (c, d) = reach(weplace.placed(member.Shape, wetrim.moved(body))), reach(body.Shape)
    corners, at = [], 0.0
    for one, two in zip(way.pieces, way.pieces[1:]):
        at += one.length
        corners.append((at, math.tan(one.along(one.length).getAngle(two.along(0.0)) / 2)))
    every = sum(size for _at, size in corners)
    more = whole - (b - a)
    if every > TOL:
        more *= sum(size for at, size in corners if c < at < d) / every
    return d - c + more


def _hangs_free(body, end, f, n, distance, gone):
    """Whether what lies behind the plane that far before the end is the end alone. In a tight bend the inner side may not
    reach that plane at all: then the end hangs together there with the part of the member that turns back."""
    way = Way(body)
    at, q, steps = way.where(f.CenterOfMass), f.CenterOfMass - n * distance, 400
    back_ = at if end % 2 else way.length - at
    crossed = None
    for k in range(steps + 1):
        s = back_ * k / steps
        ahead = (way.frame(at - s if end % 2 else at + s)[0] - q).dot(n) > TOL
        if crossed is None:
            crossed = None if ahead else s
        elif ahead:
            return all(abs(way.where(v.Point) - at) < s for g in gone for v in g.Vertexes)
    return crossed is not None


class ShorterEnd:
    """A bent member made shorter at one end, for an Inward end cap."""
    def __init__(self, obj):
        obj.addProperty("App::PropertyLink", "TrimmedBody", "Base", "The member before")
        obj.addProperty("App::PropertyInteger", "End", "Base", "2 start, 3 end of the path; 4 and 5 of a merged member")
        obj.addProperty("App::PropertyDistance", "Length", "Base", "How much shorter")
        obj.Proxy = self

    def execute(self, obj):
        from .weprofile import _half_space
        body = obj.TrimmedBody
        if body is None or body.Shape.isNull():
            return
        shape = body.Shape
        if not stands(body, obj.End):   # the end cap says it, the member stays whole
            from . import webodies
            obj.Shape = webodies._own(shape.copy())
            return
        f, along = face(body, obj.End)
        if f is None:
            raise RuntimeError("End Cap: no planar end face on %s" % body.Label)
        n = f.normalAt(0, 0)
        n = n if n.dot(along) > 0 else -n
        # behind the end's plane lies more of a member that turns back: only what hangs on this end goes
        beyond = shape.common(_half_space(f.CenterOfMass - n * float(obj.Length), n, 2 * shape.BoundBox.DiagonalLength + 100.0))
        gone = [s for s in beyond.Solids if s.distToShape(f)[0] < 1e-6]
        out = shape.cut(gone) if gone else shape
        if not gone or not out.Solids:
            raise RuntimeError("End Cap: nothing would be left of %s; use a thinner cap." % body.Label)
        out = tidy(out)
        obj.Shape = out.Solids[0] if len(out.Solids) == 1 else out
        new, way_out = face(obj, obj.End)       # it must end there now, across its path
        if new is None or way_out.dot(n) <= 0 or abs((new.CenterOfMass - f.CenterOfMass).dot(n) + float(obj.Length)) > 1e-4 or \
                not _hangs_free(body, obj.End, f, n, float(obj.Length), gone):
            obj.Shape = shape
            raise RuntimeError("End Cap: the bend of %s is too tight for a cap of this thickness; use a thinner cap or Outward." % body.Label)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def shorten(doc, body, end, length):
    obj = doc.addObject("Part::FeaturePython", "ShorterEnd")
    ShorterEnd(obj)
    if App.GuiUp:
        wecut.ViewProviderCutBody(obj.ViewObject)
    obj.TrimmedBody, obj.End, obj.Length = body, end, length
    werebuild.recompute(doc, [obj])
    return obj
