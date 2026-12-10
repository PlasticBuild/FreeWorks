# SPDX-License-Identifier: LGPL-2.1-or-later
"""Splice the active save stamp and measured view counters in a native part header."""

from dataclasses import dataclass
from struct import pack_into


SLOTS = ("Default", "Tall", "Blank")
TRAILER_FLAGS = (0x80400000, 0x80400000, 0x80400080)


@dataclass(frozen=True)
class HeaderRow:
    name: str
    active: bool
    start: int
    end: int
    save_stamp_offset: int
    save_stamp: int
    view_counters_offset: int
    view_counters: tuple[int, int]


@dataclass(frozen=True)
class Header:
    rows: tuple[HeaderRow, ...]
    active: int
    footer_offset: int


def read_header(data):
    from swfiles.sldtree.configuration_objects import _Archive

    archive = _Archive(data)
    archive.object(b"dmConfigMgrHeader_c")
    count, = archive.fields("<H")
    archive.check(count == len(SLOTS), "Expected the three measured part configuration headers")
    rows = []
    for slot, expected_name in enumerate(SLOTS):
        start = archive.offset
        archive.object(b"dmConfigHeader_c")
        active, = archive.fields("<I")
        name = archive.wide()
        stored_slot, = archive.fields("<I")
        stamp_offset = archive.offset
        stamp, = archive.fields("<I")
        repeated = archive.wide()
        archive.check(active in (0, 1) and name == repeated == expected_name and stored_slot == slot,
                      "Unexpected native configuration slot identity")
        archive.expect(b"\xff\xff\xff\xff" + bytes(4))
        archive.check(archive.wide() == "" and archive.wide() == "", "Extended native configuration header")
        flag, reserved = archive.fields("<2I")
        archive.check(flag == TRAILER_FLAGS[slot] and reserved == 0, "Unexpected native view header flags")
        counters_offset = archive.offset
        counters = archive.fields("<2I")
        archive.check(counters == (0, 0) or counters[0] > 0 and counters[1] == 101,
                      "Unexpected native view revision counters")
        rows.append(HeaderRow(name, bool(active), start, archive.offset, stamp_offset, stamp, counters_offset, counters))
    flags = [i for i, row in enumerate(rows) if row.active]
    archive.check(len(flags) == 1, "Ambiguous native active configuration header")
    footer_offset = archive.offset
    document_stamp, trailing = archive.fields("<2I")
    archive.check(document_stamp > 0 and trailing == 2, "Unexpected native configuration header footer")
    archive.end()
    return Header(tuple(rows), flags[0], footer_offset)


def merge_active_cmgr_header(source, representative, slot):
    """Use only the target active stamp and viewport counters; preserve every other byte."""
    original = read_header(source)
    target = read_header(representative)
    if slot != original.active or slot != target.active:
        raise ValueError("Native configuration headers disagree on the active slot")
    before, after = original.rows[slot], target.rows[slot]
    if before.name != after.name or before.end - before.start != after.end - after.start:
        raise ValueError("Target configuration header has a different active layout")
    result = bytearray(source)
    pack_into("<I", result, before.save_stamp_offset, after.save_stamp)
    pack_into("<2I", result, before.view_counters_offset, *after.view_counters)
    return bytes(result)
