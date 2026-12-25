# SPDX-License-Identifier: LGPL-2.1-or-later
"""The walls of a level Parting Line draft, made with plain solids where FreeCAD's own Draft gives up: a chamfer or a
countersink that is smaller than the wall leans in there, a slot that runs into a round wall, a face that ends on the way.

Between a wall and its leaning plane or cone lies a wedge. Where the wall leans in, the part loses what it has in the wedge;
where it leans out, it gains what it hasn't. What stands beside the wall goes on to the new one within its own faces, so
the wedge is divided by them, and only the pieces that lie on the wall itself count.

Every face of the new part has to lie on a face of the old one or on a leaning wall, or be the step where a wall ends beside a
smooth neighbour that stays as it is. Anything else is refused, never guessed."""
import math

import FreeCAD as App

NEAR = 1e-6


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


def _kind(face):
    return type(face.Surface).__name__


def _heights(edge, d):
    first, last = edge.FirstParameter, edge.LastParameter
    return [edge.valueAt(first + (last - first) * k / 8.0).dot(d) for k in range(9)]


def _middle(edge):
    return edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)


def _normal(face, point):
    return App.Vector(face.normalAt(*face.Surface.parameter(point)))


def _corner(face, other, edge):
    """1 where the two faces meet in an inner corner (material round it), -1 in an outer one, 0 where one runs on into
    the other."""
    point = _middle(edge)
    n1, n2 = _normal(face, point), _normal(other, point)
    if n1.cross(n2).Length < 1e-5:
        if n1.dot(n2) < 0:
            raise RuntimeError("The draft could not be made.")
        return 0
    into = n1.cross(edge.tangentAt((edge.FirstParameter + edge.LastParameter) / 2.0)).normalize()
    if not face.isInside(point + into * 1e-3, 1e-5, True):
        into = into * -1
    return 1 if n2.dot(into) > 0 else -1


def _straight(edge):
    return type(edge.Curve).__name__ in ("Line", "LineSegment")


def _spots(face, count=7):
    """Points inside a face."""
    u0, u1, v0, v1 = face.ParameterRange
    return [face.valueAt(u, v) for u in (u0 + (u1 - u0) * (k + 0.4713) / count for k in range(count))
            for v in (v0 + (v1 - v0) * (k + 0.3891) / count for k in range(count)) if face.isPartOfDomain(u, v)]


class _Wall:
    """A wall along d that leans from the height level on. tangent: of the draft angle. farther: see draft."""

    def __init__(self, solid, face, level, d, slope, reach, farther=None):
        self.solid, self.face, self.level, self.d, self.slope, self.reach = solid, face, level, d, slope, reach
        heights = [h for edge in face.Edges for h in _heights(edge, d)]
        low, high = min(heights), max(heights)
        if low > level - NEAR:
            self.gains, self.end = False, high
        elif high < level + NEAR:
            self.gains, self.end = True, low
        else:
            raise RuntimeError("The draft could not be made.")
        surface = face.Surface
        self.round = _kind(face) == "Cylinder"
        if self.round:
            axis = App.Vector(surface.Axis)
            if abs(abs(axis.dot(d)) - 1.0) > 1e-9:
                raise RuntimeError("The draft could not be made.")
            self.radius = surface.Radius
            self.centre = App.Vector(surface.Center) - d * App.Vector(surface.Center).dot(d)
            point = _spots(face)[0]
            self.side = 1.0 if self._out(point).dot(face.normalAt(*surface.parameter(point))) > 0 else -1.0   # a boss or a hole
            if self.radius - self.side * slope * (self.end - level) < 1e-3:
                raise RuntimeError("The draft angle is too large for a round face of %.2f mm radius." % self.radius)
        elif _kind(face) == "Plane" and abs(face.normalAt(0, 0).dot(d)) < 1e-7:
            self.normal, self.point = App.Vector(face.normalAt(0, 0)), face.CenterOfMass
        else:
            raise RuntimeError("The draft could not be made.")
        self.beside = []                                # [(face, corner, edge)]
        self.stops = []                                 # [(point, normal)]: planes in which the leaning wall ends (_divided)
        limit, steep, along = self.end, 0.0, 0.0
        for edge in face.Edges:
            hs = _heights(edge, d)
            if max(abs(h - level) for h in hs) < NEAR:
                continue                                # the parting line
            other = next((g for g in solid.ancestorsOfType(edge, type(face)) if not g.isSame(face)), None)
            if other is None:
                continue                                # the seam of a wall that goes all the way round
            corner = _corner(face, other, edge)
            self.beside.append((other, corner, edge))
            if max(hs) - min(hs) > 0.999 * edge.Length:
                continue                                # it stands beside the wall, not at its end
            if corner == (1 if self.gains else -1):     # the wall goes on past the end of this face, or up to it
                far = [h for line in other.Edges for h in _heights(line, d)]
                limit = min(limit, *far) if self.gains else max(limit, *far)
            elif corner:                                # a face that slopes away meets the leaning wall farther on
                steep = max(steep, slope * self._rise(other, edge))
            if corner:
                along = max(along, slope * self._tilt(other, edge))
        self.farther = farther
        self.past = self._past() if farther == PAST_POINT and self.gains and not self.round else []
        for other in self.past:
            limit = min([limit] + [h for line in other.Edges for h in _heights(line, d)])
        steep = min(steep, 0.9)                     # a face that never meets the leaning wall: refused in the end (_right)
        # and it comes out higher too where the wall gets longer, because the one beside it leans back
        steep = max(steep, min(along, 0.7))
        if steep > 1e-9:
            limit += ((self.end - level) * steep / (1.0 - steep)) * 1.5 + math.copysign(1e-2, self.end - level)
        self.limit = limit

    def _past(self):
        """The faces at the far end of the edge at whose near end the wall ends in a point: where the wall gets wider, it goes on past that
        point, along the edge between the two faces beside it, perhaps up to its end."""
        found = []
        for i, (one, _corner_there, _edge) in enumerate(self.beside):
            for two, _corner_there, _edge in self.beside[:i]:
                for line in [] if one.isSame(two) else one.Edges:
                    if len(line.Vertexes) != 2 or not any(line.isSame(g) for g in two.Edges):
                        continue
                    for near, far in (line.Vertexes, line.Vertexes[::-1]):
                        if any(near.isSame(v) for v in self.face.Vertexes) and (far.Point - near.Point).dot(self.d) < -NEAR:
                            found += [g for g in self.solid.Faces if any(v.isSame(far) for v in g.Vertexes)
                                      and not any(g.isSame(x) for x in [self.face, one, two] + found)]
        return found

    def _tilt(self, other, edge):
        """How steep this face is: its rise per unit across."""
        most = 0.0
        for k in range(9):
            up = abs(_normal(other, edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * k / 8.0)).dot(self.d))
            if up > 1e-6:
                most = max(most, math.sqrt(max(1.0 - up * up, 0.0)) / up)
        return most

    def smooth(self, walls):
        """[(point, normal), ...], [...]: the planes through the straight edges at which this wall runs on smoothly into another
        drafted one, and into a face that stays as it is, such as a rounding that isn't picked. Square to the wall."""
        found = [], []
        for other, corner, edge in self.beside:
            if corner == 0 and _straight(edge):
                point = _middle(edge)
                found[0 if any(w.face.isSame(other) for w in walls) else 1].append(
                    (point, edge.tangentAt(edge.FirstParameter).cross(_normal(self.face, point)).normalize()))
        return found

    def stop(self, point, normal):
        """The sheet that ends the leaning wall there; of a round one only on this side of its axis."""
        import Part
        if not self.round:
            return _sheet(point, normal, self.reach)
        low, high = self.centre + self.d * (self.level - self.reach), self.centre + self.d * (self.level + self.reach)
        out = self._out(point) * self.reach
        return Part.Face(Part.makePolygon([low, high, high + out, low + out, low]))

    def between(self, points):
        """Whether all these points lie between the wall and the leaning one."""
        for p in points:
            away = (self._across(p).Length - self.radius) * self.side if self.round else (p - self.point).dot(self.normal)
            far = -self.slope * (p.dot(self.d) - self.level)
            if not min(far, 0.0) - 1e-5 < away < max(far, 0.0) + 1e-5:
                return False
        return True

    def behind(self, other):
        """The whole wall lies behind this flat face."""
        if _kind(other) != "Plane":
            return False
        normal, at = App.Vector(other.normalAt(0, 0)), other.CenterOfMass
        return max((p - at).dot(normal) for line in self.face.Edges for p in (
            line.valueAt(line.FirstParameter + (line.LastParameter - line.FirstParameter) * k / 8.0) for k in range(9))) < NEAR

    def missed(self):
        """A flat face beside a wall that gets smaller passes the leaning wall and never meets it: nothing says where it ends."""
        if not self.round or (self.side > 0) == self.gains:
            return False
        for other, corner, edge in self.beside:
            if corner == (-1 if self.gains else 1) and _kind(other) == "Plane":
                normal = App.Vector(other.normalAt(0, 0))
                if abs(normal.dot(self.d)) < 1e-6 and any(
                        abs((other.CenterOfMass - self.centre).dot(normal)) > self.lean(h) + NEAR
                        for h in _heights(edge, self.d)):
                    return True
        return False

    def _rise(self, other, edge):
        """How much farther from the parting line this face is, per unit that the wall moves."""
        most = 0.0
        for k in range(9):
            point = edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * k / 8.0)
            moves = _normal(self.face, point) * (1.0 if self.gains else -1.0)
            normal = _normal(other, point)
            up = normal.dot(self.d)
            if abs(up) > 1e-6:
                most = max(most, -normal.dot(moves) / up * math.copysign(1.0, self.end - self.level))
        return most

    def _out(self, point):
        return self._across(point).normalize()

    def _across(self, point):
        """From the axis of a round wall to this point."""
        away = point - self.centre
        return away - self.d * away.dot(self.d)

    def lean(self, height):
        """The radius of the leaning wall."""
        return self.radius - self.side * self.slope * (height - self.level)

    def on_old(self, points):
        if self.round:
            return all(abs((p - self.centre - self.d * (p - self.centre).dot(self.d)).Length - self.radius) < 1e-5 for p in points)
        return all(abs((p - self.point).dot(self.normal)) < 1e-5 for p in points)

    def on_new(self, points):
        if self.round:
            return all(abs((p - self.centre - self.d * (p - self.centre).dot(self.d)).Length - self.lean(p.dot(self.d))) < 1e-5
                       for p in points)
        return all(abs((p - self.point).dot(self.normal) + self.slope * (p.dot(self.d) - self.level)) < 1e-5 for p in points)

    def faces_out(self, face, spots):
        """The part lies behind this piece of the leaning wall, as it lay behind the old one. A thin rest that stays in front of a wall
        that ends on the way has the leaning wall for its back."""
        if self.round:
            return all(_normal(face, p).dot(self._out(p) * self.side) > 0 for p in spots)
        return App.Vector(face.normalAt(0, 0)).dot(self.normal) > 0

    def _seam(self):
        """The direction in which there is least of a round wall: the seam goes there."""
        start = App.Vector(1, 0, 0) if abs(self.d.x) < 0.9 else App.Vector(0, 1, 0)
        start = (start - self.d * start.dot(self.d)).normalize()
        side = self.d.cross(start)
        ways = [start * math.cos(a) + side * math.sin(a) for a in (math.radians(5 * k + 1) for k in range(72))]
        rows = [self.level + (self.end - self.level) * k / 8.0 for k in range(1, 8)]
        return min(ways, key=lambda way: sum(self.face.isInside(self.centre + way * self.radius + self.d * h, NEAR, True) for h in rows))

    def wedge(self):
        """The solid between the wall and the leaning one."""
        import Part
        tall = self.limit - self.level
        if self.round:
            way, top = self._seam(), self.lean(self.limit)
            rows = [(self.radius, self.level), (self.radius, self.limit)]
            if top > 1e-6:
                rows.append((top, self.limit))
            else:                                       # past the end of the wall the cone comes to its tip
                rows += [(0.0, self.limit), (0.0, self.level + self.radius / self.slope)]
            corners = [self.centre + way * r + self.d * h for r, h in rows]
            solid = Part.Face(Part.makePolygon(corners + corners[:1])).revolve(self.centre, self.d, 360.0)
        else:
            along = self.normal.cross(self.d)
            foot = self.point + self.d * (self.level - self.point.dot(self.d)) - along * self.reach
            corners = [foot, foot + self.d * tall, foot + self.d * tall - self.normal * (self.slope * tall)]
            solid = Part.Face(Part.makePolygon(corners + corners[:1])).extrude(along * (2.0 * self.reach))
        solid = solid.Solids[0] if solid.Solids else Part.Solid(solid.Shells[0])
        if solid.Volume < 0:
            solid.reverse()
        return solid

    def new_face(self):
        """The leaning wall, as far as it can matter."""
        import Part
        if not self.round:
            return _sheet(self.point + self.d * (self.level - self.point.dot(self.d)), (self.normal + self.d * self.slope).normalize(), self.reach)
        low, high = self.level - self.reach, self.level + self.reach
        tip = self.level + self.side * self.radius / self.slope
        low, high = (low, min(high, tip)) if self.side > 0 else (max(low, tip), high)
        way = self._seam()
        ends = [self.centre + way * max(self.lean(h), 0.0) + self.d * h for h in (low, high)]
        return Part.makeLine(*ends).revolve(self.centre, self.d, 360.0)


def _sheet(point, normal, reach):
    import Part
    sheet = Part.makePlane(reach * 2, reach * 2)
    sheet.Placement = App.Placement(App.Vector(), App.Rotation(App.Vector(0, 0, 1), normal))
    sheet.translate(point - sheet.CenterOfMass)
    return sheet


def _gone_on(face, reach):
    """The face going on past its own edges."""
    import Part
    surface, kind = face.Surface, _kind(face)
    if kind == "Plane":
        return _sheet(face.CenterOfMass, App.Vector(face.normalAt(0, 0)), reach)
    axis = App.Vector(surface.Axis).normalize()
    if kind == "Cylinder":
        way = App.Vector(surface.value(face.ParameterRange[0], 0.0)) - App.Vector(surface.Center)
        way = way - axis * way.dot(axis)
        ends = [App.Vector(surface.Center) + way + axis * h for h in (-reach, reach)]
        return Part.makeLine(*ends).revolve(App.Vector(surface.Center), axis, 360.0)
    if kind == "Cone":
        tip = App.Vector(surface.Apex)
        way = _spots(face)[0] - tip
        return Part.makeLine(tip, tip + way.normalize() * reach).revolve(tip, axis, 360.0)
    raise RuntimeError("The draft could not be made.")


WALL = [""]         # the mark of the wall that partingdraft is drafting, where it drafts one after the other


def _named(solid, number):
    """solid with names of its own for its faces, edges and corners: FreeCAD names faces that are made from points by
    chance numbers, new at every rebuild, and a Fillet beside the wall would lose its edges."""
    solid = solid.copy()
    solid.ElementMap = {}
    solid.ElementMap = {"%s%d;_%d%s" % (kind, i, number, WALL[0]): "%s%d" % (kind, i) for kind, parts in (
        ("Vertex", solid.Vertexes), ("Edge", solid.Edges), ("Face", solid.Faces)) for i in range(1, len(parts) + 1)}
    return solid


def mark(solid, edge):
    """A mark for the wall at this parting edge of solid, from the edge's name. Two walls whose pieces have the same names would get
    a chance number behind them again. Without the numbers that are others in a copy of the part (FreeCAD's table of names, the steps)."""
    import hashlib
    import re
    seen = {}

    def whole(name):
        def entry(found):
            number = int(found[1], 16)
            if number not in seen:
                known = solid.Hasher.getID(number)
                text = whole(known.Data) if known is not None else ""
                seen[number] = "{%s}" % hashlib.md5(text.encode()).hexdigest()
            return seen[number]
        name = re.sub(r";:H-?[0-9a-f]*", ";:H", name)
        return re.sub(r"#([0-9a-f]+)", entry, name) if solid.Hasher else name
    name = next(("Edge%d" % i for i, e in enumerate(solid.Edges, 1) if e.isSame(edge)), "")
    return "k" + hashlib.md5(whole(solid.getElementMappedName(name) or name).encode()).hexdigest()[:8] if name else ""


def _dividers(wall, walls):
    """The faces beside a wall that divide its wedge, going on past their own edges."""
    sheets, seen, turn = [], [wall.face], []
    drafted = lambda face: next((w for w in walls if w.face.isSame(face)), None)

    def add(face):
        if any(face.isSame(g) for g in seen):
            return False
        seen.append(face)
        partner = drafted(face)
        sheets.append(partner.new_face() if partner else _gone_on(face, wall.reach))
        return True

    want = -1 if wall.gains else 1
    sheets += [wall.stop(point, normal) for point, normal in wall.stops]
    for face in wall.past:
        add(face)
    for other, corner, edge in wall.beside:
        if corner == want:
            if not add(other) or drafted(other) is None or wall.round or _kind(other) != "Plane":
                continue
            # a drafted neighbour can end on the way: the wall then meets the next one
            turn.append((other, wall.normal.cross(other.normalAt(0, 0)).dot(wall.d)))
        elif corner and not wall.gains and wall.behind(other) and not (
                wall.farther == PAST_CORNER and _straight(edge) and abs(edge.tangentAt(edge.FirstParameter).dot(wall.d)) > 0.5):
            add(other)                                  # what stands on a ledge at the wall's end stays
    while turn:
        middle, way = turn.pop()
        for other, corner, _edge in drafted(middle).beside:
            if corner != want or _kind(other) != "Plane":
                continue
            normal = App.Vector(other.normalAt(0, 0))
            if wall.normal.cross(normal).dot(wall.d) * way > NEAR and App.Vector(middle.normalAt(0, 0)).cross(normal).dot(wall.d) * way > NEAR:
                if add(other) and drafted(other):
                    turn.append((other, way))
    return sheets


def _ends(wall):
    """[(a flat face beside the wall, [(point, normal) of the faces it ends at])]: how far it really goes when it goes on. The top
    of a rib is the end of the rib's sides."""
    want, rows = (-1 if wall.gains else 1), []
    for other, corner, edge in wall.beside:
        if corner != want or _kind(other) != "Plane":
            continue
        ends = []
        for vertex in edge.Vertexes:
            for third, _corner_there, line in wall.beside:
                if line.isSame(edge) or _kind(third) != "Plane" or not any(vertex.isSame(v) for v in line.Vertexes):
                    continue
                shared = next((e for e in other.Edges if any(e.isSame(g) for g in third.Edges)
                               and any(vertex.isSame(v) for v in e.Vertexes)), None)
                if shared is not None and _corner(other, third, shared) == -want:
                    ends.append((third.CenterOfMass, App.Vector(third.normalAt(0, 0)) * want))
        normal = App.Vector(other.normalAt(0, 0))
        if wall.round and abs(normal.dot(wall.d)) < 1e-6:
            # it ends at the leaning wall, and doesn't come out again on the far side
            near = normal * (other.CenterOfMass - wall.centre).dot(normal)
            back = near - wall._across(_middle(edge))
            if back.Length > NEAR:
                ends.append((wall.centre + near, back.normalize()))
        rows.append((other, ends))
    return rows


def _open(face, ends):
    """The border between two pieces lies where none of the faces beside the wall really goes."""
    spots = _spots(face)
    if not spots:
        return False
    for other, limits in ends:
        at, normal = other.CenterOfMass, other.normalAt(0, 0)
        if max(abs((spot - at).dot(normal)) for spot in spots) < NEAR and any(
                all((spot - point).dot(way) < NEAR for point, way in limits) for spot in spots):
            return False
    return _kind(face) == "Plane" and any(max(abs((spot - other.CenterOfMass).dot(other.normalAt(0, 0))) for spot in spots) < NEAR
                                          for other, _limits in ends)


def _pieces(solid, wall, walls):
    """[(piece, its points on the old wall's surface that lie beside the wall), ...]: what the part gains or loses here."""
    wedge = wall.wedge()
    body = wedge.cut(solid) if wall.gains else wedge.common(solid)
    sheets = _dividers(wall, walls)
    cells = body.generalFuse(sheets)[0].Solids if sheets and body.Solids else body.Solids
    # what is measured of round faces can be a thousandth off
    near = 2e-3 if any(_kind(face) != "Plane" for face in body.Faces) else 1e-6
    if abs(sum(cell.Volume for cell in cells) - body.Volume) > near * max(body.Volume, 1.0):
        raise RuntimeError("The draft could not be made.")
    found, rest = [], []
    for cell in cells:
        if cell.Volume < 1e-9:
            continue
        here, away = False, []
        for face in cell.Faces:
            if _kind(face) != _kind(wall.face):
                continue
            spots = _spots(face)
            if not spots or not wall.on_old(spots):
                continue
            for spot in spots:
                if wall.face.isInside(spot, NEAR, False):
                    here = True
                elif not any(other.face.isInside(spot, 1e-4, True) for other in walls):
                    away.append(spot)
        (found if here else rest).append((cell, away))
    ends = _ends(wall) if rest and found else []
    for cell, _away in found:                           # grows while it is read: from piece to piece
        for row in list(rest) if ends else ():
            if any(face.isSame(g) and _open(face, ends) for face in cell.Faces for g in row[0].Faces):
                rest.remove(row)
                found.append(row)
    return found


def _fits(solid, wall, away, others):
    """Beside a wall, a piece may only go on where a drafted neighbour makes room: not under a rib that would end in the
    leaning wall, not over a slot or the other half of a divided wall."""
    for spot in away:
        front = wall._out(spot) * wall.side if wall.round else wall.normal
        point = spot + front * (-1e-4 if wall.gains else 1e-4)
        if solid.isInside(point, NEAR, True) == wall.gains or not any(piece.isInside(point, 1e-5, True) for piece in others):
            return False
    return True


def _divided(solid, walls):
    """[(wall, piece, its points beside the wall), ...] of all walls. Two smooth neighbours that both lean meet square to their
    edge. Where a leaning wall runs on past a smooth neighbour that stays, and never ends, it ends there the same way."""
    def pieces_of(wall, stops):
        wall.stops = stops
        try:
            return _pieces(solid, wall, walls)
        except RuntimeError:                            # OpenCascade lost a piece: perhaps not with the next stops
            return None

    def fit(k):
        if made[k] is None:
            return False
        others = [piece for i, its in enumerate(made) if i != k for piece, _away in its or ()]
        return all(not away or _fits(solid, walls[k], away, others) for _piece, away in made[k])

    smooth = [wall.smooth(walls) for wall in walls]
    made = [pieces_of(wall, leaning) for wall, (leaning, _still) in zip(walls, smooth)]
    for k, (wall, (leaning, still)) in enumerate(zip(walls, smooth)):
        tries = [[]] if leaning else []
        tries += [leaning + [stop] for stop in still] if len(still) > 1 else []
        tries += [leaning + still] if still else []
        while not fit(k):
            if not tries:
                raise RuntimeError("The faces beside a wall can't go on to it at this draft angle.")
            made[k] = pieces_of(wall, tries.pop(0))
    if not all(fit(k) for k in range(len(walls))):      # a wall that was right may have lost the room a later one made for it
        raise RuntimeError("The faces beside a wall can't go on to it at this draft angle.")
    return [(wall, piece, away) for wall, pieces in zip(walls, made) for piece, away in pieces]


def _right(out, solid, walls, strict=False):
    """Every face of the new part lies on one of the old part or on a leaning wall, and nothing is left of the old walls.
    strict: and it faces the way the old one does. A block that stands on a ledge can lose the ledge below it, but between two walls
    of an inner corner it is a thin rest that isn't there when the other wall goes first."""
    from . import partingdraft
    if out.isNull() or not out.isValid() or len(out.Solids) != len(solid.Solids):
        return False
    known = {}
    for face in solid.Faces:
        known.setdefault(face.hashCode(), []).append(face)
    stops = [(wall, point, normal) for wall in walls for point, normal in wall.stops]
    for face in out.Faces:
        if any(face.isSame(g) for g in known.get(face.hashCode(), ())):
            continue
        spots = next((spots for spots in (_spots(face, count) for count in (5, 13, 29)) if spots), [])
        corners = [vertex.Point for vertex in face.Vertexes]
        if any(wall.on_new(spots + corners) and wall.faces_out(face, spots) for wall in walls):
            continue
        if _kind(face) == "Plane" and any(all(abs((p - point).dot(normal)) < 1e-5 for p in spots + corners)
                                          and wall.between(spots + corners) for wall, point, normal in stops):
            continue                                    # the step beside a smooth neighbour that stays as it is
        if not any(partingdraft._on_one(face, [g]) and not (strict and spots and _normal(g, spots[0]).dot(_normal(face, spots[0])) < 0)
                   for g in solid.Faces):
            return False
        for wall in walls:
            if wall.on_old(spots + corners) and any(wall.face.isInside(spot, NEAR, False) for spot in spots):
                return False
    return True


# what a wall may do besides, where it can't be made to end on the faces beside it (draft)
PAST_POINT = "past point"           # it grows past the point where it ended (_Wall._past)
PAST_CORNER = "past corner"         # it leans in past the whole wall beside it, on into the one behind that wall's inner corner


def draft(solid, faces, level, d, angle, strict=False):
    """solid with these walls leaning by angle (degrees) from the height level along d on. An error where that can't be done.
    strict: see _right."""
    d = App.Vector(d).normalize()
    try:
        return _drafted(solid, faces, level, d, angle, strict, None)
    except Exception:
        for farther in (PAST_POINT, PAST_CORNER) if strict else ():
            try:
                return _drafted(solid, faces, level, d, angle, strict, farther)
            except Exception as _fw_err:
                _fw_log("movedwalls.py:" + farther, _fw_err)
        raise


def _drafted(solid, faces, level, d, angle, strict, farther):
    from .facemerge import tidy
    reach = solid.BoundBox.DiagonalLength * 2.0 + 10.0
    slope = math.tan(math.radians(angle))
    walls = [_Wall(solid, face, level, d, slope, reach, farther) for face in faces]
    if any(wall.missed() for wall in walls):
        raise RuntimeError("The faces beside a round wall can't go on to it at this draft angle.")
    rows = _divided(solid, walls)
    lost, gained = ([_named(piece, number) for number, (wall, piece, _away) in enumerate(rows, 1) if wall.gains == gains]
                    for gains in (False, True))
    out = solid
    if gained:
        out = out.fuse(gained)
    if lost:
        out = out.cut(lost)
    if not _right(out, solid, walls, strict):
        raise RuntimeError("The draft could not be made.")
    out = tidy(out)
    return out.Solids[0] if len(out.Solids) == 1 else out
