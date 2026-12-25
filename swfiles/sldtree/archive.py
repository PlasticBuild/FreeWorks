# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read names, class declarations, and scalars from ResolvedFeatures bytes.

The settled byte layouts are ported from cadmpeg's Apache-2.0
``resolved_features/names.rs`` and ``resolved_features/scalars.rs`` readers.
Malformed or truncated candidates are skipped.
"""

import math
import struct
import unicodedata

from .model import NameRecord, ScalarRecord
from .tree_places import with_tree_places

__all__ = ["read_names", "read_scalars", "read_classes"]

_CLASS_MARKER = b"\xff\xff\x01\x00"
_DEFAULT_NAME_MARKER = b"\x04\x80\xff\xfe\xff"
_STRING_PREFIX = b"\xff\xfe\xff"
_SCALAR_HEADER = bytes.fromhex(
    "00 00 00 00 00 00 00 40 ff ff ff ff 00 00 00 00 "
    "ff fe ff 00 00 00"
)
_COMPACT_SCALAR_HEADER = bytes.fromhex(
    "00 00 00 00 00 00 00 40 ff ff ff ff 00 00 00 00 00 00"
)
_VALUE_ONLY_SCALAR_HEADER = bytes.fromhex(
    "00 00 00 00 00 00 00 40 ff ff ff ff 00 00"
)
_LAYOUT_MARKER = b"\x01\x00\x00\x00\x02\x00"
_MAX_TEXT_UNITS = 128
_COUNT_OBJECT_ID_BOUND = 1 << 24


def _u8(payload: bytes, offset: int) -> int | None:
    if 0 <= offset < len(payload):
        return payload[offset]
    return None


def _u16(payload: bytes, offset: int) -> int | None:
    if offset < 0 or offset + 2 > len(payload):
        return None
    return struct.unpack_from("<H", payload, offset)[0]


def _u32(payload: bytes, offset: int) -> int | None:
    if offset < 0 or offset + 4 > len(payload):
        return None
    return struct.unpack_from("<I", payload, offset)[0]


def _finite_f64(payload: bytes, offset: int) -> float | None:
    if offset < 0 or offset + 8 > len(payload):
        return None
    value = struct.unpack_from("<d", payload, offset)[0]
    return value if math.isfinite(value) else None


def _marker_offsets(payload: bytes, marker: bytes):
    cursor = 0
    while True:
        offset = payload.find(marker, cursor)
        if offset < 0:
            return
        yield offset
        cursor = offset + 1


def _is_class_token(token: int) -> bool:
    return bool(token & 0x8000) and token != 0xFFFF


def _name_class_token(payload: bytes) -> int | None:
    """Find the first declaration immediately followed by a name object."""

    for offset in _marker_offsets(payload, _CLASS_MARKER):
        length = _u16(payload, offset + 4)
        if length is None or not 1 <= length <= _MAX_TEXT_UNITS:
            continue
        start = offset + 6
        end = start + length
        if end > len(payload):
            continue
        if not all(0x21 <= byte <= 0x7E for byte in payload[start:end]):
            continue
        token = _u16(payload, end)
        if token is None or not _is_class_token(token):
            continue
        if payload[end + 2:end + 5] != _STRING_PREFIX:
            continue
        units = _u8(payload, end + 5)
        if units is not None and 1 <= units <= _MAX_TEXT_UNITS:
            return token
    return None


def _object_id(payload: bytes, offset: int) -> int | None:
    value = _u32(payload, offset)
    if value is None or value in (0, 0xFFFFFFFF):
        return None
    return value


def read_names(payload: bytes) -> list[NameRecord]:
    """Return valid UTF-16LE object names in payload order.

    The repeated name-class token is discovered from the first suitable class
    declaration. If none exists, the settled default token ``0x8004`` is used.
    """

    token = _name_class_token(payload)
    marker = (
        _DEFAULT_NAME_MARKER
        if token is None
        else token.to_bytes(2, "little") + _STRING_PREFIX
    )
    records = []
    for offset in _marker_offsets(payload, marker):
        units = _u8(payload, offset + len(marker))
        if units is None or not 1 <= units <= _MAX_TEXT_UNITS:
            continue
        start = offset + len(marker) + 1
        end = start + units * 2
        if end > len(payload):
            continue
        try:
            value = payload[start:end].decode("utf-16-le", "strict")
        except UnicodeDecodeError:
            continue
        if any(unicodedata.category(character) == "Cc" for character in value):
            continue
        records.append(NameRecord(offset, value, _object_id(payload, end + 8)))
    return with_tree_places(payload, records)


def read_classes(payload: bytes) -> list[tuple[int, str]]:
    """Return ``(offset, name)`` for each valid ASCII class declaration."""

    records = []
    for offset in _marker_offsets(payload, _CLASS_MARKER):
        length = _u16(payload, offset + 4)
        if length is None or not 1 <= length <= _MAX_TEXT_UNITS:
            continue
        start = offset + 6
        end = start + length
        if end > len(payload):
            continue
        raw = payload[start:end]
        if not all(
            0x30 <= byte <= 0x39
            or 0x41 <= byte <= 0x5A
            or 0x61 <= byte <= 0x7A
            or byte in (0x2D, 0x5F)
            for byte in raw
        ):
            continue
        records.append((offset, raw.decode("ascii")))
    return records


def _name_header_end(payload: bytes, name_offset: int) -> int | None:
    if name_offset < 0:
        return None
    units = _u8(payload, name_offset + 5)
    if units is None:
        return None
    return name_offset + 6 + units * 2


def _count_trailer(payload: bytes, offset: int) -> bool:
    object_id = _u32(payload, offset + 3)
    return (
        payload[offset:offset + 3] == b"\x00\x00\x00"
        and object_id is not None
        and 0 < object_id < _COUNT_OBJECT_ID_BOUND
    )


def _shifted_value_only_scalar_trailer(payload: bytes, offset: int) -> bool:
    role = _u8(payload, offset + 27)
    return (
        payload[offset:offset + 3] == b"\x00\x00\x00"
        and payload[offset + 7:offset + 21] == b"\x00" * 14
        and payload[offset + 21:offset + 27] == _LAYOUT_MARKER
        and role is not None
        and role <= 1
        and payload[offset + 28:offset + 35] == b"\x00" * 7
    )


def _shifted_value_only_scalar_layout(payload: bytes, offset: int) -> bool:
    if not _shifted_value_only_scalar_trailer(payload, offset):
        return False
    cell = payload[offset + 35:offset + 47]
    return (
        len(cell) == 12
        and cell[:2] not in (b"\x00\x00", b"\xff\xff")
        and cell[4:8] == b"\xff" * 4
        and cell[8:12] == b"\x00" * 4
    )


def _compact_scalar_layout(payload: bytes, offset: int) -> bool:
    return (
        not _shifted_value_only_scalar_layout(payload, offset)
        and payload[offset:offset + 3] == b"\x00\x00\x00"
        and payload[offset + 7:offset + 21] == b"\x00" * 14
        and payload[offset + 21:offset + 27] == _LAYOUT_MARKER
        and payload[offset + 28:offset + 35] == b"\x00" * 7
        and payload[offset + 39:offset + 43] == b"\xff" * 4
        and payload[offset + 47:offset + 51] == b"\xff" * 4
    )


def _class_reference_trailer(payload: bytes, offset: int) -> bool:
    if _u8(payload, offset) != 0:
        return False
    token = _u16(payload, offset + 1)
    return (
        token is not None
        and _is_class_token(token)
        or payload[offset + 1:offset + 5] == _CLASS_MARKER
    )


def _value_only_value_offset(payload: bytes, header_end: int) -> int:
    value = header_end + 4
    trailer = header_end + 12
    padded = (
        payload[header_end:value] == b"\x00" * 4
        and not _count_trailer(payload, value)
        and _finite_f64(payload, value) is not None
        and (
            _count_trailer(payload, trailer)
            and not _shifted_value_only_scalar_trailer(payload, trailer)
            or _class_reference_trailer(payload, trailer)
        )
    )
    return value if padded else header_end


def _scalar_value_offset(payload: bytes, name_offset: int) -> int | None:
    header_end = _name_header_end(payload, name_offset)
    if header_end is None:
        return None

    value = header_end + len(_SCALAR_HEADER)
    if payload[header_end:value] == _SCALAR_HEADER:
        return value

    compact_value = header_end + len(_COMPACT_SCALAR_HEADER)
    if (
        payload[header_end:compact_value] == _COMPACT_SCALAR_HEADER
        and _compact_scalar_layout(payload, compact_value + 8)
    ):
        return compact_value

    value_only = header_end + len(_VALUE_ONLY_SCALAR_HEADER)
    if payload[header_end:value_only] != _VALUE_ONLY_SCALAR_HEADER:
        return None

    shifted_value = value_only + 4
    if (
        payload[value_only:shifted_value] == b"\x00" * 4
        and _finite_f64(payload, shifted_value) is not None
        and _shifted_value_only_scalar_trailer(payload, shifted_value + 8)
    ):
        return shifted_value
    return _value_only_value_offset(payload, value_only)


def circle_diameter_state(payload: bytes, value_offset: int) -> int | None:
    """Return the live or retired state of a typed circular diameter operand."""
    state = payload[value_offset + 37:value_offset + 38]
    operand = payload[value_offset + 43:value_offset + 45]
    result = payload[value_offset + 55:value_offset + 57]
    if (state in (b"\0", b"\x01")
            and payload[value_offset + 29:value_offset + 37] == bytes.fromhex("00000f0000000200")
            and payload[value_offset + 38:value_offset + 43] == bytes(5)
            and (operand, result) in ((b"\xbd\x80", b"\xc5\x80"), (b"\xc0\x80", b"\xc8\x80"),
                                      (b"\xc1\x80", b"\xc9\x80"), (b"\xc3\x80", b"\xcb\x80"))
            and payload[value_offset + 47:value_offset + 55] == b"\xff\xff\xff\xff\0\0\0\0"
            and payload[value_offset + 57:value_offset + 61] == b"\x7f\x77\xfe\xff"):
        return state[0]
    return None


def read_scalars(
    payload: bytes, names: list[NameRecord], *, sw_version: int | None = None
) -> list[ScalarRecord]:
    """Return finite named f64 scalars in the order of ``names``.

    Standard, compact, value-only, and padded/shifted value-only headers are
    recognized. Scalar offsets point at the f64, and object IDs come from the
    scalar trailer at value offset + 11.
    """

    records = []
    for name in names:
        value_offset = _scalar_value_offset(payload, name.offset)
        if value_offset is None:
            continue
        value = _finite_f64(payload, value_offset)
        if value is None:
            continue
        object_id = _u32(payload, value_offset + 11)
        if object_id is None:
            continue
        radial_driving = _radial_driving(payload, name, value_offset, sw_version)
        axis, linear_driving = _linear_constraint(payload, value_offset)
        retired = sw_version == 17000 and circle_diameter_state(payload, value_offset) == 1
        records.append(ScalarRecord(value_offset, name.offset, value, object_id, radial_driving, axis,
                                    linear_driving, retired))
    return records


def has_outer_dimension_cache(payload: bytes) -> bool:
    """Recognize the hidden Sketch1 datum that introduces the short aliases."""
    prefix = b'\x04\x80\xff\xfe\xff'
    sketch = prefix + b'\x07' + 'Sketch1'.encode('utf-16-le')
    boss = prefix + b'\x0d' + 'Boss-Extrude1'.encode('utf-16-le')
    start = payload.find(sketch)
    end = payload.find(boss, start + len(sketch)) if start >= 0 else -1
    if end < 0:
        return False
    circle = payload.find(b'\xff\xff\x01\0\x0b\0sgCircleDim', start, end)
    return (circle >= 0 and circle + 150 < end and
            payload.startswith(b'\xff\xff\x01\0\x13\0moLengthParameter_c', circle + 21) and
            payload.startswith(b'\xff\xff\x01\0\x0b\0sgEntHandle', circle + 133) and
            _u32(payload, circle + 89) == 52)


def _radial_driving(payload: bytes, name: NameRecord, value: int, sw_version: int | None = None) -> bool | None:
    """Recognize the measured single-circle radial D1 record layouts."""
    if name.value != "D1":
        return None
    if payload[value + 30:value + 38] == b"\0\x0f\0\0\0\x02\0\0":
        return _legacy_diameter_driving(payload, value)
    if payload[value + 30:value + 38] != bytes.fromhex("00 03 00 00 00 02 00 00"):
        return None
    radial_class = b"\xff\xff\x01\x00\x14\x00moDisplayRadialDim_c"
    compact_handle = (b"\xff\xff\x01\0\x15\0moSkDimHandleRadial_c" + bytes(42) + b"\xff" * 16
                      + bytes(35) + b"\xff" * 4 + bytes(6))
    compact_driving = b"\x04\0\x02\0\x03\0\x02\0"
    if (191 <= value < len(payload) - 1852 and
            payload[value - 51:value - 32] == b"moLengthParameter_c" and
            payload.startswith(radial_class, value + 250)):
        state = tuple(payload[value + delta] for delta in (-191, -189, 29, 1182, 1852))
        return {(4, 2, 0, 4, 2): True, (5, 1, 1, 19, 1): False}.get(state)
    if (55 <= value < len(payload) - 1076 and
            payload.startswith(b"\xff\xff\x01\0\x0b\0sgCircleDim\0\0\0\0\x0b\x81\x04\x80", value - 55) and
            payload.startswith(b"\xff\xff\x01\0\x0b\0sgEntHandle", value + 55) and
            payload.startswith(radial_class, value + 144)):
        if sw_version in (15000, 16000) and _u32(payload, value + 11) == 51:
            # Earlier patterned-cut saves omit the modern radial handle's version word.
            if payload.startswith(compact_handle, value + 726):
                if payload[value + 29] == 0 and payload.startswith(compact_driving, value + 1072):
                    return True
                return None
        return {(0, 4): True, (1, 19): False}.get((payload[value + 29], payload[value + 1076]))
    # A native Sketch1 circle resize stores the two sketch class declarations
    # upstream. The existing Sketch2 driver then refers to them by short aliases.
    if (40 <= value < len(payload) - 1061 and _u32(payload, value + 11) == 51 and
            payload.startswith(b"\xd8\x80\0\0\0\0\xda\x80\x04\x80", value - 40) and
            payload.startswith(b"\xde\x80\x7f\x77", value + 55) and
            payload.startswith(radial_class, value + 129) and
            has_outer_dimension_cache(payload) and payload[value + 29] == 0):
        if sw_version in (15000, 16000) and payload.startswith(compact_handle, value + 711):
            return True if payload.startswith(compact_driving, value + 1057) else None
        if payload[value + 1061] == 4:
            return True
    return None


def _legacy_diameter_driving(payload: bytes, value: int) -> bool | None:
    """Read the repeated diameter driver and display record in a legacy sketch."""
    if (
        value < 40
        or payload[value - 40:value - 32] != b"\x43\x81\0\0\0\0\xfb\x80"
        or payload[value + 55:value + 67] != b"\x48\x81\x7f\x77\xfe" + b"\xff" * 7
        or not payload.startswith(b"\xff\xfe\xff\x0a" + "<MOD-DIAM>".encode("utf-16-le"), value + 1157)
        or not payload.startswith(b"\x08\0\0\0\x10\0\0\0\x01\0\0\0\x02\0\0\0", value + 1475)
    ):
        return None
    diameter = payload[value:value + 8]
    if payload[value + 1233:value + 1241] != diameter or payload[value + 1491:value + 1507] != diameter * 2:
        return None
    state = payload[value + 29], payload[value + 1379:value + 1387]
    return {
        (0, b"\x04\0\x02\0\x03\0\x02\0"): True,
        (1, b"\x13\0\x02\0\x03\0\x02\0"): False,
    }.get(state)


def _linear_constraint(payload: bytes, value: int) -> tuple[str | None, bool | None]:
    """Decode the measured point-to-point horizontal and vertical parameter records."""
    if payload[value + 30:value + 38] != bytes.fromhex("00 01 00 00 00 02 00 00"):
        return None, None
    code = payload[value + 29]
    if code not in (0, 1):
        return None, None
    for axis, name, distance in (("x", b"sgPntPntHorDist", 59), ("y", b"sgPntPntVertDist", 83)):
        tag = b"\xff\xff\x01\x00" + bytes((len(name), 0)) + name
        if value >= distance and payload.startswith(tag, value - distance):
            return axis, code == 0
    return None, None
