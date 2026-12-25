# SPDX-License-Identifier: LGPL-2.1-or-later
"""The names of a Shell's faces, from the part's own faces and nothing else.

A sketch, a fillet or a mate holds a face by the name FreeCAD gave it, and that name says how the face was made. So a Shell
that a second FreeCAD had made (shelltrial) had to be made once more here, only for its names: the person waited twice. Here
the names are given afterwards, from where each face lies: on a face of the part (the outside, the rim), or one wall away from
a face, an edge or a corner of it (the inside). It doesn't matter then which way the Shell was made, or where.

Only for a Shell made from now on (multishell: NamedByFace); one from an older file keeps the names its later features hold."""
import itertools

import FreeCAD as App

SWITCH = "ShellNamesByFace"     # Mod/FreeWorks: off = a new Shell has FreeCAD's own names, and a slow one is made twice
OP = "SHL"
NEAR = 1e-6
SPOTS = 5


def on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)
    except Exception:
        return False


def _spots(face, rows=(1, 3, 5, 9, 17, 33), most=SPOTS):
    """Some points inside the face."""
    u0, u1, v0, v1 = face.ParameterRange
    for n in rows:
        found = [(u0 + (u1 - u0) * (i + 0.5) / n, v0 + (v1 - v0) * (k + 0.5) / n) for i in range(n) for k in range(n)]
        found = [p for p in found if face.isPartOfDomain(*p)]
        if found:
            step = max(1, len(found) // most)
            return [face.valueAt(*p) for p in found[::step][:most]]
    return _narrow(face, most) or [face.CenterOfMass]


def _narrow(face, most):
    """The same for one that is too narrow for that, the rim of a thin wall round a large part: its middle is out in the open, or on
    some wall that has nothing to do with it. So from its triangles, the largest first."""
    points, triangles = face.copy().tessellate(0.01 * face.BoundBox.DiagonalLength)
    rows = [((points[b] - points[a]).cross(points[c] - points[a]).Length, (points[a] + points[b] + points[c]) / 3.0) for a, b, c in triangles]
    out = []
    for _size, middle in sorted(rows, key=lambda row: -row[0]):
        at = face.Surface.parameter(middle)
        if face.isPartOfDomain(*at):
            out.append(face.valueAt(*at))
            if len(out) == most:
                break
    return out


def _measure(surface):
    """A quick way to tell how far a point is from the surface, without end."""
    kind = surface.TypeId
    if kind == "Part::GeomPlane":
        at, axis = surface.Position, surface.Axis
        return lambda p: abs((p - at).dot(axis))
    if kind == "Part::GeomCylinder":
        at, axis, radius = surface.Center, surface.Axis, surface.Radius
        return lambda p: abs((p - at).cross(axis).Length - radius)
    if kind == "Part::GeomSphere":
        at, radius = surface.Center, surface.Radius
        return lambda p: abs((p - at).Length - radius)
    return None


def _across(one, two, p):
    """Whether the two faces stand across each other there."""
    try:
        a, b = (face.normalAt(*face.Surface.parameter(p)) for face in (one, two))
        return a.cross(b).Length > 0.01
    except Exception:
        return False                    # the tip of a cone has no direction


class _Part:
    """The part before the Shell. walls: how thick the wall of each face is, None for a removed one."""

    def __init__(self, solid, walls):
        self.faces, self.walls = solid.Faces, walls
        self.boxes = [face.BoundBox for face in self.faces]
        self.measures = [_measure(face.Surface) for face in self.faces]

    def _can(self, number, p, much):
        """Whether the inside of the face can be that far from the point (its rim can also be)."""
        measure = self.measures[number]
        return measure is None or abs(measure(p) - much) < 1e-4

    def _near(self, p, reach):
        """The numbers of the faces that can be that near to the point. (A curved face's box can be a little short.)"""
        out = []
        for number, box in enumerate(self.boxes):
            much = reach(number)
            if much is not None:
                much += 1e-3 + 0.01 * box.DiagonalLength
                if box.XMin - much <= p.x <= box.XMax + much and box.YMin - much <= p.y <= box.YMax + much \
                        and box.ZMin - much <= p.z <= box.ZMax + much:
                    out.append(number)
        return out

    def _wall(self, number, spot):
        """(0 for a point exactly one wall away, else how much it is off that; 0 beside the inside of the face, 1 beside its rim; the
        face's number; the face, edge or corner the point is nearest to)."""
        face = self.faces[number]
        far, _points, infos = face.distToShape(spot)
        kind, which = infos[0][0], infos[0][1]
        source = face if kind == "Face" else face.Edges[which] if kind == "Edge" else face.Vertexes[which]
        off = round(abs(far - self.walls[number]), 5)
        return off, 0 if kind == "Face" else 1, number, source

    def _all(self, face, number, much):
        """Whether the face runs along that one, and not only touches it with a point of its own border: the middle of the rim can
        lie right on top of a wall that stands across."""
        import Part
        own, measure = self.faces[number], self.measures[number]
        spots = _spots(face, (5, 9, 17, 33))
        if any(_across(face, own, p) for p in spots):
            return False
        if measure is not None:
            return all(abs(measure(p) - much) < 1e-4 for p in spots)
        return much > 0.0 or all(own.distToShape(Part.Vertex(p))[0] < NEAR for p in spots)

    def _first(self, face, p, number):
        """The inside of several faces of the part can be one face (two halves of a round wall): the first one of them names it, not
        the one its middle happens to be beside, which is another one after a small change."""
        wall, box = self.walls[number], face.BoundBox
        box.enlarge(1.01 * wall + 0.01 * box.DiagonalLength)
        both = [n for n, much in enumerate(self.walls) if much == wall and (n == number or self.measures[n] is not None
                and self._can(n, p, wall) and box.intersect(self.boxes[n]))]
        if len(both) > 1:
            import Part
            spots = [Part.Vertex(q) for q in _spots(face, (9, 17, 33), 81)]
            for n in both:
                if n == number or any(self._wall(n, spot)[:2] == (0.0, 0) for spot in spots):
                    return n
        return number

    def _more(self, face, near):
        """More points of the face with the numbers of the faces near them: its middle can lie over a hole in the face it comes from,
        and over the rim after a small change."""
        if any(near):
            for p in _spots(face, (5, 9, 17, 33), 25):
                yield p, self._near(p, lambda n: self.walls[n])

    def source(self, face):
        """(True for a face that lies on one of the part's, what it comes from, the number of that face or of the one it is beside)."""
        import Part
        spots = _spots(face)
        for p in spots:
            spot = Part.Vertex(p)
            for number in self._near(p, lambda _n: 0.0):
                if self._can(number, p, 0.0) and self.faces[number].distToShape(spot)[0] < NEAR and self._all(face, number, 0.0):
                    return True, self.faces[number], number
        for number, much in enumerate(self.walls):      # the rim of a Shell to the outside lies round the removed face, level with it
            if much is None and self._can(number, spots[0], 0.0) and self.measures[number] is not None \
                    and self.faces[number].distToShape(face)[0] < NEAR and self._all(face, number, 0.0):
                return False, self.faces[number], number
        near = [self._near(p, lambda n: self.walls[n]) for p in spots]
        for p, numbers in itertools.chain(zip(spots, near), self._more(face, near)):
            for number in numbers:          # nearly all of them: exactly one wall away from the inside of a face
                if self._can(number, p, self.walls[number]):
                    row = self._wall(number, Part.Vertex(p))
                    if row[:2] == (0.0, 0) and self._all(face, number, self.walls[number]):
                        number = self._first(face, p, number)
                        return False, self.faces[number], number
        best = None
        for p, numbers in zip(spots, near):
            spot = Part.Vertex(p)
            numbers = numbers or [n for n, wall in enumerate(self.walls) if wall is not None]
            for row in (self._wall(number, spot) for number in numbers):
                key = (row[0] > 0.0, row[1], row[0], row[2])
                if best is None or key < best[0]:
                    best = key, row[3]
        return False, best[1], best[0][3]


WAY = App.Vector(0.83147, 0.31415, 0.45877)     # along no edge a person draws, so that two pieces hardly ever lie equally far


def _place(piece):
    return (piece.Point if piece.ShapeType == "Vertex" else piece.CenterOfMass).dot(WAY)


def _size(piece):
    return {"Vertex": lambda: 0.0, "Edge": lambda: piece.Length, "Face": lambda: piece.Area}[piece.ShapeType]()


def _in_order(pairs):
    """Several pieces from the same source are counted by where they are, and two round the same middle by their size: their order in
    the shape is another one each time."""
    out = []
    for kind in ("Face", "Edge", "Vertex"):
        rows = sorted(((_place(pair[1]), pair) for pair in pairs if pair[1].ShapeType == kind), key=lambda row: row[0])
        while rows:
            count = 1
            while count < len(rows) and rows[count][0] - rows[count - 1][0] < 1e-5:
                count += 1
            level, rows = rows[:count], rows[count:]
            out += [pair for _at, pair in (sorted(level, key=lambda row: _size(row[1][1])) if count > 1 else level)]
    return out


class _Table:
    """Something kept for each of some shapes."""

    def __init__(self):
        self.rows = {}

    def of(self, shape, make=list):
        rows = self.rows.setdefault(shape.hashCode(), [])
        for known, kept in rows:
            if known.isSame(shape):
                return kept
        rows.append((shape, make()))
        return rows[-1][1]


def _corners(solid):
    """For each edge and corner of the part: the numbers of the faces it belongs to. [(edge or vertex, {number, ...})] twice"""
    out = []
    for kind in ("Edges", "Vertexes"):
        table = _Table()
        for number, face in enumerate(solid.Faces):
            for piece in getattr(face, kind):
                table.of(piece, lambda: (piece, set()))[1].add(number)
        out.append([kept for rows in table.rows.values() for _known, kept in rows])
    return out


def _between(solid_pieces, numbers, piece):
    """The part's edge or corner where the faces with these numbers meet, the one nearest to piece; None: they don't."""
    meet = [own for own, of in solid_pieces if numbers <= of]
    if len(meet) < 2:
        return meet[0] if meet else None
    box, best = piece.BoundBox, None
    for gap, own in sorted(((_gap(own.BoundBox, box), own) for own in meet), key=lambda row: row[0]):
        if best is not None and gap > best[0][0] + 1e-3:
            break                       # the rest are farther
        key = round(own.distToShape(piece)[0], 4), _place(own)
        if best is None or key < best[0]:
            best = key, own
    return best[1]


def _gap(a, b):
    """How far two boxes are apart at least."""
    return sum(max(a_low - b_high, b_low - a_high, 0.0) ** 2 for a_low, a_high, b_low, b_high in (
        (a.XMin, a.XMax, b.XMin, b.XMax), (a.YMin, a.YMax, b.YMin, b.YMax), (a.ZMin, a.ZMax, b.ZMin, b.ZMax))) ** 0.5


def _rank(row):
    """Which of the faces at an edge or corner names it, where the part has no edge or corner for it."""
    return row[2], row[0], ("Face", "Edge", "Vertex").index(row[1].ShapeType)


def named(shape, solid, walls):
    """shape, a Shell of solid, with its names. walls: for each face of solid the thickness of its wall, None = removed."""
    part, out = _Part(solid, walls), shape.copy()
    lie, come = [], []
    beside = _Table(), _Table()         # the faces of the Shell at each of its edges and corners: (lies on the part, source, its number)
    for face in out.Faces:
        same, source, number = part.source(face)
        (lie if same else come).append((source, face))
        for table, pieces in zip(beside, (face.Edges, face.Vertexes)):
            for piece in pieces:
                table.of(piece).append((same, source, number))
    for table, pieces, own in zip(beside, (out.Edges, out.Vertexes), _corners(solid)):
        for piece in pieces:
            rows = table.of(piece)
            numbers = {row[2] for row in rows}
            source = _between(own, numbers, piece) if len(numbers) > 1 else None
            whole = source is not None and all(row[0] for row in rows)
            if source is None:
                first = min(map(_rank, rows))
                sources = [row[1] for row in rows if _rank(row) == first]
                source = min(sources, key=_place) if len(sources) > 1 else sources[0]
            (lie if whole else come).append((source, piece))
    out.mapShapes(_in_order(come), _in_order(lie), OP)
    return out
