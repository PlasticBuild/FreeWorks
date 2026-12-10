# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change the depth of the first blind Extruded Boss of an imported SOLIDWORKS part, without SOLIDWORKS.

The saved solid is stretched, not rebuilt: every geometric entity on the far side of a slice plane across the
first Pad moves along the extrude direction by the depth change, entities that run along the direction (side
planes, side lines, side cylinders) stay as they are, and anything else that crosses the slice refuses the edit.
Each slice between two vertex levels inside the Pad is one candidate. The caller keeps only a candidate whose
vertices and circles equal the solid FreeCAD rebuilt from the edited feature tree, so the written solid is the
one the person sees.

The feature history keeps its measured driver copies of the depth (per sketch plane and direction), the bounds
caches follow the new solid, the keyword index shows the new value, and the display cache and rollback states
are dropped or stretched the same way (see stretch_rollback)."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import fsum, isfinite, sqrt
import re
from struct import pack, pack_into, unpack_from
from zlib import compress, decompressobj

CONFIG = "Contents/Config-0"
HISTORY = CONFIG + "-ResolvedFeatures"
HEADER = CONFIG + "-ModelHeader"
LIGHTWEIGHT = CONFIG + "-LWDATA"
PARTITION = CONFIG + "-Partition"
KEYWORDS = "swXmlContents/KeyWords"
DISPLAY = "Contents/DisplayLists"
GUID = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")
TOL = 1e-9          # metres: geometry stored by SOLIDWORKS is exact to well below this
MATCH_MM = 1e-4     # millimetres: FreeCAD rebuild against the stretched solid


class Refused(ValueError):
    """The part is outside what this writer can stretch; the text says why (shown under Details)."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


# ------------------------------------------------------------------ feature history
# Offsets of the depth copies after the D1 scalar of the first Extrusion, by sketch plane and direction
# (+ copies hold the depth, - copies its negative). Measured on 2016-2024 parts; 2016 (9000) files store
# the same records two bytes shorter.
LAYOUTS = {
    ("Front Plane", False): ((0, 71, 559, 583), (397, 421)),
    ("Front Plane", True): ((0, 397, 421, 559, 583), (71,)),
    ("Top Plane", False): ((0, 63, 325, 349, 487, 511), ()),
    ("Top Plane", True): ((0, 559, 583), (63, 397, 421)),
    ("Right Plane", False): ((0, 55, 389, 413, 559, 583), ()),
    ("Right Plane", True): ((0, 559, 583), (55, 389, 413)),
}
# SOLIDWORKS model axes: Front Plane normal +Z, Top Plane normal +Y, Right Plane normal +X.
NORMALS = {"Front Plane": (0., 0., 1.), "Top Plane": (0., 1., 0.), "Right Plane": (1., 0., 0.)}
FIRST_PAD = re.compile(r"(Boss|Base)-Extrude\d+$")


def _near(a, b, tol=2e-13):
    return abs(a - b) <= tol


def _shifted(offsets, version):
    return tuple(o - 2 if o and version < 10000 else o for o in offsets)


@dataclass(frozen=True)
class Pad:
    name: str
    object_id: int
    d1: int            # offset of the D1 scalar in the history
    depth: float       # metres
    plane: str
    reversed: bool
    copies: tuple      # ((offset, sign), ...)

    @property
    def axis(self):
        sign = -1. if self.reversed else 1.
        return tuple(sign * c for c in NORMALS[self.plane])


def first_pad(history, version):
    """The first feature of the part and its depth copies; it must be a one-direction blind Extruded Boss."""
    from .sldtree.archive import read_names, read_scalars
    names = read_names(history)
    owners = [row for row in names if row.object_id is not None]
    features = [row for row in owners if isinstance(row.value, str)
                and re.match(r"(Sketch|Boss-Extrude|Base-Extrude|Extrude|Cut-Extrude|Revolve|Fillet|Chamfer)", row.value)]
    require(features, "No features in the history")
    sketches = [row for row in features if row.value.startswith("Sketch")]
    solids = [row for row in features if not row.value.startswith("Sketch")]
    require(solids and FIRST_PAD.match(solids[0].value), "The first solid feature is not an Extruded Boss/Base")
    pad = solids[0]
    require(sketches and sketches[0].offset < pad.offset, "The first Extruded Boss has no sketch before it")
    following = min([row.offset for row in owners if row.offset > pad.offset] or [len(history)])
    scalars = [s for s in read_scalars(history, names, sw_version=version) if pad.offset < s.offset < following]
    require(scalars, "The first Extruded Boss has no stored depth")
    d1 = scalars[0]
    depth = d1.value
    require(isfinite(depth) and 1e-6 <= depth <= 10., "Unexpected first Extruded Boss depth")
    matches = []
    for key, (plus, minus) in LAYOUTS.items():
        plus, minus = _shifted(plus, version), _shifted(minus, version)
        if d1.offset + max(plus + minus) + 8 > following:
            continue
        if all(_near(unpack_from("<d", history, d1.offset + q)[0], depth) for q in plus) and \
                all(_near(unpack_from("<d", history, d1.offset + q)[0], -depth) for q in minus):
            matches.append((key, tuple((d1.offset + q, 1) for q in plus) + tuple((d1.offset + q, -1) for q in minus)))
    require(len(matches) == 1, "The first Extruded Boss is not a one-direction blind extrude on Front, Top or "
                               "Right Plane (%d stored layouts match)" % len(matches))
    (plane, backwards), copies = matches[0]
    return Pad(pad.value, pad.object_id, d1.offset, depth, plane, backwards, copies)


def write_history(history, pad, new):
    out = bytearray(history)
    for offset, sign in pad.copies:
        require(_near(unpack_from("<d", history, offset)[0], sign * pad.depth), "Stale depth copy")
        pack_into("<d", out, offset, sign * new)
    return bytes(out)


def write_keywords(keywords, pad, new, unit=.001, places=None):
    head = ('<Extrusion id="%d" Name="%s"' % (pad.object_id, pad.name)).encode()
    found = [m for m in re.finditer(re.escape(head) + rb'[^>]*><Dimension Name="D1">(-?[0-9.]+)</Dimension>', keywords)]
    if len(found) != 1:
        return keywords     # older files without a keyword index for the feature: nothing to keep in step
    text = found[0][1].decode()
    require(abs(float(text) * unit - pad.depth) <= 10 ** -(len(text.partition(".")[2]) or 0) * unit / 2 + 1e-12,
            "The keyword index disagrees with the stored depth")
    if places is None:
        places = max(len(text.partition(".")[2]), 2)
    value = Decimal(repr(new / unit)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP).normalize()
    a, b = found[0].span(1)
    return keywords[:a] + format(value, "f").encode() + keywords[b:]


# ------------------------------------------------------------------ Parasolid
POINTS = {29: ("pvec",), 30: ("pvec",), 31: ("centre",), 32: ("centre",), 50: ("pvec",), 51: ("pvec",),
          52: ("pvec",), 53: ("centre",), 54: ("centre",), 133: ("point_1", "point_2")}
DIRECTION = {30: "direction", 31: "normal", 32: "normal", 50: "normal", 51: "axis", 52: "axis", 54: "axis"}
INTERSECTION = 38   # a curve where two surfaces meet: chart (40) and limit (41) points, surface parameters (204)
GEOMETRY = set(POINTS) | {INTERSECTION}
TOPOLOGY_AND_DATA = {12, 13, 14, 15, 16, 17, 18, 19, 40, 41, 70, 74, 79, 80, 81, 82, 83, 84, 98, 101, 141, 204}


def split_partition(payload):
    require(len(payload) >= 36 and payload[4:20] == GUID, "Missing Parasolid frame")
    frame, = unpack_from("<I", payload)
    length, packed = unpack_from("<II", payload, 20)
    require(frame == packed + 32 and frame + 4 <= len(payload) and payload[28 + packed:frame + 4] == bytes(8),
            "Inconsistent Parasolid frame")
    inflater = decompressobj()
    raw = inflater.decompress(payload[28:28 + packed], length + 1)
    require(inflater.eof and not inflater.unused_data and len(raw) == length, "Damaged Parasolid frame")
    return raw, payload[frame + 4:]


def frame(raw):
    packed = compress(raw, 9)
    return pack("<I", len(packed) + 32) + GUID + pack("<II", len(raw), len(packed)) + packed + bytes(8)


def _dot(a, b):
    return fsum(x * y for x, y in zip(a, b))


def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _norm(a):
    return sqrt(_dot(a, a))


def _cross(a, b):
    return [a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0]]


def _ref(value):
    return getattr(value, "target", value)


class Solid:
    """A decoded Parasolid partition (or one rollback state of it) with the topology walks the stretch needs."""

    def __init__(self, graph=None, *, state=None):
        if state is not None:       # a replayed rollback state: index -> xt.Node
            self.graph = None
            self.nodes = state
            self.get = lambda node, field: node.f[field]
            self.k = lambda node: node.type
        else:
            self.graph = graph
            self.nodes = graph.nodes
            self.get = graph.value
            self.k = lambda node: node.kind
        kinds = {self.k(node) for node in self.nodes.values()}
        unknown = kinds - GEOMETRY - TOPOLOGY_AND_DATA
        require(not unknown, "The solid has geometry this writer does not stretch (Parasolid types %s)"
                % ", ".join(map(str, sorted(unknown))))
        require(state is not None or sum(self.k(node) == 12 for node in self.nodes.values()) == 1,
                "Expected one solid body")
        self._index = {id(node): index for index, node in self.nodes.items()}

    def i(self, node):
        return self._index[id(node)]

    def node(self, ref):
        index = _ref(ref)
        return self.nodes.get(index) if index else None

    def point(self, vertex):
        return self.get(self.node(self.get(vertex, "point")), "pvec")

    def fins(self, loop):
        first = self.node(self.get(loop, "fin"))
        fin, seen = first, 0
        while fin is not None:
            yield fin
            seen += 1
            require(seen < 100000, "Endless loop in the solid")
            fin = self.node(self.get(fin, "forward"))
            if fin is first:
                break

    def faces(self):
        return [n for n in self.nodes.values() if self.k(n) == 14]

    def edges(self):
        return [n for n in self.nodes.values() if self.k(n) == 16]

    def edge_vertices(self, edge):
        fin = self.node(self.get(edge, "fin"))
        out = []
        if fin is None:
            return out
        for f in (fin, self.node(self.get(fin, "other"))):
            if f is not None:
                vertex = self.node(self.get(f, "vertex"))
                if vertex is not None:
                    out.append(vertex)
        return out

    def face_loops(self, face):
        loop = self.node(self.get(face, "loop"))
        while loop is not None:
            yield loop
            loop = self.node(self.get(loop, "next"))

    def incidences(self):
        """(geometry node, vertex node) pairs: each vertex lies on its edges' curves and its faces' surfaces."""
        pairs = set()
        for edge in self.edges():
            curve = self.node(self.get(edge, "curve"))
            if curve is not None:
                for vertex in self.edge_vertices(edge):
                    pairs.add((self.i(curve), self.i(vertex)))
        for face in self.faces():
            surface = self.node(self.get(face, "surface"))
            if surface is None:
                continue
            for loop in self.face_loops(face):
                for fin in self.fins(loop):
                    vertex = self.node(self.get(fin, "vertex"))
                    if vertex is not None:
                        pairs.add((self.i(surface), self.i(vertex)))
        return pairs

    def spans(self, axis):
        """Levels along the axis that each curve and surface reaches: its vertices and its edges' curves."""
        spans = {}

        def add(geometry, levels):
            if geometry is not None:
                spans.setdefault(self.i(geometry), set()).update(levels)

        for edge in self.edges():
            curve = self.node(self.get(edge, "curve"))
            levels = {_dot(self.point(v), axis) for v in self.edge_vertices(edge)}
            if curve is not None and self.k(curve) in (31, 32):
                levels.add(_dot(self.get(curve, "centre"), axis))
            add(curve, levels)
        for face in self.faces():
            surface = self.node(self.get(face, "surface"))
            levels = set()
            for loop in self.face_loops(face):
                for fin in self.fins(loop):
                    vertex = self.node(self.get(fin, "vertex"))
                    if vertex is not None:
                        levels.add(_dot(self.point(vertex), axis))
                    edge = self.node(self.get(fin, "edge"))
                    curve = self.node(self.get(edge, "curve")) if edge is not None else None
                    if curve is not None and self.k(curve) in (31, 32):
                        levels.add(_dot(self.get(curve, "centre"), axis))
            add(surface, levels)
        for node in self.nodes.values():      # an intersection curve reaches its chart and limit points
            if self.k(node) == INTERSECTION:
                add(node, {_dot(p, axis) for p in intersection_points(self, node)})
        for node in self.nodes.values():      # a trimmed curve reaches its own end points
            if self.k(node) == 133:
                add(node, {_dot(self.get(node, f), axis) for f in ("point_1", "point_2")})
                basis = self.node(self.get(node, "basis_curve"))
                add(basis, spans.get(self.i(node), ()))
        return spans


def invariant(solid, node, axis):
    """True when moving the entity along the axis leaves it unchanged (it runs along the axis)."""
    field = DIRECTION.get(solid.k(node))
    if field is None:
        return False
    d = solid.get(node, field)
    if solid.k(node) in (30, 51):           # line or cylinder along the axis
        return _norm(_cross(d, axis)) <= 1e-12
    if solid.k(node) == 50:                 # plane containing the axis
        return abs(_dot(d, axis)) <= 1e-12
    return False


def _hvecs(solid, ref):
    node = solid.node(ref)
    return [tuple(p) for p in solid.get(node, "hvec")] if node is not None else []


def intersection_points(solid, curve):
    """The chart and limit points of an intersection curve (model coordinates, metres)."""
    return (_hvecs(solid, solid.get(curve, "chart")) + _hvecs(solid, solid.get(curve, "start")) +
            _hvecs(solid, solid.get(curve, "end")))


def intersections_follow(solid, moves):
    """An intersection curve may move only together with both of its surfaces, by the same amount: its stored
    surface parameters (204) then stay right. Otherwise the stretch is refused."""
    for node in solid.nodes.values():
        if solid.k(node) != INTERSECTION:
            continue
        amount = moves.get(solid.i(node), 0.)
        surfaces = [solid.node(ref) for ref in solid.get(node, "surface")]
        require(all(s is not None and moves.get(solid.i(s), 0.) == amount for s in surfaces),
                "An intersection curve (where two faces meet at an angle) would change shape")


def own_level(solid, node, axis):
    field = POINTS[solid.k(node)][0]
    return _dot(solid.get(node, field), axis)


def levels(solid, axis):
    """Levels along the axis of the vertices, of circles across the axis and of planes facing along it.

    Circles and planes count because a turned part can have no vertex at all (full circular edges)."""
    found = {_dot(solid.point(v), axis) for v in solid.nodes.values() if solid.k(v) == 18}
    for node in solid.nodes.values():
        kind = solid.k(node)
        if kind in (31, 50):
            normal = solid.get(node, "normal")
            if _norm(_cross(normal, axis)) <= 1e-12:
                found.add(own_level(solid, node, axis))
    return sorted({round(level, 12) for level in found})


def plan(solid, axis, shift):
    """Which entities move, for a level -> shift function. Raises when an entity would have to bend."""
    spans = solid.spans(axis)
    moves = {}
    for node in solid.nodes.values():
        if solid.k(node) not in GEOMETRY or invariant(solid, node, axis):
            continue
        reach = set(spans.get(solid.i(node), ()))
        if solid.k(node) not in (133, INTERSECTION):
            reach.add(own_level(solid, node, axis))
        shifts = {shift(level) for level in reach}
        require(len(shifts) == 1, "A curved or slanted face crosses the stretched region")
        amount = shifts.pop()
        if amount:
            moves[solid.i(node)] = amount
    intersections_follow(solid, moves)
    return moves


def apply(solid, axis, moves):
    for index, amount in moves.items():
        node = solid.nodes[index]
        if solid.k(node) == INTERSECTION:       # its chart and limit points move with it
            for field in ("chart", "start", "end"):
                data = solid.node(solid.get(node, field))
                if data is not None:
                    solid.graph.set_value(data, "hvec", [[x + amount * a for x, a in zip(p, axis)]
                                                         for p in solid.get(data, "hvec")])
            continue
        for field in POINTS[solid.k(node)]:
            solid.graph.set_value(node, field, [x + amount * a for x, a in zip(solid.get(node, field), axis)])


def distance(solid, geometry, p):
    """Distance from a point to a curve or surface (None for kinds without a closed form here)."""
    g = lambda f: solid.get(geometry, f)
    k = solid.k(geometry)
    if k == 29:
        return _norm(_sub(p, g("pvec")))
    if k == 30:
        return _norm(_cross(_sub(p, g("pvec")), g("direction")))
    if k == 50:
        return abs(_dot(_sub(p, g("pvec")), g("normal")))
    if k == 31:
        v = _sub(p, g("centre"))
        h = _dot(v, g("normal"))
        r = sqrt(max(_dot(v, v) - h * h, 0.))
        return abs(h) + abs(r - g("radius"))
    if k == 51:
        v = _sub(p, g("pvec"))
        return abs(_norm(_cross(v, g("axis"))) - g("radius"))
    if k == 52:
        v = _sub(p, g("pvec"))
        h = _dot(v, g("axis"))
        r = _norm(_cross(v, g("axis")))
        t = g("sin_half_angle") / g("cos_half_angle")
        return min(abs(r - (g("radius") + h * t)), abs(r - (g("radius") - h * t)))
    if k == 54:
        v = _sub(p, g("centre"))
        h = _dot(v, g("axis"))
        r = _norm(_cross(v, g("axis")))
        return abs(sqrt((r - g("major_radius")) ** 2 + h * h) - g("minor_radius"))
    if k == 133:
        return distance(solid, solid.node(g("basis_curve")), p)
    return None


def consistent(solid, pairs):
    """Every vertex still lies on the curves and surfaces that met there before the edit."""
    worst = 0.
    for geometry, vertex in pairs:
        d = distance(solid, solid.nodes[geometry], solid.point(solid.nodes[vertex]))
        if d is not None:
            worst = max(worst, d)
    return worst


def checked_pairs(solid):
    pairs = set()
    for geometry, vertex in solid.incidences():
        d = distance(solid, solid.nodes[geometry], solid.point(solid.nodes[vertex]))
        if d is not None and d <= TOL:
            pairs.add((geometry, vertex))
    return pairs


def shift_function(top, cut, delta):
    """Levels past the cut (towards the Pad's end at `top`) move by delta; the rest stay."""
    return lambda level: delta if level > cut else 0.


def candidates(solid, pad, new):
    """(cut level, moves) for each slice between vertex levels inside the Pad that stretches cleanly."""
    axis = pad.axis
    delta = new - pad.depth
    inside = [lv for lv in levels(solid, axis) if -TOL <= lv <= pad.depth + TOL]
    require(inside and abs(inside[0]) <= TOL and abs(inside[-1] - pad.depth) <= TOL,
            "The solid does not start on the sketch plane and reach the stored depth")
    out = []
    for low, high in zip(inside, inside[1:]):
        cut = (low + high) / 2
        try:
            moves = plan(solid, axis, shift_function(pad.depth, cut, delta))
        except Refused:
            continue
        out.append((cut, moves))
    require(out, "Every slice through the first Extruded Boss crosses a curved or slanted face")
    return out


def stretched(raw, pad, new, codec, xt):
    """Every clean stretch of the active solid as (cut, raw Parasolid, Solid)."""
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    source = Solid(graph)
    pairs = checked_pairs(source)
    results = []
    for cut, moves in candidates(source, pad, new):
        copy = codec["decode"](xt, raw)
        solid = Solid(copy)
        apply(solid, pad.axis, moves)
        if consistent(solid, pairs) > TOL:
            continue
        data = copy.encode(xt)
        back = codec["decode"](xt, data)
        require(back.nodes == copy.nodes, "The stretched solid failed typed readback")
        results.append((cut, data, solid, moves))
    require(results, "No stretch keeps every vertex on its faces")
    return results


def vertices_mm(solid):
    return sorted(tuple(round(c * 1000., 6) for c in solid.point(v)) for v in solid.nodes.values() if solid.k(v) == 18)


def circles_mm(solid):
    out = []
    for n in solid.nodes.values():
        if solid.k(n) == 31:
            out.append(tuple(round(c * 1000., 6) for c in solid.get(n, "centre")) +
                       (round(solid.get(n, "radius") * 1000., 6),))
    return sorted(out)


def same_points(a, b, tol=MATCH_MM):
    """Multiset equality of point lists within tol (greedy on sorted lists, then exhaustive fallback)."""
    if len(a) != len(b):
        return False
    rest = list(b)
    for p in a:
        hit = next((i for i, q in enumerate(rest) if all(abs(x - y) <= tol for x, y in zip(p, q))), None)
        if hit is None:
            return False
        rest.pop(hit)
    return True


# ------------------------------------------------------------------ bounds caches
def _boxy(v):
    if not all(isfinite(a) and abs(a) < 100 for a in v) or not v[9] > 1e-6:
        return False
    s = v[9]
    return (all(abs(v[i] - (v[i+3] + v[i+6]) / 2) < 1e-9 * s for i in range(3)) and
            all(v[i+3] >= v[i+6] for i in range(3)) and
            abs(v[9] - sqrt(fsum(((v[i+3] - v[i+6]) / 2) ** 2 for i in range(3)))) < 1e-9 * s)


def _box(high, low):
    centre = [(h + l) / 2 for h, l in zip(high, low)]
    return (*centre, *high, *low, sqrt(fsum(((h - l) / 2) ** 2 for h, l in zip(high, low))))


def _plane_box(model, normal):
    centre = list(model[:3])
    high = [c + 1.1 * (h - c) for c, h in zip(centre, model[3:6])]
    low = [c + 1.1 * (l - c) for c, l in zip(centre, model[6:9])]
    centre[normal] = high[normal] = low[normal] = 0.
    return (*centre, *high, *low, sqrt(fsum((h - c) ** 2 for h, c in zip(high, centre))))


def model_box(streams):
    """The stored model box: the ModelHeader record (2018 and later) or the first lightweight record (2016)."""
    if HEADER in streams:
        header = streams[HEADER]
        # from the end: 2024 and later 160, 2023 156, 2022 124 (filletcap3-01 years copies), 92 seen in older files
        found = [o for o in (len(header) - 92, len(header) - 124, len(header) - 156, len(header) - 160)
                 if o >= 0 and _boxy(unpack_from("<10d", header, o))]
        require(len(found) == 1, "Unknown model header bounds")
        return unpack_from("<10d", header, found[0])
    light = streams[LIGHTWEIGHT]
    require(_boxy(unpack_from("<10d", light, 4)), "Unknown lightweight bounds")
    return unpack_from("<10d", light, 4)


def new_box(old, axis, shift):
    """Move the box faces on the stretched side; the axis is a model axis."""
    k = max(range(3), key=lambda i: abs(axis[i]))
    high, low = list(old[3:6]), list(old[6:9])
    s = 1. if axis[k] > 0 else -1.
    for side in (high, low):
        level = s * side[k]
        side[k] += s * shift(level)
    high, low = [max(a, b) for a, b in zip(high, low)], [min(a, b) for a, b in zip(high, low)]
    return _box(high, low)


def write_bounds(streams, old, new):
    before, after = pack("<10d", *old), pack("<10d", *new)
    out = {}
    for name in (HEADER, "Header2", CONFIG, LIGHTWEIGHT):
        if name in streams and before in streams[name]:
            out[name] = streams[name].replace(before, after)
    require(out, "The model bounds are not stored where expected")
    light = out.get(LIGHTWEIGHT, streams.get(LIGHTWEIGHT))
    if light is not None:
        for normal in range(3):
            a, b = pack("<10d", *_plane_box(old, normal)), pack("<10d", *_plane_box(new, normal))
            if light.count(a) == 1:
                light = light.replace(a, b)
        out[LIGHTWEIGHT] = light
    return out


# ------------------------------------------------------------------ rollback states
def _rollback_class():
    from .native_corner_pocket_journal import Journal

    class Rollback(Journal):
        """Any SOLIDWORKS rollback journal, recording where each image keeps its reference points."""
        image_types = frozenset(range(1, 1024))

        def valid_highest(self, highest, mark):
            return True

        def image(self):
            node = super().image()
            if node.type in POINTS:
                encoded = self.image_bytes[node]
                offset = self.reader.p - sum(len(data) for _, data in encoded)
                for name, data in encoded:
                    if name in POINTS[node.type]:
                        require(len(data) == 24, "Unexpected stored point in a rollback state")
                        self.points.setdefault(id(node), []).append(offset)
                    offset += len(data)
            return node

    return Rollback


def read_rollback(raw, graph):
    Rollback = _rollback_class()
    journal = Rollback.__new__(Rollback)
    journal.points = {}
    try:
        Rollback.__init__(journal, raw, graph.schema_name, graph, expected_marks=-1, max_bytes=8 << 20)
    except ValueError as exc:
        require("incomplete journal main line" in str(exc), "Unreadable rollback states: %s" % exc)
        marks = len(journal.marks)
    journal = Rollback.__new__(Rollback)
    journal.points = {}
    try:
        Rollback.__init__(journal, raw, graph.schema_name, graph, expected_marks=marks, max_bytes=8 << 20)
    except ValueError as exc:
        raise Refused("Unreadable rollback states: %s" % exc) from exc
    order, index = [], journal.current
    while index:
        order.append(index)
        index = journal.marks[index].previous
    return journal, order


def _states(journal, order):
    """(state, images introduced into it) for each rollback state, newest first; the first is the saved solid."""
    states = list(journal.replay())
    require(len(states) == len(order), "Rollback marks and states disagree")
    introduced = [{}]
    for index in order[:-1]:
        change = journal.changes[index]
        introduced.append({**change.restored, **change.older})
    return list(zip(states, introduced))


def stretch_rollback(raw, graph_before, graph_after, pad, shift, active_moves, codec, xt):
    """Move the reference points of every older solid state the same way as the saved solid."""
    require(not any(graph_before.nodes[i].kind == INTERSECTION for i in active_moves),
            "An intersection curve would move, and the older solid states keep it elsewhere")
    journal, order = read_rollback(raw, graph_before)
    out = bytearray(raw)
    previous = active_moves
    checks = []
    for number, (state, images) in enumerate(_states(journal, order)):
        if number == 0:
            checks.append(None)
            continue
        solid = Solid(state=state)
        moves = plan(solid, pad.axis, shift)
        for index in state:
            if index not in images and state[index].type in GEOMETRY:
                require(moves.get(index, 0.) == previous.get(index, 0.),
                        "An older solid state would move differently from the saved one")
        for index, node in images.items():
            amount = moves.get(index, 0.)
            if not amount:
                continue
            for offset in journal.points.get(id(node), ()):
                point = unpack_from(">3d", raw, offset)
                pack_into(">3d", out, offset, *(x + amount * a for x, a in zip(point, pad.axis)))
        checks.append(checked_pairs(solid))
        previous = moves
    patched = bytes(out)
    again, order2 = read_rollback(patched, graph_after)
    require(order2 == order, "The stretched rollback changed its marks")
    for (state, _), pairs in zip(_states(again, order2), checks):
        if pairs:
            require(consistent(Solid(state=state), pairs) <= TOL, "An older solid state does not stretch cleanly")
    return patched


# ------------------------------------------------------------------ the whole file
def rewrite(data, new, *, accept=None, codecs=None):
    """The source part with the first Extruded Boss at `new` metres deep.

    accept(solid) -> bool picks the stretch (FreeCAD's rebuilt shape); without it exactly one clean stretch must
    exist. Returns (bytes, details) and raises Refused with a technical reason otherwise."""
    from .sw2fc import xt
    from .part_save_version import format_from_streams
    if codecs is None:
        from .native_body_position import codecs as load
        codecs = load()
    archive_codec, graph_codec = codecs
    archive = archive_codec["parse_archive"](data)
    streams = {name: member.expanded for name, member in archive.streams.items()}
    require(sum(name.endswith("-ResolvedFeatures") for name in streams) == 1 and PARTITION in streams,
            "Expected one configuration")
    version = format_from_streams(streams)
    pad = first_pad(streams[HISTORY], version)
    require(isfinite(new) and 1e-6 <= new <= 10. and not _near(new, pad.depth, 1e-12), "Unsupported new depth")
    active, tail = split_partition(streams[PARTITION])
    rollback, rest = split_partition(tail) if tail else (None, b"")
    require(not rest, "Unexpected extra solid frames")
    results = stretched(active, pad, new, graph_codec, xt)
    from .native_history_levels import keeps_order
    source = Solid(graph_codec["decode"](xt, active))
    results = [r for r in results if keeps_order(source, r[2], pad.axis)]
    require(results, "Every stretch would carry a face past one that stays")
    if accept is not None:
        results = [r for r in results if accept(r[2])]
        require(results, "No stretch matches the shape FreeCAD rebuilt")
        require(all(same_points(vertices_mm(r[2]), vertices_mm(results[0][2])) and
                    same_points(circles_mm(r[2]), circles_mm(results[0][2])) for r in results[1:]),
                "More than one stretch fits the shape FreeCAD rebuilt")
    else:
        require(len(results) == 1, "More than one stretch fits; FreeCAD's rebuilt shape is needed to choose")
    cut, raw, solid, moves = results[0]
    shift = shift_function(pad.depth, cut, new - pad.depth)
    partition = frame(raw)
    if rollback is not None:
        before = graph_codec["decode"](xt, active)
        partition += frame(stretch_rollback(rollback, before, solid.graph, pad, shift, moves, graph_codec, xt))
    old_box = model_box(streams)
    replacements = write_bounds(streams, old_box, new_box(old_box, pad.axis, shift))
    replacements[PARTITION] = partition
    from . import native_history_levels as later
    moved, kept = later.level_moves(Solid(graph_codec["decode"](xt, active)), solid, pad.axis)
    if KEYWORDS in streams:
        replacements[KEYWORDS] = write_keywords(streams[KEYWORDS], pad, new)

    def build(history):
        replacements[HISTORY] = history
        built = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
        if DISPLAY in archive.streams:
            from .native_archive_cache import omit_display
            built = omit_display(archive_codec, archive_codec["parse_archive"](built))
        return built
    result, shifted = later.settle(data, write_history(streams[HISTORY], pad, new), pad.name, new * 1000., moved,
                                   pad.axis, build, later.dimension_values(streams[HISTORY], version, pad.name), kept)
    details = {"feature": pad.name, "plane": pad.plane, "reversed": pad.reversed, "old": pad.depth, "new": new,
               "cut": cut, "moved": len(moves), "version": version, "history_levels": shifted}
    return result, details
