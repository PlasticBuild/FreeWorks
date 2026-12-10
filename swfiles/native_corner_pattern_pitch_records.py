# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the native terminal linear pattern's owned driving and display records."""
from hashlib import sha256
from math import isclose
from struct import pack, unpack_from

from .native_body_position import HISTORY, KEYWORDS, require
from .native_corner_pattern_pitch_geometry import pitch_m
from .native_corner_pattern_pitch_xml import update_pitch
from .native_counterbore_pmi import PMI, caption_offset, caption_string
from .native_grid_labels import _wide
from .native_patterned_pmi import CELL, PAGE_SIZE, _database, _hash, read_hash_rows
from .sldtree.archive import read_names, read_scalars


_D3_VALUES = (0, 55, 389, 413, 559, 583)
_D3_LAYOUTS = {
    "c5fdaf219d194a34c71cb1783ed6338506baa3054b99aa4f7294df0f9f9e91d6",
    "34dfb38c7236434762cf588b1dea2962f0b5d41b571ddff72bf635c284486a18",
}
_D1_PREFIX = bytes.fromhex("0000000000000040ffffffff00000000fffeff000000")
_BEFORE_MIRROR_D3 = {
    "84f92388f5e30eebf4fe097399ba16d79d9caad5043fd159c6551ae78731f08f",
    # True native D3 edit followed by rebuild and Save As. Across all four
    # independent controls only byte -38 advanced, from 1 to 2.
    "1b86cac7a837c0e83f9c80c93873016afadeed69a2eff89f1e04f8a566e07eba",
}


def _history(history, label, count, old, new, *, following_mirror=False, layouts=None):
    names = read_names(history)
    owners = [row for row in names if row.object_id == 51]
    require(len(owners) == 1 and owners[0].value == label, "The terminal native pattern owner is ambiguous")
    start = owners[0].offset + 2 + len(_wide(label))
    following = [r for r in names if r.object_id is not None and r.offset >= start]
    if following_mirror:
        require(len(following) == 1 and following[0].object_id == 52 and
                history[:following[0].offset].endswith(b"moMirrorPattern_c"), "Unexpected feature after the pattern")
    else:
        require(not following, "The native pattern must be the terminal feature")
    stop = following[0].offset if following else len(history)
    fields = ("D1", "D3", "D2", "D4", "D5", "D6")
    dimensions = [row for row in names if start <= row.offset < stop and row.value in fields]
    require(tuple(row.value for row in dimensions) == fields and dimensions[1].offset - dimensions[0].offset == 1500,
            "The native pattern has a different dimension layout")
    count_at = dimensions[0].offset + 2 + len(_wide("D1"))
    require(history.startswith(_D1_PREFIX + pack("<I3xI", count, 45), count_at),
            "The native pattern driving count or owner has changed")
    records = [row for row in read_scalars(history, [dimensions[1]]) if row.object_id == 46]
    require(len(records) == 1, "The pattern has no unique native D3 driving scalar")
    scalar = records[0]
    require(scalar.offset == scalar.name_offset + 32 and scalar.offset-start in (3206, 3210)
            and isclose(scalar.value, old, abs_tol=1.e-15, rel_tol=0.),
            "The native D3 driving scalar disagrees with the source pitch")
    window = bytearray(history[scalar.offset-42:scalar.offset+604])
    require(len(window) == 646, "Truncated D3 pattern record")
    changed = bytearray(history)
    for relative in _D3_VALUES:
        position = scalar.offset + relative
        require(history.startswith(pack("<d", scalar.value), position),
                "A native D3 pitch cache disagrees with its driving scalar")
        window[42+relative:50+relative] = bytes(8)
        changed[position:position+8] = pack("<d", new)
    allowed = layouts if layouts is not None else (_BEFORE_MIRROR_D3 if following_mirror else _D3_LAYOUTS)
    require(sha256(window).hexdigest() in allowed, "Unknown native D3 record layout")
    return bytes(changed)


def _annotations(data, label, count, old, new, *, count_name="D1", pitch_name="D3"):
    buckets = len(data) // PAGE_SIZE - 2
    directory = {
        1: pack(">IIQQQQI2Q", 0xfa782dcb, _hash(b"chm@symisc"), 0, 0, 1, 0, 1, 0, 2),
        2: pack(">IIQQQQI4Q", 0xfa782dcb, _hash(b"chm@symisc"), 0, 0, 2, 0, 2, 0, 2, 1, 3),
    }.get(buckets)
    prefix = _database(())[:2*PAGE_SIZE]
    require(directory is not None and len(data) % PAGE_SIZE == 0 and data[:11] == prefix[:11]
            and data[15:29] == prefix[15:29] and data.startswith(directory, PAGE_SIZE),
            "The native pattern has an unknown annotation database directory")
    pitch_caption = f"{pitch_name}@{label}".encode()
    dimensions = {f"{count_name}@{label}".encode(): (b"", count), pitch_caption: (b"Linear", old)}
    offsets = {}
    for bucket in range(buckets):
        start = (bucket+2)*PAGE_SIZE
        rows = read_hash_rows(prefix + data[start:start+PAGE_SIZE])
        cursor, = unpack_from(">H", data, start)
        for key, value in rows:
            require(_hash(key) % buckets == bucket, "The native annotation is linked to the wrong bucket")
            _, key_size, _, following, _ = CELL.unpack_from(data, start+cursor)
            value_at = start+cursor+CELL.size+key_size
            for caption, (subtype, expected) in dimensions.items():
                if b"\xa7cadText"+caption_string(caption) in value:
                    require(caption not in offsets, "A native driving pattern annotation is duplicated")
                    offset = caption_offset(value, caption, b"<DIM>", subtype, dimension_type=1)
                    observed, = unpack_from(">d", value, offset)
                    require(isclose(observed, expected, abs_tol=1.e-15, rel_tol=0.),
                            "The native driving annotation disagrees with the pattern")
                    offsets[caption] = value_at+offset
            cursor = following
    require(offsets.keys() == dimensions.keys(), "The native driving pattern annotations are incomplete")
    pitch_at = offsets[pitch_caption]
    return data[:pitch_at] + pack(">d", new) + data[pitch_at+8:]


def rewrite_records(streams, *, label, count, before_mm, after_mm, following_mirror=False):
    old, new = pitch_m(count, before_mm), pitch_m(count, after_mm)
    return {
        HISTORY: _history(streams[HISTORY], label, count, old, new, following_mirror=following_mirror),
        KEYWORDS: update_pitch(streams[KEYWORDS], label, count, before_mm, after_mm),
        PMI: _annotations(streams[PMI], label, count, old, new),
    }
