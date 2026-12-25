# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Lofted-Bend (Sheet Metal tab).

A sheet metal part lofted between two open profiles (a square-to-round transition, say), as in SolidWorks:
- Manufacturing Method: Bent (flat facets with bend lines between them, as a press brake makes it) or
  Formed (one smooth surface, as rolled).
- Profiles: the two open sketches, with up and down to swap them.
- Faceting Options (Bent): Chord Tolerance, Number of Bends, Segment Length or Segment Angle, the Facet Value,
  and Refer to endpoint (on: the bends at a sharp profile corner meet there; off: a small arc takes the corner's
  place and every bend has its own end).
- Bent also has Sheet Metal Gauges, the thickness, Reverse direction, Symmetric, the bend radius, Bend Allowance and
  Auto Relief (the part's default for the flanges added later).
- Formed has the thickness and its direction, and Bend Line Control: the number of bend lines in the flat pattern, or
  their maximum deviation.
The flat pattern is the lofted sheet developed flat with its bend allowance, and its bend lines.
Lofted bends made before (Version 1 or 2) keep their shape until something is changed on their page.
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
import FreeCADGui as Gui
import Part

from . import naming, smlive, smloftround, smrelief

COMMAND = "SWStyle_SMLoftedBend"
TITLE = "Lofted Bends"
LABEL = "Lofted-Bend"
GROUP = "Lofted Bend"
ICON = "SheetMetal_AddBaseShape"
V = App.Vector
MESSAGE = "Select two open sketches for the profiles."
FACETING = ["Chord Tolerance", "Number of Bends", "Segment Length", "Segment Angle"]
FORMED_ANGLE = 3.0
LINE_MODES = ["Number of bend lines", "Maximum deviation"]
VERSION = 3         # 1: sharp bends, facets paired by length, flat pattern without bend allowance
#                     2: an outer corner where three facets nearly bend about one line can run out of the sheet (_calm)
CALM = 0.02         # the part of the thickness that a corner's facets may be off by to keep it beside its corner


# ================================================================ geometry
def profile_wire(sketch_shape):
    """The open wire of a profile sketch, else None."""
    wires = sketch_shape.Wires
    if len(wires) != 1 or wires[0].isClosed():
        return None
    return wires[0]


def _breaks(edge, kind, value, from_end, joined=None):
    """Distances along one edge where the profile is cut into facets (its ends included). joined (version 2): how many
    of the edge's ends go on in the profile; a bend falls on those too."""
    length = edge.Length
    if edge.Curve.TypeId == "Part::GeomLine":
        return [0.0, length]
    if kind == "Chord Tolerance":
        if value <= 0:
            raise ValueError("The chord tolerance must be more than 0.")
        a = edge.FirstParameter
        ds = [abs(edge.Curve.length(a, edge.Curve.parameter(p))) for p in edge.discretize(Deflection=value)]
        ds[0], ds[-1] = 0.0, length
        return sorted(ds)
    if kind == "Number of Bends":
        n = max(1, int(round(value)) + 1 - (joined or 0))
    elif kind == "Segment Length":
        if value <= 0:
            raise ValueError("The segment length must be more than 0.")
        if from_end and joined is None:
            ds = [k * value for k in range(int(length // value + 1e-9) + 1)]
            if length - ds[-1] > 1e-6:
                ds.append(length)
            return ds
        n = max(1, int(math.ceil(length / value - 1e-9)))
    else:
        if value <= 0:
            raise ValueError("The segment angle must be more than 0.")
        n = max(1, int(math.ceil(math.degrees(_turn(edge)) / value - 1e-9)))
    return [length * k / n for k in range(n + 1)]


def _turn(edge):
    """How far the edge's direction turns from end to end (radians)."""
    if hasattr(edge.Curve, "Radius"):
        return abs(edge.LastParameter - edge.FirstParameter)
    pts = edge.discretize(64)
    total = 0.0
    for p, q, r in zip(pts, pts[1:], pts[2:]):
        u, w = q - p, r - q
        if u.Length > 1e-12 and w.Length > 1e-12:
            total += math.acos(max(-1.0, min(1.0, u.normalize().dot(w.normalize()))))
    return total


def _runs(wire):
    """The wire's edges in order, each with whether it runs forwards."""
    out = []
    end = wire.OrderedVertexes[0].Point
    for e in wire.OrderedEdges:
        a = e.valueAt(e.FirstParameter)
        forward = (a - end).Length < 1e-6
        out.append((e, forward))
        end = e.valueAt(e.LastParameter if forward else e.FirstParameter)
    return out


def _point_at(edge, d, length):
    """The point d along the edge (its own ends exactly: past them FreeCAD refuses, by a rounding error)."""
    if d <= 1e-9 or d >= length - 1e-9:
        return edge.valueAt(edge.FirstParameter if d <= 1e-9 else edge.LastParameter)
    return edge.valueAt(edge.getParameterByLength(d))


def polyline(wire, kind, value, from_end, version=1):
    """The points where a profile is cut into facets, with their share of its length (0..1)."""
    pts, shares = [], []
    total = wire.Length
    done = 0.0
    runs = _runs(wire)
    for k, (e, forward) in enumerate(runs):
        length = e.Length
        joined = None if version < 2 else (k > 0) + (k < len(runs) - 1)
        for d in _breaks(e, kind, value, from_end, joined):
            along = d if forward else length - d
            p = _point_at(e, d, length)
            if not forward:
                continue
            if pts and (p - pts[-1]).Length < 1e-7:
                continue
            pts.append(p)
            shares.append((done + along) / total)
        if not forward:
            for d in reversed(_breaks(e, kind, value, from_end, joined)):
                p = _point_at(e, d, length)
                if pts and (p - pts[-1]).Length < 1e-7:
                    continue
                pts.append(p)
                shares.append((done + length - d) / total)
        done += length
    shares[0], shares[-1] = 0.0, 1.0
    return pts, shares


def _same_way(p, q):
    """Whether two point rows run the same way (their starts nearer each other than crossed)."""
    return (p[0] - q[0]).Length + (p[-1] - q[-1]).Length <= (p[0] - q[-1]).Length + (p[-1] - q[0]).Length


def _flip(q, sq):
    return list(reversed(q)), [1.0 - s for s in reversed(sq)]


def triangles(p, sp, q, sq):
    """Zip two point rows into triangles by their share of length: [(a, b, c)], and the rulings between."""
    tris = []
    i = j = 0
    rulings = [(p[0], q[0])]
    while i < len(p) - 1 or j < len(q) - 1:
        step_p = j >= len(q) - 1 or (i < len(p) - 1 and sp[i + 1] <= sq[j + 1])
        if step_p:
            tris.append((p[i], p[i + 1], q[j]))
            i += 1
        else:
            tris.append((p[i], q[j + 1], q[j]))
            j += 1
        rulings.append((p[i], q[j]))
    return tris, rulings


def _calm(ns, t):
    """Where a corner goes when it stays in the plane the normals ns turn in, or None when it would be more than CALM
    of the thickness t off a facet. The facets of a smooth profile turn about nearly one line at a point: the one point
    that is on all their offset planes is then far away along that line."""
    a, b = max(((n, m) for n in ns for m in ns), key=lambda pair: pair[0].getAngle(pair[1]))
    line = a.cross(b)
    if line.Length < 1e-9:
        return None
    u = (a + b).normalize()
    w = line.normalize().cross(u)
    parts = [(n.dot(u), n.dot(w)) for n in ns]
    uu, uw, ww = (sum(f(x, y) for x, y in parts) for f in (lambda x, y: x * x, lambda x, y: x * y, lambda x, y: y * y))
    tu, tw = t * sum(x for x, _y in parts), t * sum(y for _x, y in parts)
    det = uu * ww - uw * uw
    if abs(det) < 1e-12:
        return None
    x = u * ((tu * ww - tw * uw) / det) + w * ((uu * tw - uw * tu) / det)
    return x if max(abs(n.dot(x) - t) for n in ns) <= CALM * abs(t) else None


def _calm_offset(p, normals, t):
    return _plane_offset(p, normals, t, True)


def _plane_offset(p, normals, t, calm=False):
    """The point t off every facet plane through p (as near as can be when more than three)."""
    ns = []
    for n in normals:
        if all(abs(n.dot(m)) < 1 - 1e-9 for m in ns):
            ns.append(n)
    if len(ns) == 1:
        return p + ns[0] * t
    # least squares: n_i . x = t for every plane, x the offset; keep x in the planes' span
    a = [[sum(n[r] * n[c] for n in ns) for c in range(3)] for r in range(3)]
    b = [sum(n[r] * t for n in ns) for r in range(3)]
    if len(ns) == 2:
        # two planes: the offset is in their span, x = u n0 + w n1
        d = ns[0].dot(ns[1])
        u = w = t / (1 + d)
        return p + ns[0] * u + ns[1] * w
    x = _calm(ns, t) if calm else None
    if x is not None:
        return p + x
    m = App.Matrix(a[0][0], a[0][1], a[0][2], 0, a[1][0], a[1][1], a[1][2], 0, a[2][0], a[2][1], a[2][2], 0)
    try:
        x = m.inverse().multVec(V(*b))
    except Exception:
        avg = sum(ns, V()).normalize()
        x = avg * t
    return p + x


def _sides(thickness, reverse, symmetric):
    """The sheet's two sides along the facets' normals."""
    if symmetric:
        return -thickness / 2, thickness / 2
    return (-thickness, 0.0) if reverse else (0.0, thickness)


def _face_of(points):
    """The face with these corners (some can be the same), or None when it has no area."""
    out = []
    for p in points:
        if not out or (p - out[-1]).Length > 1e-6:
            out.append(p)
    if len(out) > 1 and (out[0] - out[-1]).Length <= 1e-6:
        out.pop()
    if len(out) < 3:
        return None
    n = V()
    for p, q in zip(out[1:], out[2:]):
        n += (p - out[0]).cross(q - out[0])
    if n.Length < 1e-12:
        return None
    n.normalize()
    if len(out) == 4 and max(abs(n.dot(p - out[0])) for p in out) > 1e-7:
        return Part.makeRuledSurface(Part.makeLine(out[0], out[3]), Part.makeLine(out[1], out[2]))
    return Part.Face(Part.makePolygon(out + [out[0]]))


def _sewn(faces):
    sh = Part.makeShell(faces)
    sh.ElementMap = {}      # made from points: sewShape() would leave the few names there are on other edges
    sh.sewShape()
    solid = Part.makeSolid(sh)
    if solid.Volume < 0:
        solid.reverse()
    return solid.removeSplitter()


def faceted_solid(tris, thickness, reverse, symmetric, whole=False, offset=_plane_offset):
    """A sheet of flat facets thickened: every facet moved its thickness off along its normal. Returns the solid and
    where each point went: {point key: (on the low side, on the high side)}."""
    def key(p):
        return (round(p.x, 6), round(p.y, 6), round(p.z, 6))
    normals = {}
    good = []
    for t in tris:
        n = (t[1] - t[0]).cross(t[2] - t[0])
        if n.Length < 1e-9:
            continue
        n.normalize()
        good.append(t)
        for x in t:
            normals.setdefault(key(x), []).append(n)
    lo, hi = _sides(thickness, reverse, symmetric)
    pts = {}
    for t in good:
        for x in t:
            k = key(x)
            if k not in pts:
                pts[k] = tuple(offset(x, normals[k], at) if at else x for at in (lo, hi))
    faces = []
    for a, b, c in good:
        ka, kb, kc = key(a), key(b), key(c)
        faces.append(Part.Face(Part.makePolygon([pts[ka][0], pts[kb][0], pts[kc][0], pts[ka][0]])))
        faces.append(Part.Face(Part.makePolygon([pts[ka][1], pts[kc][1], pts[kb][1], pts[ka][1]])))
    # the sides: along every edge used by one triangle only
    count = {}
    for a, b, c in good:
        for u, w in ((a, b), (b, c), (c, a)):
            e = tuple(sorted((key(u), key(w))))
            count[e] = count.get(e, 0) + 1
    for e, n in count.items():
        if n != 1:
            continue
        (u0, u1), (w0, w1) = pts[e[0]], pts[e[1]]
        if whole and min((u1 - u0).Length, (w1 - w0).Length, (w0 - u0).Length, (w1 - u1).Length) > 1e-6:
            # one face for each side, not two triangles: the bends beside it can be rounded
            n = (w0 - u0).cross(u1 - u0)
            if n.Length > 1e-9 and abs(n.normalize().dot(w1 - u0)) < 1e-7:
                faces.append(Part.Face(Part.makePolygon([u0, w0, w1, u1, u0])))
            else:
                faces.append(Part.makeRuledSurface(Part.makeLine(u0, w0), Part.makeLine(u1, w1)))
            continue
        for tri in ((u0, w0, w1), (u0, w1, u1)):
            if (tri[1] - tri[0]).cross(tri[2] - tri[0]).Length > 1e-12:
                faces.append(Part.Face(Part.makePolygon(list(tri) + [tri[0]])))
    return _sewn(faces), pts


class Sheet:
    """A lofted sheet: its solid, its facets (tris), the bends between them and its bend lines."""

    def __init__(self, w1, w2, method, kind, value, from_end, thickness, reverse, symmetric, radius=0.0, kfactor=0.5,
                 version=1, line_mode="", line_value=0.0, allowance=None,
                 rounding=True):
        self.thickness, self.reverse, self.symmetric = thickness, reverse, symmetric
        self.radius, self.kfactor, self.version, self.formed = radius, kfactor, version, method == "Formed"
        self.allowance = allowance or (lambda angle: angle * (radius + kfactor * thickness))
        meet = from_end or self.formed
        if self.formed:
            # one smooth sheet: cut finely enough (every 3 degrees) that its facets cannot be told apart
            kind, value, from_end = "Segment Angle", FORMED_ANGLE, False
        p, sp = polyline(w1, kind, value, from_end, 1 if self.formed else version)
        q, sq = polyline(w2, kind, value, from_end, 1 if self.formed else version)
        if not _same_way(p, q):
            q, sq = _flip(q, sq)
        if self.formed or version < 2:
            self.tris, self.rulings = triangles(p, sp, q, sq)
        else:
            if not meet:
                p, q = smloftround.spread(p, q, 2 * (radius + thickness))
            self.tris, self.rulings = smloftround.pair(p, q)
        self.bends = [] if self.formed or version < 2 else smloftround.bends_of(self.tris, self.rulings)
        self.offset = _calm_offset if version >= 3 else _plane_offset
        self.strip = None
        if version >= 3:
            solid, points = self._thicken()
        else:
            solid, moved = faceted_solid(self.tris, thickness, reverse, symmetric, version >= 2 and not self.formed,
                                         self.offset)
            points = lambda _bend, x: moved[smloftround.key(x)]         # noqa: E731
        if solid.isNull() or not solid.Solids:
            raise ValueError("The lofted bend cannot be thickened: try another faceting or a thinner sheet.")
        solid = solid.Solids[0]
        self.sharp = 0
        if self.bends and rounding:
            solid, self.sharp = smloftround.rounded(solid, self.bends, points, radius, thickness)
        self.solid = solid
        if self.formed:
            self.lines = smloftround.lines(self.rulings, line_mode, line_value) if line_mode else []
        else:
            self.lines = [r for r in self.rulings[1:-1] if _is_bend(r, self.tris)]

    def _thicken(self):
        """The solid, and where the ends of its bends are: points(bend, end) = (on the low side, on the high side)."""
        lo, hi = _sides(self.thickness, self.reverse, self.symmetric)
        self.tris = [t for t in self.tris if (t[1] - t[0]).cross(t[2] - t[0]).Length > 1e-9]
        self.strip = smloftround.Strip(self.tris, self.offset)
        faces, self.parted, sides = smloftround.thickened(self.strip, lo, hi, _face_of, not self.formed)
        if not self.parted:
            solid, _points = faceted_solid(self.tris, self.thickness, self.reverse, self.symmetric, not self.formed,
                                           self.offset)
        else:
            solid = _sewn(faces)
        bends = [self.strip.at.get(smloftround.ends_key(a, b)) for a, b, _angle, _lean in self.bends]
        return solid, lambda bend, x: tuple(side[1][(bends[bend], smloftround.key(x))] for side in sides)

    def _laid(self, lo, hi):
        """flat() for a sheet whose bends can have ends of their own."""
        strip = self.strip
        angles = {strip.at.get(smloftround.ends_key(b[0], b[1])): b for b in self.bends}
        middle = lo + self.kfactor * (hi - lo)

        def distance(k):
            if k not in angles:
                return middle
            _a, _b, angle, lean = angles[k]
            return smloftround.bend_layer(angle, lean, lo, hi, self.radius, self.allowance)
        polygons, ends = strip.layer(distance, self.parted)
        layer = []
        for i, (a1, a2, b1, b2, c1, c2) in enumerate(polygons):
            # a facet with a short end is two triangles; each has a side in common with the one before it
            parts = [(a1, a2, c2), (a2, b1, c2), (b1, b2, c2), (b2, c1, c2)]
            layer += [t for t in parts if min((t[0] - t[1]).Length, (t[1] - t[2]).Length, (t[2] - t[0]).Length) > 2e-6]
        self.layer = layer
        lines = []
        for u, w in self.lines:
            k = strip.at.get(smloftround.ends_key(u, w))
            if k is None:
                continue
            lines.append((ends[(k, smloftround.key(u))], ends[(k, smloftround.key(w))]))
        solid, lines, face, self.laid = flat_pattern(self.tris, lines, lo, hi, None, layer)
        self.up = face.normalAt(0, 0)
        return solid, lines, face

    def flat(self):
        """(flat solid, bend lines, the flat face)."""
        lo, hi = _sides(self.thickness, self.reverse, self.symmetric)
        if self.strip is not None:
            return self._laid(lo, hi)
        moved = None
        if self.version >= 2:
            moved = smloftround.neutral(self.tris, self.bends, lo, hi, self.radius, self.kfactor, self.allowance,
                                        self.offset)
        self.layer = self.tris if moved is None else [tuple(moved[smloftround.key(x)] for x in t) for t in self.tris]
        solid, lines, face, self.laid = flat_pattern(self.tris, self.lines, lo, hi, moved)
        self.up = face.normalAt(0, 0)
        return solid, lines, face

    def cut_flat(self, flat, removed):
        """flat (just made by flat()) without what later features took out of the sheet: the part of it on the layer that
        keeps its length, laid out facet by facet."""
        if removed.isNull() or removed.Volume < 1e-6:
            return flat
        faces = []
        for tri, laid in zip(self.layer, self.laid):
            n = (tri[1] - tri[0]).cross(tri[2] - tri[0])
            if n.Length < 1e-9:
                continue
            piece = Part.Face(Part.makePolygon(list(tri) + [tri[0]])).common(removed)
            if not piece.Faces:
                continue
            piece.transformShape(_frame(laid) * _frame(tri).inverse(), True)     # the same triangle, laid flat
            faces += piece.Faces
        if not faces:
            return flat
        top, low = max(flat.Vertexes, key=lambda v: v.Point.dot(self.up)), min(flat.Vertexes, key=lambda v: v.Point.dot(self.up))
        up = self.up
        cuts = []
        for f in faces:
            f = f.copy()
            f.translate(up * (low.Point.dot(up) - 1 - f.Vertexes[0].Point.dot(up)))
            cuts.append(f.extrude(up * ((top.Point - low.Point).dot(up) + 2)))
        out = flat.cut(cuts[0].multiFuse(cuts[1:]) if len(cuts) > 1 else cuts[0]).removeSplitter()
        if not out.Solids:
            raise RuntimeError("Flat-Pattern: nothing is left of the lofted bend")
        return max(out.Solids, key=lambda x: x.Volume)


def _is_bend(ruling, tris):
    """A ruling is a bend line when the facets either side of it are not in one plane."""
    a, b = ruling
    near = [t for t in tris if sum(1 for x in t if (x - a).Length < 1e-7 or (x - b).Length < 1e-7) == 2]
    if len(near) != 2:
        return False
    n = [(t[1] - t[0]).cross(t[2] - t[0]).normalize() for t in near]
    return abs(abs(n[0].dot(n[1])) - 1) > 1e-6


def _frame(tri):
    """The matrix that takes the origin to a triangle's first point, x along its first side and z to its normal."""
    a = tri[0]
    x = (tri[1] - a).normalize()
    z = (tri[1] - a).cross(tri[2] - a).normalize()
    y = z.cross(x)
    return App.Matrix(x.x, y.x, z.x, a.x, x.y, y.y, z.y, a.y, x.z, y.z, z.z, a.z, 0, 0, 0, 1)


# ---------------------------------------------------------------- flat pattern
def _place(a2, b2, la, lb, side):
    """The point at la from a2 and lb from b2 (2D, as vectors in z = 0), on the given side of a2-b2."""
    d = (b2 - a2).Length
    x = (la * la - lb * lb + d * d) / (2 * d)
    y = math.sqrt(max(0.0, la * la - x * x))
    ex = (b2 - a2).normalize()
    ey = V(-ex.y, ex.x, 0)
    return a2 + ex * x + ey * (y * side)


def develop(tris):
    """Lay the triangle strip flat, each triangle keeping its side lengths. Returns {3D point key: 2D point}."""
    flat = {}

    def key(p):
        return (round(p.x, 6), round(p.y, 6), round(p.z, 6))

    a, b, c = tris[0]
    flat[key(a)] = V(0, 0, 0)
    flat[key(b)] = V((b - a).Length, 0, 0)
    flat[key(c)] = _place(flat[key(a)], flat[key(b)], (c - a).Length, (c - b).Length, 1)
    prev = tris[0]
    for t in tris[1:]:
        known = [x for x in t if key(x) in flat]
        new = [x for x in t if key(x) not in flat]
        if len(known) == 3:
            prev = t
            continue
        if len(known) != 2 or len(new) != 1:
            raise ValueError("The lofted bend cannot be developed flat.")
        u, w = known
        n = new[0]
        # the new point goes on the other side of the shared edge from the triangle before
        old = next(x for x in prev if key(x) not in (key(u), key(w)))
        fu, fw, fo = flat[key(u)], flat[key(w)], flat[key(old)]
        side_old = (fw - fu).cross(fo - fu).z
        flat[key(n)] = _place(fu, fw, (n - u).Length, (n - w).Length, -1 if side_old > 0 else 1)
        prev = t
    return flat, key


def flat_pattern(tris, bends, lo, hi, moved=None, strip=None):
    """The flat sheet and its bend lines, laid in the plane of the first facet, which stays where it is. moved: the
    facets' points on the layer that keeps its length, {point key: point} (the facets themselves when None). strip: that
    layer's own triangles, its first one from the first facet; bends are lines on it then."""
    at = (lambda p: p) if moved is None else (lambda p: moved[smloftround.key(p)])
    laid = strip or [tuple(at(x) for x in t) for t in tris]
    flat, key = develop(laid)
    a, b, c = tris[0]
    a2, b2, c2 = (flat[key(x)] for x in laid[0])
    # 2D frame -> the first facet's 3D frame
    x3 = (b - a).normalize()
    n3 = (b - a).cross(c - a).normalize()
    y3 = n3.cross(x3)
    x2 = (b2 - a2).normalize()
    y2 = V(-x2.y, x2.x, 0)
    if (c2 - a2).dot(y2) < 0:
        y2 = -y2

    def to3(p2):
        d = p2 - a2
        return a + x3 * d.dot(x2) + y3 * d.dot(y2)

    edges = {}
    for t in laid:
        for u, w in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            e = tuple(sorted((key(u), key(w))))
            edges[e] = edges.get(e, 0) + 1
    outline = [Part.makeLine(to3(flat[e[0]]), to3(flat[e[1]])) for e, n in edges.items() if n == 1]
    wire = Part.Wire(Part.__sortEdges__(outline))
    face = Part.Face(wire)
    face.translate(n3 * lo)
    solid = face.extrude(n3 * (hi - lo))
    if solid.Volume < 0:
        solid.reverse()
    lines = [Part.makeLine(to3(flat[key(at(u))]), to3(flat[key(at(w))])) for u, w in bends]
    return solid, lines, face, [[to3(flat[key(x)]) for x in t] for t in laid]


# ================================================================ feature
_LAST = None        # the open Lofted Bends PropertyManager


def _defaults():
    from .smbaseflange import _params
    p = _params()
    return p.GetFloat("Thickness", 2.0), p.GetFloat("Radius", 1.0), p.GetFloat("KFactor", 0.5)


def _allowance(obj):
    """The flat length of a bend by its angle (radians), as the Bend Allowance group sets it; None for the K-Factor."""
    kind = getattr(obj, "SWCustomType", "K-Factor")
    if obj.Method == "Formed" or not obj.OverrideAllowance or kind == "K-Factor":
        return None
    t, r = float(obj.Thickness), float(obj.Radius)
    if kind == "Bend Allowance":
        return lambda angle: float(obj.SWCustomBA)
    if kind == "Bend Deduction":
        return lambda angle: 2 * (r + t) * math.tan(angle / 2) - float(obj.SWCustomBD)
    from . import smbendtable
    held = obj.Document.getObject(obj.SWCustomTable or "")
    table = smbendtable.table_of(held) if held is not None else None
    if table is None:
        return None                 # the page asks for one
    return lambda angle: angle * (r + smbendtable.k_from_table(table, t, r, math.degrees(angle)) * t)


def _more_props(obj):
    """What version 2 adds: the bend lines of a formed sheet, and Auto Relief."""
    def add(kind, name, text, value=None):
        if name in obj.PropertiesList:
            return
        obj.addProperty(kind, name, GROUP, text)
        if value is not None:
            setattr(obj, name, value)

    add("App::PropertyInteger", "Version", "How the bends are made (2: with radius and bend allowance, 3: corners stay close)", 1)
    obj.setEditorMode("Version", 2)
    if "BendLineMode" not in obj.PropertiesList:
        obj.addProperty("App::PropertyEnumeration", "BendLineMode", GROUP, "Bend Line Control (Formed)")
        obj.BendLineMode = LINE_MODES
    add("App::PropertyInteger", "NumberOfBendLines", "Bend lines in the flat pattern (Formed)", 10)
    add("App::PropertyLength", "MaximumDeviation", "Maximum deviation of flat facets between the bend lines (Formed)", 0.5)
    if "SWAutoRelief" not in obj.PropertiesList:
        from .smbaseflange import RELIEFS, _params
        p = _params()
        obj.addProperty("App::PropertyEnumeration", "SWAutoRelief", GROUP, "Auto Relief type")
        obj.SWAutoRelief = list(RELIEFS)
        obj.SWAutoRelief = p.GetString("AutoRelief", "Rectangular")
        add("App::PropertyBool", "SWUseReliefRatio", "Use relief ratio", p.GetBool("UseReliefRatio", True))
        add("App::PropertyFloat", "SWReliefRatio", "Relief ratio", p.GetFloat("ReliefRatio", 0.5))
        smrelief.load(obj, p)


class SWLoftedBend:
    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyLinkList", "Profiles", GROUP, "The two open profile sketches")
        add("App::PropertyEnumeration", "Method", GROUP, "Manufacturing method")
        obj.Method = ["Bent", "Formed"]
        add("App::PropertyEnumeration", "Faceting", GROUP, "Faceting option (Bent)")
        obj.Faceting = FACETING
        add("App::PropertyFloat", "FacetValue", GROUP, "Chord tolerance, number of bends, segment length or angle")
        add("App::PropertyBool", "ReferToEndpoint", GROUP, "Measure segments from the profile's end")
        add("App::PropertyBool", "OverrideParameters", GROUP, "Override default sheet metal parameters")
        add("App::PropertyLength", "Thickness", GROUP, "Sheet thickness")
        add("App::PropertyLength", "Radius", GROUP, "Bend radius")
        add("App::PropertyBool", "Reverse", GROUP, "Thicken the other way")
        add("App::PropertyBool", "Symmetric", GROUP, "Thicken half each way")
        add("App::PropertyBool", "OverrideAllowance", GROUP, "Override default bend allowance")
        add("App::PropertyFloat", "SWKFactor", GROUP, "K-Factor")
        _more_props(obj)
        obj.Version = VERSION
        t, r, k = _defaults()
        obj.FacetValue = 0.5
        obj.ReferToEndpoint = True
        obj.Thickness, obj.Radius, obj.SWKFactor = t, r, k
        obj.Proxy = self

    def build(self, obj, rounding=True):
        if len(obj.Profiles) != 2:
            raise ValueError(MESSAGE)
        from .smnormalcut import baked
        wires = []
        for sk in obj.Profiles:
            w = profile_wire(baked(sk.Shape))
            if w is None:
                raise ValueError("A profile must be one open sketch outline.")
            wires.append(w)
        get = lambda name, other: getattr(obj, name, other)         # noqa: E731
        return Sheet(wires[0], wires[1], obj.Method, obj.Faceting, float(obj.FacetValue), bool(obj.ReferToEndpoint),
                     float(obj.Thickness), bool(obj.Reverse), bool(obj.Symmetric), float(obj.Radius),
                     float(obj.SWKFactor), int(get("Version", 1)), get("BendLineMode", ""),
                     float(obj.MaximumDeviation if get("BendLineMode", "") == LINE_MODES[1]
                           else get("NumberOfBendLines", 0)), _allowance(obj), rounding)

    def execute(self, obj):
        sheet = self.build(obj)
        obj.Shape = sheet.solid
        angles = sorted(b[2] for b in sheet.bends)
        self.angle = math.degrees(angles[len(angles) // 2]) if angles else 90.0
        # a formed sheet is one smooth surface: its fine facets' edges are not shown
        try:
            mode = "Shaded" if obj.Method == "Formed" else "Flat Lines"
            if obj.ViewObject is not None and obj.ViewObject.DisplayMode != mode:
                obj.ViewObject.DisplayMode = mode
        except Exception as _fw_err:
            _fw_log("smloftedbend.py:402", _fw_err)

    def flat(self, obj):
        """(flat solid, bend lines, the flat face) of the lofted bend, with the cuts made in it later."""
        from . import smflatten
        sheet = self.build(obj, False)          # its solid is made already
        solid, lines, face = sheet.flat()
        body = next((p for p in obj.InList if p.TypeId == "PartDesign::Body"), None)
        tip = body.Tip if body is not None else None
        if tip is not None and tip is not obj:
            shape = smflatten.sheet_shape(body)
            if shape.cut(obj.Shape).Volume > 1e-4 * shape.Volume:
                raise RuntimeError("Flat-Pattern: a flange added to a lofted bend cannot be laid flat yet")
            solid = sheet.cut_flat(solid, obj.Shape.cut(shape))
        return solid, lines, face

    def dumps(self):
        return None

    def loads(self, state):
        return None


def is_lofted_bend(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "SWLoftedBend"


class ViewProviderLoftedBend:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        from .smunfold import _icon
        return _icon(ICON)

    def claimChildren(self):
        return list(getattr(self.Object, "Profiles", []))

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        obj = vobj.Object
        obj.Document.openTransaction("Edit " + obj.Label)
        try:
            Gui.Control.showDialog(Panel(obj, False))
        except BaseException:
            try:
                obj.Document.abortTransaction()
            except Exception:
                pass
            raise
        return True

    def unsetEdit(self, vobj, mode=0):
        return False

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def make(body):
    doc = body.Document
    obj = doc.addObject("PartDesign::FeaturePython", "LoftedBend")
    SWLoftedBend(obj)
    if App.GuiUp:
        ViewProviderLoftedBend(obj.ViewObject)
    body.addObject(obj)
    obj.Label = naming.next_label(doc, LABEL)
    return obj


# ================================================================ PropertyManager
def _close_transaction(abort):
    try:
        App.closeActiveTransaction(abort)
    except Exception as _fw_err:
        _fw_log("smloftedbend.py:472", _fw_err)


class Panel:
    """The Lofted Bends PropertyManager."""

    def __init__(self, obj, new):
        from PySide import QtCore, QtWidgets
        from . import smallowance, smgauge
        from .smbaseflange import ALLOWANCES, RELIEFS, _box, _spin
        from .smedgeflange import error_label
        from .smunfold import _DeleteKey, _list
        global _LAST
        _LAST = self
        self.obj = obj
        self.new = new
        self.pick_error = ""
        self.busy = True

        old = "Version" not in obj.PropertiesList
        _more_props(obj)
        if old:
            obj.NumberOfBendLines = 0       # it had none
        self.followers = None if new else smrelief.Followers(obj)

        material = _box("Sheet Metal Parameters From Material")
        self.from_material = QtWidgets.QCheckBox("Use material sheet metal parameters")
        self.from_material.setObjectName("SWSMFromMaterial")
        material.layout().addRow(self.from_material)

        method = _box("Manufacturing Method")
        f = method.layout()
        self.error = error_label()
        f.addRow(self.error)
        self.bent = QtWidgets.QRadioButton("Bent")
        self.bent.setObjectName("SWSMLoftBent")
        self.formed = QtWidgets.QRadioButton("Formed")
        self.formed.setObjectName("SWSMLoftFormed")
        f.addRow(self.bent)
        f.addRow(self.formed)

        prof = _box("Profiles")
        f = prof.layout()
        self.profiles = _list("SWSMLoftProfiles", "#d6ecff", "The two open profile sketches", rows=3)
        f.addRow(self.profiles)
        row = QtWidgets.QHBoxLayout()
        self.up = QtWidgets.QToolButton()
        self.up.setObjectName("SWSMLoftUp")
        self.up.setText("↑")
        self.up.setToolTip("Move up")
        self.down = QtWidgets.QToolButton()
        self.down.setObjectName("SWSMLoftDown")
        self.down.setText("↓")
        self.down.setToolTip("Move down")
        row.addWidget(self.up)
        row.addWidget(self.down)
        row.addStretch(1)
        f.addRow(row)

        fac = _box("Faceting Options")
        f = fac.layout()
        self.facet_buttons = {}
        for name in FACETING:
            b = QtWidgets.QRadioButton(name)
            b.setObjectName("SWSMLoft" + name.replace(" ", ""))
            f.addRow(b)
            self.facet_buttons[name] = b
        val = _box("Facet Value")
        f = val.layout()
        self.value = _spin("SWSMLoftFacetValue", float(obj.FacetValue), 0.0, 100000.0, step=0.1)
        self.value.setToolTip("Facet value")
        f.addRow(self.value)
        self.refer = QtWidgets.QCheckBox("Refer to endpoint")
        self.refer.setObjectName("SWSMLoftReferEnd")
        self.refer.setToolTip("On: the bends at a sharp corner of a profile meet there. Off: a small arc takes the "
                              "corner's place, and every bend has its own end")
        f.addRow(self.refer)

        gauges = _box("Sheet Metal Gauges")
        self.gauge = QtWidgets.QCheckBox("Use gauge table")
        self.gauge.setObjectName("SWSMGauge")
        gauges.layout().addRow(self.gauge)

        smp = _box("Sheet Metal Parameters")
        f = smp.layout()
        self.thick = _spin("SWSMLoftThickness", float(obj.Thickness), 0.001, 1000.0, step=0.1)
        self.thick.setToolTip("Thickness")
        f.addRow("T:", self.thick)
        self.reverse = QtWidgets.QCheckBox("Reverse direction")
        self.reverse.setObjectName("SWSMLoftReverse")
        f.addRow(self.reverse)
        self.symmetric = QtWidgets.QCheckBox("Symmetric")
        self.symmetric.setObjectName("SWSMLoftSymmetric")
        self.symmetric.setToolTip("Adds the same amount of material to both sides of the sketches")
        f.addRow(self.symmetric)
        self.radius = _spin("SWSMLoftRadius", float(obj.Radius), 0.0, 1000.0, step=0.1)
        self.radius.setToolTip("Bend radius")
        f.addRow("R:", self.radius)

        ba = _box("Bend Allowance")
        f = ba.layout()
        self.allowance = QtWidgets.QCheckBox("Override default parameters")
        self.allowance.setObjectName("SWSMLoftAllowanceOverride")
        f.addRow(self.allowance)
        self.kind = QtWidgets.QComboBox()
        self.kind.setObjectName("SWSMAllowance")
        self.kind.addItems(ALLOWANCES)
        f.addRow(self.kind)
        self.kfactor = _spin("SWSMLoftKFactor", float(obj.SWKFactor), 0.0, 1.0, suffix="", step=0.05)
        self.kfactor.setToolTip("K-Factor")
        f.addRow("K:", self.kfactor)
        self.allowance_problem = self.gauge_problem = ""
        smallowance.add_props(obj)
        self.custom = smallowance.CustomAllowance(self.kind, self.kfactor, f, obj, self._changed)
        self.gauges = smgauge.GaugeRows(obj, self.from_material, self.gauge, gauges.layout(), smp.layout(),
                                        self.thick, self.radius, self.kfactor, self._changed)

        relief = _box("Auto Relief")
        f = relief.layout()
        self.relief = QtWidgets.QComboBox()
        self.relief.setObjectName("SWSMRelief")
        self.relief.addItems(RELIEFS)
        self.relief.setToolTip("The relief of the flanges added to this part")
        self.ratio_on = QtWidgets.QCheckBox("Use relief ratio")
        self.ratio_on.setObjectName("SWSMReliefRatioOn")
        self.ratio = _spin("SWSMReliefRatio", float(obj.SWReliefRatio), 0.05, 2.0, suffix="", step=0.05)
        self.ratio.setToolTip("Relief ratio")
        self.relief_w = _spin("SWSMReliefWidth", float(obj.SWReliefWidth), 0.01, 1000.0)
        self.relief_w.setToolTip("Relief width")
        self.relief_d = _spin("SWSMReliefDepth", float(obj.SWReliefDepth), 0.0, 1000.0)
        self.relief_d.setToolTip("Relief depth")
        f.addRow(self.relief)
        f.addRow(self.ratio_on)
        f.addRow("Ratio:", self.ratio)
        f.addRow("Width:", self.relief_w)
        f.addRow("Depth:", self.relief_d)

        lines = _box("Bend Line Control")
        f = lines.layout()
        self.line_buttons = {}
        for name, box, tip in (
                (LINE_MODES[0], _spin("SWSMLoftLineCount", float(obj.NumberOfBendLines), 0.0, 1000.0, suffix="",
                                      decimals=0, step=1.0), "Bend lines shown in the flat pattern"),
                (LINE_MODES[1], _spin("SWSMLoftLineDeviation", float(obj.MaximumDeviation), 0.001, 1000.0,
                                      step=0.1), "A smaller deviation gives more bend lines")):
            b = QtWidgets.QRadioButton(name)
            b.setObjectName("SWSMLoft" + name.replace(" ", ""))
            box.setToolTip(tip)
            f.addRow(b)
            f.addRow(box)
            self.line_buttons[name] = (b, box)

        # The page reloads on each change: take a typed value once it is finished (Enter, Tab).
        boxes = [self.value, self.thick, self.radius, self.kfactor, self.ratio, self.relief_w, self.relief_d] \
            + [box for _b, box in self.line_buttons.values()]
        for spin in boxes:
            spin.setKeyboardTracking(False)
        material.setProperty("swstyle_pm_title", TITLE)
        material.setProperty("swstyle_pm_icon", ICON)
        self.form = [material, method, prof, fac, val, gauges, smp, ba, relief, lines]
        self.bent_only, self.formed_only = [fac, val, gauges, ba, relief], [lines]
        self.params = smp
        self.keys = _DeleteKey(self)
        self.profiles.installEventFilter(self.keys)
        self._load()
        for b in [self.bent, self.formed, self.refer, self.reverse, self.symmetric, self.allowance, self.ratio_on] \
                + list(self.facet_buttons.values()) + [b for b, _box_ in self.line_buttons.values()]:
            b.toggled.connect(self._changed)
        self.relief.currentIndexChanged.connect(self._changed)
        for sp in boxes:
            sp.valueChanged.connect(self._changed)
        self.up.clicked.connect(lambda: self._move(-1))
        self.down.clicked.connect(lambda: self._move(1))
        self.busy = False
        self._fill()
        QtCore.QTimer.singleShot(0, self._boxes)        # the groups have their title bars once the page is shown
        self._report()
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)

    def _load(self):
        o = self.obj
        (self.bent if o.Method == "Bent" else self.formed).setChecked(True)
        self.facet_buttons[o.Faceting].setChecked(True)
        self.refer.setChecked(bool(o.ReferToEndpoint))
        self.reverse.setChecked(bool(o.Reverse))
        self.symmetric.setChecked(bool(o.Symmetric))
        self.allowance.setChecked(bool(o.OverrideAllowance))
        self.relief.setCurrentText(o.SWAutoRelief)
        self.ratio_on.setChecked(bool(o.SWUseReliefRatio))
        self.line_buttons[o.BendLineMode][0].setChecked(True)

    def set_active(self, w):
        pass

    def _boxes(self):
        """The groups that go with the manufacturing method; the other ones are hidden (SolidWorks)."""
        from .filletpm import box_visible
        bent = self.obj.Method == "Bent"
        try:
            for w in self.bent_only:
                box_visible(w, bent)
            for w in self.formed_only:
                box_visible(w, not bent)
        except RuntimeError as _fw_err:         # the page has closed meanwhile
            _fw_log("smloftedbend.py:boxes", _fw_err)

    def _fill(self):
        o = self.obj
        self.busy = True
        self.profiles.clear()
        for sk in o.Profiles:
            self.profiles.addItem(sk.Label)
        bent = o.Method == "Bent"
        suffix = {"Chord Tolerance": " mm", "Number of Bends": "", "Segment Length": " mm",
                  "Segment Angle": " deg"}[o.Faceting]
        self.value.setSuffix(suffix)
        self.value.setDecimals(0 if o.Faceting == "Number of Bends" else 10)
        self.value.setValue(float(o.FacetValue))
        self.thick.setValue(float(o.Thickness))
        self.radius.setValue(float(o.Radius))
        self.kfactor.setValue(float(o.SWKFactor))
        smlive.row(self.radius, bent)
        smlive.row(self.symmetric, bent or bool(o.Symmetric))       # Formed has none; one made before keeps it
        over = bool(o.OverrideAllowance)
        smlive.row(self.kind, over)
        self.custom.show(True)
        if not over:
            for w in (self.kfactor, self.custom.k_label, self.custom.ba, self.custom.ba_label, self.custom.bd,
                      self.custom.bd_label, self.custom.tables, self.custom.browse):
                if w is not None:
                    w.setVisible(False)
        self.gauges.show(True)
        tear, ratio = self.relief.currentText() == "Tear", self.ratio_on.isChecked()
        self.ratio_on.setVisible(not tear)
        smlive.row(self.ratio, ratio and not tear)
        smlive.row(self.relief_w, not ratio and not tear)
        smlive.row(self.relief_d, not ratio and not tear)
        for b, box in self.line_buttons.values():
            smlive.row(box, b.isChecked())
        self._boxes()
        self.busy = False

    def remove_current(self, w):
        row = w.currentRow()
        if row < 0:
            return
        profiles = list(self.obj.Profiles)
        sk = profiles.pop(row)
        self.obj.Profiles = profiles
        try:
            sk.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("smloftedbend.py:632", _fw_err)
        self._apply()

    def _move(self, step):
        row = self.profiles.currentRow()
        profiles = list(self.obj.Profiles)
        if row < 0 or not 0 <= row + step < len(profiles):
            return
        profiles[row], profiles[row + step] = profiles[row + step], profiles[row]
        self.obj.Profiles = profiles
        self._apply()
        self.profiles.setCurrentRow(row + step)

    # ---------------------------------------------------------------- picks
    def addSelection(self, doc, name, sub, point):
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, lambda: self._picked(doc, name))

    def _picked(self, doc_name, name):
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("smloftedbend.py:654", _fw_err)
        sk = App.getDocument(doc_name).getObject(name)
        if sk is None or sk.TypeId != "Sketcher::SketchObject":
            return
        if profile_wire(sk.Shape) is None:
            self.pick_error = "A profile must be one open sketch outline."
            self._report()
            return
        self.pick_error = ""
        profiles = [p for p in self.obj.Profiles if p is not sk]
        if len(profiles) >= 2:
            profiles = profiles[:1]
        self.obj.Profiles = profiles + [sk]
        self._apply()

    # ---------------------------------------------------------------- result
    def _changed(self, *_a):
        if self.busy:
            return
        o = self.obj
        old = o.Faceting
        o.Method = "Bent" if self.bent.isChecked() else "Formed"
        o.Faceting = next(n for n, b in self.facet_buttons.items() if b.isChecked())
        if o.Faceting != old:
            o.FacetValue = {"Chord Tolerance": 0.5, "Number of Bends": 4, "Segment Length": 10.0,
                            "Segment Angle": 15.0}[o.Faceting]
        else:
            o.FacetValue = self.value.value()
        o.ReferToEndpoint = self.refer.isChecked()
        self.gauge_problem = self.gauges.apply() if o.Method == "Bent" else ""
        o.Thickness, o.Radius = self.thick.value(), self.radius.value()
        o.Reverse = self.reverse.isChecked()
        o.Symmetric = self.symmetric.isChecked()
        over = self.allowance.isChecked()
        if o.OverrideAllowance and not over:
            self.kind.setCurrentText("K-Factor")
            self.kfactor.setValue(_defaults()[2])
        o.OverrideAllowance = over
        self.allowance_problem = ""
        try:
            self.custom.k(self.thick.value(), self.radius.value(), getattr(o.Proxy, "angle", 90.0))
        except ValueError as e:
            self.allowance_problem = str(e) if over else ""
        self.custom.save(o)
        o.SWKFactor = self.kfactor.value()
        o.SWAutoRelief = self.relief.currentText()
        o.SWUseReliefRatio = self.ratio_on.isChecked()
        o.SWReliefRatio = self.ratio.value()
        o.SWReliefWidth, o.SWReliefDepth = self.relief_w.value(), self.relief_d.value()
        o.BendLineMode = next(n for n, (b, _box_) in self.line_buttons.items() if b.isChecked())
        o.NumberOfBendLines = int(self.line_buttons[LINE_MODES[0]][1].value())
        o.MaximumDeviation = self.line_buttons[LINE_MODES[1]][1].value()
        o.Version = VERSION             # a lofted bend made before gets its real bends with the first change
        if self.followers is not None:
            self.followers.apply()
        self._apply()

    def _apply(self):
        from PySide import QtCore
        doc = self.obj.Document
        if doc.Recomputing:
            QtCore.QTimer.singleShot(50, self._apply)
            return
        self.obj.touch()
        doc.recompute()
        self._fill()
        self._report()

    def _report(self):
        if self.pick_error:
            text = self.pick_error
        elif len(self.obj.Profiles) != 2:
            text = MESSAGE
        elif "Invalid" in self.obj.State:
            text = self.obj.getStatusString()
        else:
            text = self.gauge_problem or self.allowance_problem
        self.error.setText(text)
        self.error.setVisible(bool(text))
        return not text

    def getStandardButtons(self):
        from PySide import QtWidgets
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("smloftedbend.py:724", _fw_err)
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("smloftedbend.py:730", _fw_err)

    def accept(self):
        self.pick_error = ""
        if not self._report():
            return False
        from . import smflatten
        body = next((p for p in self.obj.InList if p.TypeId == "PartDesign::Body"), None)
        for sk in self.obj.Profiles:
            try:
                sk.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("smloftedbend.py:742", _fw_err)
        if body is not None:
            o = self.obj
            from .smbaseflange import _params
            p = _params()               # the next new part starts with these
            for name, value in (("Thickness", o.Thickness), ("Radius", o.Radius), ("KFactor", o.SWKFactor),
                                ("ReliefRatio", o.SWReliefRatio)):
                p.SetFloat(name, float(value))
            p.SetString("AutoRelief", o.SWAutoRelief)
            p.SetBool("UseReliefRatio", bool(o.SWUseReliefRatio))
            smrelief.keep(o, p)
            smflatten.ensure(body)      # SolidWorks adds Flat-Pattern1 with the part's first sheet metal feature
        self.obj.Document.commitTransaction()
        _close_transaction(False)
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        doc.abortTransaction()
        _close_transaction(True)
        doc.recompute()
        self._close()
        return True


# ================================================================ command
def _empty_body():
    """The active body when it has no solid yet (a lofted bend starts a sheet metal part)."""
    if App.ActiveDocument is None:
        return None
    try:
        if Gui.Control.activeDialog():
            return None
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception as _fw_err:
        _fw_log("smloftedbend.py:777", _fw_err)
        return None
    if body is None:
        return None
    if any(o.isDerivedFrom("PartDesign::Feature") for o in body.Group):
        return None
    return body


def start():
    body = _empty_body()
    if body is None:
        return
    doc = body.Document
    sketches = [o.Object for o in Gui.Selection.getSelectionEx() if o.Object.TypeId == "Sketcher::SketchObject"]
    doc.openTransaction(TITLE)
    try:
        obj = make(body)
        panel = Panel(obj, True)
        Gui.Control.showDialog(panel)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    for sk in sketches[:2]:
        panel._picked(doc.Name, sk.Name)


class Command:
    def GetResources(self):
        from .smunfold import _icon
        return {"Pixmap": _icon(ICON), "MenuText": "Lofted-Bend",
                "ToolTip": "Makes a sheet metal transition between two open profiles."}

    def IsActive(self):
        return _empty_body() is not None

    def Activated(self):
        start()


def register():
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, Command())
