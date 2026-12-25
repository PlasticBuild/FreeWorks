# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edge Flange, Flange Length "Up To Edge And Merge": one wall from the flange's edge to a parallel edge of another
body of the part, with a bend at both ends. The two bodies become one.

Both ends take the Flange Position (Material Inside, Material Outside or Bend Outside), the bend radius and the relief
of the flange. The wall's angles come from where the two edges lie. The wall is as wide as the part of the two edges
that lies side by side; a sheet that is wider gets the flange's relief there.

The section is worked out in the plane square to the edges: x runs out of the first sheet, y along its normal."""
import math

import FreeCAD as App
import Part

V = App.Vector
TOL = 1e-6
END = "Up To Edge And Merge"
POSITIONS = ("Material Inside", "Material Outside", "Bend Outside")


def is_on(fp):
    return getattr(fp, "SWLengthEnd", "") == END and getattr(fp, "SWMergeEdge", None) is not None


def _right(v):
    return V(v.y, -v.x, 0)


class _Sheet:
    """The end of a sheet at one of its edges: where it ends, its thickness and the way it runs."""

    def __init__(self, shape, name):
        edge = shape.getElement(name)
        if edge.Curve.TypeId != "Part::GeomLine":
            raise ValueError("Up To Edge And Merge: pick straight edges.")
        self.edge = edge
        self.solid = next((i for i, s in enumerate(shape.Solids) if any(e.isSame(edge) for e in s.Edges)), None)
        if self.solid is None:
            raise ValueError("Up To Edge And Merge: pick an edge of a sheet metal body.")
        self.point = edge.Vertexes[0].Point
        self.axis = (edge.Vertexes[-1].Point - self.point).normalize()
        found = []
        for f in shape.Solids[self.solid].Faces:
            if any(e.isSame(edge) for e in f.Edges):
                if f.Surface.TypeId != "Part::GeomPlane":
                    raise ValueError("Up To Edge And Merge: pick edges at the ends of flat sheets.")
                n = f.normalAt(0, 0)
                across = n.cross(self.axis)
                at = [(v.Point - self.point).dot(across) for v in f.Vertexes]
                found.append((max(at) - min(at), n))
        if len(found) != 2:
            raise ValueError("Up To Edge And Merge: pick edges at the ends of flat sheets.")
        found.sort(key=lambda x: x[0])
        (self.thickness, self.out), (_width, self.normal) = found       # the narrow face is the sheet's end
        if abs(self.out.dot(self.normal)) > 1e-5:
            raise ValueError("Up To Edge And Merge: the sheet's end must be square to the sheet.")


class _Bend:
    """One end of the wall in the section: d the way the sheet runs out, v the way the wall leaves, both unit."""

    def __init__(self, corners, d, v, t, r, position):
        turn = d.x * v.y - d.y * v.x
        angle = math.atan2(abs(turn), d.dot(v))
        if angle < math.radians(0.5):
            raise ValueError("Up To Edge And Merge: the two sheets lie in line, there is nothing to bend.")
        if angle > math.radians(175):
            raise ValueError("Up To Edge And Merge: the wall would fold back on its own sheet.")
        self.turn = 1 if turn > 0 else -1
        self.sheet_side = _right(d) * self.turn         # the outside of the bend, on the sheet and on the wall
        self.wall_side = _right(v) * self.turn
        half = math.tan(angle / 2)
        self.setback = (r + t) * half
        ahead = {"Material Outside": t * half, "Bend Outside": self.setback}.get(position, 0.0)
        end = max(corners, key=lambda p: p.dot(self.sheet_side))
        self.sharp = end + d * ahead                    # where the outsides of the sheet and the wall would meet
        self.cut = self.setback - ahead                 # how much of the sheet the bend takes
        self.d, self.v, self.t, self.r = d, v, t, r

    def points(self):
        """(sheet end outside, inside, wall end outside, inside, centre)."""
        a, b = self.sharp - self.d * self.setback, self.sharp + self.v * self.setback
        return (a, a - self.sheet_side * self.t, b, b - self.wall_side * self.t,
                a - self.sheet_side * (self.r + self.t))

    def middle(self, radius):
        way = self.sheet_side + self.wall_side
        return self.points()[4] + way.normalize() * radius


def section(first, second, d2, t, r, position):
    """The two bends of the wall. first, second: the two corners of each sheet's end; the first sheet runs along +x,
    the second along d2."""
    d1 = V(1, 0, 0)
    u = ((second[0] + second[1]) * 0.5 - (first[0] + first[1]) * 0.5).normalize()
    for _n in range(100):
        a, b = _Bend(first, d1, u, t, r, position), _Bend(second, d2, u * -1, t, r, position)
        w = b.sharp - a.sharp
        if w.Length < TOL:
            raise ValueError("Up To Edge And Merge: the two edges are too close together.")
        new = V(w).normalize()
        if a.wall_side.dot(b.wall_side) < 0:            # a Z: the bends' outsides lie on the wall's two faces
            if w.Length <= t:
                raise ValueError("Up To Edge And Merge: the two edges are too close together.")
            lean = -a.turn * math.asin(t / w.Length)
            new = V(new.x * math.cos(lean) - new.y * math.sin(lean), new.x * math.sin(lean) + new.y * math.cos(lean), 0)
        if (new - u).Length < 1e-12:
            break
        u = new
    a, b = _Bend(first, d1, u, t, r, position), _Bend(second, d2, u * -1, t, r, position)
    if (b.points()[2] - a.points()[2]).dot(u) < 1e-4:
        raise ValueError("Up To Edge And Merge: two bends of this radius do not fit between the edges. Use a smaller "
                         "bend radius.")
    return a, b


def _wall_face(a, b, at):
    """The wall with its two bends as a face of the section."""
    ao, ai, wo, wi, _c = a.points()
    bo, bi, xo, xi, _c = b.points()
    if a.wall_side.dot(b.wall_side) < 0:        # seen from the first bend's outside
        far, near, far_mid, near_mid = (xi, bi), (xo, bo), b.r, b.r + b.t
    else:
        far, near, far_mid, near_mid = (xo, bo), (xi, bi), b.r + b.t, b.r

    def arc(p, m, q):
        return [] if (q - p).Length < TOL else [Part.Arc(at(p), at(m), at(q)).toShape()]

    def line(p, q):
        return [] if (q - p).Length < TOL else [Part.LineSegment(at(p), at(q)).toShape()]
    edges = (arc(ao, a.middle(a.r + a.t), wo) + line(wo, far[0]) + arc(far[0], b.middle(far_mid), far[1])
             + line(far[1], near[1]) + arc(near[1], b.middle(near_mid), near[0]) + line(near[0], wi)
             + arc(wi, a.middle(a.r), ai) + line(ai, ao))
    return Part.Face(Part.Wire(Part.__sortEdges__(edges)))


def relief(fp, t):
    """(kind, width, depth past the bend) of the flange's relief."""
    from . import smrelief
    found = smrelief.of(fp)
    if found["on"]:
        return found["kind"], found["ratio"] * t, found["ratio"] * t
    return found["kind"], found["w"], found["d"]


def _bends(shape, one, two, r, position):
    """The sheets at the two edges, the two bends of the wall and the axes of the section."""
    a, b = _Sheet(shape, one), _Sheet(shape, two)
    if a.solid == b.solid:
        raise ValueError("Up To Edge And Merge: pick an edge of another body.")
    if a.axis.cross(b.axis).Length > 1e-5:
        raise ValueError("Up To Edge And Merge: the two edges must be parallel.")
    t = a.thickness
    if abs(t - b.thickness) > 1e-4:
        raise ValueError("Up To Edge And Merge: the two bodies must have the same thickness.")
    x, y = a.out, a.normal
    z = x.cross(y)

    def flat(p):
        p = p - a.point
        return V(p.dot(x), p.dot(y), 0)
    ends = [(flat(s.point), flat(s.point - s.normal * t)) for s in (a, b)]
    return a, b, section(ends[0], ends[1], V(b.out.dot(x), b.out.dot(y), 0).normalize(), t, r, position), (x, y, z)


def merge(shape, one, two, r, position, cut):
    """shape with a wall from its edge one to its edge two. cut: relief()."""
    a, b, bends, (x, y, z) = _bends(shape, one, two, r, position)
    t = a.thickness
    spans = [sorted((v.Point - a.point).dot(z) for v in s.edge.Vertexes) for s in (a, b)]
    low, high = max(s[0] for s in spans), min(s[1] for s in spans)
    if high - low < 1e-3:
        raise ValueError("Up To Edge And Merge: the two edges do not lie side by side.")

    def at(level):
        return lambda p: a.point + x * p.x + y * p.y + z * level
    wall = _wall_face(bends[0], bends[1], at(low)).extrude(z * (high - low))
    solids = list(shape.Solids)
    kind, width, deep = cut
    for sheet, bend, span in zip((a, b), bends, spans):
        inside = bend.sheet_side * -t
        start = bend.points()[0]                        # on the sheet's outside, where the bend begins

        def slab(z0, z1, back, start=start, bend=bend, inside=inside):
            p, q = start - bend.d * back, start + bend.d * bend.cut
            to = at(z0)
            return Part.Face(Part.makePolygon([to(p), to(q), to(q + inside), to(p + inside), to(p)])).extrude(z * (z1 - z0))
        tools = [slab(low, high, 0.0)] if bend.cut > TOL else []
        for wide, z0, z1 in ((span[0] < low - 1e-4, low - width, low), (span[1] > high + 1e-4, high, high + width)):
            if not wide:
                continue
            if kind == "Obround" and deep > width / 2 > TOL:
                tools.append(slab(z0, z1, deep - width / 2))
                middle = at((z0 + z1) / 2)
                foot = start - bend.d * (deep - width / 2)
                tools.append(Part.makeCylinder(width / 2, t, middle(foot), middle(foot + inside) - middle(foot)))
            else:
                tools.append(slab(z0, z1, deep))
        if tools:
            solids[sheet.solid] = solids[sheet.solid].cut(tools)
    joined = solids[a.solid].fuse([wall, solids[b.solid]])
    if len(joined.Solids) != 1 or not joined.isValid():
        raise ValueError("Up To Edge And Merge: the wall could not be joined to both bodies.")
    rest = [s for i, s in enumerate(solids) if i not in (a.solid, b.solid)]
    return Part.makeCompound([joined.Solids[0]] + rest) if rest else joined.Solids[0]


def _what(fp):
    position = fp.SWOffsetFrom if fp.SWOffsetFrom in POSITIONS else POSITIONS[0]
    return fp.baseObject[0].Shape, fp.baseObject[1][0], fp.SWMergeEdge[1][0], float(fp.radius), position


def angle(fp):
    """The angle of the wall's first bend, in degrees."""
    try:
        bend = _bends(*_what(fp))[2][0]
        return math.degrees(bend.d.getAngle(bend.v))
    except Exception:
        return 90.0


def build(fp):
    """The part with the flange fp."""
    what = _what(fp)
    return merge(*what, relief(fp, _Sheet(what[0], what[1]).thickness))
