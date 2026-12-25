# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Asymmetric fillet and its fillet profiles (Conic Rho, Conic Radius, Curvature
Continuous), which FreeCAD's Fillet (circular, one radius) does not have.

Each picked edge (a face: its edges) is rounded by a profile that runs from a point on one of
its faces to a point on the other, tangent to both:

- Circular: the arc (Asymmetric: the ellipse through the two distances, which is the circle
  stretched along each face).
- Conic Rho: the conic with that rho (0.5 a parabola, less flatter, more fuller).
- Conic Radius: the conic whose radius of curvature at its middle is the given radius.
- Curvature Continuous: a curve whose curvature is zero where it meets the faces, so the blend
  has no curvature jump (smoother than an arc).

Symmetric: the profile meets each face at R / tan(half the angle between the faces), where a
circular fillet of radius R would. Asymmetric: at Distance 1 on the edge's first face and
Distance 2 on the other (Reverse swaps them).

The profile is swept along the edge and the piece between it and the edge is cut away (or
added, on an inside edge). Straight edges between flat faces only; corners where two of these
meet are mitred, not blended.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import math

import FreeCAD as App
from . import arcfillet, keepover, roundprofile
from .facemerge import tidy

TYPE = "PartDesign::FeaturePython"
PROFILES = ("Circular", "Conic Rho", "Conic Radius", "Curvature Continuous")
OVERFLOWS = ("Default", "Keep edge", "Keep surface")


def is_conic_fillet(obj):
    try:
        return obj.TypeId == TYPE and isinstance(obj.Proxy, ConicFilletFeature)
    except Exception:
        return False


def _curve(p0, corner, p2, profile, rho=0.5, conic_radius=None, theta=math.pi / 2):
    import Part
    if profile == "Line":           # a chamfer's flat
        return Part.LineSegment(p0, p2)
    if profile == "Arc":            # a true round: its face is a cylinder, or a torus round a corner
        return _arc(p0, corner, p2, (corner - p0).Length * math.tan(theta / 2.0))
    if profile == "Curvature Continuous":
        c = Part.BezierCurve()
        c.setPoles([p0, p0 + (corner - p0) * 0.5, corner, corner + (p2 - corner) * 0.5, p2])
        return c
    c = Part.BezierCurve()
    c.setPoles([p0, corner, p2])
    if profile == "Conic Rho":
        if not 0.0 < rho < 1.0:
            raise RuntimeError("Rho must be between 0 and 1.")
        w = rho / (1.0 - rho)
    elif profile == "Conic Radius":
        if not conic_radius or conic_radius <= 0:
            raise RuntimeError("The conic radius must be more than zero.")
        w = _weight_for_radius(c, conic_radius)
    else:
        w = math.sin(theta / 2.0)       # the circle (stretched: the ellipse)
    c.setWeight(2, w)
    return c


def _weight_for_radius(c, radius):
    """The middle weight that gives the conic radius of curvature `radius` at its middle."""
    def r_at(w):
        c.setWeight(2, w)
        k = c.curvature(0.5)
        return 1.0 / k if k > 1e-12 else 1e12
    lo, hi = 1e-3, 1e3      # a bigger weight pulls the curve to the corner: a smaller radius
    if not (r_at(hi) <= radius <= r_at(lo)):
        raise RuntimeError("No conic fits this conic radius between these distances.")
    for _i in range(80):
        mid = math.sqrt(lo * hi)
        if r_at(mid) > radius:
            lo = mid
        else:
            hi = mid
    return math.sqrt(lo * hi)


def _side(face, edge_point, t, n):
    """The unit direction from the edge into the face, square to the edge."""
    d = n.cross(t)
    d.normalize()
    probe = edge_point + d * 1e-3
    if face.distToShape(_vertex(probe))[0] > 1e-6:
        d = d * -1
    return d


def _vertex(p):
    import Part
    return Part.Vertex(p)


def _direction_at(edge, vertex):
    """The unit direction of the edge leaving the vertex."""
    # by parameter, not Vertexes[0]: a reversed edge lists its vertices the other way round
    first = (edge.valueAt(edge.FirstParameter) - vertex.Point).Length < \
        (edge.valueAt(edge.LastParameter) - vertex.Point).Length
    u = edge.FirstParameter if first else edge.LastParameter
    t = edge.Curve.tangent(u)[0]
    if not first:
        t = t * -1
    t.normalize()
    return t


def _sharp(shape, edge):
    import Part
    faces = shape.ancestorsOfType(edge, Part.Face)
    if len(faces) != 2:
        return False
    try:
        m = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
        n1 = faces[0].normalAt(*faces[0].Surface.parameter(m))
        n2 = faces[1].normalAt(*faces[1].Surface.parameter(m))
        return n1.getAngle(n2) > 1e-3
    except Exception:
        return True


def supported(shape, edges, adjacent=None, *, perpendicular=False):
    """True when every edge is straight and between two flat faces: what piece() can make. A
    chamfer on a round edge (a hole's rim) goes to FreeCAD's own Chamfer instead."""
    import Part
    if not edges:
        return False
    planes = {}
    for e in edges:
        if e.Degenerated or e.Curve.__class__.__name__ not in ("Line", "LineSegment"):
            return False
        faces = adjacent(e) if adjacent else shape.ancestorsOfType(e, Part.Face)
        if len(faces) != 2:
            return False
        for face in faces:
            if id(face) not in planes:
                if face.Surface.__class__.__name__ != "Plane":
                    return False
                if adjacent:
                    planes[id(face)] = face
        if perpendicular and abs(faces[0].normalAt(0, 0).dot(faces[1].normalAt(0, 0))) > 1e-8:
            return False
    return True


def _tangent_neighbours(shape, edges):
    """Index only unpicked edges by endpoint, in the shape's traversal order.

    A location-sensitive hash narrows each lookup. Confirm identity with
    isSame so shared coordinates and hash collisions never join two solids.
    Keep the index local to one pick, since the base can change on Undo.
    """
    picked = {}
    for e in edges:
        picked.setdefault(e.hashCode(), []).append(e)
    if len(edges) <= 8 and hasattr(shape, "ancestorsOfType"):
        # A few endpoints are cheaper to query directly than to unpack
        # the whole part into Python. The same edge may occur on two faces.
        import Part
        def local(vertex):
            seen = []
            for g in shape.ancestorsOfType(vertex, Part.Edge):
                if any(g.isSame(e) for e in picked.get(g.hashCode(), ())):
                    continue
                if not any(g.isSame(prev) for prev in seen):
                    seen.append(g)
                    yield g
        return local
    incident = {}
    for g in shape.Edges:
        if any(g.isSame(e) for e in picked.get(g.hashCode(), ())):
            continue
        for v in g.Vertexes:
            incident.setdefault(v.hashCode(), []).append((v, g))

    def neighbours(vertex):
        for candidate, edge in incident.get(vertex.hashCode(), ()):
            if candidate.isSame(vertex):
                yield edge
    return neighbours


def tangent_continued(shape, edges):
    """Does a picked edge run tangentially into an unpicked sharp edge?"""
    if not edges:
        return False
    neighbours = _tangent_neighbours(shape, edges)
    for e in edges:
        for v in e.Vertexes:
            d = _direction_at(e, v)
            for g in neighbours(v):
                try:
                    if _direction_at(g, v).getAngle(d * -1) < 1e-3 and _sharp(shape, g):
                        return True
                except Exception as _fw_err:
                    _fw_log("conicfillet.py:166", _fw_err)
                    continue
    return False


def face_width(face, edge, p_start, t, length, side):
    """How far the face reaches from the edge, square to it (to its nearest other edge)."""
    import Part
    best = beside = None
    reach = face.BoundBox.DiagonalLength * 2.0 + 1.0
    others = [(g, g.BoundBox) for g in face.Edges if not g.isSame(edge)]
    for _g, box in others:
        box.enlarge(1e-3)
    # a line square to the edge from points along it (not its ends, where the face's side edges
    # start at width 0) to the first other edge it meets
    for k in (0.02, 0.25, 0.5, 0.75, 0.98):
        p = p_start + t * (length * k)
        try:
            ray = Part.LineSegment(p, p + side * reach).toShape()
        except Exception:
            continue
        path = ray.BoundBox
        for g, box in others:
            if not box.intersect(path):     # measuring it takes 2 ms, and a face can have a hundred edges
                continue
            try:
                d, pairs, _info = ray.distToShape(g)
            except Exception:
                continue
            if d > 1e-6:
                continue
            # a slanted end of the face narrows it only near the corner
            joined = any(v.isSame(o) for v in g.Vertexes for o in edge.Vertexes)
            for q, _q2 in pairs:
                w = (q - p).dot(side)
                if w <= 1e-6:
                    continue
                if joined:
                    beside = max(w, beside or w)
                elif best is None or w < best:
                    best = w
    return best if best is not None else beside


def ends_straight(face, edge, p_start, t, length, side, width):
    """True when the face stops at this width all along the edge: at an outer edge beside it, not at a hole, a step or a
    slanted side in one place."""
    beside = []
    for g in face.OuterWire.Edges:
        if g.isSame(edge) or g.Curve.__class__.__name__ not in ("Line", "LineSegment"):
            continue
        ends = [v.Point - p_start for v in g.Vertexes]
        if all(abs(q.dot(side) - width) < 1e-5 for q in ends):
            beside.append(sorted(q.dot(t) for q in ends))
    if not beside:
        return False
    corners = [v.Point - p_start for g in face.OuterWire.Edges if not g.isSame(edge)
               and any(v.isSame(o) for v in g.Vertexes for o in edge.Vertexes) for v in g.Vertexes]
    low = max([0.0] + [q.dot(t) for q in corners if q.dot(t) < length / 2.0])       # a slanted end of the face
    high = min([length] + [q.dot(t) for q in corners if q.dot(t) > length / 2.0])
    at = low + 1e-5
    for a, b in sorted(beside):
        if a > at + 1e-5:
            return False
        at = max(at, b)
    return at >= high - 1e-5


def held_all_along(edge, faces, radius):
    """True when every face too narrow for this round is as narrow all along the edge."""
    p_start = edge.Vertexes[0].Point
    t = edge.Vertexes[-1].Point - p_start
    length = t.Length
    t.normalize()
    sides = [_side(f, p_start + t * (length / 2.0), t, f.normalAt(0, 0)) for f in faces]
    full = radius / math.tan(sides[0].getAngle(sides[1]) / 2.0)
    for f, side in zip(faces, sides):
        w = face_width(f, edge, p_start, t, length, side)
        if w is not None and w < full - 1e-6 and not ends_straight(f, edge, p_start, t, length, side, w):
            return False
    return True


def _gaps(edge, faces, radius, width=None):
    """For both faces beside a straight edge: what is missing of the face in the strip along the edge that the round takes
    (or in one of this width).
    [(matrix to x along the edge and y into the face, length of the edge, width of the strip, [missing faces])]"""
    import Part
    p_start = edge.Vertexes[0].Point
    t = edge.Vertexes[-1].Point - p_start
    length = t.Length
    t.normalize()
    sides = [_side(f, p_start + t * (length / 2.0), t, f.normalAt(0, 0)) for f in faces]
    full = width or radius / math.tan(sides[0].getAngle(sides[1]) / 2.0)
    out = []
    for f, side in zip(faces, sides):
        far = p_start + side * full
        strip = Part.Face(Part.makePolygon([p_start, p_start + t * length, far + t * length, far, p_start]))
        along = App.Placement(p_start, App.Rotation(t, side, App.Vector(), "XYZ")).inverse()
        out.append((along.toMatrix(), length, full, [g for g in strip.cut(f).Faces if g.Area > 1e-6]))
    return out


def widest(edge, faces, radius):
    """[how far each face reaches from the edge where it is widest, at most as far as the round goes] when a pocket, a slot or
    a boss leaves this round less room than that in places. None: there is room everywhere, or the face itself ends there."""
    import Part
    out, less = [], False
    for along, length, full, gaps in _gaps(edge, faces, radius):
        flat = [(g, g.BoundBox) for g in (g.transformed(along) for g in gaps)]
        ends = [Part.Vertex(x, 0, 0) for x in (0.0, length)]
        stops = sorted([0.0, length] + [v.X for g, _b in flat for v in g.Vertexes] + [x for _g, b in flat for x in (b.XMin, b.XMax)])

        def reach(x):
            line = Part.makeLine((x, -1e-3, 0), (x, full, 0))
            cuts = [line.common(g) for g, b in flat if b.XMin < x < b.XMax]
            return min([c.BoundBox.YMin for c in cuts if c.Edges] + [full])
        spans = [[reach(a + (b - a) * k) for k in (0.01, 0.5, 0.99)] for a, b in zip(stops, stops[1:]) if b - a > 1e-3]
        most = max(spans, key=lambda s: s[1])
        if most[1] < full - 1e-3 and max(most) - min(most) > 1e-3:
            return None         # a slanted end: Keep surface follows it
        # a face that ends slanted at the end of the edge has nothing in the way there
        less = less or any(b.YMin < most[1] - 1e-3 and not any(g.distToShape(end)[0] < 1e-6 for end in ends) for g, b in flat)
        out.append(most[1])
    return out if less else None


def stands_on(solid, edge, radius, width=None):
    """[(where a boss stands on a face beside the edge, in the way of this round, the way down into the part)]"""
    import Part
    faces = solid.ancestorsOfType(edge, Part.Face)
    out = []
    for f, (_along, _length, _full, gaps) in zip(faces, _gaps(edge, faces, radius, width)):
        down = f.normalAt(0, 0) * -1
        out += [(g, down) for g in gaps if solid.isInside(keepover._inside(g) + down * 1e-3, 1e-7, False)]
    return out


def reach_down(solid, rounded, bosses):
    """rounded, with the bosses of stands_on() going on down to the round."""
    lost = solid.cut(rounded)
    far = lost.BoundBox.DiagonalLength + 1.0
    more = [part for g, down in bosses for part in g.extrude(down * far).common(lost).Solids if part.common(g).Area > 1e-9]
    return tidy(rounded.fuse(more)) if more else rounded


def shares_face(solid, edge, faces, edges):
    """True when another of the picked edges runs along the far side of one of edge's two faces, both on the outside: then the
    edge that the round would end at is rounded itself (not measured in SOLIDWORKS, so Default keeps what it did)."""
    from . import filletrescue
    ends = [v.hashCode() for v in edge.Vertexes]
    for g in edges:
        if g.isSame(edge) or any(v.hashCode() in ends for v in g.Vertexes):
            continue
        if any(g.isSame(e) for f in faces for e in f.Edges):
            return filletrescue.convex(solid, edge) is not False
    return False


def overflows(solid, edge, faces, d_first, d_second, symmetric_radius=None):
    """True when the fillet would run past an edge of one of its two faces."""
    import math as _m
    p_start = edge.Vertexes[0].Point
    t = edge.Vertexes[-1].Point - p_start
    length = t.Length
    t.normalize()
    sides = [_side(f, p_start + t * (length / 2.0), t, f.normalAt(0, 0)) for f in faces]
    theta = sides[0].getAngle(sides[1])
    if symmetric_radius is not None and 1e-6 < theta < _m.pi - 1e-6:
        d_first = d_second = symmetric_radius / _m.tan(theta / 2.0)
    for f, side, d in zip(faces, sides, (d_first, d_second)):
        w = face_width(f, edge, p_start, t, length, side)
        if w is not None and d > w + 1e-6:
            return True
    return False


def _held(theta, radius, w_a, w_b):
    """Keep edge, for a round of one radius: how far it reaches on each face. The radius stays: it is
    tangent to the wider face and ends on the narrow face's other edge (both too narrow: on both edges).
    w_a, w_b: the faces' widths (None: no other edge)."""
    full = radius / math.tan(theta / 2.0)
    w_a, w_b = (full if w is None else min(w, full) for w in (w_a, w_b))

    def touch(w):
        high = w * math.sin(theta)
        return w * math.cos(theta) + math.sqrt(max(0.0, high * (2.0 * radius - high)))
    if touch(w_a) <= w_b + 1e-9:
        return w_a, touch(w_a)
    if touch(w_b) <= w_a + 1e-9:
        return touch(w_b), w_b
    return w_a, w_b


def _arc(p0, corner, p2, radius):
    """The round of this radius through both points, bent towards the corner."""
    import Part
    middle, chord = (p0 + p2) * 0.5, p2 - p0
    out = corner - middle
    out -= chord * (out.dot(chord) / chord.dot(chord))
    out.normalize()
    return Part.Arc(p0, middle + out * (radius - math.sqrt(max(0.0, radius ** 2 - chord.dot(chord) / 4.0))), p2)


class ProfileLost(RuntimeError):
    """The end planes trimmed the entire round off the swept tool."""


def _clip(prism, solid, faces, edge):
    """Keep surface: the piece stops at the planes of the faces next to its two (the fillet is
    trimmed by the surface it would run over)."""
    import Part
    mid = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
    for f in solid.Faces:
        if any(f.isSame(x) for x in faces) or f.Surface.__class__.__name__ != "Plane":
            continue
        try:
            if f.distToShape(prism)[0] > 1e-6:
                continue
            n = f.normalAt(0, 0)
            c = f.CenterOfMass
            if abs((mid - c).dot(n)) < 1e-6:
                continue
            size = prism.BoundBox.DiagonalLength * 2.0 + 1.0
            if (mid - c).dot(n) < 0:
                n = n * -1
            half = Part.makePlane(4 * size, 4 * size, App.Vector(0, 0, 0), n)
            half.translate(c - half.CenterOfMass)
            prism = prism.common(half.extrude(n * size))
        except Exception:
            continue
    return prism


def _crossed(one, other, shared, beside, up):
    """shared, what two pieces have in common past a corner. OpenCascade often finds nothing there although two profiles do cross;
    the other order or a little tolerance finds it. beside: right at the corner on the face between the edges, up: square to it."""
    def holds(shape, point):
        return any(s.isInside(point, 1e-7, False) for s in shape.Solids)
    for point in (beside + up, beside - up):
        if not holds(one, point) or not holds(other, point):
            continue
        for way in (lambda: shared, lambda: other.common(one), lambda: one.common([other], 1e-6),
                    lambda: one.common([other], 1e-5), lambda: one.common([other], 1e-4)):
            found = way()
            if found.isValid() and holds(found, point):
                return found
        raise RuntimeError("The fillet could not be made at these sizes: try smaller ones.")
    return shared


def corner_pieces(solid, edges, cuts, longer):
    """[(piece, cut away or added)] for the edges that meet round an inner corner of the face between them. Each
    edge's own piece ends at the other one's wall there; past it goes what the two have in common.
    longer(k, past): edge k's piece, run on past both ends."""
    import Part
    past = solid.BoundBox.DiagonalLength
    out, runs = [], {}
    for i, e in enumerate(edges):
        for j in range(i + 1, len(edges)):
            if cuts[i] != cuts[j]:
                continue
            for v in e.Vertexes:
                if not any(v.isSame(w) for w in edges[j].Vertexes):
                    continue
                face = next((f for f in solid.ancestorsOfType(e, Part.Face)
                             if any(g.isSame(edges[j]) for g in f.Edges)), None)
                kinds = {x.Curve.TypeId for x in (e, edges[j])}
                if face is None or not kinds <= {"Part::GeomLine", "Part::GeomCircle"} or \
                        not isinstance(face.Surface, Part.Plane):
                    continue
                middle = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
                if e.Curve.TypeId == "Part::GeomLine":
                    into = _side(face, middle, _direction_at(e, v), face.normalAt(0, 0))
                else:
                    into = roundprofile.side_at(face, e, v.Point)
                if into.dot(_direction_at(edges[j], v)) > -1e-6:
                    continue
                for k in (i, j):
                    if k not in runs:
                        runs[k] = longer(k, past)
                shared = runs[i].common(runs[j])
                if keepover.active():
                    g = edges[j]
                    other = _side(face, g.valueAt(sum(g.ParameterRange) / 2.0), _direction_at(g, v), face.normalAt(0, 0)) \
                        if g.Curve.TypeId == "Part::GeomLine" else roundprofile.side_at(face, g, v.Point)
                    shared = _crossed(runs[i], runs[j], shared, v.Point + (into + other) * 0.01, face.normalAt(0, 0) * 0.01)
                if "Part::GeomCircle" in kinds:         # a ring can meet the other piece once more elsewhere
                    shared = Part.makeCompound([s for s in shared.Solids if s.distToShape(v)[0] < 1e-6])
                if shared.Solids:
                    out.append((shared, cuts[i]))
    return out


def slanted_ends(solid, edge, faces, start, t, reach):
    """[(how far the piece has to go past the end, the half space that ends it there)] for the edge's
    ends on a flat face that is not square to the edge; (0, None) for the others: the piece ends square there.
    reach: from the edge to the piece's corners on the two faces."""
    import Part
    out = []
    for p in (start, start + t):
        vertex = next(v for v in edge.Vertexes if (v.Point - p).Length < 1e-6)
        others = [f for f in solid.ancestorsOfType(vertex, Part.Face) if not any(f.isSame(x) for x in faces)]
        n = others[0].normalAt(0, 0) if len(others) == 1 and isinstance(others[0].Surface, Part.Plane) else None
        along = n.dot(t) / t.Length if n is not None else 1.0
        if abs(along) > 1.0 - 1e-9 or abs(along) < 0.02:
            out.append((0.0, None))
            continue
        # where the piece's corners meet the end face's plane, from the end: > 0 past it, < 0 back over the edge
        away = 1.0 if p is not start else -1.0
        steps = [-n.dot(q) / along * away for q in reach]
        if min(steps) < -t.Length or max(steps) > 1e-9 and not _runs_on(
                solid, others[0], start + t * 0.5, p, reach, [t * (away * step / t.Length) for step in steps]):
            _say_square(p)
            out.append((0.0, None))
            continue
        if n.dot(start + t * 0.5 - p) < 0:
            n = n * -1
        size = solid.BoundBox.DiagonalLength * 2.0 + 1.0
        half = Part.makePlane(2 * size, 2 * size, App.Vector(0, 0, 0), n)
        half.translate(p - half.CenterOfMass)
        out.append((max(0.0, *steps), half.extrude(n * size)))
    return out


def _runs_on(solid, end, middle, p, reach, on):
    """True when a piece may run on past the edge's end p, by the vectors on at its two corners, to the plane of
    the face there. The part past the end must touch nothing but the edge's own faces and that one: cut away, no
    material may lie behind its sides (the floor below a low wall), and filled in, no air. Only where the wall
    turns the other way does it end beside that face, in the open."""
    import Part
    try:
        cut = solid.isInside(middle + (reach[0] + reach[1]) * 0.05, 1e-7, True)
        ends = [q + step for q, step in zip(reach, on)]
        side = reach[0] + reach[1] + ends[0] + ends[1]
        # into the piece: back along the edge from its end, else to its other side
        for a, b, inward in ((*ends, middle - p), (reach[0], ends[0], side), (reach[1], ends[1], side)):
            n = a.cross(b)
            if n.Length < 1e-6 or a is not ends[0] and (b - a).dot(p - middle) < 0:
                continue                    # flat, or cut back at this corner: nothing of the piece is there
            face = Part.Face(Part.makePolygon([p, p + a, p + b, p]))
            if a is ends[0] and face.common(end).Area < face.Area * 1e-6:
                continue
            face.translate(n * ((1e-5 if n.dot(inward) < 0 else -1e-5) / n.Length))     # just outside the piece
            behind, least = face.common(solid).Area / face.Area, 1e-3 + 1e-4 * face.Length / face.Area
            if behind < least or behind > 1.0 - least:      # all on one side: OpenCascade can name the wrong one
                behind = float(solid.isInside(face.CenterOfMass, 1e-7, False))
            if (behind if cut else 1.0 - behind) > least:
                return False
        return True
    except Exception as err:
        _fw_log("conicfillet.py:runs on", err)
        return False


def _behind_the_wall(solid, whole, half, ended, corner):
    """ended (whole, a piece that is cut away, up to the plane of the wall at its end) and what whole takes of the part right behind
    that plane, where the wall is shorter than the piece is wide. Another part of the solid there, past a gap, stays. So does what
    starts right at the corner, the end of the edge: in a pocket the part goes on behind the plane of the next wall."""
    import Part
    behind = whole.cut(half).common(solid).Solids
    own = [x for x in behind if any(f.common(ended).Area > 1e-9 for f in x.Faces) and
           x.distToShape(Part.Vertex(corner))[0] > 1e-6]
    return ended if not own else whole if len(own) == len(behind) else ended.fuse(own)


def _say_square(p, _said=set()):
    text = "A fillet or chamfer ends square at (%.2f, %.2f, %.2f): it does not fit on the next wall there.\n" % tuple(p)
    if text not in _said:                   # once, not at every rebuild and preview
        _said.add(text)
        App.Console.PrintWarning(text)


def _sweep_conic(curve):
    """Keep an exact conic, with a smoother parameter for OCC integration.

    A single weighted quadratic can put almost the entire turn at its
    endpoints. FreeCAD 26.3 then reports the wrong mass for its extrusion.
    Change t to L/(L+R) in the rational quadratic. L and R have positive
    Bernstein coefficients in reverse order, so t still runs from 0 to 1.
    For w = cosh(h), this replaces the denominator with the m-th power
    of a quadratic with weight cosh(h/m). Use cos for elliptic sections.
    The edge, tangents and number of faces are unchanged.
    """
    import Part
    w = curve.getWeights()[1]
    if w == 1.:
        return curve.toBSpline()
    m = 3 if w <= 10. else 4 if w <= 100. else 6
    h = math.acosh(w) if w > 1. else math.acos(w)
    f = math.sinh if w > 1. else math.sin
    # Include binomial coefficients here so products are convolutions.
    left = [math.comb(m, i) * f(h * i / m) / f(h) for i in range(m + 1)]
    right = left[::-1]

    def product(a, b, k):
        return sum(a[i] * b[k-i] for i in range(max(0, k-m), min(m, k) + 1))

    a, corner, b = curve.getPoles()
    poles, weights = [a], [1.]
    degree = 2 * m
    for k in range(1, degree):
        u = product(right, right, k)
        v = product(left, left, k)
        total = u + 2 * w * product(left, right, k) + v
        weights.append(total / math.comb(degree, k))
        poles.append(corner + (a - corner) * (u / total) + (b - corner) * (v / total))
    poles.append(b)
    weights.append(1.)
    result = Part.BSplineCurve()
    result.buildFromPolesMultsKnots(poles, [degree+1, degree+1], [0., 1.], False, degree, weights)
    return result


def piece(solid, edge, faces, d_first, d_second, profile, rho, conic_radius, symmetric_radius=None,
          chamfer_angle=0.0, overflow="Default", past=0.0, shared=False):
    """(the solid between the profile and the edge, True if it is cut away / False if added). past: run on
    this far past both ends. shared: see shares_face()."""
    import Part
    if edge.Curve.__class__.__name__ not in ("Line", "LineSegment") or \
            any(f.Surface.__class__.__name__ != "Plane" for f in faces):
        if chamfer_angle:
            raise RuntimeError(roundprofile.KINDS)
        return roundprofile.piece(solid, edge, faces, d_first, d_second, profile, rho, conic_radius, symmetric_radius,
                                  overflow, past)
    p_start = edge.Vertexes[0].Point
    p_end = edge.Vertexes[-1].Point
    t = p_end - p_start
    length = t.Length
    t.normalize()
    n_a = faces[0].normalAt(0, 0)
    n_b = faces[1].normalAt(0, 0)
    middle = p_start + t * (length / 2.0)      # not an end: a sharp corner there has the face on neither side
    a = _side(faces[0], middle, t, n_a)
    b = _side(faces[1], middle, t, n_b)
    theta = a.getAngle(b)                  # the angle between the faces at the edge
    if theta < math.radians(1) or theta > math.radians(179):
        raise RuntimeError("An edge between (almost) flat faces cannot be filleted.")
    if symmetric_radius is not None:
        d_first = d_second = symmetric_radius / math.tan(theta / 2.0)
    # inside edge: the corner's wedge is empty and the fillet fills it
    inside = a + b
    inside.normalize()
    round_ = profile == "Circular" and symmetric_radius is not None
    held = False
    if overflow == "Keep edge" or overflow == "Default" and round_ and not shared and held_all_along(edge, faces, symmetric_radius):
        w_a = face_width(faces[0], edge, p_start, t, length, a)
        w_b = face_width(faces[1], edge, p_start, t, length, b)
        held = round_
    if profile == "Arc":
        room = widest(edge, faces, symmetric_radius)
        if room:
            held, (w_a, w_b) = True, room
    if held:
        d_first, d_second = _held(theta, symmetric_radius, w_a, w_b)
        held = min(d_first, d_second) < symmetric_radius / math.tan(theta / 2.0) - 1e-6
    elif overflow == "Keep edge":
        # the fillet ends at the face's other edge: its section is squeezed, the edge stays
        if w_a is not None:
            d_first = min(d_first, w_a)
        if w_b is not None:
            d_second = min(d_second, w_b)
    if chamfer_angle:
        # Angle Distance: the flat leaves the first face at the angle; where it meets the other
        alpha = math.radians(chamfer_angle)
        if alpha + theta >= math.pi - 1e-6:
            raise RuntimeError("The chamfer angle does not meet the other face.")
        d_second = d_first * math.sin(alpha) / math.sin(math.pi - alpha - theta)
    p0 = p_start + a * d_first
    p2 = p_start + b * d_second
    c = _arc(p0, p_start, p2, symmetric_radius) if held else _curve(p0, p_start, p2, profile, rho, conic_radius, theta)
    if isinstance(c, Part.BezierCurve):
        # The 26.3 interference check can abort on an extruded Bezier
        # surface. Use a B-spline and balance the single-edge conics.
        c = _sweep_conic(c) if profile in ("Conic Rho", "Conic Radius") else c.toBSpline()
    wire = Part.Wire(Part.__sortEdges__([Part.LineSegment(p0, p_start).toShape(),
                                         Part.LineSegment(p_start, p2).toShape(), c.toShape()]))
    (before, first), (after, last) = [(past, None)] * 2 if past else slanted_ends(
        solid, edge, faces, p_start, t * length, (a * d_first, b * d_second))
    if before:
        wire.translate(t * -before)
    prism = Part.Face(wire).extrude(t * (length + before + after))
    probe = middle + inside * (min(d_first, d_second) * 0.05)
    convex = solid.isInside(probe, 1e-7, True)
    for half, more, corner in ((first, before, p_start), (last, after, p_end)):
        if half is not None:
            whole, prism = prism, prism.common(half)
            if convex and not more:
                prism = _behind_the_wall(solid, whole, half, prism, corner)
    if overflow == "Keep surface":
        prism = _clip(prism, solid, faces, edge)
        # The clipping planes can remove the entire arc and leave a flat
        # wedge. Adding that wedge plugs a notch, cutting it can erase a tip.
        if profile != "Line" and not any(
                not isinstance(f.Surface, Part.Plane) for f in prism.Faces):
            raise ProfileLost("The fillet does not fit. Try a smaller radius.")
    return prism, convex


def _rim_wires(solid, edges, perpendicular=False):
    """Entire polygonal wires, including all the loops of a picked plate face."""
    import Part
    if len(edges) < 3 or len(solid.Solids) != 1:
        return []
    # Match topological edges, never rounded coordinates or nearby endpoints.
    left = {e.hashCode(): e for e in edges}
    if len(left) != len(edges):
        return []
    seen_vertices = set()
    wires = []
    while left:
        key, seed = next(iter(left.items()))
        # A face can have many holes. Consume all of its complete wires
        # together so the face is traversed only once for the entire group.
        for face in solid.ancestorsOfType(seed, Part.Face):
            for wire in face.Wires:
                if not 3 <= wire.countElement("Edge") <= len(left) or not wire.isClosed():
                    continue
                rim = wire.Edges
                keys = [e.hashCode() for e in rim]
                if not all(k in left and e.isSame(left[k]) for k, e in zip(keys, rim)):
                    continue
                if len(set(keys)) != len(keys):
                    return []
                if len(rim) != len(edges):
                    # No branching through a common corner between loops.
                    vertices = {v.hashCode() for v in wire.Vertexes}
                    if len(vertices) != len(rim) or not vertices.isdisjoint(seen_vertices):
                        return []
                    seen_vertices.update(vertices)
                wires.append((face, wire))
                for k in keys:
                    del left[k]
            if key not in left:
                break
        if key in left:
            return []

    if not supported(solid, edges, perpendicular=perpendicular) or tangent_continued(solid, edges):
        return []
    return wires


def _closed_rim(solid, edges, perpendicular=False):
    return bool(_rim_wires(solid, edges, perpendicular))


def _rim_swaps(solid, loops):
    """Edges whose first and second distances must be exchanged.

    OCC can list the same planar face first for only some of its edges.
    In that case keep D1 on the common face, including its inner wires.
    Uniformly ordered groups retain their existing direction.
    """
    import Part
    sides = {}
    for face, wire in loops:
        group = sides.setdefault(solid.findSubShape(face)[1], ([], []))
        for edge in wire.Edges:
            index = solid.findSubShape(edge)[1]
            first = solid.ancestorsOfType(edge, Part.Face)[0].isSame(face)
            group[int(first)].append(index)
    return {index for second, first in sides.values() if first for index in second}


def rim_swaps(solid, edges, angle=False):
    """A closed selection that needs per-edge distances in one operation."""
    if len(edges) < 3:
        return set()
    # The same edge can be present in the list and on a selected face.
    unique = {solid.findSubShape(edge): edge for edge in edges}
    if any(kind != "Edge" or index <= 0 for kind, index in unique):
        return set()
    return _rim_swaps(solid, _rim_wires(solid, list(unique.values()), angle))


def _profile_spans(poles, weights):
    """Split a steep rational quadratic without changing the conic.

    With high weights nearly all the change happens at the ends. On 26.3
    even the sign of Volume can then be wrong. Subdivide at the midpoint
    and normalize each half to unit endpoint weights before sewing.
    """
    if len(poles) != 3 or weights[1] <= 48.:
        return [(poles, weights)]
    a, b, c = poles
    w = weights[1]
    left = (a + b * w) * (1. / (1. + w))
    right = (c + b * w) * (1. / (1. + w))
    middle = (left + right) * .5
    local = [1., math.sqrt((1. + w) * .5), 1.]
    return (_profile_spans([a, left, middle], local) +
            _profile_spans([middle, right, c], local))


def _rim_profile(solid, face, wire, first, second, profile, rho, radius):
    """One continuous tool around a convex polygon on a planar face.

    The profile is specified in a plane normal to each edge. At a polygon
    corner the two sections extend to the angle bisector. A ruled surface
    between these mitres keeps the exact profile everywhere along the edge.
    """
    import Part
    outer = wire.isSame(face.OuterWire)
    points = [v.Point for v in wire.OrderedVertexes]
    normal = face.normalAt(0, 0)
    walls = []
    directions = []
    subtract = None
    face_first = False
    for i, edge in enumerate(wire.OrderedEdges):
        adjacent = solid.ancestorsOfType(edge, Part.Face)
        on_first = adjacent[0].isSame(face)
        wall = adjacent[1 if on_first else 0]
        face_first = face_first or on_first
        # In an opening an inward-facing wall is a cut. On an outer
        # boundary the same wall direction means a pocket floor, a fill.
        side = wall.normalAt(0, 0)
        offsets = [(p - points[i]).dot(side) for p in points]
        if min(offsets) < -1.e-7 and max(offsets) > 1.e-7:
            return None  # non-convex
        cut = (max(offsets) > 1.e-7) != outer
        if subtract is not None and cut != subtract:
            return None
        subtract = cut
        directions.append(-side if cut else side)
        walls.append(wall)
    # On a complete loop, OCC may list the common face first for some
    # edges and second for others. Keep the old ordering if consistent.
    # Otherwise take the first distance on the one shared face.
    width, depth = (first, second) if face_first else (second, first)
    if min(width, depth) <= 0.:
        raise RuntimeError("Fillet distances must be positive.")
    axis = -normal if subtract else normal
    # Set the weight on a perpendicular section once. Fitting the conic
    # radius in a stretched corner plane would change the requested radius.
    curve = _curve(App.Vector(width, 0), App.Vector(), App.Vector(0, depth),
                   profile, rho, radius)
    spans = _profile_spans(curve.getPoles(), curve.getWeights())
    sections = []
    section_boxes = []
    for i, point in enumerate(points):
        a, b = directions[i-1], directions[i]
        scale = 1. + a.dot(b)
        if scale < 1.e-8:
            return None
        bisector = (a + b) * (1. / scale)
        pieces = []
        bounds = App.BoundBox()
        bounds.add(point)
        for poles, weights in spans:
            section = Part.BezierCurve()
            controls = [point + bisector * p.x + axis * p.y for p in poles]
            for control in controls:
                bounds.add(control)
            section.setPoles(controls)
            for k, weight in enumerate(weights, 1):
                if weight != 1.:
                    section.setWeight(k, weight)
            pieces.append(section.toShape())
        sections.append(pieces)
        section_boxes.append(bounds)

    faces = []
    sectors = []
    for i, point in enumerate(points):
        j = (i + 1) % len(points)
        # A ring's overall box also covers its empty center. The positive
        # Bezier weights keep each section in its control hull. Both hulls
        # and the original edge bound the full ruled wedge between them.
        wedge = App.BoundBox(section_boxes[i])
        wedge.add(section_boxes[j])
        wedge.enlarge(1.e-5)
        sectors.append(wedge)
        start, end = sections[i], sections[j]
        if outer:
            # An inward offset must stop before an edge collapses or
            # reverses, including when only one side of a taper runs out.
            along = (points[j] - point).normalize()
            offset = end[0].Vertexes[0].Point - start[0].Vertexes[0].Point
            if offset.dot(along) <= 1.e-7:
                raise ProfileLost("The fillet runs past a corner. Try a smaller size.")
        for a, b, (_, weights) in zip(start, end, spans):
            patch = Part.makeRuledSurface(a, b)
            if weights[1] != 1.:
                # Extra integration intervals on the straight direction
                # improve OCC mass properties without adding face seams.
                surface = patch.Surface
                # A simple knot on a degree-one ruling gives OCC a C0
                # surface. Elevate the straight direction first so the
                # extra integration intervals retain C1 continuity.
                if surface.VDegree == 1:
                    surface.increaseDegree(surface.UDegree, 2)
                steps = max(4, math.ceil(2.6 * math.sqrt(weights[1])))
                for k in range(1, steps):
                    surface.insertVKnot(k / steps, 1, 1.e-12)
                patch = surface.toShape()
            faces.append(patch)
        for k in (0, -1):
            u, v = start[k].Vertexes[k].Point, end[k].Vertexes[k].Point
            boundary = [point, points[j], v, u, point]
            faces.append(Part.Face(Part.makePolygon(boundary)))
    shell = Part.makeShell(faces)
    if not shell.isClosed():
        raise ProfileLost("Could not close the fillet at the corners.")
    tool = Part.makeSolid(shell)
    bounds = tool.BoundBox
    outside = bounds.Center + App.Vector(2. * bounds.DiagonalLength, 0, 0)
    if tool.isInside(outside, 1.e-7, False):
        tool.reverse()
    if not tool.isValid() or tool.Volume <= 0. or tool.isInside(outside, 1.e-7, False):
        raise ProfileLost("Could not join the fillet corners. Try a smaller size.")
    # A complete tool must not punch through the floor of a pocket,
    # meet another hole or cross an outside wall.
    for other in solid.Faces:
        box = other.BoundBox
        if not bounds.intersect(box):
            continue
        if other.isSame(face) or any(other.isSame(w) for w in walls):
            continue
        if not any(wedge.intersect(box) for wedge in sectors):
            continue
        if other.distToShape(tool)[0] <= 1.e-7:
            raise ProfileLost("The fillet reaches another face. Try a smaller size.")
    return tool, subtract, sectors


def _quartic_patch(origin, x, y, axis, length, d, start_trim, end_trim):
    """A curvature-continuous sweep, trimmed where the adjacent sweeps meet.

    An adjacent fillet along x imposes z >= x(t), one along y imposes
    z >= y(t). If both edges are picked, the maximum changes sides at
    the midpoint. If neither is picked, the fillet ends on the plane.
    """
    import Part
    vec = App.Base.Vector2d
    along_x = [d, d * .5, 0., 0., 0.]
    along_y = along_x[::-1]
    poles = [origin + x * a + y * b for a, b in zip(along_x, along_y)]
    surface = Part.BSplineSurface()
    surface.buildFromPolesMultsKnots(
        [[p, p + axis * length] for p in poles], [5, 5], [2, 2],
        [0., 1.], [0., length], False, False, 4, 1)

    def seam(values, start, end):
        curve = Part.Geom2d.BezierCurve2d()
        curve.setPoles([vec(i / 4., v) for i, v in enumerate(values)])
        return curve.toShape(surface, start, end)

    def side(u, start, end):
        return Part.Geom2d.Line2dSegment(vec(u, start), vec(u, end)).toShape(surface)

    def boundary(trim, far):
        ux, uy = trim
        if not ux and not uy:
            v = length if far else 0.
            return [Part.Geom2d.Line2dSegment(vec(0., v), vec(1., v)).toShape(surface)]
        a, b = along_x, along_y
        if far:
            a, b = ([length - v for v in values] for values in (a, b))
        if ux and uy:
            return [seam(a, 0., .5), seam(b, .5, 1.)]
        return [seam(a if ux else b, 0., 1.)]

    front = boundary(start_trim, False)
    back = boundary(end_trim, True)[::-1]
    for edge in back:
        edge.reverse()
    left = side(0., length - end_trim[0]*d, start_trim[0]*d)
    right = side(1., start_trim[1]*d, length - end_trim[1]*d)
    wire = Part.Wire(front + [right] + back + [left])
    patch = Part.Face(surface, wire)
    if patch.normalAt(.5, length / 2.).dot(x + y) > 0:
        patch.reverse()
    return patch


def _curvature_box(solid, edges, distance):
    """Equal quartic profiles on selected edges of a rectangular solid."""
    import Part
    if (not 1 <= len(edges) <= 12 or solid.countElement("Edge") != 12
            or solid.countElement("Face") != 6 or solid.countElement("Vertex") != 8
            or solid.countElement("Solid") != 1 or solid.Volume <= 0.):
        return None
    picked = {solid.findSubShape(e) for e in edges}
    if len(picked) != len(edges) or any(k != "Edge" or i < 1 for k, i in picked):
        return None
    faces = solid.Faces
    if any(not isinstance(f.Surface, Part.Plane) or len(f.Wires) != 1
           or len(f.OuterWire.OrderedVertexes) != 4 for f in faces):
        return None

    def key(v):
        return solid.findSubShape(v)[1]

    local = []
    directions = {}
    links = set()
    for index, edge in enumerate(solid.Edges, 1):
        pair = solid.ancestorsOfType(edge, Part.Face)
        if len(pair) != 2 or not isinstance(edge.Curve, Part.Line):
            return None
        x, y = (-f.normalAt(0, 0) for f in pair)
        if abs(x.dot(y)) > 1.e-10:
            return None
        if ("Edge", index) in picked:
            start, end = edge.Vertexes
            axis = (end.Point - start.Point).normalize()
            a, b = key(start), key(end)
            links.add(frozenset((a, b)))
            directions.setdefault(a, []).append(axis)
            directions.setdefault(b, []).append(-axis)
            local.append((start.Point, x, y, axis, edge.Length, a, b))

    if distance < 1.e-7 or any(e.Length <= 2. * distance + 1.e-7 for e in solid.Edges):
        if len(edges) < 12:
            return None  # a partial selection can fit beyond half a wall
        raise ProfileLost("The fillets meet across a face. Try a smaller size.")

    patches = []
    for face in faces:
        vertices = face.OuterWire.OrderedVertexes
        corners = []
        for i, vertex in enumerate(vertices):
            p, k = vertex.Point, key(vertex)
            prev, nxt = vertices[i-1], vertices[(i+1) % 4]
            a = (prev.Point - p).normalize() * distance
            b = (nxt.Point - p).normalize() * distance
            incoming = frozenset((k, key(prev))) in links
            outgoing = frozenset((k, key(nxt))) in links
            if k in directions and not incoming and not outgoing:
                # Only the edge perpendicular to this plane is rounded.
                arc = _curve(p+a, p, p+b, "Curvature Continuous").toBSpline().toShape()
                corners.append((p+a, arc, p+b))
            else:
                q = p + a*int(outgoing) + b*int(incoming)
                corners.append((q, None, q))
        border = []
        for i, (start, arc, _) in enumerate(corners):
            border.append(Part.makeLine(corners[i-1][2], start))
            if arc is not None:
                border.append(arc)
        panel = Part.Face(Part.Wire(border))
        if panel.normalAt(0, 0).dot(face.normalAt(0, 0)) < 0.:
            panel.reverse()
        patches.append(panel)

    def trim(vertex, x, y):
        return tuple(any(v.dot(axis) > .999999 for v in directions[vertex]) for axis in (x, y))

    for origin, x, y, axis, length, a, b in local:
        patches.append(_quartic_patch(origin, x, y, axis, length, distance,
                                      trim(a, x, y), trim(b, x, y)))
    shell = Part.makeShell(patches)
    if not shell.isClosed():
        raise ProfileLost("Could not close the fillets at the corners.")
    result = Part.makeSolid(shell)
    if not result.isValid() or not 0. < result.Volume < solid.Volume:
        raise ProfileLost("The fillet could not preserve the body. Try another size.")
    return result


def conic_fillet(solid, edges, d1, d2, profile, rho, conic_radius, symmetric_radius=None, reverse=False,
                 chamfer_angle=0.0, overflow="Default", firsts=()):
    """firsts: which face of each edge Distance 1 is measured on (roundprofile.sides()), else the one the shape
    lists first."""
    import Part
    # Three tangent quartic prisms meeting at every corner can fragment a
    # box, even at modest sizes. Build their common boundary directly.
    if (profile == "Curvature Continuous" and overflow == "Default"
            and (symmetric_radius is not None or d1 == d2)):
        box = _curvature_box(solid, edges, symmetric_radius if symmetric_radius is not None else d1)
        if box is not None:
            return box
    # Separate prisms stop at the original vertices of a hole and leave
    # triangular fins. A single kernel operation intersects adjacent profiles.
    circular = profile == "Circular" and symmetric_radius is not None
    standard = circular or profile == "Line"
    loops = (_rim_wires(solid, edges, perpendicular=bool(chamfer_angle) or not standard)
             if overflow == "Default" else [])
    if standard and loops:
        if not circular and chamfer_angle:
            # All adjacent face pairs passed the right-angle check. Measure
            # from the requested reference face, then apply Flip below.
            alpha = math.radians(chamfer_angle)
            if not 0. < alpha < math.pi / 2. - 1.e-6:
                raise RuntimeError("The chamfer angle does not meet the other face.")
            d2 = d1 * math.tan(alpha)
        try:
            if circular:
                result = arcfillet.make(solid, symmetric_radius, edges)
            elif abs(d1 - d2) < 1.e-9:
                result = arcfillet.chamfer(solid, d1, edges)
            else:
                first, second = (d2, d1) if reverse else (d1, d2)
                swaps = _rim_swaps(solid, loops)
                if swaps:
                    from . import multiradius
                    indices = [solid.findSubShape(e)[1] for e in edges]
                    rows = [(i, second, first) if i in swaps else (i, first, second) for i in indices]
                    result = multiradius.per_edge(solid, "Chamfer", rows)
                else:
                    result = arcfillet.chamfer(solid, first, second, edges)
            if (not result.isNull() and len(result.Solids) == 1
                    and result.isValid() and result.Volume > 0):
                return result.Solids[0]
        except Exception as error:
            _fw_log("conicfillet.py:closed rim", error)
        raise RuntimeError("Could not join the selected edges. Try a smaller size.")

    cuts, adds = [], []
    ring_boxes = {}
    if loops:
        first, second = (d2, d1) if reverse else (d1, d2)
        if symmetric_radius is not None:
            first = second = symmetric_radius
        joined_edges = set()
        for face, wire in loops:
            joined = _rim_profile(solid, face, wire, first, second, profile, rho, conic_radius)
            if joined is None:
                continue
            tool, subtract, sectors = joined
            ring_boxes[id(tool)] = sectors
            joined_edges.update(e.hashCode() for e in wire.Edges)
            (cuts if subtract else adds).append(tool)
        # Preserve the order and orientation of all other picks.
        edges = [e for e in edges if e.hashCode() not in joined_edges]
    ncuts, nadds = len(cuts), len(adds)

    picked = edges

    def of_edge(e, past=0.0, profile=profile):
        faces = solid.ancestorsOfType(e, Part.Face)
        if len(faces) != 2:
            raise RuntimeError("A fillet edge must be between two faces.")
        if firsts:
            faces = roundprofile.ordered(e, faces, firsts)
        if reverse and chamfer_angle:
            # Angle Distance: Flip direction measures the distance on the other face (SolidWorks);
            # swapping the distances does nothing there, the second one comes from the angle
            faces = [faces[1], faces[0]]
            first, second = d1, d2
        else:
            first, second = (d2, d1) if reverse else (d1, d2)
        return piece(solid, e, faces, first, second, profile, rho, conic_radius, symmetric_radius,
                     chamfer_angle, overflow, past, circular and shares_face(solid, e, faces, picked))
    pieces = [of_edge(e) for e in edges]
    own = [cut for _p, cut in pieces]
    alone = list(pieces)
    corners = corner_pieces(solid, edges, own, lambda k, past: of_edge(edges[k], past)[0])
    pieces += corners
    if firsts and overflow == "Default":
        pieces += [(tool, True) for tool in roundprofile.run_outs(
            solid, edges, own, lambda k, past: of_edge(edges[k], past)[0], max(symmetric_radius or 0.0, d1, d2))]
    for prism, convex in pieces:
        (cuts if convex else adds).append(prism)
    if ncuts or nadds:
        # Separate loops must not cut into one another or an adjacent
        # fillet. The individual prisms can still meet at their corners.
        tools = cuts[:ncuts] + adds[:nadds] + cuts[ncuts:] + adds[nadds:]
        for i in range(ncuts + nadds):
            ring = tools[i]
            bounds = ring.BoundBox
            sectors = ring_boxes[id(ring)]
            for other in tools[i+1:]:
                box = other.BoundBox
                if not bounds.intersect(box) or not any(w.intersect(box) for w in sectors):
                    continue
                if ring.distToShape(other)[0] <= 1.e-7:
                    raise ProfileLost("The fillets overlap. Try a smaller size.")
    if not cuts and not adds:
        raise RuntimeError("Select items to fillet.")
    out = solid
    if cuts:
        out = out.cut(cuts) if len(cuts) > 1 else out.cut(cuts[0])
    if adds:
        out = out.fuse(adds) if len(adds) > 1 else out.fuse(adds[0])
    if firsts and not roundprofile.made(solid, out, edges):
        out = roundprofile.again(solid, edges, alone, pieces[len(alone):]) or roundprofile.by_chamfer(
            solid, edges, alone, [of_edge(e, profile="Line") for e in edges], corners,
            corners and corner_pieces(solid, edges, own, lambda k, past: of_edge(edges[k], past, "Line")[0]))
        if out is None:
            raise RuntimeError("The fillet could not be made at these sizes: try smaller ones.")
    try:
        out = tidy(out)
    except Exception as _fw_err:
        _fw_log("conicfillet.py:312", _fw_err)
    if out.isNull() or not out.Solids or (len(solid.Solids) == 1 and len(out.Solids) != 1):
        raise ProfileLost("The edge treatment would remove or split the body. Try a smaller size.")
    if len(out.Solids) == 1:
        out = out.Solids[0]
    if out.isNull() or not out.isValid():
        raise RuntimeError("The fillet could not be made at these sizes: try smaller ones.")
    if ncuts or nadds:
        if (out.Volume <= 0. or (not adds and out.Volume >= solid.Volume)
                or (not cuts and out.Volume <= solid.Volume)):
            raise ProfileLost("The fillet could not preserve the body. Try another size.")
    return out


def _round_chamfer(obj, base, source, subs, edges):
    """A chamfer along round edges or round faces: OpenCascade makes it, on the picked edges only where
    Tangent propagation is off."""
    import Part
    from . import offsetchamfer, setbackfillet
    d1, angle = obj.Distance1.Value, math.radians(obj.ChamferAngle.Value)
    d2 = d1 if obj.Symmetric else obj.Distance2.Value
    rows = []
    for e in edges:
        if angle:
            faces = base.ancestorsOfType(e, Part.Face)
            m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
            between = math.pi - offsetchamfer._normal(faces[0], m).getAngle(offsetchamfer._normal(faces[1], m))
            if angle + between >= math.pi - 1e-6:
                raise RuntimeError("The chamfer angle does not meet the other face.")
            d2 = d1 * math.sin(angle) / math.sin(angle + between)
        rows.append((base.findSubShape(e)[1],) + ((d2, d1) if obj.Reverse else (d1, d2)))

    def make(some):
        wanted = [r for r in rows if some is None or r[0] in some]
        out = offsetchamfer._over_features(base, "Offset Face", wanted, obj.KeepFeatures)
        return out if out is not None else offsetchamfer.cut_rows(base, "Offset Face", wanted)
    return setbackfillet.with_partial(obj, base, source, subs, {i: max(a, b) for i, a, b in rows}, make,
                                      stop=not obj.TangentPropagation)


class ConicFilletFeature:
    def __init__(self, obj):
        self.setup(obj)
        obj.Proxy = self

    def setup(self, obj):
        props = obj.PropertiesList
        if "Base" not in props:
            obj.addProperty("App::PropertyLinkSub", "Base", "Fillet", "Items to fillet")
        if "Symmetric" not in props:
            obj.addProperty("App::PropertyBool", "Symmetric", "Fillet", "One radius (else two distances)")
            obj.Symmetric = True
        if "Radius" not in props:
            obj.addProperty("App::PropertyLength", "Radius", "Fillet", "Radius (Symmetric)")
            obj.Radius = 1.0
        for name, tip in (("Distance1", "Distance 1 on the edge's first face (Asymmetric)"),
                          ("Distance2", "Distance 2 on the other face (Asymmetric)")):
            if name not in props:
                obj.addProperty("App::PropertyLength", name, "Fillet", tip)
                setattr(obj, name, 1.0)
        if "Reverse" not in props:
            obj.addProperty("App::PropertyBool", "Reverse", "Fillet", "Swap Distance 1 and 2")
        if "Profile" not in props:
            obj.addProperty("App::PropertyEnumeration", "Profile", "Fillet", "Fillet profile")
            obj.Profile = list(PROFILES)
        if "Rho" not in props:
            obj.addProperty("App::PropertyFloat", "Rho", "Fillet", "Conic Rho (0 to 1)")
            obj.Rho = 0.5
        if "ConicRadius" not in props:
            obj.addProperty("App::PropertyLength", "ConicRadius", "Fillet", "Conic Radius")
            obj.ConicRadius = 1.0
        if "KeepFeatures" not in props:
            obj.addProperty("App::PropertyBool", "KeepFeatures", "Fillet",
                            "Chamfer Options: off takes out the bosses and cuts the chamfer runs into")
            obj.KeepFeatures = True
        if "TangentPropagation" not in props:
            obj.addProperty("App::PropertyBool", "TangentPropagation", "Fillet",
                            "Off: only the picked edges, not the tangent edges they run into")
            obj.TangentPropagation = True
        if "FollowTangent" not in props:
            obj.addProperty("App::PropertyBool", "FollowTangent", "Fillet",
                            "Tangent propagation follows the edges on round corners (off in parts from before that)")
            obj.setEditorMode("FollowTangent", 2)
        if "Kind" not in props:
            obj.addProperty("App::PropertyEnumeration", "Kind", "Fillet", "Fillet or Chamfer")
            obj.Kind = ["Fillet", "Chamfer"]
        if "Overflow" not in props:
            obj.addProperty("App::PropertyEnumeration", "Overflow", "Fillet Options",
                            "Overflow type: what happens where the fillet runs past a face's edge")
            obj.Overflow = list(OVERFLOWS)
        if "ChamferAngle" not in props:
            obj.addProperty("App::PropertyAngle", "ChamferAngle", "Fillet", "Chamfer Angle Distance (0: two distances)")
        from . import setbackfillet
        setbackfillet.setup_partial(obj)
        keepover.setup(obj, "Fillet Options")

    @keepover.on
    def execute(self, obj):
        base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
        if base is None or base.isNull():
            raise RuntimeError("Fillet needs a part")
        if any(p not in obj.PropertiesList for p in ("Overflow", "StopAtTangent", "FollowTangent")):
            self.setup(obj)
        from . import multiradius
        subs = multiradius.feature_subs(obj)
        source = obj.Base[0].Shape
        # Older features stored a linked whole body without the flag.
        if not subs and not getattr(obj, "UseAllEdges", True):
            raise RuntimeError("Select the edges or faces again.")
        picked = []
        for sub in subs or [""]:
            name = sub.split(".")[-1].lstrip("?")
            try:
                if not name:
                    picked += roundprofile.rims(source, source)
                else:
                    g = source.getElement(name)
                    picked += roundprofile.rims(source, g) if name.startswith("Face") else [g]
            except Exception as err:
                raise RuntimeError("Select %s again. Its reference has changed." % sub) from err
        edges = _picked_edges(base, picked, multiradius._same_edge, source)
        if obj.Kind == "Chamfer" and (not supported(base, edges) or obj.FollowTangent and obj.TangentPropagation
                                      and len(roundprofile.run_on(base, edges)) > len(edges)):      # FreeCAD's goes on round a bend
            obj.Shape = _checked(obj, base, edges, lambda: _round_chamfer(obj, base, source, subs, edges))
            return
        if obj.Kind == "Chamfer":
            d1 = obj.Distance1.Value
            d2 = d1 if obj.Symmetric else obj.Distance2.Value
            reach = max(d1, d2, _angle_reach(d1, obj.ChamferAngle.Value))
            clean, clean_edges = _without_features(base, edges, reach)

            def cut(shape, along):
                return conic_fillet(shape, along, d1, d2, "Line", 0.5, 1.0, None, obj.Reverse, obj.ChamferAngle.Value)

            def make():
                if clean is base:
                    return keepover.down_to(base, edges, reach, cut(base, edges))
                return _put_back(base, clean, cut(clean, clean_edges), keep=getattr(obj, "KeepFeatures", True))
            obj.Shape = _checked(obj, base, edges, make)
            return
        from . import setbackfillet
        size = obj.Radius.Value if obj.Symmetric else max(obj.Distance1.Value, obj.Distance2.Value)
        firsts = ()
        if obj.FollowTangent and not (obj.Symmetric and obj.Profile == "Circular"):
            if obj.TangentPropagation:
                along = roundprofile.run_on(base, edges)
                if not all(roundprofile.can(base, e) for e in along[len(edges):]):
                    raise RuntimeError("The edge runs on into a tangent one that this profile cannot follow. Turn Tangent "
                                       "propagation off to fillet the picked edges only.")
                edges = along
            firsts = roundprofile.sides(base, edges)

        def fillet(shape, along):
            return conic_fillet(shape, along, obj.Distance1.Value, obj.Distance2.Value, obj.Profile,
                                obj.Rho, obj.ConicRadius.Value,
                                obj.Radius.Value if obj.Symmetric else None, obj.Reverse,
                                0.0, obj.Overflow, firsts)

        def make(some):
            along = edges if some is None else [e for e in edges if base.findSubShape(e)[1] in some]
            far = keepover.reach(base, along, size) if obj.Symmetric and keepover.active() else size
            if obj.Overflow == "Default":
                try:
                    clean, clean_edges = _without_features(base, along, far)
                    if clean is not base:
                        return _put_back(base, clean, fillet(clean, clean_edges), keep=obj.KeepFeatures)
                except keepover.Refused:
                    raise
                except RuntimeError as err:
                    _fw_log("conicfillet.py:keep features", err)
            return keepover.down_to(base, along, far, fillet(base, along))
        obj.Shape = setbackfillet.with_partial(obj, base, source, subs,
                                               {base.findSubShape(e)[1]: size for e in edges}, make)

    def onDocumentRestored(self, obj):
        self.setup(obj)
        obj.Proxy = self
        from . import multiradius
        multiradius.restored_rims(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _checked(obj, base, edges, make):
    """make()'s chamfer, or the one made on the boss or cut of these edges alone where make() refuses it or is off."""
    from . import ownround, setbackfillet
    if not getattr(obj, "KeepFeatures", True) or setbackfillet.is_partial(obj) or \
            not obj.TangentPropagation and len(ownround._run(base, edges)) > len(edges):
        return make()
    d1 = obj.Distance1.Value
    what = ownround.Round(None, d1, d1 if obj.Symmetric else obj.Distance2.Value, obj.ChamferAngle.Value, obj.Reverse)
    return ownround.checked(what, obj.BaseFeature, base, edges, make)


def _picked_edges(base, picked, same_edge, source=None):
    """Deduplicate by the base edge index while keeping selection order."""
    from . import multiradius
    find = getattr(base, "findSubShape", None)
    available = None
    seen = set()
    edges = []
    same_count = None
    for edge in picked:
        index = None
        if find is not None:
            kind, number = find(edge)
            if kind == "Edge" and number > 0:
                index = number
        if index is None and source is not None:
            if same_count is None:
                same_count = base.countElement("Edge") == source.countElement("Edge")
            if same_count:
                index = multiradius._copy_index(base, source, edge)
        if index is None:
            if available is None:
                available = base.Edges
            if source is not None:
                index = multiradius._copied_match(base, source, available, edge)
            else:
                index = next((i for i, e in enumerate(available, 1) if e.isSame(edge)), None)
                if index is None:
                    index = next((i for i, e in enumerate(available, 1) if same_edge(e, edge)), None)
            if index is None:
                raise RuntimeError("Select the edges or faces again. An edge could not be identified on this part.")
        if index not in seen:
            # A face can expose the opposite orientation of a base edge.
            # Preserve the original orientation for asymmetric profiles.
            seen.add(index)
            edges.append(available[index - 1] if available is not None
                         else base.getElement("Edge%d" % index))
    return edges


def _angle_reach(d, angle):
    import math
    if not angle or angle >= 89.9:
        return d
    return d * max(1.0, math.tan(math.radians(angle)))


def _without_features(base, edges, reach):
    """Keep features off (SolidWorks' Chamfer Options): the bosses and cuts inside the chamfer's
    reach are taken out first (setbackfillet's defeaturing), and the edges found again."""
    from . import setbackfillet
    # Keep the old base order and collapse repeated face/edge selections.
    # The kernel's shape index matches topology even for a reversed edge.
    find = getattr(base, "findSubShape", None)
    if find is not None:
        indices = sorted({i for kind, i in map(find, edges) if kind == "Edge" and i > 0})
    else:
        indices = [i for i, b in enumerate(base.Edges, 1) if any(b.isSame(e) for e in edges)]
    pairs = [(i, reach) for i in indices]
    clean, new_pairs = setbackfillet.without_features(base, pairs)
    if clean is base:
        return base, edges
    clean_edges = clean.Edges
    return clean, [clean_edges[k - 1] for k, _r in new_pairs]


def _put_back(base, clean, done, keep=True):
    """Restore features after chamfering. Only intersected features may be
    discarded when Keep features is off. The circular search radius can reach
    far beyond the shorter side of an asymmetric chamfer.
    """
    if keepover.active():
        return keepover.put_back(base, clean, done, keep)
    out = done
    added, taken = base.cut(clean), clean.cut(base)
    if keep:
        if added.Volume > 1e-9:
            out = out.fuse(added)
        if taken.Volume > 1e-9:
            out = out.cut(taken)
    else:
        changes = clean.cut(done).Solids + done.cut(clean).Solids

        def clear(part):
            return all(part.distToShape(change)[0] > 1.e-7 for change in changes)

        for boss in added.Solids:
            if clear(boss):
                out = out.fuse(boss)
        for hole in taken.Solids:
            if clear(hole):
                out = out.cut(hole)
        if out is done:
            return done
    try:
        out = tidy(out)
    except Exception as _fw_err:
        _fw_log("conicfillet.py:455", _fw_err)
    if out.isNull() or not out.isValid() or len(out.Solids) != len(done.Solids):
        raise RuntimeError("Could not preserve adjacent features. Try a smaller chamfer.")
    return out.Solids[0] if len(out.Solids) == 1 else out


class ConicFilletView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            from . import icons
            icon = icons.family("FEATURES_CHAMFER" if getattr(self.Object, "Kind", "") == "Chamfer" else "FEATURES_FILLET")
            if not icon.isNull():
                return icon
        except Exception as _fw_err:
            _fw_log("conicfillet.py:475", _fw_err)
        return ""

    def claimChildren(self):
        return []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        import FreeCADGui as Gui
        from . import filletpm
        if Gui.Control.activeDialog():
            return False
        return bool(filletpm.open_page(vobj.Object))

    def unsetEdit(self, vobj, mode=0):
        return True

    def doubleClicked(self, vobj):
        import FreeCADGui as Gui
        from . import filletpm
        if not Gui.Control.activeDialog():
            filletpm.open_page(vobj.Object)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def setup_new(obj):
    ConicFilletFeature(obj)
    obj.FollowTangent = True
    obj.BossesReachDown = True
    if App.GuiUp:
        ConicFilletView(obj.ViewObject)
    return obj


def new(body, name="Fillet"):
    label = None
    try:
        from . import naming
        label = naming.next_label(body.Document, name)     # counted before it exists
    except Exception as _fw_err:
        _fw_log("conicfillet.py:520", _fw_err)
    obj = body.newObject(TYPE, name)
    setup_new(obj)
    if label:
        obj.Label = label
    return obj
