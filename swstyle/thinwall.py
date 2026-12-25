"""The wall of a Thin Feature, looked at and, where FreeCAD's offset goes wrong, made piece by piece.

FreeCAD's offset of an outline with arcs that meet in corners often gives nothing for one side of the wall, or a face
that crosses the outline, both without a message, and it can end FreeCAD. For such an outline pieces() makes the wall
from one band beside every edge and one piece in every outer corner, and wrong() asks points beside every edge whether
the wall is where it belongs. Outlines of straight lines, and those without corners, are still offset by FreeCAD."""
import math

import FreeCAD as App
import Part

V = App.Vector
FRACTIONS = (0.02, 0.1, 0.29, 0.5, 0.71, 0.9, 0.98)


def _log(where, err):
    from .log import log
    log("thinwall.py:" + where, err)


class _Edge:
    """An edge of the outline in the outline's direction."""

    def __init__(self, edge, start):
        self.edge = edge
        a, b = edge.FirstParameter, edge.LastParameter
        self.flip = (edge.valueAt(a) - start).Length > (edge.valueAt(b) - start).Length
        if (edge.valueAt(a) - edge.valueAt(b)).Length < 1e-7:       # one closed curve
            self.flip = edge.Orientation == "Reversed"
        self.a, self.b = (b, a) if self.flip else (a, b)

    def at(self, t):
        """(point, direction) at the fraction t of the edge."""
        u = self.a + (self.b - self.a) * t
        d = self.edge.tangentAt(u)
        if d.dot(self.edge.derivative1At(u)) < 0:       # tangentAt turns with the edge's orientation
            d = d * -1
        return self.edge.valueAt(u), (d * -1 if self.flip else d)

    def end(self):
        return self.at(1.0)[0]


MARK = "WallPieces"
TOO_THICK = "The thin wall is too thick: nothing is left inside the outline."
NOT_MADE = "The thin wall could not be made. Try a smaller thickness, or the other side of the outline."


def outline(wire):
    """[_Edge] the wire's edges, one after the other."""
    edges = wire.OrderedEdges
    if not edges:
        return []
    if len(edges) == 1:
        first = wire.OrderedVertexes[0].Point
    else:
        ends = [edges[0].Vertexes[0].Point, edges[0].Vertexes[-1].Point]
        near = [v.Point for v in edges[1].Vertexes]
        gap = [min((p - q).Length for q in near) for p in ends]
        first = ends[0] if gap[0] > gap[1] else ends[1]
        if abs(gap[0] - gap[1]) < 1e-7:                 # two edges that share both ends
            first = wire.OrderedVertexes[0].Point
    out = []
    for e in edges:
        out.append(_Edge(e, first))
        first = out[-1].end()
    return out


def _left(direction):
    return V(-direction.y, direction.x, 0)


def _corners(chain, closed):
    """[(point, direction before, direction after)] where the outline has a corner."""
    pairs = list(zip(chain, chain[1:])) + ([(chain[-1], chain[0])] if closed and len(chain) > 1 else [])
    out = []
    for one, two in pairs:
        p, u = one.at(1.0)
        w = two.at(0.0)[1]
        if abs(u.cross(w).z) > 1e-6 or u.dot(w) < 0:
            out.append((p, u, w, one, two))
    return out


class _Rough:
    """The faces as polygons. Asking a face with a hundred edges for one point takes 5 ms, and the outline's distance 2 ms;
    here both answers come at once. What they say is only taken when it is what the caller hopes for."""

    def __init__(self, faces, fine):
        self.faces = []
        for f in faces:
            low, high = f.BoundBox.YMin, f.BoundBox.YMax
            count = max(1, 4 * len(f.Edges))
            step = max((high - low) / count, 1e-9)
            rows = {}
            for w in f.Wires:
                for e in w.Edges:
                    points = [(p.x, p.y) for p in e.discretize(Deflection=fine)] if not isinstance(e.Curve, Part.Line) else \
                        [(v.X, v.Y) for v in (e.Vertexes[0], e.Vertexes[-1])]
                    for a, b in zip(points, points[1:]):
                        first, last = sorted((int((a[1] - low) // step), int((b[1] - low) // step)))
                        for k in range(first, last + 1):
                            rows.setdefault(k, []).append((a, b))
            self.faces.append((low, step, rows))

    def inside(self, q):
        for low, step, rows in self.faces:
            odd = False
            for a, b in rows.get(int((q.y - low) // step), ()):
                if (a[1] > q.y) != (b[1] > q.y) and q.x < a[0] + (q.y - a[1]) * (b[0] - a[0]) / (b[1] - a[1]):
                    odd = not odd
            if odd:
                return True
        return False


def wrong(face, wire, left, right):
    """How many of the points beside the outline are not where the wall belongs. left, right: the wall's
    thickness on each side of the outline's direction."""
    if face is None or face.isNull() or not face.Faces:
        return 999
    chain = outline(wire)
    corners = _corners(chain, wire.isClosed())
    faces = face.Faces
    rough = _Rough(faces, 0.005 * max(left, right))
    boxes = [(e, e.edge.BoundBox) for e in chain]
    bad = 0
    for e in chain:
        for t in FRACTIONS:
            p, d = e.at(t)
            n = _left(d)
            for h, inside in ((left * 0.5, True), (left * 0.97, True), (left * 1.04 or right * 0.04, False),
                              (-right * 0.5, True), (-right * 0.97, True), (-(right * 1.04 or left * 0.04), False)):
                if abs(h) < 1e-6:
                    continue
                q = p + n * h
                room, at = abs(h) + 1e-6, None
                for other, box in boxes:                                    # another part of the outline is nearer
                    if other is e and isinstance(e.edge.Curve, Part.Line):
                        continue
                    if box.XMin - room < q.x < box.XMax + room and box.YMin - room < q.y < box.YMax + room:
                        at = at or Part.Vertex(q)
                        if other.edge.distToShape(at)[0] < abs(h) * 0.999:
                            break
                else:
                    other = None
                if other is not None:
                    continue
                if not inside:
                    thick = left if h > 0 else right        # a corner's outer side reaches farther
                    if thick and any((q - c[0]).Length < _reach(c, thick) for c in corners):
                        continue
                if rough.inside(q) != inside and any(f.isInside(q, 1e-6, True) for f in faces) != inside:
                    bad += 1
    return bad


def _reach(corner, thick):
    """How far the wall's outer corner may lie from the outline's."""
    half = math.acos(max(-1.0, min(1.0, corner[1].dot(corner[2])))) / 2.0
    return 1.1 * thick / max(math.cos(half), 1e-3)


# ---- the wall from pieces -----------------------------------------------------------------

def _offset_radius(edge, h):
    """The radius of a round edge moved h to the left of its direction (_Edge)."""
    c = edge.edge.Curve
    p, d = edge.at(0.5)
    away = (p - c.Center).dot(_left(d)) > 0
    return c.Radius + h if away else c.Radius - h


def _band(edge, left, right):
    """[face] the band beside one edge, `left` wide on the left of its direction and `right` on the other side."""
    curve = edge.edge.Curve
    p0, d0 = edge.at(0.0)
    p1, d1 = edge.at(1.0)
    n0, n1 = _left(d0), _left(d1)
    if isinstance(curve, Part.Line):
        return [_plate([p0 + n0 * left, p0 - n0 * right, p1 - n1 * right, p1 + n1 * left])]
    if isinstance(curve, Part.Circle):
        c = curve.Center
        r1, r2 = sorted(max(0.0, _offset_radius(edge, h)) for h in (left, -right))
        full = (p0 - p1).Length < 1e-7
        if full:
            discs = [Part.Face(Part.Wire(Part.Circle(c, V(0, 0, 1), r).toShape())) for r in (r2, r1) if r > 1e-7]
            return discs[0].cut(discs[1]).Faces if len(discs) > 1 else discs
        m = edge.at(0.5)[0]
        out = [(q - c).normalize() for q in (p0, m, p1)]
        arc = Part.Arc(*[c + o * r2 for o in out]).toShape()
        if r1 > 1e-7:
            rim = [Part.LineSegment(c + out[2] * r2, c + out[2] * r1).toShape(),
                   Part.Arc(*[c + o * r1 for o in reversed(out)]).toShape(),
                   Part.LineSegment(c + out[0] * r1, c + out[0] * r2).toShape()]
        else:
            rim = [Part.LineSegment(c + out[2] * r2, c).toShape(), Part.LineSegment(c, c + out[0] * r2).toShape()]
            if abs(out[0].cross(out[2]).z) < 1e-9:      # half a circle: its two ends are one line
                rim = [Part.LineSegment(c + out[2] * r2, c + out[0] * r2).toShape()]
        return [Part.Face(Part.Wire([arc] + rim))]
    wire = Part.Wire([edge.edge])
    faces = []
    for h in (left, -right):
        if abs(h) < 1e-9:
            continue
        best = None
        for d in (h, -h):       # which sign lies on which side is not the same for every curve
            try:
                got = wire.makeOffset2D(d, join=0, fill=True, openResult=True)
            except Exception:
                continue
            bad = wrong(got, wire, max(h, 0.0), max(-h, 0.0))
            if best is None or bad < best[0]:
                best = (bad, got)
        if best is None:
            raise RuntimeError("no wall beside a curve")
        faces += best[1].Faces
    return faces


def _plate(points):
    return Part.Face(Part.makePolygon(points + points[:1]))


def _line_or_circle(edge, h):
    """The endless curve that goes on from the edge moved h to its left: ("L", point, direction) or
    ("C", centre, radius, turn) with turn 1 against the clock."""
    curve = edge.edge.Curve
    if isinstance(curve, Part.Circle):
        r = _offset_radius(edge, h)
        if r > 1e-6:
            p, d = edge.at(0.5)
            return "C", curve.Center, r, 1 if (p - curve.Center).cross(d).z > 0 else -1
    return None


def _crossings(one, two):
    """The points where two endless curves of the plane meet."""
    if one[0] == "L" and two[0] == "L":
        k = one[2].cross(two[2]).z
        return [] if abs(k) < 1e-12 else [one[1] + one[2] * ((two[1] - one[1]).cross(two[2]).z / k)]
    if one[0] == "C" and two[0] == "L":
        one, two = two, one
    if one[0] == "L":
        p, d, c, r = one[1], one[2], two[1], two[2]
        foot = p + d * (c - p).dot(d)
        q = r * r - (foot - c).dot(foot - c)
        return [] if q < 0 else [foot + d * s for s in (math.sqrt(q), -math.sqrt(q))]
    c1, r1, c2, r2 = one[1], one[2], two[1], two[2]
    w = c2 - c1
    if w.Length < 1e-9:
        return []
    x = (w.Length ** 2 + r1 * r1 - r2 * r2) / (2 * w.Length)
    q = r1 * r1 - x * x
    if q < 0:
        return []
    u = w * (1.0 / w.Length)
    return [c1 + u * x + _left(u) * s for s in (math.sqrt(q), -math.sqrt(q))]


def _way(curve, start, point, sense):
    """The length along the curve from start to point, forwards (sense 1) or backwards (-1); None for a point behind."""
    if curve[0] == "L":
        s = (point - start).dot(curve[2]) * sense
        return s if s > -1e-9 else None
    a, b = start - curve[1], point - curve[1]
    t = math.atan2(a.cross(b).z, a.dot(b)) * curve[3] * sense
    if t < -1e-9:
        t += 2 * math.pi
    return t * curve[2] if t < math.pi * 0.75 else None


def _piece(curve, start, point, sense):
    if curve[0] == "L":
        return Part.LineSegment(start, point).toShape()
    a = start - curve[1]
    t = _way(curve, start, point, sense) / curve[2] * curve[3] * sense / 2.0
    mid = curve[1] + V(a.x * math.cos(t) - a.y * math.sin(t), a.x * math.sin(t) + a.y * math.cos(t), 0)
    return Part.Arc(start, mid, point).toShape()


def _corner(corner, left, right):
    """The piece that fills the outer side of a corner: both sides of the wall go on until they meet."""
    p, u, w, one, two = corner
    h = -right if u.cross(w).z > 0 else left
    if abs(h) < 1e-9:
        return None
    a, b = p + _left(u) * h, p + _left(w) * h
    if (a - b).Length < 2e-7:
        return None
    first = _line_or_circle(one, h) or ("L", a, u)
    second = _line_or_circle(two, h) or ("L", b, w)
    for c1, c2 in ((first, second), (("L", a, u), ("L", b, w))):        # where round sides miss each other: straight on
        ways = []
        for x in _crossings(c1, c2):
            s, t = _way(c1, a, x, 1), _way(c2, b, x, -1)
            if s is not None and t is not None and s > 1e-7 and t > 1e-7:
                ways.append((s + t, x))
        if ways:
            far, x = min(ways, key=lambda q: q[0])
            if far > 40 * abs(h):
                break
            try:
                face = Part.Face(Part.Wire([Part.LineSegment(p, a).toShape(), _piece(c1, a, x, 1), _piece(c2, x, b, 1),
                                            Part.LineSegment(b, p).toShape()]))
                if face.isValid():
                    return face
            except Exception as err:
                _log("corner", err)
    out = (u - w).normalize()           # the outline turns back on itself: a round end, as FreeCAD's offset makes it
    return Part.Face(Part.Wire([Part.LineSegment(b, p).toShape(), Part.LineSegment(p, a).toShape(),
                                Part.Arc(a, p + out * abs(h), b).toShape()]))


def _behind(corner, left, right):
    """[(edge, side, face)] at the inner side of a sharp corner the band of each edge comes out behind the other edge:
    the part to take away from it."""
    p, u, w, one, two = corner
    turn = u.cross(w).z
    h = left if turn > 0 else right         # the inner side's thickness
    if u.dot(w) > -1e-3 or h < 1e-9:        # no sharper than a right angle
        return []
    around = Part.Face(Part.Wire(Part.Circle(p, V(0, 0, 1), min(1.05 * h / max(abs(turn), 1e-3), 50 * h)).toShape()))
    out = []
    for edge, other in ((one, two), (two, one)):
        back = _band(other, 0.0 if turn > 0 else h, h if turn > 0 else 0.0)
        out.append((edge, turn > 0, back[0].common(around)))
    return out


def _side(chain, corners, closed, width, on_left):
    """[face] the parts of the wall on one side of the outline."""
    left, right = (width, 0.0) if on_left else (0.0, width)
    cuts = [] if closed else [c for corner in corners for c in _behind(corner, left, right)]
    parts = []
    for e in chain:
        band = _band(e, left, right)
        away = [c[2] for c in cuts if c[0] is e and c[1] == on_left and c[2].Faces]
        parts += [f for b in band for f in b.cut(away).Faces] if away else band
    return parts + [f for f in (_corner(c, left, right) for c in corners) if f is not None]


def _one(parts):
    parts = [f if f.normalAt(0, 0).z > 0 else f.reversed() for f in parts]
    if len(parts) < 2:
        return parts
    return parts[0].multiFuse(parts[1:]).removeSplitter().Faces


def pieces(wire, left, right):
    """[face] the wall beside the outline as one face (several where it does not hang together)."""
    chain = outline(wire)
    closed = wire.isClosed()
    corners = _corners(chain, closed)
    sides = [_side(chain, corners, closed, width, on_left) if width > 1e-9 else []
             for width, on_left in ((left, True), (right, False))]
    if closed:
        area = Part.Face(wire)
        p, d = chain[0].at(0.31)
        inside = area.isInside(p + _left(d) * (1e-3 * max(left, right)), 1e-7, True)
        for i, within in ((0, inside), (1, not inside)):
            if sides[i]:
                whole = Part.makeCompound(_one(sides[i]))
                sides[i] = (whole.common(area) if within else whole.cut(area)).Faces
    return _one(sides[0] + sides[1])


def for_pieces(wire):
    """The outline has a corner with an arc or another curve: not for FreeCAD's offset."""
    return any(not isinstance(e.edge.Curve, Part.Line) for c in _corners(outline(wire), wire.isClosed())
               for e in (c[3], c[4]))


def faces(wire, outside, inside, part="wall"):
    """[face] what contours.thin_faces gives for one outline. outside, inside: the thickness on the outside and the
    inside of a closed outline, on the left and the right of an open one."""
    closed = wire.isClosed()
    left, right = outside, inside
    if closed:
        area = Part.Face(wire)
        p, d = outline(wire)[0].at(0.31)
        if area.isInside(p + _left(d) * (1e-3 * max(left, right)), 1e-7, True):
            left, right = inside, outside
    wall = pieces(wire, left, right)
    if not wall or any(not f.isValid() for f in wall) or wrong(Part.makeCompound(wall), wire, left, right):
        raise RuntimeError(NOT_MADE)
    if not closed:
        return wall
    inner = area.cut(wall).Faces if inside > 0 else [area]
    if not inner:
        raise RuntimeError(TOO_THICK)
    if part == "inner":
        return inner
    if part == "outer":
        return _one([area] + wall) if outside > 0 else [area]
    return wall


# ---- walls saved before -------------------------------------------------------------------

def _key(obj):
    """What the wall of a profile object is made from: (settings and kinds of geometry, points)."""
    words = [str(getattr(obj, n)) for n in ("Picks", "ThinType", "ThinT1", "ThinT2", "ThinReverse", "CapEnds",
                                            "AutoFillet", "FilletRadius")]
    points = []
    sketch = obj.Sketch
    for i, g in enumerate(sketch.Geometry if sketch is not None else ()):
        if not sketch.getConstruction(i) and g.TypeId != "Part::GeomPoint":
            words.append(g.TypeId)
            points += g.toShape().discretize(4)
    return words, points


def _same(one, two):
    return one[0] == two[0] and len(one[1]) == len(two[1]) and \
        all((p - q).Length < 1e-6 for p, q in zip(one[1], two[1]))


def add_mark(obj, new):
    """The hidden property that says how the profile object makes its wall. False: as FreeCAD's offset gave it when
    the part was saved, so that its faces keep their numbers."""
    if MARK not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", MARK, "Thin Feature", "The wall is made piece by piece where the outline "
                        "has corners with arcs", 8 | 16, False, True)
        if new:
            setattr(obj, MARK, True)


def remember(obj):
    """A part was opened: its wall stays as it is until the outline or the wall's settings change."""
    obj.Proxy.saved_wall = _key(obj) if obj.Thin and not getattr(obj, MARK, True) else None


def own(opts):
    """This wall is made piece by piece where that is needed."""
    if getattr(opts, MARK, True):
        return True
    saved = getattr(getattr(opts, "Proxy", None), "saved_wall", None)
    if saved is not None and _same(saved, _key(opts)):
        return False
    setattr(opts, MARK, True)
    return True
