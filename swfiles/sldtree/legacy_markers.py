# SPDX-License-Identifier: LGPL-2.1-or-later
"""Conservative reader for legacy ``sgSketch`` marker record lists.

Layout research is based on cadmpeg (Apache-2.0), especially
``resolved_features/sketch_lists.rs``, ``markers.rs``, ``curves.rs``, and
``endpoints.rs``.  This module is independent of cadmpeg and uses only the
Python standard library.

The supported legacy prefixes are ``ff ff 1f 00 01`` and ``ff ff 07 00 01``.
The same short and padded positional record-list layouts also occur with the
current ``ff ff 1f 00 03`` prefix.  Only complete record lists are admitted;
ordinary non-roster current markers remain owned by ``sketch_markers.py``.

Native coordinates are metres in sketch space.  Output coordinates are
millimetres.  Curves are decoded only from a complete point/curve record list,
with zero-based references into that list's point records.  No coordinates or
curve kinds are inferred from names, dimensions, B-reps, or final solids.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
import math
import re
import struct
from typing import Any

from .model import NameRecord, SketchRecord, error as diagnostic
from .unused_segments import mark_unused

__all__ = ["read_legacy_sketches"]

_EXTENDED = b"\xff\xff\x1f\x00\x01"
_COMPACT = b"\xff\xff\x07\x00\x01"
_CURRENT = b"\xff\xff\x1f\x00\x03"
_LEGACY_PREFIXES = (_EXTENDED, _COMPACT)
_NEG_ONE_F32 = b"\x00\x00\x80\xbf"
_MINUS2 = b"\xfe\xff\xff\xff"
_SENTINEL32 = 0xFFFFFFFF
_POINT_MASKS = {0x12, 0x13, 0x16, 0x1A, 0x1E, 0x1F}
_SPATIAL_MASKS = {0x0E, 0x0F}
_TOLERANCE_MM = 1.0e-8
_MAX_SKETCH_POINTS = 4096


@dataclass(frozen=True)
class _RecordList:
    first: int
    points: tuple[int, ...]
    curves: tuple[int, ...]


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


def _record_head(payload: bytes, offset: int) -> bool:
    return (
        0 <= offset <= len(payload) - 39
        and payload[offset:offset + 5] in (_EXTENDED, _COMPACT, _CURRENT)
        and payload[offset + 13:offset + 17] == _NEG_ONE_F32
        and payload[offset + 31:offset + 35] == _NEG_ONE_F32
    )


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


def _external_record(payload: bytes, offset: int) -> bool:
    return offset + 37 <= len(payload) and _u16(payload, offset + 35) != 0


def _record_fields(payload: bytes, offset: int) -> int | None:
    """Return fields for a guarded wide record, never a compact body."""

    if _external_record(payload, offset) or offset + 56 > len(payload):
        return None
    padded = offset + 64 <= len(payload) and _zero(payload, offset + 56, offset + 64)
    return offset + 64 if padded else offset + 56


def _curve_fields(payload: bytes, offset: int) -> int | None:
    fields = _record_fields(payload, offset)
    if fields is None or fields + 16 > len(payload):
        return None
    return fields if _f64(payload, fields + 8) == -1.0 else None


def _point_record(payload: bytes, offset: int) -> bool:
    fields = _record_fields(payload, offset)
    if fields is None or fields + 2 > len(payload) or _curve_fields(payload, offset) is not None:
        return False
    return _u16(payload, fields) in _POINT_MASKS | _SPATIAL_MASKS


def _placeholder_record(payload: bytes, offset: int) -> bool:
    return (
        offset + 39 <= len(payload)
        and _u16(payload, offset + 37) & 1
        and not _external_record(payload, offset)
        and not _point_record(payload, offset)
        and _curve_fields(payload, offset) is None
    )


def _inactive_point_slot(payload: bytes, offset: int) -> bool:
    """A retired compact point still consumes its original list index."""
    if (offset < 4 or payload[offset:offset + 5] != _COMPACT
            or _u32(payload, offset - 4) != _SENTINEL32
            or not _placeholder_record(payload, offset)):
        return False
    fields = _record_fields(payload, offset)
    return fields is not None and fields + 2 <= len(payload) and _u16(payload, fields) == 0x10


def _point_coordinates(payload: bytes, offset: int) -> tuple[float, float, float] | None:
    if not _point_record(payload, offset):
        return None
    fields = _record_fields(payload, offset)
    assert fields is not None
    mask = _u16(payload, fields)
    if fields + 18 > len(payload):
        return None
    x, y = _f64(payload, fields + 2), _f64(payload, fields + 10)
    if mask in _SPATIAL_MASKS:
        if fields + 26 > len(payload):
            return None
        z = _f64(payload, fields + 18)
        if not math.isfinite(z) or abs(z) > 1.0e-12:
            return None
    x, y = x * 1000.0, y * 1000.0
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return x, y, 0.0


def _sketch_at(payload: bytes, heads: list[int], first: int, *, point_test=_point_record) -> _RecordList | None:
    head = heads[first]
    header = head - 14
    if header < 0 or head < 4:
        return None
    count = _u32(payload, header)
    if (
        count == 0
        or count > _MAX_SKETCH_POINTS
        or _u16(payload, header + 4) != 0
        or _u16(payload, header + 8) != 0
        or _u32(payload, header + 10) != _u32(payload, head - 4)
        or _u32(payload, header + 10) == 0
        or (_u32(payload, header + 10) == _SENTINEL32 and b"sgParabolaHandle" not in payload)
        or first + count > len(heads)
    ):
        return None
    points = tuple(heads[first:first + count])
    if len(set(points)) != count:
        return None
    if not all(point_test(payload, point) or _external_record(payload, point)
               or _inactive_point_slot(payload, point) for point in points):
        return None
    run = []
    for curve in heads[first + count:]:
        if _curve_fields(payload, curve) is None and not _external_record(payload, curve):
            break
        run.append(curve)
    real_curves = [curve for curve in run if _curve_fields(payload, curve) is not None]
    if not real_curves:
        return None
    curves = tuple(run[:run.index(real_curves[-1]) + 1])
    return _RecordList(head, points, curves)


def _raw_sketch_at(payload: bytes, heads: list[int], first: int, *, point_test=_point_record) -> _RecordList | None:
    head = heads[first]
    header = head - 14
    if header < 0 or head < 4:
        return None
    count = _u16(payload, header)
    object_id = _u32(payload, header + 10)
    if (
        not 1 <= count <= _MAX_SKETCH_POINTS
        or _u16(payload, header + 4) != 1
        or _u16(payload, header + 6) != 0
        or _u16(payload, header + 8) != 0
        or object_id in (0, _SENTINEL32)
        or object_id != _u32(payload, head - 4)
        or first + count > len(heads)
    ):
        return None
    points = tuple(heads[first:first + count])
    if not all(
        point_test(payload, point) or _external_record(payload, point) or _placeholder_record(payload, point)
        for point in points
    ):
        return None
    run = []
    for curve in heads[first + count:]:
        if _curve_fields(payload, curve) is None and not _external_record(payload, curve):
            break
        run.append(curve)
    real_curves = [curve for curve in run if _curve_fields(payload, curve) is not None]
    if not real_curves:
        return None
    curves = tuple(run[:run.index(real_curves[-1]) + 1])
    return _RecordList(head, points, curves)


def _record_lists(payload: bytes) -> list[_RecordList]:
    heads = _record_heads(payload)
    lists = []
    index = 0
    while index < len(heads):
        record_list = _sketch_at(payload, heads, index) or _raw_sketch_at(payload, heads, index)
        if record_list is None:
            index += 1
            continue
        lists.append(record_list)
        index += len(record_list.points) + len(record_list.curves)
    return lists


def _identity() -> dict[str, Any]:
    return {
        "rotation": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
        "origin": [0.0, 0.0, 0.0],
        "scale": 1.0,
    }


def _line(start: tuple[float, float, float], end: tuple[float, float, float], construction: bool) -> dict[str, Any] | None:
    length = math.dist(start, end)
    if not math.isfinite(length) or length <= _TOLERANCE_MM:
        return None
    return {
        "kind": "line",
        "construction": construction,
        "start": list(start),
        "end": list(end),
    }


def _arc(
    start: tuple[float, float, float],
    end: tuple[float, float, float],
    center: tuple[float, float, float],
    sense: int,
    construction: bool,
    full_circle: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    if not full_circle and math.dist(start, end) <= _TOLERANCE_MM:
        return None, "bounded arc has coincident endpoints"
    start_radius = math.dist(start, center)
    end_radius = math.dist(end, center)
    if not math.isfinite(start_radius) or not math.isfinite(end_radius):
        return None, "non-finite endpoint radius"
    tolerance = _TOLERANCE_MM * max(1.0, start_radius, end_radius)
    if start_radius <= _TOLERANCE_MM or abs(start_radius - end_radius) > tolerance:
        return None, "endpoint radii differ or are zero"
    return {
        "kind": "arc",
        "construction": construction,
        "center": list(center),
        "start": list(start),
        "end": list(start) if full_circle else list(end),
        "radius": start_radius,
        "full_circle": full_circle,
        "direction": sense,
    }, None


def _emit_curve(
    payload: bytes,
    offset: int,
    roster: list[tuple[float, float, float] | None],
) -> tuple[dict[str, Any] | None, str | None]:
    fields = _curve_fields(payload, offset)
    if fields is None:
        return None, None
    selector = _u16(payload, offset + 37)
    if selector & 1:
        return None, None
    start_index, end_index = _u16(payload, fields), _u16(payload, fields + 2)
    sense = _i32(payload, fields + 16)
    construction = bool(selector & 8) or _u16(payload, offset + 29) == 0
    # reader050-ad: construction only by the count at +29 (no 0x08 flag). paddle Sketch1's line
    # (-7, 18) -> (-0.06, 30.02) is one of these, yet the stored solid has it as a solid edge; it stays
    # construction and is marked, so the rebuild may also try it as a region boundary.
    by_count = not selector & 8 and _u16(payload, offset + 29) == 0

    def marked(result):
        segment, warning = result
        if by_count and segment is not None:
            segment["construction_by_count"] = True
        return segment, warning

    def point(index: int, role: str) -> tuple[float, float, float] | str:
        if index >= len(roster):
            return f"{role} point-record index {index} is outside the {len(roster)}-record roster"
        value = roster[index]
        return value if value is not None else f"{role} point-record index {index} is unread"

    if sense in (-1, 1):
        if fields + 38 > len(payload) or payload[fields + 22:fields + 38] != _MINUS2 * 4:
            return None, "arc does not have the complete four-sentinel trailer"
        center_index = _u16(payload, fields + 20)
        start = point(start_index, "start")
        if isinstance(start, str):
            return None, start
        end = point(end_index, "end")
        if isinstance(end, str):
            return None, end
        center = point(center_index, "center")
        if isinstance(center, str):
            return None, center
        return marked(_arc(start, end, center, sense, construction, start_index == end_index))
    if sense & 0xFFFF:
        return None, None
    if start_index == end_index:
        return None, "line has coincident point-record references"
    start = point(start_index, "start")
    if isinstance(start, str):
        return None, start
    end = point(end_index, "end")
    if isinstance(end, str):
        return None, end
    segment = _line(start, end, construction)
    return marked((segment, None)) if segment is not None else (None, "zero-length line")


def _owner_through_attributes(names, first, last, sketch_keys, attribute_keys):
    """Find the enclosing sketch when its property bag contains native attributes."""
    owner = max((name for name in names if name.offset < first
                 and (name.object_id, name.value) in sketch_keys),
                key=lambda name: name.offset, default=None)
    if owner is None:
        return None
    enclosed = sorted((name for name in names if owner.offset < name.offset <= last),
                      key=lambda name: name.offset)
    if not enclosed or (enclosed[0].object_id, enclosed[0].value) not in attribute_keys:
        return None
    if any(name.object_id is not None and (name.object_id, name.value) not in attribute_keys
           for name in enclosed):
        return None
    return owner.offset


_DIMENSION_NAME = re.compile(r"D\d+")


def _feature_owner(offset: int, by_offset: dict[int, str], name_offsets: list[int]) -> int | None:
    """The feature NameRecord that owns a record: the nearest preceding name, read through the
    dimension names (D1, D2, ...) that a feature writes after its own name."""
    index = bisect.bisect_right(name_offsets, offset) - 1
    while index >= 0 and _DIMENSION_NAME.fullmatch(by_offset.get(name_offsets[index], "")):
        index -= 1
    return name_offsets[index] if index >= 0 else None


def _trim_to_owner(record_list: _RecordList, names: list[NameRecord],
                   name_offsets: list[int]) -> tuple[_RecordList, int] | None:
    """A record list that runs on past the next feature name (gear- caddy Sketch4: its five curves,
    then three records under 'depression fillet a'), cut where that feature begins, with its owner.
    Every point record must belong to the list's own feature (dimension names in between count as
    it), and so must the first curve; only a tail of curves under later features is left out."""
    by_offset = {name.offset: name.value for name in names}
    first = _feature_owner(record_list.first, by_offset, name_offsets)
    if first is None or any(_feature_owner(offset, by_offset, name_offsets) != first
                            for offset in record_list.points):
        return None
    curves = list(record_list.curves)
    kept = 0
    while kept < len(curves) and _feature_owner(curves[kept], by_offset, name_offsets) == first:
        kept += 1
    if kept == 0 or kept == len(curves):
        return None
    return _RecordList(record_list.first, record_list.points, tuple(curves[:kept])), first


def _kept_curve(payload, record_list, position, name_offsets, tags):
    """A converted entity's kept copy, or a spline, for a curve record _emit_curve leaves out."""
    from . import converted_curves

    offset = record_list.curves[position]
    if position + 1 < len(record_list.curves):
        end = record_list.curves[position + 1]
    else:
        after = bisect.bisect_right(name_offsets, offset)
        end = name_offsets[after] if after < len(name_offsets) else len(payload)
    fields = _curve_fields(payload, offset)
    if fields is None:
        if not _external_record(payload, offset):
            return None
        if tags is None:
            tags = converted_curves.class_tags(payload)
        return converted_curves.converted_curve(payload, offset, end, tags)
    sense = _i32(payload, fields + 16)
    if sense in (-1, 1) or not sense & 0xFFFF or _u16(payload, offset + 37) & 1:
        return None
    construction = bool(_u16(payload, offset + 37) & 8) or _u16(payload, offset + 29) == 0
    return converted_curves.spline_curve(payload, offset, end, construction)


def read_legacy_sketches(
    payload: bytes,
    names: list[NameRecord],
    errors: list[dict],
    *,
    feature_history=(),
    decoded_ellipses=(),
) -> list[SketchRecord]:
    """Decode guarded legacy sketch record lists into feature-owned records.

    The nearest preceding ``NameRecord`` owns the complete list. An explicitly
    cataloged attribute and its properties can intervene beneath the owning
    sketch. A list that crosses another feature boundary is rejected. Point
    references are zero-based positions in that list, not object identifiers or
    coordinate matches. Unsupported records are skipped silently. A supported curve
    with unresolved or contradictory point references produces a warning.
    """

    name_offsets = sorted({name.offset for name in names if 0 <= name.offset <= len(payload)})
    sketch_keys = {(row["source_id"], row["name"]) for row in feature_history
                   if row["xml_tag"] == "Sketch" and row["kind"] != "Origin"}
    attribute_keys = {(row["source_id"], row["name"]) for row in feature_history
                      if row["kind"] in ("Attribute", "Attribute-Definition")}
    sketch_offsets = {name.offset for name in names if (name.object_id, name.value) in sketch_keys}
    sketches = []
    converted_tags = None
    for record_list in _record_lists(payload):
        records = record_list.points + record_list.curves
        owners = []
        for offset in records:
            owner_index = bisect.bisect_right(name_offsets, offset) - 1
            owners.append(name_offsets[owner_index] if owner_index >= 0 else None)
        unique_owners = set(owners)
        if attribute_keys and not unique_owners <= sketch_offsets:
            declared = _owner_through_attributes(names, records[0], records[-1], sketch_keys, attribute_keys)
            if declared is not None:
                unique_owners = {declared}
        if unique_owners == {None}:
            errors.append(diagnostic(
                f"legacy sketch list {record_list.first}",
                "record list has no preceding feature NameRecord",
            ))
            continue
        if len(unique_owners) != 1 or None in unique_owners:
            trimmed = _trim_to_owner(record_list, names, name_offsets)
            if trimmed is None or (sketch_offsets and trimmed[1] not in sketch_offsets):
                errors.append(diagnostic(
                    f"legacy sketch list {record_list.first}",
                    "record list crosses a feature-name ownership boundary",
                ))
                continue
            record_list, unique_owners = trimmed[0], {trimmed[1]}
        owner_offset = next(iter(unique_owners))
        assert owner_offset is not None
        sketch = SketchRecord(owner_offset=owner_offset, to_model=_identity())
        roster: list[tuple[float, float, float] | None] = []
        for offset in record_list.points:
            coordinates = _point_coordinates(payload, offset)
            roster.append(coordinates)
            if coordinates is not None:
                sketch.points.append({"index": len(sketch.points), "at": list(coordinates)})
            elif not _external_record(payload, offset) and not _placeholder_record(payload, offset):
                sketch.warnings.append(f"legacy-point at {offset}: planar coordinates are unread")
        kept = {}
        for position, offset in enumerate(record_list.curves):
            if offset not in decoded_ellipses and _emit_curve(payload, offset, roster) == (None, None):
                kept[offset] = _kept_curve(payload, record_list, position, name_offsets, converted_tags)
        # Converted entities are read only beside a fit spline made from them (Fit Spline keeps its
        # source chain as construction); elsewhere they stay left out, as before.
        if not any(segment and segment["kind"] == "spline" for segment in kept.values()):
            kept = {offset: segment for offset, segment in kept.items() if segment and segment["kind"] == "spline"}
        for offset in record_list.curves:
            if offset in decoded_ellipses:
                continue
            segment, warning = _emit_curve(payload, offset, roster)
            if segment is None and warning is None:
                segment = kept.get(offset)
            if segment is not None:
                segment["index"] = len(sketch.segments)
                segment["native_id"] = _u32(payload, offset - 8)
                mark_unused(segment, payload, offset)
                sketch.segments.append(segment)
            if warning is not None:
                sketch.warnings.append(f"legacy-curve at {offset}: {warning}")
        if sketch.points or sketch.segments or sketch.warnings:
            sketches.append(sketch)
    return sketches
