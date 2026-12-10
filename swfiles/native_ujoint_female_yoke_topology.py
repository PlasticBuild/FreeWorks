# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild the trims where the female yoke slot passes the ear crests."""

from collections import Counter

from .native_full_revolve_topology import reference, value, walk
from .native_partial_revolve_geometry import _frame
from .native_patterned_cut_radius_geometry import reader, require, xt
from .native_patterned_cut_topology import HEADS, LINKS, assign
from .native_ujoint_female_yoke_geometry import (
    DEPTH_FIELDS, OUTER_RADIUS, SLOT_HALF_WIDTH, _corner, _near, _read_partition, _write_partition,
)


CREST = 0.02921
INITIAL_COUNTS = {14: 20, 15: 30, 16: 49, 17: 98, 18: 28, 29: 28}
UPDATED_COUNTS = {14: 18, 15: 28, 16: 43, 17: 86, 18: 24, 29: 24}


def _edge_fins(graph, index):
    first = reference(graph, index, "fin")
    second = reference(graph, first, "other")
    require(first != second and reference(graph, second, "other") == first
            and all(reference(graph, trim, "edge") == index for trim in (first, second)),
            "An original crest edge lacks its two incident trims")
    return first, second


def _merge_trim(graph, bridge, kept, discarded):
    before, after = (reference(graph, bridge, field) for field in ("backward", "forward"))
    loop = reference(graph, bridge, "loop")
    require({reference(graph, trim, "edge") for trim in (before, after)} == {kept, discarded}
            and all(reference(graph, trim, "loop") == loop for trim in (before, after)),
            "The crest must separate the two measured circular trims")
    survivor = before if reference(graph, before, "edge") == kept else after
    previous, following = reference(graph, before, "backward"), reference(graph, after, "forward")
    assign(graph, graph.nodes[previous], "forward", survivor)
    assign(graph, graph.nodes[following], "backward", survivor)
    assign(graph, graph.nodes[survivor], "backward", previous)
    assign(graph, graph.nodes[survivor], "forward", following)
    if reference(graph, loop, "fin") in (before, bridge, after):
        assign(graph, graph.nodes[loop], "fin", survivor)

    if survivor != after:
        vertex = reference(graph, after, "vertex")
        incident = list(walk(graph, reference(graph, vertex, "fin"), "next_at_vx"))
        require(after in incident and survivor not in incident, "A retained slot wall has unexpected incidence")
        incident[incident.index(after)] = survivor
        assign(graph, graph.nodes[survivor], "vertex", vertex)
        assign(graph, graph.nodes[vertex], "fin", incident[0])
        for first, second in zip(incident, (*incident[1:], 0), strict=True):
            assign(graph, graph.nodes[first], "next_at_vx", second)
    return loop, survivor


def _slivers(graph, depth):
    matches = {}
    for face, node in graph.nodes.items():
        if node.kind != 14:
            continue
        surface = reference(graph, face, "surface")
        if graph.nodes[surface].kind != 51 or not _near(value(graph, surface, "radius"), 0.009525):
            continue
        x, y, _ = value(graph, surface, "pvec")
        if not (_near(abs(x), OUTER_RADIUS) and _near(y, 0.019685)):
            continue
        loops = tuple(walk(graph, reference(graph, face, "loop"), "next"))
        if len(loops) != 1:
            continue
        fins = tuple(walk(graph, reference(graph, loops[0], "fin"), "forward"))
        if len(fins) != 2:
            continue
        edges = {}
        for fin in fins:
            edge = reference(graph, fin, "edge")
            edges[graph.nodes[reference(graph, edge, "curve")].kind] = edge
        if edges.keys() != {30, 38}:
            continue
        line, crest = edges[30], edges[38]
        if not _near(value(graph, reference(graph, line, "curve"), "pvec")[1], depth):
            continue
        sign = x > 0
        require(sign not in matches, "The original ear crest trims are ambiguous")
        opposite = next(fin for fin in _edge_fins(graph, line) if fin not in fins)
        kept = reference(graph, reference(graph, opposite, "backward"), "edge")
        discarded = reference(graph, reference(graph, opposite, "forward"), "edge")
        matches[sign] = face, kept, discarded, crest, line
    require(matches.keys() == {False, True}, "The original slot has lost one of its two ear crests")
    return matches.values()


def _remove_sliver(graph, shape, depth):
    face, kept, discarded, crest, line = shape
    loop, = walk(graph, reference(graph, face, "loop"), "next")
    require(reference(graph, kept, "curve") == reference(graph, discarded, "curve")
            and graph.nodes[reference(graph, kept, "curve")].kind == 31,
            "The two side arcs must share the original slot-floor circle")
    fins = {edge: _edge_fins(graph, edge) for edge in (discarded, crest, line)}
    inner = set(walk(graph, reference(graph, loop, "fin"), "forward"))
    require({reference(graph, fin, "edge") for fin in inner} == {crest, line} and len(inner) == 2,
            "The removed ear crest must have exactly two trims")
    vertices = {reference(graph, fin, "vertex") for fin in inner}
    points = {reference(graph, vertex, "point") for vertex in vertices}
    expected_x, expected_z = _corner(depth)
    require(len(points) == 2 and all(
        _near(abs(x), expected_x) and _near(y, depth) and _near(abs(z), expected_z)
        for x, y, z in (value(graph, point, "pvec") for point in points)
    ),
            "The removed trim vertices must belong to the original ear crest")
    touched = [_merge_trim(graph, next(fin for fin in fins[edge] if fin not in inner), kept, discarded)
               for edge in (crest, line)]
    require(len({item[0] for item in touched}) == 2
            and {item[1] for item in touched} == set(_edge_fins(graph, kept)),
            "The merged floor and outer-cylinder trims do not share the original edge")
    line_curve = reference(graph, line, "curve")
    require(graph.nodes[line_curve].kind == 30 and reference(graph, line_curve, "owner") == line,
            "The retired straight trim does not own its curve")
    return {face, loop, discarded, crest, line, line_curve, *vertices, *points,
            *(fin for pair in fins.values() for fin in pair)}


def _prune(graph, removed):
    for index, node in graph.nodes.items():
        if node.kind == 81 and reference(graph, index, "owner") in removed:
            removed.add(index)
            for item in value(graph, index, "fields"):
                if item.target:
                    require(graph.nodes[item.target].kind in (82, 83), "A retired attribute has an unmeasured payload")
                    removed.add(item.target)

    heads = {**HEADS, (12, "vertex"): "next", (12, "point"): "next"}
    links = {**LINKS, 14: (*LINKS[14], "next_on_surface", "previous_on_surface"),
             16: (*LINKS[16], "next_on_curve", "previous_on_curve"),
             18: ("next", "previous"), 29: ("next", "previous"), 30: ("next", "previous")}
    for index, node in graph.nodes.items():
        if index in removed:
            continue
        for (field, code, *_), item in zip(graph.schemas[node.kind].fields, node.values, strict=True):
            if code != "p" or item is None:
                continue
            if isinstance(item, list):
                require(not any(ref.target in removed for ref in item), f"Retired crest occurs in the {field} table")
                continue
            target = item.target
            if target not in removed:
                continue
            step = heads.get((node.kind, field), field if field in links.get(node.kind, ()) else None)
            require(step is not None, f"Unmeasured link to the retired crest from node type {node.kind}.{field}")
            visited = set()
            while target in removed:
                require(target not in visited, f"Retired crest cycle in {field}")
                visited.add(target)
                target = reference(graph, target, step)
            assign(graph, node, field, target)
    for index in removed:
        del graph.nodes[index]


def _counts(graph):
    return Counter(node.kind for node in graph.nodes.values() if node.kind in INITIAL_COUNTS)


def cross_crest(payload, before, after):
    """Merge circular trims and remove the two ear slivers from the source active solid."""
    require(before < CREST < after <= 0.0305, "Expected a measured depth edit across the ear crests")
    _, split, graph, _ = _read_partition(payload)
    require(_counts(graph) == INITIAL_COUNTS, "Unexpected source topology for the female-yoke crests")
    removed = set().union(*(_remove_sliver(graph, shape, before) for shape in _slivers(graph, before)))
    _prune(graph, removed)
    for (index, field), changed in _upper_depth_edits(graph, before, after).items():
        graph.set_value(graph.nodes[index], field, changed)
    require(_counts(graph) == UPDATED_COUNTS, "The two merged crests have unexpected incidence counts")
    raw = graph.encode(xt)
    require(reader()["decode"](xt, raw).encode(xt) == raw, "The merged crest partition did not pass readback")
    return _frame(raw) + payload[split:]


def _upper_depth_edits(graph, before, after):
    edits = {}
    actual = Counter()
    for index, node in graph.nodes.items():
        field = DEPTH_FIELDS.get(node.kind)
        if field is None:
            continue
        x, y, z = value(graph, index, field)
        if not _near(y, before):
            continue
        require(node.kind != 29 or _near(abs(z), SLOT_HALF_WIDTH), "An original upper slot corner changed")
        edits[index, field] = [x, y + after - before, z]
        actual[node.kind] += 1
    require(actual == {29: 4, 30: 2, 31: 2, 50: 2}, "The active upper-slot supports differ from the measured geometry")
    return edits


def resize_above_crest(payload, before, after):
    """Move the four retained side corners and their six source support records."""
    require(before > CREST and after > CREST, "The edit would recreate the two crests")
    raw, split, graph, _ = _read_partition(payload, face_count=18)
    require(_counts(graph) == UPDATED_COUNTS, "Unexpected source topology above the female-yoke crests")
    edits = _upper_depth_edits(graph, before, after)
    return _write_partition(payload, raw, split, graph, edits)
