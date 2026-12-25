# SPDX-License-Identifier: LGPL-2.1-or-later
"""Extruded and Revolved Surface, Up To Surface and Offset From Surface: every point of the profile stops at the picked face.

A revolve worked out one angle, for the middle of the profile, and ended flat there; an extrude up to a round face was cut
with a solid made by dragging that face along, which is no proper solid when the face runs all round.

Here the surface is made a little longer than needed, split at the face (made wider first, when it is a plane, a cylinder or
a ball), and the pieces before the face are kept. When a point of the profile never gets to the face, the feature says so.
"""
import math

import FreeCAD as App
import Part

V = App.Vector
FULL = 2.0 * math.pi
TINY = 1e-6
CROSS = "The %s does not meet the surface with its whole profile. Change the profile or pick another surface."


def _samples(wires, many=12):
    """Points along the profile, none of them at a corner."""
    out = []
    for w in wires:
        for e in w.Edges:
            n = 3 if e.Curve.TypeId == "Part::GeomLine" else many
            out += [e.valueAt(e.getParameterByLength((i + 0.5) * e.Length / n)) for i in range(n)]
            out += [e.valueAt(e.getParameterByLength(0.002 * e.Length)), e.valueAt(e.getParameterByLength(0.998 * e.Length))]
    return out


def _wide(face, near, size):
    """The face as wide as size around the point near; the face itself when it is of another kind."""
    surface = face.Surface
    kind = surface.TypeId
    if kind == "Part::GeomPlane":
        n = V(surface.Axis)
        o = near - n * (near - surface.Position).dot(n)
        return Part.Plane(o, n).toShape(-size, size, -size, size)
    if kind == "Part::GeomCylinder":
        axis, base = V(surface.Axis), V(surface.Center)
        at = (near - base).dot(axis)
        tube = Part.makeCylinder(surface.Radius, 2.0 * size, base + axis * (at - size), axis)
        return next(f for f in tube.Faces if f.Surface.TypeId == kind)
    if kind in ("Part::GeomSphere", "Part::GeomToroid"):
        return surface.toShape()
    return face


def _on(face, p):
    return face.distToShape(Part.Vertex(p))[0] < 1e-5


def _pieces(faces, tool):
    """The faces, divided by the face tool."""
    made = faces[0].generalFuse(faces[1:] + [tool])[1]
    return [f for pieces in made[:len(faces)] for piece in pieces for f in piece.Faces]


def _inside(face):
    """A point of the face that is not on its edge."""
    p = face.CenterOfMass
    u, v = face.Surface.parameter(p)
    q = face.valueAt(u, v)
    if face.isInside(q, 1e-7, False):
        return q
    points, threes = face.tessellate(max(1e-3, 0.02 * face.BoundBox.DiagonalLength))
    corners = max(threes, key=lambda t: (points[t[1]] - points[t[0]]).cross(points[t[2]] - points[t[0]]).Length)
    u, v = face.Surface.parameter((points[corners[0]] + points[corners[1]] + points[corners[2]]) * (1.0 / 3.0))
    return face.valueAt(u, v)


# --------------------------------------------------------------------------- Extruded Surface
def _hits(face, p, d, size):
    """How far p goes along d to each place where it crosses the face, in order."""
    line = Part.makeLine(p + d * 1e-6, p + d * size)
    return sorted((v.Point - p).dot(d) for v in face.section(line).Vertexes)


def _resized(face, by):
    """A whole cylinder or ball with another radius."""
    surface = face.Surface.copy()
    if surface.Radius + by < 1e-6:
        raise ValueError("The extrusion does not reach the offset surface.")
    surface.Radius += by
    u0, u1, v0, v1 = face.ParameterRange
    return surface.toShape(u0, u1, v0, v1)


def _half(face, d, enters):
    """The side of a whole cylinder or ball on which a line along d comes in (enters), or goes out."""
    surface = face.Surface
    box = face.BoundBox
    size = 2.0 * box.DiagonalLength + 1.0
    way = V(d)
    if surface.TypeId == "Part::GeomCylinder":
        way = way - surface.Axis * way.dot(surface.Axis)
        if way.Length < 1e-9:
            return None
    way.normalize()
    if enters:
        way = way * -1.0
    block = Part.Plane(V(surface.Center), way).toShape(-size, size, -size, size).extrude(way * size)
    halves = face.common(block).Faces
    return halves[0] if len(halves) == 1 else Part.makeShell(halves) if halves else None


def extruded(wires, d, face, offset, translate, sweep, used):
    """The faces of the extrusion of wires along d up to the face, less the offset (past it when below 0).
    sweep(length): the faces of the extrusion over a length. used["stop"] gets the surface that stops it,
    used["far"] the length the faces were cut from and used["walls"](length) makes them from another length."""
    ref = Part.Compound(wires)
    points = _samples(wires)
    middle = ref.BoundBox.Center
    size = 4.0 * (ref.BoundBox.DiagonalLength + abs(offset) + face.distToShape(ref)[0]) + 10.0
    if face.BoundBox.DiagonalLength < 1e4:
        size += 4.0 * (face.BoundBox.DiagonalLength + (face.BoundBox.Center - middle).Length)
    kind = face.Surface.TypeId
    wide = _wide(face, middle, size) if kind in ("Part::GeomPlane", "Part::GeomCylinder", "Part::GeomSphere") else face
    # where the profile gets to the picked face, else to what it is made wider to
    start = _first(points, d, face, size) or (_first(points, d, wide, size) if wide is not face else None)
    if start is None:
        raise ValueError("The extrusion does not reach the surface.")
    sheet = wide
    if wide is not face and kind != "Part::GeomPlane":
        outward = start[0] + d * start[1] - V(face.Surface.Center)
        if kind == "Part::GeomCylinder":
            outward = outward - face.Surface.Axis * outward.dot(face.Surface.Axis)
        enters = outward.dot(d) < 0
        if offset and not translate:
            wide = _resized(wide, offset if enters else -offset)
            offset = 0
        sheet = _half(wide, d, enters)
        if sheet is None:
            raise ValueError("The extrusion does not reach the surface.")
    if offset and translate:
        sheet = sheet.translated(-d * offset)
    elif offset:
        found = []
        for side in (offset, -offset):
            try:
                moved = sheet.translated(sheet.Surface.Axis * side) if kind == "Part::GeomPlane" else sheet.makeOffsetShape(side, 1e-6)
                first = _first(points, d, moved, size)
                if first and (first[1] < start[1]) == (offset > 0):
                    found.append(moved)
            except Exception:                       # further than its radius: nothing is left of it
                continue
        if not found:
            raise ValueError("The extrusion does not reach the offset surface.")
        sheet = found[0]
    used["stop"] = sheet
    stops = [_hits(sheet, p, d, size) for p in points]
    if not all(stops):
        raise ValueError(CROSS % "extrusion")
    far, error = max(h[0] for h in stops), None
    # with draft a wall can stop later than straight up; much longer than needed it could close up
    used["walls"] = lambda length: kept(sweep(length), sheet, wires)
    for length in (far * 1.02 + 0.01, far * 1.15 + 0.1, far * 1.5 + 0.1 * ref.BoundBox.DiagonalLength, far * 3.0 + ref.BoundBox.DiagonalLength):
        try:
            faces = used["walls"](length)
            used["far"] = length
            return faces
        except ValueError as problem:
            error = error or problem
    raise error


def _flat(edges):
    """Whether the edges lie in one plane."""
    points = [e.valueAt(e.FirstParameter + t * (e.LastParameter - e.FirstParameter)) for e in edges for t in (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)]
    origin = max(points, key=lambda p: (p - points[0]).Length)
    along = points[0] - origin
    n = max((along.cross(p - origin) for p in points), key=lambda x: x.Length)
    return n.Length < 1e-12 or all(abs((p - origin).dot(n / n.Length)) < 1e-6 for p in points)


def _filled(edges):
    """The flat faces inside the closed loops of the edges, without the holes."""
    loops = [Part.Wire(es) for es in Part.sortEdges(edges)]
    return Part.makeFace(loops, "Part::FaceMakerBullseye").Faces if loops and all(w.isClosed() for w in loops) else []


def _open_edges(faces):
    """The edges of the faces that belong to one of them only (a cylinder's seam is no open edge)."""
    out = []
    for f in faces:
        for e in Part.Shell([f]).getFreeEdges().Edges:
            twin = next((o for o in out if _same_line(o, e)), None)
            if twin is None:
                out.append(e)
            else:
                out.remove(twin)
    return out


def _at(edge, part):
    """The point after this part (0 to 1) of the edge's length."""
    return edge.valueAt(edge.getParameterByLength(edge.Length * part))


def _same_line(a, b):
    if abs(a.Length - b.Length) > 1e-5:
        return False
    return (a.CenterOfMass - b.CenterOfMass).Length < 1e-5 and any(
        all((_at(a, t) - _at(b, 1 - t if turned else t)).Length < 1e-5 for t in (0.0, 0.3, 0.7, 1.0)) for turned in (False, True))


def capped(faces, wires, d, used, sweep, drafted):
    """The faces of one direction of an extrusion with the ones that close its far end (Cap end).
    used["stop"]: the surface or body that ended it (none: a flat end); sweep(length): its walls over a length.
    The drafted wall of an arc or a curve depends a little on that length (used["far"]): the walls are made again
    when the end needs a longer one, or a gap would stay open between them."""
    ref = Part.Compound(wires)

    def closing(made, length):
        """All the faces, when no edge is left open but the profile's own."""
        walls = faces
        if drafted and length is not None and length != used.get("far") and "walls" in used:
            walls = used["walls"](length)
        made = [_sound(f) for f in made]
        done = Part.Compound(walls + made)
        done.sewShape(1e-6)
        rest = [e for part in done.Shells or done.Faces for e in Part.Shell(part.Faces).getFreeEdges().Edges]
        return walls + made if made and not _off(rest, ref) else None

    ends = _off(_open_edges(faces), ref)
    try:
        done = closing(_filled(ends), None) if ends and _flat(ends) else \
            _cap_on(ends, wires, d, used.get("stop"), sweep, drafted, used.get("far"), closing)
    except Exception as problem:
        raise ValueError("The end of the extrusion could not be closed: clear Cap end.") from problem
    if not done:
        raise ValueError("The end of the extrusion could not be closed: clear Cap end.")
    return done


def _off(edges, ref):
    """The edges that are not part of the profile."""
    return [e for e in edges if any(ref.distToShape(Part.Vertex(_at(e, t)))[0] > 1e-5 for t in (0.0, 0.3, 0.7))]


def _sound(face):
    """The face, put right when a cut left its outline the wrong way round."""
    if face.isValid():
        return face
    new = face.copy()
    new.validate()
    return new if new.isValid() and abs(new.Area - face.Area) < 1e-3 * face.Area + 1e-6 else face


def _cap_on(ends, wires, d, stop, sweep, drafted, cut_from, closing):
    """The parts of the surface or body in the way that lie inside the extrusion, with its walls.
    cut_from: the length the faces were cut from, tried first; closing(faces, length): the whole, or None."""
    points = [v.Point for e in ends for v in e.Vertexes] + [_at(e, 0.5) for e in ends]
    foot, top = min(v.Point.dot(d) for w in wires for v in w.Vertexes), max(p.dot(d) for p in points)
    if drafted or _flat([e for w in wires for e in w.Edges]):
        ground = _filled([e for w in wires for e in w.Edges])
        length = top - foot
        lengths = [length * (1.0 + more) + 0.01 for more in (0.02, 0.05, 0.1, 0.3, 1.0, 3.0)]    # (the end can rise above its edge, like a dome)
        if drafted and cut_from:
            lengths = [cut_from] + [x for x in lengths if x > cut_from]
        for length in lengths:
            try:
                walls = sweep(length)
            except ValueError:                          # a draft that closes up further on
                break
            far = [e for e in _open_edges(walls) if not any(_same_line(e, o) for w in wires for o in w.Edges)]
            roof = _filled(far)
            made = _stopped(_solid(ground + walls + roof), stop, ground, roof)
            done = closing(made, length) if made else None
            if done:
                return done
        return None
    # a start that is not flat: straight walls from a flat outline further back
    size = 10.0 * (top - foot + Part.Compound(wires).BoundBox.DiagonalLength)
    back = Part.Plane(d * (foot - 1.0) + (wires[0].Vertexes[0].Point - d * wires[0].Vertexes[0].Point.dot(d)), d).toShape(-size, size, -size, size)
    outline = [e for w in wires for e in back.makeParallelProjection(w, d).Edges]
    ground = _filled(outline)
    body = Part.Compound([f.extrude(d * (top - foot + 2.0)) for f in ground])
    return closing([f for f in stop.common(body).Faces if _bounded(f, ends)], None)


def _bounded(face, ends):
    """Whether the face reaches the open end (the same surface can come through the walls again elsewhere)."""
    ring = Part.Compound(ends)
    return any(ring.distToShape(Part.Vertex(_at(e, 0.5)))[0] < 1e-5 for e in face.Edges if e.Length > 1e-6)


def _solid(faces):
    shell = Part.Compound(faces)
    shell.sewShape(1e-6)
    solids = []
    for s in shell.Shells:
        if not s.isClosed():
            raise ValueError("open")
        solids.append(Part.Solid(s))
    return solids


def _stopped(solids, stop, ground, roof):
    """The faces of the stop that close the parts of the solids standing on the ground. None when the solids are
    too short: such a part gets to the roof."""
    floor, top, out = Part.Compound(ground), Part.Compound(roof), []
    for solid in solids:
        solid.fix(1e-7, 1e-7, 1e-7)
        pieces = solid.cut(stop).Solids if stop.Solids else solid.generalFuse([stop])[0].Solids
        for piece in pieces:
            if not any(floor.distToShape(Part.Vertex(_inside(f)))[0] < 1e-6 for f in piece.Faces):
                continue
            for f in piece.Faces:
                q = Part.Vertex(_inside(f))
                if top.distToShape(q)[0] < 1e-7:
                    return []
                if stop.distToShape(q)[0] < 1e-6 and floor.distToShape(q)[0] > 1e-6 and not any(o.distToShape(q)[0] < 1e-7 for o in solid.Faces):
                    out.append(f)
    return out


def lengths_to(wires, d, body, size):
    """Lengths to try for a drafted extrusion up to a body: a wall can get there later than straight up, but much
    longer than needed the walls could close up."""
    stops = [_hits(body, p, d, size) for p in _samples(wires)]
    if not all(stops):
        raise ValueError(CROSS.replace("surface", "body") % "extrusion")
    far = max(h[0] for h in stops)
    return [far * more + 0.01 for more in (1.02, 1.15, 1.5, 3.0)]


def _first(points, d, face, size):
    """(the point that gets to the face first, how far it goes), or None."""
    found = [(p, hits[0]) for p, hits in ((p, _hits(face, p, d, size)) for p in points) if hits]
    return min(found, key=lambda row: row[1], default=None)


def kept(faces, sheet, wires):
    """The parts of the faces from the profile to the sheet. None of them may get to the far end."""
    lines = [e for w in wires for e in w.Edges]
    ref = Part.Compound(wires)
    ends = [e for f in faces for e in f.Edges if all(ref.distToShape(Part.Vertex(v.Point))[0] > 1e-6 for v in e.Vertexes)]
    out = [piece for piece in _pieces(faces, sheet) if any(_along(e, piece) for e in lines)]
    if not out or any(_along(e, piece) for piece in out for e in ends):
        raise ValueError(CROSS % "extrusion")
    return out


def _along(line, face):
    """Whether the face stands on a part of the line of the profile."""
    return any(all(line.distToShape(Part.Vertex(e.valueAt(e.FirstParameter + t * (e.LastParameter - e.FirstParameter))))[0] < 1e-5
                   for t in (0.1, 0.35, 0.6, 0.9)) for e in face.Edges if e.Length > 1e-6)


# --------------------------------------------------------------------------- draft
CLOSES = "With this draft the walls no longer meet at the end of the extrusion. Use a smaller angle."


class _Side:
    """One edge of a flat profile and the line it becomes when it moves by a distance to one side."""

    def __init__(self, edge, start, up, by):
        t0, t1 = edge.FirstParameter, edge.LastParameter
        if (edge.valueAt(t1) - start).Length < (edge.valueAt(t0) - start).Length and not edge.isClosed():
            t0, t1 = t1, t0
        self.edge, self.up, self.by, self.t = edge, up, by, (t0, t1)
        self.ways = [self.way(t0), self.way(t1)]
        self.corners = [edge.valueAt(t0) + self.side(0) * by, edge.valueAt(t1) + self.side(1) * by]
        self.centre = V(edge.Curve.Center) if edge.Curve.TypeId == "Part::GeomCircle" else None
        self.straight = edge.Curve.TypeId == "Part::GeomLine"
        if self.centre is not None:
            out = edge.valueAt(t0) - self.centre
            self.radius = out.Length + by * (1.0 if self.side(0).dot(out) > 0 else -1.0)
            if self.radius < 1e-6:
                raise ValueError(CLOSES)

    def way(self, t):
        return self.edge.tangentAt(t) * (1.0 if self.t[1] > self.t[0] else -1.0)

    def side(self, end):
        return self.up.cross(self.ways[end]).normalize()

    def track(self, size):
        """The moved line, longer than the edge."""
        if self.centre is not None:
            return Part.makeCircle(self.radius, self.centre, self.up)
        a, b = self.corners
        if self.straight:
            return Part.makeLine(a - self.ways[0] * size, b + self.ways[1] * size)
        return Part.Compound([Part.makeLine(a - self.ways[0] * size, a), self.curve(self.points(*self.t)),
                              Part.makeLine(b, b + self.ways[1] * size)])

    def points(self, t0, t1, many=60):
        out = []
        for k in range(many + 1):
            t = t0 + (t1 - t0) * k / many
            out.append(self.edge.valueAt(t) + self.up.cross(self.way(t)).normalize() * self.by)
        return out

    def moved(self, t):
        """The point of the moved line at t; before and after the edge it goes on straight."""
        at = min(max(t, min(self.t)), max(self.t))
        q = self.edge.valueAt(at) + self.up.cross(self.way(at)).normalize() * self.by
        return q + self.speed(at) * (t - at) if t != at else q

    def speed(self, t):
        """How the moved line runs at t."""
        first, second = self.edge.derivative1At(t), self.edge.derivative2At(t)
        turn = first.cross(second).dot(self.up) / first.Length ** 3 * (1.0 if self.t[1] > self.t[0] else -1.0)
        return first * (1.0 - turn * self.by)

    def place(self, end, corner):
        """Where on the moved line the corner lies: past the edge's end, or cut back."""
        t, other = self.t[end], self.t[1 - end]
        run = self.speed(t)
        ahead = (corner - self.moved(t)).dot(run) / run.dot(run) if run.Length > 1e-9 else 0.0
        if ahead * (t - other) > 0 and (self.moved(t + ahead) - corner).Length < 1e-5:
            return t + ahead
        step = (other - t) / 60.0
        near = min(range(61), key=lambda k: (self.moved(t + k * step) - corner).Length)
        low, high = t + max(0, near - 1) * step, t + min(60, near + 1) * step
        for _ in range(60):
            a, b = low + (high - low) / 3.0, high - (high - low) / 3.0
            if (self.moved(a) - corner).Length < (self.moved(b) - corner).Length:
                high = b
            else:
                low = a
        return 0.5 * (low + high)

    def fitted(self, a, b, many=60):
        """Points of the moved line from corner a to corner b, each beside the edge's own point at its parameter
        (but near a corner that was cut back or made longer), and these parameters."""
        t0, t1 = self.t
        whole = t1 - t0
        more = [0.0 if (corner - self.moved(t)).Length < 1e-7 else self.place(end, corner) - t
                for end, corner, t in ((0, a, t0), (1, b, t1))]
        if (whole + more[1] - more[0]) * whole < 1e-9 * whole * whole:
            raise ValueError(CLOSES)
        wide = [min(1.0, 4.0 * abs(m / whole)) for m in more]
        even = max(wide) >= 1.0

        def fades(s, w):
            return 1.0 - s if even else (1.0 - s / w) ** 3 if s < w else 0.0

        points, places = [], []
        for k in range(many + 1):
            s = k / many
            t = t0 + s * whole
            q = t + (more[0] * fades(s, wide[0]) if more[0] else 0.0) + (more[1] * fades(1.0 - s, wide[1]) if more[1] else 0.0)
            points.append(self.moved(q))
            places.append(t)
        if not self.edge.isClosed():
            points[0], points[-1] = a, b
        return (points, places) if whole > 0 else (points[::-1], places[::-1])

    @staticmethod
    def curve(points):
        line = Part.BSplineCurve()
        ring = (points[0] - points[-1]).Length < 1e-7
        line.interpolate(points[:-1] if ring else points, PeriodicFlag=ring)
        return line.toShape()

    def row(self, top):
        """Points along the wall's upper edge, the way the profile runs."""
        t0, t1 = top.FirstParameter, top.LastParameter
        many = 1 if self.straight else 90
        out = [top.valueAt(t0 + (t1 - t0) * k / many) for k in range(many + 1)]
        return out if self.straight or self.t[1] > self.t[0] else out[::-1]

    def wall(self, up_by):
        """(the wall, its upper edge) between the edge and the moved line, up_by higher."""
        a, b = self.corners
        p, q = self.edge.valueAt(self.t[0]), self.edge.valueAt(self.t[1])
        if self.straight:
            if (b - a).dot(q - p) < 1e-9:
                raise ValueError(CLOSES)
            return Part.Face(Part.makePolygon([p, q, b + up_by, a + up_by, p])), Part.makeLine(a + up_by, b + up_by)
        if self.centre is not None:
            ring = Part.Circle(self.centre, V(self.edge.Curve.Axis), self.radius)
            ring.XAxis = self.edge.Curve.XAxis
            t0, t1 = self.t
            if not self.edge.isClosed():
                now = [ring.parameter(a), ring.parameter(b)]
                now = [was + (t - was + math.pi) % FULL - math.pi for t, was in zip(now, self.t)]
                if (now[1] - now[0]) * (t1 - t0) < 1e-12:
                    raise ValueError(CLOSES)
                t0, t1 = now
            top = ring.toShape(min(t0, t1), max(t0, t1))
        else:
            points, places = self.fitted(a, b)
            top = Part.BSplineCurve()
            if self.edge.isClosed():
                top.interpolate(points[:-1], PeriodicFlag=True, Parameters=places)
            else:
                top.interpolate(points, Parameters=places)
            top = top.toShape()
        top.translate(up_by)
        return Part.makeRuledSurface(self.edge, top), top


def _within(a, b):
    """Whether the closed flat line a lies inside the closed flat line b."""
    return Part.Face(Part.Wire(Part.sortEdges(b.Edges)[0])).isInside(a.Edges[0].valueAt(a.Edges[0].FirstParameter), 1e-6, True)


def _crosses(row, up):
    """Whether a flat line through these points crosses itself."""
    x = (row[len(row) // 2] - row[0]).cross(up)
    if x.Length < 1e-9:
        x = (row[1] - row[0]).cross(up)
    x.normalize()
    y = up.cross(x)
    flat = [(p.dot(x), p.dot(y)) for p in row]
    parts = [(min(a[0], b[0]), max(a[0], b[0]), min(a[1], b[1]), max(a[1], b[1]), a, b) for a, b in zip(flat, flat[1:])]

    def left(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    ring = (row[0] - row[-1]).Length < 1e-5
    for i, (x0, x1, y0, y1, a, b) in enumerate(parts):
        for u0, u1, v0, v1, c, e in parts[i + 2:-1 if ring and i == 0 else None]:
            if u0 <= x1 and x0 <= u1 and v0 <= y1 and y0 <= v1 and left(a, b, c) * left(a, b, e) < -1e-16 and left(c, e, a) * left(c, e, b) < -1e-16:
                return True
    return False


def drafted(wire, d, length, by, up, before):
    """The walls of a flat profile extruded along d, leaning so that the far end lies by to the left of the profile, seen
    against up. Sharp corners stay sharp. before: the upper outlines of the profile's other wires, this one is added."""
    edges, corners = wire.OrderedEdges, wire.OrderedVertexes
    closed = wire.isClosed()
    sides = [_Side(e, corners[i].Point, up, by) for i, e in enumerate(edges)]
    size = 20.0 * abs(by) + wire.BoundBox.DiagonalLength
    for i, one in enumerate(sides):
        if len(sides) == 1 or i == len(sides) - 1 and not closed:
            break
        other = sides[(i + 1) % len(sides)]
        if one.ways[1].cross(other.ways[0]).Length < 1e-6 and one.ways[1].dot(other.ways[0]) > 0:
            continue
        gap, found, _info = one.track(size).distToShape(other.track(size))
        if gap > 1e-6:
            raise ValueError(CLOSES)
        near = corners[(i + 1) % len(corners)].Point
        one.corners[1] = other.corners[0] = min((row[0] for row in found), key=lambda q: (q - near).Length)
    made = [side.wall(d * length) for side in sides]
    tops = [top for _wall, top in made]
    if len(tops) <= 60:
        for i, one in enumerate(tops):
            for k in range(i + 2, len(tops) - (1 if closed and i == 0 else 0)):
                if one.BoundBox.intersect(tops[k].BoundBox) and one.distToShape(tops[k])[0] < 1e-7:
                    raise ValueError(CLOSES)
    rows = [[]] * len(tops) if all(side.straight for side in sides) else [side.row(top) for side, top in zip(sides, tops)]
    for i, side in enumerate(sides):
        nexts = [(i + 1) % len(rows)] if len(rows) > 1 and (closed or i + 1 < len(rows)) else []
        if any(_crosses(row, up) for row in [rows[i]] + [rows[i] + rows[k][1:] for k in nexts] if len(row) > 3):
            raise ValueError(CLOSES)
    outline = Part.Compound(tops)
    for other, base in before:
        if outline.distToShape(other)[0] < 1e-7:                    # a hole grown into the outline
            raise ValueError(CLOSES)
        if closed and base.isClosed() and (_within(outline, other), _within(other, outline)) != (_within(wire, base), _within(base, wire)):
            raise ValueError(CLOSES)                                # a hole grown past it
    before.append((outline, wire))
    return [wall for wall, _top in made]


def flat_normal(wire, d):
    """The normal of the wire's plane, on the side d points to; for one straight line, which has no plane, d."""
    plane = wire.findPlane()
    if len(wire.Edges) == 1 and wire.Edges[0].Curve.TypeId == "Part::GeomLine":
        return V(d)
    if plane is None:
        raise ValueError("Draft: the open profile is not flat." if not wire.isClosed() else "Draft: the profile is not flat.")
    n = V(plane.Axis).normalize()
    if abs(n.dot(d)) < 1e-9:
        raise ValueError("Draft: the profile runs along the extrude direction.")
    return n if n.dot(d) > 0 else -n


def left_of(wire, up):
    """1.0 when the inside of a closed flat wire is at the left of its way round, seen against up, else -1.0."""
    points = []
    for e, v in zip(wire.OrderedEdges, wire.OrderedVertexes):
        run = e.discretize(9)
        points += run if (run[0] - v.Point).Length <= (run[-1] - v.Point).Length else run[::-1]
    total = V()
    for p, q in zip(points, points[1:] + points[:1]):
        total += (p - points[0]).cross(q - points[0])
    return 1.0 if total.dot(up) > 0 else -1.0


# --------------------------------------------------------------------------- Revolved Surface
class Turn:
    """The profile going round the axis (base, d) up to a face, less the offset (past it when below 0)."""

    def __init__(self, wires, base, d, face, offset):
        self.wires, self.base, self.d = wires, V(base), V(d)
        self.points = [p for p in _samples(wires) if self.radius(p) > 1e-6]
        ref = Part.Compound(wires)
        reach = 2.0 * max(self.radius(p) for p in self.points)
        self.size = 2.0 * (reach + ref.BoundBox.DiagonalLength + (ref.BoundBox.Center - self.base).Length) + abs(offset) + 10.0
        middle = self._middle(ref)
        if self.radius(middle) < 1e-9:
            raise ValueError("The profile's center is on the axis.")
        near = self.foot(middle)
        self.sheet = _wide(face, near, self.size)
        self.free = self.sheet is not face          # (made wider: whatever it meets counts)
        self.start = next((a for a in self.crossings(middle, face.Surface) if _on(face, self.at(middle, a))), None)
        if self.start is None and self.free:
            self.start = min(self.crossings(middle, self.sheet.Surface), default=None,
                             key=lambda a: face.distToShape(Part.Vertex(self.at(middle, a)))[0])
        if self.start is None:
            raise ValueError("The revolve does not reach the surface.")
        q = self.at(middle, self.start)
        going = self.going(self.sheet.Surface, q)
        if abs(going) < 1e-9:
            raise ValueError(CROSS % "revolve")
        self.enters = going > 0
        if offset:
            out = self.normal(self.sheet.Surface, q)
            self.move(out * (-1.0 if going > 0 else 1.0) * offset, q, abs(offset))
            self.start = self.met(middle)
            if self.start is None:
                raise ValueError("The revolve does not reach the offset surface.")
        self.stops = [self.met(p) for p in self.points]
        if None in self.stops:
            raise ValueError(CROSS % "revolve")
        if self.free and self.sheet.Surface.TypeId != "Part::GeomPlane" and \
                len({self.passed(p, a) for p, a in zip(self.points + [middle], self.stops + [self.start])}) > 1:
            raise ValueError(CROSS % "revolve")         # the profile itself stands partly in the cylinder or ball
        self.flat = max(self.stops) - min(self.stops) < 1e-7        # the whole profile stops at one angle
        self.angle = math.degrees(max(self.stops))

    def _middle(self, ref):
        from . import surfacepms
        return surfacepms._centre(ref)

    def foot(self, p):
        return self.base + self.d * (p - self.base).dot(self.d)

    def radius(self, p):
        return (p - self.foot(p)).Length

    def at(self, p, angle):
        foot = self.foot(p)
        out = p - foot
        return foot + out * math.cos(angle) + self.d.cross(out) * math.sin(angle)

    @staticmethod
    def normal(surface, q):
        return V(surface.Axis) if surface.TypeId == "Part::GeomPlane" else V(surface.normal(*surface.parameter(q)))

    def going(self, surface, q):
        """How fast the turn goes along the surface's normal at q."""
        return self.normal(surface, q).dot(self.d.cross(q - self.foot(q)))

    def move(self, by, q, distance):
        """The sheet moved by a distance, square to itself: at q by the vector by."""
        if self.sheet.Surface.TypeId == "Part::GeomPlane":
            self.sheet = self.sheet.translated(by).Faces[0]
            return
        for side in (distance, -distance):
            try:
                sheet = self.sheet.makeOffsetShape(side, 1e-6).Faces[0]
                if (sheet.Surface.value(*sheet.Surface.parameter(q + by)) - q - by).Length < 1e-4:
                    self.sheet = sheet
                    return
            except Exception:           # further than its radius: nothing is left of it
                continue
        raise ValueError("The revolve does not reach the offset surface.")

    def crossings(self, p, surface):
        """The angles at which p crosses the surface, in order."""
        foot = self.foot(p)
        out = p - foot
        r, side = out.Length, self.d.cross(out)
        if surface.TypeId == "Part::GeomPlane":
            n = surface.Axis
            a, b, c = n.dot(out), n.dot(side), (surface.Position - foot).dot(n)
            size = math.hypot(a, b)
            if size < 1e-9 or abs(c) > size:
                return []
            middle, half = math.atan2(b, a), math.acos(c / size)
            angles = [middle - half, middle + half]
        else:
            found = Part.Circle(foot, self.d, r).intersectCS(surface)
            points = [V(q.X, q.Y, q.Z) for q in (found[0] if found else [])]
            angles = [math.atan2((q - foot).dot(side), (q - foot).dot(out)) for q in points]
        return [a for a in sorted(a % FULL for a in angles) if 1e-7 < a < FULL - 1e-7]

    def passed(self, p, angle):
        """How often p has crossed the sheet before the angle."""
        return sum(a < angle - 1e-7 for a in self.crossings(p, self.sheet.Surface))

    def met(self, p):
        """The angle at which p stops: where it crosses the sheet the same way round as the middle does, next to it."""
        found = [a for a in self.crossings(p, self.sheet.Surface) if abs(a - self.start) < 0.5 * math.pi and
                 (self.going(self.sheet.Surface, self.at(p, a)) > 0) == self.enters and
                 (self.free or _on(self.sheet, self.at(p, a)))]
        return min(found, key=lambda a: abs(a - self.start)) if found else None

    def faces(self):
        """The revolved faces, from the profile to the sheet."""
        far, spread = max(self.stops), max(self.stops) - min(self.stops)
        angle = min(far + 0.1 * spread + 0.05, 0.5 * (far + FULL))
        made = [f for w in self.wires for f in w.revolve(self.base, self.d, math.degrees(angle)).Faces]
        ends = [Part.Compound(self.wires), Part.Compound(self.wires)]
        ends[1].rotate(self.base, self.d, math.degrees(angle))
        out = []
        for piece in _pieces(made, self.sheet):
            if all(any(_along(e, piece) for e in end.Edges) for end in ends):       # past the edge of the surface
                raise ValueError(CROSS % "revolve")
            q = _inside(piece)
            p = self.source(q)
            stop = self.met(p) if p is not None else None
            if stop is None:
                raise ValueError(CROSS % "revolve")
            if self.turned(p, q) < stop:
                out.append(piece)
        if not out:
            raise ValueError(CROSS % "revolve")
        return out

    def source(self, q):
        """The point of the profile that gets to q."""
        foot = self.foot(q)
        ring = Part.makeCircle((q - foot).Length, foot, self.d)
        return min((w.distToShape(ring) for w in self.wires), key=lambda row: row[0])[1][0][0]

    def turned(self, p, q):
        out = p - self.foot(p)
        to = q - self.foot(q)
        return math.atan2(self.d.dot(out.cross(to)), out.dot(to)) % FULL
