# SPDX-License-Identifier: LGPL-2.1-or-later
"""Decode guarded raw point and segment arrays from native sketch streams.

The generic record framing and field meanings were independently checked
against native files. Public OpenSW research documented the same array
family. This implementation uses feature ownership, live flags, complete
point rosters and geometric validation before emitting neutral records.
"""

from __future__ import annotations

import bisect
import math
import struct
from typing import Any

from .legacy_markers import _arc, _line
from .model import NameRecord, ScalarRecord, SketchRecord
from .slots import assemble_slots
from .unused_segments import mark_unused

__all__ = ["read_raw_array_sketches"]

_NEG_ONE_F32 = b"\x00\x00\x80\xbf"
_POINT = b"\x1e\x00"
_ARC = b"\xfe\xff\xff\xff"
_OLD = 0x01
_LIVE = 0x04
_CONSTRUCTION = 0x08
_SERVICE = 0xFFFE
_MAX_RECORDS = 4096
_TOLERANCE_MM = 1.0e-8


def _u16(payload: bytes, offset: int) -> int:
    return struct.unpack_from("<H", payload, offset)[0]


def _i32(payload: bytes, offset: int) -> int:
    return struct.unpack_from("<i", payload, offset)[0]


def _f64(payload: bytes, offset: int) -> float:
    return struct.unpack_from("<d", payload, offset)[0]


def _record_heads(payload: bytes) -> list[int]:
    heads = []
    cursor = 0
    while True:
        marker = payload.find(_NEG_ONE_F32, cursor)
        if marker < 0:
            return heads
        head = marker - 13
        if (
            head >= 0
            and payload[head:head + 2] == b"\xff\xff"
            and payload[head + 5:head + 9] == b"\xff" * 4
            and payload[head + 11:head + 13] == b"\xff\xff"
        ):
            heads.append(head)
        cursor = marker + 1


def _tables(payload: bytes, heads: list[int]) -> list[tuple[int, tuple[int, ...], bool]]:
    tables = []
    index = 0
    while index < len(heads):
        first = heads[index]
        if first < 14:
            index += 1
            continue
        count = _u16(payload, first - 14)
        if not 1 <= count <= min(_MAX_RECORDS, len(heads) - index):
            index += 1
            continue
        records = tuple(heads[index:index + count])
        point_count = sum(payload[offset + 64:offset + 66] == _POINT for offset in records)
        tables.append((first, records, point_count >= count / 2))
        index += count
    return tables


def _point(payload: bytes, offset: int) -> tuple[float, float, float] | None:
    if offset < 0 or offset + 82 > len(payload) or payload[offset + 64:offset + 66] != _POINT:
        return None
    x, y = _f64(payload, offset + 66) * 1000.0, _f64(payload, offset + 74) * 1000.0
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return x, y, 0.0


def _identity() -> dict[str, Any]:
    return {
        "rotation": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
        "origin": [0.0, 0.0, 0.0],
        "scale": 1.0,
    }


def _segment(
    payload: bytes,
    offset: int,
    roster: list[tuple[float, float, float] | None],
) -> dict | None:
    if offset < 4 or offset + 90 > len(payload):
        return None
    identifier = _i32(payload, offset - 4)
    if not 0 <= identifier < _SERVICE:
        return None
    flags = _u16(payload, offset + 37)
    if flags & _OLD or not flags & _LIVE:
        return None
    construction = bool(flags & _CONSTRUCTION)
    if not construction and _u16(payload, offset + 68) == 0:
        return None
    start_index, end_index = _u16(payload, offset + 64), _u16(payload, offset + 66)
    if start_index >= len(roster) or end_index >= len(roster):
        return None
    start, end = roster[start_index], roster[end_index]
    if start is None or end is None:
        return None
    if payload[offset + 86:offset + 90] == _ARC:
        center_index = _u16(payload, offset + 84)
        sense = _i32(payload, offset + 80)
        if center_index >= len(roster) or sense not in (-1, 1):
            return None
        center = roster[center_index]
        if center is None:
            return None
        segment, _warning = _arc(
            start, end, center, sense, construction, start_index == end_index
        )
        return segment
    if _u16(payload, offset + 80) != 0 or start_index == end_index:
        return None
    if math.dist(start, end) <= _TOLERANCE_MM:
        return None
    return _line(start, end, construction)


def read_raw_array_sketches(
    payload: bytes,
    names: list[NameRecord],
    errors: list[dict],
    scalars: tuple[ScalarRecord, ...] | list[ScalarRecord] = (),
) -> list[SketchRecord]:
    """Return sketches with at least one validated live segment.

    Point-table positions, rather than coordinate equality, resolve curve
    references. Service rows remain in the roster so those positions are
    stable. Unsupported ellipse and spline records stay absent.
    """

    del errors  # Unsupported raw-array candidates are silent by design.
    tables = _tables(payload, _record_heads(payload))
    owners = sorted({name.offset for name in names if name.object_id is not None and 0 <= name.offset <= len(payload)})
    sketches = []
    for index, (first, point_records, is_points) in enumerate(tables):
        if not is_points:
            continue
        owner_index = bisect.bisect_right(owners, first) - 1
        if owner_index < 0:
            continue
        owner_offset = owners[owner_index]
        boundary = owners[owner_index + 1] if owner_index + 1 < len(owners) else len(payload)
        roster = [_point(payload, offset) for offset in point_records]
        sketch = SketchRecord(owner_offset=owner_offset, to_model=_identity())
        for coordinates in roster:
            if coordinates is not None:
                sketch.points.append({"index": len(sketch.points), "at": list(coordinates)})
        curve_tables = []
        for _table_first, records, table_is_points in tables[index + 1:]:
            if table_is_points:
                break
            slots = []
            for offset in records:
                if offset >= boundary:
                    continue
                segment = _segment(payload, offset, roster)
                if segment is not None:
                    segment["index"] = len(sketch.segments)
                    segment["native_id"] = int.from_bytes(payload[offset - 8:offset - 4], "little")
                    mark_unused(segment, payload, offset)
                    sketch.segments.append(segment)
                slots.append(segment)
            if slots:
                curve_tables.append(slots)
        if sketch.segments:
            if payload.find(b"sgSlot_c", first, boundary) >= 0:
                sketch.slots = assemble_slots(payload, first, boundary, point_records, roster, curve_tables, names, scalars)
            sketches.append(sketch)
    return sketches
