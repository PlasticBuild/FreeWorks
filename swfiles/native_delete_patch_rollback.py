# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the saved position of the measured Pad, Cut and Delete Face timeline."""

from struct import pack, pack_into, unpack_from

from .sldtree.archive import read_classes, read_names
from .sldtree.delete_patch_history import body_roster, read_selection, rollback_tip


MANAGER = "Contents/CMgr"
_COUNTS = {34: 1, 42: 2, None: 3}
_ATOMS = {
    1: bytes(30),
    2: bytes.fromhex(
        "000000000000010000006600000000000000000001000000660000000000660000000980"
        "6600000001002a000000000001000000650000000000000000000100000065000000"
        "000000000000000000000000000000000000"),
    3: bytes.fromhex(
        "000000000000010000006600000000000000000002000000660000000000670000000000"
        "6600000009806600000001002a0000000000010000006500000000000100000067000000"
        "000001000000650000000000010000006700000000006700000009806700000001002b00"
        "000000000100000066000000000000000000020000006500000000006600000000000000"
        "0000000000000000000000000000"),
}
_FEATURE_FLAGS = (
    ((35, "Sketch2"), 137, 1),
    ((42, "Cut-Extrude1"), 149, 1),
    ((43, "DeleteFace1"), 145, 2),
)


def _atom_list(count, terminal_id):
    header = pack("<II", count, 101) + b"\xff\xff\x01\x00\x14\x00moLinkedAtomIdNode_c"
    result = bytearray(header + pack("<IHI", 101, 1, 34) + _ATOMS[count])
    if count == 3:
        for offset in (74, 112, 132, 138, 144):
            pack_into("<I", result, offset, terminal_id)
    return bytes(result)


def _move_manager(manager, before, after, terminal_id):
    classes = read_classes(manager)
    atom, = (position - 8 for position, kind in classes if kind == "moLinkedAtomIdNode_c")
    external, = (position for position, kind in classes if kind == "moExtObject_c")
    object_list, = (position for position, kind in classes if kind == "suObList" and position > external)
    custom, = (position + 6 + len(kind) for position, kind in classes if kind == "moCustomPropertyList")
    old = _atom_list(before, terminal_id)
    new = _atom_list(after, terminal_id)
    old_alias = pack("<H", 0x800c + before) + b"\xff\xfe\xff"
    alias = manager.find(old_alias, external, object_list)
    if (atom < 0 or not manager.startswith(old, atom) or atom + len(old) >= external
            or alias < 0 or manager.find(old_alias, alias + 1, object_list) >= 0
            or custom + 6 > len(manager)
            or manager[custom:custom + 6] != pack("<IH", 0, 0x800f + before)):
        raise ValueError("The native rollback configuration manager has an unmeasured layout")
    result = bytearray(manager)
    # Fewer linked atom records also reduce the class indices used in the manager's
    # path alias and custom properties. Keep the original path and property payloads.
    pack_into("<H", result, alias, 0x800c + after)
    pack_into("<H", result, custom + 4, 0x800f + after)
    result[atom:atom + len(old)] = new
    return bytes(result)


def _move_configuration(config, before, after, mode):
    start, rows = body_roster(config, allow_pending_cache=True)
    terminal_id, = unpack_from("<I", config, start + 10)
    expected = {34: (101, int(before != 1), 1), 42: (102, int(before != 2), 1)}
    final = (terminal_id, 0, int(mode != 0))
    if after == 3 and 43 not in rows:
        raise ValueError("This source lacks the saved Delete Face body. "
                         "Save the SOLIDWORKS part at the Pad or Cut, or save the full tree as FreeCAD (*.FCStd).")
    if 43 in rows:
        expected[43] = final
    flag = start - 376
    if (terminal_id not in (103, 104) or rows != expected or (before == 3 and 43 not in rows)
            or flag < 8 or config[flag - 8:flag + 20] != bytes(8) + pack("<I", int(before != 3)) + bytes(16)):
        raise ValueError("The native rollback configuration body status has an unmeasured layout")
    result = bytearray(config)
    offsets = {owner: start + 34 + index * 88 for index, owner in enumerate(rows)}
    # Rollback changes which history body is current. Write matching cache
    # sizes when the native save kept an older duplicate for an inactive body.
    sizes = {owner: unpack_from("<I4xI", config, offset + 68) for owner, offset in offsets.items()}
    if any(current != previous for current, previous in sizes.values()):
        active_size = sizes[(34, 42, 43)[before - 1]][0]
        for offset in offsets.values():
            pack_into("<I", result, offset + 68, active_size)
            pack_into("<I", result, offset + 76, active_size)
    pack_into("<I", result, flag, int(after != 3))
    for owner, stage in ((34, 1), (42, 2)):
        pack_into("<I", result, offsets[owner] + 36, int(after != stage))
    expected[34] = (101, int(after != 1), 1)
    expected[42] = (102, int(after != 2), 1)
    if body_roster(result)[1] != expected:
        raise ValueError("The changed native rollback body roster failed readback")
    return bytes(result), terminal_id


def _move_history(history, before, after):
    result = bytearray(history)
    names = read_names(history)
    for owner, delta, stage in _FEATURE_FLAGS:
        position, = (record.offset + delta for record in names if (record.object_id, record.value) == owner)
        if (history[position - 6:position + 8]
                != pack("<IIIH", 5, int(before <= stage) << 16, 0xFFFF0000, 0xFFFF)):
            raise ValueError("The native rollback feature status has an unmeasured layout")
        result[position] = int(after <= stage)
    return bytes(result)


def move(config, history, manager, prior_tip, next_tip, mode):
    """Update only the active lists, status flags, and their class references."""
    before, after = _COUNTS[prior_tip], _COUNTS[next_tip]
    next_history = _move_history(history, before, after)
    _, rows = body_roster(config, allow_pending_cache=True)
    selection = read_selection(history) if after == 3 and 43 not in rows else None
    if selection is not None and selection["mode"] == mode and (
            mode == 3 and selection.get("plane") == "top"
            or mode == 0 and selection.get("ordinal") == 1 and set(rows) == {34, 42}):
        from .native_delete_patch_compact import promote

        next_config, next_history = promote(config, next_history, before, selection)
        terminal_id = 103
    else:
        next_config, terminal_id = _move_configuration(config, before, after, mode)
    next_manager = _move_manager(manager, before, after, terminal_id)
    if rollback_tip(next_config, next_manager, mode) != next_tip:
        raise ValueError("The changed rollback position failed native readback")
    return next_config, next_history, next_manager
