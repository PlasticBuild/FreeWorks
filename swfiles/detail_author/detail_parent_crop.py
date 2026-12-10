# SPDX-License-Identifier: LGPL-2.1-or-later
"""Link the measured Front crop to the child identity before its label record."""

from dataclasses import dataclass
from hashlib import sha256
from math import isclose
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
HISTORY = run_path(str(HERE / "detail_history.py"))
NODES = run_path(str(HERE / "detail_nodes.py"))
TAG, WIDE, require = HISTORY["class_tag"], HISTORY["wide"], HISTORY["require"]
only = NODES["only"]
BEFORE_SIZE = 1855
TAIL_BEFORE_NAME = 873
TAIL_AFTER_NAME = 29
BEFORE_SHA = "80abd2c0030cb50a2bcfccc79eacb5e0a61f0f35b24b05b44ea31fcf53d05d7c"
TAIL_SHA = "7f9b7410068b5d001e4dff84dd53c1f44ce4e669934197d33772012d5168d560"
TAIL_GEOMETRY = ((33, 0.0), (229, .057425), (245, .105825), (253, .10275), (803, .10275))
BEFORE_ALIASES = ((295, "H", 0x8079), (442, "H", 0x807B), (444, "H", 0x8036),
                  (621, "H", 0x807E), (1690, "H", 0x8082), (1692, "H", 0x805D), (1785, "I", 0xEB))
TAIL_ALIASES = ((387, "H", 0xE4), (391, "H", 0xEE), (393, "H", 0xBD), (417, "H", 0xAD))
FILETIME_EPOCH = 11644473600
TICKS_PER_SECOND = 10_000_000


@dataclass(frozen=True)
class ParentCropDraft:
    source_start: int
    source_end: int
    result: bytes
    crop_at: int
    child_at: int
    label_at: int
    producer_token: bytes
    alias_slots: tuple[tuple[str, int, int, int], ...]


def write_fields(size, fields):
    data = bytearray(size)
    for offset, form, *values in fields:
        pack_into("<" + form, data, offset, *values)
    return bytes(data)


def owner_clock(creation_stamp, fraction_ticks):
    """Encode the shared owner clock as the observed high and low FILETIME words."""
    require(type(fraction_ticks) is int and 0 <= fraction_ticks < TICKS_PER_SECOND, "Invalid owner clock fraction")
    ticks = (creation_stamp + FILETIME_EPOCH) * TICKS_PER_SECOND + fraction_ticks
    return ticks >> 32, ticks & 0xFFFFFFFF


def common_owner_fields(clock_words):
    return write_fields(121, (
        (20, "I", 101), (35, "f", 58.0), (49, "I", 0x1EE35A), (55, "4s", WIDE("")),
        (60, "H", 0xFFFF), (64, "B2if", 3, -1, -1, -1.0), (91, "I", 5),
        (101, "i2IHIH", -1, *clock_words, 2, 350108, 1),
    ))


def crop_annotation(front_center, label, allocation):
    paper_x = front_center[0] + 2 * NODES["SKETCH_CENTER"][0]
    label_y = .10128825714285716
    return write_fields(140, (
        (2, "6s", WIDE(label)), (8, "3d", paper_x, label_y, 0.0),
        (32, "I", 5), (38, "I", 5), (66, "d", 1.0),
        (90, "2d", 1e-6, 1e-6), (124, "d", 1.0), (136, "2H", 0xE6 + allocation, 1),
    ))


def crop_end_fields():
    return write_fields(73, ((0, "I", 1), (8, "I", 1), (20, "d", 1.0), (41, "d", 0.5),
                             (53, "4I", 1, 4, 2, 3)))


def qualified_front(definition, body_at):
    owners = NODES["read_front_owners"](definition, body_at)
    start = only(definition, WIDE("Plane3"), owners.sketch_body, owners.relation_manager)
    front_tail_name = only(definition, WIDE("*Front"), start, owners.relation_manager)
    insert = front_tail_name - TAIL_BEFORE_NAME
    end = front_tail_name + TAIL_AFTER_NAME
    before, tail = definition[start:insert], definition[insert:end]
    require(len(before) == BEFORE_SIZE and sha256(before).hexdigest() == BEFORE_SHA,
            "Unqualified inherited Plane3 and Sketch3 records")
    normalized = bytearray(tail)
    canonical = bytearray(tail)
    for offset, nominal in TAIL_GEOMETRY:
        observed, = unpack_from("<d", tail, offset)
        choices = (0.0, .015) if offset == 33 else (nominal,)
        require(any(isclose(observed, value, abs_tol=1e-12, rel_tol=0.0) for value in choices),
                "Unqualified Front tail geometry")
        normalized[offset:offset + 8] = bytes(8)
        if offset != 33:
            pack_into("<d", canonical, offset, nominal)
    require(sha256(normalized).hexdigest() == TAIL_SHA, "Unqualified Front terminal record")

    drawing_plane = only(definition, TAG("moDrawingRefPlnData_c"), owners.plane_body, owners.sketch_body)
    require(drawing_plane - owners.plane_body == 295, "First Front drawing-plane declaration moved")
    sketch3 = only(before, WIDE("Sketch3"), 0)
    require(sketch3 == 446, "Sketch3 does not occupy the measured owner slot")
    folder = only(definition, WIDE("Detail Folder2"), owners.view, owners.plane_body)
    folder_alias, base_alias = unpack_from("<HH", definition, folder - 4)
    declaration = only(definition, TAG("moDetailFolder_c"), body_at, owners.view)
    require((folder_alias, base_alias) == (0x8085, owners.feature_alias) and
            definition[declaration + len(TAG("moDetailFolder_c")):].startswith(
                pack("<H", base_alias) + WIDE("Detail Folder1")), "Unqualified earlier Detail Folder declaration and reference")
    return owners, start, end, before, bytes(canonical), folder_alias


def rebase(blob, fields, amount, role):
    output = bytearray(blob)
    touched = []
    for pos, form, prior in fields:
        require(unpack_from("<" + form, blob, pos)[0] == prior, f"Unexpected {role} alias at {pos}")
        pack_into("<" + form, output, pos, prior + amount)
        touched.append((role, pos, prior, prior + amount))
    return bytes(output), tuple(touched)


def expand_parent_crop(definition, body_at, *, creation_stamp, fraction_ticks=0):
    """Construct Plane3 through the child prefix from only the fresh Front input."""
    owners, start, end, before, tail, folder_alias = qualified_front(definition, body_at)
    _, entries = HISTORY["creation_records"](creation_stamp)
    allocation = len(entries)
    native = NODES["emit_nodes"](owners, creation_stamp)
    fixed = common_owner_fields(owner_clock(creation_stamp, fraction_ticks))
    crop = (native["parent-crop-identity.bin"] + fixed + crop_annotation(NODES["FRONT_CENTER"], "A", allocation) +
            native["parent-crop-arc.bin"] + crop_end_fields())
    feature_alias = owners.feature_alias + allocation
    child = (native["child-view-identity.bin"] + pack("<6x2H", 5, folder_alias + allocation) +
             NODES["feature_identity"](feature_alias, "Detail Folder3", 17) + fixed + pack("<2xH", 1))
    require((len(crop), len(child)) == (485, 261), "Unexpected crop or child owner span")
    before, pre_aliases = rebase(before, BEFORE_ALIASES, allocation, "Plane3 and Sketch3")
    tail, tail_aliases = rebase(tail, TAIL_ALIASES, allocation, "Front tail")
    child_start = len(before) + len(crop) + len(tail)
    labels_start = child_start + len(child)
    return ParentCropDraft(start, end, before + crop + tail + child, len(before), child_start, labels_start,
                           native["child-crop-link.bin"], pre_aliases + tail_aliases)
