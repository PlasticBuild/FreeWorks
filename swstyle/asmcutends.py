# SPDX-License-Identifier: LGPL-2.1-or-later
"""The solid of an assembly's Extruded Cut: where it starts and ends, its draft, and Flip side to cut.

- From: the sketch's plane, so far from it, the height of a vertex, or a face or plane. On a face that is slanted or
  round the outline is laid onto it, and a Blind cut ends on the same face moved by the depth, as in a part.
- Up To Next ends where the first piece of material ends that the whole outline runs into. Up To Body ends on a body.
- Up To Surface and Offset From Surface end on the face itself, also on a slanted or round one (as in a part, with the
  surfaces of uptoends). They ended flat at the height of the middle of the face.
- The face or vertex is kept as a point of its component and follows it (asmitemface).
- A draft goes round every outline of the sketch, the other way round an outline inside another, and both ways from the
  sketch with Mid Plane. Direction 2 has a draft of its own.
- Flip side to cut takes away what is outside the outline. Reverse Direction turns the cut round.
- What cannot be made says why (Unmade): the page stays open, and after a change of a part it is a row in What's Wrong.

A cut from a file made before keeps the shape it has until its page is closed with OK (RULES).
"""
import math

import FreeCAD as App

from . import asmcore as ac
from . import contours, uptoends

V = App.Vector
RULES, NOW = "CutRules", 2
FROM = contours.FROM_MODES      # Sketch Plane, Surface/Face/Plane, Vertex, Offset
BOTH = "Through All - Both"
ENDS2 = ("Blind", "Through All", "Up To Next", "Up To Vertex", "Up To Surface", "Offset From Surface", "Up To Body")
ENDS = ENDS2[:2] + (BOTH,) + ENDS2[2:] + ("Mid Plane",)
TAKES = {"Up To Vertex": "Vertex", "Up To Surface": "Face", "Offset From Surface": "Face", "Up To Body": "Body",
         FROM[1]: "Face", FROM[2]: "Vertex"}     # what has to be picked for it
PLANE = "="                     # before the name of a plane of the assembly, in place of component|x,y,z
PLANES = ("App::Plane", "PartDesign::Plane", "Part::DatumPlane")
PROPS = (
    ("App::PropertyInteger", RULES, "Cut", "How its ends and its draft are worked out"),
    ("App::PropertyBool", "FlipSide", "Cut", "Flip side to cut: takes away what is outside the profile"),
    ("App::PropertyString", "UpToRef", "Cut", "The face, body or vertex it goes up to: component|x,y,z"),
    ("App::PropertyBool", "Draft2", "Cut", "Direction 2: Draft on/off"),
    ("App::PropertyAngle", "DraftAngle2", "Cut", "Direction 2: Draft angle"),
    ("App::PropertyBool", "DraftOutward2", "Cut", "Direction 2: Draft outward"),
    ("App::PropertyString", "UpToRef2", "Cut", "Direction 2: the face, body or vertex it goes up to"),
    ("App::PropertyLength", "Offset2", "Cut", "Direction 2: Offset From Surface"),
    ("App::PropertyBool", "ReverseOffset2", "Cut", "Direction 2: Reverse offset"),
    ("App::PropertyString", "From", "Cut", "Where it starts: Sketch Plane, Surface/Face/Plane, Vertex or Offset"),
    ("App::PropertyFloat", "FromOffset", "Cut", "From Offset: how far from the sketch, along its normal"),
    ("App::PropertyString", "FromRef", "Cut", "The face, plane or vertex it starts from"),
)
BEHIND = "What this cut goes up to is not in front of its start. Pick something else or reverse the direction."
PAST = "A part of the outline goes past the face this cut goes up to. Pick another face or End Condition."
ALONG = "The face this cut goes up to runs along its direction. Pick another face."
ALONG_START = "The face this cut starts from runs along its direction. Pick another face."
GONE = "What this cut starts from or goes up to is missing. Edit the feature and pick something else."
FLAT = "A draft needs a flat start, parallel to the sketch. Pick another From, or switch the draft off."
CLOSES = "The draft closes the outline before the cut ends. Make the draft angle or the depth smaller."
FAILED = "The cut cannot be made with these settings."
_WHY = {}           # (document, feature) -> why it has no solid


class Unmade(Exception):
    """The cut cannot be made; the text says why."""


class _Curved(Exception):
    """An outline that _in_steps does not know: a spline or an ellipse, or a sharp corner at an arc."""


def _val(q):
    return float(getattr(q, "Value", q))


def is_new(feat):
    return int(getattr(feat, RULES, 0) or 0) >= NOW


def ready(feat):
    """The properties of a cut that is made or edited now."""
    for typ, name, group, tip in PROPS:
        if name not in feat.PropertiesList:
            feat.addProperty(typ, name, group, tip)
    feat.setPropertyStatus(RULES, "Hidden")
    setattr(feat, RULES, NOW)
    if list(feat.getEnumerationsOfProperty("EndCondition")) != list(ENDS):
        now = feat.EndCondition
        feat.EndCondition = list(ENDS)
        feat.EndCondition = now


def items(feat):
    """{"component|x,y,z": "Face" or "Vertex"} that the cut goes by, for asmitemface."""
    ends = [(feat.EndCondition, getattr(feat, "UpToRef", "")),
            (getattr(feat, "From", ""), getattr(feat, "FromRef", ""))]
    if feat.Direction2 and two(feat):
        ends.append((feat.End2, getattr(feat, "UpToRef2", "")))
    return {ref: "Vertex" if TAKES[end] == "Vertex" else "Face" for end, ref in ends if ref and end in TAKES}


def two(feat):
    """Its End Condition leaves room for a Direction 2."""
    return feat.EndCondition not in ("Mid Plane", BOTH)


def why(feat):
    return _WHY.get((feat.Document.Name, feat.Name), "")


def forget(doc):
    for key in [k for k in _WHY if doc is None or k[0] == getattr(doc, "Name", doc)]:
        del _WHY[key]


def tool(feat, asm, face, way):
    """The cut's solid, or None: why(feat) says it."""
    key = (feat.Document.Name, feat.Name)
    try:
        made = solid(feat, asm, face, way)
        _WHY.pop(key, None)
        return made
    except Unmade as reason:
        _WHY[key] = str(reason)
        return None


def solid(feat, asm, face, way):
    """The solid that face (the profile, in the assembly) cuts along way. feat: the feature or the page's values."""
    from . import asmfeature as af
    rim = [p for edge in face.Edges for p in edge.discretize(9)]
    if getattr(feat, "FlipSide", False):
        face = _outside(face, asm, way)
    here, back = way.dot(af._on_plane(face)), way * -1
    near, far, laid = _from(feat, asm, face, way, here)
    first, end = _Way(feat, asm, way, "", laid, far - near), feat.EndCondition
    made = first.solid(*_moved(face, rim, way * (near - here)))
    if end in ("Mid Plane", BOTH) or feat.Direction2:
        other = _Way(feat, asm, back, "2" if two(feat) else "", laid, far - near)
        more = other.solid(*_moved(face, rim, way * (far - here)))
        made = made.fuse(more) if more is not None else made
    return _checked(made)


def _moved(face, rim, by):
    if by.Length < 1e-12:
        return face, rim
    face = face.copy()
    face.translate(by)
    return face, [p + by for p in rim]


class _Way:
    """One direction of the cut. which: "" or "2", whose settings it has. laid: the outline on the face it starts from,
    when that is not flat and square to the direction, and gap: how much of the direction that face takes."""

    def __init__(self, feat, asm, way, which, laid, gap):
        from . import asmfeature as af
        self.feat, self.asm, self.way, self.laid, self.gap = feat, asm, way, laid, gap
        self.end = (feat.End2 if which else feat.EndCondition) or "Blind"
        self.depth = _val(feat.Depth2 if which else feat.Depth) / (2.0 if self.end == "Mid Plane" else 1.0)
        self.ref = getattr(feat, "UpToRef" + which, "")
        self.short = 0.0
        if self.end == "Offset From Surface":
            self.short = _val(getattr(feat, "Offset" + which)) * (-1 if getattr(feat, "ReverseOffset" + which) else 1)
        self.slope = _slope(feat, which) if not af.thin_on(feat) else 0.0       # SolidWorks: no draft on a thin cut
        if laid is not None and self.slope:
            raise Unmade(FLAT)

    def solid(self, face, rim):
        """The solid from face on, which lies where the start begins."""
        if self.end in ("Blind", "Mid Plane"):
            if self.laid is not None:
                return _turned_out(self.laid.extrude(self.way * self.depth))
            return drafted(face, self.way, self.depth, self.slope) if self.depth > 0 else None
        before = _turned_out(self.laid.extrude(self.way * -(self.gap + 1.0))) if self.laid is not None else None
        made = self._up_to(face, rim, before)
        if before is not None:
            made = made.cut(before)
            if not made.Solids:
                raise Unmade(BEHIND)
        return made

    def _up_to(self, face, rim, before):
        from . import asmfeature as af
        if self.end in ("Through All", BOTH):
            far = _through(self.feat, self.asm, face, self.way, self.slope)
        elif self.end == "Up To Next":
            return _to_next(self.asm, face, rim, self.way, self.slope, before)
        else:
            aim = _aim(self.asm, self.ref, TAKES[self.end])
            if TAKES[self.end] == "Face":
                return _to_face(face, rim, self.way, aim, self.slope, self.short, self.asm)
            if TAKES[self.end] == "Body":
                return _to_body(face, self.way, aim, self.slope)
            far = self.way.dot(aim - af._on_plane(face))
            if far < self.gap + 1e-6:
                raise Unmade(BEHIND)
        return drafted(face, self.way, far, self.slope)


def _turned_out(made):
    """(a solid swept against its face's own way is inside out)"""
    if made.Volume < 0:
        made = made.copy()
        made.reverse()
    return made


def _slope(feat, which):
    """How far a side of the outline moves out for each mm of depth (less than 0: in)."""
    if not getattr(feat, "Draft" + which, False):
        return 0.0
    return math.tan(math.radians(_val(getattr(feat, "DraftAngle" + which)))) * \
        (1 if getattr(feat, "DraftOutward" + which) else -1)


def _checked(made):
    if made is None or made.isNull() or not made.Solids or made.Volume < 1e-9 or not made.isValid():
        raise Unmade(FAILED)
    return made


# ------------------------------------------------------------------------------------------------ where it starts
def _from(feat, asm, face, way, here):
    """(where Direction 1 starts, counted along way; where Direction 2 does; the outline on the face, or None when that
    is flat and square to the direction: then both are the same)."""
    mode = getattr(feat, "From", "") or FROM[0]
    up = way if feat.Reversed else way * -1         # the sketch's normal
    if mode == "Offset":
        at = here + way.dot(up) * float(feat.FromOffset)
    elif mode == "Vertex":
        at = way.dot(_aim(asm, feat.FromRef, "Vertex"))
    elif mode == FROM[1]:
        target = _aim(asm, feat.FromRef, "Face")
        flat = target.Surface.TypeId == "Part::GeomPlane"
        if not flat or target.Surface.Axis.cross(way).Length > 1e-6:
            laid = _laid(face, _wide(target.Surface, face) if flat else target, up)
            box = _seen(laid, way)
            return box.ZMin, box.ZMax, laid
        at = way.dot(target.Surface.Position)
    else:
        at = here
    return at, at, None


class _At:
    """What contours asks of a sketch: where it is."""
    def __init__(self, place):
        self.place = place

    def getGlobalPlacement(self):
        return self.place


def _laid(face, target, up):
    """The outline laid onto target along the sketch's normal, as in a part."""
    place = App.Placement(face.Faces[0].CenterOfMass, App.Rotation(V(0, 0, 1), up))
    try:
        got = contours._onto(_At(place), face.transformed(place.inverse().toMatrix(), True), target)
    except RuntimeError as reason:
        raise Unmade(str(reason))
    return got.transformed(place.toMatrix(), True)


def _wide(plane, face):
    """A flat face counts as its whole plane."""
    middle, out, lean = face.Faces[0].CenterOfMass, plane.copy(), abs(plane.Axis.dot(face.Faces[0].normalAt(0, 0)))
    out.Position = plane.projectPoint(middle)
    if lean < 1e-6:
        raise Unmade(ALONG_START)
    size = 4.0 * ((out.Position - middle).Length + face.BoundBox.DiagonalLength) / lean
    return out.toShape(-size, size, -size, size)


# ------------------------------------------------------------------------------------------------ how far
def _to_next(asm, face, rim, way, slope, before):
    """Up To Next: to where the first piece of material ends that the whole outline runs into. A groove or a part that
    only a corner of the outline meets is gone through."""
    import Part
    from . import asmfeature as af
    big, start = 2.0 * af._span(asm) + 1.0, way.dot(af._on_plane(face))
    run, found = face.extrude(way * big), []
    if before is not None:
        run = run.cut(before)
    lines = [Part.makeLine(p, p + way * big) for p in rim[::len(rim) // 80 + 1]]
    for comp in af._links(asm):
        try:
            shape = af.global_shape(comp)
            pieces = run.common(shape).Solids if run.BoundBox.intersect(shape.BoundBox) else ()
        except Exception as err:
            App.Console.PrintLog("FreeCAD: asmcutends next: %s\n" % err)
            continue
        for piece in pieces:
            if piece.Volume > 1e-6:
                box = _seen(piece, way)
                whole = all(line.distToShape(piece)[0] < 1e-6 for line in lines)
                found.append((not whole, box.ZMin, box.ZMax, len(found), shape))
    if not found:
        return drafted(face, way, big, slope)
    _part, _near, end, _n, shape = min(found)
    made = drafted(face, way, end - start, slope)
    behind = _behind(made.common(shape), way, end)
    if not behind:
        return made
    less = made.cut(behind)
    return less if less.Solids and less.isValid() else made


def _behind(piece, way, end):
    """What is behind a piece of material that does not end flat and square to the direction: another part can be
    there."""
    from . import asmweld
    out = []
    for face in piece.Faces:
        normal = face.normalAt(*face.Surface.parameter(asmweld.on_face(face)))
        near = _seen(face, way).ZMin
        if normal.dot(way) < 1e-6 or end - near < 1e-6:
            continue
        column = _turned_out(face.extrude(way * (end - near + 1.0)))
        if column.isValid() and column.common(piece).Volume < 1e-6:
            out.append(column)
    return out


def _seen(shape, way):
    """Its box, with Z along way."""
    shape = shape.copy()
    shape.Placement = App.Placement(V(), App.Rotation(way, V(0, 0, 1))).multiply(shape.Placement)
    return shape.optimalBoundingBox(False)


def _narrows(face, slope):
    """Whether this draft makes the outline, or one inside it, smaller: only then it can close."""
    return slope < 0 or slope > 0 and any(len(one.Wires) > 1 for one in face.Faces)


def _through(feat, asm, face, way, draft):
    """Just past the components. With a draft that makes the outline or a hole in it smaller: past those in the Feature
    Scope that it runs into, so that it does not close in the air behind them."""
    from . import asmfeature as af
    big = 2.0 * af._span(asm) + 1.0
    if not _narrows(face, draft):
        return big
    scope = None if getattr(feat, "AutoSelect", True) else set(getattr(feat, "Scope", None) or [])
    start, run, far = way.dot(af._on_plane(face)), face.extrude(way * big).BoundBox, 0.0
    for comp in ac.components(asm):
        if scope is not None and comp.Name not in scope:
            continue
        try:
            shape = af.global_shape(comp)
        except Exception:
            continue
        if shape is not None and not shape.isNull() and (draft > 0 or run.intersect(shape.BoundBox)):
            far = max([far] + [way.dot(v.Point) - start for v in shape.Vertexes] +
                      [way.dot(V(shape.BoundBox.getPoint(i))) - start for i in range(8) if not shape.Vertexes])
    return far * 1.001 + 0.01 if far > 0 else big


def _aim(asm, ref, what):
    """The point ("Vertex"), the face or the body that ref names in the assembly as it is now."""
    import Part
    from . import asmfeature as af
    if not ref:
        raise Unmade(GONE)
    if ref.startswith(PLANE):
        plane = asm.Document.getObject(ref[len(PLANE):])
        if plane is None or what != "Face":
            raise Unmade(GONE)
        at = plane.getGlobalPlacement()
        return Part.Plane(at.Base, at.Rotation.multVec(V(0, 0, 1))).toShape(-1.0, 1.0, -1.0, 1.0)
    if what == "Face":
        got = next(iter(af._faces_at(asm, [ref])), None)
    else:
        got = af._end_target(asm, {"end": "Up To Vertex", "end_ref": ref, "end_target": ref})
    if got is not None and what == "Body":
        spot = Part.Vertex(got)
        comp = next(c for c in ac.components(asm) if c.Name == ref.partition("|")[0])
        got = min(((s.distToShape(spot)[0], i, s) for i, s in enumerate(af.global_shape(comp).Solids)), default=None)
        got = got[2] if got is not None and got[0] < 1e-5 else None
    if got is None:
        raise Unmade(GONE)
    return got


def _outside(face, asm, way):
    """The plane of the outline without the outline, larger than the assembly."""
    import Part
    from . import asmfeature as af
    middle = af._on_plane(face)
    size = 2.0 * af._span(asm) + face.BoundBox.DiagonalLength + 1.0
    for comp in ac.components(asm):
        box = af.global_shape(comp).BoundBox
        size = max(size, 2.0 * (box.Center - middle).Length + box.DiagonalLength)
    turn = App.Rotation(V(0, 0, 1), way)
    x, y = turn.multVec(V(size, 0, 0)), turn.multVec(V(0, size, 0))
    around = [middle + x + y, middle - x + y, middle - x - y, middle + x - y]
    return Part.Face(Part.makePolygon(around + around[:1])).cut(face)


# ------------------------------------------------------------------------------------------------ the draft
def drafted(face, way, length, slope):
    """The outlines swept length along way; a side moves out by slope for each mm (in, when less than 0)."""
    if abs(slope) < 1e-12:
        return face.extrude(way * length)
    out = None
    for one in face.Faces:
        outer = one.OuterWire
        made = _loft(outer, way, length, slope)
        for inner in one.Wires:
            if not inner.isSame(outer):
                made = made.cut(_loft(inner, way, length, -slope))
        out = made if out is None else out.fuse(made)
    return out


def _area(wire):
    import Part
    return Part.Face(wire).Area


def _moved_out(wire, by):
    """The outline with its sides moved out by that much (in: less than 0)."""
    area = _area(wire)
    for sign in (1, -1):            # (which way is out depends on how the outline runs)
        try:
            got = wire.makeOffset2D(by * sign, 2)
        except Exception:
            continue
        got = got.Wires[0] if len(got.Wires) == 1 else None
        if got is None or not got.isClosed() or len(got.Edges) != len(wire.Edges) or (_area(got) > area) != (by > 0):
            continue
        if abs(got.distToShape(wire)[0] - abs(by)) < 1e-4 * (1.0 + abs(by)):    # (one that turned inside out is nearer)
            return got
    raise Unmade(CLOSES if by < 0 else FAILED)


def _loft(wire, way, length, slope):
    import Part
    try:
        return _in_steps(wire, way, length, slope)
    except _Curved:
        pass
    far, middle = _moved_out(wire, slope * length), _moved_out(wire, slope * length / 2.0)
    want = length / 6.0 * (_area(wire) + 4.0 * _area(middle) + _area(far))
    far.translate(way * length)
    try:
        made = Part.makeLoft([wire, far], True, True)
    except Exception:
        raise Unmade(FAILED)
    if not made.isValid() or abs(abs(made.Volume) - want) > 1e-3 * want:      # a twisted one
        raise Unmade(FAILED)
    return made


class _Side:
    """A line or an arc of an outline, from a to b. out0, out1: which way it moves there, one long."""
    def __init__(self, a, b, out0, out1, centre=None, sweep=0.0):
        self.a, self.b, self.out0, self.out1, self.centre, self.sweep = a, b, out0, out1, centre, sweep

    def edge(self, way):
        import Part
        if self.centre is None:
            return Part.LineSegment(self.a, self.b).toShape()
        half = App.Rotation(way, math.degrees(self.sweep / 2.0)).multVec(self.a - self.centre)
        return Part.Arc(self.a, self.centre + half, self.b).toShape()


def _sides(wire, way, sign):
    """The lines and arcs of an outline in their order, moving out (sign 1) or in (-1)."""
    ends, last = [], None
    edges = wire.OrderedEdges
    for i, edge in enumerate(edges):
        a, b = edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)
        if last is None and len(edges) > 1:
            following = edges[1]
            last = b if min((b - following.valueAt(t)).Length for t in (following.FirstParameter,
                                                                        following.LastParameter)) > 1e-6 else a
        if last is not None and (a - last).Length > (b - last).Length:
            a, b = b, a
        ends.append((edge, a, b))
        last = b
    turned = V()
    spots = [p for edge, a, b in ends for p in (
        lambda q: q if (q[0] - a).Length <= (q[-1] - a).Length else q[::-1])(edge.discretize(17))[:-1]]
    for p, q in zip(spots, spots[1:] + spots[:1]):
        turned += (p - spots[0]).cross(q - spots[0])
    sign = sign if turned.dot(way) > 0 else -sign
    out = []
    for edge, a, b in ends:
        kind = edge.Curve.TypeId
        if kind in ("Part::GeomLine", "Part::GeomLineSegment"):
            n = (b - a).cross(way).normalize() * sign
            out.append(_Side(a, b, n, n))
        elif kind in ("Part::GeomCircle", "Part::GeomArcOfCircle"):
            centre, sweep = edge.Curve.Center, abs(edge.LastParameter - edge.FirstParameter)
            middle = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
            if (centre + App.Rotation(way, math.degrees(sweep / 2.0)).multVec(a - centre) - middle).Length > 1e-6:
                sweep = -sweep
            away = sign if sweep > 0 else -sign
            out.append(_Side(a, b, (a - centre).normalize() * away, (b - centre).normalize() * away, centre, sweep))
        else:
            raise _Curved()
    return out


def _in_steps(wire, way, length, slope):
    """An outline of lines and arcs with a draft. Its walls are planes and cones: a loft makes splines of them, which
    take no mate or sketch and cannot always be cut. Sides may vanish on the way, as the round corners of a rectangle
    do: it goes down to the depth where the next one is gone, and from there on without it."""
    import Part
    sign, rest, depth, made = (1 if slope > 0 else -1), abs(slope) * length, 0.0, None
    closes = Unmade(CLOSES if slope < 0 else FAILED)
    if len(wire.Edges) == 1 and wire.Edges[0].Curve.TypeId == "Part::GeomCircle":
        circle = wire.Edges[0].Curve
        if circle.Radius + slope * length < 1e-6:
            raise closes
        return Part.makeCone(circle.Radius, circle.Radius + slope * length, length, circle.Center, way)
    sides = _sides(wire, way, sign)
    while rest > 1e-9:
        if len(sides) < 2:
            raise closes
        moves = []                              # how each corner moves for 1 mm of the sides
        for one, two in zip(sides[-1:] + sides[:-1], sides):
            both = 1.0 + one.out1.dot(two.out0)
            if both > 2.0 - 1e-9:
                moves.append(two.out0)
            elif one.centre is not None or two.centre is not None:
                raise _Curved()                 # (such a corner runs along a curve)
            elif both < 1e-6:
                raise closes
            else:
                moves.append((one.out1 + two.out0) * (1.0 / both))
        moves = list(zip(moves, moves[1:] + moves[:1]))
        lives = []                              # how far the sides move until this one is gone
        for one, (m0, m1) in zip(sides, moves):
            if one.centre is None:
                shrinks = -(m1 - m0).dot((one.b - one.a).normalize())
                lives.append((one.b - one.a).Length / shrinks if shrinks > 1e-9 else 1e99)
            else:
                lives.append((one.a - one.centre).Length if one.out0.dot(one.a - one.centre) < 0 else 1e99)
        step = min(lives + [rest])
        gone = [life < step + 1e-7 for life in lives]

        def at(by, every=True):
            return [_Side(one.a + m0 * by, one.b + m1 * by, one.out0, one.out1, one.centre, one.sweep)
                    for one, (m0, m1), end in zip(sides, moves, gone) if every or not end]
        after, deep = at(step, False), way * (step / abs(slope))
        if len(after) < 2 or len(after) == 2 and all(one.centre is None for one in after):
            raise closes
        low, high = [Part.Wire([one.edge(way) for one in some]) for some in (sides, after)]
        if abs(high.distToShape(wire)[0] - depth - step) > 1e-4 * (1.0 + depth + step):
            raise closes                        # it runs into itself
        want = deep.Length / 6.0 * (_area(low) + 4.0 * _area(Part.Wire([one.edge(way) for one in at(step / 2.0)])) +
                                    _area(high))
        high.translate(deep)
        walls = [Part.Face(low), Part.Face(high)]
        for one, end, over in zip(sides, at(step), gone):
            a, b = end.a + deep, end.b + deep
            if one.centre is None:
                corners = [one.a, one.b, b] + ([] if over else [a])
                walls.append(Part.Face(Part.makePolygon(corners + corners[:1])))
            else:
                wall = Part.LineSegment(one.a, a).toShape().revolve(one.centre, way, math.degrees(one.sweep))
                walls.append(wall.Faces[0])
        shell = Part.Shell(walls)
        shell.sewShape()
        part = Part.Solid(shell)
        if part.Volume < 0:
            part.reverse()
        if not part.isValid() or abs(part.Volume - want) > 1e-5 * want:
            raise closes
        part.translate(way * (depth / abs(slope)))
        made = part if made is None else made.fuse(part)
        sides, depth, rest = after, depth + step, rest - step
    return made.removeSplitter()


# ------------------------------------------------------------------------------------------------ up to a face
def _to_face(face, rim, way, target, slope, short, asm):
    """The cut up to the surface of target, short of it by that much (measured square to the surface, as SolidWorks)."""
    from . import asmfeature as af
    start, surface = way.dot(af._on_plane(face)), target.Surface
    big = 4.0 * af._span(asm) + 4.0 * face.BoundBox.DiagonalLength + 1.0
    if surface.TypeId not in uptoends.ROUND + ("Part::GeomPlane",):
        end = target
        if abs(short) > 1e-9:
            end = _short_face(target, way, short)
        far = max(way.dot(V(end.BoundBox.getPoint(i))) for i in range(8)) - start
        if far < 1e-6:
            raise Unmade(BEHIND)
        return _split(face, way, far, slope, start,
                      lambda run, depth: uptoends._piece(run, [end], way, start, [depth]))
    turn = App.Placement(V(), App.Rotation(way, V(0, 0, 1)))
    seen = face.copy()
    seen.Placement = turn.multiply(seen.Placement)
    box, back = seen.optimalBoundingBox(False), turn.inverse()
    side = 1.0
    if surface.TypeId == "Part::GeomPlane":
        if abs(surface.Axis.dot(way)) < 1e-6:
            raise Unmade(ALONG)
    else:
        spots = [uptoends._onto(back.multVec(V(box.XMin + (box.XMax - box.XMin) * i / 4.0,
                                               box.YMin + (box.YMax - box.YMin) * k / 4.0, 0.0)), way, way, start)
                 for i in range(5) for k in range(5)]
        side = uptoends._side(surface, [target], spots, way, start)
    surface = _short_surface(surface, side, way, short)
    middle = sum(rim, V()) * (1.0 / len(rim))
    for p in rim:
        p = p + (middle - p) * 1e-3         # (one that only touches the surface counts)
        hits = [t for t, s in uptoends._hits(surface, p, way) if s == side or surface.TypeId == "Part::GeomPlane"]
        if not hits:
            raise Unmade(PAST)
        if max(hits) < 1e-6:
            raise Unmade(BEHIND)
    why = Unmade(PAST)
    for grow in (slope, slope * _corners(face)) if slope > 0 else (slope,):     # (corners get further out than sides)
        made = uptoends._sheet(surface, side, box, back, way, way, start, grow, 0.0)
        if made is None:
            continue
        beyond = made[0].extrude(way * (big + abs(made[1] - start)))
        try:
            return _split(face, way, made[1] - start, slope, start,
                          lambda run, depth: _before(run.cut(beyond), way, start, depth))
        except Unmade as reason:
            why = reason
    raise why


def _corners(face):
    """How far the sharpest corner of the outline moves for each mm that its sides move out."""
    most = 1.0
    for wire in (one.OuterWire for one in face.Faces):
        ends = [(e.valueAt(t), e.tangentAt(t) * sign) for e in wire.Edges
                for t, sign in ((e.FirstParameter, 1), (e.LastParameter, -1))]
        for corner in wire.Vertexes:
            ways = [way for point, way in ends if (point - corner.Point).Length < 1e-6]
            if len(ways) == 2:
                most = max(most, 1.0 / max(0.05, math.sin(ways[0].getAngle(ways[1]) / 2.0)))
    return most


def _to_body(face, way, body, slope):
    """The cut up to a body: what of it lies in front of the body."""
    from . import asmfeature as af
    start = way.dot(af._on_plane(face))
    far = _seen(body, way).ZMax - start
    if far < 1e-6:
        raise Unmade(BEHIND)
    return _split(face, way, far, slope, start, lambda run, depth: _before(run.cut(body), way, start, depth))


def _split(face, way, far, slope, start, piece):
    """The cut made too long, then split at its end. One that its draft closes on the way is made shorter: it may meet
    the face before that."""
    depth = far + max(0.01, 0.002 * far)
    for turn in range(9):
        try:
            run = drafted(face, way, depth, slope)
        except Unmade:
            if not _narrows(face, slope):
                raise
            depth *= 0.7
            continue
        made = piece(run, depth)
        if made is None:
            raise Unmade(CLOSES if turn else PAST)
        return made
    raise Unmade(CLOSES)


def _before(made, way, start, depth):
    """What begins at the sketch, or None: a part of it goes on to the end of the long cut."""
    kept = [p for p in made.Solids if min(way.dot(v.Point) for v in p.Vertexes) < start + 1e-5]
    if not kept:
        raise Unmade(BEHIND)
    if any(max(way.dot(v.Point) for v in p.Vertexes) > start + depth - 1e-6 for p in kept):
        return None
    out = kept[0]
    for more in kept[1:]:
        out = out.fuse(more)
    return out


def _short_surface(surface, side, way, short):
    """The surface moved square to itself by that much, to the side the cut comes from."""
    import Part
    if abs(short) < 1e-9:
        return surface
    out = surface.copy()
    if surface.TypeId == "Part::GeomPlane":
        axis = surface.Axis
        out.Position = surface.Position - axis * (math.copysign(1.0, axis.dot(way)) * short)
        return out
    grow = -side * short            # the near wall is met from outside: short of it is a larger one
    if surface.TypeId == "Part::GeomCone":
        turn = math.cos(surface.SemiAngle)
        cone = Part.Cone()
        cone.Center, cone.Axis, cone.SemiAngle = surface.Center, surface.Axis, surface.SemiAngle
        cone.Radius = surface.Radius + grow / turn
        return cone
    if surface.Radius + grow < 1e-6:
        raise Unmade(FAILED)
    out.Radius = surface.Radius + grow
    return out


def _short_face(face, way, short):
    u0, u1, v0, v1 = face.ParameterRange
    sign = -1.0 if face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0).dot(way) > 0 else 1.0
    try:
        got = face.makeOffsetShape(short * sign, 1e-4)
    except Exception:
        raise Unmade(FAILED)
    if not got.Faces:
        raise Unmade(FAILED)
    return got.Faces[0]


# ------------------------------------------------------------------------------------------------ the page
class Values:
    """What the page would set, for a try before OK changes anything."""
    def __init__(self, values):
        self.__dict__.update(values)


def trial(values, asm):
    """Why a cut with these values cannot be made, or ""."""
    from . import asmfeature as af
    feat = Values(values)
    sketch = feat.Profile
    face = af.thin_profile(feat, sketch) if af.thin_on(feat) else af.profile_face(sketch, list(feat.Contours or []))
    if face is None or face.isNull():
        return FAILED
    way = sketch.getGlobalPlacement().Rotation.multVec(V(0, 0, 1)) * (1 if feat.Reversed else -1)
    try:
        solid(feat, asm, face, way)
    except Unmade as reason:
        return str(reason)
    return ""


def item_at(asm, point, normal):
    """The same for a cut from an older file, which has only the point in the assembly; "" when nothing is there."""
    import Part
    from . import asmfeature as af, asmitemface
    spot, faces = Part.Vertex(point), normal.Length > 1e-9
    for comp in ac.components(asm):
        shape = af.global_shape(comp)
        for el in shape.Faces if faces else shape.Vertexes:
            if el.distToShape(spot)[0] < 1e-5 and (
                    not faces or el.normalAt(*el.Surface.parameter(point)).cross(normal).Length < 1e-5):
                return asmitemface._join(comp.Name, comp.Placement.inverse().multVec(point))
    return ""


def spot(asm, ref, what):
    """(point, normal) in the assembly of what ref names, as earlier versions keep it."""
    try:
        aim = _aim(asm, ref, what)
    except Unmade:
        return V(), V()
    if what != "Face":
        return (aim if what == "Vertex" else aim.CenterOfMass), V()
    u0, u1, v0, v1 = aim.ParameterRange
    return aim.CenterOfMass, aim.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)


def item(asm, obj, sub, what=None):
    """"component|x,y,z" for a face or vertex picked in the assembly, or "". what: "Face" also takes a plane of the
    assembly, "Vertex", or "Body" for any part of a component; None: whatever it is, on a component."""
    path = obj.getSubObjectList(sub) if sub else [obj]
    if what == "Face" and path and path[-1].TypeId in PLANES:
        return PLANE + path[-1].Name if path[-1].Document is asm.Document and \
            not any(c in path[:-1] for c in ac.components(asm)) else ""
    kind = sub.split(".")[-1].rstrip("0123456789") if sub else ""
    if what in ("Face", "Vertex") and kind != what:
        return ""
    from . import asmfeature as af, asmitemface, asmweld
    if what == "Body" and kind != "Face":
        comp = next((c for c in ac.components(asm) if c in path), None)
        near = obj.getSubObject(sub) if kind in ("Edge", "Vertex") else None
        faces = af.global_shape(comp).Faces if comp is not None else []
        faces = [f for f in faces if near is None or f.distToShape(near)[0] < 1e-6]
        if not faces:
            return ""
        return asmitemface._join(comp.Name, comp.Placement.inverse().multVec(asmweld.on_face(faces[0])))
    ref = ac.reference(asm, obj, sub)
    if not ref:
        return ""
    shape = obj.getSubObject(sub)
    p = shape.Point if shape.ShapeType == "Vertex" else asmweld.on_face(shape)
    return asmitemface._join(ref[0].Name, ref[0].Placement.inverse().multVec(p))
