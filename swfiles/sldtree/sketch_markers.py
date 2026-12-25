# SPDX-License-Identifier: LGPL-2.1-or-later
"""Conservative reader for current SolidWorks native sketch markers.

Layout research is based on cadmpeg (Apache-2.0), especially
``resolved_features/markers.rs``, ``curves.rs``, ``endpoints.rs``,
``compact_reference_planes.rs``, and ``docs/layouts/sldprt.toml``.  This module
is independent of cadmpeg and uses only the Python standard library.

Native coordinates are metres in sketch space.  Output coordinates are
millimetres.  A marker is decoded only when its complete fixed layout, record
boundary, and feature-local references are unambiguous.
"""

from __future__ import annotations

import bisect
from collections.abc import Container
from dataclasses import dataclass
import math
import struct
from typing import Any

from .model import NameRecord, SketchRecord, error as diagnostic
from .unused_segments import mark_unused

__all__ = ["read_marker_sketches"]

_CURRENT = b"\xff\xff\x1f\x00\x03"
_FF8 = b"\xff" * 8
_NEG_ONE_F32 = b"\x00\x00\x80\xbf"
_SELECTOR_04 = b"\x00\x00\x04\x00"
_PROFILE = b"\x04\x00\x02\x00"
_GEOMETRY = b"\x05\x00\x01\x00"
_CLASS = b"\xff\xff\x01\x00"
_MINUS2 = b"\xfe\xff\xff\xff"
_FF4 = b"\xff" * 4
_SENTINEL32 = 0xFFFFFFFF
_TOLERANCE_MM = 1.0e-8
_ORIGIN_NAME = b"\xff\xfe\xff\x0d" + "Point1@Origin".encode("utf-16-le")
_RECTANGLE_ORIGIN_RELATIONS = tuple(
    struct.pack("<i16xIIHI", -1, 9, 2, 0, 0xfffe)
    + struct.pack("<HHiiHHii", handle_class, 4, -1, 0, handle_class, 0, -1, 0)
    for handle_class in (0x80af, 0x80a7, 0x80b0, 0x80b3, 0x80b4, 0x80bf, 0x80c4, 0x80c7)
)


@dataclass(frozen=True)
class _Point:
    offset: int
    object_index: int | None
    at: tuple[float, float, float]
    layout: str


@dataclass(frozen=True)
class _Curve92:
    offset: int
    code: int
    endpoints: tuple[int, int]
    reverse_center_sweep: bool
    layout: str
    chain_end: bool = False


@dataclass(frozen=True)
class _Circle112:
    offset: int
    radial_index: int
    direction: int
    layout: str


@dataclass(frozen=True)
class _FramedCurve:
    offset: int
    point_offsets: tuple[int, ...]
    start: int
    end: int
    center: int | None
    sense: int
    construction: bool
    layout: str
    axis_points: tuple[int, int, int, int] | None = None


def _u16(payload: bytes, offset: int) -> int:
    return struct.unpack_from("<H", payload, offset)[0]


def _u32(payload: bytes, offset: int) -> int:
    return struct.unpack_from("<I", payload, offset)[0]


def _i32(payload: bytes, offset: int) -> int:
    return struct.unpack_from("<i", payload, offset)[0]


def _f64(payload: bytes, offset: int) -> float:
    return struct.unpack_from("<d", payload, offset)[0]


def _zero(payload: bytes, start: int, end: int) -> bool:
    return payload[start:end] == b"\0" * (end - start)


def _current_positions(payload: bytes) -> list[int]:
    positions = []
    cursor = 0
    while True:
        offset = payload.find(_CURRENT, cursor)
        if offset < 0:
            return positions
        positions.append(offset)
        cursor = offset + 1


def _object_index(payload: bytes, offset: int) -> int | None:
    if offset < 4:
        return None
    value = _u32(payload, offset - 4)
    return None if value == _SENTINEL32 else value


def _point_common(payload: bytes, offset: int, size: int, *, max_kind: int = 3) -> tuple[float, float, float] | None:
    if offset < 0 or offset + size > len(payload):
        return None
    if payload[offset:offset + 5] != _CURRENT:
        return None
    if payload[offset + 5:offset + 13] != _FF8:
        return None
    if payload[offset + 13:offset + 17] != _NEG_ONE_F32:
        return None
    if _u32(payload, offset + 17) > max_kind or not _zero(payload, offset + 21, offset + 23):
        return None
    if payload[offset + 23:offset + 27] not in (_PROFILE, _GEOMETRY):
        return None
    if _u16(payload, offset + 27) != 1 or _u16(payload, offset + 29) != 0:
        return None
    if payload[offset + 31:offset + 35] != _NEG_ONE_F32:
        return None
    if payload[offset + 35:offset + 39] != _SELECTOR_04:
        return None
    if not _zero(payload, offset + 39, offset + 48) or _f64(payload, offset + 48) != 1.0:
        return None
    if not _zero(payload, offset + 56, offset + 64):
        return None
    if payload[offset + 64:offset + 66] != b"\x1e\x00":
        return None
    x, y = _f64(payload, offset + 66) * 1000.0, _f64(payload, offset + 74) * 1000.0
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return (x, y, 0.0)


def _point56_common(payload: bytes, offset: int, size: int) -> tuple[float, float, float] | None:
    if offset < 0 or offset + size > len(payload):
        return None
    if payload[offset:offset + 5] != _CURRENT:
        return None
    if payload[offset + 5:offset + 13] != _FF8:
        return None
    if payload[offset + 13:offset + 17] != _NEG_ONE_F32:
        return None
    if _u32(payload, offset + 17) > 3 or not _zero(payload, offset + 21, offset + 23):
        return None
    if payload[offset + 23:offset + 27] not in (_PROFILE, _GEOMETRY):
        return None
    if _u16(payload, offset + 27) != 1 or _u16(payload, offset + 29) != 0:
        return None
    if payload[offset + 31:offset + 35] != _NEG_ONE_F32:
        return None
    if payload[offset + 35:offset + 39] != _SELECTOR_04:
        return None
    if not _zero(payload, offset + 39, offset + 48) or _f64(payload, offset + 48) != 1.0:
        return None
    if payload[offset + 56:offset + 58] != b"\x1e\x00":
        return None
    x, y = _f64(payload, offset + 58) * 1000.0, _f64(payload, offset + 66) * 1000.0
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return (x, y, 0.0)


def _token(payload: bytes, offset: int) -> bool:
    value = _u16(payload, offset)
    return bool(value & 0x8000) and value != 0xFFFF


def _nonnull32(payload: bytes, offset: int) -> bool:
    return _u32(payload, offset) not in (0, _SENTINEL32)


def _link_cell(payload: bytes, offset: int, *, nonzero_id: bool = False) -> bool:
    identifier = _u16(payload, offset + 2)
    return (
        _token(payload, offset)
        and identifier != 0xFFFF
        and (not nonzero_id or identifier != 0)
        and payload[offset + 4:offset + 8] == _FF4
        and _zero(payload, offset + 8, offset + 12)
    )


def _linked_pair_tail(payload: bytes, offset: int) -> bool:
    if _u16(payload, offset + 82) != 0 or _u16(payload, offset + 84) != 2:
        return False
    if not _link_cell(payload, offset + 86) or not _link_cell(payload, offset + 98):
        return False
    if payload[offset + 86:offset + 90] == payload[offset + 98:offset + 102]:
        return False
    return (
        _zero(payload, offset + 110, offset + 112)
        and payload[offset + 112:offset + 116] == _MINUS2
        and _zero(payload, offset + 116, offset + 152)
    )


def _linked_quad_tail(payload: bytes, offset: int) -> bool:
    return (
        _u16(payload, offset + 82) == 0
        and _u16(payload, offset + 84) == 4
        and _link_cell(payload, offset + 86)
        and _link_cell(payload, offset + 98)
        and payload[offset + 86:offset + 90] != payload[offset + 98:offset + 102]
        and _zero(payload, offset + 110, offset + 112)
        and payload[offset + 112:offset + 116] == _MINUS2
        and _zero(payload, offset + 116, offset + 150)
        and _u16(payload, offset + 150) == 2
    )


def _read_point(
    payload: bytes,
    offset: int,
    boundaries: set[int],
    *,
    axis_point: bool = False,
) -> _Point | None:
    """Read one completely guarded current point or coordinate-center record."""

    for size in (134, 138, 142, 144, 146, 148, 152, 154, 156, 159, 162, 166, 167, 168, 169, 170, 171, 177, 178, 183, 193, 198):
        if size in (134, 138, 144, 148, 154, 159, 169, 170):
            at = _point56_common(payload, offset, size)
        else:
            max_kind = 4 if axis_point and size == 152 else 3
            at = _point_common(payload, offset, size, max_kind=max_kind)
        end = offset + size
        if at is None or (end not in boundaries and end + 4 not in boundaries):
            continue
        code = _u32(payload, offset + 17)
        locus = payload[offset + 23:offset + 27]
        layout = None
        if size == 134 and code <= 2 and locus == _PROFILE:
            indexed_tail = (
                _u16(payload, offset + 74) == 0
                and _u16(payload, offset + 76) in (1, 2)
                and _zero(payload, offset + 78, offset + 82)
                and (
                    _u16(payload, offset + 82) == 1
                    or (code == 1 and _u16(payload, offset + 76) == 2 and _u16(payload, offset + 82) == 2)
                )
                and code <= 1
                and _zero(payload, offset + 88, offset + 130)
            )
            origin_tail = (
                _u16(payload, offset + 74) == 1
                and _zero(payload, offset + 76, offset + 84)
                and code == 2
                and _zero(payload, offset + 88, offset + 130)
            )
            flagged_center_tail = (
                _u16(payload, offset + 74) == 0
                and _u16(payload, offset + 76) == 2
                and _zero(payload, offset + 78, offset + 82)
                and _u16(payload, offset + 82) == 1
                and code <= 1
                and _zero(payload, offset + 88, offset + 124)
                and _u16(payload, offset + 124) == 1
                and _zero(payload, offset + 126, offset + 130)
            )
            if (
                (indexed_tail or origin_tail or flagged_center_tail)
                and payload[offset + 84:offset + 88] == _MINUS2
                and _nonnull32(payload, offset + 130)
            ):
                layout = "current-indexed-point-134"
        elif size == 138 and code == 0 and locus == _GEOMETRY:
            if (
                _u16(payload, offset + 74) == 2
                and _u16(payload, offset + 76) == 2
                and _zero(payload, offset + 78, offset + 84)
                and payload[offset + 84:offset + 88] == _MINUS2
                and _zero(payload, offset + 88, offset + 124)
                and (
                    (
                        _u32(payload, offset + 124) == 2
                        and _u16(payload, offset + 128) == 2
                        and _u16(payload, offset + 130) == 2
                        and _zero(payload, offset + 132, offset + 134)
                        and _nonnull32(payload, offset + 134)
                    )
                    or (
                        _u32(payload, offset + 124) == 7
                        and _zero(payload, offset + 128, offset + 134)
                        and _u32(payload, offset + 134) == _SENTINEL32
                    )
                )
            ):
                layout = "current-construction-radial-point-138"
        elif size == 144 and code == 1 and locus == _PROFILE:
            if (
                _u16(payload, offset + 74) == 0
                and _u16(payload, offset + 76) == 1
                and _link_cell(payload, offset + 78, nonzero_id=True)
                and _zero(payload, offset + 90, offset + 94)
                and payload[offset + 94:offset + 98] == _MINUS2
                and _zero(payload, offset + 98, offset + 140)
                and _nonnull32(payload, offset + 140)
            ):
                layout = "current-single-link-point-144"
        elif size == 144 and code == 0 and locus == _GEOMETRY:
            if (
                _u16(payload, offset + 74) == 2
                and _u16(payload, offset + 76) == 2
                and _link_cell(payload, offset + 78)
                and _zero(payload, offset + 90, offset + 94)
                and payload[offset + 94:offset + 98] == _MINUS2
                and _zero(payload, offset + 98, offset + 134)
                and _u16(payload, offset + 134) in (0, 1)
                and _zero(payload, offset + 136, offset + 140)
                and _u32(payload, offset + 140) != 0
            ):
                layout = "current-radial-link-point-144"
        elif size == 148 and code == 1 and locus == _PROFILE:
            if (
                _u16(payload, offset + 74) == 0
                and _u16(payload, offset + 76) == 1
                and _link_cell(payload, offset + 78, nonzero_id=True)
                and _zero(payload, offset + 90, offset + 94)
                and payload[offset + 94:offset + 98] == _MINUS2
                and _zero(payload, offset + 98, offset + 134)
                and _u32(payload, offset + 134) == 6
                and _u16(payload, offset + 138) == 2
                and _nonnull32(payload, offset + 142)
                and _nonnull32(payload, offset + 146)
            ):
                layout = "current-single-link-point-148"
        elif size == 154 and code == 0 and locus == _PROFILE:
            if (
                _u16(payload, offset + 74) == 0
                and _u16(payload, offset + 76) == 2
                and _link_cell(payload, offset + 78)
                and _link_cell(payload, offset + 90)
                and payload[offset + 78:offset + 82] != payload[offset + 90:offset + 94]
                and _zero(payload, offset + 102, offset + 104)
                and payload[offset + 104:offset + 108] == _MINUS2
                and _zero(payload, offset + 108, offset + 150)
                and _nonnull32(payload, offset + 150)
            ):
                layout = "current-linked-point-154"
        elif size == 154 and code == 1 and locus == _PROFILE:
            if (
                _u16(payload, offset + 74) == 0
                and _u16(payload, offset + 76) == 4
                and _link_cell(payload, offset + 78)
                and _link_cell(payload, offset + 90)
                and payload[offset + 78:offset + 82] != payload[offset + 90:offset + 94]
                and _zero(payload, offset + 102, offset + 104)
                and payload[offset + 104:offset + 108] == _MINUS2
                and _zero(payload, offset + 108, offset + 150)
                and _nonnull32(payload, offset + 150)
            ):
                layout = "current-linked-point-154"
        elif size == 159 and code == 0 and locus == _GEOMETRY:
            if (
                _u16(payload, offset + 74) == 2
                and _u16(payload, offset + 76) == 2
                and payload[offset + 78:offset + 82] == _CLASS
                and _u16(payload, offset + 82) == 11
                and payload[offset + 84:offset + 95] == b"sgArcHandle"
                and _u16(payload, offset + 95) != 0xFFFF
                and payload[offset + 97:offset + 101] == _FF4
                and _zero(payload, offset + 101, offset + 109)
                and payload[offset + 109:offset + 113] == _MINUS2
                and _zero(payload, offset + 113, offset + 149)
                and payload[offset + 149] == 1
                and _zero(payload, offset + 150, offset + 155)
                and _nonnull32(payload, offset + 155)
            ):
                layout = "current-arc-handle-point-159"
        elif size == 169 and code == 1 and locus == _PROFILE:
            if (
                _u16(payload, offset + 74) == 0
                and _u16(payload, offset + 76) == 4
                and payload[offset + 78:offset + 82] == _CLASS
                and _u16(payload, offset + 82) == 11
                and payload[offset + 84:offset + 95] == b"sgArcHandle"
                and _u16(payload, offset + 95) != 0xFFFF
                and payload[offset + 97:offset + 101] == _FF4
                and _zero(payload, offset + 101, offset + 105)
                and _token(payload, offset + 105)
                and _u16(payload, offset + 107) not in (0, 0xFFFF)
                and payload[offset + 109:offset + 113] == _FF4
                and _zero(payload, offset + 113, offset + 119)
                and payload[offset + 119:offset + 123] == _MINUS2
                and _zero(payload, offset + 123, offset + 165)
                and _nonnull32(payload, offset + 165)
            ):
                layout = "current-arc-handle-point-169"
        elif size == 170 and code == 0 and locus == _PROFILE:
            if (
                _u16(payload, offset + 74) == 0
                and _u16(payload, offset + 76) == 2
                and payload[offset + 78:offset + 82] == _CLASS
                and _u16(payload, offset + 82) == 12
                and payload[offset + 84:offset + 96] == b"sgLineHandle"
                and _u16(payload, offset + 96) != 0xFFFF
                and payload[offset + 98:offset + 102] == _FF4
                and _zero(payload, offset + 102, offset + 106)
                and _token(payload, offset + 106)
                and _u16(payload, offset + 108) not in (0, 0xFFFF)
                and payload[offset + 110:offset + 114] == _FF4
                and _zero(payload, offset + 114, offset + 120)
                and payload[offset + 120:offset + 124] == _MINUS2
                and _zero(payload, offset + 124, offset + 166)
                and _nonnull32(payload, offset + 166)
            ):
                layout = "current-line-handle-point-170"
        elif size == 142 and locus == _PROFILE:
            link_state = _u16(payload, offset + 84)
            standard_tail = (
                _u16(payload, offset + 82) == 0
                and link_state in (1, 2)
                and _u16(payload, offset + 90) == link_state
                and _zero(payload, offset + 96, offset + 138)
            )
            conic_tail = (
                code == 2
                and _u16(payload, offset + 82) == 12
                and link_state == 1
                and _u16(payload, offset + 90) == 0
                and _zero(payload, offset + 96, offset + 138)
            )
            flagged_tail = (
                code == 0
                and _u16(payload, offset + 82) == 0
                and link_state in (1, 2)
                and _u16(payload, offset + 90) == (1 if link_state == 1 else 0)
                and _zero(payload, offset + 96, offset + 130)
                and _u16(payload, offset + 130) == link_state
                and _zero(payload, offset + 132, offset + 138)
            )
            indexed_flag_tail = (
                code == 0
                and _u16(payload, offset + 82) == 0
                and link_state in (1, 2)
                and _u16(payload, offset + 90) == link_state
                and _zero(payload, offset + 96, offset + 130)
                and _u16(payload, offset + 130) == 1
                and _zero(payload, offset + 132, offset + 138)
            )
            if (
                (standard_tail or conic_tail or flagged_tail or indexed_flag_tail)
                and _zero(payload, offset + 86, offset + 90)
                and payload[offset + 92:offset + 96] == _MINUS2
            ):
                layout = "current-indexed-point-142"
        elif size == 142 and code == 1 and locus == _GEOMETRY:
            if (
                _u16(payload, offset + 82) == 3
                and _u16(payload, offset + 84) == 1
                and _zero(payload, offset + 86, offset + 90)
                and _u16(payload, offset + 90) == 0
                and payload[offset + 92:offset + 96] == _MINUS2
                and _zero(payload, offset + 96, offset + 138)
            ):
                layout = "current-geometry-axis-point-142"
        elif size == 142 and code == 0 and locus == _GEOMETRY:
            if (
                _u16(payload, offset + 82) == 0
                and _u16(payload, offset + 84) == 1
                and _zero(payload, offset + 86, offset + 90)
                and _u16(payload, offset + 90) == 1
                and payload[offset + 92:offset + 96] == _MINUS2
                and _zero(payload, offset + 96, offset + 138)
            ):
                layout = "current-geometry-center-point-142"
        elif size == 146 and code == 0 and locus == _GEOMETRY:
            if (
                payload[offset+82:offset+96] == struct.pack("<HHIHi", 0, 1, 0, 1, -2)
                and _zero(payload, offset+96, offset+132)
                and payload[offset+132:offset+142] == struct.pack("<IHI", 1, 0, 1)
                and _nonnull32(payload, offset+142)
            ):
                layout = "current-geometry-center-point-146"
        elif size == 193 and code == 1 and locus == _GEOMETRY:
            # A line and an arc can declare their handle classes on the same shared endpoint.
            if (
                payload[offset+82:offset+104] == b"\x00\x00\x02\x00" + _CLASS + b"\x0c\x00sgLineHandle"
                and _u16(payload, offset+104) != 0xffff
                and payload[offset+106:offset+114] == _FF4 + bytes(4)
                and payload[offset+114:offset+131] == _CLASS + b"\x0b\x00sgArcHandle"
                and _u16(payload, offset+131) != 0xffff
                and payload[offset+133:offset+147] == _FF4 + bytes(6) + _MINUS2
                and _zero(payload, offset+147, offset+189)
                and _nonnull32(payload, offset+189)
            ):
                layout = "current-line-arc-junction-193"
        elif size == 156 and code == 0 and locus == _GEOMETRY:
            if (
                payload[offset+82:offset+86] == b"\x02\x00\x02\x00"
                and _link_cell(payload, offset+86)
                and payload[offset+98:offset+106] == bytes(4) + _MINUS2
                and _zero(payload, offset+106, offset+142)
                and payload[offset+142:offset+152] == struct.pack("<IHI", 2, 0, 1)
                and _nonnull32(payload, offset+152)
            ):
                layout = "current-radial-construction-point-156"
        elif size == 152 and code == 0 and locus == _PROFILE:
            if (
                _u16(payload, offset + 82) == 0
                and _u16(payload, offset + 84) == 3
                and (
                    _link_cell(payload, offset + 86)
                    or (_u16(payload, offset + 86) == 0 and _link_cell(payload, offset + 88))
                )
                and _zero(payload, offset + 100, offset + 102)
                and payload[offset + 102:offset + 106] == _MINUS2
                and _zero(payload, offset + 106, offset + 140)
                and _u32(payload, offset + 140) == 2
                and _zero(payload, offset + 144, offset + 148)
                and _nonnull32(payload, offset + 148)
            ):
                layout = "current-shifted-link-point-152"
        elif size == 152 and code == 0 and locus == _GEOMETRY:
            if (
                _u16(payload, offset + 82) == 0
                and _u16(payload, offset + 84) == 1
                and _link_cell(payload, offset + 86)
                and _zero(payload, offset + 98, offset + 102)
                and payload[offset + 102:offset + 106] == _MINUS2
                and _zero(payload, offset + 106, offset + 142)
                and _u32(payload, offset + 142) in (0, 1)
                and _u16(payload, offset + 146) == 0
                and _nonnull32(payload, offset + 148)
            ):
                layout = "current-single-link-point-152"
        elif axis_point and size == 152 and code in (1, 4) and (code == 1 or locus == _PROFILE):
            if (
                _u16(payload, offset + 82) == 0
                and _u16(payload, offset + 84) == 1
                and _link_cell(payload, offset + 86, nonzero_id=True)
                and _zero(payload, offset + 98, offset + 102)
                and payload[offset + 102:offset + 106] == _MINUS2
                and _zero(payload, offset + 106, offset + 148)
                and _u32(payload, offset + 148) != 0
            ):
                layout = "current-construction-operand-point-152"
        elif axis_point and size == 162 and code == 0 and locus == _PROFILE and _u16(payload, offset + 84) == 3:
            if (
                _u16(payload, offset + 82) == 0
                and _link_cell(payload, offset + 86, nonzero_id=True)
                and _link_cell(payload, offset + 98, nonzero_id=True)
                and payload[offset + 86:offset + 90] != payload[offset + 98:offset + 102]
                and _zero(payload, offset + 110, offset + 112)
                and payload[offset + 112:offset + 116] == _MINUS2
                and _zero(payload, offset + 116, offset + 158)
                and _nonnull32(payload, offset + 158)
            ):
                layout = "current-construction-two-operand-point-162"
        elif size == 162 and code == 0 and _linked_quad_tail(payload, offset):
            if _zero(payload, offset + 152, offset + 158) and _nonnull32(payload, offset + 158):
                layout = "current-linked-quad-point-162"
        elif size == 162 and code <= 3:
            standard_tail = _zero(payload, offset + 152, offset + 158)
            flagged_tail = (
                _u32(payload, offset + 152) == 1
                and _u16(payload, offset + 156) == 0
                and _nonnull32(payload, offset + 158)
            )
            null_tail = (
                _u32(payload, offset + 152) == _SENTINEL32
                and _u16(payload, offset + 156) == 0
                and _u32(payload, offset + 158) == _SENTINEL32
            )
            if _linked_pair_tail(payload, offset) and (standard_tail or flagged_tail or null_tail):
                layout = "current-linked-point-162"
        elif size == 166 and code == 0 and _linked_quad_tail(payload, offset):
            if (
                _u32(payload, offset + 152) == 24
                and _u16(payload, offset + 156) == 0
                and _nonnull32(payload, offset + 158)
                and _nonnull32(payload, offset + 162)
            ):
                layout = "current-linked-quad-point-166"
        elif size == 166 and code <= 2 and _linked_pair_tail(payload, offset):
            continued_tail = (
                _u32(payload, offset + 152) in (3, 6, 8)
                and _u16(payload, offset + 156) in (0, 2)
                and _nonnull32(payload, offset + 158)
                and _nonnull32(payload, offset + 162)
            )
            sentinel_tail = (
                _u32(payload, offset + 152) == 5
                and _u16(payload, offset + 156) == 0
                and _u32(payload, offset + 158) == 0
                and _u32(payload, offset + 162) == _SENTINEL32
            )
            if continued_tail or sentinel_tail:
                layout = "current-linked-point-166"
        elif size == 167 and code == 0 and locus == _GEOMETRY:
            if (
                _u16(payload, offset + 82) == 2
                and _u16(payload, offset + 84) == 2
                and payload[offset + 86:offset + 90] == _CLASS
                and _u16(payload, offset + 90) == 11
                and payload[offset + 92:offset + 103] == b"sgArcHandle"
                and _u16(payload, offset + 103) != 0xFFFF
                and payload[offset + 105:offset + 109] == _FF4
                and _zero(payload, offset + 109, offset + 117)
                and payload[offset + 117:offset + 121] == _MINUS2
                and _zero(payload, offset + 121, offset + 157)
                and _nonnull32(payload, offset + 157)
                and _u16(payload, offset + 161) == 0
                and _nonnull32(payload, offset + 163)
            ):
                layout = "current-arc-handle-point-167"
        elif size == 168 and code == 0 and locus == _GEOMETRY:
            # A selected circle can use local arc zero. Its free radial point
            # is followed by the full-circle record that selects this point.
            arc_class = _u16(payload, offset+86)
            radial = (arc_class in (0x80c3, 0x80c7, 0x80cb)
                      and payload[offset+82:offset+102] == struct.pack("<4Hi8x", 2, 2, arc_class, 0, -1)
                      and _u32(payload, offset+154) == 1 and _u16(payload, offset+158) == 0
                      and _u32(payload, offset+160) == 6 and _u32(payload, offset+164) == 1
                      and end in boundaries and end + 104 <= len(payload))
            circle = _framed_form(payload, end, []) if radial else None
            measured_rim = (circle is not None and circle.layout == "framed-circle"
                            and (circle.start, circle.end, circle.center) == (1, 1, 0)
                            and circle.sense == 1 and not circle.construction)
            if (
                _u16(payload, offset + 82) == 2
                and _u16(payload, offset + 84) == 2
                and _link_cell(payload, offset + 86, nonzero_id=True)
                and _zero(payload, offset + 94, offset + 102)
                and payload[offset + 102:offset + 106] == _MINUS2
                and _zero(payload, offset + 106, offset + 154)
                and _u32(payload, offset + 154) == 2
                and _u16(payload, offset + 158) == 0
                and _nonnull32(payload, offset + 160)
                and _nonnull32(payload, offset + 164)
            ):
                layout = "current-single-link-point-168"
            elif (measured_rim and payload[offset+102:offset+106] == _MINUS2
                  and _zero(payload, offset+106, offset+154)):
                layout = "current-circle-rim-point-168"
        elif size == 168 and code == 2 and locus == _PROFILE:
            if (
                _u16(payload, offset + 82) == 0
                and _u16(payload, offset + 84) == 1
                and payload[offset + 86:offset + 90] == _CLASS
                and _u16(payload, offset + 90) == 12
                and payload[offset + 92:offset + 104] == b"sgLineHandle"
                and _u16(payload, offset + 104) != 0xFFFF
                and payload[offset + 106:offset + 110] == _FF4
                and _zero(payload, offset + 110, offset + 118)
                and payload[offset + 118:offset + 122] == _MINUS2
                and _zero(payload, offset + 122, offset + 164)
                and _nonnull32(payload, offset + 164)
            ):
                layout = "current-line-handle-point-168"
        elif size == 171 and code == 0 and locus == _GEOMETRY:
            if (
                _u16(payload, offset + 82) == 2
                and _u16(payload, offset + 84) == 2
                and payload[offset + 86:offset + 90] == _CLASS
                and _u16(payload, offset + 90) == 15
                and payload[offset + 92:offset + 107] == b"sgEllipseHandle"
                and _u16(payload, offset + 107) != 0xFFFF
                and payload[offset + 109:offset + 113] == _FF4
                and _zero(payload, offset + 113, offset + 121)
                and payload[offset + 121:offset + 125] == _MINUS2
                and _zero(payload, offset + 125, offset + 161)
                and _u32(payload, offset + 161) == 0
                and _u16(payload, offset + 165) == 0
                and _nonnull32(payload, offset + 167)
            ):
                layout = "current-ellipse-handle-point-171"
        elif size == 198 and code == 2 and locus == _PROFILE:
            if (
                _u16(payload, offset + 82) == 0
                and _u16(payload, offset + 84) == 2
                and payload[offset + 86:offset + 90] == _CLASS
                and _u16(payload, offset + 90) == 16
                and payload[offset + 92:offset + 108] == b"sgParabolaHandle"
                and _u16(payload, offset + 108) != 0xFFFF
                and payload[offset + 110:offset + 114] == _FF4
                and _zero(payload, offset + 114, offset + 118)
                and payload[offset + 118:offset + 122] == _CLASS
                and _u16(payload, offset + 122) == 12
                and payload[offset + 124:offset + 136] == b"sgLineHandle"
                and _u16(payload, offset + 136) != 0xFFFF
                and payload[offset + 138:offset + 142] == _FF4
                and _zero(payload, offset + 142, offset + 148)
                and payload[offset + 148:offset + 152] == _MINUS2
                and _zero(payload, offset + 152, offset + 194)
                and _nonnull32(payload, offset + 194)
            ):
                layout = "current-parabola-handle-point-198"
        elif size == 177 and (code in (0, 1) and locus == _PROFILE or code == 0 and locus == _GEOMETRY):
            if (
                _u16(payload, offset + 82) == 0
                and _u16(payload, offset + 84) == 2
                and _link_cell(payload, offset + 86)
                and _zero(payload, offset + 94, offset + 98)
                and payload[offset + 98:offset + 102] == _CLASS
                and _u16(payload, offset + 102) == 11
                and payload[offset + 104:offset + 115] == b"sgArcHandle"
                and _u16(payload, offset + 115) != 0xFFFF
                and payload[offset + 117:offset + 121] == _FF4
                and _zero(payload, offset + 121, offset + 125)
                and payload[offset + 125:offset + 131] == b"\x00\x00" + _MINUS2
                and _zero(payload, offset + 131, offset + 167)
                and _u32(payload, offset + 167) in (0, 1)
                and _u16(payload, offset + 171) == 0
                and _nonnull32(payload, offset + 173)
            ):
                layout = "current-arc-handle-point-177"
        elif size == 178 and code in (1, 2, 3) and locus == _PROFILE:
            if (
                _u16(payload, offset + 82) == 0
                and _u16(payload, offset + 84) == 2
                and payload[offset + 86:offset + 90] == _CLASS
                and _u16(payload, offset + 90) == 12
                and payload[offset + 92:offset + 104] == b"sgLineHandle"
                and _u16(payload, offset + 104) != 0xFFFF
                and payload[offset + 106:offset + 110] == _FF4
                and _zero(payload, offset + 110, offset + 114)
                and _token(payload, offset + 114)
                and _u16(payload, offset + 116) not in (0, 0xFFFF)
                and payload[offset + 118:offset + 122] == _FF4
                and _zero(payload, offset + 122, offset + 128)
                and payload[offset + 128:offset + 132] == _MINUS2
                and _zero(payload, offset + 132, offset + 174)
                and _nonnull32(payload, offset + 174)
            ):
                layout = "current-line-handle-point-178"
        elif size == 183 and code == 0 and locus == _GEOMETRY:
            if (
                payload[offset + 82:offset + 86] == b"\x02\x00" * 2
                and payload[offset + 86:offset + 92] == _CLASS + b"\x0b\x00"
                and payload[offset + 92:offset + 105] == b"sgArcHandle\x00\x00"
                and payload[offset + 105:offset + 109] == _FF4
                and _zero(payload, offset + 109, offset + 117)
                and payload[offset + 117:offset + 121] == _MINUS2
                and _zero(payload, offset + 121, offset + 169)
                and payload[offset + 169:offset + 183] == b"\x01\x00" + bytes(4) + b"\x01\x00\x00\x00" * 2
                and end in boundaries
                and _curve_fields(payload, end) == end + 64
            ):
                layout = "current-geometry-arc-handle-point-183"
        if layout is not None:
            return _Point(offset, _object_index(payload, offset), at, layout)
    return None


def _curve_common(payload: bytes, offset: int, size: int) -> bool:
    if offset < 0 or offset + size > len(payload):
        return False
    return (
        payload[offset:offset + 5] == _CURRENT
        and payload[offset + 5:offset + 13] == _FF8
        and payload[offset + 13:offset + 17] == _NEG_ONE_F32
        and _u32(payload, offset + 17) in (1, 2)
        and _zero(payload, offset + 21, offset + 23)
        and payload[offset + 23:offset + 27] in (_PROFILE, _GEOMETRY)
        and _u16(payload, offset + 27) == 1
        and _u16(payload, offset + 29) == 1
        and payload[offset + 31:offset + 35] == _NEG_ONE_F32
        and payload[offset + 35:offset + 39] == _SELECTOR_04
        and _zero(payload, offset + 39, offset + 48)
        and _f64(payload, offset + 48) == 1.0
        and _zero(payload, offset + 56, offset + 64)
        and _u32(payload, offset + 68) == 1
        and _f64(payload, offset + 72) == -1.0
    )


def _continued_geometry(payload: bytes, offset: int, markers: set[int]) -> bool:
    """Whether a continued geometry-locus curve record of 92 bytes starts at ``offset``."""
    size = 92
    if offset < 0 or offset not in markers or not _curve_common(payload, offset, size):
        return False
    end = offset + size
    return (payload[offset + 23:offset + 27] == _GEOMETRY
            and (end in markers or end + 4 in markers)
            and _nonnull32(payload, offset + 84) and _nonnull32(payload, offset + 88))


def _read_curve92(
    payload: bytes,
    offset: int,
    markers: set[int],
    terminal_boundaries: set[int],
) -> _Curve92 | None:
    size = 92
    if not _curve_common(payload, offset, size):
        return None
    first, second = _u16(payload, offset + 64), _u16(payload, offset + 66)
    if first == second or 0xFFFF in (first, second):
        return None
    end = offset + size
    continued = (end in markers or end + 4 in markers) and _nonnull32(payload, offset + 84) and _nonnull32(payload, offset + 88)
    terminal = _zero(payload, offset + 80, offset + 92) and ((end not in markers and end + 4 not in markers) or end in terminal_boundaries)
    if not continued and not terminal:
        return None
    # Continued geometry-locus records carry relation/display curves. The
    # zero-tail geometry form remains a supported direct endpoint carrier.
    if continued and payload[offset + 23:offset + 27] == _GEOMETRY:
        return None
    layout = "current-indexed-curve-92" if continued else "current-indexed-curve-92-zero-tail"
    return _Curve92(
        offset,
        _u32(payload, offset + 17),
        (first + 1, second + 1),
        _u32(payload, offset + 80) == 2,
        layout,
        not continued and payload[offset + 23:offset + 27] == _GEOMETRY
        and _continued_geometry(payload, offset - size, markers),
    )


def _read_circle112(
    payload: bytes,
    offset: int,
    markers: set[int],
    terminal_boundaries: set[int],
) -> _Circle112 | None:
    size = 112
    if not _curve_common(payload, offset, size) or _u32(payload, offset + 17) != 1:
        return None
    if payload[offset + 23:offset + 27] != _PROFILE:
        return None
    radial = _u16(payload, offset + 64)
    if radial in (0, 0xFFFF) or _u16(payload, offset + 66) != radial:
        return None
    direction = _i32(payload, offset + 80)
    if direction not in (-1, 1) or _u16(payload, offset + 84) != 0:
        return None
    if payload[offset + 86:offset + 102] != _MINUS2 * 4 or not _zero(payload, offset + 102, offset + 104):
        return None
    end = offset + size
    continued = (
        (end in markers or end + 4 in markers)
        and _nonnull32(payload, offset + 104)
        and _nonnull32(payload, offset + 108)
    )
    terminal = _zero(payload, offset + 104, offset + 112) and ((end not in markers and end + 4 not in markers) or end in terminal_boundaries)
    if not continued and not terminal:
        return None
    layout = "current-repeated-radial-circle-112" if continued else "current-repeated-radial-circle-112-zero-tail"
    return _Circle112(offset, radial, direction, layout)


def _record_head(payload: bytes, offset: int) -> bool:
    return (
        0 <= offset <= len(payload) - 39
        and payload[offset:offset + 5] == _CURRENT
        and payload[offset + 13:offset + 17] == _NEG_ONE_F32
        and payload[offset + 31:offset + 35] == _NEG_ONE_F32
    )


def _external_record(payload: bytes, offset: int) -> bool:
    return _u16(payload, offset + 35) != 0


def _record_fields(payload: bytes, offset: int) -> int | None:
    if _external_record(payload, offset):
        return None
    if offset + 64 <= len(payload) and _zero(payload, offset + 56, offset + 64):
        return offset + 64
    return offset + 56 if offset + 56 <= len(payload) else None


def _curve_fields(payload: bytes, offset: int) -> int | None:
    fields = _record_fields(payload, offset)
    if fields is None or fields + 16 > len(payload) or _f64(payload, fields + 8) != -1.0:
        return None
    return fields


def _point_record(payload: bytes, offset: int) -> bool:
    fields = _record_fields(payload, offset)
    if fields is None or fields + 2 > len(payload) or _curve_fields(payload, offset) is not None:
        return False
    return _u16(payload, fields) in (0x12, 0x13, 0x16, 0x1A, 0x1E, 0x1F, 0x0E, 0x0F)


def _record_heads(payload: bytes) -> list[int]:
    heads = []
    cursor = 0
    while True:
        offset = payload.find(b"\xff\xff", cursor)
        if offset < 0:
            return heads
        if _record_head(payload, offset):
            heads.append(offset)
        cursor = offset + 1


def _sketch_at(payload: bytes, heads: list[int], first: int) -> tuple[list[int], list[int]] | None:
    header = heads[first] - 14
    if header < 0:
        return None
    count = _u32(payload, header)
    if (
        count == 0
        or count > 4096
        or _u16(payload, header + 4) != 0
        or _u16(payload, header + 8) != 0
        or _u32(payload, header + 10) != _u32(payload, heads[first] - 4)
        or _u32(payload, header + 10) == 0
        or (_u32(payload, header + 10) not in (1, 2, _SENTINEL32) and b"moCompSketchEntHandle_c" not in payload)
        or (
            _u32(payload, header + 10) == _SENTINEL32
            and b"sgParabolaHandle" not in payload
            and b"sgSketch" not in payload
        )
        or first + count > len(heads)
    ):
        return None
    points = heads[first:first + count]
    if not all(_point_record(payload, point) or _external_record(payload, point) for point in points):
        return None
    run = []
    for curve in heads[first + count:]:
        if _curve_fields(payload, curve) is None and not _external_record(payload, curve):
            break
        run.append(curve)
    real_curves = [curve for curve in run if _curve_fields(payload, curve) is not None]
    if not real_curves:
        return None
    curves = run[:run.index(real_curves[-1]) + 1]
    return points, curves


def _object_index_line(payload: bytes, offset: int, selector: int) -> bool:
    end = offset + 92
    return (
        selector == 4
        and payload[offset:offset + 5] == _CURRENT
        and payload[offset + 23:offset + 27] == _GEOMETRY
        and (end == len(payload) or _record_head(payload, end) or _zero(payload, offset + 80, offset + 92))
    )


def _continued_roster_line(payload: bytes, offset: int, selector: int) -> bool:
    return (
        selector == 4
        and _u32(payload, offset + 17) in (3, 4)
        and payload[offset + 23:offset + 27] == _GEOMETRY
        and _u16(payload, offset + 27) == 1
        and _u16(payload, offset + 29) == 1
        and _record_head(payload, offset + 92)
        and _nonnull32(payload, offset + 84)
        and _nonnull32(payload, offset + 88)
    )


def _framed_form(payload: bytes, offset: int, points: list[int]) -> _FramedCurve | None:
    fields = _curve_fields(payload, offset)
    if fields not in (offset + 56, offset + 64):
        return None
    selector = _u16(payload, offset + 37)
    if selector not in (4, 12) or selector & 1:
        return None
    start, end = _u16(payload, fields), _u16(payload, fields + 2)
    sense = _i32(payload, fields + 16)
    code = _u32(payload, offset + 17)
    state = _u16(payload, offset + 29)
    profile = payload[offset + 23:offset + 27] == _PROFILE
    if profile and selector == 4 and state == 0 and code == 0 and start != end:
        return None
    construction = bool(selector & 8) or (
        state == 0 and not (profile and selector == 4 and code == 1)
    )
    if sense in (-1, 1):
        if fields + 38 <= len(payload) and payload[fields + 22:fields + 38] == _MINUS2 * 4:
            return _FramedCurve(
                offset,
                tuple(points),
                start,
                end,
                _u16(payload, fields + 20),
                sense,
                construction,
                "framed-circle" if start == end else "framed-arc",
            )
        axis = tuple(_u16(payload, fields + relative) for relative in (22, 24, 26, 28)) if fields + 40 <= len(payload) else ()
        if (
            len(axis) == 4
            and all(index < len(points) for index in axis)
            and _u16(payload, fields + 20) < len(points)
            and _zero(payload, fields + 30, fields + 40)
        ):
            return _FramedCurve(
                offset,
                tuple(points),
                start,
                end,
                _u16(payload, fields + 20),
                sense,
                construction,
                "framed-ellipse",
                axis,
            )
        if (
            fields + 48 <= len(payload)
            and payload[fields + 24:fields + 32] == _MINUS2 * 2
            and _f64(payload, fields + 32) == 1.0
            and _f64(payload, fields + 40) == 0.5
            and start < len(points)
            and end < len(points)
            and _u16(payload, fields + 20) < len(points)
            and (
                b"sgParabolaHandle" in payload[points[start]:offset]
                or b"sgParabolaHandle" in payload[points[end]:offset]
            )
        ):
            return _FramedCurve(
                offset,
                tuple(points),
                start,
                end,
                _u16(payload, fields + 20),
                sense,
                construction,
                "framed-parabola",
            )
        return None
    if (
        sense & 0xFFFF == 0
        and start != end
        and (
            not _object_index_line(payload, offset, selector)
            or _continued_roster_line(payload, offset, selector)
        )
    ):
        return _FramedCurve(offset, tuple(points), start, end, None, sense, construction, "framed-line")
    return None


def _framed_curves(payload: bytes, axis_points: Container[int] = ()) -> dict[int, _FramedCurve]:
    heads = _record_heads(payload)
    curves: dict[int, _FramedCurve] = {}
    index = 0
    while index < len(heads):
        sketch = _sketch_at(payload, heads, index)
        if sketch is None:
            index += 1
            continue
        points, records = sketch
        forms = {}
        for offset in records:
            curve = _framed_form(payload, offset, points)
            if curve is not None:
                forms[offset] = curve
        if _object_index(payload, points[0]) is None and b"sgParabolaHandle" not in payload:
            boundaries = set(_current_positions(payload)) | {len(payload)}
            for curve in forms.values():
                references = [curve.start, curve.end]
                if curve.center is not None:
                    references.append(curve.center)
                if curve.axis_points is not None:
                    references.extend(curve.axis_points)
                if any(reference >= len(points) for reference in references) or any(
                    _read_point(payload, point, boundaries, axis_point=point in axis_points) is None
                    for point in (points[reference] for reference in references)
                ):
                    forms = {}
                    break
        curves.update(forms)
        index += len(points) + len(records)
    return curves


def construction_line_point_records(payload: bytes, start: int, end: int, entity: int) -> tuple[int, ...]:
    """Return point records in the construction-line roster bound to the axis handle."""
    lines = [
        curve for offset, curve in _framed_curves(payload, range(start + 1, end)).items()
        if start < offset < end - 92
        and curve.layout == "framed-line"
        and curve.construction
        and _u16(payload, offset + 37) == 12
        and _curve_fields(payload, offset) == offset + 64
        and _record_head(payload, offset + 92)
        and _nonnull32(payload, offset + 88)
    ]
    matches = [line for line in lines if _u32(payload, line.offset + 84) == entity]
    if len(matches) != 1:
        return ()
    roster = matches[0].point_offsets
    if not all(start < point < end for point in roster):
        return ()
    return tuple(sorted({roster[index] for line in lines if line.point_offsets == roster
                         for index in (line.start, line.end) if index < len(roster)}))


def _identity() -> dict[str, Any]:
    return {
        "rotation": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
        "origin": [0.0, 0.0, 0.0],
        "scale": 1.0,
    }


def _xy(point: _Point) -> tuple[float, float]:
    return point.at[0], point.at[1]


def _close(left: tuple[float, float], right: tuple[float, float]) -> bool:
    return abs(left[0] - right[0]) <= _TOLERANCE_MM and abs(left[1] - right[1]) <= _TOLERANCE_MM


def _unique_xy(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    unique: list[tuple[float, float]] = []
    for point in points:
        if not any(_close(point, existing) for existing in unique):
            unique.append(point)
    return unique


def _line(start: _Point, end: _Point) -> dict[str, Any] | None:
    if _close(_xy(start), _xy(end)):
        return None
    return {"kind": "line", "construction": False, "start": list(start.at), "end": list(end.at)}


def _emit_ellipse(
    curve: _FramedCurve,
    start: _Point,
    end: _Point,
    point: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    center = point(curve.center, "center")
    if isinstance(center, str):
        return None, f"framed-ellipse at {curve.offset}: {center}"
    if curve.axis_points is None:
        return None, f"framed-ellipse at {curve.offset}: missing axis roster"
    axes = []
    for position, index in enumerate(curve.axis_points):
        axis = point(index, f"axis {position}")
        if isinstance(axis, str):
            return None, f"framed-ellipse at {curve.offset}: {axis}"
        axes.append(axis)
    center_xy = _xy(center)
    first = (axes[0].at[0] - center_xy[0], axes[0].at[1] - center_xy[1])
    second = (axes[1].at[0] - center_xy[0], axes[1].at[1] - center_xy[1])
    first_length = math.hypot(*first)
    second_length = math.hypot(*second)
    for axis_index, axis in ((0, axes[2]), (1, axes[3])):
        reflected = (
            2.0 * center_xy[0] - axis.at[0],
            2.0 * center_xy[1] - axis.at[1],
        )
        if not _close(reflected, _xy(axes[axis_index])):
            return None, f"framed-ellipse at {curve.offset}: axis endpoints are not reflections"
    if first_length <= _TOLERANCE_MM or second_length <= _TOLERANCE_MM:
        return None, f"framed-ellipse at {curve.offset}: zero axis length"
    perpendicular = first[0] * second[0] + first[1] * second[1]
    if abs(perpendicular) > _TOLERANCE_MM * max(1.0, first_length * second_length):
        return None, f"framed-ellipse at {curve.offset}: axes are not perpendicular"
    major_index = 0 if first_length >= second_length else 1
    major = axes[major_index]
    minor = axes[1 - major_index]
    major_length = max(first_length, second_length)
    minor_length = min(first_length, second_length)
    if major_length - minor_length <= _TOLERANCE_MM:
        return None, f"framed-ellipse at {curve.offset}: equal axis lengths"
    major_vector = (major.at[0] - center_xy[0], major.at[1] - center_xy[1])
    minor_vector = (minor.at[0] - center_xy[0], minor.at[1] - center_xy[1])
    for bound in (start, end):
        delta = (bound.at[0] - center_xy[0], bound.at[1] - center_xy[1])
        u = (delta[0] * major_vector[0] + delta[1] * major_vector[1]) / (major_length * major_length)
        v = (delta[0] * minor_vector[0] + delta[1] * minor_vector[1]) / (minor_length * minor_length)
        equation = u * u + v * v
        if not math.isfinite(equation) or abs(equation - 1.0) > 1.0e-7:
            return None, f"framed-ellipse at {curve.offset}: bound is off the ellipse"
    if curve.start != curve.end and curve.sense < 0:
        return None, f"framed-ellipse at {curve.offset}: bounded clockwise trimming is unsupported"
    return {
        "kind": "ellipse",
        "construction": curve.construction,
        "center": list(center.at),
        "major": list(major.at),
        "minor": list(minor.at),
        "start": list(start.at),
        "end": list(end.at),
    }, None


def _emit_parabola(
    curve: _FramedCurve,
    start: _Point,
    end: _Point,
    point: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    vertex = point(curve.center, "vertex")
    if isinstance(vertex, str):
        return None, f"framed-parabola at {curve.offset}: {vertex}"
    chord = (end.at[0] - start.at[0], end.at[1] - start.at[1])
    chord_length = math.hypot(*chord)
    midpoint = ((start.at[0] + end.at[0]) * 0.5, (start.at[1] + end.at[1]) * 0.5)
    height_vector = (midpoint[0] - vertex.at[0], midpoint[1] - vertex.at[1])
    height = math.hypot(*height_vector)
    if chord_length <= _TOLERANCE_MM or height <= _TOLERANCE_MM:
        return None, f"framed-parabola at {curve.offset}: degenerate endpoint chord or vertex"
    perpendicular = chord[0] * height_vector[0] + chord[1] * height_vector[1]
    if abs(perpendicular) > _TOLERANCE_MM * chord_length * height:
        return None, f"framed-parabola at {curve.offset}: vertex is off the endpoint perpendicular bisector"
    focal_length = chord_length * chord_length / (16.0 * height)
    if not math.isfinite(focal_length) or focal_length <= _TOLERANCE_MM:
        return None, f"framed-parabola at {curve.offset}: invalid focal length"
    chord_unit = (chord[0] / chord_length, chord[1] / chord_length)
    opening_unit = (height_vector[0] / height, height_vector[1] / height)
    through_points = []
    for index in range(3):
        along = (index / 2.0 - 0.5) * chord_length
        rise = along * along / (4.0 * focal_length)
        through_points.append([
            vertex.at[0] + along * chord_unit[0] + rise * opening_unit[0],
            vertex.at[1] + along * chord_unit[1] + rise * opening_unit[1],
            0.0,
        ])
    if not all(math.isfinite(value) for sample in through_points for value in sample):
        return None, f"framed-parabola at {curve.offset}: non-finite evaluation"
    return {"kind": "spline", "construction": curve.construction, "through_points": through_points}, None


def _ellipse_point(payload: bytes, curve: _FramedCurve, index: int, role: str) -> _Point | None:
    """Resolve a center or plain axis point on the indexed ellipse roster."""
    if role != "center" and not role.startswith("axis "):
        return None
    offset = curve.point_offsets[index]
    end = curve.point_offsets[index + 1] if index + 1 < len(curve.point_offsets) else curve.offset
    size = end - offset
    if size not in (142, 162) or payload[offset + 23:offset + 27] != _GEOMETRY:
        return None
    at = _point_common(payload, offset, size)
    if at is None or not _zero(payload, offset + 96, offset + 138):
        return None
    if role == "center":
        if size != 142 or payload[offset + 82:offset + 96] != struct.pack("<5Hi", 0, 1, 0, 0, 1, -2):
            return None
        if payload[offset + 138:end] != _FF4:
            return None
    else:
        if payload[offset + 82:offset + 96] != struct.pack("<5Hi", 3, 1, 0, 0, 0, -2):
            return None
        if size == 162 and payload[offset + 138:end] != struct.pack("<10xI6xI", 1, 1):
            # Saving an undimensioned full ellipse again assigns serial 1
            # to its only curve. That serial occupies the final eight-byte
            # join between the last point and the curve's object index.
            saved_single_ellipse = (
                role == "axis 3" and index == 5 and len(curve.point_offsets) == 6
                and curve.center == 0 and curve.start == curve.end == 1
                and curve.axis_points == (2, 3, 4, 5) and end == curve.offset
                and payload[offset + 138:end] == struct.pack("<10xI2xII", 1, 1, 1)
            )
            if not saved_single_ellipse:
                return None
        if size == 142 and not _nonnull32(payload, offset + 138):
            return None
    return _Point(offset, _object_index(payload, offset), at, "indexed-ellipse-point")


# Point records named by a framed curve's own roster whose tail layout is not one of the
# measured _read_point layouts (other relation tails, or the 0x05 selector of points SOLIDWORKS
# 2016-2023 saves with an extra flag). The roster proves the record is a point; only the guarded
# common head and its coordinates are read. A wrong coordinate cannot pass the rebuild's shape check.
_ROSTER_SELECTORS = (_SELECTOR_04, b"\x00\x00\x05\x00")


def _roster_point(payload: bytes, offset: int) -> _Point | None:
    for read, size in ((_point_common, 82), (_point56_common, 74)):
        if offset < 4 or offset + size > len(payload) or payload[offset + 35:offset + 39] not in _ROSTER_SELECTORS:
            continue
        head = payload[offset:offset + 35] + _SELECTOR_04 + payload[offset + 39:offset + size]
        at = read(head, 0, size)
        if at is not None:
            return _Point(offset, _object_index(payload, offset), at, "roster-point")
    return None


def _emit_framed(
    payload: bytes,
    curve: _FramedCurve,
    by_offset: dict[int, _Point],
) -> tuple[dict[str, Any] | None, str | None]:
    def point(index: int, role: str) -> _Point | str:
        if index >= len(curve.point_offsets):
            return f"{role} point-record index {index} is outside the roster"
        offset = curve.point_offsets[index]
        resolved = by_offset.get(offset)
        if resolved is None and curve.layout == "framed-ellipse":
            resolved = _ellipse_point(payload, curve, index, role)
        if resolved is None and curve.layout in ("framed-line", "framed-arc", "framed-circle", "framed-ellipse"):
            resolved = _roster_point(payload, offset)
        return resolved if resolved is not None else f"{role} point record {index} at {offset} is unread"

    start = point(curve.start, "start")
    if isinstance(start, str):
        return None, f"{curve.layout} at {curve.offset}: {start}"
    end = point(curve.end, "end")
    if isinstance(end, str):
        return None, f"{curve.layout} at {curve.offset}: {end}"
    if curve.layout == "framed-ellipse":
        return _emit_ellipse(curve, start, end, point)
    if curve.layout == "framed-parabola":
        return _emit_parabola(curve, start, end, point)
    if curve.layout == "framed-line":
        segment = _line(start, end)
        if segment is None:
            return None, f"framed-line at {curve.offset}: zero-length line"
        segment["construction"] = curve.construction
        return segment, None
    if curve.center is None:
        return None, f"{curve.layout} at {curve.offset}: missing center index"
    center = point(curve.center, "center")
    if isinstance(center, str):
        return None, f"{curve.layout} at {curve.offset}: {center}"
    center_xy = _xy(center)
    start_radius = math.hypot(start.at[0] - center_xy[0], start.at[1] - center_xy[1])
    end_radius = math.hypot(end.at[0] - center_xy[0], end.at[1] - center_xy[1])
    tolerance = _TOLERANCE_MM * max(1.0, start_radius, end_radius)
    if start_radius <= _TOLERANCE_MM or abs(start_radius - end_radius) > tolerance:
        return None, f"{curve.layout} at {curve.offset}: endpoint radii differ"
    full_circle = curve.layout == "framed-circle"
    if not full_circle and _close(_xy(start), _xy(end)):
        return None, f"framed-arc at {curve.offset}: coincident endpoints"
    return {
        "kind": "arc",
        "construction": curve.construction,
        "center": list(center.at),
        "start": list(start.at),
        "end": list(end.at) if not full_circle else list(start.at),
        "radius": start_radius,
        "full_circle": full_circle,
        "direction": curve.sense,
    }, None


def _minor_arc(
    center: tuple[float, float],
    start: _Point,
    end: _Point,
    reverse: bool,
) -> dict[str, Any] | None:
    if reverse:
        start, end = end, start
    sx, sy = _xy(start)
    ex, ey = _xy(end)
    radius = math.hypot(sx - center[0], sy - center[1])
    if radius <= _TOLERANCE_MM:
        return None
    start_angle = math.atan2(sy - center[1], sx - center[0])
    end_angle = math.atan2(ey - center[1], ex - center[0])
    sweep = (end_angle - start_angle) % math.tau
    if sweep > math.pi + 1.0e-12:
        start, end = end, start
        start_angle, end_angle = end_angle, start_angle
        sweep = math.tau - sweep
    if sweep <= 1.0e-12:
        return None
    return {
        "kind": "arc",
        "construction": False,
        "center": [center[0], center[1], 0.0],
        "start": list(start.at),
        "end": list(end.at),
        "radius": radius,
        "full_circle": False,
        "direction": 1,
    }


def _resolve_endpoints(curve: _Curve92, by_object: dict[int, list[_Point]]) -> tuple[_Point, _Point] | str:
    resolved = []
    for identifier in curve.endpoints:
        candidates = by_object.get(identifier, [])
        if len(candidates) != 1:
            return f"object {identifier} has {len(candidates)} coordinate matches"
        resolved.append(candidates[0])
    if resolved[0].offset == resolved[1].offset:
        return "both endpoint references select the same marker"
    return resolved[0], resolved[1]


def _emit_curve(
    curve: _Curve92,
    points: list[_Point],
    by_object: dict[int, list[_Point]],
) -> tuple[dict[str, Any] | None, str | None]:
    endpoints = _resolve_endpoints(curve, by_object)
    if isinstance(endpoints, str):
        return None, f"{curve.layout} at {curve.offset}: {endpoints}"
    start, end = endpoints
    if curve.code == 1:
        segment = _line(start, end)
        return segment, None if segment is not None else f"{curve.layout} at {curve.offset}: zero-length line"

    centers = []
    for candidate in points:
        if candidate.offset in (start.offset, end.offset):
            continue
        center = _xy(candidate)
        first_radius = math.hypot(start.at[0] - center[0], start.at[1] - center[1])
        second_radius = math.hypot(end.at[0] - center[0], end.at[1] - center[1])
        tolerance = _TOLERANCE_MM * max(1.0, first_radius, second_radius)
        if first_radius > _TOLERANCE_MM and abs(first_radius - second_radius) <= tolerance:
            centers.append(center)
    centers = _unique_xy(centers)
    if len(centers) > 1:
        return None, f"{curve.layout} at {curve.offset}: {len(centers)} distinct arc centers match"
    if not centers:
        segment = _line(start, end)
        return segment, None if segment is not None else f"{curve.layout} at {curve.offset}: zero-length bounded curve"
    segment = _minor_arc(centers[0], start, end, curve.reverse_center_sweep)
    return segment, None if segment is not None else f"{curve.layout} at {curve.offset}: invalid minor arc"


def _emit_circle(
    circle: _Circle112,
    points: list[_Point],
    by_object: dict[int, list[_Point]],
) -> tuple[dict[str, Any] | None, str | None]:
    if not points:
        return None, f"{circle.layout} at {circle.offset}: empty point roster"
    center = _xy(points[0])
    candidates = list(by_object.get(circle.radial_index, []))
    roster_index = circle.radial_index - 1
    if 0 <= roster_index < len(points):
        candidates.append(points[roster_index])
    radials = []
    for candidate in candidates:
        radial = _xy(candidate)
        radius = math.hypot(radial[0] - center[0], radial[1] - center[1])
        if math.isfinite(radius) and radius > _TOLERANCE_MM:
            radials.append(radial)
    radials = _unique_xy(radials)
    if len(radials) != 1:
        return None, f"{circle.layout} at {circle.offset}: {len(radials)} distinct radial points match"
    radial = radials[0]
    radius = math.hypot(radial[0] - center[0], radial[1] - center[1])
    return {
        "kind": "arc",
        "construction": False,
        "center": [center[0], center[1], 0.0],
        "start": [radial[0], radial[1], 0.0],
        "end": [radial[0], radial[1], 0.0],
        "radius": radius,
        "full_circle": True,
        "direction": circle.direction,
    }, None


def read_marker_sketches(
    payload: bytes,
    names: list[NameRecord],
    errors: list[dict],
    *,
    axis_points: Container[int] = (),
    stock_axis_points: dict[int, list[float]] | None = None,
    decoded_ellipses: set[int] | None = None,
) -> list[SketchRecord]:
    """Decode guarded current sketch markers into feature-owned neutral records.

    The nearest preceding ``NameRecord`` owns each marker.  Unsupported layouts
    are skipped.  A supported layout with unresolved or conflicting references
    produces a warning in its owner's ``SketchRecord``.
    """

    marker_list = _current_positions(payload)
    markers = set(marker_list)
    name_offsets = sorted({name.offset for name in names if 0 <= name.offset <= len(payload)})
    terminal_boundaries = set(name_offsets)
    terminal_boundaries.add(len(payload))
    boundaries = markers | terminal_boundaries
    framed = _framed_curves(payload, axis_points)
    groups: dict[int, list[tuple[str, Any]]] = {}

    for offset in marker_list:
        decoded: tuple[str, Any] | None = None
        point = _read_point(payload, offset, boundaries, axis_point=offset in axis_points)
        if point is None and stock_axis_points and offset in stock_axis_points:
            point = _Point(offset, _object_index(payload, offset), tuple(stock_axis_points[offset]), "stock-revolve-axis-point")
        if point is not None:
            decoded = ("point", point)
        elif offset in framed:
            decoded = ("framed", framed[offset])
        else:
            curve = _read_curve92(payload, offset, markers, terminal_boundaries)
            if curve is not None:
                decoded = ("curve", curve)
            else:
                circle = _read_circle112(payload, offset, markers, terminal_boundaries)
                if circle is not None:
                    decoded = ("circle", circle)
        if decoded is None:
            continue
        owner_index = bisect.bisect_right(name_offsets, offset) - 1
        if owner_index < 0:
            item = decoded[1]
            errors.append(diagnostic(
                f"sketch marker {offset}",
                f"{item.layout} has no preceding feature NameRecord",
            ))
            continue
        groups.setdefault(name_offsets[owner_index], []).append(decoded)

    sketches = []
    feature_offsets = sorted(name.offset for name in names if name.object_id is not None)
    for owner_offset, items in groups.items():
        sketch = SketchRecord(owner_offset=owner_offset, to_model=_identity())
        points = [item for kind, item in items if kind == "point"]
        points.sort(key=lambda point: point.offset)
        by_object: dict[int, list[_Point]] = {}
        by_offset: dict[int, _Point] = {}
        for point in points:
            sketch.points.append({"index": len(sketch.points), "at": list(point.at)})
            by_offset[point.offset] = point
            if point.object_index is not None:
                by_object.setdefault(point.object_index, []).append(point)
        for kind, item in items:
            if kind == "curve":
                if item.chain_end and isinstance(_resolve_endpoints(item, by_object), str):
                    # The zero-tail end of a continued geometry chain (a dimension such as
                    # a two-line angle follows it) whose end points are not marker points:
                    # it belongs to the skipped chain, and the legacy reader reads its line.
                    continue
                segment, warning = _emit_curve(item, points, by_object)
            elif kind == "circle":
                segment, warning = _emit_circle(item, points, by_object)
            elif kind == "framed":
                segment, warning = _emit_framed(payload, item, by_offset)
            else:
                continue
            if segment is not None:
                segment["index"] = len(sketch.segments)
                segment["native_id"] = _u32(payload, item.offset - 8)
                mark_unused(segment, payload, item.offset)
                sketch.segments.append(segment)
                if decoded_ellipses is not None and segment["kind"] == "ellipse":
                    decoded_ellipses.add(item.offset)
            if warning is not None:
                sketch.warnings.append(warning)
        if len(sketch.segments) == 4 and len(sketch.points) >= 4 and sketch.points[0]["at"] == [0.0, 0.0, 0.0]:
            boundary = bisect.bisect_right(feature_offsets, owner_offset)
            end = feature_offsets[boundary] if boundary < len(feature_offsets) else len(payload)
            projection = payload.find(_ORIGIN_NAME, owner_offset, end)
            if projection >= 0:
                sketch.corner_on_origin = sum(payload.count(relation, projection + len(_ORIGIN_NAME), end)
                                              for relation in _RECTANGLE_ORIGIN_RELATIONS) == 1
        if sketch.points or sketch.segments or sketch.warnings:
            sketches.append(sketch)
    return sketches
