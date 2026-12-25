# SPDX-License-Identifier: LGPL-2.1-or-later
"""The outline of a sheet metal part laid flat, worked out from one side of its sheet.

The add-on's unfolder lays every face of the part out and sews them. A bend with anything in it but straight cuts
square to it (a round hole across the bend, a hole inside it, a cut that splits it) came out twisted, or not at all.
Here each wall is moved flat as it is and each bend is unrolled along its neutral line, point by point where its
edges are curves. The sheet's other side is not looked at: smflatdisplay gives the outline the sheet's thickness.
"""

import math

import FreeCAD as App
import Part

STEPS, MOST = 24, 240       # points along a curve in a bend, at least and at most
CHORD = 0.5                 # mm between them
FULL = 2 * math.pi
SMOOTH, RIM = math.radians(0.5), math.radians(5.0)      # the sheet runs on over an edge, or ends at it


def _middle(edge):
    return edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)


def _normal(face, point):
    return face.normalAt(*face.Surface.parameter(point))


def _one_round(a, b):
    """Two round surfaces on one axis, equally wide."""
    d = b.Center - a.Center
    return abs(a.Radius - b.Radius) < 1e-6 and abs(abs(a.Axis.dot(b.Axis)) - 1) < 1e-9 \
        and (d - a.Axis * d.dot(a.Axis)).Length < 1e-5


def _overlap(middle, wide, other, wide2):
    return abs(middle - other) < (wide + wide2) / 2.0 - 1e-4


def _slanted(wall, side, edge):
    """True when the side of the sheet at this edge does not stand square on the wall."""
    a, b = edge.FirstParameter, edge.LastParameter
    n = wall.normalAt(0, 0)
    return any(abs(_normal(side, edge.valueAt(a + (b - a) * k)).dot(n)) > 1e-4 for k in (0.2, 0.5, 0.8))


class _Wall:
    def __init__(self, face, move):
        self.face, self.move, self.slanted = face, move, False

    def place(self, point):
        return self.move.multVec(point)

    def across(self, _point):
        return self.move

    def flat(self):
        # a line where another wall's end just touches this one is no outline
        round_it = [w for w in self.face.Wires if w.isClosed()]
        return _moved(Part.Face(round_it) if len(round_it) < len(self.face.Wires) else self.face, self.move)


class _Bend:
    """A round face unrolled from point on, where the sheet that move lays flat runs into it."""

    def __init__(self, face, move, point, thickness, k_of):
        self.face, self.move, self.surface = face, move, face.Surface
        s = self.surface
        self.u0 = self._u(point)
        self.start = s.value(self.u0, 0.0)
        self.axis = s.value(self.u0, 1.0) - self.start
        self.ahead = (s.value(self.u0 + 1e-4, 0.0) - s.value(self.u0 - 1e-4, 0.0)).normalize()
        self.up = _normal(face, point).dot(s.Center - self.start) > 0      # the fixed face's side is the inside
        self.inner = s.Radius if self.up else s.Radius - thickness
        self.neutral = self.inner + k_of(face, self.inner) * thickness
        self.ends = set()       # where the sheet runs on
        self.slants = []        # [(edge, point, normal)]: the planes its ends are cut on at an angle, when they count

    def volume(self, thickness):
        r = self.inner
        return self.face.Area / self.surface.Radius * thickness * (r + thickness / 2.0)

    def solid(self, thickness, before=0.0, after=None):
        """The sheet that is bent here, without the holes and cuts in it. before, after: how far past its two ends."""
        s, (u, u1, v0, v1) = self.surface, self.face.ParameterRange
        p, q = s.value(u, v0 - before), s.value(u, v1 + (before if after is None else after))
        axis = App.Vector(s.Axis).normalize()
        out = p - s.Center
        out = (out - axis * out.dot(axis)).normalize()
        low, high = out * (self.inner - s.Radius), out * (self.inner + thickness - s.Radius)
        way = 1.0 if axis.cross(out).dot(s.value(u + 1e-4, v0) - p) > 0 else -1.0
        return Part.Face(Part.makePolygon([p + low, p + high, q + high, q + low, p + low])).revolve(
            s.Center, axis, way * math.degrees(u1 - u))

    def past(self, rounds, thickness):
        """How far the bend's other side runs past this one's two ends: a cut at an angle leaves them unequal."""
        s, (u, u1, v0, v1) = self.surface, self.face.ParameterRange
        far = self.inner + (thickness if self.up else 0.0)
        before = after = 0.0
        for f in rounds:
            g, d = f.Surface, f.Surface.Center - s.Center
            if abs(g.Radius - far) > 1e-5 or abs(abs(g.Axis.dot(s.Axis)) - 1) > 1e-9 \
                    or (d - s.Axis * d.dot(s.Axis)).Length > 1e-5:
                continue
            a, b, low, high = f.ParameterRange
            if min(v1, high) < max(v0, low) - thickness or not _overlap(
                    self._u(g.value((a + b) / 2.0, low)), b - a, (u + u1) / 2.0, u1 - u):
                continue
            along = sorted(s.parameter(g.value(a, v))[1] for v in (low, high))
            before, after = max(before, v0 - along[0]), max(after, along[1] - v1)
        return before, after

    def _u(self, point, near=None):
        u = self.surface.parameter(point)[0]
        if near is None:
            near = sum(self.face.ParameterRange[:2]) / 2.0
        return u + FULL * round((near - u) / FULL)

    def _at(self, u, v):
        return self.move.multVec(self.start + self.axis * v + self.ahead * (self.neutral * (u - self.u0)))

    def place(self, point):
        return self._at(self._u(point), self.surface.parameter(point)[1])

    def across(self, point):
        """How the sheet that runs on from this bend at point is laid flat: turned back about the axis, then moved
        along by the bend's length."""
        turn = self._u(point) - self.u0
        axis = App.Vector(self.axis).normalize()
        way = 1.0 if axis.cross(self.start - self.surface.Center).dot(self.ahead) > 0 else -1.0
        back = App.Placement(App.Vector(), App.Rotation(axis, math.degrees(-way * turn)), self.surface.Center)
        on = App.Placement(self.ahead * (self.neutral * turn), App.Rotation())
        return self.move.multiply(on.multiply(back))

    def find_slants(self, shape):
        axis = App.Vector(self.axis).normalize()
        for e in self.face.Edges:
            for f in shape.ancestorsOfType(e, Part.Face):
                if f.isSame(self.face) or f.Surface.TypeId != "Part::GeomPlane":
                    continue
                n = f.normalAt(0, 0)
                if 1e-3 < abs(n.dot(axis)) < 1 - 1e-6:
                    self.slants.append((e, f.Vertexes[0].Point, n))

    def _slant(self, edge=None, point=None):
        for e, q, n in self.slants:
            if e.isSame(edge) if edge is not None else any((v.Point - point).Length < 1e-6 for v in e.Vertexes):
                return q, n
        return None

    def _along(self, u, v, slant):
        """v, or where the plane slant ends the line that keeps its length."""
        if slant is None:
            return v
        p, center, axis = self.surface.value(u, v), self.surface.Center, App.Vector(self.axis).normalize()
        foot = center + axis * (p - center).dot(axis)
        return v + (slant[0] - foot - (p - foot).normalize() * self.neutral).dot(slant[1]) / axis.dot(slant[1])

    def points(self, edge):
        """The flat edge: its two ends, or as many points as its curve asks for."""
        curve, a, b = self.face.curveOnSurface(edge)
        ends = []
        for t in (a, b):        # an end is the corner itself: the wall beside the bend has the same one
            q = curve.value(t)
            p = min((v.Point for v in edge.Vertexes),
                    key=lambda c, on=self.surface.value(q.x, q.y): (c - on).Length)
            u = self._u(p, q.x)
            ends.append(self._at(u, self._along(u, self.surface.parameter(p)[1], self._slant(point=p))))
        if type(curve).__name__ == "Line2d":
            return ends
        n = int(min(MOST, max(STEPS, edge.Length / CHORD)))
        between = (curve.value(a + (b - a) * i / n) for i in range(1, n))
        slant = self._slant(edge)
        return ends[:1] + [self._at(q.x, self._along(q.x, q.y, slant)) for q in between] + ends[1:]

    def flat(self):
        def sheet(wire):
            edges = [_curve(self.points(e)) for e in wire.OrderedEdges]
            return Part.Face(Part.Wire(_unlooped(edges) if self.slants else edges))
        outer = self.face.OuterWire
        holes = [sheet(w) for w in self.face.Wires if not w.isSame(outer)]
        return (sheet(outer).cut(holes) if holes else sheet(outer)).Faces[0]


def _unlooped(edges):
    """A rim without the small loop it makes where a slanting end, moved to the layer that keeps its length, passes
    the corner of a cut beside it: that corner is not in this layer."""
    rim = []
    for i, e in enumerate(edges):       # (edge, runs backwards)
        a, b = e.valueAt(e.FirstParameter), e.valueAt(e.LastParameter)
        after = edges[(i + 1) % len(edges)].Vertexes
        rim.append((e, min((v.Point - a).Length for v in after) < min((v.Point - b).Length for v in after)))
    return [e for e, _back in _without_loop(rim)]


def _without_loop(rim):
    for i, a in enumerate(rim):
        for j in range(i + 1, len(rim)):
            b = rim[j]
            if not a[0].BoundBox.intersect(b[0].BoundBox):
                continue
            ends = [v.Point for v in a[0].Vertexes]
            shared = [v.Point for v in b[0].Vertexes if any((v.Point - p).Length < 1e-6 for p in ends)]
            for x in (v.Point for v in a[0].section(b[0]).Vertexes):
                if any((x - p).Length < 1e-4 for p in shared):
                    continue
                loops = [_piece(a, x, True)] + rim[i + 1:j] + [_piece(b, x, False)], \
                    rim[:i] + [_piece(a, x, False), _piece(b, x, True)] + rim[j + 1:]
                loops = [[e for e in loop if e is not None] for loop in loops]
                turns = [_turn(loop) for loop in loops]
                if turns[0].dot(turns[1]) < 0:
                    return _without_loop(loops[turns[1].Length > turns[0].Length])
    return rim


def _piece(run, x, after):
    """The part of a rim's edge before or after the point x on it, or None where nothing is left."""
    (edge, back), curve = run, run[0].Curve
    a, b, t = edge.FirstParameter, edge.LastParameter, curve.parameter(x)
    a, b = (t, b) if after != back else (a, t)
    return (curve.toShape(a, b), back) if b - a > 1e-9 and curve.length(a, b) > 1e-7 else None


def _turn(rim):
    """Twice the area a closed row of edges goes round, as a vector square to it."""
    points = []
    for e, back in rim:
        run = e.discretize(Number=2 if e.Curve.TypeId == "Part::GeomLine" else 20)
        points += (run[::-1] if back else run)[:-1]
    total = App.Vector()
    for p, q in zip(points, points[1:] + points[:1]):
        total += p.cross(q)
    return total


def _curve(points):
    if len(points) == 2:
        return Part.LineSegment(*points).toShape()
    c = Part.BSplineCurve()
    if (points[0] - points[-1]).Length < 1e-7:
        c.interpolate(points[:-1], PeriodicFlag=True)
    else:
        c.interpolate(points)
    return c.toShape()


def _lay(shape, index, thickness, k_of):
    """({face number: how it lies flat}, [(face number, edge) at the sheet's own rim]), or None."""
    faces, sharing = shape.Faces, {}
    edges = [[e for e in f.Edges if not e.Degenerated] for f in faces]      # a ball's pole has no curve
    for i, own in enumerate(edges):
        for e in own:
            sharing.setdefault(e.hashCode(), []).append((i, e))
    if faces[index].Surface.TypeId != "Part::GeomPlane":
        return None
    laid, rim, todo = {index: _Wall(faces[index], App.Placement())}, [], [index]
    while todo:
        i = todo.pop(0)
        for e in edges[i]:
            j = next((j for j, g in sharing[e.hashCode()] if j != i and g.isSame(e)), None)
            if j is None:
                continue
            p = _middle(e)
            bent = _normal(faces[i], p).getAngle(_normal(faces[j], p))
            if bent <= SMOOTH and isinstance(laid[i], _Bend) and not (
                    faces[j].Surface.TypeId == "Part::GeomCylinder" and _one_round(laid[i].surface, faces[j].Surface)):
                laid[i].ends.add(round(laid[i]._u(p), 5))
            if bent > RIM:
                rim.append((i, e))
                if isinstance(laid[i], _Wall) and _slanted(faces[i], faces[j], e):
                    laid[i].slanted = True
            elif bent > SMOOTH:
                return None             # neither runs on nor ends there: the outline could miss a wall
            elif j in laid:
                if (laid[i].place(p) - laid[j].place(p)).Length > 1e-3:
                    return None         # a closed ring: nowhere to open it
            elif faces[j].Surface.TypeId == "Part::GeomPlane":
                laid[j] = _Wall(faces[j], laid[i].across(p))
                todo.append(j)
            elif faces[j].Surface.TypeId == "Part::GeomCylinder":
                laid[j] = _Bend(faces[j], laid[i].across(p), p, thickness, k_of)
                todo.append(j)
            else:
                return None             # a formed face: more than a bent sheet
    return laid, rim


def _bends(laid, flats):
    """[(fold lines, "up"/"down", angle in degrees, inner radius, its faces laid flat)]: a bend that a cut has split is
    one bend still."""
    def wide(b):
        return b.face.ParameterRange[1] - b.face.ParameterRange[0]

    groups = []
    for i in sorted((i for i, b in laid.items() if isinstance(b, _Bend)),
                    key=lambda i: (len(laid[i].ends) < 2, -wide(laid[i]))):
        b = laid[i]
        # a piece with a wall at both ends is of a bend with its angle only: two flanges on one line can differ
        own = [g for g in groups if _one_round(laid[g[0]].surface, b.surface)
               and (len(b.ends) < 2 or abs(wide(laid[g[0]]) - wide(b)) < 1e-5)]
        if own:
            min(own, key=lambda g: min(flats[i].distToShape(flats[j])[0] for j in g)).append(i)
        else:
            groups.append([i])
    out = []
    for g in groups:
        first = laid[g[0]]
        ahead, along = first.move.Rotation.multVec(first.ahead), first.move.Rotation.multVec(first.axis)
        spans = []
        for i in g:
            b = laid[i]
            for u in b.face.ParameterRange[:2]:
                spans.append(b._at(u, 0.0).dot(ahead))
        length, middle = max(spans) - min(spans), (max(spans) + min(spans)) / 2.0
        lines = []
        for i in g:
            box, c = flats[i].BoundBox, flats[i].BoundBox.Center
            c = c + ahead * (middle - c.dot(ahead))
            reach = along * (box.DiagonalLength + 1.0)
            lines += Part.LineSegment(c - reach, c + reach).toShape().common(flats[i]).Edges
        out.append((lines, "up" if first.up else "down", math.degrees(length / first.neutral), first.inner,
                    [flats[i] for i in g]))
    return out


def _uneven(shape, laid, thickness, doubts):
    """([what is missing], [what is added]) laid flat: where a wall is not simply its outline through the whole sheet,
    as at a vent's ribs, a pocket or a cut at an angle. None when the part is more than its walls and bends."""
    walls = [w for w in laid.values() if isinstance(w, _Wall)]
    bends = [b for b in laid.values() if isinstance(b, _Bend)]
    plain = sum(w.face.Area for w in walls) * thickness + sum(b.volume(thickness) for b in bends)
    if abs(plain - shape.Volume) < 1e-3 + 1e-6 * plain and not any(w.slanted for w in walls):
        return (), ()
    found = _differences(shape, walls, bends, thickness, [b.solid(thickness) for b in bends], doubts)
    if found is None:       # a bend's longer side can hold two walls together
        longer = _longer(shape, walls, bends, thickness)
        found = _differences(shape, walls, bends, thickness, longer, doubts) if longer else None
    return found


def _balanced(piece, full, rest, lack):
    """True when the walls, less what they have more and with what they lack, are the piece: as much, at the same place.
    A cut can lose the wedges beside a slanted hole without an error; the hole is then as large as before, but upright."""
    parts = [(1, f) for f in full] + [(-1, s) for part in lack for s in part] + [(1, s) for s in rest] + \
        [(-1, s) for s in piece.Solids]
    middle = piece.BoundBox.Center
    near = 1e-3 + 1e-6 * piece.Volume
    off = sum(((s.CenterOfMass - middle) * (way * s.Volume) for way, s in parts), App.Vector())
    return abs(sum(way * s.Volume for way, s in parts)) < near and off.Length < near * max(1.0, piece.BoundBox.DiagonalLength / 10)


def _leaning(solids, up):
    """The area of the solids' faces that stand neither upright on the sheet nor level with it."""
    area = 0.0
    for f in (f for s in solids for f in s.Faces):
        kind, surface = f.Surface.TypeId, f.Surface
        if kind == "Part::GeomPlane":
            lean = 1e-6 < abs(surface.Axis.dot(up)) < 1 - 1e-9
        elif kind == "Part::GeomCylinder":
            lean = abs(surface.Axis.dot(up)) < 1 - 1e-9
        elif kind == "Part::GeomSurfaceOfExtrusion":
            lean = abs(surface.Direction.dot(up)) < 1 - 1e-9
        else:
            u0, u1, v0, v1 = f.ParameterRange
            lean = any(abs(f.normalAt(u0 + (u1 - u0) * a, v0 + (v1 - v0) * b).dot(up)) > 1e-4 for a in (.2, .5, .8) for b in (.2, .5, .8))
        area += f.Area if lean else 0.0
    return area


def _all_found(piece, ups, rest, lack):
    """Every leaning side of a hole or an edge has to be a side of something found. What _balanced asks can come out even
    when two or more holes that mirror each other are lost."""
    if any(abs(up.dot(ups[0])) < 1 - 1e-9 for up in ups):
        return True
    want = _leaning([piece], ups[0])
    return abs(_leaning(rest + [s for part in lack for s in part], ups[0]) - want) < 0.01 + 1e-4 * want


def _apart(piece, full, ups):
    """What a piece of the part has more than its walls, for each wall what it has more than the piece, and whether that
    adds up."""
    for tolerance in (0.0, 1e-6):       # an exact cut can miss that two of their sides are one plane
        rest = piece.cut(full, tolerance).Solids if tolerance else piece.cut(full).Solids
        lack = [(f.cut(piece, tolerance) if tolerance else f.cut(piece)).Solids for f in full]
        fits = all(s.isValid() and s.Volume < 0.999 * f.Volume for f, part in zip(full, lack) for s in part)
        rest, lack = [s for s in rest if s.Volume > 1e-3], [[s for s in part if s.Volume > 1e-3] for part in lack]
        even = _balanced(piece, full, rest, lack) and _all_found(piece, ups, rest, lack)
        if fits and even:
            break
    return rest, lack, even


def _differences(shape, walls, bends, thickness, bent, doubts):
    missing, added, rings = [], [], None
    for piece in (shape.cut(bent) if bent else shape).Solids:
        flat = [f for f in piece.Faces if f.Surface.TypeId == "Part::GeomPlane"]
        own = [w for w in walls if any(abs(f.Area - w.face.Area) < 1e-4
                                       and (f.CenterOfMass - w.face.CenterOfMass).Length < 1e-4 for f in flat)]
        size = sum(w.face.Area for w in own) * thickness
        if not own or abs(size - piece.Volume) < 1e-3 + 1e-6 * size and not any(w.slanted for w in own):
            continue
        full = [w.face.extrude(w.face.normalAt(0, 0) * -thickness) for w in own]
        if rings is None:       # a bend can be longer on the sheet's other side: that end of it is no part of a wall
            rings = [b.solid(thickness, shape.BoundBox.DiagonalLength) for b in bends]
        rest, lack, even = _apart(piece, full, [w.face.normalAt(0, 0) for w in own])
        if not even:
            doubts.append(piece)
        more = [s for s in rest if s.cut(rings).Volume > 1e-3] if rings else rest
        twice = size - sum(s.Volume for part in lack for s in part) + sum(s.Volume for s in rest) - piece.Volume
        if twice > 0.5 * min(f.Volume for f in full):
            return None         # the end of one wall counted as a wall too: it lies in the plane of the wall beside it
        if more and (any(not w.move.isSame(own[0].move, 1e-6) for w in own[1:])
                     or any(_bent(s, own[0].face.normalAt(0, 0), thickness) for s in more)):
            return None         # folded walls that run into each other, or a wall this side does not lead to
        missing += [_moved(s, w.move) for w, part in zip(own, lack) for s in part]
        added += [_moved(s, own[0].move) for s in more]
    return missing, added


def _longer(shape, walls, bends, thickness):
    """The bends as solids, each as long as the longer of its two sides, but without the walls beside them; None when
    all are as long on both."""
    rounds = [f for f in shape.Faces if f.Surface.TypeId == "Part::GeomCylinder"]
    past = [b.past(rounds, thickness) for b in bends]
    if not any(max(p) > 1e-4 for p in past):
        return None
    sheets = [w.face.extrude(w.face.normalAt(0, 0) * -thickness) for w in walls]
    out = []
    for b, (before, after) in zip(bends, past):
        solid = b.solid(thickness, before, after)
        beside = [s for s in sheets if s.BoundBox.intersect(solid.BoundBox)]
        out.append(solid.cut(beside) if beside else solid)
    return out


def _bent(solid, normal, thickness):
    """True when a bend of the sheet is in solid: two round faces on one axis along the wall, a thickness apart."""
    rounds = [f.Surface for f in solid.Faces if f.Surface.TypeId == "Part::GeomCylinder"
              and abs(f.Surface.Axis.dot(normal)) < 1e-6]
    for i, a in enumerate(rounds):
        for b in rounds[i + 1:]:
            d = b.Center - a.Center
            if abs(abs(a.Radius - b.Radius) - thickness) < 1e-5 and abs(abs(a.Axis.dot(b.Axis)) - 1) < 1e-9 \
                    and (d - a.Axis * d.dot(a.Axis)).Length < 1e-5:
                return True
    return False


def _part(shape, laid, flats):
    """Two bends whose ends meet at a corner, each cut at an angle, can overlap when flat: the outside of the sheet is
    longer there than the line that keeps its length. Both are laid out along that line instead."""
    bends = [i for i, how in laid.items() if isinstance(how, _Bend)]
    for n, i in enumerate(bends):
        for j in bends[n + 1:]:
            if flats[i].BoundBox.intersect(flats[j].BoundBox) and flats[i].common(flats[j]).Area > 1e-6:
                for k in (i, j):
                    if not laid[k].slants:
                        laid[k].find_slants(shape)
                        flats[k] = laid[k].flat()


def _moved(shape, move):
    out = shape.copy()
    out.Placement = move.multiply(out.Placement)
    return out


def unroll(shape, index, thickness, k_of):
    """(faces laid flat on the plane of face number index (from 0), straight edges of the rim laid flat, bends, uneven,
    the pieces whose uneven parts don't add up) of a bent sheet, or None when that side of it is not made of flat walls and round bends alone.
    k_of(round face, inner radius) gives the K-Factor; a bend is (fold lines, "up"/"down" seen from the fixed face,
    angle in degrees, inner radius, its faces laid flat)."""
    found = _lay(shape, index, thickness, k_of)
    if found is None:
        return None
    laid, rim = found
    flats, up = {i: how.flat() for i, how in laid.items()}, shape.Faces[index].normalAt(0, 0)
    _part(shape, laid, flats)
    for f in flats.values():
        if f.normalAt(0, 0).dot(up) < 0:        # faces join into one only when all look the same way
            f.reverse()
    sides = [Part.LineSegment(*(laid[i].place(v.Point) for v in e.Vertexes)).toShape()
             for i, e in rim if e.Curve.TypeId == "Part::GeomLine" and len(e.Vertexes) == 2]
    doubts = []
    more = _uneven(shape, laid, thickness, doubts)
    return None if more is None else (list(flats.values()), sides, _bends(laid, flats), more, doubts)
