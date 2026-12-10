# SPDX-License-Identifier: LGPL-2.1-or-later
"""A linear sketch dimension under an Extruded Boss/Cut, written without SOLIDWORKS (sketchdims, post-0.5.0 trial).

The edit: one dimension of a line sketch (a rectangle's width or height) changes, the sketch is the profile of
exactly one Extruded Boss or Cut, and the dimension spans the sketch's whole extent along one sketch axis (two point
levels, low and high). One side moves by the change; which one is SOLIDWORKS's choice for a sketch not located from
the origin, so both are tried and FreeCAD's rebuilt shape chooses (in plain Python the call is refused when both fit).

Solid: the feature's side face at the moving level moves along the sketch axis, as a depth edit moves an end face
(native_extrude_depth.plan_local: faces that run along the axis stretch, faces past the slice that touch the moved
face ride along). History, values only, in the sketch's record (FIRST CUT, to be checked against SOLIDWORKS's own
edit in featcap-08 job 41): every (u, v) point pair whose coordinate along the axis is the moving level, and every
copy of the dimension value. The tree reader must then read the sketch with exactly those points moved and the
dimension at its new value, and everything else as it was."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re
from math import isfinite
from struct import pack_into, unpack_from

from . import native_extrude_depth as ed
from . import native_pad_stretch as ps
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)
from .native_plane_offset import _owners, _record

HISTORY, PARTITION, KEYWORDS, DISPLAY = ps.HISTORY, ps.PARTITION, ps.KEYWORDS, ps.DISPLAY
MATCH = 1e-12


@dataclass(frozen=True)
class Edit:
    sketch: str
    dimension: str      # full name, D1@Sketch1
    old: float          # metres
    axis: int           # sketch axis (0 = u, 1 = v)
    low: float          # sketch levels along the axis, metres
    high: float
    rotation: tuple     # sketch to model, row-major
    origin: tuple       # metres
    feature: object     # native_extrude_depth.Feature built from the sketch
    record: tuple       # (start, end) of the sketch's record in the history
    points: tuple = ()  # ((u, v), ...) of the sketch's line ends, metres
    sides: tuple = ()   # the levels (high, low) allowed to move: no arc reaches them
    exact: bool = True  # the dimension's value is stored (older files keep only its text)
    ends: tuple = ()    # ((old level, new level), (old level, new level)) from FreeCAD, when it said
    circles: tuple = () # ((centre (u, v), stored point (u, v)), ...) of the sketch's full circles, metres


def _row(tree, name):
    rows = [f for f in (tree or {}).get("features", []) if f.get("name") == name]
    require(len(rows) == 1, "The feature %s is not in the tree once" % name)
    return rows[0]


def find_edit(history, version, tree, sketch, dimension, hint=None):
    """hint, from the FreeCAD constraint when known: ("ends", sketch axis, ((old, new), (old, new))) with the
    constraint's two ends before and after the edit in metres (FreeCAD may move either end or both), or the older
    (sketch axis, level that stays[, side of it the moving end is on])."""
    row = _row(tree, sketch)
    require(row.get("type") == "ProfileFeature", "%s is not a sketch" % sketch)
    body = row.get("sketch") or {}
    segments = [g for g in body.get("segments") or [] if not g.get("construction")]
    require(segments and all(g.get("kind") in ("line", "arc") for g in segments),
            "Only sketches of lines and arcs are written yet")
    dims = [d for d in row.get("dimensions") or [] if d.get("name") in (dimension, "%s@%s" % (dimension, sketch))]
    require(len(dims) == 1, "%s has no dimension %s" % (sketch, dimension))
    text = str(dims[0].get("text") or "")
    require(not text.startswith(("<", "R", "X")) and "\u00b0" not in text, "%s is not a linear dimension" % dimension)
    stored = dims[0].get("system_value")
    pts = [g[k] for g in segments if g.get("kind") == "line" for k in ("start", "end")]
    # construction lines place things (a hole pattern's rectangle): their ends move with a level, nothing bends
    guides = [g[k] for g in body.get("segments") or [] if g.get("construction") and g.get("kind") == "line"
              for k in ("start", "end")]
    circles = [g for g in segments if g.get("kind") == "arc" and g.get("full_circle")]
    arcs = [g for g in segments if g.get("kind") == "arc" and not g.get("full_circle")]
    if stored is not None:
        fits = lambda gap: abs(gap / 1000. - stored) <= 1e-9     # noqa: E731
    else:
        try:
            value = float(text)
        except ValueError:
            raise Refused("%s has no value the reader can read" % dimension) from None
        step = 10 ** -(len(text.partition(".")[2]) or 0)
        fits = lambda gap: abs(gap - value) <= step / 2 + 1e-9    # noqa: E731  (the text is rounded for display)
    found = []
    for axis in (0, 1):
        edges = {round(p[axis], 9) for p in pts} | {round(g["center"][axis], 9) for g in circles}
        # a dimension may also run from the sketch origin or an arc's centre to an edge or a circle's centre (a
        # hole's position); only an edge or a circle can move
        anchors = edges | {0.0} | {round(g["center"][axis], 9) for g in arcs} | {round(p[axis], 9) for p in guides}
        levels = sorted(anchors)
        for i, low in enumerate(levels):
            for high in levels[i + 1:]:
                if (low in edges or high in edges) and fits(high - low):
                    found.append((axis, low / 1000., high / 1000., (high - low) / 1000.))
    ends = None
    if hint is not None and hint[0] == "ends":
        _, h_axis, ends = hint
        olds = sorted(o for o, _ in ends)
        found = [f for f in found if f[0] == h_axis and abs(f[1] - olds[0]) <= 1e-9 and abs(f[2] - olds[1]) <= 1e-9]
    elif hint is not None:     # (axis, level that stays[, side of it the other end is on: +1 or -1])
        found = [f for f in found if f[0] == hint[0] and min(abs(f[1] - hint[1]), abs(f[2] - hint[1])) <= 1e-9]
        if len(hint) > 2:
            found = [f for f in found if (f[2] if abs(f[1] - hint[1]) <= 1e-9 else f[1]) * hint[2] >
                     hint[1] * hint[2]]
    require(found, "%s is not the distance between two of %s's straight edges" % (dimension, sketch))
    require(len(found) == 1, "%s could be any of %d distances in %s" % (dimension, len(found), sketch))
    axis, low, high, width = found[0]
    old = stored if stored is not None else width
    require(isfinite(old) and old > 1e-6, "Unexpected value of %s" % dimension)
    # an arc may not touch a level that moves: each end is allowed only when no arc reaches it
    sides = []
    line_levels = ({round(p[axis], 9) / 1000. for p in pts} |
                   {round(g["center"][axis], 9) / 1000. for g in circles})
    for level in (high, low):
        # an arc reaching the level would bend; a full circle centred on it moves whole (one reaching it does not)
        reach = [lv for g in arcs for lv in (g["start"][axis], g["end"][axis], g["center"][axis] - g["radius"],
                                               g["center"][axis] + g["radius"], g["center"][axis])]
        reach += [lv for g in circles if abs(g["center"][axis] / 1000. - level) > 1e-9
                  for lv in (g["center"][axis] - g["radius"], g["center"][axis] + g["radius"])]
        if any(abs(level - lv) <= 1e-12 for lv in line_levels) and all(abs(lv / 1000. - level) > 1e-9
                                                                         for lv in reach):
            if ends is not None:
                if any(abs(o - level) <= 1e-9 and abs(n - o) > 1e-12 for o, n in ends):
                    sides.append(level)
            elif hint is None or abs(level - hint[1]) > 1e-9:
                sides.append(level)
    if ends is not None:
        moving = [o for o, n in ends if abs(n - o) > 1e-12]
        require(len(sides) == len(moving), "Arcs meet an end of %s's %s that moved" % (sketch, dimension))
    require(sides, "Arcs meet both ends of %s's %s" % (sketch, dimension))
    users = [f for f in tree["features"] if sketch in (f.get("parents") or []) and f.get("type") != "RefPlane"]
    require(len(users) == 1 and users[0].get("type") in ("Extrusion", "Cut"),
            "%s is not the profile of exactly one Extruded Boss or Cut" % sketch)
    feature = ed.find_feature(history, version, users[0]["name"])
    frame = body.get("to_model") or {}
    require(frame.get("rotation") and frame.get("origin") and abs(frame.get("scale", 1.) - 1.) <= 1e-12,
            "%s has no plane the reader can place" % sketch)
    start, end, _ = _record(_owners(history), sketch, len(history))
    return Edit(sketch, dims[0]["name"], old, axis, low, high, tuple(frame["rotation"]),
                tuple(o / 1000. for o in frame["origin"]), feature, (start, end),
                tuple((p[0] / 1000., p[1] / 1000.) for p in pts + guides), tuple(sides), stored is not None,
                tuple(sorted((low if abs(o - low) <= 1e-9 else high, n) for o, n in ends)) if ends else (),
                tuple(((g["center"][0] / 1000., g["center"][1] / 1000.), (g["start"][0] / 1000., g["start"][1] / 1000.))
                      for g in circles))


def _model(edit, axis_vector):
    r = edit.rotation      # rows of the sketch-to-model rotation: model = R . sketch
    return [sum(r[3 * i + j] * axis_vector[j] for j in range(3)) for i in range(3)]


def write_history(history, edit, shifts, typed, version=None):
    """The sketch record with the moving level's point coordinates at `target` and the dimension's copies at its new
    value, and the Extrude/Cut record's profile corner points. Returns (bytes, [offsets changed], measured value).

    As SOLIDWORKS writes them (featcap-08 job 41, Sketch1 40 -> 46 and Sketch3 8 -> 5, every byte equal):
    - sketch: each stored (u, v) point at the moving level; the dimension copies hold the typed value, except the
      first of the pair 24 bytes apart near the record's end, which holds the measured distance (target - the end
      that stays, 0.005000000000000001 for 13.000000000000002 - 8);
    - feature: the corner triples at D1 + 31 and D1 + 55 (model x, y, z) and the (-x, z, -y) copy at D1 + 228, along
      the model axis of the move, where they sit at the moving level."""
    after = {edit.low: edit.low, edit.high: edit.high}
    after.update(shifts)
    measured = abs(after[edit.high] - after[edit.low])
    out = bytearray(history)
    start, end = edit.record
    changed = []
    near = lambda a, b: abs(a - b) <= MATCH     # noqa: E731
    # stored points: a (u, v) pair that is a sketch point (a lone double equal to a level or to the dimension value
    # is some other number: a dimension's text spot, a coordinate of a point on the level that stays)
    points = set()
    # a full circle centred on a moving level moves whole: its centre (a level point like any other) and its stored
    # point on the circle (not on the level) by the same amount
    carried = {}
    for centre, point in edit.circles:
        for moving, target in shifts:
            if near(centre[edit.axis], moving):
                carried[point] = target - moving
    known = list(edit.points) + [c for c, _ in edit.circles] + [p for _, p in edit.circles]
    at = start
    while at + 16 <= end:
        u, v = unpack_from("<2d", history, at)
        # a zero coordinate is stored as exactly 0.0; a tiny double (some count's bytes read as a number) is not one
        same = lambda x, y: x == y if y == 0. else near(x, y)      # noqa: E731
        if u == u and v == v and any(same(u, p[0]) and same(v, p[1]) for p in known):
            points.update((at, at + 8))
            done = False
            for moving, target in shifts:
                if near((u, v)[edit.axis], moving):
                    pack_into("<d", out, at + 8 * edit.axis, target)
                    changed.append(at + 8 * edit.axis)
                    done = True
            for p, d in carried.items():
                if not done and near(u, p[0]) and near(v, p[1]):
                    pack_into("<d", out, at + 8 * edit.axis, (u, v)[edit.axis] + d)
                    changed.append(at + 8 * edit.axis)
            at += 16
            continue
        at += 1
    copies = []
    at = start
    while at + 8 <= end:
        x, = unpack_from("<d", history, at)
        if at not in points and (x == edit.old if edit.exact else near(x, edit.old)):
            copies.append(at)
            at += 8
            continue
        at += 1
    for at in copies:
        pack_into("<d", out, at, measured if at + 24 in copies else typed)
        changed.append(at)
    k = max(range(3), key=lambda i: abs(_model(edit, [1. if j == edit.axis else 0. for j in range(3)])[i]))
    sign = 1. if _model(edit, [1. if j == edit.axis else 0. for j in range(3)])[k] > 0 else -1.
    q = edit.feature.d1
    shift = (lambda o: ed._shift(o, version)) if version is not None else (lambda o: o)
    # the (-x, z, -y) copy: model x -> slot 0 negated, y -> slot 2 negated, z -> slot 1
    slot, factor = {0: (0, -1.), 1: (2, -1.), 2: (1, 1.)}[k]
    for moving, target in shifts:
        level = edit.origin[k] + sign * moving
        new_level = edit.origin[k] + sign * target
        for corner in (31, 55):
            at = q + shift(corner) + 8 * k
            if near(unpack_from("<d", history, at)[0], level):
                pack_into("<d", out, at, new_level)
                changed.append(at)
        at = q + shift(228) + 8 * slot
        if near(unpack_from("<d", history, at)[0], factor * level):
            pack_into("<d", out, at, factor * new_level)
            changed.append(at)
    return bytes(out), sorted(changed), measured


def plan_face(solid, m, d, seeds):
    """{geometry index: d} moving the seed faces by d along m. Every face next to a seed must run along m (it
    stretches); a curved or slanted neighbour would have to bend, and is refused."""
    seed_ids = {id(f) for f in seeds}
    moves = {}

    def move(node):
        if node is not None:
            moves[solid.i(node)] = d
    for f in seeds:
        move(solid.node(solid.get(f, "surface")))
        for fin, edge in ed._face_edges(solid, f):
            vertex = solid.node(solid.get(fin, "vertex"))
            if vertex is not None:
                move(solid.node(solid.get(vertex, "point")))
            g = ed._other_face(solid, fin)
            if g is not None and id(g) not in seed_ids:
                surface = solid.node(solid.get(g, "surface"))
                require(surface is not None and ps.invariant(solid, surface, m),
                        "A face next to the moved edge would have to bend")
            curve = solid.node(solid.get(edge, "curve"))
            if curve is None or ps.invariant(solid, curve, m):
                continue
            move(curve)
            if solid.k(curve) == 133:
                move(solid.node(solid.get(curve, "basis_curve")))
    ps.intersections_follow(solid, moves)
    for f in solid.faces():
        surface = solid.node(solid.get(f, "surface"))
        if id(f) not in seed_ids and surface is not None:
            require(solid.i(surface) not in moves, "A surface is shared with a face that stays")
    return moves


def _seeds(source, own, m_axis, level):
    """The feature's faces that sit at the level: flat ones facing along the move, and round ones (a hole or a
    round boss) whose axis is square to the move and centred on the level."""
    out = []
    for f in own:
        surface = source.node(source.get(f, "surface"))
        kind = source.k(surface) if surface is not None else None
        if kind not in (50, 51):        # only planes and cylinders sit at a level (splines and blends have no pvec)
            continue
        at = abs(ps._dot(source.get(surface, "pvec"), m_axis) - level) <= 1e-9
        if kind == 50 and at and ps._norm(ps._cross(ed._outward(source, f), m_axis)) <= 1e-12:
            out.append(f)
        elif kind == 51 and at and abs(ps._dot(source.get(surface, "axis"), m_axis)) <= 1e-12:
            out.append(f)
    return out


def candidates(source, edit, delta):
    """(model direction, ((moving sketch level, target level), ...), moves) per way the edit can move the profile:
    the ends FreeCAD moved when it said (one or both), else each single end."""
    graph = source.graph
    own = [f for f in source.faces() if ed._producer(graph, source.i(f)) == edit.feature.object_id]
    require(own, "No face of %s is in the saved solid" % edit.feature.name)
    unit = [0., 0., 0.]
    unit[edit.axis] = 1.
    m_axis = _model(edit, unit)
    base = sum(o * c for o, c in zip(edit.origin, m_axis))
    if edit.ends:
        ways = [[]]
        for moving, target in edit.ends:
            if abs(target - moving) <= 1e-12:
                continue
            sign = 1. if moving == edit.high else -1.
            own_way = moving + sign * delta     # SOLIDWORKS's arithmetic when one end took the whole change
            ways[0].append((moving, own_way if abs(own_way - target) <= 1e-9 else target))
    else:
        ways = [[(moving, moving + sign * delta)] for sign, moving in ((1., edit.high), (-1., edit.low))
                if moving in edit.sides]     # as SOLIDWORKS computes it (0.016 - 0.003 = 0.013000000000000001)
    out = []
    for way in ways:
        moves = {}
        try:
            for moving, target in way:
                seeds = _seeds(source, own, m_axis, base + moving)
                require(seeds, "No face of %s sits on the moved edge" % edit.feature.name)
                for node, d in plan_face(source, m_axis, target - moving, seeds).items():
                    require(abs(moves.get(node, d) - d) <= 1e-15, "Both ends of %s would move one face"
                            % edit.dimension)
                    moves[node] = d
        except Refused:
            continue
        out.append((tuple(m_axis), tuple(way), moves))
    require(out, "No end of %s's %s moves without bending a face" % (edit.sketch, edit.dimension))
    return out


def shown(value, text, places=2):
    """The dimension text SOLIDWORKS keeps in KeyWords for `value` metres: millimetres, no more decimals than the
    old text or two, trailing zeros dropped (the corpus shows 4, 3.23, 7.01)."""
    places = max(len(str(text or "").partition(".")[2]), places)
    number = Decimal(repr(value * 1000.)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP).normalize()
    return format(number, "f")


def write_keywords(keywords, edit, value):
    """KeyWords with the sketch's dimension text at `value` (left as it is when the file has no entry for it)."""
    name = edit.sketch.encode()
    head = re.search(rb'<Sketch id="\d+" Name="' + re.escape(name) + rb'"[^>]*>', keywords)
    if head is None:
        return keywords
    close = keywords.find(b"</Sketch>", head.end())
    short = edit.dimension.split("@")[0].encode()
    found = list(re.finditer(rb'<Dimension Name="' + re.escape(short) + rb'">([^<]*)</Dimension>',
                             keywords[head.end():close]))
    if len(found) != 1:
        return keywords
    a, b = (head.end() + x for x in found[0].span(1))
    return keywords[:a] + shown(value, keywords[a:b].decode()).encode() + keywords[b:]


# what the reader works out from the sketch's geometry, not what the file stores: it may read otherwise once points
# move (the 0.5.1 dimension import marks a text-only dimension it could tie to geometry; the emax motor's D3 lost
# the mark when D2 moved the other holes), so the check ignores it
DERIVED = frozenset({"from_geometry"})


def _stored_dim(d):
    return {k: v for k, v in d.items() if k not in DERIVED}


def reads_back(old, new, edit, shifts, value):
    """None when the tree reader reads the written file as the source with only the sketch's moving points and the
    dimension changed. Otherwise the reason."""
    if not new or not new.get("features"):
        return "The written history does not read back"
    if (new.get("errors") or []) != (old.get("errors") or []):
        return "The written history reads with other notes"
    a, b = old["features"], new["features"]
    if [f.get("name") for f in a] != [f.get("name") for f in b]:
        return "The written history lists other features"
    for f, g in zip(a, b):
        if f.get("name") != edit.sketch:
            if f != g:
                return "%s changed in the history" % f.get("name")
            continue
        got = {d.get("name"): d for d in g.get("dimensions") or []}
        if set(got) != {d.get("name") for d in f.get("dimensions") or []}:
            return "The written dimension does not read back"
        for d in f.get("dimensions") or []:
            e = got[d.get("name")]
            if d.get("name") != edit.dimension:
                if _stored_dim(e) != _stored_dim(d):
                    return "%s changed in the history" % d.get("name")
            elif d.get("system_value") is not None:
                if abs((e.get("system_value") or 0.) - value) > 1e-12:
                    return "The written dimension does not read back"
            elif e.get("text") != shown(value, d.get("text")):
                return "The written dimension's text does not read back"
        s, t = f.get("sketch") or {}, g.get("sketch") or {}
        if len(s.get("segments") or []) != len(t.get("segments") or []):
            return "The sketch reads back with other lines"
        for p, q in zip(s["segments"], t["segments"]):
            if p.get("kind") == "arc":
                moved = [target - moving for moving, target in shifts
                         if p.get("full_circle") and abs(p["center"][edit.axis] / 1000. - moving) <= 1e-9]
                if not moved:
                    if p != q:
                        return "An arc of the sketch moved"
                    continue
                for key in ("center", "start", "end"):
                    expect = list(p[key])
                    expect[edit.axis] += moved[0] * 1000.
                    if any(abs(x - y) > 1e-6 for x, y in zip(expect, q[key])):
                        return "A moved circle does not read back where it was moved"
                if abs(p["radius"] - q["radius"]) > 1e-6:
                    return "A moved circle changed size"
                continue
            for key in ("start", "end"):
                expect = list(p[key])
                for moving, target in shifts:
                    if abs(p[key][edit.axis] / 1000. - moving) <= 1e-9:
                        expect[edit.axis] = target * 1000.
                if any(abs(x - y) > 1e-6 for x, y in zip(expect, q[key])):
                    return "The sketch's lines do not read back where they were moved"
    return None


def rewrite(data, sketch, dimension, new, *, accept=None, codecs=None, hint=None, widen=None):
    """The source part with `dimension` of `sketch` at `new` metres. Returns (bytes, details).
    widen (default: preference NativeStretchBesideSplines, off): parts holding spline, blend or offset geometry
    write when nothing the move carries is such geometry or rests on it."""
    from .sw2fc import xt
    from .part_save_version import format_from_streams
    from .native_history_levels import _tree, keeps_order
    if codecs is None:
        from .native_body_position import codecs as load
        codecs = load()
    archive_codec, graph_codec = codecs
    archive = archive_codec["parse_archive"](data)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    require(sum(key.endswith("-ResolvedFeatures") for key in streams) == 1 and PARTITION in streams,
            "Expected one configuration")
    version = format_from_streams(streams)
    tree = _tree(data)
    edit = find_edit(streams[HISTORY], version, tree, sketch, dimension, hint)
    require(isfinite(new) and 1e-6 <= new <= 10. and abs(new - edit.old) > 1e-12, "Unsupported new value")
    delta = new - edit.old
    active, tail = ps.split_partition(streams[PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    raw_source = graph_codec["decode"](xt, active)
    require(raw_source.encode(xt) == active, "The saved solid does not round-trip exactly")
    source = ed._local(raw_source)
    if widen is None:
        widen = ed.widened()
    require(not source.other or widen, "The solid has geometry this writer does not move")
    pairs = ps.checked_pairs(source)
    results = []
    found = list(candidates(source, edit, delta))
    if source.other:        # spline or blend geometry elsewhere: only moves that leave it alone
        kept = []
        for m, shifts, moves in found:
            try:
                ed._stays(source, moves)
            except Refused as exc:
                last = exc
                continue
            kept.append((m, shifts, moves))
        if not kept:
            raise last
        found = kept
    for m, shifts, moves in found:
        copy = graph_codec["decode"](xt, active)
        solid = ed._local(copy)
        ps.apply(solid, m, moves)
        if ps.consistent(solid, pairs) > ed.TOL or not keeps_order(source, solid, m):
            continue
        raw = copy.encode(xt)
        require(graph_codec["decode"](xt, raw).nodes == copy.nodes, "The moved solid failed typed readback")
        results.append((m, shifts, moves, raw, solid))
    require(results, "Every move would carry a face past one that stays")
    if accept is not None:
        results = [r for r in results if accept(r[4])]
        require(results, "No move matches the shape FreeCAD rebuilt")
    require(len(results) == 1 or all(
        ps.same_points(ps.vertices_mm(r[4]), ps.vertices_mm(results[0][4])) for r in results[1:]),
        "Either side of %s could have moved; FreeCAD's rebuilt shape is needed to choose" % edit.sketch)
    m, shifts, moves, raw, solid = results[0]
    require(max(abs(x) for x in m) > 1 - 1e-12, "The sketch axis is not a model axis")
    history, changed, value = write_history(streams[HISTORY], edit, shifts, new, version)
    require(abs(value - new) <= 1e-12, "The dimension does not follow the moved side")
    old_box = ps.model_box(streams)
    replacements = ps.write_bounds(streams, old_box, ed.new_box(old_box, source, solid, list(m)))
    replacements[PARTITION] = ps.frame(raw)
    replacements[HISTORY] = history
    if KEYWORDS in streams:
        replacements[KEYWORDS] = write_keywords(streams[KEYWORDS], edit, new)
    built = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        built = omit_display(archive_codec, archive_codec["parse_archive"](built))
    problem = reads_back(tree, _tree(built), edit, shifts, new)
    require(problem is None, problem or "")
    return built, {"sketch": edit.sketch, "dimension": edit.dimension, "feature": edit.feature.name,
                   "old": edit.old, "new": new, "direction": m, "moving": shifts[0][0], "target": shifts[0][1],
                   "shifts": shifts,
                   "copies": len(changed), "moved": len(moves), "version": version}
