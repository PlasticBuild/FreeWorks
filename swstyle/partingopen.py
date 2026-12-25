# SPDX-License-Identifier: LGPL-2.1-or-later
"""Parting Line draft along open parting lines that climb, straight and curved ones side by side (the pocket in a sloping
arm: two flat walls and a round one, all parted by the slope's edges).

Each wall keeps its parting line, and the new wall has the draft angle to the pull all along it, as SOLIDWORKS makes it
(AX108B: a wall parted by a 15 degree slope turns about the sloping edge until it leans 7 degrees). partingdraft turns one flat wall after the other within its own outline, partingcurve a wall whose line closes round
it; here all walls get their leaning faces first, each going on past the ends of its line, so that they meet in the
corners.

Where two of them meet in a corner that the faces would overshoot (material gained at an outer corner, lost at an inner
one), each stops at the other one's leaning face; beside a flat face that is not drafted, at that face."""
import math

import FreeCAD as App

from . import leastturn

SAMPLES = 40
SMALL = "A round face along these parting lines gets too small for this draft angle. Use a smaller angle."


def _flat(vector, d):
    vector = vector - d * vector.dot(d)
    return vector.normalize()


def _slopes(normal, tangent, d, angle):
    """The direction of the drafted wall, per unit of height along d, where the wall stands with this normal and the
    parting line runs with this tangent: the steepest way down the face that holds the line and leans by the angle."""
    across = tangent.cross(normal).normalize()
    if across.dot(d) < 0:
        across = across * -1
    want = math.sin(math.radians(angle))
    part = want / max(across.dot(d), 1e-9)
    if part > 0.999:
        raise RuntimeError("The parting line runs too close to the direction of pull for this draft angle.")
    leaning = normal * math.sqrt(1.0 - part * part) + across * part
    return (d - leaning * want) * (1.0 / (1.0 - want * want))


def _points(edge, face, d, angle, before, behind):
    """[(point, outward normal, direction of the drafted wall), ...] along the parting line and past its two ends by these
    lengths: straight on, or on with the curvature it has there."""
    first, last = edge.FirstParameter, edge.LastParameter
    straight = edge.Curve.__class__.__name__ in ("Line", "LineSegment")
    count = 2 if straight else SAMPLES
    line = [(edge.valueAt(at), App.Vector(edge.tangentAt(at)).normalize())
            for at in (first + (last - first) * i / (count - 1.0) for i in range(count))]
    for at, length, sense in ((first, before, -1.0), (last, behind, 1.0)):
        if length <= 0.0:
            continue
        point, tangent = line[0] if sense < 0 else line[-1]
        bend = 0.0 if straight else edge.curvatureAt(at)
        rows = []
        for i in range(1, 2 if straight else 9):
            way = sense * length * (1.0 if straight else i / 8.0)
            if bend * length < 1e-6:
                rows.append((point + tangent * way, tangent))
                continue
            inside = (App.Vector(edge.centerOfCurvatureAt(at)) - point).normalize()
            turn = way * bend
            rows.append((point + tangent * (math.sin(turn) / bend) + inside * ((1.0 - math.cos(turn)) / bend),
                         tangent * math.cos(turn) + inside * math.sin(turn)))
        line = rows[::-1] + line if sense < 0 else line + rows
    if straight:
        line = [line[0], line[-1]]
    found = []
    for point, tangent in line:
        normal = App.Vector(face.Surface.normal(*face.Surface.parameter(point)))
        if abs(normal.dot(d)) > 1e-6:
            raise RuntimeError("A parting line that climbs needs faces that run with the direction of pull.")
        normal = _flat(normal, d) * (-1.0 if face.Orientation == "Reversed" else 1.0)
        found.append((point, normal, _slopes(normal, tangent, d, angle)))
    return found


def _closed(faces):
    import Part
    shell = Part.Shell(faces)
    shell.sewShape()
    solid = Part.Solid(shell)
    if solid.Volume < 0:
        solid.reverse()
    return solid


def _named(solid, number):
    """solid with names of its own for its faces, edges and corners. FreeCAD names faces that are made from points by chance
    numbers, new at every rebuild: a Fillet beside the drafted wall would lose its edges when the angle is changed."""
    solid.ElementMap = {}
    solid.ElementMap = {"%s%d;_%d" % (kind, i, number): "%s%d" % (kind, i) for kind, parts in (
        ("Vertex", solid.Vertexes), ("Edge", solid.Edges), ("Face", solid.Faces)) for i in range(1, len(parts) + 1)}
    return solid


def _slab(rows, d, level, reach):
    """The solid along the leaning face of a wall, from the parting line to level along d. A positive reach is how far it
    goes back past the old wall, which it moved away from; a negative one, how far it goes on past the new wall."""
    import Part
    outline, low = [], min([abs(reach)] + [0.9 * abs(level - row[0].dot(d)) for row in rows])
    for point, normal, way in rows:
        height = level - point.dot(d)
        moved = way * height
        lean = moved.dot(normal)
        aside = normal * (-reach if lean > 0 else reach)
        if reach < 0:
            outline.append([point, point + moved, point + moved + aside, point + aside])
            continue
        # behind the old wall it starts lower down, or it would stick out of a face that slopes away there
        lower = (moved - normal * lean) * (low / abs(height))
        outline.append([point, point + moved, point + moved - normal * lean + aside, point + aside + lower])
    if len(rows) == 2:                  # flat all round
        one, other = outline
        faces = [Part.Face(Part.makePolygon(corners + corners[:1])) for corners in (
            one, other, *([one[k], one[(k + 1) % 4], other[(k + 1) % 4], other[k]] for k in range(4)))]
        return _closed(faces)
    if any((after[1] - this[1]).dot(after[0] - this[0]) <= 0 for this, after in zip(outline, outline[1:])):
        raise RuntimeError(SMALL)
    at = [0.0]
    for (one, *_), (other, *_) in zip(rows, rows[1:]):
        at.append(at[-1] + (other - one).Length)
    curves = []
    for corner in range(4):
        curve = Part.BSplineCurve()
        curve.interpolate(Points=[corners[corner] for corners in outline], Parameters=at)
        curves.append(curve.toShape())
    faces = [Part.makeRuledSurface(curves[i], curves[(i + 1) % 4]) for i in range(4)]
    faces += [Part.Face(Part.makePolygon(corners + corners[:1])) for corners in (outline[0], outline[-1])]
    return _closed(faces)


def _inner(one, other, edge):
    """True when two walls meet in an inner corner (material round it), False in an outer one, None when they run on."""
    point = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
    n1, n2 = (App.Vector(face.normalAt(*face.Surface.parameter(point))) for face in (one, other))
    if n1.cross(n2).Length < 1e-4:
        return None
    along = n1.cross(edge.tangentAt((edge.FirstParameter + edge.LastParameter) / 2.0)).normalize()
    near = point + along * 1e-3
    if not one.isInside(near, 1e-5, True):
        along = along * -1
    return n2.dot(along) > 0


def _falls(face, other, edge, d, up):
    """How far the face at the far end of a wall falls away from it along the pull, per unit out from the wall."""
    steep = 0.0
    for part in (0.0, 0.25, 0.5, 0.75, 1.0):
        point = edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * part)
        out = App.Vector(face.normalAt(*face.Surface.parameter(point))) * (-1.0 if up else 1.0)
        normal = App.Vector(other.normalAt(*other.Surface.parameter(point)))
        steep = max(steep, abs(normal.dot(out)) / max(abs(normal.dot(d)), 0.05))
    return steep


class _Wall:
    """A drafted face with its parting edges."""

    def __init__(self, solid, face, edges, d, angle):
        self.face, self.edges, self.d = face, edges, App.Vector(d).normalize()
        d = self.d
        heights = [edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * i / 8.0).dot(d)
                   for edge in face.Edges for i in range(9)]
        lines = [edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * i / 8.0).dot(d)
                 for edge in edges for i in range(9)]
        up = face.CenterOfMass.dot(d) > sum(edge.CenterOfMass.dot(d) for edge in edges) / len(edges)
        end = max(heights) if up else min(heights)
        tall = abs(end - (min(lines) if up else max(lines)))
        self.gains = not up
        if tall < 1e-7 or not 0.0 < angle < 89.0:
            raise RuntimeError("The draft could not be made.")
        slope = math.tan(math.radians(angle))
        self.beside = []                        # [(face at the end of a parting line, inner corner, the shared edge)]
        far = []
        for other in solid.Faces:
            if other.isSame(face):
                continue
            for edge in face.Edges:
                if any(edge.isSame(line) for line in edges) or not any(edge.isSame(line) for line in other.Edges):
                    continue
                inner = _inner(face, other, edge)
                if abs(edge.tangentAt((edge.FirstParameter + edge.LastParameter) / 2.0).dot(d)) > 0.999:
                    self.beside.append((other, inner, edge))
                else:
                    far.append((inner, edge, _falls(face, other, edge, d, up)))
        # where the wall ends on material that it grows into, or in the open when it loses some, it goes on past its end
        free = [inner == self.gains for inner, _edge, _fall in far]
        level = end
        if all(free):
            level += (tall * slope * max([0.0] + [fall for _inner, _edge, fall in far]) * 1.5 + 0.01) * (1.0 if up else -1.0)
        elif any(free) or any(abs(edge.valueAt(at).dot(d) - end) > 1e-6 for _inner, edge, _fall in far
                              for at in (edge.FirstParameter, (edge.FirstParameter + edge.LastParameter) / 2.0, edge.LastParameter)):
            raise RuntimeError("The faces along these parting lines end in a way that can't be drafted yet.")
        self.lean = tall * slope
        self.slabs, self.outer, self.ends = [], [], []
        for edge in edges:
            past = [self._past(edge, at, level, slope) for at in (edge.FirstParameter, edge.LastParameter)]
            rows = _points(edge, face, d, angle, *past)
            self.slabs.append(_slab(rows, d, level, self.lean * 0.1))
            self.outer.append((edge, rows, level))
            self.ends += [edge.valueAt(at) for at, length in zip((edge.FirstParameter, edge.LastParameter), past, strict=True) if length]

    def _past(self, edge, at, level, slope):
        """How far the wall goes on past this end of its parting line."""
        point = edge.valueAt(at)
        if any(point.distanceToPoint(vertex.Point) < 1e-6 for other in self.edges if not other.isSame(edge)
               for vertex in other.Vertexes):
            return 0.0                          # the next parting line of the same wall goes on here
        met = self.corner(point)
        if met is None or met[1] is None:       # nothing stands beside the wall there, or it runs on smoothly into the
            return 0.0                          # next one, whose leaning face starts where this one ends
        away = App.Vector(edge.tangentAt(at)).normalize() * (-1.0 if at == edge.FirstParameter else 1.0)
        height = level - point.dot(self.d)
        normal = App.Vector(self.face.normalAt(*self.face.Surface.parameter(point)))
        turn = App.Vector(met[0].normalAt(*met[0].Surface.parameter(point))).cross(normal).Length
        length = abs(height) * slope * min(1.0 + 2.0 / max(turn, 1e-3), 8.0)
        if away.dot(self.d) * height > 0:       # not past the level where the wall ends
            length = min(length, 0.9 * height / away.dot(self.d))
        return length

    def past_it(self, point, reach):
        """The room past the leaning face, for a wall that stops at this one in the corner at point."""
        return [_slab(rows, self.d, level, -reach) for edge, rows, level in self.outer
                if any((point - vertex.Point).cross(self.d).Length < 1e-6 for vertex in edge.Vertexes)]

    def corner(self, point):
        """(neighbour, inner corner) at the end of the parting line; None when nothing stands beside the wall there."""
        for other, inner, edge in self.beside:
            if any((point - vertex.Point).cross(self.d).Length < 1e-6 for vertex in edge.Vertexes):
                return other, inner
        return None


def _behind(face, point, d, reach, solid_side):
    """A block that fills one side of a flat neighbour that runs along d."""
    import Part
    if face.Surface.__class__.__name__ != "Plane":
        raise RuntimeError("The faces along these parting lines meet a round face that can't be drafted along yet.")
    normal = _flat(App.Vector(face.normalAt(0, 0)), d) * (-1.0 if solid_side else 1.0)
    block = Part.makeBox(reach * 2, reach * 2, reach)
    block.translate(App.Vector(-reach, -reach, 0))
    block.Placement = App.Placement(point, leastturn.onto(App.Vector(0, 0, 1), normal)).multiply(block.Placement)
    return block


def _neighbour(solid, face, edge):
    return next((other for other in solid.Faces if not other.isSame(face) and any(edge.isSame(line) for line in other.Edges)), None)


def _cone(solid, source, face, d, angle, number):
    """solid with a round boss (a cylinder face of source, along d, that starts at its parting line) drafted into a cone.
    What stands on the boss runs on to the cone within its own flat faces: these cut the ring outside of the cone into
    cells, and the cells that lie on the wall go. None when the wall is another one."""
    import Part
    surface, d = face.Surface, App.Vector(d).normalize()
    points = [vertex.Point.dot(d) for vertex in face.Vertexes]
    low, high, radius = min(points), max(points), surface.Radius
    centre = App.Vector(surface.Center)
    centre = centre - d * centre.dot(d)
    spot = face.valueAt(*[(face.ParameterRange[k] + face.ParameterRange[k + 1]) / 2.0 for k in (0, 2)])
    narrow = radius - (high - low) * math.tan(math.radians(angle))
    if face.normalAt(*surface.parameter(spot)).dot(spot - centre) < 0 or narrow < 1e-3:
        return None
    sheets, reach = [], 4.0 * (radius + high - low)
    for edge in face.OuterWire.Edges:
        other = _neighbour(source, face, edge)
        if other is None:
            continue                            # the seam of a wall that goes all the way round
        if other.Surface.__class__.__name__ != "Plane":
            return None
        normal = App.Vector(other.normalAt(0, 0))
        level = other.CenterOfMass.dot(d)
        if normal.cross(d).Length < 1e-9 and min(abs(level - low), abs(level - high)) < 1e-6:
            continue                            # the ring ends there anyway
        away = _flat(edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0) - centre, d)
        if normal.cross(away).Length < 0.2:     # a plate as wide as the boss: its side only touches the wall
            normal, level = d.cross(away).normalize(), None
        sheet = Part.makePlane(reach, reach)
        sheet.Placement = App.Placement(App.Vector(), leastturn.onto(App.Vector(0, 0, 1), normal))
        middle = centre + d * ((low + high) / 2.0)
        on = centre if level is None else other.CenterOfMass
        sheet.translate(middle - normal * (middle - on).dot(normal) - sheet.CenterOfMass)
        if not any(abs(abs(normal.dot(n)) - 1.0) < 1e-12 and abs((sheet.CenterOfMass - at).dot(n)) < 1e-9 for n, at, _sheet in sheets):
            sheets.append((normal, sheet.CenterOfMass, sheet))
    start = _flat(App.Vector(1, 0, 0) if abs(d.x) < 0.9 else App.Vector(0, 1, 0), d)
    side = d.cross(start)

    def free(turn):
        """How much of the wall there is in this direction."""
        out = start * math.cos(turn) + side * math.sin(turn)
        return sum(face.isInside(centre + out * radius + d * (low + (high - low) * k / 8.0), 1e-6, True) for k in range(1, 8))

    seam = min((math.radians(5 * k + 1) for k in range(72)), key=free)          # the seam of the cone, where there is least of it
    out = start * math.cos(seam) + side * math.sin(seam)
    corners = [centre + out * r + d * h for r, h in ((radius, low), (radius, high), (narrow, high))]
    ring = Part.Face(Part.makePolygon(corners + corners[:1])).revolve(centre, d, 360.0)
    cells = ring.generalFuse([sheet for _normal, _at, sheet in sheets])[0].Solids if sheets else [ring]
    if abs(sum(cell.Volume for cell in cells) - ring.Volume) > 1e-6 * ring.Volume:
        return None
    stay = []
    for cell in cells:
        outside = [g for g in cell.Faces if g.Surface.__class__.__name__ == "Cylinder" and abs(g.Surface.Radius - radius) < 1e-7]
        if not outside and cell.Volume > 1e-6 * ring.Volume:
            return None                         # behind two faces that meet before the cone: not known whose it is
        spots = []
        for g in outside:                       # common() of two faces on one cylinder is wrong now and then
            u0, u1, v0, v1 = g.ParameterRange
            spots += [g.valueAt(u, v) for u in (u0 + (u1 - u0) * (k + 0.47) / 9.0 for k in range(9))
                      for v in (v0 + (v1 - v0) * (k + 0.53) / 9.0 for k in range(9)) if g.isPartOfDomain(u, v)]
        wall = [spot for spot in spots if face.isInside(spot, 1e-6, False)]
        stands = [spot for spot in spots if not face.isInside(spot, 1e-4, True)
                  and source.isInside(spot + _flat(spot - centre, d) * 1e-3, 1e-6, False)]
        if wall and stands:
            return None                         # a rib that ends in the wall on its far side, once that leans
        if stands:
            stay.append(cell)
    if len(stay) == len(cells):
        return None
    tool = ring.cut(stay) if stay else ring     # this way the cone stays one face
    out = solid.cut(_named(tool, number)).removeSplitter()
    if out.isNull() or not out.isValid() or len(out.Solids) != len(solid.Solids):
        return None
    return out


def _cones(solid, jobs, strict=False):
    """(solid with the round walls drafted that no leaning face can be made for, the leaning faces of the others): a boss
    parted at one level all along is a cone, wherever the faces beside it end (AX-103C: a plate and a rib run into it).
    It comes first, so that the other walls go on to the cone."""
    from . import partingcurve, partingdraft
    walls, out = [], solid
    for count, (face, edges, d, angle) in enumerate(jobs):
        turned = partingcurve._round_wall(face, d) and not any(partingcurve.curved_climbing(edge, d) for edge in edges)
        if turned and all(abs(edge.CenterOfMass.dot(d) - min(vertex.Point.dot(d) for vertex in face.Vertexes)) < 1e-6 for edge in edges):
            cone = _cone(out, solid, face, d, angle, count)
            if cone is not None:
                out = cone
                continue
        if turned and strict:
            raise RuntimeError("The faces beside a round wall can't go on to it at this draft angle.")
        try:
            walls.append(_Wall(solid, face, edges, d, angle))
        except RuntimeError:
            if not turned:
                raise
            out = partingdraft._turned_round(out, solid, face, edges, edges[0].Vertexes[0].Point, d, angle)
    return out, walls


def _split(slab, solid, room):
    """(what of slab is inside solid, what is outside of it). OpenCascade can lose a piece or get it wrong without an error
    (AX-103C with a longer first extrusion): both together have to be the slab, or the other way round is tried."""
    whole, tries = slab.Volume, []
    inside = slab.common(solid)
    for outside in (lambda: slab.common(room), lambda: slab.cut(solid), lambda: slab.cut(solid, 1e-5)):
        if room is None and not tries:
            tries.append((float("inf"), None))
            continue
        out = outside()
        tries.append((abs(inside.Volume + out.Volume - whole), out))
        if tries[-1][0] <= 1e-3 * whole:
            return inside, out
    off, out = min(tries, key=lambda row: row[0])
    if off > 1e-2 * whole:
        raise RuntimeError("The draft could not be made.")
    return inside, out


def draft(solid, jobs, strict=False):
    """solid with every (face, parting edges, pull, angle in degrees) of jobs drafted. strict: a round wall only as an exact cone."""
    import Part
    solid, walls = _cones(solid, jobs, strict)
    if not walls:
        return solid
    count = 0
    for wall in walls:
        for slab in wall.slabs:
            count += 1
            if not slab.isValid():          # it runs through itself: a cut with it can take nothing off, without an error
                raise RuntimeError(SMALL)
            _named(slab, count)
    box = solid.BoundBox
    box.enlarge(max(wall.lean for wall in walls) * 9.0 + 1.0)
    room = None
    if any(wall.gains for wall in walls):
        room = Part.makeBox(box.XLength, box.YLength, box.ZLength, App.Vector(box.XMin, box.YMin, box.ZMin)).cut(solid)
    pieces = {True: [], False: []}              # material gained, material lost
    for wall in walls:
        slabs = list(wall.slabs)
        for point in wall.ends:
            other, inner = wall.corner(point)
            if inner is None or inner == wall.gains:
                continue                        # past its end the wall runs into material (gained) or into the open (lost)
            partner = next((row for row in walls if row.face.isSame(other)), None)
            if partner is None:
                stop = _behind(other, point, wall.d, box.DiagonalLength, wall.gains)
                slabs = [slab.common(stop) for slab in slabs]
                continue
            if partner.gains != wall.gains:
                raise RuntimeError("The faces along these parting lines meet in a corner that can't be drafted yet.")
            for beyond in partner.past_it(point, wall.lean * 10.0):
                count += 1
                _named(beyond, count)
                slabs = [slab.cut(beyond) for slab in slabs]
        for slab in slabs:
            for piece in _split(slab, solid, room)[wall.gains].Solids:
                # a splinter past a corner only touches the wall in a line, and would stay a solid of its own
                if piece.Volume > 1e-9 and piece.common(wall.face).Area > 1e-7:
                    pieces[wall.gains].append(piece)
    out = solid
    if pieces[False]:
        out = out.cut(pieces[False])
    if pieces[True]:
        out = out.fuse(pieces[True])
    out = out.removeSplitter()
    if out.isNull() or not out.isValid() or len(out.Solids) != len(solid.Solids):
        raise RuntimeError("The draft could not be made.")
    # OpenCascade can leave a piece out without an error: at least the largest one has to be there, and no more than all of them
    lost, gained = ([piece.Volume for piece in pieces[kind]] or [0.0] for kind in (False, True))
    slack = 1e-3 * (sum(lost) + sum(gained)) + 1e-7 * solid.Volume
    if not max(gained) - sum(lost) - slack <= out.Volume - solid.Volume <= sum(gained) - max(lost) + slack:
        raise RuntimeError("The draft could not be made.")
    return out.Solids[0] if len(out.Solids) == 1 else out
