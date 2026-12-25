# SPDX-License-Identifier: LGPL-2.1-or-later
"""Full Round Fillet along a run of faces: a shell's rim, a bent wall, a rib with a curved top, a groove's floor.

The two side face sets stay the same width apart. The middle line of the center faces lies half that width from
both; the half round is swept along it, square corners mitred. filletkinds.full_round does one flat face per set,
also where the sides lean."""
import math

import FreeCAD as App
import Part
from .facemerge import tidy

V = App.Vector
TOL = 1e-4
TOO_LOW = "Full round fillet: the side faces are too low, the round needs about half the distance between them"


def shared(group, others):
    """The edges the faces of group share with the faces of others."""
    out = []
    for f in group:
        for e in f.Edges:
            if any(e.isSame(x) for g in others for x in g.Edges) and not any(e.isSame(x) for x in out):
                out.append(e)
    return out


def _rim(faces):
    """The edges round the faces as one patch."""
    edges = [e for f in faces for e in f.Edges]
    return [e for i, e in enumerate(edges) if not any(e.isSame(x) for j, x in enumerate(edges) if j != i)]


def _off(face, point):
    """How far a point is from the surface a face lies on (over a hole in the face too)."""
    return face.Surface.value(*face.Surface.parameter(point)).distanceToPoint(point)


def _middle(edge):
    return edge.valueAt(edge.getParameterByLength(0.5 * edge.Length))


def _normal(face, point):
    return face.normalAt(*face.Surface.parameter(point))


def _flat(faces):
    """The one plane all the faces lie on: (point, normal out of the part), or None."""
    p = n = None
    for f in faces:
        if type(f.Surface).__name__ != "Plane":
            return None
        here = f.normalAt(0, 0)
        if n is None:
            p, n = f.CenterOfMass, here
        elif here.getAngle(n) > 1e-6 or abs((f.CenterOfMass - p).dot(n)) > TOL:
            return None
    return p, n


def _uneven(wire, point, r):
    """True where the wire is not r away. Beside a square corner of the middle line the nearest spot is the wire's own
    corner, which is further."""
    d, _points, where = wire.distToShape(Part.Vertex(point))
    return d < r - TOL or (d > r + TOL and where[0][0] != "Vertex")


def _one_wire(edges, what):
    runs = Part.sortEdges(edges)
    if len(runs) != 1:
        raise RuntimeError("Full round fillet: %s must meet the center faces in one unbroken line" % what)
    return Part.Wire(runs[0])


def _longer(edge, at_end, by):
    """The edge run on past one end: along its own line or circle, else straight."""
    a, b = edge.FirstParameter, edge.LastParameter
    curve = edge.Curve
    if type(curve).__name__ == "Line":
        return [curve.toShape(a, b + by) if at_end else curve.toShape(a - by, b)]
    if type(curve).__name__ == "Circle" and b - a + by / curve.Radius < 1.9 * math.pi:
        step = by / curve.Radius
        return [curve.toShape(a, b + step) if at_end else curve.toShape(a - step, b)]
    p, t = edge.valueAt(b if at_end else a), edge.tangentAt(b if at_end else a)
    return [edge, Part.makeLine(p, p + t * by)] if at_end else [Part.makeLine(p - t * by, p), edge]


def _spine(wire, by, start=0):
    """The middle line ready to sweep: an open one longer at both ends, a closed one started inside an edge."""
    edges = list(wire.OrderedEdges)
    if wire.isClosed():
        if len(edges) == 1:
            return wire
        edges = edges[start:] + edges[:start]
        first = edges[0]
        a, b = first.FirstParameter, first.LastParameter
        m = first.getParameterByLength(0.5 * first.Length)
        halves = [first.Curve.toShape(a, m), first.Curve.toShape(m, b)]
        if first.Orientation == "Reversed":
            halves.reverse()
        return Part.Wire(Part.sortEdges([halves[1]] + edges[1:] + [halves[0]])[0])

    def past(edge, other):
        ends = [edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)]
        if other is None:
            return None
        return min(other.Vertexes, key=lambda v: min((v.Point - p).Length for p in ends)).Point.distanceToPoint(ends[1]) > \
            min(other.Vertexes, key=lambda v: min((v.Point - p).Length for p in ends)).Point.distanceToPoint(ends[0])
    if len(edges) == 1:
        grown = _longer(edges[0], True, by)
        grown = _longer(grown[0], False, by) + grown[1:]
    else:
        grown = _longer(edges[0], past(edges[0], edges[1]), by) + edges[1:-1] + _longer(edges[-1], past(edges[-1], edges[-2]), by)
    return Part.Wire(Part.sortEdges(grown)[0])


def _sweep(spine, up, profile):
    """profile(point, across, up) swept along the flat spine, its corners mitred."""
    first = spine.OrderedEdges[0]
    at = first.FirstParameter if first.Orientation != "Reversed" else first.LastParameter
    point, along = first.valueAt(at), first.tangentAt(at)
    pipe = Part.BRepOffsetAPI.MakePipeShell(spine)
    pipe.setBiNormalMode(up[0])
    pipe.setTransitionMode(1)
    out = up[1](point)
    pipe.add(profile(point, along.cross(out).normalize(), out), False, False)
    if not pipe.isReady():
        raise RuntimeError("not ready")
    pipe.build()
    pipe.makeSolid()
    from . import safesolid
    solid = safesolid.solid(pipe.shape())
    if solid.Volume < 0:
        solid.reverse()
    return solid


def full_round(base, sides1, centers, sides2):
    """The part with the center faces replaced by a round touching all three sets."""
    line1, line2 = shared(centers, sides1), shared(centers, sides2)
    if not line1 or not line2:
        raise RuntimeError("Full round fillet: the center faces must meet the faces of both side sets")
    if any(a.isSame(b) for a in line1 for b in line2):
        raise RuntimeError("Full round fillet: a face is in both side sets")
    wire1, wire2 = _one_wire(line1, "Side Face Set 1"), _one_wire(line2, "Side Face Set 2")
    if wire1.isClosed() != wire2.isClosed():
        raise RuntimeError("Full round fillet: select the side faces along the whole center face")
    if not wire1.isClosed():
        # the rest of the rim closes the two ends, and nothing more
        rest = [e for e in _rim(centers) if not any(e.isSame(x) for x in line1 + line2)]
        loops = [Part.Wire(r) for r in Part.sortEdges(rest)]
        joins = [w for w in loops if min(w.distToShape(wire1)[0], w.distToShape(wire2)[0]) < 1e-6]
        if len(joins) != 2 or any(max(w.distToShape(wire1)[0], w.distToShape(wire2)[0]) > 1e-6 for w in joins):
            raise RuntimeError("Full round fillet: select the side faces along the whole center face")
    width = wire1.distToShape(wire2)[0]
    if width < 1e-3:
        raise RuntimeError("Full round fillet: the side faces meet")
    r = 0.5 * width
    floor, plate1, plate2 = _flat(centers), _flat(sides1), _flat(sides2)
    uneven = RuntimeError("Full round fillet over several faces needs side faces the same distance apart, square to the center faces")
    if floor is not None:
        n = floor[1]
        for line, sides in ((line1, sides1), (line2, sides2)):
            for e in line:
                p = _middle(e)
                side = next(f for f in sides if any(e.isSame(x) for x in f.Edges))
                if abs(_normal(side, p).dot(n)) > 1e-5:
                    raise uneven
        middle = _offset_line(wire1, wire2, n, r)
        binormal, outward = n, lambda _p: n
        room = [f.extrude(n * -r) for f in centers], [f.extrude(n * r) for f in centers]
    elif plate1 is not None and plate2 is not None and abs(plate1[1].dot(plate2[1])) > 1 - 1e-9:
        n1 = plate1[1]
        across = n1 * (plate2[0] - plate1[0]).dot(n1)
        if abs(across.Length - width) > TOL:
            raise uneven
        middle = wire1.copy()
        middle.translate(across * 0.5)
        middle = Part.Wire(Part.sortEdges(middle.Edges)[0])
        binormal = n1

        def outward(p):
            face = min(centers, key=lambda f: f.distToShape(Part.Vertex(p))[0])
            return _normal(face, p)
        room = [f.extrude(across) for f in sides1], None
    else:
        raise uneven
    for e in middle.Edges:
        for k in range(1, 8):
            p = e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k / 8.0)
            if any(_uneven(w, p, r) for w in (wire1, wire2)) or \
                    min(_off(f, p) for f in centers) > TOL:
                raise uneven
    # a wall: material between the sides, which face away from each other; a groove: the gap between them
    p = _middle(line1[0])
    side = next(f for f in sides1 if any(line1[0].isSame(x) for x in f.Edges))
    to_middle = middle.distToShape(Part.Vertex(p))[1][0][0] - p
    wall = _normal(side, p).dot(to_middle) < 0
    s = -1.0 if wall else 1.0
    for line, sides in ((line1, sides1), (line2, sides2)):
        if not all(high_enough(e, sides, outward, s * r) for e in line):
            raise RuntimeError(TOO_LOW)

    def block(p, w, o):
        a, b = p - w * r, p + w * r
        return Part.makePolygon([a, b, b + o * (s * r), a + o * (s * r), a])

    def half(p, w, o):
        c = p + o * (s * r)
        return Part.Wire([Part.Arc(c - w * r, p, c + w * r).toShape(), Part.makeLine(c + w * r, c - w * r)])

    def corner(way):
        """What a groove gets on one side: between its floor, its side and the round."""
        def wire(p, w, o):
            a, c = p + w * (way * r), p + o * (s * r)
            half_way = c + (w * way - o * s) * (r * math.sqrt(0.5))
            return Part.Wire([Part.makeLine(p, a), Part.makeLine(a, a + o * (s * r)),
                              Part.Arc(a + o * (s * r), half_way, p).toShape()])
        return wire
    limit = room[0] if wall or room[1] is None else room[1]
    limit = limit[0].multiFuse(limit[1:]) if len(limit) > 1 else limit[0]
    # OpenCascade cannot sweep every line from every start, and a boolean can go wrong and still give a valid solid:
    # each way is tried until one changes the part by what the two corners hold
    reach = 1.6 * r if middle.isClosed() else max([1.6 * r] + [1.1 * r / c for c in _ends(base, middle, centers) if c > 0.4])
    ways = [(block, half)] if wall else [(corner(-1), corner(1)), (block, half)]
    for profiles in ways:
        for start in range(len(middle.Edges) if middle.isClosed() else 1):
            try:
                spine = _spine(middle, 4.0 * r, start)
                parts = [_sweep(spine, (binormal, outward), f) for f in profiles]
                out = _apply(base, parts, profiles[0] is block, limit, wall, centers, reach,
                             (2.0 - 0.5 * math.pi) * r * r * middle.Length)
            except (RuntimeError, ValueError, Part.OCCError):
                continue
            if out is not None:
                return out
    raise RuntimeError("Full round fillet: the round could not run along the center faces")


def high_enough(edge, sides, outward, up):
    """True when the side faces go on beside an edge of the center faces to where the round touches them."""
    for part in (0.25, 0.5, 0.75):
        p = edge.valueAt(edge.getParameterByLength(part * edge.Length))
        top = Part.Vertex(p + outward(p) * (up * 0.999))
        if not any(Part.Face(f.Surface, f.OuterWire).distToShape(top)[0] < TOL for f in sides):
            return False
    return True


def _ends(base, middle, centers):
    """How square the part ends at the two ends of the middle line: the cosine, 1 for a square end."""
    edges, out = middle.OrderedEdges, []
    for v in (middle.OrderedVertexes[0], middle.OrderedVertexes[-1]):
        e = min(edges, key=lambda e: e.distToShape(v)[0])
        last = e.valueAt(e.LastParameter).distanceToPoint(v.Point) < e.valueAt(e.FirstParameter).distanceToPoint(v.Point)
        along = e.tangentAt(e.LastParameter) if last else e.tangentAt(e.FirstParameter) * -1
        for rim in _rim(centers):
            if rim.distToShape(v)[0] < 1e-6:
                out += [_normal(f, v.Point).dot(along) for f in base.ancestorsOfType(rim, Part.Face)
                        if not any(f.isSame(c) for c in centers)]
    return out


def _offset_line(wire, other, n, r):
    """The line r from both wires, the center faces' two sides."""
    if len(wire.Edges) == 1 and type(wire.Edges[0].Curve).__name__ == "Line":
        e = wire.Edges[0]
        d = e.tangentAt(e.FirstParameter).cross(n).normalize() * r
        tries = []
        for way in (d, d * -1):
            w = wire.copy()
            w.translate(way)
            tries.append(w)
    else:
        tries = []
        for way in (r, -r):
            try:
                tries.append(wire.makeOffset2D(way, 2, False, not wire.isClosed()))
            except Exception:
                continue
    for w in tries:
        if w.Edges and all(abs(other.distToShape(Part.Vertex(_middle(e)))[0] - r) < TOL for e in w.Edges):
            return Part.Wire(Part.sortEdges(w.Edges)[0])
    raise RuntimeError("Full round fillet: no middle line between the side faces")


def _apply(base, parts, whole, limit, wall, centers, reach, size):
    """The part with the round, or None when it does not come out. parts: the full width and the round in it (whole),
    or the two corners a groove gets. reach: how far from the center faces it may go. size: about what the round takes off
    or adds."""
    if whole:
        body, rod = parts
        body = body.common(limit)
        body = body.common(base) if wall else body.cut(base)
        corners = [body.cut(rod)]
        out = base.cut(body).fuse(rod.common(body)) if wall else base.fuse(corners)
    else:
        corners = [p.common(limit).cut(base) for p in parts]
        out = base.fuse(corners)
    out = tidy(out)
    if len(out.Solids) == 1:
        out = out.Solids[0]
    change = sum(c.Volume for c in corners)
    if not out.isValid() or not out.Solids or not 0.5 * size < change < 1.4 * size or \
            abs(abs(out.Volume - base.Volume) - change) > 1e-3 * change:
        return None
    patch = Part.Compound(centers)
    if any(patch.distToShape(Part.Vertex(v.Point))[0] > reach for c in corners for v in c.Vertexes):
        return None             # a tight bend: the round came back into the part further on
    return out
