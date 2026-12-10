# SPDX-License-Identifier: LGPL-2.1-or-later
"""Size and depth of a SOLIDWORKS Hole Wizard drilled hole, solid side (holesize-050, in progress).

A simple blind drilled hole is one cylinder and one drill-point cone, both owned by the Hole feature, on the axis of
the circle where the hole meets the face it starts from. At a new diameter and depth the cylinder takes the new
radius, the shoulder circle (cylinder to cone) moves along the axis to the new depth and takes the new radius, the
cone keeps its point angle and sits on the new shoulder, and its point moves with it; nothing else of the solid
changes. Checked against featcap-01 jobs 34 (D6 x 10) and 35 (D8 x 12): the D6 part written at D8 x 12 has the D8
part's geometry.

In the history (featcap-03 job 36, SOLIDWORKS's own edits D6 x 10 -> x 12 -> D8 x 12): the hole's data and its profile
sketch store the diameter, the radius (with either sign), the depth, the depth to the drill point's tip and the drill
point's slant length, several times each, some of them a few bits off the exact value. Every such copy in the hole's
records takes the new value; SOLIDWORKS's edit also re-solved the profile sketch, leaving rounding noise and moving
dimension display positions, which are left as they are. The KeyWords Hole Dia. and Hole Depth take the new values.
The caller checks the solid against FreeCAD's rebuilt Body (native_hole_size_save)."""
from dataclasses import dataclass
from math import isfinite
import re
from struct import pack_into, unpack_from

from . import native_pad_stretch as ps
from . import native_round_edit as rounds
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)

POINT, CIRCLE, PLANE, CYLINDER, CONE = 29, 31, 50, 51, 52
TOL = ps.TOL


@dataclass(frozen=True)
class Hole:
    cylinder: int           # surface indices
    cone: int
    top: int                # circle indices: where the hole starts, and the shoulder
    shoulder: int
    tip: int                # the cone's point (POINT index)
    axis: tuple             # unit, out of the hole
    centre: tuple           # the top circle's centre
    radius: float
    depth: float            # top to shoulder


def find_hole(solid, oid):
    faces = rounds._feature_faces(solid, oid)
    kinds = sorted(solid.k(solid.node(solid.get(f, "surface"))) for f in faces)
    require(kinds == [CYLINDER, CONE], "Only a simple drilled hole (one cylinder and a drill point) can change size")
    by = {solid.k(solid.node(solid.get(f, "surface"))): f for f in faces}
    cyl, cone = (solid.node(solid.get(by[k], "surface")) for k in (CYLINDER, CONE))
    circles, tips = [], []
    for fin, edge, curve, other, osurf in rounds._neighbours(solid, by[CYLINDER]):
        require(curve is not None and solid.k(curve) == CIRCLE, "An edge of the hole is not a circle")
        circles.append((curve, osurf))
    require(len(circles) == 2, "The hole's round face does not have two circular edges")
    shoulder = [c for c, s in circles if s is cone]
    top = [(c, s) for c, s in circles if s is not cone]
    require(len(shoulder) == 1 and len(top) == 1 and solid.k(top[0][1]) == PLANE,
            "The hole does not start from a flat face")
    for fin, edge, curve, other, osurf in rounds._neighbours(solid, by[CONE]):
        require(curve is None or solid.i(curve) == solid.i(shoulder[0]), "The drill point has other edges")
    for geometry, vertex in solid.incidences():
        if geometry == solid.i(cone):
            tips.append(solid.i(solid.node(solid.get(solid.nodes[vertex], "point"))))
    tips = [t for t in set(tips) if not any(geometry == solid.i(shoulder[0]) and
                                            solid.i(solid.node(solid.get(solid.nodes[v], "point"))) == t
                                            for geometry, v in solid.incidences())]
    require(len(tips) == 1, "The drill point has no single tip")
    top, shoulder = top[0][0], shoulder[0]
    axis = rounds._unit(solid.get(cyl, "axis"))
    c = solid.get(top, "centre")
    if ps._dot(ps._sub(c, solid.get(shoulder, "centre")), axis) < 0:
        axis = rounds._mul(axis, -1.)
    r = solid.get(cyl, "radius")
    depth = ps._dot(ps._sub(c, solid.get(shoulder, "centre")), axis)
    require(depth > TOL and abs(solid.get(top, "radius") - r) <= 1e-9 and abs(solid.get(shoulder, "radius") - r) <= 1e-9
            and abs(solid.get(cone, "radius") - r) <= 1e-9, "The hole is not a plain drilled hole")
    return Hole(solid.i(cyl), solid.i(cone), solid.i(top), solid.i(shoulder), tips[0], tuple(axis), tuple(c), r, depth)


def plan(solid, hole, diameter, depth):
    """{index: {field: value}} for the hole at `diameter` and `depth` (metres)."""
    require(isfinite(diameter) and isfinite(depth) and 1e-5 <= diameter <= 1. and 1e-5 <= depth <= 10.,
            "Unsupported hole size")
    r = diameter / 2.
    axis = list(hole.axis)
    move = rounds._mul(axis, hole.depth - depth)            # the shoulder's move along the axis (out is +)
    cone = solid.nodes[hole.cone]
    s, c = solid.get(cone, "sin_half_angle"), solid.get(cone, "cos_half_angle")
    old_tip = solid.get(solid.nodes[hole.tip], "pvec")
    shoulder = solid.get(solid.nodes[hole.shoulder], "centre")
    tip = rounds._add(rounds._add(shoulder, move), rounds._mul(axis, -r * c / s))
    require(abs(ps._dot(ps._sub(shoulder, old_tip), axis) - hole.radius * c / s) <= 1e-9,
            "The drill point is not where its cone puts it")
    return {
        hole.cylinder: {"radius": r},
        hole.cone: {"pvec": rounds._add(solid.get(cone, "pvec"), move), "radius": r},
        hole.top: {"radius": r},
        hole.shoulder: {"centre": rounds._add(shoulder, move), "radius": r},
        hole.tip: {"pvec": tip},
    }


def resized(raw, oid, diameter, depth, codec, xt):
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = rounds.Local(graph)
    pairs = ps.checked_pairs(before)
    hole = find_hole(before, oid)
    changes = plan(before, hole, diameter, depth)
    rounds.stays(before, changes)
    copy = codec["decode"](xt, raw)
    after = rounds.Local(copy)
    rounds.apply(after, changes)
    require(ps.consistent(after, pairs) <= TOL, "A point leaves a face or edge it was on")
    rounds.edges_hold(before, after, changes)
    data = copy.encode(xt)
    back = codec["decode"](xt, data)
    require(back.nodes == copy.nodes, "The resized solid failed typed readback")
    return data, after, changes, hole


@dataclass(frozen=True)
class Feature:
    name: str
    object_id: int
    start: int              # the hole's records in the history: [start, end)
    end: int


def find_feature(history, keywords, name):
    """The Hole Wizard feature's records: its own and its sketches' (DissectableChildren in the KeyWords)."""
    from .sldtree.archive import read_names
    require(re.fullmatch(r"Hole\d+", name or ""), "Not a Hole Wizard hole")
    found = re.findall(rb'<HoleWizard id="(\d+)" Name="' + re.escape(name.encode()) + rb'"[^>]*?DissectableChildren="([\d ,]*)"',
                       keywords or b"")
    require(len(found) == 1, "%s is not a Hole Wizard feature with sketches" % name)
    oid = int(found[0][0])
    children = {int(x) for x in re.findall(rb"\d+", found[0][1])}
    owners = sorted((r.offset, r.object_id) for r in read_names(history)
                    if r.object_id is not None and isinstance(r.value, str))
    mine = [off for off, i in owners if i == oid]
    require(len(mine) == 1, "The feature %s is not in the history once" % name)
    start = mine[0]
    kids = [off for off, i in owners if i in children]
    require(kids and all(off > start for off in kids), "The hole's sketches are not after it in the history")
    last = max(kids)
    between = [i for off, i in owners if start < off <= last and i not in children]
    require(len(between) <= 1, "Other features lie between the hole and its sketches")
    end = min([off for off, _ in owners if off > last] or [len(history)])
    # the hole's settings end its records: past their last pair of empty strings come stored defaults (one is 10 mm
    # in every capture, whatever the hole's depth), which SOLIDWORKS's edits leave alone
    tail = history.rfind(b"\xff\xfe\xff\x00\xff\xfe\xff\x00", last, end)
    require(tail > last, "The hole's records end in an unknown layout")
    return Feature(name, oid, start, tail)


def quantities(hole, cone_s, cone_c, diameter, depth):
    """{old value: new value} for everything the hole stores about its size."""
    r = diameter / 2.
    return {2 * hole.radius: diameter, hole.radius: r, hole.depth: depth,
            hole.depth + hole.radius * cone_c / cone_s: depth + r * cone_c / cone_s,
            hole.radius / cone_s: r / cone_s}


def write_history(history, feature, table):
    """Every double in the hole's records within 1e-14 of an old quantity (either sign) takes its new value."""
    out = bytearray(history)
    olds = sorted(table)
    require(all(b - a > 1e-9 for a, b in zip(olds, olds[1:])), "The hole's sizes coincide; their copies cannot be told "
            "apart")
    news = sorted(table.values())
    require(all(b - a > 1e-9 for a, b in zip(news, news[1:])), "The new sizes coincide")
    hits = {}
    for at in range(feature.start, feature.end - 7):
        v, = unpack_from("<d", history, at)
        if not isfinite(v) or not 1e-7 < abs(v) < 10.:
            continue
        for old in olds:
            if abs(abs(v) - old) <= 1e-14:
                hits[at] = (old, 1. if v > 0 else -1.)
    ats = sorted(hits)
    require(all(b - a >= 8 for a, b in zip(ats, ats[1:])), "The hole's stored sizes overlap")
    for old in olds[:3]:
        require(any(o == old for o, _ in hits.values()), "The hole's records do not store all its sizes")
    written = 0
    for at, (old, sign) in hits.items():
        if abs(table[old] - old) > 1e-12:       # a size that stays keeps its copies as they are, bits and all
            pack_into("<d", out, at, sign * table[old])
            written += 1
    return bytes(out), written


def write_keywords(keywords, diameter, depth, sketch_ids):
    out = keywords
    for sid in sketch_ids:
        m = re.search(rb'<Sketch id="%d" [^>]*>(.*?)</Sketch>' % sid, out, re.S)
        if not m:
            continue
        body = m.group(1)
        for name, value in ((b"Hole Dia.", diameter), (b"Hole Depth", depth)):
            body = re.sub(rb'(<Dimension Name="' + re.escape(name) + rb'">(?:&lt;MOD-DIAM&gt;)?)(-?[0-9.]+)',
                          lambda x: x.group(1) + _mm(value), body)
        out = out[:m.start(1)] + body + out[m.end(1):]
    return out


def _mm(value):
    from decimal import Decimal, ROUND_HALF_UP
    v = Decimal(repr(value * 1000.)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP).normalize()
    return format(v, "f").encode()


def rewrite(data, name, diameter, depth, *, accept=None, codecs=None):
    """The source part with Hole Wizard hole `name` at `diameter` x `depth` metres. Returns (bytes, details)."""
    from .sw2fc import xt
    from .part_save_version import format_from_streams
    from .native_history_levels import _tree
    if codecs is None:
        from .native_body_position import codecs as load
        codecs = load()
    archive_codec, graph_codec = codecs
    archive = archive_codec["parse_archive"](data)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    require(sum(key.endswith("-ResolvedFeatures") for key in streams) == 1 and rounds.PARTITION in streams,
            "Expected one configuration")
    version = format_from_streams(streams)
    keywords = streams.get(rounds.KEYWORDS, b"")
    feature = find_feature(streams[rounds.HISTORY], keywords, name)
    active, tail = ps.split_partition(streams[rounds.PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    before = rounds.Local(graph_codec["decode"](xt, active))
    hole = find_hole(before, feature.object_id)
    require(abs(diameter - 2 * hole.radius) > 1e-9 or abs(depth - hole.depth) > 1e-9, "Unsupported new hole size")
    cone = before.nodes[hole.cone]
    s, c = before.get(cone, "sin_half_angle"), before.get(cone, "cos_half_angle")
    raw, solid, changes, _ = resized(active, feature.object_id, diameter, depth, graph_codec, xt)
    if accept is not None:
        require(accept(solid), "The resized hole does not match the shape FreeCAD rebuilt")
    old_box = ps.model_box(streams)
    box = rounds.bounds(old_box, before, solid, {i: v for i, v in changes.items() if i == hole.tip})
    require(box == tuple(old_box), "At the new depth the hole would come out of the part")
    replacements = {}
    replacements[rounds.PARTITION] = ps.frame(raw)
    history, copies = write_history(streams[rounds.HISTORY], feature, quantities(hole, s, c, diameter, depth))
    replacements[rounds.HISTORY] = history
    if keywords:
        kids = re.findall(rb'<HoleWizard id="%d"[^>]*?DissectableChildren="([\d ,]*)"' % feature.object_id, keywords)
        replacements[rounds.KEYWORDS] = write_keywords(keywords, diameter, depth,
                                                       [int(x) for x in re.findall(rb"\d+", kids[0])] if kids else [])
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if rounds.DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    reads_back(_tree(data), _tree(result))
    details = {"feature": name, "old": (2 * hole.radius, hole.depth), "new": (diameter, depth), "copies": copies,
               "version": version}
    return result, details


def reads_back(old, new):
    """Refused unless the tree reader reads the written part's history as the source's (the hole's size is not among
    what it reads)."""
    require(old and old.get("features"), "The part's history cannot be read")
    require(new and (new.get("errors") or []) == (old.get("errors") or []), "The written history does not read back")
    a, b = old["features"], new["features"]
    require([f.get("name") for f in a] == [f.get("name") for f in b], "The written history lists other features")
    for f, g in zip(a, b):
        require(all(f.get(key) == g.get(key) for key in rounds.SIZES + ("thickness", "type", "kind")),
                "%s's size changed in the history" % f.get("name"))
