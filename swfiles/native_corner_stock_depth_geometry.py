# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the stock ends of an origin-anchored two-sided Pad beneath a two-sided Pocket."""
from collections import Counter
from itertools import product
from math import isclose, isfinite
from struct import pack_into

from .native_body_position import codecs, require
from .native_corner_pocket_journal import Journal, _FRESH_LAYOUTS, _NEW, verify_source_journal
from .native_cylinder_2022_parasolid import split_partition
from .native_full_revolve_topology import reference, value
from .native_linear_grid_attribution import face_identity, producer
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _lengths(pair):
    require(len(pair) == 2 and all(isfinite(v) and v > 0 for v in pair),
            "Expected two positive finite native extrusion lengths")
    return tuple(v / 1000 for v in pair)


def _ring(z, levels):
    hits = [i for i, level in enumerate(levels) if isclose(z, level, rel_tol=0, abs_tol=2e-15)]
    require(len(hits) == 1, "A geometric record has no unique stock or cut level")
    return hits[0]


def _active_roles(graph, levels):
    """Bind each geometric origin to an actual stock end or Pocket end and its four corners."""
    roles = {}
    corners = [set() for _ in levels]
    counts = Counter()
    faces = Counter()
    for index, node in graph.nodes.items():
        if node.kind == 14:
            attr = face_identity(graph, index)
            require(attr is not None, "Missing face producer")
            path, _ = producer(graph, attr)
            surface = reference(graph, index, "surface")
            require(graph.nodes[surface].kind == 50, "Expected a planar stock or cut face")
            side = _ring(value(graph, surface, "pvec")[2], levels)
            faces[path[0], side] += 1
        if node.kind not in (29, 30, 50):
            continue
        x, y, z = graph.value(node, "pvec")
        side = _ring(z, levels)
        roles[index] = side
        counts[side, node.kind] += 1
        if node.kind == 29:
            corners[side].add((round(x, 14), round(y, 14)))
    # From negative and positive stock-end edits in two native parent revisions:
    # both cap planes and four stock side planes change; all Pocket surfaces stay put.
    require(faces == {(40, 0): 1, (40, 1): 1, (74, 0): 4, (81, 2): 1, (81, 3): 1, (83, 3): 2},
            "Unrecognized stock and Pocket face producers")
    for side, expected in enumerate(((4, 8, 5), (4, 4, 1), (4, 4, 1), (4, 7, 3))):
        require(tuple(counts[side, kind] for kind in (29, 30, 50)) == expected,
                "Unrecognized arrangement of native vertex, curve, and plane origins")
    require(corners[0] == corners[1] and corners[2] == corners[3], "Mismatched stock or Pocket ends")
    for points in (corners[0], corners[2]):
        xs, ys = zip(*points)
        require(min(xs) == min(ys) == 0 and min(max(xs), max(ys)) > 0
                and points == set(product((0, max(xs)), (0, max(ys)))), "Expected a rectangle at the origin")
    stock_max = tuple(map(max, zip(*corners[0])))
    cut_max = tuple(map(max, zip(*corners[2])))
    require(all(c < s for c, s in zip(cut_max, stock_max)), "The cut must stay inside its stock corner")
    for index, side in roles.items():
        x, y, _ = graph.value(graph.nodes[index], "pvec")
        require((round(x, 14), round(y, 14)) in corners[side], "Native origin is outside its end rectangle")
    return roles


def rewrite_partition(partition, *, before_stock_mm, after_stock_mm, cut_depths_mm):
    """Change only the positive (A) and negative (B) Pad lengths, retaining all node and face IDs."""
    positive, negative = _lengths(before_stock_mm)
    new_positive, new_negative = _lengths(after_stock_mm)
    cut_negative, cut_positive = _lengths(cut_depths_mm)
    require(cut_positive + 1e-8 < min(positive, new_positive) and cut_negative + 1e-8 < min(negative, new_negative),
            "The stock end would meet or cross a Pocket floor")
    old = (-negative, positive)
    new = (-new_negative, new_positive)
    primary, delta_frame = split_partition(partition)
    delta, rest = split_partition(delta_frame)
    require(not rest and len(delta) in _FRESH_LAYOUTS, "Unknown two-sided stock rollback layout")
    verify_source_journal(primary, delta, _NEW, old, False, True)
    graph = codecs()[1]["decode"](xt, primary)
    require(graph.encode(xt) == primary, "Cannot reproduce the original stock geometry encoding")
    levels = (*old, -cut_negative, cut_positive)
    roles = _active_roles(graph, levels)
    if old == new:
        return partition
    journal = Journal(delta, _NEW, graph)
    _, stock, _, _ = journal.replay()
    changed = bytearray(delta)
    for node, start in journal.position_offsets.items():
        side = _ring(node["pvec"][2], levels)
        require(side < 2 and stock.get(node.index) is node, "Unqualified rollback position")
        if old[side] != new[side]:
            pack_into(">d", changed, start + 16, new[side])
    for index, side in roles.items():
        if side < 2 and old[side] != new[side]:
            node = graph.nodes[index]
            x, y, _ = graph.value(node, "pvec")
            graph.set_value(node, "pvec", [x, y, new[side]])
    updated = graph.encode(xt)
    verify_source_journal(updated, bytes(changed), _NEW, new, False, True)
    return frame(updated) + (frame(changed) if changed != delta else delta_frame)
