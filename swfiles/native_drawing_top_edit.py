# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the qualified native renamed Top view along its existing alignment."""

from dataclasses import replace
from functools import lru_cache
from math import hypot, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from

from . import native_drawing, native_front_top_drawing as top


DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
HEADER = "Header2"
SKETCH_RECORD = bytes.fromhex("ffff01000800") + b"uoSketch" + bytes.fromhex("1400000000")
FRONT = "Fresh Front"
X = .1605
HALF_DEPTH = .015
MODEL_BOUNDS_X = (.1405, .1805)
DISPLAY_BOUNDS_X = (.1363, .1847)
MARGIN = .0042
FRONT_BOTTOM = .0813
FRONT_TOP = .1297
AGGREGATE_RELATIVE = (-174, -166, -150, -142, -126, -118, -102)


@lru_cache(maxsize=1)
def codec():
    return run_path(str(Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def near(actual, expected):
    return abs(actual - expected) <= 1e-12


def tuple_at(data, offset, values):
    require(all(near(actual, expected) for actual, expected in zip(
        unpack_from(f"<{len(values)}d", data, offset), values, strict=True
    )), f"Native Top record disagrees at expanded offset {offset}")


def ordinate(patches, offset, old, new):
    require(offset not in patches, f"Duplicate native Top location at {offset}")
    patches[offset] = (old, new)


def paper_bounds(y, *, outside=False):
    left, right = DISPLAY_BOUNDS_X if outside else MODEL_BOUNDS_X
    inset = HALF_DEPTH + (MARGIN if outside else 0)
    return left, y - inset, right, y + inset


def rectangle(data, patches, offset, before, after, *, outside=False):
    old, new = (paper_bounds(y, outside=outside) for y in (before, after))
    tuple_at(data, offset, old)
    for axis in (1, 3):
        ordinate(patches, offset + axis * 8, old[axis], new[axis])


def aggregate(y):
    left, bottom, right, high = paper_bounds(y, outside=True)
    low = min(FRONT_BOTTOM, bottom)
    high = max(FRONT_TOP, high)
    return (X, (low + high) / 2, right, high, left, low,
            hypot(right - left, high - low) / 2)


def aggregate_fields(data, patches, anchor, before, after):
    for relative, previous, updated in zip(AGGREGATE_RELATIVE, aggregate(before), aggregate(after), strict=True):
        offset = anchor + relative
        tuple_at(data, offset, (previous,))
        if previous != updated:
            ordinate(patches, offset, previous, updated)


def qualify(streams):
    data = native_drawing._read_drawing_streams(streams)
    require(data.model_reference is not None and data.front_center_mark and data.top_view == top.TOP_LABEL
            and data.view == FRONT and data.view_xy_mm == top.FRONT_PAPER
            and data.view_scale == 2 and data.diameter_xy_mm is None
            and data.note == top.NOTE and top.values_match(data.note_xy_mm, (199., 143.))
            and near(data.top_radius_mm, 10) and near(data.top_depth_mm, 15),
            "Expected the measured renamed drawing, original Front mark and adjacent R10 × 15 mm model")
    return data


def planned_edits(streams, before_mm, after_mm):
    fmt = top.writer()["FORMAT"]
    definition, display, header = (streams[key] for key in (DEFINITION, DISPLAY, HEADER))
    child, = fmt["read"](definition, (FRONT, top.TOP_LABEL)).values()
    before, after = before_mm / 1000, after_mm / 1000
    picture = fmt["view_display"](display, child, paper_center=(X, before))
    begin = child.label_at - 27
    shift = child.transform_at - begin - 3665
    require(shift in (0, -36) and child.bounds_at == begin + 4606 + shift
            and child.mode == fmt["TOP"] and child.parent == 183 and child.kind_tag == (7, 1)
            and len(display) == 5795 and picture.center_at == 5259,
            "The native Top layout has an unmeasured position record")
    begin += shift
    records = {name: {} for name in (DEFINITION, DISPLAY, HEADER)}
    dp, vp, hp = (records[name] for name in (DEFINITION, DISPLAY, HEADER))
    for relative in (1454, 4046):
        at = begin + relative
        tuple_at(definition, at, (X, before))
        ordinate(dp, at + 8, before, after)
    for relative in (1503, 2231):
        at = begin + relative
        tuple_at(definition, at, (-X/2, -before/2, 0, .5))
        ordinate(dp, at + 8, -before/2, -after/2)
    tuple_at(definition, child.transform_at + 72, (X, before + HALF_DEPTH))
    ordinate(dp, child.transform_at + 80, before + HALF_DEPTH, after + HALF_DEPTH)
    rectangle(definition, dp, begin + 3982, before, after, outside=True)
    for offset in (begin + 4014, child.bounds_at):
        rectangle(definition, dp, offset, before, after)
    sketch_at = fmt["unique"](definition, SKETCH_RECORD) + len(SKETCH_RECORD)
    require(sketch_at + 8 == len(definition) - 3786 and sketch_at > child.bounds_at,
            "The trailing native view-sketch placement has an unmeasured record")
    tuple_at(definition, sketch_at, (X, before, 0, 2))
    ordinate(dp, sketch_at + 8, before, after)

    for offset in (picture.center_at, picture.center_at + 384):
        tuple_at(display, offset, (X, before))
        ordinate(vp, offset + 8, before, after)
    rectangle(display, vp, picture.center_at + 37, before, after, outside=True)
    rectangle(display, vp, picture.center_at + 69, before, after)
    aggregate_fields(definition, dp, fmt["unique"](definition, b"moNodeName_c"), before, after)
    aggregate_fields(header, hp, len(header) + 14, before, after)
    return records


def rewrite(payload: bytes, top_y_mm: float) -> bytes:
    """Return edited drawing bytes; the exact original sidecar is separately retained."""
    require(isfinite(top_y_mm), "The Top ordinate must be finite")
    top.validate_y(top_y_mm)
    container = codec()
    archive = container["parse_archive"](payload)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    current = qualify(streams)
    if top_y_mm == current.top_y_mm:
        planned_edits(streams, current.top_y_mm, top_y_mm)
        return payload
    changes = {}
    for name, fields in planned_edits(streams, current.top_y_mm, top_y_mm).items():
        data = bytearray(streams[name])
        for offset, (previous, updated) in fields.items():
            tuple_at(data, offset, (previous,))
            pack_into("<d", data, offset, updated)
        changes[name] = bytes(data)
    verify = qualify(streams | changes)
    require(near(verify.top_y_mm, top_y_mm) and near(verify.top_depth_mm, current.top_depth_mm)
            and replace(verify, top_y_mm=current.top_y_mm, top_depth_mm=current.top_depth_mm) == current,
            "Top edit changed the drawing owner, annotation, or projection identity")
    return container["rewrite_archive"](archive, changes, relocate=True)
