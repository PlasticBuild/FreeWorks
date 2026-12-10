# SPDX-License-Identifier: LGPL-2.1-or-later
"""Instance count and angle of a SOLIDWORKS Circular Pattern, written without SOLIDWORKS (cpattern-050).

Each instance of a circular pattern is its seed turned k steps about the pattern axis. The axis and the step are found
from the solid itself: the pattern's round faces are the seed's (the pattern's first parent) turned about one axis,
parallel to their own, by whole steps, the step being the stored angle (SOLIDWORKS's instance spacing; a pattern with
equal spacing, whose stored angle is the total, is refused). With two instances the axis is only known when one of
the part's own round faces lies on it.

Count: as native_pattern_count, the last instance is copied whole and turned one step further per new instance (its
face identities take the new instance number), or the last instances are removed. Angle: instance k turns a further
k x (new - old) about the axis; nothing else of the solid changes. Refused when an instance would leave the face it is
cut into or meet another instance.

History, as SOLIDWORKS's own edits (featcap-05 job 33, 4 -> 3 instances, then 90 -> 60 deg): the count word and its
two copies (the same layout as a Linear Pattern's), or the angle (D2) and its stored copy; KeyWords D1 or D2. Neither
edit changed the history's length. The dimension's display (its arc and text position) is left as it was. The caller
checks the result against FreeCAD's rebuilt Body (native_cpattern_save)."""
from dataclasses import dataclass
from math import cos, isfinite, pi, sin, tan
import re
from struct import pack_into, unpack_from

from . import native_pad_stretch as ps
from . import native_round_edit as rounds
from . import native_pattern_count as counts
from . import native_pattern_spacing as spacing
from . import native_cut_through as cuts
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)

FEATURE = re.compile(r"CirPattern\d+$")
DEGREE = pi / 180.
CYLINDER, CONE = 51, 52
TOL = ps.TOL


@dataclass(frozen=True)
class Feature:
    name: str
    object_id: int
    seed_id: int
    count: int
    angle: float            # radians, the step between instances
    word: int               # offset of the count word
    count_copies: tuple
    angle_copies: tuple


def _row(tree, name):
    rows = [f for f in (tree or {}).get("features") or [] if f.get("name") == name]
    require(len(rows) == 1, "The tree reader does not list %s once" % name)
    return rows[0]


def _dimension(row, prefix):
    for d in row.get("dimensions") or []:
        if d.get("name", "").startswith(prefix + "@"):
            return d.get("system_value")
    return None


def find_feature(history, version, name, tree):
    """The named Circular Pattern, its seed, count, angle and where they are stored."""
    from .sldtree.archive import read_names, read_scalars
    require(FEATURE.match(name or ""), "Not a Circular Pattern")
    row = _row(tree, name)
    require(row.get("type") == "CirPattern", "Not a Circular Pattern")
    count, angle = row.get("TotalInstances"), _dimension(row, "D2")
    require(isinstance(count, int) and count >= 2 and angle and isfinite(angle), "The pattern's count or angle is not read")
    parents = row.get("parents") or []
    require(parents, "The pattern's seed is not read")
    names = read_names(history)
    owners = sorted([r for r in names if r.object_id is not None and isinstance(r.value, str)], key=lambda r: r.offset)
    heads = [r for r in owners if r.value == name]
    seeds = [r for r in owners if r.value == parents[0]]
    require(len(heads) == 1 and len(seeds) == 1, "The pattern or its seed is not in the history once")
    head = heads[0]
    following = min([r.offset for r in owners if r.offset > head.offset] or [len(history)])
    scalars = [s for s in read_scalars(history, names, sw_version=version) if head.offset < s.offset < following]
    require(len(scalars) >= 2, "%s has no stored values" % name)
    word = scalars[0].offset
    require(unpack_from("<I", history, word)[0] == count, "%s's count is not where it is expected" % name)
    count_copies = tuple(at for at in range(word + 4, min(word + 600, following - 7))
                         if unpack_from("<d", history, at)[0] == float(count))
    require(len(count_copies) == 2 and count_copies[1] - count_copies[0] == 24,
            "%s's stored count copies are not as expected" % name)
    require(abs(scalars[1].value - angle) <= 1e-12, "%s's angle is not where it is expected" % name)
    angle = scalars[1].value
    angle_copies = tuple(at for at in range(scalars[1].offset, following - 7)
                         if unpack_from("<d", history, at)[0] == angle)
    require(angle_copies and angle_copies[0] == scalars[1].offset and len(angle_copies) <= 3,
            "%s's stored angle copies are not as expected" % name)
    return Feature(name, head.object_id, seeds[0].object_id, count, angle, word, count_copies, angle_copies)


# ---------------------------------------------------------------------------------------------- geometry
def turn(point, axis, angle, p=None, v=None):
    """p turned about the line (point, axis) by angle, or direction v turned by it."""
    a = rounds._unit(axis)
    c, s = cos(angle), sin(angle)

    def rot(x):
        return [x[i] * c + ps._cross(a, x)[i] * s + a[i] * ps._dot(a, x) * (1 - c) for i in range(3)]
    if v is not None:
        return rot(v)
    return rounds._add(point, rot(ps._sub(p, point)))


def _round_faces(solid, faces):
    pairs = [(f, solid.node(solid.get(f, "surface"))) for f in faces]
    return [(f, s) for f, s in pairs if solid.k(s) in (CYLINDER, CONE)]


def _flat(v, a):
    return ps._sub(v, rounds._mul(a, ps._dot(v, a)))


def instances(solid, feature):
    """([(group of faces, instance number)], axis point, unit axis), found from the solid alone."""
    faces = rounds._feature_faces(solid, feature.object_id)
    require(faces, "The pattern has no faces in the solid")
    seed = [s for f, s in _round_faces(solid, rounds._feature_faces(solid, feature.seed_id))]
    require(seed, "The pattern's seed has no round face to place it by")
    s0 = seed[0]
    a = rounds._unit(solid.get(s0, "axis"))
    p0 = solid.get(s0, "pvec")
    groups = spacing._groups(solid, faces)
    found = []
    for group in groups:
        mates = [s for f, s in _round_faces(solid, group) if solid.k(s) == solid.k(s0) and
                 abs(solid.get(s, "radius") - solid.get(s0, "radius")) <= TOL and
                 ps._norm(ps._cross(rounds._unit(solid.get(s, "axis")), a)) <= 1e-9]
        require(mates, "An instance of the pattern has no round face to place it by")
        found.append((group, mates))
    # candidate axes: for each instance number k and turning sense, the centre that turns the seed onto it
    candidates = []
    for group, mates in found[:1]:
        for m in mates:
            chord = _flat(ps._sub(solid.get(m, "pvec"), p0), a)
            half = ps._norm(chord) / 2.
            if half <= TOL:
                continue
            for k in range(1, feature.count):
                theta = k * feature.angle
                if abs(sin(theta / 2.)) < 1e-9:
                    continue
                for sense in (1., -1.):
                    h = half / tan(theta / 2.)
                    side = rounds._unit(ps._cross(rounds._mul(a, sense), chord))
                    centre = rounds._add(rounds._add(p0, rounds._mul(chord, .5)), rounds._mul(side, h))
                    candidates.append((centre, rounds._mul(a, sense)))
    good = []
    for centre, axis in candidates:
        numbers = []
        for group, mates in found:
            ks = [k for k in range(1, feature.count) for m in mates
                  if ps._norm(_flat(ps._sub(turn(centre, axis, k * feature.angle, p=p0), solid.get(m, "pvec")), a)) <= 1e-7]
            numbers.append(sorted(set(ks)))
        if all(len(n) == 1 for n in numbers) and sorted(n[0] for n in numbers) == list(range(1, feature.count)):
            if not any(ps._norm(ps._sub(centre, c)) <= 1e-7 and ps._dot(axis, x) > 0 for c, x, _ in good):
                good.append((centre, axis, [n[0] for n in numbers]))
    if len(good) > 1:       # the turning sense: SOLIDWORKS's own instance numbers in the faces' identities
        marks = [_marked(solid, group) for group, _ in found]
        if all(m is not None for m in marks):
            good = [g for g in good if g[2] == marks]
    if len(good) > 1:       # two instances: the axis must be one of the part's own round faces' axes
        on = []
        for centre, axis, numbers in good:
            for n in solid.nodes.values():
                if solid.k(n) in (CYLINDER, CONE) and ps._norm(ps._cross(rounds._unit(solid.get(n, "axis")), a)) <= 1e-9 \
                        and ps._norm(_flat(ps._sub(solid.get(n, "pvec"), centre), a)) <= 1e-7:
                    on.append((centre, axis, numbers))
                    break
        good = on
    require(len(good) == 1, "The pattern's axis and step are not found from the solid (equal spacing, or two "
                            "instances off any round face's axis)")
    centre, axis, numbers = good[0]
    return [(group, k) for (group, _), k in zip(found, numbers)], centre, axis


def _marked(solid, group):
    """The instance number the group's faces carry in their FACE_ID_2001 identities (one number), or None."""
    numbers = set()
    for f in group:
        pointer = solid.get(f, "attributes_groups")
        graph = solid.graph
        for attr in counts._ring(graph, getattr(pointer, "target", 0), "next"):
            found = counts._face_index(graph, attr)
            if found is not None:
                numbers.add(found[1])
    return numbers.pop() if len(numbers) == 1 else None


def _turner(centre, axis, angle):
    def move(p, v):
        return turn(centre, axis, angle, p=p, v=v)
    return move


def _fits(before, placed, own):
    """Every placed point lies in the face it sits on, clear of that face's other loops (`own` loops excluded)."""
    for face, pts in placed.items():
        f = before.nodes[face]
        loops = [pts_ for loop, pts_ in zip(before.face_loops(f), cuts.outline(before, f))
                 if before.i(loop) not in own]
        n = rounds._unit(before.get(before.node(before.get(f, "surface")), "normal"))
        u = rounds._unit(ps._cross(n, [1., 0., 0.] if abs(n[0]) < .9 else [0., 1., 0.]))
        w = ps._cross(n, u)
        for p in pts:
            require(cuts._inside(p, loops, u, w), "An instance would leave the face it sits on or meet another instance")


def edited(raw, feature, count, angle, codec, xt):
    """(raw Parasolid, Local solid, details) with the pattern at `count` instances `angle` apart."""
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = rounds.Local(codec["decode"](xt, raw))
    found, centre, axis = instances(before, feature)
    by_number = {k: [before.i(f) for f in group] for group, k in found}
    placed, own = {}, set()
    if angle != feature.angle:
        for k, faces in by_number.items():
            members, hosts = counts.closure(graph, set(faces))
            own |= set(hosts)
            move = _turner(centre, axis, k * (angle - feature.angle))
            for identity in members:
                node = graph.nodes[identity]
                field = counts.SHIFT.get(node.kind)
                if field:
                    require(node.kind in counts.TURN, "An instance has geometry this writer cannot turn")
                    graph.set_value(node, field, move(graph.value(node, field), None))
                    for vector in counts.TURN[node.kind]:
                        graph.set_value(node, vector, move(None, graph.value(node, vector)))
            after = rounds.Local(graph)
            for face, pts in counts._host_points(after, hosts).items():
                placed.setdefault(face, []).extend(pts)
    if count > feature.count:
        last = feature.count - 1
        members, hosts = counts.closure(graph, set(by_number[last]))
        for k in range(feature.count, count):
            mapping = counts.clone(graph, members, _turner(centre, axis, (k - last) * angle), last, k)
            after = rounds.Local(graph)
            for face, pts in counts._host_points(after, [mapping[h] for h in hosts]).items():
                placed.setdefault(face, []).extend(pts)
    elif count < feature.count:
        for k in range(count, feature.count):
            members, hosts = counts.closure(graph, set(by_number[k]))
            counts.remove(graph, members)
    _fits(before, placed, own)
    data = graph.encode(xt)
    back = codec["decode"](xt, data)
    require(back.nodes == graph.nodes, "The written solid failed typed readback")
    after = rounds.Local(back)
    cuts.check(after)
    return data, after, {"axis": (centre, axis)}


# ---------------------------------------------------------------------------------------------- history
def write_history(history, feature, count, angle):
    out = bytearray(history)
    if count != feature.count:
        require(unpack_from("<I", history, feature.word)[0] == feature.count, "Stale count")
        pack_into("<I", out, feature.word, count)
        for at in feature.count_copies:
            require(unpack_from("<d", history, at)[0] == float(feature.count), "Stale count copy")
            pack_into("<d", out, at, float(count))
    if angle != feature.angle:
        for at in feature.angle_copies:
            require(unpack_from("<d", history, at)[0] == feature.angle, "Stale angle copy")
            pack_into("<d", out, at, angle)
    return bytes(out)


def write_keywords(keywords, feature, count, angle):
    head = (' id="%d" Name="%s"' % (feature.object_id, feature.name)).encode()
    out = keywords
    if count != feature.count:
        found = list(re.finditer(rb"<[A-Za-z]+" + re.escape(head) + rb'[^>]*><Dimension Name="D1">([0-9]+)<', out))
        if len(found) == 1:
            a, b = found[0].span(1)
            out = out[:a] + str(count).encode() + out[b:]
    if angle != feature.angle:
        from decimal import Decimal, ROUND_HALF_UP
        found = list(re.finditer(rb"<[A-Za-z]+" + re.escape(head) + rb'[^>]*>(?:<Dimension Name="D[0-9]+">[^<]*'
                                 rb'</Dimension>)*?<Dimension Name="D2">(-?[0-9.]+)', out))
        if len(found) == 1:
            text = found[0][1].decode()
            places = len(text.partition(".")[2])
            value = Decimal(repr(angle / DEGREE)).quantize(Decimal(1).scaleb(-max(places, 2)),
                                                            rounding=ROUND_HALF_UP).normalize()
            a, b = found[0].span(1)
            out = out[:a] + format(value, "f").encode() + out[b:]
    return out


def rewrite(data, name, count=None, angle=None, *, accept=None, codecs=None):
    """The source part with Circular Pattern `name` at `count` instances and `angle` radians apart (None: as it is).
    Returns (bytes, details)."""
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
    tree = _tree(data)
    feature = find_feature(streams[rounds.HISTORY], version, name, tree)
    count = feature.count if count is None else count
    angle = feature.angle if angle is None else angle
    require(isinstance(count, int) and 2 <= count <= counts.MOST, "Unsupported new count")
    require(isfinite(angle) and 1e-6 <= angle <= 2 * pi and abs(angle * (count - 1)) < 2 * pi - 1e-9,
            "The instances would go round past the seed")
    require(count != feature.count or abs(angle - feature.angle) > 1e-12, "Nothing to change")
    active, tail = ps.split_partition(streams[rounds.PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    raw, solid, details = edited(active, feature, count, angle, graph_codec, xt)
    if accept is not None:
        require(accept(solid), "The pattern does not match the shape FreeCAD rebuilt")
    replacements = {rounds.PARTITION: ps.frame(raw),
                    rounds.HISTORY: write_history(streams[rounds.HISTORY], feature, count, angle)}
    if rounds.KEYWORDS in streams:
        replacements[rounds.KEYWORDS] = write_keywords(streams[rounds.KEYWORDS], feature, count, angle)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if rounds.DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    reads_back(tree, _tree(result), name, count, angle)
    details.update(feature=name, old=(feature.count, feature.angle), new=(count, angle), version=version)
    return result, details


def reads_back(old, new, name, count, angle):
    """Refused unless the tree reader reads the written part as the source with the pattern's new count and angle."""
    require(new and (new.get("errors") or []) == (old.get("errors") or []), "The written history does not read back")
    a, b = old["features"], new["features"]
    require([f.get("name") for f in a] == [f.get("name") for f in b], "The written history lists other features")
    for f, g in zip(a, b):
        if f.get("name") == name:
            require(g.get("TotalInstances") == count, "The written count does not read back")
            got = _dimension(g, "D2")
            require(got is not None and abs(got - angle) <= 1e-12, "The written angle does not read back")
            continue
        require(all(f.get(key) == g.get(key) for key in rounds.SIZES + ("thickness", "TotalInstances",
                                                                         "D1TotalInstances", "D1Spacing")),
                "%s's size changed in the history" % f.get("name"))
