# SPDX-License-Identifier: LGPL-2.1-or-later
"""The outline of the wall that a Sweep or Loft with Thin Feature carries along.

FreeCAD's offset of a profile with arcs that meet in corners fails, and thickening the faces of a bent open profile failed
or left parts of the wall out without a message. So the outline of the wall is made in the profile's own plane first, as
Extrude does (thinwall), and then swept or lofted like any closed profile."""
import FreeCAD as App
import Part

from . import outline2d, thinwall

V = App.Vector
SPLIT = "The thin wall is too thick: it closes the inside of the profile in places."
FULL = "The thin wall is too thick for the inside of the profile."
MEETS = "The thin wall is too thick: its two ends or sides run into each other."


class WallError(RuntimeError):
    """The wall cannot be made; the text says why."""


def _plane(wire):
    """The placement that has the plane of the profile as its z = 0, or None for a straight one."""
    found = wire.findPlane()
    if found is None:
        return None
    chain = [e for e in wire.Edges if not isinstance(e.Curve, Part.Line)]
    if not chain:
        d = [e.tangentAt(e.FirstParameter) for e in wire.Edges]
        if all(d[0].cross(x).Length < 1e-6 for x in d):
            return None
    return App.Placement(wire.Vertexes[0].Point, App.Rotation(V(0, 0, 1), found.Axis))


def _moved(shape, place):
    shape = shape.copy()
    shape.Placement = place.multiply(shape.Placement)
    return shape


def _begins(outline, point, along):
    """The edges of a closed outline from its corner nearest to point, and the way round that runs with along there: the
    profiles of a loft are joined from their first corners on."""
    if len(outline.Edges) < 2:
        return outline.Edges
    chain = thinwall.outline(outline)
    k = min(range(len(chain)), key=lambda i: (chain[i].at(0.0)[0] - point).Length)
    if chain[k].at(0.0)[1].dot(along) >= -chain[k - 1].at(1.0)[1].dot(along):
        order = chain[k:] + chain[:k]
    else:
        order = (chain[:k][::-1] + chain[k:][::-1])
    return [e.edge for e in order]


def grown(wire, d):
    """A closed profile grown by d, or shrunk (d < 0), in its own plane."""
    place = _plane(wire)
    flat = _moved(wire, place.inverse())
    if thinwall.for_pieces(flat):
        try:
            faces = thinwall.faces(flat, d, 0.0, "outer") if d > 0 else thinwall.faces(flat, 0.0, -d, "inner")
        except RuntimeError as error:
            raise WallError(str(error)) from error
        if len(faces) != 1:
            raise WallError(SPLIT)
        made = Part.Wire(_begins(faces[0].OuterWire, *thinwall.outline(flat)[0].at(0.0)))
    else:
        try:
            made = outline2d.moved(flat, d)
        except ValueError as error:
            raise WallError(FULL if d < 0 else thinwall.NOT_MADE) from error
    return _moved(made, place)


def planes(build):
    """[(profile, the placement of its plane)] if build makes its shape from open profiles with a plane each, else []. A
    straight one alone has none, only its sketch has: thickening the skin of a sweep of straight ones is right."""
    profiles = getattr(build, "profiles", None) or []
    if not profiles or any(isinstance(p, Part.Vertex) or p.isClosed() for p in profiles):
        return []
    normals = getattr(build, "normals", None) or []
    normals = normals if len(normals) == len(profiles) else [None] * len(profiles)
    places = [_plane(p) for p in profiles]
    bent = [place.Rotation.multVec(V(0, 0, 1)) for place in places if place is not None]
    out = []
    for p, place, normal in zip(profiles, places, normals):
        if place is None:           # a straight one: in its sketch, or in the plane through it most like the others'
            normal = normal or (bent[0] if bent else None)
            if normal is None:
                return []
            start, along = thinwall.outline(p)[0].at(0.0)
            normal = normal - along * normal.dot(along)
            if normal.Length < 1e-3:
                return []
            place = App.Placement(start, App.Rotation(V(0, 0, 1), normal))
        out.append((p, place))
    return out


class _Outline:
    """The closed outline of the wall beside one open profile, in the profile's plane (z = 0)."""

    def __init__(self, flat, edges, widths):
        """flat: the profile. edges: the outline's, one after the other. widths: of the wall left and right of it."""
        self.edges, self.widths = edges, widths
        chain = thinwall.outline(flat)
        self.ends = [chain[0].at(0.0)[0], chain[-1].end()]
        self.sides = [self._side(chain, edge) for edge in edges]     # 0 left, 1 right, None: an end of the wall

    def _side(self, chain, edge):
        middle = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
        probe = Part.Vertex(middle)
        near = min(chain, key=lambda e: e.edge.distToShape(probe)[0])
        gap, pairs, _info = near.edge.distToShape(probe)
        if gap < 1e-6:
            return self.widths.index(0.0) if 0.0 in self.widths else None
        at = pairs[0][0]
        along = near.at((near.edge.Curve.parameter(at) - near.a) / (near.b - near.a))[1]
        side = 0 if thinwall._left(along).dot(middle - at) > 0 else 1
        return side if abs(gap - self.widths[side]) < 1e-6 else None

    def _along(self, i):
        """The outline's edge i, in the direction the edges follow each other."""
        this, after = self.edges[i], self.edges[(i + 1) % len(self.edges)]
        start = max((v.Point for v in this.Vertexes), key=lambda p: min((p - v.Point).Length for v in after.Vertexes))
        return thinwall._Edge(this, start)

    def rows(self):
        """[the numbers of the outline's edges on the left, on the right], or None where they do not follow each other."""
        rows = [[i for i, s in enumerate(self.sides) if s == side] for side in (0, 1)]
        whole = all(row and row == list(range(row[0], row[-1] + 1)) for row in rows)
        return rows if whole and len(rows[0]) + len(rows[1]) + 2 == len(self.edges) else None

    def stands(self, side):
        """[(an end of the profile, the corner of the outline beside it on that side)]."""
        out = []
        caps = [e for e, s in zip(self.edges, self.sides) if s is None]
        beside = [v.Point for e, s in zip(self.edges, self.sides) if s == side for v in e.Vertexes]
        for end in self.ends if len(caps) == 2 else ():
            cap = min(caps, key=lambda e: e.distToShape(Part.Vertex(end))[0])
            out += [(end, v.Point) for v in cap.Vertexes if any((v.Point - p).Length < 1e-6 for p in beside)]
        return out

    def corners(self, side):
        """Where the corners of a side are: 0 to 1, how far along it."""
        lengths = [self.edges[i].Length for i in self.rows()[side]]
        return [sum(lengths[:k]) / sum(lengths) for k in range(1, len(lengths))]

    def split(self, side, places):
        """Puts corners at the places on a side too."""
        row = self.rows()[side]
        old = [0.0] + self.corners(side) + [1.0]
        made = []
        for k, i in enumerate(row):
            e, cuts = self._along(i), []
            for t in places:
                if old[k] + 1e-3 < t < old[k + 1] - 1e-3:
                    u = e.edge.getParameterByLength(e.edge.Length * (t - old[k]) / (old[k + 1] - old[k]))
                    cuts.append(e.a + e.b - u if e.flip else u)
            stops = [e.a] + sorted(cuts, reverse=e.b < e.a) + [e.b]
            made += [e.edge.Curve.toShape(min(p, q), max(p, q)) for p, q in zip(stops, stops[1:])] if cuts else [e.edge]
        self.edges[row[0]:row[-1] + 1] = made
        self.sides[row[0]:row[-1] + 1] = [side] * len(made)


class Wall(float):
    """In place of the length a profile is grown by: the wall beside open ones, out on the side their skin faces and back
    on the other."""

    def __new__(cls, out, back, skin, places):
        wall = super().__new__(cls, out + back)
        wall.out, wall.back, wall.skin, wall.places, wall.rows, wall.outlines = out, back, skin, places, [], []
        wall.split = False      # a straight side got corners: they are not to be merged again
        return wall

    def around(self, wire):
        """The closed outline of the wall beside the profile."""
        if not self.outlines:
            self.outlines = self._made()
        for (p, _place), outline in zip(self.places, self.outlines):     # a sweep both ways reads its profile once for each
            if p is wire or abs(p.Length - wire.Length) < 1e-7 and (p.CenterOfMass - wire.CenterOfMass).Length < 1e-7:
                return outline
        raise WallError(thinwall.NOT_MADE)

    def _made(self):
        found = [self._outline(p, place) for p, place in self.places]
        outlines = [outline for outline, _left in found]
        if None not in [outline.rows() for outline in outlines]:
            for side in (0, 1):     # an angle to a line: the line's wall gets a corner too, as the skin has one there
                corners = [outline.corners(side) for outline in outlines]
                if len({len(places) for places in corners}) > 1:
                    self.split = True
                    places = sorted({round(t, 9) for one in corners for t in one})
                    for outline in outlines:
                        outline.split(side, places)
        out = []
        for (outline, left), (_p, place) in zip(found, self.places):
            for side in (0, 1):
                edges = [e for e, s in zip(outline.edges, outline.sides) if s == side]
                if edges and outline.widths[side] > 0:
                    row = _moved(Part.Compound(edges), place)
                    ends = [(place.multVec(a), place.multVec(b)) for a, b in outline.stands(side)]
                    self.rows.append(("out" if (side == 0) == left else "back", row, outline.widths[side], ends))
            out.append(_moved(Part.Wire(outline.edges), place))
        return out

    def _outline(self, wire, place):
        """(the _Outline of the wall beside the profile, whether out is on the left)."""
        flat = _moved(wire, place.inverse())
        chain = thinwall.outline(flat)
        point, along = chain[0].at(0.37)
        left = self._faces_left(place.multVec(point), place.Rotation.multVec(thinwall._left(along)))
        widths = (self.out, self.back) if left else (self.back, self.out)
        try:
            faces = thinwall.faces(flat, *widths)
        except RuntimeError as error:
            raise WallError(str(error)) from error
        if len(faces) != 1 or len(faces[0].Wires) != 1:
            raise WallError(MEETS)
        first, along = chain[0].at(0.0)
        edges = _begins(faces[0].OuterWire, first + thinwall._left(along) * widths[0], along)
        return _Outline(flat, edges, widths), left

    def _faces_left(self, point, left):
        near = min(self.skin.Faces, key=lambda f: f.distToShape(Part.Vertex(point))[0])
        return near.normalAt(*near.Surface.parameter(point)).dot(left) > 0
