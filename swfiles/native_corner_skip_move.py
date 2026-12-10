# SPDX-License-Identifier: LGPL-2.1-or-later
"""Relocate the single skipped instance of a terminal 3 by 2 corner Pocket pattern."""
from struct import pack

from .native_body_position import HISTORY, PARTITION, require
from .native_corner_omission_pitch_geometry import _cells, _pitches, observed_partition_signature
from .native_corner_pattern_pitch_geometry import _decoded
from .native_corner_pocket_journal import Journal, _NEW
from .native_corner_two_direction_pitch_geometry import _owned_cell_positions
from .native_grid_labels import _wide
from .native_patterned_cut_radius_rollback import frame
from .sldtree.archive import read_names
from .sldtree.corner_two_direction_omissions import _DIM_NAMES, _LAYOUTS, _directions, _omissions
from .sldtree.corner_two_direction_pattern import _dimensions, _pattern_digest
from .sldtree.linear_grid import SKIP_ITEM
from .sw2fc import xt


# Distinct source histories retain their own 3D entity handles after a cell change.
_RECORDS = {
    "92e1f1d9809b5d19f67d3c2163c60e5581ebc8172b2b71504d89343e0b8038db":
        "16a9bb4847aab24855fce112629d3b20a4988114b71e2799d845c9f2838d2e4b",
    "560ec275f09d35a2b3d504576be2b8664970c4a80cfd772c2a5ca22e78be213f":
        "620cc8127c04dbf6b3a0e8bae456b7497c76c02b8e17331c7fa716500371151d",
}
_REVERSE = {after: before for before, after in _RECORDS.items()}
_CELLS = {(1, 0), (2, 0)}


def requested_move(pattern, definition, mirrored):
    saved = tuple(map(tuple, definition.get("skipped_cells", ())))
    if mirrored or saved not in (((1, 0),), ((2, 0),)) or definition.get("seed_only"):
        return None
    current = tuple(getattr(pattern, "SkippedInstances", ()))
    previous, = saved
    if len(current) != 1 or current[0] not in (2, 4):
        return None
    destination = (current[0] // 2, 0)
    return (previous, destination) if previous != destination else None


def original_properties(move, previous=None):
    old, new = (cell[0] * 2 for cell in move)
    def restore(xml):
        if previous:
            previous(xml)
        prop = xml.find(".//Property[@name='SkippedInstances'][@type='App::PropertyIntegerList']")
        require(prop is not None and len(prop) == 1, "Expected one skipped-instance list")
        seq = prop[0]
        require(seq.tag == "IntegerList" and seq.attrib == {"count": "1"} and len(seq) == 1,
                "The saved skipped-instance list is unsupported")
        v = seq[0]
        require(v.tag == "I" and v.attrib == {"v": str(new)} and len(v) == 0,
                "Unexpected stored skip selection")
        v.set("v", str(old))
    return restore


def _updated_history(history, name, move, x, y):
    old, new = move
    names = read_names(history)
    owners = [n for n in names if n.object_id == 51]
    require(len(owners) == 1 and owners[0].value == name, "The original terminal pattern is unavailable")
    row = owners[0]
    require(history[row.offset-12:row.offset] == b"moLPattern_c", "Unexpected skipped feature type")
    start = row.offset + 2 + len(_wide(row.value))
    block = history[start:]
    offsets = {n.value: n.offset - start for n in names if n.offset >= start and n.value in _DIM_NAMES}
    require(tuple(offsets) == _DIM_NAMES and _omissions(block, offsets) == (False, [old])
            and _directions(block, True, False) and _dimensions(block, offsets, (3, x, 2, y)),
            "The original skip, shape selections or driving dimensions changed")
    key = _pattern_digest(block, offsets)
    after_key = _RECORDS.get(key) or _REVERSE.get(key)
    require(after_key is not None, "Changing the skipped instance is unsupported for this native history")
    pos = 707 + len(SKIP_ITEM)
    require(block.startswith(pack("<II", *old), pos), "The native skip does not match the source")
    updated = block[:pos] + pack("<I", new[0]) + block[pos+4:]
    require(_pattern_digest(updated, offsets) == after_key and _omissions(updated, offsets) == (False, [new]),
            "The new native skip does not match the verified record")
    return history[:start] + updated, _LAYOUTS[key][0], _LAYOUTS[after_key][0], key in _REVERSE


def _relocate(partition, x, y, old, new, *, restore_sketch_corner):
    # 'old' was empty. Move the physical copy at 'new' into that vacated position.
    graph, _, raw = _decoded(partition)
    journal = Journal(raw, _NEW, graph, expected_marks=5, max_bytes=65536)
    states = list(journal.replay())
    active = states[0]
    earlier = {node for state in states[1:] for node in state.values()}
    roles = {node: sides for col, row, node, sides in
             _owned_cell_positions(active, 3, x, y, False, cells=_cells(False, [old], False))
             if (col, row) == new}
    require(len(roles) == 25 and earlier.isdisjoint(roles) and roles.keys().isdisjoint(journal.position_offsets),
            "This omitted cell shares geometry with an earlier feature")
    corrections = {}
    if restore_sketch_corner:
        # The source profile has a very small nonzero X at its upper left.
        # Returning the cut to its original cell restores all seven coordinates
        # which SOLIDWORKS translated from that corner (including its low vertex).
        seed = {n["pvec"][0] for n in active.values() if n.type == 29
                and n["pvec"][1] == .01 and abs(n["pvec"][0]) < 1.e-14}
        require(len(seed) == 1, "The original sketch corner is ambiguous")
        offset = seed.pop()
        corrections = {n: offset for n, (sx, sy, sz) in roles.items()
                       if not sx and (sy or (n.type == 29 and not sz))}
        require(len(corrections) == 7, "The seven original corner translations are incomplete")
    for image, sides in roles.items():
        node = graph.nodes[image.index]
        xyz = graph.value(node, "pvec")
        base = sides[0] * .01 + corrections.get(image, 0.)
        graph.set_value(node, "pvec", [old[0]*x + base, *xyz[1:]])

    changed = set()
    for attr in active.values():
        if (attr.type != 81 or active[attr["owner"]].type != 14
                or active[active[attr["definition"]]["identifier"]]["string"] != "FACE_ID_2001"):
            continue
        image = active[attr["fields"][2]]
        path = image["values"]
        if path[:2] != [57, 51] or tuple(path[4:6]) != new or image.index in changed:
            continue
        require(image not in earlier, "An earlier face owns this active instance")
        graph.set_value(graph.nodes[image.index], "values", [*path[:4], *old, *path[6:]])
        changed.add(image.index)
    require(len(changed) == 5, "Expected five original faces in the moved boundary cut")
    return frame(graph.encode(xt)) + frame(raw)


def apply_move(data, name, move, x_mm, y_mm):
    old, new = move
    require({old, new} == _CELLS, "Only the two measured terminal skip positions are supported")
    x, y = _pitches(x_mm, y_mm)
    history, source_id, result_id, restoring = _updated_history(data[HISTORY], name, move, x, y)
    require(observed_partition_signature(data[PARTITION], x_mm, y_mm, skipped_cells=[old]) == source_id,
            "The original skipped pattern is paired with different geometry")
    partition = _relocate(data[PARTITION], x, y, old, new, restore_sketch_corner=restoring)
    require(observed_partition_signature(partition, x_mm, y_mm, skipped_cells=[new]) == result_id,
            "The moved instance changed other native geometry or rollback data")
    data[HISTORY] = history
    data[PARTITION] = partition
