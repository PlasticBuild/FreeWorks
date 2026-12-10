"""Author the measured producer link at the end of a circular Detail view."""

from math import isfinite
from struct import pack, pack_into


CLASS = b"moCompDetailCircle_c"
DECLARATION = b"\xff\xff\x01\x00" + pack("<H", len(CLASS)) + CLASS
EMPTY_CSTRING = b"\xff\xfe\xff\x00"


def author_child_producer(
    *, crop_id, creation_stamp, component_alias, terminal_ref, child_xy, projection_flag, owner_alias=None,
):
    """Serialize a link to the parent crop and the 4:1 model-range cache."""
    if not (0 < crop_id < 0xffff and 0 < creation_stamp < 2**32 and 0x8000 <= component_alias < 0xffff
            and 0 < terminal_ref < 0x8000 and projection_flag in (1, 3)):
        raise ValueError("Unexpected native Detail producer reference")
    x, y = child_xy
    if not (isfinite(x) and isfinite(y) and .04 < x < .257 and .04 < y < .17):
        raise ValueError("The Detail projection range is outside the measured sheet")
    if owner_alias is not None and not 0x8000 <= owner_alias < 0xffff:
        raise ValueError("Unexpected native Detail producer class alias")

    record = bytearray(390)
    record[:len(DECLARATION)] = DECLARATION
    pack_into("<HI", record, 26, component_alias, 2)
    pack_into("<2q", record, 71, -1, -1)
    pack_into("<f", record, 105, 58.)
    pack_into("<II", record, 111, crop_id, creation_stamp)
    pack_into("<d", record, 130, -1.)
    pack_into("<I", record, 145, projection_flag)
    pack_into("<I2d", record, 153, 200, .010, .003175)
    record[176] = 1
    pack_into("<3I", record, 190, 1, 1, 0x00eed1ca)
    pack_into("<2I", record, 210, 1, 1)
    record[230:234] = EMPTY_CSTRING
    record[236:240] = EMPTY_CSTRING
    pack_into("<7d", record, 264, -1., -1., -1., 1., 1., 1., -2.)
    half_span = .010 * 4
    pack_into("<4d", record, 320, x - half_span, y - half_span, x + half_span, y + half_span)
    pack_into("<i8xid", record, 352, -1, -1, 1.)
    record[376:380] = EMPTY_CSTRING
    pack_into("<IIH", record, 380, 7, 1, terminal_ref)
    if owner_alias is None:
        return bytes(record)
    return pack("<H", owner_alias) + record[len(DECLARATION):]
