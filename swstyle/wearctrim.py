# SPDX-License-Identifier: LGPL-2.1-or-later
"""End Trim of a structural member on an arc: it ends at a plane, at the side of the boundary body it runs into, or is
coped to that body. wetrim.py trims the straight members, along the line of their path; an arc has none, and a Trim/Extend
of a bent member did nothing and did not say so. What can't be done to a bent member is said (Failed, on the page and in
the tree)."""
import math

import FreeCAD as App
import Part

from . import wecut, weplace, werebuild, wetrim
from .facemerge import tidy

GROUP = "Trim/Extend"
TOL = 1e-6
CORNER = "%s runs along an arc or has bends. End Miter and End Butt need straight members: use End Trim."
RING = "%s is a closed ring: it has no end to trim."
MERGED = "%s is merged of several members. Trim the members before they are merged."
SHORT = "%s doesn't reach the trimming boundary, and a bent member can't be extended. Make its arc longer."
ROUND = "%s can't be cut flat at this body. Use Coped cut."
NOTHING = "Nothing would be left of %s."


class Refused(RuntimeError):
    """A trim that can't be made, with the reason."""


def _arc(body):
    """The arc under a member's shape, where Move/Copy Body took it, or None."""
    from . import wecutlist, weplace
    member = wecutlist._arc_of(body)
    if member is None or not member.Path or member.Source is None:
        return None
    path, subs = member.Path
    edge = weplace.placed(path.Shape.getElement(subs[0]), weplace.path_place(member.Source))
    return weplace.placed(edge, wetrim.moved(body))


def bent(body):
    """Whether this module trims the body, or says why not."""
    return body is not None and wetrim.base_of(body) is None and wetrim._bent(body)


class _Path:
    """The arc by how far along it a point is, 0 at its start to length (in radians)."""
    def __init__(self, edge):
        curve = edge.Curve
        self.centre, self.radius = curve.Center, curve.Radius
        self.x = (curve.value(0.0) - self.centre).normalize()
        self.y = (curve.value(math.pi / 2) - self.centre).normalize()
        self.first, self.length = edge.FirstParameter, edge.LastParameter - edge.FirstParameter
        self.edge = edge

    def turn(self, point):
        """How far along; past the start it is negative (as far as half of what is open)."""
        out = point - self.centre
        t = (math.atan2(out.dot(self.y), out.dot(self.x)) - self.first) % (2 * math.pi)
        return t if t <= self.length + (2 * math.pi - self.length) / 2 else t - 2 * math.pi

    def point(self, t):
        return self.centre + self.radius * (self.x * math.cos(self.first + t) + self.y * math.sin(self.first + t))

    def along(self, t):
        return (self.y * math.cos(self.first + t) - self.x * math.sin(self.first + t)).normalize()

    def at_plane(self, p, n):
        """Where the arc goes through the plane."""
        a, b, d = self.radius * self.x.dot(n), self.radius * self.y.dot(n), (p - self.centre).dot(n)
        size = math.hypot(a, b)
        if size < TOL or abs(d) > size:
            return []
        middle, half = math.atan2(b, a), math.acos(d / size)
        found = (self.turn(self.centre + self.radius * (self.x * math.cos(t) + self.y * math.sin(t)))
                 for t in (middle - half, middle + half))
        return sorted({round(t, 9) for t in found if -1e-9 <= t <= self.length + 1e-9})

    def sector(self, a, b):
        """The space from the place a to the place b, round the arc's axis."""
        axis, size = self.x.cross(self.y), 4 * self.radius
        a, b = max(a, (self.length - 2 * math.pi) / 2), min(b, (self.length + 2 * math.pi) / 2)
        turn = App.Rotation(self.x * math.cos(self.first + a) + self.y * math.sin(self.first + a), App.Vector(), axis, "ZXY")
        out = Part.makeCylinder(size, 2 * size, App.Vector(0, 0, -size), App.Vector(0, 0, 1), math.degrees(b - a))
        out.Placement = App.Placement(self.centre, turn)
        return out

    def at_body(self, shape):
        return sorted(self.turn(v.Point) for v in self.edge.section(shape).Vertexes)


def _reach(path, shape):
    """From where to where along the path the member still goes, after the trims before."""
    at = [path.turn(v.Point) for v in shape.Vertexes]
    return (max(0.0, min(at)), min(path.length, max(at))) if at else (0.0, path.length)


def _cuts(path, hits, reach, inside=None):
    """[(the end that is trimmed: 0 start, 1 end, where the path is cut)], None when nothing is left. The longest piece
    between the places where the path meets the boundary stays: a hoop that stands on one beam with both its ends is
    trimmed at both. inside: whether a point of the path lies in the boundary body; what does goes, also when it is the
    longest piece (End Trim of a straight member does the same)."""
    marks = [reach[0]] + [t for t in sorted(hits) if reach[0] < t < reach[1]] + [reach[1]]
    pieces = [i for i in range(len(marks) - 1)
              if inside is None or len(marks) == 2 or not inside((marks[i] + marks[i + 1]) / 2)]
    if not pieces:
        return None
    k = max(pieces, key=lambda i: marks[i + 1] - marks[i])
    return ([(1, marks[k + 1])] if k + 2 < len(marks) else []) + ([(0, marks[k])] if k else [])


def _side(shape, path, end, at):
    """(point, normal towards what stays) of the side of a body that the path comes to at `at`: its flat face there, or
    the plane that touches a round one, square to the way the path takes. None: neither."""
    p = path.point(at)
    back = path.along(at) * (-1 if end else 1)
    near = Part.Vertex(p)
    faces = [f for f in shape.Faces if f.distToShape(near)[0] < 1e-4]
    flat = [f for f in faces if f.Surface.TypeId == "Part::GeomPlane"]
    if flat:
        n = max((f.normalAt(0, 0) for f in flat), key=lambda v: abs(v.dot(back)))
        return p, n if n.dot(back) > 0 else -n
    for f in faces:
        if f.Surface.TypeId == "Part::GeomCylinder":
            axis = App.Vector(f.Surface.Axis).normalize()
            n = back - axis * back.dot(axis)
            if n.Length > 1e-3:
                n.normalize()
                return f.Surface.Center + n * f.Surface.Radius, n
    return None


def _left(shape, tool, path, end, at, flat, plane=None):
    """What stays of the member's shape: all of it on this side of the place `at` of its path."""
    solids = shape.cut(tool).Solids + (shape.common(tool).Solids if flat else [])
    near = _one_side(shape, tool, path, end, at, plane, solids) if plane else None
    stays = near if near is not None else [s for s in solids if (path.turn(s.CenterOfMass) < at) == bool(end)]
    if not stays:
        return None
    out = tidy(stays[0] if len(stays) == 1 else stays[0].fuse(stays[1:]))
    return out.Solids[0] if len(out.Solids) == 1 else out


def _one_side(shape, tool, path, end, at, plane, solids):
    """What stays where the arc goes through the plane at a flat angle, and again elsewhere: what lies behind the plane can
    hang together past both places then, and belongs to neither side. So the cut is made around `at` only, halfway to the
    next place on each side. None: the pieces are apart as they are."""
    marks = path.at_plane(*plane)
    before = max((t for t in marks if t < at - 1e-6), default=None)
    after = min((t for t in marks if t > at + 1e-6), default=None)
    first, last = (before, after) if end else (after, before)       # on the side that stays, on the side that goes
    if first is None:
        return None
    half = (first + at) / 2
    spans = [_reach(path, s) for s in solids]
    if not any(lo < min(half, at) and hi > max(half, at) + 1e-6 for lo, hi in spans):
        return None
    far = (last + at) / 2 if last is not None else (path.length + .2 if end else -.2)
    whole = shape.common(path.sector(-.2, half) if end else path.sector(half, path.length + .2))
    return whole.Solids + shape.common(path.sector(*sorted((half, far)))).cut(tool).Solids


class BentTrim:
    """A member on an arc, trimmed at one end."""
    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyLink", "TrimmedBody", GROUP, "The member before the trim")
        add("App::PropertyLinkSub", "Boundary", GROUP, "The body, plane or face that it is trimmed at")
        add("App::PropertyBool", "Flat", GROUP, "The boundary is a plane or a flat face, not a body")
        add("App::PropertyBool", "Coped", GROUP, "Cut to the body's shape")
        add("App::PropertyDistance", "Gap", GROUP, "Left free before the boundary")
        obj.Proxy = self

    def execute(self, obj):
        body = obj.TrimmedBody
        if body is None or body.Shape.isNull() or not obj.Boundary:
            return
        other, subs = obj.Boundary
        obj.Shape = cut(body, other, (subs or ("",))[0], obj.Flat, obj.Coped, float(obj.Gap))

    def dumps(self):
        return None

    def loads(self, state):
        return None


def cut(body, other, sub, flat, coped, gap):
    """The body's shape trimmed at the boundary, or Refused."""
    edge = _arc(body)
    if edge is None:
        raise Refused(MERGED)
    if edge.isClosed():
        raise Refused(RING)
    path, shape = _Path(edge), body.Shape
    side = None
    if flat:
        side = wetrim.source_plane(other, sub)
        hits = path.at_plane(*side) if side is not None else []
    else:
        hits = path.at_body(other.Shape)
    if not hits:
        raise Refused(SHORT)
    inside = None
    if not flat or wetrim.base_of(other) is not None:       # (a flat face of a member: that member is the boundary)
        room = other.Shape if not flat else weplace.solid_of(other)
        inside = lambda t: wetrim._in_leg(path.point(t), path.along(t), room)
    cuts = _cuts(path, hits, _reach(path, shape), inside)
    if cuts is None:
        raise Refused(NOTHING)
    for end, at in cuts:
        if coped and not flat:
            shape = _left(shape, other.Shape, path, end, at, False)
        else:
            shape = _flat(shape, side or _side(other.Shape, path, end, at), path, end, at, gap)
        if shape is None or shape.isNull() or not shape.Solids:
            raise Refused(NOTHING)
    return shape


def _flat(shape, side, path, end, at, gap):
    """shape cut at the plane side (point, normal), gap before it."""
    from .weprofile import _half_space
    if side is None:
        raise Refused(ROUND)
    p, n = side
    back = path.along(at) * (-1 if end else 1)
    n = n if n.dot(back) > 0 else -n
    p = p + n * gap
    hits = path.at_plane(p, n)
    if not hits:
        raise Refused(ROUND)
    at = min(hits, key=lambda t: abs(t - at))
    return _left(shape, _half_space(path.point(at), -n, 2 * shape.BoundBox.DiagonalLength + 100.0), path, end, at, True,
                 (p, n))


def trim(doc, body, other, sub, flat, coped, gap):
    """The trimmed member, or None when the boundary leaves it as it is. Refused: why it can't be."""
    shape = cut(body, other, sub, flat, coped, gap)
    if shape.Volume > body.Shape.Volume - TOL:
        return None
    obj = doc.addObject("Part::FeaturePython", "BentTrim")
    BentTrim(obj)
    if App.GuiUp:
        wecut.ViewProviderCutBody(obj.ViewObject)
    obj.TrimmedBody, obj.Boundary = body, (other, [sub] if sub else [])
    obj.Flat, obj.Coped, obj.Gap = flat, coped, gap
    werebuild.recompute(doc, [obj])
    return obj


def build(te, tip, add, created, trimmed, boundary, gap):
    """The bent members of a Trim/Extend. Returns why one of them can't be trimmed, or ""."""
    from . import wetrimkeep
    doc, why = te.Document, []

    def name(ref):
        member, k = wetrim.member_of(ref)
        return "%s[%d]" % (doc.getObject(member).Label, k + 1)
    if te.CornerType != "End Trim":
        both = trimmed[:1] + [b["ref"] for b in boundary[:1] if b.get("kind") == "body"]
        return next((CORNER % name(ref) for ref in both if bent(tip(ref))), "")
    for ref in trimmed:
        if not bent(tip(ref)):
            continue
        for b in boundary:
            flat = b.get("kind") != "body"
            other, sub = wetrimkeep.face_source(doc, b, tip) if flat else (tip(b["ref"]), "")
            if other is None or b.get("ref") == ref:
                continue
            try:
                made = trim(doc, tip(ref), other, sub, flat, te.Cut == "Coped cut", gap)
            except Refused as reason:
                why.append(str(reason) % name(ref))
                continue
            if made is not None:
                add(ref, made)
    return " ".join(dict.fromkeys(why))
