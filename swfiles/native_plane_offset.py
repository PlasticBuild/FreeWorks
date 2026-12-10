# SPDX-License-Identifier: LGPL-2.1-or-later
"""Offset distance of a SOLIDWORKS reference plane, written without SOLIDWORKS (planeoffset-050).

SOLIDWORKS's own edits (featcap-07 job 40: Plane1 25 -> 28 mm under a boss, Plane2 24 -> 22 mm under a pocket)
change values only, in three records:
- the plane's record: every copy of its offset (and of its negative);
- the sketch on the plane: its stored level;
- the Extruded Boss/Cut made from that sketch: its two end levels (the plane level and the level one depth away).
A just-edited file also gains rebuild caches and has its plane display sizes refreshed; a saved file does not
need either (SOLIDWORKS's own freshly built parts have none), so they are left as they are.

In the solid the plane carries the one feature built on it: the face of that feature that shows (the boss top,
or the pocket floor) moves by the change along the plane normal, exactly as a depth edit moves it, so the
geometry is native_extrude_depth's. Only one sketch and one Extrude or Cut may use the plane; a feature with both
ends in the solid (a boss floating free of the rest) is refused, since the whole of it would have to move.

Which way the plane moves: when the plane is offset from a plane through the model origin, its level is +-offset,
and the new level is +-new. Otherwise both ways are tried and FreeCAD's rebuilt shape chooses (in plain Python
the call is refused). Later features that store a moved level follow through native_history_levels.settle."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite
import re
from struct import pack, pack_into, unpack_from

from . import native_extrude_depth as ed
from . import native_pad_stretch as ps
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)

HISTORY, PARTITION, KEYWORDS, DISPLAY = ps.HISTORY, ps.PARTITION, ps.KEYWORDS, ps.DISPLAY
FEATURE = re.compile(r"Plane\d+$")
UNRESOLVED = "sketch support plane is unresolved"
MATCH = 1e-12


@dataclass(frozen=True)
class Plane:
    name: str
    object_id: int
    offset: float
    record: tuple       # (start, end) of the plane's record in the history
    sketch: str
    sketch_record: tuple
    feature: object     # native_extrude_depth.Feature of the Extrude or Cut on the plane (None: nothing is built on it)
    feature_record: tuple
    loose: tuple = ()   # ((sketch name, record), ...) of sketches on a plane nothing is built on


def _owners(history):
    from .sldtree.archive import read_names
    return sorted((r.offset, r.value, r.object_id) for r in read_names(history)
                  if r.object_id is not None and isinstance(r.value, str))


def _record(owners, name, length):
    rows = [i for i, row in enumerate(owners) if row[1] == name]
    require(len(rows) == 1, "The feature %s is not in the history once" % name)
    i = rows[0]
    return owners[i][0], owners[i + 1][0] if i + 1 < len(owners) else length, owners[i][2]


def _has(history, record, values):
    start, end = record
    for at in range(start, end - 7):
        v, = unpack_from("<d", history, at)
        if v == v and any(abs(abs(v) - x) <= MATCH for x in values):
            return True
    return False


def find_plane(history, version, tree, name):
    """The plane, its offset, and the one sketch and Extrude/Cut built on it."""
    require(FEATURE.match(name or ""), "Not a reference plane made by SOLIDWORKS's Plane command")
    require(tree and tree.get("features"), "The part's feature tree does not read")
    features = tree["features"]
    rows = [f for f in features if f.get("name") == name]
    require(len(rows) == 1 and rows[0].get("type") == "RefPlane", "%s is not one reference plane" % name)
    dims = [d for d in rows[0].get("dimensions") or [] if d.get("name") == "D1@" + name]
    require(len(rows[0].get("dimensions") or []) == 1 and len(dims) == 1, "%s is not a plane at one offset" % name)
    require(not str(dims[0].get("text", "")).endswith("\u00b0"), "%s is set at an angle, not an offset" % name)
    offset = dims[0].get("system_value")
    require(isinstance(offset, float) and isfinite(offset) and 1e-6 <= offset <= 10., "Unexpected offset of %s" % name)
    owners = _owners(history)
    p0, p1, oid = _record(owners, name, len(history))
    users = [f for f in features if name in (f.get("parents") or [])]
    require(all(f.get("type") == "ProfileFeature" for f in users), "Something other than a sketch uses %s" % name)
    sketches = [f["name"] for f in users]
    if not sketches:
        # sketches whose support the reader does not resolve (SOLIDWORKS 2024 offset planes): the one that stores
        # the plane's offset as its level
        loose = {e.get("where") for e in tree.get("errors") or [] if e.get("error") == UNRESOLVED}
        sketches = [f["name"] for f in features if f.get("type") == "ProfileFeature" and f["name"] in loose and
                    _has(history, _record(owners, f["name"], len(history))[:2], (offset,))]
    used = [sk for sk in sketches if any(sk in (f.get("parents") or []) for f in features)]
    if not used:        # nothing is built on the plane: only it and its sketches move
        loose = tuple((sk, _record(owners, sk, len(history))[:2]) for sk in sketches)
        return Plane(name, oid, offset, (p0, p1), None, None, None, None, loose)
    require(len(sketches) == 1, "%s carries %d sketches; only one sketch on it can be written" % (name, len(sketches)))
    sketch, = sketches
    s0, s1, _ = _record(owners, sketch, len(history))
    made = [f for f in features if sketch in (f.get("parents") or [])]
    require(len(made) == 1 and ed.FEATURE.match(made[0].get("name") or ""),
            "%s is not used by exactly one Extruded Boss or Cut" % sketch)
    require(made[0].get("start") in (None, 0) and not made[0].get("start_offset") and not made[0].get("both_directions")
            and made[0].get("end") == "blind", "%s does not start at its sketch and run one blind depth" % made[0]["name"])
    feature = ed.find_feature(history, version, made[0]["name"])
    f0, f1, _ = _record(owners, feature.name, len(history))
    return Plane(name, oid, offset, (p0, p1), sketch, (s0, s1), feature, (f0, f1))


def write_keywords(keywords, plane, new, unit=.001):
    head = (' id="%d" Name="%s"' % (plane.object_id, plane.name)).encode()
    found = list(re.finditer(rb"<[A-Za-z]+" + re.escape(head) + rb'[^>]*><Dimension Name="D1">(-?[0-9.]+)', keywords))
    if len(found) != 1:
        return keywords
    text = found[0][1].decode()
    places = max(len(text.partition(".")[2]), 2)
    value = Decimal(repr(new / unit)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP).normalize()
    a, b = found[0].span(1)
    return keywords[:a] + format(value, "f").encode() + keywords[b:]


def _coordinate(v):
    return v == v and (v == 0. or 1e-9 < abs(v) < 10.) and abs(abs(v) - 1.) > 1e-12


def _plane_copies(history, out, record, old, new, axis):
    """The plane's offset copies: every double equal to +-old, except one that is another component than `axis` of
    a stored point (three coordinates, two or more not zero): the plane's display corners keep the model's
    half extents, which may happen to equal the offset (featcap-07 years files: Plane2 at 22 mm, corners at
    x = +-22 mm), and SOLIDWORKS changes only their level along the normal."""
    start, end = record
    done = []
    at = start
    while at + 8 <= end:
        v, = unpack_from("<d", history, at)
        if not (v == v and abs(abs(v) - old) <= MATCH):
            at += 1
            continue
        other = False
        for t in (at - 16, at - 8, at):
            if t < start or t + 24 > end:
                continue
            w = [unpack_from("<d", history, t + 8 * i)[0] for i in range(3)]
            if all(_coordinate(x) for x in w) and sum(x != 0. for x in w) >= 2 and at != t + 8 * axis:
                other = True
        if not other:
            pack_into("<d", out, at, new if v > 0 else -new)
            done.append(at)
        at += 8
    return done


ONE = pack("<d", 1.)
TAIL = bytes.fromhex("080000001000000001000000")


def _sketch_levels(history, record, level):
    """Offsets of the sketch's stored level: the frame origin's component (the double before 1.0) and the level
    kept with the plane's offset display (between ffffffff and 08 00 00 00 10 00 00 00 01 00 00 00). Other
    copies of the number in a sketch are coordinates that only happen to equal it (featcap-07: a dimension's
    text point and corners of the profile), which SOLIDWORKS leaves."""
    start, end = record
    frame, shown = [], []
    for at in range(start, end - 7):
        v, = unpack_from("<d", history, at)
        if not (v == v and abs(abs(v) - abs(level)) <= MATCH):
            continue
        if history[at + 8:at + 16] == ONE:
            frame.append(at)
        elif history[at - 4:at] == b"\xff\xff\xff\xff" and history[at + 8:at + 20] == TAIL:
            shown.append(at)
    return frame, shown


def _triples(history, record, values):
    start, end = record
    return [at for at in range(start, end - 23)
            if all(abs(unpack_from("<d", history, at + 8 * i)[0] - values[i]) <= MATCH for i in range(3))]


def _feature_levels(history, record, axis, level, other):
    """Offsets of the Extrude's stored start and end points' components along the axis (the start point and the
    end point, six doubles that differ only along the axis), and of the start point's copy in SOLIDWORKS's
    (-x, z, -y) frame. Measured on featcap-07: SOLIDWORKS's own plane edits change exactly these three."""
    start, end = record
    found = []
    for at in range(start, end - 47):
        a = [unpack_from("<d", history, at + 8 * i)[0] for i in range(6)]
        if not all(x == x for x in a):
            continue
        if (abs(a[axis] - level) <= MATCH and abs(a[3 + axis] - other) <= MATCH and
                all(abs(a[i] - a[3 + i]) <= MATCH for i in range(3) if i != axis)):
            found.append((at, a[:3]))
    require(len(found) == 1, "The feature's start and end points are not stored once (%d)" % len(found))
    at, p = found[0]
    frame = (-p[0], p[2], -p[1])
    copies = _triples(history, record, frame)
    require(len(copies) == 1, "The feature's start point copy is not stored once (%d)" % len(copies))
    slot = {0: 0, 1: 2, 2: 1}[axis]
    return [at + 8 * axis, at + 24 + 8 * axis, copies[0] + 8 * slot]


def write_history(history, plane, new, axis, level, other, shift):
    """The history with the plane at `new`: the plane's offset copies, its sketch's level, and the feature's start
    and end points (model coordinates along `axis`, metres) moved by `shift`."""
    out = bytearray(history)
    changed = _plane_copies(history, out, plane.record, plane.offset, new, axis)
    require(changed, "%s stores no copy of its offset" % plane.name)
    frame, shown = _sketch_levels(history, plane.sketch_record, level)
    require(len(frame) == 1, "%s's plane origin is not stored once (%d)" % (plane.sketch, len(frame)))
    for at in frame + shown:
        v, = unpack_from("<d", history, at)
        pack_into("<d", out, at, v + (shift if v * level > 0 else -shift))
    ends = _feature_levels(history, plane.feature_record, axis, level, other)
    for at in ends:
        v, = unpack_from("<d", history, at)
        pack_into("<d", out, at, v + (shift if at != ends[2] or axis == 2 else -shift))
    return bytes(out), changed + frame + shown + ends


def _directions(solid, plane, new):
    """[(m, delta along m, exposed level along m, plane level along m or None)] for each way the plane may move."""
    feature = plane.feature
    graph = solid.graph
    seeds = [f for f in solid.faces() if ed._producer(graph, solid.i(f)) == feature.object_id]
    require(seeds, "No face of %s is in the saved solid" % feature.name)
    out, both, odd = [], False, False
    for cap in seeds:
        surface = solid.node(solid.get(cap, "surface"))
        if solid.k(surface) != 50:
            continue
        n = ed._outward(solid, cap)
        for m in (n, [-x for x in n]):
            square = [f for f in seeds if solid.k(solid.node(solid.get(f, "surface"))) == 50 and
                      ps._norm(ps._cross(ed._outward(solid, f), m)) <= 1e-12]
            levels = sorted({round(ps._dot(solid.get(solid.node(solid.get(f, "surface")), "pvec"), m), 12)
                             for f in square})
            if not levels:
                continue
            far = levels[-1]
            if any(abs(lv - (far - feature.depth)) <= ed.TOL for lv in levels):
                both = True     # both ends show (or two faces one depth apart across it): not a way to move
                continue
            if any(ed.TOL < far - lv for lv in levels):
                continue
            at_plane = [lv for lv in (far, far - feature.depth) if abs(abs(lv) - plane.offset) <= 1e-9]
            if len(at_plane) == 1:
                level = at_plane[0]
                out.append((tuple(m), (new if level > 0 else -new) - level, far, level))
            else:
                odd = True
    if not out and both:
        raise Refused("Both ends of %s are in the solid: the whole feature would have to move" % feature.name)
    require(out or not odd, "%s is not offset from a plane through the model origin" % plane.name)
    keyed = {}
    for row in out:
        keyed.setdefault((tuple(round(x, 9) for x in row[0]), round(row[1], 12)), row)
    return list(keyed.values())


def moved(raw, plane, new, codec, xt):
    """[(m, delta, exposed level, plane level, cut, encoded solid, solid, moves)] for each way the plane may move."""
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    source = ed._local(graph)
    feature = plane.feature
    out = []
    last = None
    for m, delta, far, level in _directions(source, plane, new):
        try:
            results = ed.stretched(raw, feature, feature.depth + delta, codec, xt)
        except Refused as exc:
            last = exc
            continue
        for rm, cut, data, solid, moves in results:
            if all(abs(a - b) <= 1e-12 for a, b in zip(rm, m)):
                out.append((m, delta, far, level, cut, data, solid, moves))
    if not out and last is not None:
        raise last
    require(out, "No move of %s's face fits the solid" % feature.name)
    return out


def rewrite(data, name, new, *, accept=None, codecs=None):
    """The source part with plane `name` offset `new` metres. Returns (bytes, details)."""
    from .sw2fc import xt
    from .part_save_version import format_from_streams
    from . import native_history_levels as later
    if codecs is None:
        from .native_body_position import codecs as load
        codecs = load()
    archive_codec, graph_codec = codecs
    archive = archive_codec["parse_archive"](data)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    require(sum(key.endswith("-ResolvedFeatures") for key in streams) == 1 and PARTITION in streams,
            "Expected one configuration")
    version = format_from_streams(streams)
    tree = later._tree(data)
    plane = find_plane(streams[HISTORY], version, tree, name)
    require(isfinite(new) and 1e-6 <= new <= 10. and abs(new - plane.offset) > 1e-12, "Unsupported new offset")
    if plane.feature is None:
        return _loose(data, archive, archive_codec, graph_codec, xt, streams, tree, plane, new, accept)
    active, tail = ps.split_partition(streams[PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    try:
        results = moved(active, plane, new, graph_codec, xt)
    except (ValueError, KeyError, IndexError) as exc:
        raise Refused("The saved solid does not decode (%s)" % exc) from None
    source = ed._local(graph_codec["decode"](xt, active))
    results = [r for r in results if later.keeps_order(source, r[6], r[0])]
    require(results, "Every move would carry a face past one that stays")
    if accept is not None:
        results = [r for r in results if accept(r[6])]
        require(results, "No move matches the shape FreeCAD rebuilt")
        require(all(ps.same_points(ps.vertices_mm(r[6]), ps.vertices_mm(results[0][6])) and
                    ps.same_points(ps.circles_mm(r[6]), ps.circles_mm(results[0][6])) for r in results[1:]),
                "More than one move fits the shape FreeCAD rebuilt")
    else:
        # a plane edit moves only the feature's face: the slice just under it (a lower slice also carries other
        # faces of the part, which no plane edit moves)
        results = [max(results, key=lambda r: r[4])]
    m, delta, far, level, cut, raw, solid, moves = results[0]
    require(max(abs(x) for x in m) > 1 - 1e-12, "The plane's normal is not a model axis")
    k = max(range(3), key=lambda i: abs(m[i]))
    s = 1. if m[k] > 0 else -1.
    ends = (far * s, (far - plane.feature.depth) * s)
    level = level * s
    other = ends[1] if abs(ends[0] - level) <= 1e-12 else ends[0]
    history, changed = write_history(streams[HISTORY], plane, new, k, level, other, delta * s)
    old_box = ps.model_box(streams)
    replacements = ps.write_bounds(streams, old_box, ed.new_box(old_box, source, solid, m))
    replacements[PARTITION] = ps.frame(raw)
    if KEYWORDS in streams:
        replacements[KEYWORDS] = write_keywords(streams[KEYWORDS], plane, new)
    levels, kept = later.level_moves(source, solid, m)

    def build(h):
        replacements[HISTORY] = h
        built = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
        if DISPLAY in archive.streams:
            from .native_archive_cache import omit_display
            built = omit_display(archive_codec, archive_codec["parse_archive"](built))
        return built
    # later features: checked against the file with only the plane, sketch and feature records moved
    staged = build(history)
    result, shifted = later.settle(staged, history, plane.feature.name, plane.feature.depth * 1000., levels, m, build,
                                   later.dimension_values(history, version, plane.feature.name), kept)
    problem = reads_back(tree, later._tree(result), plane, new)
    require(problem is None, problem or "")
    details = {"plane": name, "old": plane.offset, "new": new, "sketch": plane.sketch, "feature": plane.feature.name,
               "direction": m, "shift": delta * s, "copies": len(changed), "history_levels": shifted,
               "moved": len(moves), "version": version}
    return result, details


def _loose(data, archive, archive_codec, graph_codec, xt, streams, tree, plane, new, accept):
    """A plane nothing is built on: its offset copies and its sketches' levels change, the solid does not."""
    from . import native_history_levels as later
    history = streams[HISTORY]
    out = bytearray(history)
    row = next(f for f in tree["features"] if f.get("name") == plane.name)
    normal = (row.get("rotation") or [0.] * 9)[6:9]
    axis = max(range(3), key=lambda i: abs(normal[i]))
    require(abs(abs(normal[axis]) - 1.) <= 1e-12, "%s's normal is not a model axis" % plane.name)
    changed = _plane_copies(history, out, plane.record, plane.offset, new, axis)
    require(changed, "%s stores no copy of its offset" % plane.name)
    for sketch, record in plane.loose:
        frame, shown = _sketch_levels(history, record, plane.offset)
        require(len(frame) == 1, "%s is not at %s's offset from a plane through the model origin" % (sketch, plane.name))
        for at in frame + shown:
            v, = unpack_from("<d", history, at)
            pack_into("<d", out, at, new if v > 0 else -new)
        changed += frame + shown
    if accept is not None:
        active, _ = ps.split_partition(streams[PARTITION])
        try:
            solid = ed._local(graph_codec["decode"](xt, active))
        except (ValueError, KeyError, IndexError) as exc:
            raise Refused("The saved solid does not decode (%s)" % exc) from None
        require(accept(solid), "FreeCAD's rebuilt shape is not the part's solid, which a plane nothing is built on "
                               "cannot change")
    replacements = {HISTORY: bytes(out)}
    if KEYWORDS in streams:
        replacements[KEYWORDS] = write_keywords(streams[KEYWORDS], plane, new)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    problem = reads_back(tree, later._tree(result), plane, new)
    require(problem is None, problem or "")
    return result, {"plane": plane.name, "old": plane.offset, "new": new, "sketch": ",".join(n for n, _ in plane.loose),
                    "feature": None, "direction": None, "shift": None, "copies": len(changed), "history_levels": 0,
                    "moved": 0, "version": None}


def reads_back(old, new, plane, value):
    """None when the tree reader reads the written file as the source with only the plane's offset changed (and,
    when the reader places the sketch, that sketch moved along its normal). Otherwise the reason."""
    if not new or not new.get("features"):
        return "The written history does not read back"
    if (new.get("errors") or []) != (old.get("errors") or []):
        return "The written history reads with other notes"
    a, b = old["features"], new["features"]
    if [f.get("name") for f in a] != [f.get("name") for f in b]:
        return "The written history lists other features"
    for f, g in zip(a, b):
        da, db = f.get("dimensions") or [], g.get("dimensions") or []
        if f.get("name") == plane.name:
            if len(db) != 1 or abs((db[0].get("system_value") or 0.) - value) > 1e-12:
                return "The written offset does not read back"
            continue
        if [(d.get("name"), d.get("system_value")) for d in da] != [(d.get("name"), d.get("system_value")) for d in db]:
            return "%s's dimensions changed in the history" % f.get("name")
        if f.get("depth") != g.get("depth"):
            return "%s's depth changed in the history" % f.get("name")
        s, t = f.get("sketch") or {}, g.get("sketch") or {}
        if s.get("segments") != t.get("segments"):
            return "%s's geometry changed in the history" % f.get("name")
        if s.get("to_model") and t.get("to_model") and s["to_model"]["rotation"] != t["to_model"]["rotation"]:
            return "%s's plane turned" % f.get("name")
    return None
