# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate the retained stock journal in an offline-reactivated blind Pocket."""

from types import SimpleNamespace

from .native_body_position import require
from .native_cylinder_2024_records import _validate_rollback
from .native_full_revolve_topology import attributes
from .native_linear_grid_attribution import face_identity, producer


def validate_retained_stock(journal, model, graph, groups, upper_cap, floors):
    require(model.blind_depth is not None and not model.suppressed and len(model.bores) in (1, 2)
            and model.driver_count == len(model.bores), "Expected a dense, active circular blind Pocket.")
    # The writer appends each bore wall after the last stock node. The original
    # cylinder rollback must refer entirely to the retained stock allocation.
    first_cut_face = min(graph.value(group[0], "owner").target for group in groups[1:])
    stock_nodes = {i: node for i, node in graph.nodes.items() if i < first_cut_face}
    require(sum(n.kind == 14 for n in stock_nodes.values()) == 3 and
            all(node.identity.target in stock_nodes for node in (*groups[0], upper_cap)) and
            all(graph.value(floor, "owner").target >= first_cut_face for floor in floors),
            "Cut and stock graph allocations overlap.")
    wall, lower, upper = groups[0]
    boundary = SimpleNamespace(wall=wall, lower_circle=lower, upper_circle=upper, upper_plane=upper_cap)
    _validate_rollback(journal, SimpleNamespace(nodes=stock_nodes), boundary)
    body, = (i for i,n in graph.nodes.items() if n.kind == 12)
    tags = attributes(graph, body)
    label = model.labels[-1]
    require(label.isascii() and tags.get("SWIMPLICITBODYNAME_ID_U") == [list(map(ord, label))]
            and tags.get("ATOM_ID_2001") == [[102]]
            and tags.get("LAST_BODY_MODIFYING_FEATURE_ID") == [[model.cut_id]],
            "The active body does not belong to the final Pocket.")
    ordered = sorted(zip(model.bores, groups[1:], floors, strict=True), key=lambda binding: binding[0].point)
    stamps = set()
    for index, (_, group, floor) in enumerate(ordered):
        for node, prefix, tail in ((group[0], 83, [0, index+1, -1, 0]), (floor, 81, [0, 1, index, 0])):
            owner = graph.value(node, "owner").target
            attr = face_identity(graph, owner)
            require(attr is not None, "Missing native cut-face identity.")
            path, _ = producer(graph, attr)
            require(len(path) == 7 and path[:2] == [prefix, model.cut_id] and path[3:] == tail
                    and path[2] > 0, "The wall or floor refers to a different cut.")
            stamps.add(path[2])
    require(len(stamps) == 1, "Cut-face producer stamps disagree.")

