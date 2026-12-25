# SPDX-License-Identifier: LGPL-2.1-or-later
"""Conservative readers for native extrusion and revolution settings.

The compact end-spec, inline operation, extrusion-start and revolution-turn
layouts are ported from cadmpeg (Apache-2.0), particularly
``resolved_features/operations.rs``, ``terminations.rs``,
``extrusion_start.rs``, ``turn_sense.rs`` and ``docs/layouts/sldprt.toml``.
This module is independent of cadmpeg and uses only the Python standard
library.  Native scalar lengths are metres; returned depths and start offsets
are millimetres.
"""

from __future__ import annotations

from math import hypot, isclose, isfinite, tau
import re
import struct

from .thin_revolve import OWNER as THIN_REVOLVE, read_thin_revolve
from .thin_wall import OWNERS as THIN_WALLS, read_wall
from .archive import read_classes, read_scalars
from .model import NameRecord, error as diagnostic
from . import sketch_markers
from .sketch_markers import construction_line_point_records
from .revolve_sides import RevolveSidesConflict, read_second_angle
from .stock_axis import StockAxisConflict, has_stock_axis_frame, read_stock_axis
from .turn_axis import read_turn_axis

__all__ = ["read_operation_properties"]

_CLASS_MARKER = b"\xff\xff\x01\x00"
_STRING_PREFIX = b"\xff\xfe\xff"
_END_SPEC_DECLARATION = b"\xff\xff\x01\x00\x0b\x00moEndSpec_c"
_DIMENSION_DECLARATION = b"\xff\xff\x01\x00\x16\x00moDisplayDistanceDim_c"
_FROM_END_DECLARATION = b"\xff\xff\x01\x00\x0f\x00moFromEndSpec_c"
_POINT_DECLARATION = b"\xff\xff\x01\x00\x0c\x00moPointRef_w"
_ENDPOINT_DECLARATION = b"\xff\xff\x01\x00\x0f\x00moEndPointRef_w"
_EDGE_DECLARATION = b"\xff\xff\x01\x00\x0c\x00moCompEdge_c"
_SU_OB_LIST_DECLARATION = b"\xff\xff\x01\x00\x08\x00suObList"
_BLOCK_HEADER = bytes.fromhex("00 00 01 00 00 01 00 00")
_REFERENCE_MARKER = bytes.fromhex(
    "7d c3 94 25 ad 49 b2 54 7d c3 94 25 ad 49 b2 54"
)
_ZERO4 = b"\x00" * 4
_FF4 = b"\xff" * 4
_NEG_ONE_F32 = b"\x00\x00\x80\xbf"
_EXTRUSION_CLASSES = {"moExtrusion_c", "moICE_c", "moCut_c", "moBossThin_c", "moCutThin_c"}
_REVOLUTION_CLASSES = {"moRevolution_c", "moRevCut_c"}
_ANGLE_DIM = b"\xff\xff\x01\0\x0a\0AngleDim_c"
_ANGLE_PARAMETER = b"\xff\xff\x01\0\x12\0moAngleParameter_c"


def _u16(payload: bytes, offset: int) -> int | None:
    if offset < 0 or offset + 2 > len(payload):
        return None
    return struct.unpack_from("<H", payload, offset)[0]


def _u32(payload: bytes, offset: int) -> int | None:
    if offset < 0 or offset + 4 > len(payload):
        return None
    return struct.unpack_from("<I", payload, offset)[0]


def _f64(payload: bytes, offset: int) -> float | None:
    if offset < 0 or offset + 8 > len(payload):
        return None
    value = struct.unpack_from("<d", payload, offset)[0]
    return value if value == value and abs(value) != float("inf") else None


def _is_class_token(token: int | None) -> bool:
    return token is not None and bool(token & 0x8000) and token != 0xFFFF


def _name_trailer(payload: bytes, name: NameRecord) -> int | None:
    """Validate a supplied name record and return its immediate trailer."""

    try:
        encoded = name.value.encode("utf-16-le", "strict")
    except (AttributeError, UnicodeEncodeError):
        return None
    units = len(encoded) // 2
    offset = name.offset
    if (
        not isinstance(offset, int)
        or offset < 0
        or units > 0xFF
        or offset + 6 + len(encoded) > len(payload)
        or not _is_class_token(_u16(payload, offset))
        or payload[offset + 2:offset + 5] != _STRING_PREFIX
        or payload[offset + 5] != units
        or payload[offset + 6:offset + 6 + len(encoded)] != encoded
    ):
        return None
    return offset + 6 + len(encoded)


def _complete_compact_operation_trailer(payload: bytes, trailer: int) -> bool:
    reference = _u16(payload, trailer + 20)
    return (
        _u16(payload, trailer + 18) == 1
        and reference is not None
        and 1 <= reference < 0x7FFF
        and payload[trailer + 22:trailer + 34] == b"\x00" * 12
        and _u16(payload, trailer + 34) not in (None, 0)
        and payload[trailer + 36:trailer + 40] == _ZERO4
    )


def _complete_long_zero_operation_trailer(payload: bytes, trailer: int) -> bool:
    return (
        payload[trailer + 16:trailer + 22] == b"\x00" * 6
        and _u16(payload, trailer + 22) == 1
        and _u16(payload, trailer + 24) not in (None, 0)
        and _u32(payload, trailer + 26) not in (None, 0xFFFFFFFF)
        and payload[trailer + 30:trailer + 42] == b"\x00" * 12
        and _u16(payload, trailer + 42) not in (None, 0)
    )


def _sparse_operation_suffix(payload: bytes, trailer: int) -> bool:
    suffix = payload[trailer + 16:trailer + 40]
    if len(suffix) != 24:
        return False
    common = (
        suffix[:6] == b"\x00" * 6
        and suffix[6:8] == b"\x01\x00"
        and suffix[8:10] != b"\x00\x00"
        and suffix[10:14] != _FF4
        and suffix[14:22] in (b"\x00" * 8, b"\x01\x00\x00\x00\x00\x00\x00\x00")
        and suffix[22:24] != b"\x00\x00"
    )
    continuation = (
        suffix[:4] == _ZERO4
        and _u16(suffix, 4) in (0x00B2, 0x00B3)
        and suffix[6:8] == b"\x01\x00"
        and suffix[8:12] != _ZERO4
        and suffix[12:22] == b"\x00" * 10
        and suffix[22:24] != b"\x00\x00"
    )
    compact = (
        suffix[:4] == b"\x00\x00\x01\x00"
        and suffix[4:8] != _ZERO4
        and suffix[8:18] == b"\x00" * 10
        and suffix[18:20] != b"\x00\x00"
        and suffix[20:24] == _ZERO4
    )
    return common or continuation or compact


def _boundary_operation_trailer(
    payload: bytes, name_offset: int, trailer: int
) -> bool:
    name_token = payload[name_offset:name_offset + 2]
    if len(name_token) != 2:
        return False

    def next_object_at(start: int) -> bool:
        return (
            _is_class_token(_u16(payload, start))
            and payload[start + 2:start + 4] == name_token
            and payload[start + 4:start + 7] == _STRING_PREFIX
        )

    wide = (
        payload[trailer + 16:trailer + 22] == b"\x00" * 6
        and _u16(payload, trailer + 22) == 1
        and next_object_at(trailer + 24)
    )
    narrow = (
        payload[trailer + 16:trailer + 18] == b"\x00\x00"
        and _u16(payload, trailer + 18) == 1
        and next_object_at(trailer + 20)
    )
    return wide or narrow


def _inline_operation(
    payload: bytes,
    name: NameRecord,
    direct_class: str | None,
) -> tuple[str | None, str | None]:
    trailer = _name_trailer(payload, name)
    if trailer is None or name.object_id is None:
        return None, None
    header = payload[trailer:trailer + 19]
    if len(header) != 19 or header[:4] != _ZERO4:
        return None, None
    family = _u16(header, 4)
    operation = header[6]
    identified = (
        family in (0x0140, 0x01CA)
        and _u32(header, 8) == name.object_id
        and header[12:16] == _ZERO4
    )
    if not identified:
        return None, None
    terminated = (
        header[16:19] == _STRING_PREFIX
        or _sparse_operation_suffix(payload, trailer)
        or _complete_compact_operation_trailer(payload, trailer)
        or _complete_long_zero_operation_trailer(payload, trailer)
        or _boundary_operation_trailer(payload, name.offset, trailer)
    )
    if not terminated or operation not in (0, 2):
        return None, "inline operation trailer is incomplete or unsupported"
    if family == 0x0140 and operation == 0:
        if direct_class in {"moExtrusion_c", "moICE_c", "moBossThin_c"}:
            return "join", None
        if (
            _complete_compact_operation_trailer(payload, trailer)
            and _u16(payload, trailer + 16) != 0
        ):
            return None, "inline join has a nonzero compact continuation word"
        return "join", None
    if family == 0x01CA:
        return "cut", None
    return None, f"unsupported inline operation family 0x{family:04x}"


def _consistent_code(candidates: list[int], padding_declared: bool) -> int | None:
    if not candidates:
        return None
    if not padding_declared and any(code != candidates[0] for code in candidates[1:]):
        return None
    return candidates[0]


def _form_operation(
    payload: bytes,
    name: NameRecord,
    direct_class: str | None,
    classes: list[tuple[int, str]],
    sw_version: int | None,
) -> str | None:
    if direct_class is None:
        return None
    declaration = next(
        (
            offset
            for offset, class_name in classes
            if class_name == direct_class
            and offset + 6 + len(class_name) == name.offset
        ),
        None,
    )
    if declaration is None:
        return None
    if payload[declaration - 4:declaration] == _FF4:
        code: int | None = 0xFFFFFFFF
    else:
        padding_declared = sw_version is not None
        expected_padding = 8 if sw_version is not None and sw_version >= 12000 else 4
        candidates = []
        for padding in (8, 4):
            if padding_declared and padding != expected_padding:
                continue
            code_offset = declaration - 4 - padding
            if code_offset < 0 or payload[code_offset + 4:declaration] != b"\x00" * padding:
                continue
            candidate = _u32(payload, code_offset)
            if candidate is not None:
                candidates.append(candidate)
        code = _consistent_code(candidates, padding_declared)
    if code is None:
        return None
    if direct_class == "moRevolution_c":
        return "join" if code == 8 else None
    if direct_class == "moRevCut_c":
        return "cut"
    if direct_class == "moExtrusion_c" and code in (1, 3, 4, 82):
        return "join"
    if direct_class == "moICE_c":
        if code in (3, 6, 21, 0x3EE4F8B5):
            return "join"
        if code in (0, 1, 2, 5, 7, 10, 14, 15, 22993):
            return "cut"
    if code == 3 and direct_class in _EXTRUSION_CLASSES:
        return "join"
    return None


def _end_spec_identity(payload: bytes, offset: int) -> bool:
    return (
        _is_class_token(_u16(payload, offset))
        or payload[offset - 15:offset + 2] == _END_SPEC_DECLARATION
    )


def _end_spec_header(
    payload: bytes, offset: int, code: int | None = None
) -> tuple[int, bool, int] | None:
    # (speed r1) the two byte tests of the check below first: most offsets fail them, before five reads
    if payload[offset + 2:offset + 4] != b"\x00\x00" or payload[offset + 16:offset + 18] != b"\x00\x00":
        return None
    first_code = _u32(payload, offset + 18)
    directions = _u32(payload, offset + 4)
    boolean_word = _u32(payload, offset + 8)
    reversal = _u32(payload, offset + 12)
    second_code = _u32(payload, offset + 22)
    if not (
        _end_spec_identity(payload, offset)
        and payload[offset + 2:offset + 4] == b"\x00\x00"
        and directions in (0, 1)
        and boolean_word in (0, 1)
        and reversal in (0, 1)
        and payload[offset + 16:offset + 18] == b"\x00\x00"
        and first_code is not None
        and (code is None or first_code == code)
        and second_code is not None
    ):
        return None
    return directions, reversal == 1, second_code


def _dimension_child(payload: bytes, child: int, flags: tuple[int, ...] = (0, 0x40)) -> int | None:
    if payload[child:child + len(_DIMENSION_DECLARATION)] == _DIMENSION_DECLARATION:
        block = child + len(_DIMENSION_DECLARATION)
    elif (
        0 <= child + 1 < len(payload)
        and payload[child + 1] & 0x80
        and payload[child + 1] != 0xFF
    ):
        block = child + 2
    else:
        return None
    fixed = payload[block:block + 16]
    fixed_valid = len(fixed) == 16 and all(
        (index == 8 and byte in flags)
        or (index == 9 and (byte == 0 or byte & 0x07 == 0))
        or (index not in (8, 9) and byte == 0)
        for index, byte in enumerate(fixed)
    )
    stored_f32 = payload[block + 29:block + 33]
    if (
        fixed_valid
        and payload[block + 16:block + 20] == b"\xff\xff\x00\x00"
        and payload[block + 20:block + 21] in (b"\x01", b"\x03")
        and payload[block + 21:block + 25] == _FF4
        and payload[block + 25:block + 29] == _ZERO4
        and (stored_f32 == _NEG_ONE_F32 or stored_f32 == _ZERO4)
    ):
        return block + 33
    return None


def _second_direction_code(payload: bytes, offset: int) -> int | None:
    code = _u32(payload, offset + 22)
    return code if code in (0, 1, 2, 3, 4, 5, 6, 9) else None


def _traversal_follow_on(payload: bytes, offset: int) -> bool:
    word = payload[offset:offset + 4]
    if len(word) != 4:
        return False
    if (
        word == _ZERO4
        or (word[1] & 0x80 and word[2:4] == b"\x00\x00")
        or word == b"\xff\xff\x01\x00"
    ):
        return True
    return (
        bool(word[1] & 0x80)
        and _u32(payload, offset + 2) == 5
        and _dimension_child(payload, offset + 6) is not None
    )


def _traversal_body_from(payload: bytes, start: int) -> bool:
    return (
        payload[start:start + 4] == b"\x01\x00\x00\x01"
        and payload[start + 4:start + 60] == b"\x00" * 56
        and payload[start + 60:start + 64] in (b"\x00\x00\x01\x00", b"\x01\x00\x00\x00")
        and payload[start + 64:start + 70] == b"\x00" * 6
        and _traversal_follow_on(payload, start + 70)
    )


def _traversal_tail(payload: bytes, offset: int) -> bool:
    return (
        payload[offset + 26:offset + 30] == _ZERO4
        and _traversal_body_from(payload, offset + 30)
    )


def _legacy_traversal_tail(payload: bytes, offset: int, end: int) -> bool:
    """Read the alternate through-all record with populated traversal words."""
    traversal = (
        _ZERO4 + b"\x01\x00\x00\x01" + bytes(18)
        + struct.pack("<4I", 1, 1, 1, 1) + bytes(24)
        + struct.pack("<I", 1) + bytes(8)
    )
    return (
        offset + 127 <= end
        and payload[offset + 26:offset + 104] == traversal
        and _is_class_token(_u16(payload, offset + 104))
        and payload[offset + 106:offset + 127] == bytes(20) + b"\x01"
    )


def _through_end(payload: bytes, offset: int) -> dict[str, object] | None:
    """The end of a Through All or Through Next whose traversal words are filled in another way than the two forms above
    know (gear- caddy.sldprt has ten of them, base plate.sldprt five, AX-122A.SLDPRT Boss-Extrude2). The header has to be
    complete, and each of the six words 0 or 1."""
    header = _end_spec_header(payload, offset)
    if (
        header is None
        or payload[offset + 26:offset + 34] != _ZERO4 + b"\x01\x00\x00\x01"
        or any(payload[offset + 34:offset + 44])
        or len(payload) < offset + 68
        or any(word > 1 for word in struct.unpack_from("<6I", payload, offset + 44))
    ):
        return None
    directions, reversed_, second_code = header
    kind = {
        (1, 1, 0): "through_all", (1, 0, 1): "through_all_both", (2, 1, 0): "through_next",
    }.get((_u32(payload, offset + 18), directions, second_code))
    if kind is None:
        return None
    value: dict[str, object] = {"end": kind, "both_directions": directions == 0}
    if directions:
        value["reverse"] = reversed_
    if _u32(payload, offset + 8) == 1:
        value["flip_side_to_cut"] = True
    return value


def _dimensioned_traversal(payload: bytes, offset: int) -> bool:
    return (
        payload[offset + 26:offset + 30] == _ZERO4
        and payload[offset + 30:offset + 34] == b"\x01\x00\x00\x01"
        and payload[offset + 34:offset + 44] == b"\x00" * 10
        and _u32(payload, offset + 44) == 1
        and payload[offset + 48:offset + 68] == b"\x00" * 20
        and _dimension_child(payload, offset + 68) is not None
    )


def _reference_frame(payload: bytes, marker: int) -> int | None:
    count = _u32(payload, marker - 12)
    selector = payload[marker - 8:marker - 4]
    if (
        count is None
        or not 1 <= count <= 64
        or payload[marker:marker + 16] != _REFERENCE_MARKER
        or len(selector) != 4
        or selector[1] not in (2, 3)
        or selector[2:4] != b"\x00\x00"
        or payload[marker + 16:marker + 18] != b"\x00\x00"
    ):
        return None
    return count


def _reference_entry(payload: bytes, offset: int) -> bool:
    instance = payload[offset:offset + 4]
    return (
        len(instance) == 4
        and instance[:2] not in (b"\x00\x00", b"\xff\xff")
        and instance[2:4] == b"\x00\x00"
        and payload[offset + 4:offset + 6] != b"\x00\x00"
        and len(payload[offset + 4:offset + 20]) == 16
    )


def _reference_path_at(payload: bytes, marker: int, end: int) -> bool:
    """Validate the compact counted path grammar used by point references."""

    if marker < 12 or marker + 18 > end:
        return False
    count = _reference_frame(payload, marker)
    if count is None:
        return False

    def entry_at(offset: int) -> bool:
        return offset + 20 <= end and _reference_entry(payload, offset)

    cursor = marker + 18
    if (
        entry_at(cursor)
        and entry_at(cursor + 16)
        and payload[cursor + 20:cursor + 32] == payload[cursor + 4:cursor + 16]
    ):
        cursor += 16
    entries = 0
    while entries < count and cursor < end:
        ordinal = _u16(payload, cursor)
        ordinal_gap = (
            ordinal is not None
            and ordinal != 0
            and ordinal & 0x8000 == 0
            and payload[cursor + 2:cursor + 4] == b"\x00\x00"
            and entry_at(cursor + 4)
        )
        if ordinal_gap:
            cursor += 4
            continue
        if entry_at(cursor):
            entries += 1
            cursor += 20
            continue
        gap = None
        for candidate in (4, 8):
            filler = payload[cursor:cursor + candidate]
            filler_ok = (
                candidate == 4 and filler in (_ZERO4, b"\xa0\x86\x01\x00")
            ) or (
                candidate == 8
                and filler in (
                    b"\x00" * 8,
                    _FF4 + _ZERO4,
                    b"\xa0\x86\x01\x00" + _ZERO4,
                    b"\x01\x00\x00\x00" + _ZERO4,
                )
            )
            if filler_ok and entry_at(cursor + candidate):
                gap = candidate
                break
        if gap is None:
            break
        cursor += gap
    return entries > 0


def _point_body_at(payload: bytes, body: int) -> bool:
    return (
        0 <= body + 1 < len(payload)
        and bool(payload[body + 1] & 0x80)
        and payload[body + 2:body + 4] in (b"\xa9\x80", b"\x2b\x80")
        and payload[body + 4:body + 9] == b"\x02\x00\x00\x00\x00"
    )


def _to_vertex_reference(
    payload: bytes, offset: int, end: int
) -> tuple[str, int, int | None] | None:
    if (
        _end_spec_header(payload, offset, 3) is None
        or _end_spec_header(payload, offset, 3)[0] != 1
        or payload[offset + 22:offset + 30] != b"\x00" * 8
    ):
        return None
    child = offset + 30
    kind = None
    if (
        payload[child:child + len(_POINT_DECLARATION)] == _POINT_DECLARATION
        and _point_body_at(payload, child + len(_POINT_DECLARATION))
    ) or _point_body_at(payload, child):
        kind = "point-ref"
    elif payload[child:child + len(_ENDPOINT_DECLARATION)] == _ENDPOINT_DECLARATION:
        inner = child + len(_ENDPOINT_DECLARATION)
        body = inner + len(_EDGE_DECLARATION)
        if (
            payload[inner:inner + len(_EDGE_DECLARATION)] == _EDGE_DECLARATION
            and 0 <= body + 1 < len(payload)
            and payload[body + 1] & 0x80
            and payload[body + 2:body + 7] == b"\x02\x00\x00\x00\x40"
        ):
            kind = "edge-endpoint-ref"
    if kind is None:
        return None
    markers = [
        marker
        for marker in range(child, end)
        if _reference_path_at(payload, marker, end)
    ]
    if len(markers) != 1:
        return None
    marker = markers[0]
    selector = _u32(payload, marker - 4) if kind == "edge-endpoint-ref" else None
    return kind, marker, selector


def _decode_end_spec(
    payload: bytes, offset: int, end: int
) -> tuple[dict[str, object], str | None] | None:
    header = _end_spec_header(payload, offset)
    if header is None:
        return None
    directions, reversed_, second_code = header
    first_code = _u32(payload, offset + 18)
    if first_code not in (0, 1, 2, 3, 4, 5, 6, 7, 9, 11):
        return None
    common: dict[str, object] = {"both_directions": directions == 0}
    if first_code not in (6, 9):
        common["reverse"] = reversed_
    if _u32(payload, offset + 8) == 1:
        common["flip_side_to_cut"] = True

    if (
        _end_spec_header(payload, offset, 0) is not None
        and _end_spec_header(payload, offset, 0)[0] == 0
        and _dimension_child(payload, offset + 26) is not None
        and _second_direction_code(payload, offset) is not None
    ):
        value = dict(common)
        value["end"] = "blind"
        second = _second_direction_code(payload, offset)
        if second == 0:
            value["end2"] = "blind"
        elif second == 1:
            value["end2"] = "through_all"
        elif second == 2:  # swEndCondThroughNext ("up to next"), as sw_tree_export names code 2
            value["end2"] = "through_next"
        else:
            return value, f"unsupported second-direction termination code {second}"
        return value, None

    if (
        _end_spec_header(payload, offset, 0) is not None
        and _end_spec_header(payload, offset, 0)[0] == 1
        and (
            _dimension_child(payload, offset + 26) is not None
            or _dimension_child(payload, offset + 22) is not None
        )
    ):
        value = dict(common)
        value["end"] = "blind"
        return value, None

    if (
        _end_spec_header(payload, offset, 6) is not None
        and _second_direction_code(payload, offset) is not None
        # A Mid Plane depth's dimension can also carry flag 0x42 (SOLIDWORKS 2009 link_plunger)
        and _dimension_child(payload, offset + 26, (0, 0x40, 0x42)) is not None
    ):
        value = dict(common)
        value.update(end="mid_plane", both_directions=True)
        value.pop("reverse", None)
        return value, None

    through_all_both = (
        _end_spec_header(payload, offset, 1) is not None
        and _end_spec_header(payload, offset, 1)[0] == 0
        and second_code == 1
        and (_traversal_tail(payload, offset) or _legacy_traversal_tail(payload, offset, end))
    ) or (
        _end_spec_header(payload, offset, 9) is not None
        and second_code == 1
        and _dimension_child(payload, offset + 26) is not None
    )
    if through_all_both:
        value = dict(common)
        value.update(end="through_all_both", both_directions=True)
        value.pop("reverse", None)
        if first_code == 1 and _legacy_traversal_tail(payload, offset, end):
            value["flip_side_to_cut"] = _u32(payload, offset + 8) == 1
        return value, None

    if (
        first_code == 1
        and directions == 0
        and second_code == 0
        and offset + 63 <= end
        and payload[offset + 26:offset + 28] == b"\x00\x00"
        and (child_end := _dimension_child(payload, offset + 28)) is not None
        and child_end <= end
    ):
        return {**common, "end": "through_all", "end2": "blind"}, None

    if (
        _end_spec_header(payload, offset, 1) is not None
        and _end_spec_header(payload, offset, 1)[0] == 1
        and (
            _traversal_tail(payload, offset)
            or (second_code == 0 and _legacy_traversal_tail(payload, offset, end))
            or _dimensioned_traversal(payload, offset)
            or _dimension_child(payload, offset + 26) is not None
        )
    ):
        value = dict(common)
        value["end"] = "through_all"
        return value, None

    if (
        _end_spec_header(payload, offset, 2) is not None
        and _end_spec_header(payload, offset, 2)[0] == 1
        and _traversal_tail(payload, offset)
    ):
        value = dict(common)
        value["end"] = "through_next"
        return value, None

    if (
        first_code in (5, 7, 11)
        and directions == 1
        and second_code == 0
        and _dimension_child(payload, offset + 26, (0, 0x40, 0x42)) is not None
    ):
        # 11 (swEndCondUpToNext) keeps the depth of the blind end it had before: not a length of this end. So does 7
        # (swEndCondUpToBody, model mania 2006): where the body is the one it is joined to, that is the same end
        value = dict(common)
        value["end"] = "offset_from_surface" if first_code == 5 else "through_next"
        return value, None

    # one direction: the second end's code is what it had before, and is not used
    if first_code == 4 and directions == 1 and second_code in (0, 1, 2, 3, 4, 5, 6, 7, 9, 11):
        value = dict(common)
        value["end"] = "up_to_surface"
        return value, None

    if first_code == 3:
        reference = _to_vertex_reference(payload, offset, end)
        if reference is not None:
            kind, marker, selector = reference
            identity = f"sldprt:feature-input:{kind}:{marker}"
            if selector is not None:
                identity += f":{selector}"
            value = dict(common)
            value.update(end="up_to_vertex", vertex=identity)
            return value, None

    return None


def _object_pointer_at(payload: bytes, offset: int) -> bool:
    token = _u16(payload, offset)
    return _is_class_token(token) or token == 0xFFFF


def _object_after_block(payload: bytes, block: int) -> int | None:
    frame = payload[block:block + 76]
    if len(frame) != 76 or frame[:8] != _BLOCK_HEADER:
        return None
    if frame[8:72] == b"\x00" * 64 and _object_pointer_at(payload, block + 72):
        return block + 72
    word = _u32(payload, block + 64)
    if (
        frame[8:64] == b"\x00" * 56
        and word in (0, 1)
        and frame[68:72] == b"\x00" * 4
        and _object_pointer_at(payload, block + 72)
    ):
        return block + 72
    if (
        frame[8:64] == b"\x00" * 56
        and word in (0, 1)
        and frame[68:76] == b"\x00" * 8
        and _object_pointer_at(payload, block + 76)
    ):
        return block + 76
    return None


def _start_record_at(payload: bytes, block: int) -> tuple[int, int] | None:
    object_ = _object_after_block(payload, block)
    if object_ is None:
        return None
    if payload[object_:object_ + len(_FROM_END_DECLARATION)] == _FROM_END_DECLARATION:
        body = object_ + len(_FROM_END_DECLARATION)
    elif _is_class_token(_u16(payload, object_)):
        body = object_ + 2
    else:
        return None
    kind = _u32(payload, body)
    if kind == 0:
        return (0, body) if payload[body:body + 20] == b"\x00" * 20 else None
    if kind is not None and _object_pointer_at(payload, body + 4):
        return kind, body
    return None


def _first_start_scalar(payload: bytes, body: int, owner_end: int, scalars: list):
    owned = sorted(
        (
            scalar
            for scalar in scalars
            if body < scalar.name_offset < owner_end
            and body < scalar.offset < owner_end
        ),
        key=lambda scalar: scalar.name_offset,
    )
    if not owned:
        return None
    if len(owned) > 1 and owned[0].name_offset == owned[1].name_offset:
        return None
    return owned[0]


def _cstring_end(payload: bytes, offset: int, end: int) -> int | None:
    if (
        offset < 0
        or offset + 4 > end
        or payload[offset:offset + 3] != _STRING_PREFIX
    ):
        return None
    units = payload[offset + 3]
    header = 4
    if units == 0xFF:
        if offset + 6 > end:
            return None
        units = _u16(payload, offset + 4)
        header = 6
    if units is None:
        return None
    stop = offset + header + units * 2
    return stop if stop <= end else None


def _start_reverse(payload: bytes, scalar, owner_end: int) -> bool | None:
    value_offset = scalar.offset
    placement = value_offset + 31
    if (
        placement + 48 > owner_end
        or payload[value_offset + 8:value_offset + 11] != b"\x00" * 3
        or _u32(payload, value_offset + 11) != scalar.object_id
        or payload[value_offset + 15:placement] != b"\x00" * 16
    ):
        return None
    signed = _f64(payload, placement + 40)
    if (
        signed is None
        or signed == 0.0
        or signed not in (scalar.value, -scalar.value)
    ):
        return None
    witnesses = []
    cursor = placement + 84
    while cursor < owner_end:
        strings = payload.find(_STRING_PREFIX, cursor, owner_end)
        if strings < 0:
            break
        after = strings
        valid = True
        for _ in range(4):
            after = _cstring_end(payload, after, owner_end)
            if after is None:
                valid = False
                break
        if valid:
            closing = _cstring_end(payload, after + 262, owner_end)
            if closing is not None:
                closing = _cstring_end(payload, closing + 40, owner_end)
            if closing is not None and _f64(payload, strings - 33) == signed:
                witnesses.append(strings)
        cursor = strings + 1
    if len(witnesses) == 1:
        return signed < 0.0
    return None


def _turn_axis_sites(payload: bytes, start: int, end: int):
    """Return the unique turn flag and the number of complete turn blocks."""

    sites = []
    for block in range(start, end):
        if block + 9 > end:
            continue
        if (
            payload[block:block + 2] != b"\x00\x00"
            or payload[block + 2] not in (0, 1)
            or payload[block + 3:block + 5] != b"\x00\x00"
            or _u32(payload, block + 5) not in (0, 1)
        ):
            continue
        list_ = block + 9
        if payload[list_:list_ + len(_SU_OB_LIST_DECLARATION)] == _SU_OB_LIST_DECLARATION:
            list_end = list_ + len(_SU_OB_LIST_DECLARATION)
        elif _is_class_token(_u16(payload, list_)):
            list_end = list_ + 2
        else:
            continue
        axis = list_end + 10
        if (
            _u16(payload, list_end) == 0
            and _u32(payload, list_end + 2) in (3, 5)
            and (
                payload[axis:axis + 4] == _CLASS_MARKER
                or _is_class_token(_u16(payload, axis))
            )
        ):
            sites.append((payload[block + 2] == 1, axis))
    return sites


def _turn_sense(payload: bytes, start: int, end: int) -> tuple[bool | None, int]:
    sites = _turn_axis_sites(payload, start, end)
    return (sites[0][0] if len(sites) == 1 else None), len(sites)


def _owned_revolve_boss(payload, owner, end, scalars, turns, two_sided=False):
    """Resolve the named solid boss header and its one live angular driver (one per direction)."""
    trailer = _name_trailer(payload, owner)
    if turns != 1 or trailer is None or owner.object_id is None:
        return False
    header = struct.pack("<IIII", 0, 0x40000000, owner.object_id, 0) + b"\xff\xfe\xff\0"
    if not payload.startswith(header, trailer):
        return False
    start = payload.find(_ANGLE_DIM, trailer + len(header), end)
    if start < 0 or payload.find(_ANGLE_DIM, start + 1, end) >= 0:
        return False
    parameter = start + len(_ANGLE_DIM) + 4
    if _u32(payload, parameter - 4) not in (1, 2) or not payload.startswith(_ANGLE_PARAMETER, parameter):
        return False
    drivers = [row for row in scalars if trailer < row.name_offset < end and not row.retired]
    drivers.sort(key=lambda row: row.name_offset)
    return (len(drivers) == (2 if two_sided else 1) and drivers[0].name_offset == parameter + len(_ANGLE_PARAMETER)
            and all(0 < row.value <= tau + 1e-10 for row in drivers))


def _revolution_axis(payload, owner, end, names, classes, sw_version):
    """Read the 18000 direct sketch-handle axis with the versioned terminator."""
    axes = [at for at, name in classes if owner.offset < at < end and name == "moLineRef_w"]
    record_version = 18000
    if sw_version not in (None, record_version) or len(axes) != 1:
        return None
    start = axes[0]
    frame = payload[start:min(end, start + 325)]
    end_spec = b"\xff\xff\x01\x00\x0e\x00moRevEndSpec_c" + struct.pack("<I24x2d8x", 1, 0.01, 0.01)
    if len(frame) < 325 or frame[252:325] != b"\x00" + end_spec:
        return None
    component, unit = struct.unpack_from("<2H", frame, 17)
    owner_id, stamp, handle_type, entity = struct.unpack_from("<IIHH", frame, 104)
    if (not all(map(_is_class_token, (component, unit, handle_type))) or entity == 0xffff
            or not stamp or frame[21:104] != struct.pack("<H41x16s20xI", 2, b"\xff" * 16, record_version)
            or frame[116:124] != _FF4 + _ZERO4
            or not _u32(frame, 124) or frame[128:136] != struct.pack("<II", 1, 0)
            or not _u32(frame, 136) or frame[140:196] != struct.pack("<12xiiiII12xi8x", -12345, -12345, -12345, 0, record_version, -1)):
        return None
    profiles = [name for name in names if name.offset < owner.offset and name.object_id == owner_id]
    if len(profiles) != 1:
        return None
    length, x, y, z, dx, dy, dz = struct.unpack_from("<7d", frame, 196)
    if (not all(map(isfinite, (length, x, y, z, dx, dy, dz))) or length <= 0
            or not isclose(hypot(dx, dy, dz), 1.0, rel_tol=0, abs_tol=1e-10)):
        return None
    point_records = construction_line_point_records(payload, profiles[0].offset, owner.offset, entity)
    if not point_records:
        return None
    axis = {"profile_id": owner_id, "profile": profiles[0].value, "entity_index": entity,
            "origin": [x * 1000, y * 1000, z * 1000], "direction": [dx, dy, dz], "length_mm": length * 1000}
    return axis, point_records


def _owner_intervals(
    payload: bytes, names: list[NameRecord], scalar_name_offsets: set[int]
) -> list[tuple[NameRecord, int]]:
    ordered = sorted(names, key=lambda name: name.offset)
    feature_names = [name for name in ordered if name.offset not in scalar_name_offsets]
    intervals = []
    for index, name in enumerate(feature_names):
        if not isinstance(name.offset, int) or not 0 <= name.offset <= len(payload):
            continue
        if index > 0 and name.offset == feature_names[index - 1].offset:
            continue
        end = (
            feature_names[index + 1].offset
            if index + 1 < len(feature_names)
            else len(payload)
        )
        if end < name.offset or end > len(payload):
            end = len(payload)
        intervals.append((name, end))
    return intervals


_SHARED_COPY = re.compile(r"^(?P<base>.+)<\d+>$")


def _shared_sketch_owners(payload: bytes, intervals: list) -> list:
    """A feature that reuses a consumed sketch stores only a short head (under 256 bytes); its
    sketch copy, named like "Sketch1<3>", follows inside the same record (introduced by
    01 00 and a class reference xx 80), and the feature's own end spec comes after that copy.
    The feature owns the copy's span, so its end spec is found."""
    out = []
    skip = set()
    for index, (name, end) in enumerate(intervals):
        if name.offset in skip:
            continue
        if end - name.offset < 256 and index + 1 < len(intervals):
            copy, copy_end = intervals[index + 1]
            if (copy.offset == end and _SHARED_COPY.match(copy.value or "")
                    and not _SHARED_COPY.match(name.value or "")
                    and payload[copy.offset - 4:copy.offset - 2] == b"\x01\x00"
                    and payload[copy.offset - 1] == 0x80):
                out.append((name, copy_end))
                skip.add(copy.offset)
                continue
        out.append((name, end))
    return out


def _depth_mm(
    payload: bytes,
    names_by_offset: dict[int, NameRecord],
    scalars: list,
    anchor: int,
    owner_end: int,
    labels: tuple[str, ...],
) -> tuple[float | None, int]:
    candidates = [
        scalar
        for scalar in scalars
        if anchor < scalar.offset < owner_end
        and scalar.name_offset in names_by_offset
        and names_by_offset[scalar.name_offset].value in labels
    ]
    if len(candidates) != 1:
        return None, len(candidates)
    return candidates[0].value * 1000.0, 1


def _unnamed_midplane_depth(
    payload: bytes, anchor: int, owner_end: int, classes: list[tuple[int, str]],
) -> float | None:
    """Recover a depth only from a qualified older anonymous parallel-plane dimension."""
    handle = "moFeatureDimHandle_c"
    dimension = "ParallelPlaneDistanceDim_c"
    declarations = [
        (start, name) for start, name in classes
        if anchor < start < owner_end and name in (handle, dimension)
    ]
    if tuple(name for _, name in declarations) != (handle, dimension):
        return None
    declaration = declarations[1][0]
    body = declaration + 6 + len(dimension)
    if payload[body:body + 12] != struct.pack("<3I", 1, 120, 18):
        return None

    unnamed = _STRING_PREFIX + b"\0" + _ZERO4 + _FF4
    record_size = struct.calcsize("<d4I2d")
    values = []
    position = body + 12
    while (position := payload.find(unnamed, position, owner_end)) != -1:
        record = position + len(unnamed)
        position = record
        end = record + record_size
        if end + 6 > owner_end or payload[end:end + 4] != _STRING_PREFIX + b"\0":
            continue
        if not _is_class_token(_u16(payload, end + 4)):
            continue
        length, display, format_, flags, kind, repeated, witness = struct.unpack_from("<d4I2d", payload, record)
        if ((display, format_, flags, kind) == (8, 16, 1, 2) and isfinite(length)
                and length > 0 and length == repeated == witness and isfinite(length * 1000.0)):
            values.append(length * 1000.0)
    return values[0] if len(values) == 1 else None


def _mirror_plane_parent(
    payload: bytes,
    start: int,
    end: int,
    names: list[NameRecord],
) -> str | None:
    """Read the custom-plane object ID in a guarded moPlaneRef_w variant.

    This is the unaligned reference form used by whole-solid mirrors. The
    principal reference remains at body+4; the custom plane ID is at body+83,
    followed by its native ec-cd-80-67 reference marker. Other moPlaneRef_w
    forms are deliberately excluded.
    """

    by_object: dict[int, NameRecord | None] = {}
    for name in names:
        identifier = name.object_id
        if identifier in (None, 0, 0xFFFFFFFF):
            continue
        if identifier in by_object:
            by_object[identifier] = None
        else:
            by_object[identifier] = name
    candidates = []
    for offset, class_name in read_classes(payload):
        if class_name != "moPlaneRef_w" or not start <= offset < end:
            continue
        body = offset + 6 + len(class_name)
        if body + 91 > end:
            continue
        if not (
            _is_class_token(_u16(payload, body))
            and _is_class_token(_u16(payload, body + 2))
            and _u32(payload, body + 4) not in (None, 0, 0xFFFFFFFF)
            and payload[body + 46] == 0
            and payload[body + 47:body + 63] == b"\xff" * 16
            and payload[body + 63:body + 83] == b"\0" * 20
            and payload[body + 82] == 0
            and payload[body + 87:body + 91] == bytes.fromhex("ec cd 80 67")
        ):
            continue
        reference = by_object.get(_u32(payload, body + 83))
        if reference is not None:
            candidates.append(reference.value)
    candidates = sorted(set(candidates))
    return candidates[0] if len(candidates) == 1 else None


_MIRROR_BOUNDS = struct.pack("<4d", -1.0, 1.0, 1.0, -1.0)


def _mirror_plane_frame(payload: bytes, start: int, end: int) -> dict[str, list[float]] | None:
    """The mirror plane a feature mirror keeps: a point on it (mm) and its normal.

    After the plane's parameter bounds (-1, 1, 1, -1) come its origin (3 doubles, metres) and its
    normal (3 doubles), as in the fixed plane frame. Seen in clamp, pin, table (SOLIDWORKS 2009)
    and 4.crankshaft (2016).
    """
    at = payload.find(_MIRROR_BOUNDS, start, end)
    if at < 0 or payload.find(_MIRROR_BOUNDS, at + 1, end) >= 0 or at + 80 > end:
        return None
    origin = struct.unpack_from("<3d", payload, at + 32)
    normal = struct.unpack_from("<3d", payload, at + 56)
    if not all(isfinite(value) for value in origin + normal):
        return None
    if abs(sum(value * value for value in normal) ** 0.5 - 1.0) > 1e-9:
        return None
    return {"origin": [value * 1000.0 for value in origin], "normal": list(normal)}


def read_operation_properties(
    payload: bytes,
    names: list[NameRecord],
    errors: list[dict],
    sw_version: int | None = None,
) -> dict[int, dict[str, object]]:
    """Read uniquely witnessed extrusion/revolve settings by feature offset.

    The reader covers the guarded 12000-plus compact extrusion forms, inline
    Boolean operations, raw extrusion start types, and revolution turn flags.
    ``sw_version=None`` tries the byte-valid layouts and requires alternative
    form-code paddings to agree.  Unsupported or ambiguous values stay absent
    and receive stable diagnostics in ``errors``.
    """

    if sw_version is not None and (
        not isinstance(sw_version, int)
        or isinstance(sw_version, bool)
        or not 1 <= sw_version <= 0xFFFFFFFF
    ):
        errors.append(diagnostic("operations", "invalid SOLIDWORKS version declaration"))
        return {}
    if sw_version is not None and sw_version < 12000:
        errors.append(diagnostic(
            "operations",
            f"compact 12000-plus operation layouts are unavailable for version {sw_version}",
        ))
        return {}

    classes = read_classes(payload)
    direct_classes: dict[int, str] = {}
    for class_offset, class_name in read_classes(payload):
        direct_classes.setdefault(class_offset + 6 + len(class_name), class_name)

    scalars = read_scalars(payload, names)
    scalar_name_offsets = {scalar.name_offset for scalar in scalars}
    names_by_offset = {name.offset: name for name in names}
    intervals = _shared_sketch_owners(payload, _owner_intervals(payload, names, scalar_name_offsets))
    result: dict[int, dict[str, object]] = {}
    drafts = False

    for name, owner_end in intervals:
        properties: dict[str, object] = {}
        direct_class = direct_classes.get(name.offset)
        where = f"operation feature {name.offset}"

        if direct_class == "moDraft_c" or drafts and direct_class is None:
            from .native_draft import DraftConflict, read_draft
            drafts = True
            try:
                properties.update(read_draft(payload, name, owner_end, names, scalars))
            except DraftConflict as exc:
                if direct_class is not None:   # only the first draft of a part names its class
                    errors.append(diagnostic(where, str(exc)))

        if direct_class in THIN_WALLS:
            properties["thin"] = {"cut": THIN_WALLS[direct_class], **read_wall(payload, name, owner_end, names, scalars)}
        elif direct_class is None:      # only the first feature of a class carries its name
            wall = read_wall(payload, name, owner_end, names, scalars)
            if "points" in wall:
                properties["thin"] = wall

        if direct_class in {"moMirrorSolid_c", "moMirrorPattern_c"}:
            properties["native_type"] = (
                "MirrorSolid" if direct_class == "moMirrorSolid_c" else "MirrorPattern"
            )
            plane_parent = _mirror_plane_parent(payload, name.offset, owner_end, names)
            if plane_parent is not None:
                properties["plane_parent"] = plane_parent
            else:
                mirror_plane = _mirror_plane_frame(payload, name.offset, owner_end)
                if mirror_plane is not None:
                    properties["mirror_plane"] = mirror_plane

        if direct_class in _REVOLUTION_CLASSES:
            turn_sites = _turn_axis_sites(payload, name.offset, owner_end)
            turn_count = len(turn_sites)
            reverse = turn_sites[0][0] if turn_count == 1 else None
            angle2 = None
            try:
                angle2 = read_second_angle(payload, name, owner_end, names, classes, scalars, sw_version)
            except RevolveSidesConflict as exc:
                properties["revolution_axis_error"] = str(exc)
                errors.append(diagnostic(where, str(exc)))
            if angle2 is not None:
                properties.update(both_directions=True, angle2=angle2[0], turn_points=angle2[1])
            operation = _form_operation(
                payload, name, direct_class, classes, sw_version
            )
            if (operation is None and direct_class == "moRevolution_c"
                    and _owned_revolve_boss(payload, name, owner_end, scalars, turn_count, angle2 is not None)):
                operation = "join"
            if operation is None and direct_class == "moRevCut_c" and turn_count == 1:
                # A typed subtractive revolve can reuse its predecessor's angle classes.
                trailer = _name_trailer(payload, name)
                if trailer is not None and name.object_id is not None:
                    header = struct.pack("<IIII", 0, 0x40000000, name.object_id, 0) + b"\xff\xfe\xff\0"
                    if payload.startswith(header, trailer):
                        operation = "cut"
            inline_issue = None
        else:
            operation, inline_issue = _inline_operation(payload, name, direct_class)
            if operation is None:
                operation = _form_operation(
                    payload, name, direct_class, classes, sw_version
                )
        if operation is not None:
            properties["operation"] = operation
        elif direct_class in _EXTRUSION_CLASSES | _REVOLUTION_CLASSES and inline_issue is None:
            errors.append(diagnostic(where, "operation has no supported native witness"))
        if inline_issue is not None:
            errors.append(diagnostic(where, inline_issue))

        start_records = [
            record
            for block in range(name.offset, owner_end)
            if payload[block:block + 8] == _BLOCK_HEADER
            for record in (_start_record_at(payload, block),)
            if record is not None
        ]
        if len(start_records) == 1:
            start_kind, start_body = start_records[0]
            properties["start"] = start_kind
            if start_kind == 5:
                start_scalar = _first_start_scalar(
                    payload, start_body, owner_end, scalars
                )
                if start_scalar is None or start_scalar.value == 0.0:
                    errors.append(diagnostic(
                        where, "offset start has no named scalar distance witness"
                    ))
                else:
                    properties["start_offset"] = abs(start_scalar.value) * 1000.0
                    start_reverse = _start_reverse(payload, start_scalar, owner_end)
                    if start_reverse is None:
                        errors.append(diagnostic(
                            where,
                            "offset start direction has no consistent signed placement witness",
                        ))
                    else:
                        properties["start_reverse"] = start_reverse
        elif len(start_records) > 1:
            errors.append(diagnostic(where, "multiple compact extrusion-start witnesses"))
        elif not start_records:
            # An extrusion that ends at a surface holds its start record in another place. D19 is the dimension of From: Offset
            # and is there only then (AX 116 A Cut-Extrude4 and 5, AX108B Cut-Extrude10). normalize reads it for extrusions.
            named = {record.offset for record in names if record.value == "D19"}
            offsets = [scalar for scalar in scalars
                       if name.offset < scalar.name_offset < owner_end and scalar.name_offset in named and scalar.value]
            if len(offsets) == 1:
                properties["from_offset"] = abs(offsets[0].value) * 1000.0, _start_reverse(payload, offsets[0], owner_end)

        decoded = []
        header_candidates = 0
        for offset in range(name.offset, owner_end):
            if _end_spec_header(payload, offset) is None:
                continue
            code = _u32(payload, offset + 18)
            if code not in (0, 1, 2, 3, 4, 5, 6, 7, 9, 11):
                continue
            header_candidates += 1
            candidate = _decode_end_spec(payload, offset, owner_end)
            if candidate is not None:
                decoded.append((offset, candidate))

        if not decoded:
            ends = [(offset, _through_end(payload, offset)) for offset in range(name.offset, owner_end)
                    if payload[offset + 26:offset + 34] == _ZERO4 + b"\x01\x00\x00\x01"]
            decoded = [(offset, (value, None)) for offset, value in ends if value is not None]

        if len(decoded) == 1:
            anchor, (end_values, issue) = decoded[0]
            properties.update(end_values)
            end_kind = end_values.get("end")
            if end_kind in ("blind", "mid_plane"):
                depth, depth_count = _depth_mm(
                    payload, names_by_offset, scalars, anchor, owner_end, ("D1", "Depth")
                )
                if depth_count == 0 and end_kind == "mid_plane" and direct_class == "moExtrusion_c":
                    depth = _unnamed_midplane_depth(payload, anchor, owner_end, classes)
                if depth is not None:
                    properties["depth"] = depth
                elif depth_count != 1:
                    errors.append(diagnostic(
                        where,
                        f"first-direction depth has {depth_count} named scalar witnesses",
                    ))
            elif end_kind == "offset_from_surface":
                from .offset_end import read_offset_end

                offset_mm, offset_count = _depth_mm(
                    payload, names_by_offset, scalars, anchor, owner_end, ("D1", "Depth")
                )
                record = read_offset_end(payload, anchor, owner_end)
                if offset_mm is None:
                    errors.append(diagnostic(
                        where, f"offset from surface has {offset_count} named scalar witnesses"
                    ))
                elif record is None:
                    errors.append(diagnostic(where, "offset from surface has no single evaluated end record"))
                else:
                    properties["end_offset"] = abs(offset_mm)
                    properties.update(record)
            if end_kind in ("up_to_surface", "offset_from_surface"):
                from .end_face import read_end_face

                end_face = read_end_face(payload, anchor, owner_end)
                if end_face is not None:
                    properties["end_face"] = end_face
            if end_values.get("end2") == "blind":
                depth2, depth2_count = _depth_mm(
                    payload, names_by_offset, scalars, anchor, owner_end, ("D2", "Depth2")
                )
                if depth2 is not None:
                    properties["depth2"] = depth2
                elif depth2_count != 1:
                    errors.append(diagnostic(
                        where,
                        f"second-direction depth has {depth2_count} named scalar witnesses",
                    ))
            if issue is not None:
                errors.append(diagnostic(where, issue))
        elif len(decoded) > 1:
            errors.append(diagnostic(
                where, f"ambiguous compact end specs: {len(decoded)} witnesses"
            ))
        elif header_candidates and direct_class in _EXTRUSION_CLASSES:
            errors.append(diagnostic(where, "compact end-spec layout is incomplete or unsupported"))
        elif direct_class in _EXTRUSION_CLASSES:
            errors.append(diagnostic(where, "no compact extrusion end-spec witness"))

        if direct_class in _REVOLUTION_CLASSES:
            line = read_turn_axis(payload, name.offset, owner_end)
            if line is not None:
                properties["turn_axis"] = line
            if reverse is not None:
                properties["reverse"] = reverse
                axis = _revolution_axis(payload, name, owner_end, names, classes, sw_version)
                if axis is not None:
                    properties["revolution_axis"], properties["revolution_axis_points"] = axis
                elif reverse is False and sw_version in (None, 17000):
                    try:
                        stock = read_stock_axis(payload, name, owner_end, names, classes, sw_version, sketch_markers,
                                                axis_offset=turn_sites[0][1])
                    except StockAxisConflict as exc:
                        properties["revolution_axis_error"] = str(exc)
                        errors.append(diagnostic(where, str(exc)))
                    except (ValueError, struct.error):
                        pass
                    else:
                        properties["revolution_axis"] = {
                            "profile": stock["profile"], "profile_id": stock["profile_id"],
                            "entity_index": stock["entity_index"], "origin": stock["origin_mm"],
                            "direction": stock["direction"], "length_mm": stock["length_mm"],
                        }
                        properties["revolution_axis_points"] = stock["points"]
                        properties["stock_revolution_axis_points"] = dict(zip(
                            stock["points"], (stock["origin_mm"], stock["end_mm"]), strict=True,
                        ))
            elif turn_count > 1:
                issue = "multiple revolution turn-block witnesses"
                if sw_version in (None, 17000) and any(has_stock_axis_frame(payload, name, owner_end, classes, pos)
                                                       for _,pos in turn_sites):
                    properties["revolution_axis_error"] = issue
                errors.append(diagnostic(where, issue))

        if direct_class == THIN_REVOLVE and sw_version in (None, 17000):
            try:
                properties.update(read_thin_revolve(
                    payload, name, owner_end, names, classes, scalars, sketch_markers,
                    _turn_axis_sites(payload, name.offset, owner_end), _name_trailer(payload, name)))
            except (ValueError, struct.error) as exc:
                errors.append(diagnostic(where, str(exc)))

        if properties:
            result[name.offset] = properties

    return result
