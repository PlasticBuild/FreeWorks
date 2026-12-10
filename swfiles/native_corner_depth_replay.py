# SPDX-License-Identifier: LGPL-2.1-or-later
"""Prove a two-sided corner Pocket depth edit leaves every previous mark intact."""
from math import isclose, isfinite
from struct import pack

from .native_body_position import codecs, require
from .native_corner_pocket_journal import Journal, _NEW
from .native_corner_pocket_resize_geometry import lengths_mm
from .native_corner_stock_depth_geometry import _active_roles
from .native_cylinder_2022_parasolid import split_partition
from .native_linear_grid_attribution import face_identity, producer
from .sw2fc import xt


def _exact(value):
    # Preserve signed zero and every floating-point bit in earlier fields.
    if isinstance(value, float):
        return pack(">d", value)
    if isinstance(value, (tuple, list)):
        return tuple(map(_exact, value))
    return value


def _unchanged_state(original, proposed):
    require(original.keys() == proposed.keys(), "The edit changed the node table of an earlier mark")
    for index, node in original.items():
        other = proposed[index]
        require(node.type == other.type and node.f.keys() == other.f.keys()
                and all(_exact(cell) == _exact(other.f[key]) for key, cell in node.f.items()),
                "The edit changed a typed node field in an earlier mark")


def _source_roles(source, stock_limits, limits, dimensions):
    require(len(limits) == 2 and [s for s, _, _ in limits] == [1, 0],
            "Expected the negative and positive Pocket floor respectively")
    (_, old_a, new_a), (_, old_b, new_b) = limits
    low, high = stock_limits
    require(all(isfinite(v) for v in (low, high, old_a, old_b, new_a, new_b))
            and low + 1e-8 < min(old_a, new_a) <= max(old_a, new_a) < -1e-8
            and 1e-8 < min(old_b, new_b) <= max(old_b, new_b) < high - 1e-8,
            "A two-sided Pocket floor touches or crosses a stock or sketch plane")
    roles = _active_roles(source, (low, high, old_a, old_b))
    for index, node in source.nodes.items():
        if node.kind == 14:
            path, _ = producer(source, face_identity(source, index))
            require(path[1] == (34 if path[0] in (40, 74) else 44),
                    "A native face does not belong to its source Pad or Pocket")
    stock, cut = lengths_mm(dimensions)
    for side, (width, height) in enumerate((stock, stock, cut, cut)):
        corners = [source.value(source.nodes[i], "pvec") for i, role in roles.items()
                   if side == role and source.nodes[i].kind == 29]
        require(len(corners) == 4 and max(p[0] for p in corners) == width
                and max(p[1] for p in corners) == height,
                "Native stock or cut ends disagree with the four driving sketch sizes")
    return roles


def verify_depth_edit(primary, original_frame, replacement, proposed_frame, *, stock_limits, limits, dimensions,
                      feature_names=None):
    """Compare exact primary bytes and all node fields in the three untouched rollback states."""
    from .native_corner_replay_input import require_source

    require(original_frame == proposed_frame, "A cut-depth edit must preserve the original rollback frame")
    raw, extra = split_partition(original_frame)
    require(not extra, "Unexpected additional rollback frame")
    decode = codecs()[1]["decode"]
    source = decode(xt, primary)
    require(source.schema_name == _NEW and source.encode(xt) == primary,
            "Unrecognized original two-sided corner geometry encoding")
    roles = _source_roles(source, stock_limits, limits, dimensions)
    journal = Journal(raw, _NEW, source)
    original_states = tuple(journal.replay())
    require_source(journal, original_states, stock_limits, feature_names=feature_names)
    if primary == replacement:
        require(all(before == after for _, before, after in limits), "A requested Pocket depth edit is missing")
        return

    proposed = decode(xt, replacement)
    require(proposed.encode(xt) == replacement and proposed.nodes.keys() == source.nodes.keys(),
            "The edit changed the active geometry encoding or index table")
    revised_states = tuple(Journal(raw, _NEW, proposed).replay())
    for old, new in zip(original_states[1:], revised_states[1:], strict=True):
        _unchanged_state(old, new)
    # Restore only the Z coordinates of the geometrically identified cut floors.
    # Re-encoding must give the complete original byte stream, including pointer
    # representations, resource descriptors, flags, unused fields and footer.
    for i, side in roles.items():
        if side < 2:
            continue
        _, old, new = limits[side - 2]
        if old == new:
            continue
        node = proposed.nodes[i]
        require(node.kind == source.nodes[i].kind, "A cut floor node changed type")
        old_point = source.value(source.nodes[i], "pvec")
        x, y, z = proposed.value(node, "pvec")
        require(isclose(old_point[2], old, abs_tol=2e-15, rel_tol=0) and z == new,
                "A cut floor origin differs from its requested depth")
        proposed.set_value(node, "pvec", [x, y, old_point[2]])
    require(proposed.encode(xt) == primary, "The edit changed data outside the approved Pocket-floor coordinates")
