# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change the depth of any blind Extruded Boss or Cut of an imported SOLIDWORKS part, without SOLIDWORKS.

native_pad_stretch moves everything past a slice through the first Pad. A later Boss or a Cut sits inside the
rest of the solid, so here only the feature's own end face (the Boss top or the Cut floor, found by the faces'
producer attribute) and the faces connected to it past the slice move; faces that run along the extrude
direction stretch; anything else that would have to bend refuses the slice. Each slice and direction is one
candidate, and the caller keeps only one that agrees with the solid FreeCAD rebuilt (native_shape_match).

The history keeps the depth (D1) and its copies in the measured slots after D1, the keyword index shows the new
value, the bounds follow the moved faces, and the rollback states and display cache are dropped."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite
import re
from struct import pack_into, unpack_from

from . import native_pad_stretch as ps
from .native_pad_stretch import Refused, require

HISTORY, PARTITION, KEYWORDS, DISPLAY = ps.HISTORY, ps.PARTITION, ps.KEYWORDS, ps.DISPLAY
TOL = ps.TOL
FEATURE = re.compile(r"(Boss-Extrude|Base-Extrude|Extrude|Cut-Extrude)\d+$")
# Depth slots after D1 (2018-2024 offsets; 2016 files two bytes shorter, 2025 one byte longer). Every one of these
# that holds +-depth in a feature record is a copy of it (survey of the 51 public parts). The vector at 55/63/71
# is the extrude vector (depth x direction) only when it is a model axis times the depth: it is checked as a whole.
SLOTS = (0, 325, 349, 389, 397, 413, 421, 487, 511, 559, 583)
VECTOR = (55, 63, 71)
PARAMETERS = (583, 511)   # the last copy: 583 in the longer records, 511 in the shorter (Top Plane class)


def _shift(offset, version):
    if not offset:
        return 0
    return offset - 2 if version < 10000 else offset + 1 if version >= 18000 else offset


@dataclass(frozen=True)
class Feature:
    name: str
    object_id: int
    d1: int
    depth: float
    cut: bool
    copies: tuple       # ((offset, sign), ...)


def find_feature(history, version, name):
    """The named Extrude or Cut, its depth and its depth copies."""
    from .sldtree.archive import read_names, read_scalars
    require(FEATURE.match(name or ""), "Not an Extruded Boss or Cut")
    names = read_names(history)
    owners = [row for row in names if row.object_id is not None and isinstance(row.value, str)]
    rows = [row for row in owners if row.value == name]
    require(len(rows) == 1, "The feature %s is not in the history once" % name)
    row = rows[0]
    following = min([r.offset for r in owners if r.offset > row.offset] or [len(history)])
    scalars = [s for s in read_scalars(history, names, sw_version=version) if row.offset < s.offset < following]
    require(scalars, "%s has no stored depth" % name)
    d1 = scalars[0]
    depth = d1.value
    require(isfinite(depth) and 1e-6 <= depth <= 10., "Unexpected depth of %s" % name)
    q = d1.offset
    require(q + _shift(511, version) + 8 <= following, "%s has a short record" % name)
    tol = 1e-9 * max(1., depth)
    copies = []
    for slot in SLOTS:
        at = q + _shift(slot, version)
        if at + 8 > following:
            continue
        v, = unpack_from("<d", history, at)
        for sign in (1, -1):
            if abs(v - sign * depth) <= tol:
                copies.append((at, sign))
    require(any(at in {q + _shift(p, version) for p in PARAMETERS} for at, _ in copies),
            "%s is not a one-direction blind extrude of a measured layout" % name)
    vector = [unpack_from("<d", history, q + _shift(o, version))[0] for o in VECTOR]
    big = [i for i, v in enumerate(vector) if abs(v) > tol]
    if len(big) == 1 and abs(abs(vector[big[0]]) - depth) <= tol and all(abs(v) <= 1e-15 for i, v in
                                                                           enumerate(vector) if i != big[0]):
        o = q + _shift(VECTOR[big[0]], version)
        copies.append((o, 1 if vector[big[0]] > 0 else -1))
    return Feature(name, row.object_id, q, depth, name.startswith("Cut"), tuple(sorted(set(copies))))


def write_history(history, feature, new):
    out = bytearray(history)
    tol = 1e-9 * max(1., feature.depth)
    for offset, sign in feature.copies:
        require(abs(unpack_from("<d", history, offset)[0] - sign * feature.depth) <= tol, "Stale depth copy")
        pack_into("<d", out, offset, sign * new)
    return bytes(out)


def write_keywords(keywords, feature, new, unit=.001):
    head = (' id="%d" Name="%s"' % (feature.object_id, feature.name)).encode()
    found = list(re.finditer(rb"<[A-Za-z]+" + re.escape(head) + rb'[^>]*><Dimension Name="D1">(-?[0-9.]+)', keywords))
    if len(found) != 1:
        return keywords
    text = found[0][1].decode()
    places = max(len(text.partition(".")[2]), 2)
    value = Decimal(repr(new / unit)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP).normalize()
    a, b = found[0].span(1)
    return keywords[:a] + format(value, "f").encode() + keywords[b:]


# ---------------------------------------------------------------------------------------------- geometry
def _producer(graph, face_index):
    from .native_revolve_sector import _FACE, _owned
    try:
        rows = _owned(graph, face_index)
        return graph.value(rows[_FACE][2], "values")[1]
    except (KeyError, IndexError, TypeError, AttributeError, Refused):
        return None


def _outward(solid, face):
    surface = solid.node(solid.get(face, "surface"))
    n = solid.get(surface, "normal")
    sign = (1 if solid.get(face, "sense") == "+" else -1) * (1 if solid.get(surface, "sense") == "+" else -1)
    return [sign * x for x in n]


def _face_levels(solid, face, m):
    levels = set()
    surface = solid.node(solid.get(face, "surface"))
    if solid.k(surface) == 50 and ps._norm(ps._cross(solid.get(surface, "normal"), m)) <= 1e-12:
        levels.add(ps._dot(solid.get(surface, "pvec"), m))
    for loop in solid.face_loops(face):
        for fin in solid.fins(loop):
            vertex = solid.node(solid.get(fin, "vertex"))
            if vertex is not None:
                levels.add(ps._dot(solid.point(vertex), m))
            edge = solid.node(solid.get(fin, "edge"))
            curve = solid.node(solid.get(edge, "curve")) if edge is not None else None
            if curve is not None and solid.k(curve) in (31, 32):
                levels.add(ps._dot(solid.get(curve, "centre"), m))
    return levels


def _face_edges(solid, face):
    for loop in solid.face_loops(face):
        for fin in solid.fins(loop):
            edge = solid.node(solid.get(fin, "edge"))
            if edge is not None:
                yield fin, edge


def _other_face(solid, fin):
    other = solid.node(solid.get(fin, "other"))
    if other is None:
        return None
    return solid.node(solid.get(solid.node(solid.get(other, "loop")), "face"))


def plan_local(solid, m, cut, delta, seeds):
    """{geometry index: delta} moving the faces past `cut` (along m) connected to the seed faces."""
    faces = solid.faces()
    surf = {id(f): solid.node(solid.get(f, "surface")) for f in faces}
    still = {id(f) for f in faces if surf[id(f)] is not None and ps.invariant(solid, surf[id(f)], m)}
    beyond = {id(f) for f in faces if id(f) not in still and min(_face_levels(solid, f, m) or {cut}) > cut}
    # a face along m wholly past the slice (the walls of a later cut or boss on the end face) rides along
    riding = {id(f) for f in faces if id(f) in still and min(_face_levels(solid, f, m) or {cut}) > cut}
    require(all(id(s) in beyond for s in seeds), "The end face is not past the slice")
    component, todo = set(), [s for s in seeds]
    while todo:
        f = todo.pop()
        if id(f) in component:
            continue
        component.add(id(f))
        for fin, edge in _face_edges(solid, f):
            g = _other_face(solid, fin)
            if g is not None and (id(g) in beyond or id(g) in riding) and id(g) not in component:
                todo.append(g)
    moving_faces = [f for f in faces if id(f) in component]
    moves = {}

    def move(node):
        if node is not None:
            moves[solid.i(node)] = delta

    moving_vertices = set()
    for f in moving_faces:
        if id(f) not in riding:     # a surface along m is the same surface after the move
            move(surf[id(f)])
        for fin, edge in _face_edges(solid, f):
            vertex = solid.node(solid.get(fin, "vertex"))
            if vertex is not None:
                moving_vertices.add(id(vertex))
                move(solid.node(solid.get(vertex, "point")))
            curve = solid.node(solid.get(edge, "curve"))
            if curve is None or ps.invariant(solid, curve, m):
                continue
            g = _other_face(solid, fin)
            require(g is None or id(g) in component or id(g) in still,
                    "A curved or slanted face meets the moved end face")
            move(curve)
            if solid.k(curve) == 133:
                move(solid.node(solid.get(curve, "basis_curve")))
    # faces outside the moving set that touch a moved vertex must run along the direction
    for f in faces:
        if id(f) in component or id(f) in still:
            continue
        for fin, edge in _face_edges(solid, f):
            vertex = solid.node(solid.get(fin, "vertex"))
            require(vertex is None or id(vertex) not in moving_vertices,
                    "A face outside the feature would have to bend")
    ps.intersections_follow(solid, moves)
    # a surface shared with a face that stays cannot move
    for f in faces:
        if id(f) not in component and surf[id(f)] is not None:
            require(solid.i(surf[id(f)]) not in moves or id(f) in still, "A surface is shared across the slice")
    return moves


def candidates(solid, feature, new):
    """(direction, cut level, moves) for each direction and slice that moves the feature's end face cleanly."""
    graph = solid.graph
    seeds_all = [f for f in solid.faces() if _producer(graph, solid.i(f)) == feature.object_id]
    require(seeds_all, "No face of %s is in the saved solid" % feature.name)
    delta = new - feature.depth
    out = []
    tried = set()
    for cap in seeds_all:
        surface = solid.node(solid.get(cap, "surface"))
        if solid.k(surface) != 50:
            continue
        n = _outward(solid, cap)
        for m in (n, [-x for x in n]):
            key = tuple(round(x, 9) for x in m)
            if key in tried:
                continue
            tried.add(key)
            # the end faces: planar feature faces square to m at the far level
            far_faces = [f for f in seeds_all if solid.k(solid.node(solid.get(f, "surface"))) == 50 and
                         ps._norm(ps._cross(_outward(solid, f), m)) <= 1e-12]
            far = max(ps._dot(solid.get(solid.node(solid.get(f, "surface")), "pvec"), m) for f in far_faces)
            seeds = [f for f in far_faces if abs(ps._dot(solid.get(solid.node(solid.get(f, "surface")), "pvec"), m)
                                                - far) <= TOL]
            start = far - feature.depth
            levels = [lv for lv in ps.levels(solid, m) if start - TOL <= lv <= far + TOL]
            if not levels or abs(levels[-1] - far) > TOL:
                continue
            for low, high in zip(levels, levels[1:]):
                cut = (low + high) / 2
                if cut <= start:
                    continue
                try:
                    moves = plan_local(solid, m, cut, delta, seeds)
                except Refused:
                    continue
                out.append((tuple(m), cut, moves))
    require(out, "Every slice through %s would bend a face" % feature.name)
    return out


def _local(graph):
    """The solid, allowing geometry this writer cannot move (splines, blends, offsets) where nothing moves."""
    from .native_round_edit import Local
    return Local(graph)


def _stays(solid, moves):
    """Nothing the stretch moves is of a kind it cannot move, and no other geometry rests on what moves."""
    from .native_round_edit import stays
    odd = sorted({solid.k(solid.nodes[i]) for i in moves} - ps.GEOMETRY)
    require(not odd, "The stretch would move geometry this writer cannot move (Parasolid types %s)"
            % ", ".join(map(str, odd)))
    stays(solid, moves)


def widened():
    """Post-0.5.0 trial switch (preference NativeStretchBesideSplines, off by default): stretch parts that hold
    spline, blend or offset geometry away from the stretch."""
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(
            "NativeStretchBesideSplines", False)
    except Exception:
        return False


def stretched(raw, feature, new, codec, xt, widen=False):
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    source = _local(graph)
    if source.other and not widen:
        raise Refused("The solid has geometry this writer does not stretch (Parasolid types %s)"
                      % ", ".join(map(str, sorted({source.k(source.nodes[i]) for i in source.other}))))
    pairs = ps.checked_pairs(source)
    results = []
    found = candidates(source, feature, new)
    if source.other:        # spline or blend geometry elsewhere in the part: only stretches that leave it alone
        kept = []
        for m, cut, moves in found:
            try:
                _stays(source, moves)
            except Refused as exc:
                last = exc
                continue
            kept.append((m, cut, moves))
        if not kept:
            raise last
        found = kept
    for m, cut, moves in found:
        copy = codec["decode"](xt, raw)
        solid = _local(copy)
        ps.apply(solid, m, moves)
        if ps.consistent(solid, pairs) > TOL:
            continue
        data = copy.encode(xt)
        require(codec["decode"](xt, data).nodes == copy.nodes, "The stretched solid failed typed readback")
        results.append((m, cut, data, solid, moves))
    require(results, "No slice keeps every vertex on its faces")
    return results


def _extent(solid, m):
    """(low, high) along a model axis m from vertices, circles square to m and planes square to m; circles at an
    angle and other curved faces count by their full reach (a conservative check against the stored box)."""
    levels = [ps._dot(solid.point(v), m) for v in solid.nodes.values() if solid.k(v) == 18]
    for node in solid.nodes.values():
        k = solid.k(node)
        if k == 31:
            c = ps._dot(solid.get(node, "centre"), m)
            reach = solid.get(node, "radius") * ps._norm(ps._cross(solid.get(node, "normal"), m))
            levels += [c - reach, c + reach]
        elif k == 50 and ps._norm(ps._cross(solid.get(node, "normal"), m)) <= 1e-12:
            levels.append(ps._dot(solid.get(node, "pvec"), m))
    return min(levels), max(levels)


def new_box(old, before, after, m):
    """The stored box with its two faces along model axis m following the moved solid."""
    k = max(range(3), key=lambda i: abs(m[i]))
    s = 1. if m[k] > 0 else -1.
    lo0, hi0 = _extent(before, m)
    lo1, hi1 = _extent(after, m)
    high, low = list(old[3:6]), list(old[6:9])
    if s > 0:
        stored = (low[k], high[k])
    else:
        stored = (-high[k], -low[k])
    require(abs(stored[0] - lo0) <= 1e-9 and abs(stored[1] - hi0) <= 1e-9,
            "The stored bounds do not follow from the solid's vertices and circles")
    if s > 0:
        low[k], high[k] = lo1, hi1
    else:
        low[k], high[k] = -hi1, -lo1
    return ps._box(high, low)


def rewrite(data, name, new, *, accept=None, codecs=None, widen=None):
    """The source part with feature `name` at `new` metres deep. Returns (bytes, details)."""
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
    require(isfinite(new) and 1e-6 <= new <= 10. and abs(new - feature.depth) > 1e-12, "Unsupported new depth")
    active, tail = ps.split_partition(streams[PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    results = stretched(active, feature, new, graph_codec, xt, widened() if widen is None else widen)
    from .native_history_levels import keeps_order
    source = _local(graph_codec["decode"](xt, active))
    results = [r for r in results if keeps_order(source, r[3], r[0])]
    require(results, "Every stretch would carry a face past one that stays")
    if accept is not None:
        results = [r for r in results if accept(r[3])]
        require(results, "No stretch matches the shape FreeCAD rebuilt")
        require(all(ps.same_points(ps.vertices_mm(r[3]), ps.vertices_mm(results[0][3])) and
                    ps.same_points(ps.circles_mm(r[3]), ps.circles_mm(results[0][3])) for r in results[1:]),
                "More than one stretch fits the shape FreeCAD rebuilt")
    else:
        require(len(results) == 1, "More than one stretch fits; FreeCAD's rebuilt shape is needed to choose")
    m, cut, raw, solid, moves = results[0]
    require(max(abs(x) for x in m) > 1 - 1e-12, "The extrude direction is not a model axis")
    before = _local(graph_codec["decode"](xt, active))
    old_box = ps.model_box(streams)
    replacements = ps.write_bounds(streams, old_box, new_box(old_box, before, solid, m))
    replacements[PARTITION] = ps.frame(raw)
    from . import native_history_levels as later
    moved, kept = later.level_moves(before, solid, m)
    if KEYWORDS in streams:
        replacements[KEYWORDS] = write_keywords(streams[KEYWORDS], feature, new)

    def build(history):
        replacements[HISTORY] = history
        built = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
        if DISPLAY in archive.streams:
            from .native_archive_cache import omit_display
            built = omit_display(archive_codec, archive_codec["parse_archive"](built))
        return built
    result, shifted = later.settle(data, write_history(streams[HISTORY], feature, new), feature.name, new * 1000., moved,
                                   m, build, later.dimension_values(streams[HISTORY], version, feature.name), kept)
    details = {"history_levels": shifted, "feature": feature.name, "old": feature.depth, "new": new, "cut": cut, "direction": m,
               "moved": len(moves), "copies": len(feature.copies), "version": version}
    return result, details
