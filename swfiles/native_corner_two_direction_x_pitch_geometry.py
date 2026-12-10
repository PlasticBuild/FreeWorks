# SPDX-License-Identifier: LGPL-2.1-or-later
"""First-direction geometry of a two-row Pocket grid in each native saved state."""
from functools import partial
from struct import pack_into

from . import native_corner_two_direction_pitch_geometry as rows
from .native_body_position import require
from .native_corner_pattern_pitch_geometry import pitch_m
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _column_geometry(state, count, pitch, mirrored, *, y_pitch, cells=None):
    # The upper left corner of the seed sketch has a small, real X component.
    # Some copied entities use that origin and others start at exactly zero.
    seed = {n["pvec"][0] for n in state.values()
            if n.type == 29 and n["pvec"][1] == .01 and abs(n["pvec"][0]) < 1e-14}
    require(len(seed) == 1 and 0. not in seed, "Unknown native Pocket sketch corner")
    skew = seed.pop()
    roles = {}
    for column, row, node, sides in rows._owned_cell_positions(state, count, pitch, y_pitch, mirrored, cells=cells):
        if row:
            require(node["pvec"][1] == y_pitch + .01 * sides[1], "The second direction does not match its pitch")
        if column:
            bases = (.01,) if sides[0] else (0., skew)
            matches = [base for base in bases if node["pvec"][0] == column * pitch + base]
            require(len(matches) == 1, "The first-direction native coordinate has no unique source corner")
            roles[node] = (column, matches[0])
    translated = {column * pitch + base for column in range(1, count) for base in (0., skew, .01)}
    positioned = {n for n in state.values() if n.type in (29, 30, 50) and n["pvec"][0] in translated}
    require(positioned == set(roles), "A copied column position lacks a native Pocket owner")
    return roles


def _inspect(partition, x_mm, y_mm, count, mirrored):
    x_pitch, y_pitch = pitch_m(count, x_mm), pitch_m(2, y_mm)
    require(min(x_mm, y_mm) >= 10.0005, "Leave 0.0005 mm between the repeated Pocket cuts")
    reader = partial(_column_geometry, y_pitch=y_pitch)
    return rows._inspect(partition, count, x_pitch, mirrored, grid_reader=reader)


def _encode(source, pitch):
    raw, graph, journal, states, roles = source
    delta = bytearray(raw)
    for image, offset in journal.position_offsets.items():
        if image in roles:
            column, base = roles[image]
            pack_into(">d", delta, offset, column * pitch + base)
    previous = []
    try:
        for index, image in states[0].items():
            if image in roles:
                column, base = roles[image]
                node = graph.nodes[index]
                xyz = graph.value(node, "pvec")
                previous.append((node, xyz))
                graph.set_value(node, "pvec", [column * pitch + base, *xyz[1:]])
        return frame(graph.encode(xt)) + frame(bytes(delta))
    finally:
        for node, xyz in previous:
            graph.set_value(node, "pvec", xyz)


def _witness(source, y_mm, count, mirrored):
    native_control_x = {2: .017375, 3: .012125}[count]
    original = _encode(source, native_control_x)
    return rows._recognized(rows._inspect(original, count, y_mm / 1000., mirrored), y_mm / 1000., count, mirrored)


def observed_partition_signature(partition, x_mm, y_mm, *, count, mirrored=False):
    """Recover the previously measured geometry signature with both varying pitches."""
    try:
        source = _inspect(partition, x_mm, y_mm, count, mirrored)
        return _witness(source, y_mm, count, mirrored)
    except (KeyError, IndexError, ValueError):
        pass
    return None


def rewrite_partition(partition, old_x_mm, new_x_mm, y_mm, *, count, mirrored=False):
    """Move owner-bound first-direction geometry and preserve the second direction."""
    new_pitch = pitch_m(count, new_x_mm)
    require(new_x_mm >= 10.0005, "Leave 0.0005 mm between the repeated Pocket cuts")
    source = _inspect(partition, old_x_mm, y_mm, count, mirrored)
    signature = _witness(source, y_mm, count, mirrored)
    require(signature is not None, "Unknown two-direction Pocket geometry or rollback history")
    if old_x_mm == new_x_mm:
        return partition
    changed = _encode(source, new_pitch)
    verified = _inspect(changed, new_x_mm, y_mm, count, mirrored)
    require(_witness(verified, y_mm, count, mirrored) == signature,
            "The first-direction edit altered an unrelated coordinate or rollback record")
    return changed
