"""Move the measured terminal cut's rollback link and subsequent archive references."""

from struct import pack, pack_into, unpack_from


_REFERENCES = ((1126, 0x80f5), (1152, 0x80f7), (1710, 0x80f9), (1819, 0x80fb),
               (1825, 0x80c4), (2454, 0x80cf), (2968, 0x8100))
_ACTIVE_HEADER = bytes.fromhex("000001000301000000000000000000000000")
_SUPPRESSED_HEADER = bytes.fromhex("000001000201000000000100000000000000")
_LIST_FOLLOWER = bytes.fromhex("01000000660000000300")


def change_rollback_link(trailer, *, activate, rollback_sequence):
    """Run after changing the local header and list and before packaging history."""
    if type(rollback_sequence) is not int or not 0 < rollback_sequence < 0x8000:
        raise ValueError("Expected the active Cut's native rollback sequence")
    target_state = _ACTIVE_HEADER if activate else _SUPPRESSED_HEADER
    list_end = 173 if activate else 165
    if trailer[24:42] != target_state or not trailer.startswith(_LIST_FOLLOWER, list_end):
        raise ValueError("The native header and cut list disagree with the requested state")
    edit = 1062 + (8 if activate else 0)
    binding = pack("<HH", 0x8068, rollback_sequence)
    old_binding, new_binding = (b"", binding) if activate else (binding, b"")
    if trailer[edit-4:edit+len(old_binding)+4] != pack("<I", 1) + old_binding + bytes(4):
        raise ValueError("The Cut's optional rollback link does not match its typed anchors")
    offset = 8 if activate else 4
    old_state, new_state = int(not activate), int(activate)
    if len(trailer) < _REFERENCES[-1][0] + offset + 2:
        raise ValueError("Truncated native Cut archive reference region")
    for at, base in _REFERENCES:
        if unpack_from("<H", trailer, at+offset)[0] != base+old_state:
            raise ValueError(f"Unexpected source Cut archive reference at {at+offset}")
    updated = bytearray(trailer[:edit] + new_binding + trailer[edit+len(old_binding):])
    target_offset = 12 if activate else 0
    for at, base in _REFERENCES:
        pack_into("<H", updated, at+target_offset, base+new_state)
    return bytes(updated)
