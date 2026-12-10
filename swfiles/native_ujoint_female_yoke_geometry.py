# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resize the female yoke slot within its measured, stable topology."""

from collections import Counter
from math import copysign, isclose, sqrt
from struct import unpack_from

from .native_full_revolve_topology import reference, value
from .native_partial_revolve_geometry import _frame, _unframe
from .native_patterned_cut_radius_geometry import graph_diff, reader, require, xt


OUTER_RADIUS = 0.01905
SLOT_HALF_WIDTH = 0.01016
WALL_CORNERS = (658, 659, 666, 667)
DEPTH_FIELDS = {29: "pvec", 30: "pvec", 31: "centre", 50: "pvec"}


def _near(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-13)


def _corner(depth):
    x = OUTER_RADIUS - sqrt(0.009525**2 - (depth - 0.019685)**2)
    z = sqrt(OUTER_RADIUS**2 - x**2)
    require(0 < z < SLOT_HALF_WIDTH, "The female yoke slot changed its trim topology")
    return x, z


def _read_partition(payload, *, face_count=20):
    require(len(payload) >= 36, "Truncated female yoke geometry")
    size, = unpack_from("<I", payload, 20)
    raw, split = _unframe(payload, 0, "partition", size)
    require(split + 36 <= len(payload), "Missing female yoke rollback stream")
    delta_size, = unpack_from("<I", payload, split + 20)
    delta, end = _unframe(payload, split, "deltas", delta_size)
    graph = reader()["decode"](xt, raw)
    require(end == len(payload) and graph.schema_name in ("SCH_3501210_35102_13006", "SCH_3501256_35102_13006")
            and graph.schema_name.encode() in delta[:104] and not graph.footer and graph.encode(xt) == raw
            and sum(node.kind == 14 for node in graph.nodes.values()) == face_count,
            "Unexpected female yoke geometry or rollback layout")
    roles = {}
    for identity, node in graph.nodes.items():
        if node.kind not in (29, 30, 31, 50):
            continue
        role = (node.kind, value(graph, identity, "node_id"))
        require(role not in roles, "The female yoke contains an ambiguous geometry identity")
        roles[role] = identity
    return raw, split, graph, roles


def _write_partition(payload, raw, split, graph, edits):
    decode = reader()["decode"]
    for (identity, field), replacement in edits.items():
        graph.set_value(graph.nodes[identity], field, replacement)
    encoded = graph.encode(xt)
    require(len(encoded) == len(raw) and graph_diff(decode(xt, raw), decode(xt, encoded)).keys() == edits.keys(),
            "The female yoke update changed unrelated native geometry")
    return _frame(encoded) + payload[split:]


def resize(payload, before, after):
    """Rewrite the original depth while preserving native IDs and rollback bytes."""
    raw, split, graph, _ = _read_partition(payload)

    old_x, old_z = _corner(before)
    new_x, new_z = _corner(after)
    edits = {}
    counts = Counter()
    moved_points = moved_lines = 0
    for identity, node in graph.nodes.items():
        field = DEPTH_FIELDS.get(node.kind)
        if field is None:
            continue
        x, y, z = value(graph, identity, field)
        if not _near(y, before):
            continue
        counts[node.kind] += 1
        if node.kind == 29:
            require(graph.nodes[reference(graph, identity, "owner")].kind == 18,
                    "An original female-yoke slot corner changed")
            if _near(abs(z), SLOT_HALF_WIDTH):
                require(_near(x*x + z*z, OUTER_RADIUS**2), "A slot corner left the original outer cylinder")
            else:
                require(_near(abs(x), old_x) and _near(abs(z), old_z), "A curved slot corner lost its original supports")
                x, z = copysign(new_x, x), copysign(new_z, z)
                moved_points += 1
        elif node.kind == 30 and _near(abs(x), old_x):
            x = copysign(new_x, x)
            moved_lines += 1
        edits[identity, field] = [x, after, z]
    require(counts == {29: 8, 30: 4, 31: 2, 50: 2} and moved_points == 4 and moved_lines == 2,
            "The lower-depth slot lost one of its measured supports")
    return _write_partition(payload, raw, split, graph, edits)


def resize_width(payload, before, after):
    """Move the slot walls and their intersections with the original solids."""
    raw, split, graph, roles = _read_partition(payload)
    half_before, half_after = before / 2, after / 2
    old_x = sqrt(OUTER_RADIUS**2 - half_before**2)
    new_x = sqrt(OUTER_RADIUS**2 - half_after**2)
    old_y = 0.019685 + sqrt(0.009525**2 - (OUTER_RADIUS - old_x)**2)
    new_y = 0.019685 + sqrt(0.009525**2 - (OUTER_RADIUS - new_x)**2)
    corners = (651, 653, 660, 662)
    on_outer_cylinder = (*corners, 625, 627, 631, 633, *WALL_CORNERS)
    changed = (
        (29, "pvec", (*range(651, 657), *range(660, 666), *WALL_CORNERS)),
        (30, "pvec", (625, 627, 628, 630, 631, 633, 634, 636, 638, 639)),
        (31, "centre", (380, 389, 626, 629, 632, 635, 704, 823)),
        (50, "pvec", (620, 621, 622)),
    )
    edits = {}
    for kind, field, selected in changed:
        for role in selected:
            identity = roles[kind, role]
            x, y, z = value(graph, identity, field)
            require(_near(abs(z), half_before), "A female yoke support lost its original slot wall")
            if role in on_outer_cylinder:
                require(_near(abs(x), old_x), "A female yoke corner no longer meets the original cylinder")
                x += copysign(1, x) * (new_x - old_x)
            if role in corners:
                require(_near(y, old_y), "A female yoke corner lost its original arc")
                y += new_y - old_y
            # Preserve the original small coordinate residuals at tangent seams.
            edits[identity, field] = [x, y, z + copysign(1, z) * (after - before) / 2]
    return _write_partition(payload, raw, split, graph, edits)
