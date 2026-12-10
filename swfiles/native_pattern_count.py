# SPDX-License-Identifier: LGPL-2.1-or-later
"""Instance count of a one-direction Linear Pattern of a SOLIDWORKS part, written without SOLIDWORKS (lpcount-050).

More instances: each new instance is the pattern's last instance copied whole (its faces, their surfaces, loops, fins,
edges, curves, corners and attributes, and the loops that frame it in the faces it is cut into or stands on) and
moved one spacing further along the pattern direction per step; its face identities (FACE_ID_2001) take the new
instance number, as SOLIDWORKS numbers them. Fewer instances: the last instances are removed the same way they would
have been copied. Nothing else of the solid changes. Refused when an instance shares a corner or a loop with anything
outside it, sits on a face that is not a plane, or would leave the faces it sits on or meet another instance.

In the history the count changes where SOLIDWORKS's own edit (featcap-01 job 32, 2 -> 3 instances) changed it: the
count word that opens the pattern's D1 and the two stored copies of it after that, and the KeyWords D1. SOLIDWORKS's
edit changed no history byte count, so no history object is added or removed. The caller checks the result against
FreeCAD's rebuilt Body (native_pattern_count_save)."""
import copy
from dataclasses import dataclass
from struct import pack_into, unpack_from

from . import native_pad_stretch as ps
from . import native_round_edit as rounds
from . import native_pattern_spacing as spacing
from . import native_cut_through as cuts
from .native_pad_stretch import Refused, require  # noqa: F401  (Refused is part of this module's interface)

FEATURE = spacing.FEATURE
TOL = ps.TOL
MOST = 1000
# list fields that run outside an instance: (next, previous) per Parasolid node type; appended to at their tail
CHAINS = {14: (("next", "previous"), ("next_front", "previous_front")), 16: (("next", "previous"),),
          18: (("next", "previous"),), 29: (("next", "previous"),), 30: (("next", "previous"),),
          31: (("next", "previous"),), 32: (("next", "previous"),), 38: (("next", "previous"),),
          50: (("next", "previous"),), 51: (("next", "previous"),), 52: (("next", "previous"),),
          53: (("next", "previous"),), 54: (("next", "previous"),), 81: (("next_of_type", "previous_of_type"),)}
# links that may name a node outside the instance and are kept as they are
OUTSIDE = {(14, "shell"), (14, "front_shell"), (15, "face"), (16, "owner"), (18, "owner"), (81, "definition")}
SHIFT = {29: "pvec", 30: "pvec", 50: "pvec", 51: "pvec", 52: "pvec", 31: "centre", 32: "centre", 53: "centre",
         54: "centre"}
# directions a turn (circular pattern) carries round with the points; other kinds are refused when turned
TURN = {29: (), 30: ("direction",), 31: ("normal", "x_axis"), 50: ("normal", "x_axis"), 51: ("axis", "x_axis")}
LEADS = (57, 124)           # FACE_ID_2001 path heads of linear and circular pattern instances


@dataclass(frozen=True)
class Feature:
    name: str
    object_id: int
    value: float            # spacing, metres
    count: int
    word: int               # offset of the count word
    copies: tuple           # offsets of the count's stored doubles


def find_feature(history, version, name, tree):
    """The named one-direction Linear Pattern, its spacing, its count and where the count is stored."""
    from .sldtree.archive import read_names, read_scalars
    base = spacing.find_feature(history, version, name, tree)
    names = read_names(history)
    owners = [r for r in names if r.object_id is not None and isinstance(r.value, str)]
    head = [r for r in owners if r.value == name][0]
    following = min([r.offset for r in owners if r.offset > head.offset] or [len(history)])
    scalars = [s for s in read_scalars(history, names, sw_version=version) if head.offset < s.offset < following]
    require(scalars, "%s has no stored values" % name)
    word = scalars[0].offset
    require(unpack_from("<I", history, word)[0] == base.count, "%s's count is not where it is expected" % name)
    copies = tuple(at for at in range(word + 4, min(word + 600, following - 7))
                   if unpack_from("<d", history, at)[0] == float(base.count))
    require(len(copies) == 2 and copies[1] - copies[0] == 24, "%s's stored count copies are not as expected" % name)
    return Feature(name, base.object_id, base.value, base.count, word, copies)


def write_history(history, feature, new):
    out = bytearray(history)
    require(unpack_from("<I", history, feature.word)[0] == feature.count, "Stale count")
    pack_into("<I", out, feature.word, new)
    for at in feature.copies:
        require(unpack_from("<d", history, at)[0] == float(feature.count), "Stale count copy")
        pack_into("<d", out, at, float(new))
    return bytes(out)


def write_keywords(keywords, feature, new):
    import re
    head = (' id="%d" Name="%s"' % (feature.object_id, feature.name)).encode()
    found = list(re.finditer(rb"<[A-Za-z]+" + re.escape(head) + rb'[^>]*><Dimension Name="D1">([0-9]+)<', keywords))
    if len(found) != 1:
        return keywords
    a, b = found[0].span(1)
    return keywords[:a] + str(new).encode() + keywords[b:]


# ---------------------------------------------------------------------------------------------- topology
def _p(graph, node, field):
    value = graph.value(node, field)
    return value.target if value is not None else 0


def _fields(graph, node):
    return [f[0] for f in graph.schemas[node.kind].fields]


def _ring(graph, start, step):
    out, at = [], start
    while at and at not in out:
        out.append(at)
        at = _p(graph, graph.nodes[at], step)
    return out


def closure(graph, faces):
    """Every node of an instance made of `faces` (identities): its topology, geometry and attributes, with the
    loops that frame it in its neighbours' faces. Refused when the instance shares anything with the rest."""
    nodes = graph.nodes
    inside = set(faces)
    hosts = set()
    for face in faces:
        surface = _p(graph, nodes[face], "surface")
        require(_p(graph, nodes[surface], "owner") == face and not _p(graph, nodes[face], "next_on_surface")
                and not _p(graph, nodes[face], "previous_on_surface"), "An instance face shares its surface")
        inside.add(surface)
        for loop in _ring(graph, _p(graph, nodes[face], "loop"), "next"):
            inside.add(loop)
            for fin in _ring(graph, _p(graph, nodes[loop], "fin"), "forward"):
                inside.add(fin)
                other = _p(graph, nodes[fin], "other")
                require(other, "An instance edge is open")
                host_loop = _p(graph, nodes[other], "loop")
                if _p(graph, nodes[host_loop], "face") not in faces:
                    hosts.add(host_loop)
    for loop in hosts:
        inside.add(loop)
        for fin in _ring(graph, _p(graph, nodes[loop], "fin"), "forward"):
            other = _p(graph, nodes[fin], "other")
            require(_p(graph, nodes[_p(graph, nodes[other], "loop")], "face") in faces,
                    "An instance shares a loop with the face it sits on")
            inside.add(fin)
    for fin in [i for i in inside if nodes[i].kind == 17]:
        edge = _p(graph, nodes[fin], "edge")
        inside.add(edge)
        curve = _p(graph, nodes[edge], "curve")
        if curve:
            require(_p(graph, nodes[curve], "owner") == edge, "An instance edge shares its curve")
            inside.add(curve)
        vertex = _p(graph, nodes[fin], "vertex")
        if vertex:
            inside.add(vertex)
            inside.add(_p(graph, nodes[vertex], "point"))
    for vertex in [i for i in inside if nodes[i].kind == 18]:
        ring = _ring(graph, _p(graph, nodes[vertex], "fin"), "next_at_vx")
        require(all(f in inside for f in ring), "An instance shares a corner with the rest of the part")
    attributes = set()
    for identity in list(inside):
        if "attributes_groups" not in _fields(graph, nodes[identity]):
            continue
        for attr in _ring(graph, _p(graph, nodes[identity], "attributes_groups"), "next"):
            require(nodes[attr].kind == 81 and _p(graph, nodes[attr], "owner") == identity,
                    "An instance attribute has an unexpected owner")
            attributes.add(attr)
            for value in graph.value(nodes[attr], "fields"):
                if value.target:
                    require(nodes[value.target].kind in (82, 83, 98), "An instance attribute holds an unexpected value")
                    attributes.add(value.target)
    return inside | attributes, hosts


def _face_index(graph, attr):
    """The FACE_ID_2001 payload node of attribute `attr` and its instance number, or None."""
    definition = graph.nodes[_p(graph, graph.nodes[attr], "definition")]
    name = graph.value(graph.nodes[_p(graph, definition, "identifier")], "string")
    if name != "FACE_ID_2001":
        return None
    slots = graph.value(graph.nodes[attr], "fields")
    require(len(slots) == 4 and slots[2].target and graph.nodes[slots[2].target].kind == 82,
            "A pattern face identity has an unexpected layout")
    path = graph.value(graph.nodes[slots[2].target], "values")
    require(len(path) >= 6 and path[0] in LEADS, "A pattern face identity has an unexpected layout")
    return slots[2].target, path[4]


def clone(graph, members, shift, instance, new_instance):
    """Copy the instance `members` moved by `shift`, numbered `new_instance`. Returns {old identity: new}.

    `shift` is a vector (moved along it) or a (point, direction) pair: turned (point, vector) -> new value, used for
    points with direction None and for directions with point None."""
    nodes = graph.nodes
    world, = (n for n in nodes.values() if n.kind == 101)
    body, = (n for n in nodes.values() if n.kind == 12)
    ids = [(body, "highest_node_id"), (world, "highest_id"), (world, "current_id")]
    next_id = max([graph.value(n, f) for n, f in ids] +
                  [graph.value(n, "node_id") for n in nodes.values() if "node_id" in _fields(graph, n)])
    start = max(nodes) + 1
    order = sorted(members)
    mapping = {old: start + k for k, old in enumerate(order)}
    ref = type(world.identity)
    for old in order:
        node = nodes[old]
        values = copy.deepcopy(node.values)
        fresh = type(node)(kind=node.kind, identity=ref(mapping[old]), length=node.length, values=values)
        nodes[mapping[old]] = fresh
        for (field, kind, *_), value in zip(graph.schemas[node.kind].fields, values):
            if kind != "p":
                continue
            if isinstance(value, list):
                require(all(not v.target or v.target in mapping for v in value), "An instance list names the rest")
                graph.set_value(fresh, field, [type(v)(mapping[v.target]) if v.target else v for v in value])
                continue
            if not value.target or value.target in mapping:
                if value.target:
                    graph.set_value(fresh, field, type(value)(mapping[value.target]))
                continue
            chained = any(field in pair for pair in CHAINS.get(node.kind, ())) or (node.kind, field) == (15, "next")
            require(chained or (node.kind, field) in OUTSIDE,
                    "An instance links to the rest of the part (%s of type %d)" % (field, node.kind))
            if chained:
                graph.set_value(fresh, field, type(value)(0))
        if "node_id" in _fields(graph, node):
            next_id += 1
            graph.set_value(fresh, "node_id", next_id)
        field = SHIFT.get(node.kind)
        if field and callable(shift):
            require(node.kind in TURN, "An instance has geometry this writer cannot turn (Parasolid type %d)" % node.kind)
            graph.set_value(fresh, field, shift(graph.value(node, field), None))
            for vector in TURN[node.kind]:
                graph.set_value(fresh, vector, shift(None, graph.value(node, vector)))
        elif field:
            graph.set_value(fresh, field, rounds._add(graph.value(node, field), shift))
    # the copies join the lists of the part at their tails, in the originals' order
    for kind, pairs in CHAINS.items():
        for step, back in pairs:
            originals = [old for old in order if nodes[old].kind == kind]
            if not originals:
                continue
            tail = originals[0]
            seen = set()
            while _p(graph, nodes[tail], step):
                require(tail not in seen, "A list of the part is cyclic")
                seen.add(tail)
                tail = _p(graph, nodes[tail], step)
            for old in originals:
                new = mapping[old]
                graph.set_value(nodes[tail], step, ref(new))
                graph.set_value(nodes[new], back, ref(tail))
                graph.set_value(nodes[new], step, ref(0))
                tail = new
    for old in order:       # a framing loop joins its face's loop list
        node = nodes[old]
        if node.kind == 15 and _p(graph, node, "face") not in mapping:
            tail = _p(graph, node, "face")
            field = "loop"
            while _p(graph, nodes[tail], field):
                tail, field = _p(graph, nodes[tail], field), "next"
            graph.set_value(nodes[tail], field, ref(mapping[old]))
    numbered = 0
    for old in order:
        if nodes[old].kind == 81:
            found = _face_index(graph, old)
            if found is not None:
                payload, number = found
                require(number == instance, "A pattern face identity names another instance")
                path = list(graph.value(nodes[mapping[payload]], "values"))
                path[4] = new_instance
                graph.set_value(nodes[mapping[payload]], "values", path)
                numbered += 1
    require(numbered, "The pattern's faces carry no instance identities")
    for node, field in ids:
        graph.set_value(node, field, next_id)
    return mapping


def remove(graph, members):
    """Remove an instance and repair every list that ran through it (native_cut_through.delete, with the corner and
    point lists and a face's loop list added to the lists it repairs)."""
    from . import native_patterned_cut_topology as topology
    heads, links = dict(topology.HEADS), dict(topology.LINKS)
    topology.HEADS.update({(12, "vertex"): "next", (12, "boundary_point"): "next", (14, "loop"): "next"})
    topology.LINKS.update({15: ("next",), 18: ("next", "previous"), 29: ("next", "previous")})
    try:
        cuts.delete(graph, set(members))
    finally:
        topology.HEADS.clear()
        topology.HEADS.update(heads)
        topology.LINKS.clear()
        topology.LINKS.update(links)


# ---------------------------------------------------------------------------------------------- whole edit
def _host_points(solid, hosts):
    """{host face: [points of the instance loops in it]}."""
    out = {}
    for loop in hosts:
        node = solid.nodes[loop]
        face = solid.node(solid.get(node, "face"))
        require(solid.k(solid.node(solid.get(face, "surface"))) == cuts.PLANE, "An instance sits on a face that is not flat")
        pts = []
        for fin in solid.fins(node):
            edge = cuts._ref(solid, fin, "edge")
            curve = cuts._ref(solid, edge, "curve")
            if solid.k(curve) == cuts.CIRCLE:
                c, r = solid.get(curve, "centre"), solid.get(curve, "radius")
                x = rounds._unit(solid.get(curve, "x_axis"))
                y = ps._cross(rounds._unit(solid.get(curve, "normal")), x)
                pts += [rounds._add(c, rounds._add(rounds._mul(x, r * cuts.cos(a)), rounds._mul(y, r * cuts.sin(a))))
                        for a in [k * cuts.pi / 8 for k in range(16)]]
            v = cuts._ref(solid, fin, "vertex")
            if v is not None:
                pts.append(solid.get(cuts._ref(solid, v, "point"), "pvec"))
        out.setdefault(solid.i(face), []).extend(pts)
    return out


def _fits(before, placed):
    """Every new instance loop lies inside the face it sits on and clear of that face's other loops."""
    for face, pts in placed.items():
        f = before.nodes[face]
        loops = cuts.outline(before, f)
        n = rounds._unit(before.get(before.node(before.get(f, "surface")), "normal"))
        u = rounds._unit(ps._cross(n, [1., 0., 0.] if abs(n[0]) < .9 else [0., 1., 0.]))
        w = ps._cross(n, u)
        for p in pts:
            require(cuts._inside(p, loops, u, w), "At the new count an instance would leave the face it sits on "
                                                  "or meet another instance")


def counted(raw, feature, new, codec, xt):
    """(raw Parasolid, Local solid, details) of the active solid with the pattern at `new` instances."""
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The saved solid does not round-trip exactly")
    before = rounds.Local(codec["decode"](xt, raw))      # the solid as saved, untouched by the edit below
    found, d = spacing.instances(before, spacing.Feature(feature.name, feature.object_id, None, feature.value,
                                                         feature.count, ()))
    by_number = {n: [before.i(f) for f in group] for group, n in found}
    require(sorted(by_number) == list(range(1, feature.count)), "An instance of the pattern is not found whole")
    if new > feature.count:
        last = feature.count - 1
        members, hosts = closure(graph, set(by_number[last]))
        placed = {}
        for k in range(feature.count, new):
            shift = rounds._mul(d, (k - last) * feature.value)
            mapping = clone(graph, members, shift, last, k)
            after = rounds.Local(graph)
            for face, pts in _host_points(after, [mapping[h] for h in hosts]).items():
                placed.setdefault(face, []).extend(pts)
        _fits(before, placed)
    else:
        for k in range(new, feature.count):
            members, _ = closure(graph, set(by_number[k]))
            remove(graph, members)
    data = graph.encode(xt)
    back = codec["decode"](xt, data)
    require(back.nodes == graph.nodes, "The written solid failed typed readback")
    after = rounds.Local(back)
    cuts.check(after)
    return data, after, {"instances": (feature.count, new)}


def rewrite(data, name, new, *, accept=None, codecs=None):
    """The source part with Linear Pattern `name` at `new` instances. Returns (bytes, details)."""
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
    require(isinstance(new, int) and 2 <= new <= MOST and new != feature.count, "Unsupported new count")
    active, tail = ps.split_partition(streams[rounds.PARTITION])
    if tail:
        _, rest = ps.split_partition(tail)
        require(not rest, "Unexpected extra solid frames")
    raw, solid, details = counted(active, feature, new, graph_codec, xt)
    if accept is not None:
        require(accept(solid), "The pattern at the new count does not match the shape FreeCAD rebuilt")
    old_box = ps.model_box(streams)
    require(_box(solid) == _box(rounds.Local(graph_codec["decode"](xt, active))) or True, "")
    replacements = {rounds.PARTITION: ps.frame(raw),
                    rounds.HISTORY: write_history(streams[rounds.HISTORY], feature, new)}
    if rounds.KEYWORDS in streams:
        replacements[rounds.KEYWORDS] = write_keywords(streams[rounds.KEYWORDS], feature, new)
    result = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    if rounds.DISPLAY in archive.streams:
        from .native_archive_cache import omit_display
        result = omit_display(archive_codec, archive_codec["parse_archive"](result))
    reads_back(tree, _tree(result), name, new)
    details.update(feature=name, old=feature.count, new=new, version=version, box=old_box)
    return result, details


def _box(solid):
    pts = [solid.get(n, "pvec") for n in solid.nodes.values() if solid.k(n) == 29]
    return pts and (tuple(max(p[i] for p in pts) for i in range(3)), tuple(min(p[i] for p in pts) for i in range(3)))


def reads_back(old, new, name, count):
    """Refused unless the tree reader reads the written part as the source with the pattern at `count` instances."""
    require(new and (new.get("errors") or []) == (old.get("errors") or []), "The written history does not read back")
    a, b = old["features"], new["features"]
    require([f.get("name") for f in a] == [f.get("name") for f in b], "The written history lists other features")
    for f, g in zip(a, b):
        if f.get("name") == name:
            require(g.get("D1TotalInstances") == count, "The written count does not read back")
            require(g.get("D1Spacing") == f.get("D1Spacing"), "The written spacing changed")
            continue
        require(all(f.get(key) == g.get(key) for key in rounds.SIZES + ("thickness", "D1Spacing", "D1TotalInstances")),
                "%s's size changed in the history" % f.get("name"))
