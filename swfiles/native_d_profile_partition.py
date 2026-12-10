# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep the faces, finite edges and vertices of a blind D-profile Pad tied to its geometry."""

from collections import Counter
from math import asin, dist, isclose, isfinite, sqrt, tau
from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_corner_pocket_journal import Journal, _NEW
from .native_full_revolve_topology import attributes, reference
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def ordinates(radius, chord, depth=0.008):
    require(
        all(isfinite(v) and v > 0 for v in (radius, chord, depth)) and chord <= 2 * radius,
        "A D-profile chord must fit within its driving circle",
    )
    start = -0.010
    end = start + chord
    cy = (start + end) / 2
    cx = -sqrt(max(0, (radius - chord / 2) * (radius + chord / 2)))
    c0 = [cx, cy, 0.0]
    c1 = [cx, cy, depth]
    lo = [0.0, start, 0.0]
    lo1 = [0.0, start, depth]
    hi = [0.0, end, 0.0]
    hi1 = [0.0, end, depth]
    return {
        (51, 54): {"pvec": c1, "axis": [0, 0, -1], "x_axis": [-1, 0, 0], "radius": radius},
        (31, 44): {"centre": c0, "normal": [0, 0, 1], "x_axis": [1, 0, 0], "radius": radius},
        (31, 7): {"centre": c1, "normal": [0, 0, 1], "x_axis": [1, 0, 0], "radius": radius},
        (50, 3): {"pvec": c1, "normal": [0, 0, 1], "x_axis": [1, 0, 0]},
        (50, 42): {"pvec": c0, "normal": [0, 0, 1], "x_axis": [1, 0, 0]},
        (50, 53): {"pvec": lo1, "normal": [1, 0, 0], "x_axis": [0, 0, -1]},
        (29, 45): {"pvec": lo},
        (29, 18): {"pvec": lo1},
        (29, 15): {"pvec": hi1},
        (29, 46): {"pvec": hi},
        (30, 56): {"pvec": hi1, "direction": [0, 0, -1]},
        (30, 55): {"pvec": lo1, "direction": [0, 0, -1]},
        (30, 11): {"pvec": lo1, "direction": [0, -1, 0]},
        (30, 43): {"pvec": lo, "direction": [0, -1, 0]},
    }


def near(a, b):
    return dist(a, b) < 2e-13 if isinstance(a, (tuple, list)) else isclose(a, b, abs_tol=2e-13, rel_tol=0)


# In native trim-list order. Each curve maps to its real edge and paired fin vertices.
_EDGES = (
    (31, 44, 36, 46, 45),
    (30, 43, 32, 45, 46),
    (31, 7, 5, 15, 18),
    (30, 11, 9, 18, 15),
    (30, 55, 47, 45, 18),
    (30, 56, 48, 46, 15),
)


def _trim_values(radius, chord, depth):
    points = ordinates(radius, chord, depth)
    angle = asin(chord / (2 * radius))
    result = {}
    for typ, curve, edge, first, second in _EDGES:
        if typ == 31:
            params = (tau - angle, tau + angle)
        elif curve in (43, 11):
            params = (-chord, -0.0)
        else:
            params = (-0.0, depth)
        result[curve] = dict(
            point_1=points[29, second]["pvec"],
            point_2=points[29, first]["pvec"],
            parm_1=params[0],
            parm_2=params[1],
        )
    return result


def _trim_nodes(graph, nodes, radius, chord, depth):
    bodies = [k for k, n in graph.nodes.items() if n.kind == 12]
    require(len(bodies) == 1, "Expected one D-profile stock body")
    body = bodies[0]
    trim_ids = {i for i, n in graph.nodes.items() if n.kind == 133}
    shared_ids = {i for i, n in graph.nodes.items() if n.kind == 141}
    active = bool(trim_ids or shared_ids)
    require((len(trim_ids), len(shared_ids)) in ((0, 0), (6, 6)), "The saved D-profile rim set is incomplete")
    current = reference(graph, body, "curve")
    require((current in trim_ids) if active else current == 0, "Unexpected D-profile body curve list")
    seen = set()
    joins = set()
    owners = []
    out = {}
    expected = _trim_values(radius, chord, depth)
    previous = 0
    for typ, curve, edge_id, p1, p2 in _EDGES:
        basis = nodes[typ, curve].identity.target
        edge = reference(graph, basis, "owner")
        en = graph.nodes.get(edge)
        require(
            en is not None
            and en.kind == 16
            and graph.value(en, "node_id") == edge_id
            and reference(graph, edge, "curve") == basis
            and reference(graph, edge, "owner") == body,
            "A D-profile edge lost its supporting curve",
        )
        fin = reference(graph, edge, "fin")
        twin = reference(graph, fin, "other")
        require(fin != twin and reference(graph, twin, "other") == fin, "Invalid D-profile edge fin pair")
        for fp, point in ((fin, p1), (twin, p2)):
            require(
                graph.nodes[fp].kind == 17 and reference(graph, fp, "edge") == edge,
                "Foreign D-profile edge fin",
            )
            vertex = reference(graph, fp, "vertex")
            require(
                graph.nodes[vertex].kind == 18
                and reference(graph, vertex, "owner") == body
                and reference(graph, vertex, "point") == nodes[29, point].identity.target,
                "A D-profile finite edge endpoint no longer belongs to its named vertex",
            )
        join = reference(graph, basis, "geometric_owner")
        if not active:
            require(join == 0, "An unstored edge has a foreign D-profile sharing record")
            continue
        require(
            current in trim_ids - seen and join in shared_ids - joins, "Missing or shared D-profile trim owner"
        )
        n = graph.nodes[current]
        require(
            reference(graph, current, "previous") == previous
            and reference(graph, current, "owner") == body
            and reference(graph, current, "basis_curve") == basis
            and reference(graph, current, "geometric_owner") == 0
            and reference(graph, current, "attributes_groups") == 0
            and graph.value(n, "sense") == "+",
            "The D-profile trim was attached to a different oriented edge",
        )
        require(
            reference(graph, join, "shared_geometry") == basis
            and reference(graph, join, "owner") == current
            and reference(graph, join, "next") == join
            and reference(graph, join, "previous") == join,
            "The D-profile sharing record is not the original singleton",
        )
        require(
            all(near(graph.value(n, k), v) for k, v in expected[curve].items()),
            "A stored D-profile endpoint or parameter disagrees with the selected edge",
        )
        seen.add(current)
        joins.add(join)
        owners.append(graph.value(n, "node_id"))
        out[curve] = n
        previous, current = current, reference(graph, current, "next")
    require(
        not current and seen == trim_ids and joins == shared_ids, "Additional D-profile finite curves exist"
    )
    require(
        not active or owners in (list(range(119, 113, -1)), list(range(123, 117, -1)),
                                 list(range(132, 126, -1))),
        "Unqualified native D-profile trim identifier generation",
    )
    return out


def inspect(partition, radius, chord, *, depth=0.008, with_trims=False):
    graph, tail, raw = _decoded(partition)
    counts = Counter(n.kind for n in graph.nodes.values())
    fixed = {
        12: 1,
        13: 2,
        14: 4,
        15: 4,
        16: 6,
        17: 12,
        18: 4,
        19: 2,
        29: 4,
        30: 4,
        31: 2,
        50: 3,
        51: 1,
        70: 1,
        74: 1,
        98: 1,
        101: 1,
    }
    attrs = (79, 80, 81, 82, 83)
    require(
        {k: v for k, v in counts.items() if k not in (*attrs, 133, 141)} == fixed
        and tuple(counts[k] for k in (*attrs, 133, 141))
        in ((14, 14, 23, 21, 3, 0, 0), (15, 15, 29, 21, 3, 0, 0), (17, 17, 40, 20, 3, 6, 6)),
        "Unknown native D-profile geometry or attribute inventory",
    )
    stages = list(Journal(raw, _NEW, graph, expected_marks=3).replay())
    require(
        [tuple(sum(n.type == k for n in s.values()) for k in (12, 14, 16, 18)) for s in stages]
        == [(1, 4, 6, 4), (0, 0, 0, 0), (0, 0, 0, 0)],
        "Expected three D-profile rollback stages",
    )
    wanted = ordinates(radius, chord, depth)
    nodes = {
        (n.kind, graph.value(n, "node_id")): n for n in graph.nodes.values() if n.kind in (29, 30, 31, 50, 51)
    }
    require(
        nodes.keys() == wanted.keys()
        and len(nodes) == sum(n.kind in (29, 30, 31, 50, 51) for n in graph.nodes.values())
        and not any(n.type in (29, 30, 31, 50, 51, 133, 141) for s in stages[1:] for n in s.values()),
        "A stored or previous feature has other geometric support",
    )
    sides = {}
    generations = set()
    for i, n in graph.nodes.items():
        if n.kind != 14:
            continue
        rows = attributes(graph, i).get("FACE_ID_2001", [])
        require(len(rows) == 2 and len(rows[0]) in (5, 6), "Missing native Pad face owner")
        path = rows[0]
        require(path[1] == 34 and path[3] == 0 and path[2] > 0, "The face belongs to a different feature")
        surface = graph.nodes[reference(graph, i, "surface")]
        require(reference(graph, surface.identity.target, "owner") == i, "Unowned D-profile surface")
        sides[path[0], path[4]] = graph.value(surface, "node_id")
        generations.add(path[2])
    require(
        sides == {(40, 1): 3, (40, 0): 42, (74, 1): 53, (74, 2): 54} and len(generations) == 1,
        "The chord, arc or Pad cap refers to a different face",
    )
    for key, fields in wanted.items():
        require(
            all(near(graph.value(nodes[key], k), v) for k, v in fields.items()),
            "The native D-profile geometry disagrees with its sketch",
        )
    rims = _trim_nodes(graph, nodes, radius, chord, depth)
    return (graph, tail, nodes, rims) if with_trims else (graph, tail, nodes)


def edit_partition(partition, old_radius_m, old_chord_m, radius_m, chord_m, *, old_depth=0.008, depth=0.008):
    graph, tail, nodes, rims = inspect(partition, old_radius_m, old_chord_m, depth=old_depth, with_trims=True)
    before = ordinates(old_radius_m, old_chord_m, old_depth)
    after = ordinates(radius_m, chord_m, depth)
    if (old_radius_m, old_chord_m, old_depth) == (radius_m, chord_m, depth):
        return partition
    def update(node, field, was, wanted):
        if was == wanted:
            return
        if isinstance(wanted, (list, tuple)):
            # The native solver can store a signed zero or a tiny XY residual.
            # A change in Pad height only owns the Z ordinate of these points.
            actual = graph.value(node, field)
            wanted = [value if old != value else retained for old, value, retained in zip(was, wanted, actual, strict=True)]
        graph.set_value(node, field, wanted)

    for key, fields in after.items():
        for field, value in fields.items():
            update(nodes[key], field, before[key][field], value)
    prior_trims = _trim_values(old_radius_m, old_chord_m, old_depth)
    for key, fields in _trim_values(radius_m, chord_m, depth).items():
        if key in rims:
            for name, value in fields.items():
                update(rims[key], name, prior_trims[key][name], value)
    result = frame(graph.encode(xt)) + tail
    inspect(result, radius_m, chord_m, depth=depth)
    return result
