# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the semantic dimensions used by a patterned part and its drawing."""

from math import isfinite
from struct import Struct, pack, pack_into, unpack_from
from uuid import NAMESPACE_URL, uuid5

from .native_counterbore_pmi import INSTANCE, MAP_HEAD, MAP_TAIL, VALUE, caption_string, require, short_string


PAGE_SIZE = 4096
CELL = Struct(">IIQHQ")


def _hash(key):
    value = 5381
    for byte in key:
        value = (33 * value + byte) & 0xffffffff
    return value


def _database(rows):
    """Emit a small UnQLite hash store with one inline bucket and no overflow."""
    data = bytearray(PAGE_SIZE * 3)
    # Fixed DOS epoch keeps the authored archive reproducible.
    pack_into(">7s4IH4s", data, 0, b"unqlite", 0xdb7c2712, 0x00210000, 512, PAGE_SIZE, 4, b"hash")
    pack_into(">IIQQQQIQQ", data, PAGE_SIZE, 0xfa782dcb, _hash(b"chm@symisc"), 0, 0, 1, 0, 1, 0, 2)

    bucket = 2 * PAGE_SIZE
    first, end = 0, 12
    for key, value in rows:
        stop = end + CELL.size + len(key) + len(value)
        if stop > PAGE_SIZE - 4:
            raise ValueError("The semantic dimensions exceed the inline database page")
        CELL.pack_into(data, bucket + end, _hash(key), len(key), len(value), first, 0)
        data[bucket + end + CELL.size:bucket + stop] = key + value
        first, end = end, stop
    pack_into(">HHQ", data, bucket, first, end, 0)
    pack_into(">HH", data, bucket + end, 0, PAGE_SIZE - end)
    return bytes(data)


def read_hash_rows(payload):
    """Read the measured single-page inline UnQLite bucket without rewriting it."""
    page = PAGE_SIZE * 2
    require(len(payload) == PAGE_SIZE * 3 and payload.startswith(b"unqlite\xdb|'\x12")
            and payload[PAGE_SIZE:PAGE_SIZE + 64] == _database(())[PAGE_SIZE:PAGE_SIZE + 64],
            "The native annotations do not use the measured inline hash layout")
    cursor, _, slave = unpack_from(">HHQ", payload, page)
    require(not slave, "The native annotations use an additional bucket page")
    keys, spans, rows = set(), [], []
    while cursor:
        require(12 <= cursor <= PAGE_SIZE - CELL.size and all(cursor != start for start, _ in spans),
                "The native annotation cell chain is invalid")
        digest, key_size, data_size, following, overflow = CELL.unpack_from(payload, page + cursor)
        end = cursor + CELL.size + key_size + data_size
        require(not overflow and key_size > 0 and end <= PAGE_SIZE
                and all(end <= start or cursor >= finish for start, finish in spans),
                "The native annotation cell overlaps another record or uses overflow")
        key_start = page + cursor + CELL.size
        key = payload[key_start:key_start + key_size]
        require(key not in keys and _hash(key) == digest, "The native annotation key has changed")
        rows.append((key, payload[key_start + key_size:page + end]))
        keys.add(key)
        spans.append((cursor, end))
        cursor = following
    return rows


def _dimension(name, subtype, value, text, kind, owner, *, precision=2):
    if not isfinite(value):
        raise ValueError("A semantic dimension must have a finite value")
    require(0 <= precision <= 12, "The semantic dimension precision is outside the native range")
    return (b"\x88\xa8annoType\x01\xa7cadText" + caption_string(name) + MAP_HEAD + short_string(subtype)
            + MAP_TAIL + bytes((precision,)) + VALUE + pack(">d", value) + b"\xa7dimText" + short_string(text)
            + b"\xa7dimType" + bytes((kind,)) + b"\xa8iDString" + short_string(f"<objID={owner}>".encode("ascii"))
            + INSTANCE)


def _record(identity, name, subtype, value, text, kind, owner, *, precision=2):
    key = str(uuid5(NAMESPACE_URL, f"FreeWorks/{identity}/{name.decode()}")).encode("ascii")
    return key, _dimension(name, subtype, value, text, kind, owner, precision=precision)


def drawing_database(identity, radius_m):
    """Write the semantic entry for the drawing's owned RD1 object (ID 14)."""
    if not radius_m > 0:
        raise ValueError("The drawing diameter requires a positive bore radius")
    return _database((_record(identity, b"RD1", b"Diameter", 2 * radius_m, b"<MOD-DIAM><DIM>", 0, 14),))


def part_database(identity, layout, radius_m, instances):
    """Write the native part's driving and feature dimension entries."""
    layout.check_radius(radius_m, instances=instances)
    rows = (
        (b"D1@Boss-Extrude1", b"Linear", layout.depth, b"<DIM>", 1, 0),
        (b"D1@Sketch2", b"Radial", radius_m, b"R<DIM>", 0, 11),
        (b"D1@LPattern1", b"", instances, b"<DIM>", 1, 0),
        (b"D3@LPattern1", b"Linear", layout.pitch, b"<DIM>", 1, 0),
        (b"D2@LPattern1", b"", 1, b"<DIM>", 1, 0),
        (b"D4@LPattern1", b"Linear", .01, b"<DIM>", 1, 0),
        (b"D5@LPattern1", b"Linear", 0, b"<DIM>", 1, 0),
        (b"D6@LPattern1", b"Linear", 0, b"<DIM>", 1, 0),
        (b"D1@Fillet1", b"Radial", layout.fillet, b"R<DIM>", 1, 0),
    )
    return _database(_record(identity, *row) for row in rows)
