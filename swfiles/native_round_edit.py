# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change the radius of a Fillet or the distance of a Chamfer of an imported SOLIDWORKS part, without SOLIDWORKS.

A constant-radius fillet or an equal-distance chamfer is, in each cross-section across its edge, a shape hung off the
sharp corner the edge was: an arc of radius r tangent to both sides, or a straight cut d from the corner on each
side. Changing r or d scales that cross-section about the corner by k = new / old and leaves the two faces it joins
where they were. So each face the feature made has a corner and a cross-section:

  - prismatic: a Cylinder (fillet) or a Plane (chamfer) between two flat faces; the corner is the line where the
    flat faces meet, the cross-section is square to it, and every end face must be square to it too;
  - round: a Cone (chamfer) or a Torus (fillet) between a flat face and a Cylinder on the same axis (an edge round a
    shaft or a hole); the corner is the circle where they meet, the cross-section is the half-plane through the axis.

Every curve, surface and vertex of those faces is scaled about the corner in its cross-section; a cylinder's or a
cone's or torus's own size follows. A face the feature made that is anything else (a torus at a fillet corner, a fillet
across another fillet, a slanted end) refuses. Faces of one feature may follow each other in a chain (a straight
fillet into a torus round an earlier fillet's corner) when they meet in a cross-section arc: both maps scale that arc
the same way, which plan checks point by point. A later fillet that runs round a corner fillet's end (a torus on
the corner fillet's axis) is carried with it: its centre follows the axis and its ring radius changes as the corner
fillet's radius does. Splines and other geometry elsewhere in the part may stay as they are,
as long as no moved corner lies on them and none of them refers to anything the edit changes. Then: every vertex must still lie on all its curves and surfaces, no edge of a
neighbouring face may shrink to nothing or turn round, and the model box must not change. The history keeps the
value (D1) and its copies in the feature's record (every stored +-value there), the keyword index shows the new
value; the rollback states and display cache are dropped. The caller keeps the result only when it agrees with the
solid FreeCAD rebuilt (native_shape_match), and the tree reader must read it back (native_history_levels.partly)."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite
import re
from struct import pack_into, unpack_from

from . import native_pad_stretch as ps
from .native_pad_stretch import Refused, Solid, require
from . import native_round_intersections as cuts

HISTORY, PARTITION, KEYWORDS, DISPLAY = ps.HISTORY, ps.PARTITION, ps.KEYWORDS, ps.DISPLAY
TOL = ps.TOL
FEATURE = re.compile(r"(Fillet|Chamfer)\d+$")
LINE, CIRCLE, PLANE, CYLINDER, CONE, TORUS = 30, 31, 50, 51, 52, 54


class Local(Solid):
    """A Solid that may hold geometry this module cannot place (splines, blends, offsets) away from the edit:
    `stays` then checks that nothing the edit moves rests on any of it."""

    def __init__(self, graph):
        self.graph, self.nodes, self.get = graph, graph.nodes, graph.value
        self.k = lambda node: node.kind
        require(sum(self.k(node) == 12 for node in self.nodes.values()) == 1, "Expected one solid body")
        self._index = {id(node): index for index, node in self.nodes.items()}
        self.other = {i for i, n in self.nodes.items() if self.k(n) not in ps.GEOMETRY | ps.TOPOLOGY_AND_DATA}


def _refs(value):
    """Node references held in a field value."""
    if isinstance(value, (list, tuple)):
        for v in value:
            yield from _refs(v)
    elif hasattr(value, "target"):
        yield value.target


def stays(solid, changes):
    """Refused when a moved vertex lies on a curve or surface whose distance cannot be checked, or other geometry
    refers to anything the edit changes."""
    moved = {i for i in changes if solid.k(solid.nodes[i]) == 29}
    for geometry, vertex in solid.incidences():
        point = solid.i(solid.node(solid.get(solid.nodes[vertex], "point")))
        if point in moved:
            require(ps.distance(solid, solid.nodes[geometry], solid.get(solid.nodes[point], "pvec")) is not None,
                    "A moved corner lies on a curved face this writer cannot follow (Parasolid type %d)"
                    % solid.k(solid.nodes[geometry]))
    for index in solid.other:
        node = solid.nodes[index]
        require(not any(ref in changes for ref in _defining_refs(solid, node)),
                "Other geometry rests on a resized face (Parasolid type %d)" % solid.k(node))


# fields that only chain or own nodes: a blend bound's `next` may be a resized torus without depending on it
LINKS = {"node_id", "attributes_groups", "owner", "next", "previous", "geometric_owner"}


def _defining_refs(solid, node):
    """The nodes a geometry node is defined from (its supports, spine, base surface, ...), not its list links."""
    fields = solid.graph.schemas[node.kind].fields
    for field, value in zip(fields, node.values):
        if field[0] not in LINKS:
            yield from _refs(value)


@dataclass(frozen=True)
class Feature:
    name: str
    object_id: int
    d1: int
    value: float            # radius or distance, metres
    chamfer: bool
    copies: tuple           # ((offset, sign), ...)


def find_feature(history, version, name):
    """The named Fillet or Chamfer, its radius or distance (D1) and every stored copy of it in its record."""
    from .sldtree.archive import read_names, read_scalars
    require(FEATURE.match(name or ""), "Not a Fillet or Chamfer")
    names = read_names(history)
    owners = [row for row in names if row.object_id is not None and isinstance(row.value, str)]
    rows = [row for row in owners if row.value == name]
    require(len(rows) == 1, "The feature %s is not in the history once" % name)
    row = rows[0]
    following = min([r.offset for r in owners if r.offset > row.offset] or [len(history)])
    scalars = [s for s in read_scalars(history, names, sw_version=version) if row.offset < s.offset < following]
    require(scalars, "%s has no stored size" % name)
    d1 = scalars[0]
    value = d1.value
    require(isfinite(value) and 1e-7 <= value <= 1., "Unexpected size of %s" % name)
    chamfer = name.startswith("Chamfer")
    if chamfer:     # D2 is the angle: only the 45 degree equal-distance chamfer is a scaled cross-section
        require(len(scalars) >= 2 and abs(scalars[1].value - 0.7853981633974483) <= 1e-12,
                "Only an equal-distance 45 degree chamfer can be written")
    tol = 1e-12 * max(1., value)
    copies = []
    for at in range(row.offset, following - 7):
        v, = unpack_from("<d", history, at)
        for sign in (1, -1):
            if abs(v - sign * value) <= tol:
                copies.append((at, sign))
    require(any(at == d1.offset for at, _ in copies), "%s has an unexpected record" % name)
    if chamfer:     # SOLIDWORKS leaves one copy (after 1.25, followed by 0 and -1) at the size it was made with
        copies = [(at, sign) for at, sign in copies if not _made_with(history, at)]
    return Feature(name, row.object_id, d1.offset, value, chamfer, tuple(copies))


def _made_with(history, at):
    if at < 8 or at + 24 > len(history):
        return False
    before, = unpack_from("<d", history, at - 8)
    after = unpack_from("<2d", history, at + 8)
    return abs(before - 1.25) <= 1e-9 and after == (0., -1.)


def write_history(history, feature, new):
    out = bytearray(history)
    tol = 1e-12 * max(1., feature.value)
    for offset, sign in feature.copies:
        require(abs(unpack_from("<d", history, offset)[0] - sign * feature.value) <= tol, "Stale size copy")
        pack_into("<d", out, offset, sign * new)
    return bytes(out)


def write_keywords(keywords, feature, new, unit=.001):
    head = (' id="%d" Name="%s"' % (feature.object_id, feature.name)).encode()
    found = list(re.finditer(rb"<[A-Za-z]+" + re.escape(head) + rb'[^>]*><Dimension Name="D1">(R?)(-?[0-9.]+)',
                             keywords))
    if len(found) != 1:
        return keywords
    text = found[0][2].decode()
    places = len(text.partition(".")[2])
    value = Decimal(repr(new / unit))
    value = value.quantize(Decimal(1).scaleb(-max(places, 2)), rounding=ROUND_HALF_UP).normalize()
    a, b = found[0].span(2)
    return keywords[:a] + format(value, "f").encode() + keywords[b:]


# ---------------------------------------------------------------------------------------------- geometry
def _add(a, b):
    return [x + y for x, y in zip(a, b)]


def _mul(a, s):
    return [x * s for x in a]


def _unit(a):
    n = ps._norm(a)
    require(n > 1e-12, "A zero direction in the solid")
    return [x / n for x in a]


def _parallel(a, b):
    return ps._norm(ps._cross(_unit(a), _unit(b))) <= 1e-9


class Prismatic:
    """Scale about a corner line (point e, direction d) square to d."""

    def __init__(self, e, d, k):
        self.e, self.d, self.k = list(e), _unit(d), k

    def point(self, p):
        v = ps._sub(p, self.e)
        along = ps._dot(v, self.d)
        across = ps._sub(v, _mul(self.d, along))
        return _add(_add(self.e, _mul(self.d, along)), _mul(across, self.k))

    def keeps(self, direction):
        """A direction this map keeps: along d, or square to it."""
        u = _unit(direction)
        a = abs(ps._dot(u, self.d))
        return a <= 1e-9 or abs(a - 1.) <= 1e-9


class Round:
    """Scale about a corner circle (axis point o, unit axis a, radius R at axial level h0) in each half-plane through
    the axis."""

    def __init__(self, o, a, radius, h0, k):
        self.o, self.a, self.R, self.h0, self.k = list(o), _unit(a), radius, h0, k

    def rh(self, p):
        v = ps._sub(p, self.o)
        h = ps._dot(v, self.a)
        radial = ps._sub(v, _mul(self.a, h))
        return ps._norm(radial), h, radial

    def point(self, p):
        r, h, radial = self.rh(p)
        r2, h2 = self.R + self.k * (r - self.R), self.h0 + self.k * (h - self.h0)
        if r <= 1e-12:
            require(r2 <= 1e-12, "A point on the axis would leave it")
            return _add(self.o, _mul(self.a, h2))
        return _add(_add(self.o, _mul(self.a, h2)), _mul(radial, r2 / r))

    def circle(self, centre, radius):
        """A circle square to the axis, centred on it: its (r, h) in the half-plane moves like a point."""
        _, h, _ = self.rh(centre)
        return _add(self.o, _mul(self.a, self.h0 + self.k * (h - self.h0))), self.R + self.k * (radius - self.R)


class Tangent(Prismatic):
    """A cross-section map square to d: the affine map of the plane square to d that takes the old fillet centre and
    its two tangent points to the new ones (along d nothing moves). Lines along d and arcs square to d stay so."""

    def __init__(self, d, old, new, k):
        self.d, self.k = _unit(d), k
        self.e = list(old[0])
        (c, t1, t2), (c2, u1, u2) = old, new
        a, b = ps._sub(t1, c), ps._sub(t2, c)
        a2, b2 = ps._sub(u1, c2), ps._sub(u2, c2)
        n = ps._cross(a, b)
        require(ps._norm(n) > 1e-12 * max(1., ps._norm(a) * ps._norm(b)), "The fillet's tangent points are in line")
        self.c, self.c2, self.basis, self.images = c, c2, (a, b, self.d), (a2, b2)

    def point(self, p):
        v = ps._sub(p, self.c)
        along = ps._dot(v, self.d)
        across = ps._sub(v, _mul(self.d, along))
        a, b, _ = self.basis
        # across = x a + y b (both square to d)
        g = [[ps._dot(a, a), ps._dot(a, b)], [ps._dot(a, b), ps._dot(b, b)]]
        r = [ps._dot(across, a), ps._dot(across, b)]
        det = g[0][0] * g[1][1] - g[0][1] * g[1][0]
        x = (r[0] * g[1][1] - r[1] * g[0][1]) / det
        y = (g[0][0] * r[1] - g[1][0] * r[0]) / det
        a2, b2 = self.images
        return _add(_add(self.c2, _mul(self.d, along)), _add(_mul(a2, x), _mul(b2, y)))


def _plane_cylinder_map(solid, surface, plane, cyl, d, k):
    """New centre and tangent points of a fillet between a plane and a cylinder, all along d."""
    d = _unit(d)
    flat = lambda v: ps._sub(v, _mul(d, ps._dot(v, d)))       # noqa: E731  (square to d)
    require(_parallel(solid.get(cyl, "axis"), d) and abs(ps._dot(_unit(solid.get(plane, "normal")), d)) <= 1e-9,
            "The faces either side do not run along the edge")
    r, R = solid.get(surface, "radius"), solid.get(cyl, "radius")
    c = solid.get(surface, "pvec")
    n = _unit(solid.get(plane, "normal"))
    q = solid.get(plane, "pvec")
    axis = solid.get(cyl, "pvec")
    h = ps._dot(ps._sub(c, q), n)
    require(abs(abs(h) - r) <= TOL, "The fillet is not tangent to the faces either side")
    side = 1. if h > 0 else -1.
    ca = flat(ps._sub(c, axis))
    rho = ps._norm(ca)
    sigma = next((s for s, want in ((1., R + r), (-1., R - r), (1., r - R)) if abs(rho - want) <= TOL), None)
    require(sigma is not None, "The fillet is not tangent to the faces either side")
    r2 = r * k
    rho2 = rho + sigma * (r2 - r)
    require(rho2 > 1e-9, "The new size leaves no room on a neighbouring face")
    # c2 = c0 + t w, on the plane's offset line, at rho2 from the axis (in the cross-section)
    w = _unit(ps._cross(n, d))
    c0 = _add(c, _mul(n, side * r2 - h))
    o = flat(ps._sub(c0, axis))
    bq, cq = ps._dot(o, w), ps._dot(o, o) - rho2 * rho2
    disc = bq * bq - cq
    require(disc >= 0., "The new size leaves no room on a neighbouring face")
    t = min((-bq - disc ** .5, -bq + disc ** .5), key=abs)     # the solution nearest the old centre
    c2 = _add(c0, _mul(w, t))
    old = (c, ps._sub(c, _mul(n, h)), _add(axis, _add(_mul(d, ps._dot(ps._sub(c, axis), d)), _mul(ca, R / rho))))
    ca2 = flat(ps._sub(c2, axis))
    new = (c2, ps._sub(c2, _mul(n, side * r2)),
           _add(axis, _add(_mul(d, ps._dot(ps._sub(c2, axis), d)), _mul(ca2, R / ps._norm(ca2)))))
    return Tangent(d, old, new, k)


def _feature_faces(solid, oid):
    from .native_extrude_depth import _producer
    return [f for f in solid.faces() if _producer(solid.graph, solid.i(f)) == oid]


def _neighbours(solid, face):
    """(fin, edge, curve, other face, other surface) round a face."""
    from .native_extrude_depth import _face_edges, _other_face
    for fin, edge in _face_edges(solid, face):
        other = _other_face(solid, fin)
        curve = solid.node(solid.get(edge, "curve"))
        yield fin, edge, curve, other, (solid.node(solid.get(other, "surface")) if other is not None else None)


def _plane_line(solid, p, q):
    """The line where two planes meet: (point, unit direction)."""
    n1, n2 = solid.get(p, "normal"), solid.get(q, "normal")
    d = ps._cross(n1, n2)
    require(ps._norm(d) > 1e-6, "The faces either side are parallel")
    d = _unit(d)
    c1, c2 = ps._dot(n1, solid.get(p, "pvec")), ps._dot(n2, solid.get(q, "pvec"))
    # the point on the line nearest the origin: x = a n1 + b n2
    g = ps._dot(n1, n2)
    det = 1. - g * g
    a, b = (c1 - c2 * g) / det, (c2 - c1 * g) / det
    return _add(_mul(n1, a), _mul(n2, b)), d


def _map_for(solid, face, k, fids):
    """The cross-section map of one face of the feature, from the two faces it joins."""
    surface = solid.node(solid.get(face, "surface"))
    kind = solid.k(surface)
    sides = []      # (curve, other surface) across the edges that run along the corner
    for fin, edge, curve, other, osurf in _neighbours(solid, face):
        require(other is not None and osurf is not None, "An open edge on the feature")
        if curve is not None and solid.k(curve) == ps.INTERSECTION:
            # where another face cuts across the feature (a flat on a shaft): recomputed after the move (cuts.py)
            require(id(other) not in fids and osurf is not None and solid.k(osurf) in cuts.KINDS,
                    "An intersection edge of the feature meets a face this writer cannot place")
            continue
        require(curve is not None and solid.k(curve) in (LINE, CIRCLE), "An edge of the feature is not a line or arc")
        if id(other) in fids:       # a chain: the next face of the feature, across a cross-section (checked in plan)
            continue
        sides.append((curve, osurf))
    if kind in (CYLINDER, PLANE):
        if kind == CYLINDER:
            d = solid.get(surface, "axis")
        else:
            lines = [(c, o) for c, o in sides if solid.k(c) == LINE]
            require(lines, "The chamfer has no straight edge")
            # the edge runs along the two lines whose faces are two different planes
            # (not the two end faces, which are parallel: a chamfer's short edges are parallel lines too)
            pairs = [solid.get(c, "direction") for i, (c, o) in enumerate(lines) for c2, o2 in lines[i + 1:]
                     if o2 is not o and _parallel(solid.get(c, "direction"), solid.get(c2, "direction"))
                     and not (solid.k(o) == PLANE and solid.k(o2) == PLANE
                              and _parallel(solid.get(o, "normal"), solid.get(o2, "normal")))]
            d = pairs[0] if pairs else solid.get(lines[0][0], "direction")
        long_ = [(c, s) for c, s in sides if solid.k(c) == LINE and _parallel(solid.get(c, "direction"), d)]
        flats = {solid.i(s): s for _, s in long_}
        require(len(long_) >= 2 and len(flats) == 2, "The faces either side of the edge are not two flat faces")
        kinds = sorted(solid.k(s) for s in flats.values())
        if kind == CYLINDER and kinds == [PLANE, CYLINDER]:
            # a fillet between a flat face and a round one along the same direction (a slot's or boss's side)
            plane = next(s for s in flats.values() if solid.k(s) == PLANE)
            cyl = next(s for s in flats.values() if solid.k(s) == CYLINDER)
            m = _plane_cylinder_map(solid, surface, plane, cyl, d, k)
            sides_ok = {solid.i(plane)}
        else:
            require(all(solid.k(s) == PLANE for s in flats.values()),
                    "The faces either side of the edge are not two flat faces")
            p, q = flats.values()
            e, line = _plane_line(solid, p, q)
            require(_parallel(line, d), "The edge does not run along the corner")
            m, sides_ok = Prismatic(e, d, k), {solid.i(s) for s in flats.values()}
        rings = []
        for c, s in sides:
            if (c, s) in long_:
                continue
            if kind == CYLINDER and solid.k(s) in (TORUS, CONE) and _corner_ring(solid, surface, s):
                rings.append(s)     # a later fillet runs round this fillet's end: its torus follows
                continue
            require(solid.k(s) == PLANE and _parallel(solid.get(s, "normal"), d),
                    "An end of the edge is not square to it")
        return m, sides_ok, rings
    if kind in (CONE, TORUS):
        a = _unit(solid.get(surface, "axis"))
        o = solid.get(surface, "pvec" if kind == CONE else "centre")
        flat = [s for c, s in sides if solid.k(s) == PLANE]
        round_ = [s for c, s in sides if solid.k(s) == CYLINDER]
        require(flat or not round_, "The %s comes to a point at a rounded corner (its size equals the corner's "
                                    "radius), so a new size would change the part's faces"
                % ("chamfer" if kind == CONE else "fillet"))
        require(len({solid.i(s) for s in flat}) == 1 and len({solid.i(s) for s in round_}) == 1
                and all(solid.k(c) == CIRCLE for c, _ in sides),
                "The %s does not join a flat face and a round one" % ("chamfer" if kind == CONE else "fillet"))
        plane, cyl = flat[0], round_[0]
        require(_parallel(solid.get(plane, "normal"), a) and _parallel(solid.get(cyl, "axis"), a)
                and ps._norm(ps._cross(ps._sub(solid.get(cyl, "pvec"), o), a)) <= TOL,
                "The %s's faces are not on one axis" % ("chamfer" if kind == CONE else "fillet"))
        h0 = ps._dot(ps._sub(solid.get(plane, "pvec"), o), a)
        return Round(o, a, solid.get(cyl, "radius"), h0, k), {solid.i(plane), solid.i(cyl)}, []
    raise Refused("The feature has a face this writer cannot resize (Parasolid type %d)" % kind)


def plan(solid, oid, k):
    """{geometry index: {field: value}} for the resized feature faces."""
    faces = _feature_faces(solid, oid)
    require(faces, "The feature has no faces in the solid")
    fids = {id(f) for f in faces}
    changes, joined, following = {}, set(), {}

    def put(node, field, value):
        index = solid.i(node)
        old = changes.setdefault(index, {}).get(field)
        if old is not None:
            same = (abs(old - value) <= TOL if isinstance(value, float)
                    else all(abs(x - y) <= TOL for x, y in zip(old, value)))
            require(same, "Two faces of the feature would move one point differently")
        changes[index][field] = value

    on_cuts = set()     # vertices on intersection edges: solved onto their faces after the move (settle)
    for face in faces:
        for fin, edge, curve, other, osurf in _neighbours(solid, face):
            if curve is not None and solid.k(curve) == ps.INTERSECTION:
                on_cuts |= {solid.i(v) for v in solid.edge_vertices(edge)}
    for face in faces:
        m, sides, rings = _map_for(solid, face, k, fids)
        joined |= sides
        for ring in rings:
            surface = solid.node(solid.get(face, "surface"))
            following.setdefault(solid.i(ring), (m, solid.get(surface, "radius")))
        surface = solid.node(solid.get(face, "surface"))
        kind = solid.k(surface)
        if kind == PLANE:
            put(surface, "pvec", m.point(solid.get(surface, "pvec")))
        elif kind == CYLINDER:
            centre, radius = m.point(solid.get(surface, "pvec")), solid.get(surface, "radius") * k
            for index in sides:     # still tangent to both flat faces
                flat = solid.nodes[index]
                gap = abs(ps._dot(ps._sub(centre, solid.get(flat, "pvec")), solid.get(flat, "normal")))
                require(abs(gap - radius) <= TOL, "The fillet is not tangent to the faces either side")
            put(surface, "pvec", centre)
            put(surface, "radius", radius)
        elif kind == TORUS:     # a fillet round a circular edge: its tube circle moves like a point, the tube scales
            centre, major = m.circle(solid.get(surface, "centre"), solid.get(surface, "major_radius"))
            minor = solid.get(surface, "minor_radius") * k
            _, h, _ = m.rh(centre)
            for index in sides:     # still tangent to the flat face and the cylinder
                side = solid.nodes[index]
                if solid.k(side) == PLANE:
                    gap = abs(ps._dot(ps._sub(centre, solid.get(side, "pvec")), solid.get(side, "normal")))
                else:
                    gap = abs(major - solid.get(side, "radius"))
                require(abs(gap - minor) <= TOL, "The fillet is not tangent to the faces either side")
            put(surface, "centre", centre)
            put(surface, "major_radius", major)
            put(surface, "minor_radius", minor)
        else:       # cone: same axis and angle, its radius at pvec follows the scaled line
            c, r = m.circle(solid.get(surface, "pvec"), _cone_radius(solid, surface, m))
            put(surface, "pvec", c)
            put(surface, "radius", r)
        for fin, edge, curve, other, osurf in _neighbours(solid, face):
            if solid.k(curve) == ps.INTERSECTION:
                continue
            if solid.k(curve) == LINE:
                if isinstance(m, Round):    # only a chain's cross-section line, in a half-plane through the axis
                    require(id(other) in fids and _in_half_plane(m, ps._cross(solid.get(curve, "direction"), m.a),
                                                                 solid.get(curve, "pvec")),
                            "An edge of the feature is slanted to its corner")
                else:
                    require(m.keeps(solid.get(curve, "direction")), "An edge of the feature is slanted to its corner")
                    require(id(other) not in fids or abs(ps._dot(_unit(solid.get(curve, "direction")), m.d)) <= 1e-9,
                            "The feature's faces meet each other along a corner")
                put(curve, "pvec", m.point(solid.get(curve, "pvec")))
            else:
                if isinstance(m, Round) and _in_half_plane(m, solid.get(curve, "normal"), solid.get(curve, "centre")):
                    # a chain's cross-section arc between a round face and the next one
                    put(curve, "centre", m.point(solid.get(curve, "centre")))
                    put(curve, "radius", solid.get(curve, "radius") * k)
                elif isinstance(m, Prismatic):
                    require(_parallel(solid.get(curve, "normal"), m.d), "An arc of the fillet is slanted to its edge")
                    put(curve, "centre", m.point(solid.get(curve, "centre")))
                    put(curve, "radius", solid.get(curve, "radius") * k)
                else:
                    require(_parallel(solid.get(curve, "normal"), m.a), "An edge of the chamfer is not square to it")
                    c, r = m.circle(solid.get(curve, "centre"), solid.get(curve, "radius"))
                    put(curve, "centre", c)
                    put(curve, "radius", r)
            for vertex in solid.edge_vertices(edge):
                if solid.i(vertex) in on_cuts:
                    continue
                point = solid.node(solid.get(vertex, "point"))
                put(point, "pvec", m.point(solid.get(point, "pvec")))
    for index, (m, radius) in following.items():
        _follow_ring(solid, solid.nodes[index], m, radius * (k - 1.), fids, put)
    _shared(solid, faces + [f for f in solid.faces() if solid.i(solid.node(solid.get(f, "surface"))) in following],
            changes)
    return changes


class Ring:
    """A torus round a corner fillet's end, carried with the fillet: its centre moves with the fillet's axis and every
    point keeps its distance from that axis plus delta (the change of the fillet's radius)."""

    def __init__(self, o, o2, a, delta):
        self.o, self.o2, self.a, self.delta = list(o), list(o2), _unit(a), delta

    def point(self, p):
        v = ps._sub(p, self.o)
        h = ps._dot(v, self.a)
        radial = ps._sub(v, _mul(self.a, h))
        r = ps._norm(radial)
        require(r > 1e-12, "The feature that runs round its end comes to a point on its axis")
        return _add(_add(self.o2, _mul(self.a, h)), _mul(radial, (r + self.delta) / r))

    def circle(self, centre, radius):
        h = ps._dot(ps._sub(centre, self.o), self.a)
        return _add(self.o2, _mul(self.a, h)), radius + self.delta


def _corner_ring(solid, cylinder, torus):
    """A torus whose axis is the fillet cylinder's axis (a later fillet round this fillet's end)."""
    a = solid.get(cylinder, "axis")
    on_axis = (_parallel(solid.get(torus, "axis"), a) and ps._norm(ps._cross(
        ps._sub(solid.get(torus, "centre" if solid.k(torus) == TORUS else "pvec"), solid.get(cylinder, "pvec")),
        _unit(a))) <= TOL)
    if solid.k(torus) == CONE:      # a later chamfer round the end: placed by its circles, checked by consistent()
        return on_axis
    return on_axis and abs(solid.get(torus, "major_radius") + solid.get(torus, "minor_radius") -
                           solid.get(cylinder, "radius")) <= TOL


def _follow_ring(solid, torus, m, delta, fids, put):
    """Carry a later fillet's corner torus with the resized fillet (Ring map); its other edges are cross-section arcs
    or circles round the axis, and every vertex on it moves with it."""
    a = _unit(solid.get(torus, "axis"))
    cone = solid.k(torus) == CONE
    c = solid.get(torus, "pvec" if cone else "centre")
    ring = Ring(c, m.point(c), a, delta)
    if cone:        # a chamfer round the end: same angle, its radius at pvec grows by delta
        require(solid.get(torus, "radius") + delta > TOL, "The new size leaves no room for the chamfer round its end")
        put(torus, "pvec", ring.o2)
        put(torus, "radius", solid.get(torus, "radius") + delta)
    else:
        require(solid.get(torus, "major_radius") + delta > solid.get(torus, "minor_radius") + TOL,
                "The new size leaves no room for the fillet that runs round its end")
        put(torus, "centre", ring.o2)
        put(torus, "major_radius", solid.get(torus, "major_radius") + delta)
    for face in solid.faces():
        if solid.node(solid.get(face, "surface")) is not torus:
            continue
        require(id(face) not in fids, "The fillet runs round its own end")
        for fin, edge, curve, other, osurf in _neighbours(solid, face):
            require(curve is not None and solid.k(curve) in (LINE, CIRCLE),
                    "An edge of the following feature is not a line or arc")
            if solid.k(curve) == LINE:      # a cone's cross-section line: carried whole, same direction
                d = solid.get(curve, "direction")
                require(abs(ps._dot(_unit(ps._cross(d, a)), ps._sub(solid.get(curve, "pvec"), c))) <= TOL,
                        "An edge of the following chamfer is slanted to its axis")
                p = solid.get(curve, "pvec")
                step = _mul(_unit(d), 1.)      # a point a metre along: off the axis even when pvec is the apex
                put(curve, "pvec", ps._sub(ring.point(_add(p, step)), step))
                n = centre = None
            else:
                n, centre = solid.get(curve, "normal"), solid.get(curve, "centre")
            if n is None:
                pass
            elif _parallel(n, a):
                require(ps._norm(ps._cross(ps._sub(centre, c), a)) <= TOL,
                        "An arc of the following fillet is off its axis")
                c2, r2 = ring.circle(centre, solid.get(curve, "radius"))
                put(curve, "centre", c2)
                put(curve, "radius", r2)
            else:
                require(abs(ps._dot(_unit(n), a)) <= 1e-9 and abs(ps._dot(ps._sub(centre, c), _unit(n))) <= TOL,
                        "An arc of the following fillet is slanted to its axis")
                put(curve, "centre", ring.point(centre))
            for vertex in solid.edge_vertices(edge):
                point = solid.node(solid.get(vertex, "point"))
                put(point, "pvec", ring.point(solid.get(point, "pvec")))


def _in_half_plane(m, normal, centre):
    """A circle in a plane through the round map's axis (a cross-section of the feature)."""
    n = _unit(normal)
    return abs(ps._dot(n, m.a)) <= 1e-9 and abs(ps._dot(ps._sub(centre, m.o), n)) <= TOL


def _cone_radius(solid, cone, m):
    """The cone's own radius at its pvec, as a circle there would have (for Round.circle)."""
    return solid.get(cone, "radius")


def _shared(solid, faces, changes):
    """A surface or curve that also bounds a face outside the feature cannot change."""
    fids = {id(f) for f in faces}
    for face in solid.faces():
        if id(face) in fids:
            continue
        surface = solid.node(solid.get(face, "surface"))
        require(surface is None or solid.i(surface) not in changes, "A resized surface is shared with another face")
    # an intersection curve on a resized surface is recomputed by settle()


def apply(solid, changes):
    for index, fields in changes.items():
        for field, value in fields.items():
            solid.graph.set_value(solid.nodes[index], field, value)


def _edge_ends(solid):
    """{edge index: (vertex a, vertex b)} for edges with two vertices."""
    out = {}
    for edge in solid.edges():
        vs = solid.edge_vertices(edge)
        if len(vs) == 2:
            out[solid.i(edge)] = (solid.i(vs[0]), solid.i(vs[1]))
    return out


def edges_hold(before, after, changes):
    """No edge with a moved end collapses or turns round (its chord keeps its direction)."""
    moved = {i for i, f in changes.items() if before.k(before.nodes[i]) == 29}
    for edge, (a, b) in _edge_ends(before).items():
        pa = before.node(before.get(before.nodes[a], "point"))
        pb = before.node(before.get(before.nodes[b], "point"))
        if before.i(pa) not in moved and before.i(pb) not in moved:
            continue
        old = ps._sub(before.get(pa, "pvec"), before.get(pb, "pvec"))
        new = ps._sub(after.point(after.nodes[a]), after.point(after.nodes[b]))
        if ps._norm(old) <= TOL:
            continue        # a closed edge (one vertex twice)
        require(ps._norm(new) > 1e-7 and ps._dot(old, new) > 0., "The new size leaves no room on a neighbouring face")


def resized(raw, feature, new, codec, xt):
    """(raw Parasolid, Solid, changes) of the active solid with the feature at the new size."""
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = Local(graph)
    pairs = ps.checked_pairs(before)
    k = new / feature.value
    changes = plan(before, feature.object_id, k)
    stays(before, changes)
    copy = codec["decode"](xt, raw)
    after = Local(copy)
    apply(after, changes)
    settle(before, after, changes)
    require(ps.consistent(after, pairs) <= TOL, "A point leaves a face or edge it was on")
    edges_hold(before, after, changes)
    data = copy.encode(xt)
    back = codec["decode"](xt, data)
    require(back.nodes == copy.nodes, "The resized solid failed typed readback")
    return data, after, changes


def settle(before, after, changes):
    """Recompute every intersection curve that rests on a resized surface: first its vertices, each solved onto all
    the surfaces of its faces, then its chart (native_round_intersections.chart). Adds what it sets to changes."""
    moved = {i for i in changes if before.k(before.nodes[i]) in (PLANE, CYLINDER, CONE, TORUS, 53)}
    curves = [n for n in after.nodes.values() if after.k(n) == ps.INTERSECTION and
              any(after.i(after.node(r)) in moved for r in after.get(n, "surface"))]
    if not curves:
        return
    surfaces = {}
    for geometry, vertex in after.incidences():
        if after.k(after.nodes[geometry]) in (PLANE, CYLINDER, CONE, TORUS, 53):
            surfaces.setdefault(vertex, []).append(after.nodes[geometry])
    ends = {}
    for edge in after.edges():
        curve = after.node(after.get(edge, "curve"))
        if curve is None or all(curve is not c for c in curves):
            continue
        vs = after.edge_vertices(edge)
        for v in vs:
            index = after.i(v)
            if index in ends:
                continue
            around = surfaces.get(index, [])
            point = after.node(after.get(v, "point"))
            old = before.get(before.nodes[after.i(point)], "pvec")
            if len(around) == 2 and len(vs) == 1:
                # the seam corner of a closed intersection loop (a hole through a tube's wall): on both faces, in the
                # plane square to the loop at the old corner
                p = cuts.solve(after, around + [cuts.around(before, before.nodes[after.i(curve)], old)], old)
            else:
                require(len(around) >= 3, "A corner on an intersection edge has fewer than three faces")
                p = cuts.solve(after, _best_three(after, around, old) + around, old)
            after.graph.set_value(point, "pvec", p)
            changes.setdefault(after.i(point), {})["pvec"] = p
            ends[index] = p
        old_points = [before.get(before.nodes[after.i(after.node(after.get(v, "point")))], "pvec") for v in vs]
        start = after.node(after.get(curve, "start"))
        first = after.get(start, "hvec")[0]
        if vs:
            order = sorted(range(len(vs)), key=lambda i: ps._norm(ps._sub(old_points[i], first)))
            a = ends[after.i(vs[order[0]])]
            b = ends[after.i(vs[order[-1]])] if len(vs) > 1 else a
        else:       # a closed loop with no corner (a ring): its start point, as a seam corner would be placed
            ss = [after.node(r) for r in after.get(curve, "surface")]
            a = b = cuts.solve(after, ss + [cuts.around(before, before.nodes[after.i(curve)], first)], first)
        hvec, values, chordal, angular = cuts.chart(after, curve, (a, b))
        node = after.node(after.get(curve, "chart"))
        # the stored error bounds keep their ratio to the measured ones (SOLIDWORKS's own margins stay)
        _, _, chordal0, angular0 = cuts.chart(before, before.nodes[after.i(curve)])
        old = before.node(before.get(before.nodes[after.i(curve)], "chart"))
        chordal = before.get(old, "chordal_error") * (chordal / chordal0) if chordal0 > 0 else chordal
        angular = before.get(old, "angular_error") * (angular / angular0) if angular0 > 0 else angular
        after.graph.set_value(node, "hvec", hvec)
        after.graph.set_value(node, "chordal_error", chordal)
        after.graph.set_value(node, "angular_error", angular)
        after.graph.set_value(after.node(after.get(curve, "intersection_data")), "values", values)
        after.graph.set_value(start, "hvec", [list(a)])
        after.graph.set_value(after.node(after.get(curve, "end")), "hvec", [list(b)])
        for p in hvec:
            for s in (after.node(r) for r in after.get(curve, "surface")):
                require(abs(cuts.value(after, s, p)) <= 1e-10, "A recomputed intersection curve leaves its faces")
        changes.setdefault(after.i(curve), {})["chart"] = hvec


def _best_three(solid, surfaces, p):
    """The three of the surfaces whose normals at p are the most independent (a corner is fixed by them)."""
    from itertools import combinations
    grads = [cuts._unit(cuts.gradient(solid, s, p)) for s in surfaces]
    best, pick = -1., None
    for i, j, l in combinations(range(len(surfaces)), 3):
        d = abs(ps._dot(grads[i], ps._cross(grads[j], grads[l])))
        if d > best:
            best, pick = d, [surfaces[i], surfaces[j], surfaces[l]]
    require(pick is not None and best > 1e-6, "A corner on an intersection edge is not fixed by its faces")
    return pick


def _arc_points(solid, edge, curve):
    """Points that bound an arc edge: its ends and, along each axis, its extreme points that lie on the arc (a fillet
    arc is the short arc between its ends; an edge with fewer than two distinct ends is the whole circle)."""
    c, r = solid.get(curve, "centre"), solid.get(curve, "radius")
    n = _unit(solid.get(curve, "normal"))
    ends = [solid.point(v) for v in solid.edge_vertices(edge)]
    out = list(ends)
    whole = len(ends) < 2 or ps._norm(ps._sub(ends[0], ends[1])) <= TOL
    for i in range(3):
        axis = [0., 0., 0.]
        axis[i] = 1.
        inplane = ps._sub(axis, _mul(n, n[i]))
        if ps._norm(inplane) <= 1e-12:
            continue
        u = _unit(inplane)
        for sgn in (1, -1):
            p = _add(c, _mul(u, sgn * r))
            if whole:
                out.append(p)
                continue
            a, b = (_unit(ps._sub(e, c)) for e in ends)
            q = _unit(ps._sub(p, c))
            ang = lambda x, y: _acos(ps._dot(x, y))
            if abs(ang(a, q) + ang(q, b) - ang(a, b)) <= 1e-9:
                out.append(p)
    return out


def _acos(x):
    from math import acos
    return acos(max(-1., min(1., x)))


def extent(solid, changes):
    """(low, high) in metres of the resized geometry: moved points and the arcs of changed circles."""
    pts = [solid.get(solid.nodes[i], "pvec") for i in changes if solid.k(solid.nodes[i]) == 29]
    for edge in solid.edges():
        curve = solid.node(solid.get(edge, "curve"))
        if curve is not None and solid.i(curve) in changes and solid.k(curve) == CIRCLE:
            pts.extend(_arc_points(solid, edge, curve))
    return [min(p[i] for p in pts) for i in range(3)], [max(p[i] for p in pts) for i in range(3)]


def bounds(old_box, before, after, changes):
    """The model box after the edit: a side the resized faces now reach past moves out to them; a side they reached
    before and no longer reach cannot be known without the rest of the part, so it refuses."""
    lo0, hi0 = extent(before, changes)
    lo1, hi1 = extent(after, changes)
    high, low = list(old_box[3:6]), list(old_box[6:9])
    tol = 1e-9
    for i in range(3):
        if hi1[i] > high[i] + tol:
            high[i] = hi1[i]
        elif hi0[i] >= high[i] - tol and hi1[i] < high[i] - tol:
            raise Refused("The new size would shrink the part's outer size")
        if lo1[i] < low[i] - tol:
            low[i] = lo1[i]
        elif lo0[i] <= low[i] + tol and lo1[i] > low[i] + tol:
            raise Refused("The new size would shrink the part's outer size")
    return ps._box(high, low)


def rewrite(data, name, new, *, accept=None, codecs=None):
    """The source part with Fillet/Chamfer `name` at `new` metres (radius or distance). Returns (bytes, details)."""
    from .sw2fc import xt
    from .part_save_version import format_from_streams
    if codecs is None:
        from .native_body_position import codecs as load
        codecs = load()
    archive_codec, graph_codec = codecs
    archive = archive_codec["parse_archive"](data)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    require(sum(key.endswith("-ResolvedFeatures") for key in streams) == 1 and PARTITION in streams,
            "Expected one configuration")
    version = format_from_streams(streams)
    feature = find_feature(streams[HISTORY], version, name)
    require(isfinite(new) and 1e-7 <= new <= 1. and abs(new - feature.value) > 1e-12, "Unsupported new size")
    active, tail = ps.split_partition(streams[PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    raw, solid, changes = resized(active, feature, new, graph_codec, xt)
    if accept is not None:
        require(accept(solid), "The resized %s does not match the shape FreeCAD rebuilt" % (
            "chamfer" if feature.chamfer else "fillet"))
    old_box = ps.model_box(streams)
    before = Local(graph_codec["decode"](xt, active))
    box = bounds(old_box, before, solid, changes)
    replacements = ps.write_bounds(streams, old_box, box) if box != tuple(old_box) else {}
    replacements[PARTITION] = ps.frame(raw)
    if KEYWORDS in streams:
        replacements[KEYWORDS] = write_keywords(streams[KEYWORDS], feature, new)
    replacements[HISTORY] = write_history(streams[HISTORY], feature, new)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    from .native_history_levels import _tree
    reads_back(_tree(data), _tree(result), name, new)
    details = {"feature": name, "old": feature.value, "new": new, "chamfer": feature.chamfer,
               "changed": len(changes), "copies": len(feature.copies), "version": version}
    return result, details


SIZES = ("depth", "radius", "distance", "angle")


def reads_back(old, new, name, value):
    """Refused unless the tree reader reads the written part as the source with `name` at `value` metres: the same
    notes and features, every other feature's sizes and sketches as they were. A source it cannot read must stay
    unreadable (FreeCAD's shape check is then all there is)."""
    if not old or not old.get("features"):
        require(not (new and new.get("features")), "The written history reads differently from the part as opened")
        return
    require(new and (new.get("errors") or []) == (old.get("errors") or []), "The written history does not read back")
    a, b = old["features"], new["features"]
    require([f.get("name") for f in a] == [f.get("name") for f in b], "The written history lists other features")
    for f, g in zip(a, b):
        if f.get("name") == name:
            got = g.get("radius") if name.startswith("Fillet") else g.get("distance")
            require(got is not None and abs(got - value * 1000.) <= 1e-6, "The written size does not read back")
            continue
        require(all(f.get(key) == g.get(key) for key in SIZES), "%s's size changed in the history" % f.get("name"))
        require((f.get("sketch") or {}).get("segments") == (g.get("sketch") or {}).get("segments") and
                (f.get("sketch") or {}).get("to_model") == (g.get("sketch") or {}).get("to_model"),
                "%s's sketch changed in the history" % f.get("name"))
