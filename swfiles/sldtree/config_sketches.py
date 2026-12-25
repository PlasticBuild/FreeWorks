# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sketches that SOLIDWORKS 2025 keeps in the Contents/Config-0 stream instead of ResolvedFeatures.

In some 2025 parts the first sketches (and others an equation or a driving dimension reaches)
are written in full in Contents/Config-0, and ResolvedFeatures keeps only the sketch feature with
no geometry. Config-0 holds those sketches as sgSketch blocks, in FeatureManager order, with no
owner name. A block is given to a sketch only when every guard holds:

* the file is 2025 or newer, and the reader found the sketch's plane but no geometry for it;
* the number of such empty sketches equals the number of Config-0 sketch blocks, matched in order;
* every block decodes to at least one curve with every curve endpoint read;
* every diameter or radius dimension of the sketch matches a circle or arc of its block.

Anything else leaves the tree as it was (the exact-solid fallback still applies).

Parts before 2025 do the same for a sketch or feature that a global variable or an equation drives,
but in the legacy record-list layout and under the feature's own name: see annotate_legacy (sketch
plane and geometry) and annotate_legacy_features (extrusion end, fillet radius, shell face search).
"""

from __future__ import annotations

import math
import re
import struct

from . import sketch_markers as sm
from .model import error as diagnostic

FIRST_2025 = 18000
CONFIG = "Contents/Config-0"
_CONFIG_STREAM = re.compile(r"Contents/Config-\d+")
_INCH = 25.4
_RESOLVED_STREAM = re.compile(r"Contents/Config-\d+-ResolvedFeatures")
_COORD_TAGS = (0x12, 0x13, 0x16, 0x1A, 0x1E, 0x1F, 0x0E, 0x0F)
_ATTRIBUTE_BITS = 0xC0
_RADIAL = re.compile(r"^\s*(?:\d+X)?\s*(<MOD-DIAM>|R)\s*(\d+(?:\.\d+)?)\s*$")


def _coordinates(payload: bytes, offset: int, size: int) -> tuple[float, float, float] | None:
    """A sketch point's x, y from a fully guarded record head; 2025 adds point kinds above 3
    and selectors 0 and 5 that the strict reader does not take."""
    if offset < 0 or offset + 82 > len(payload) or size < 82:
        return None
    if payload[offset:offset + 5] != sm._CURRENT or payload[offset + 5:offset + 13] != sm._FF8:
        return None
    if payload[offset + 13:offset + 17] != sm._NEG_ONE_F32 or sm._u32(payload, offset + 17) > 15:
        return None
    if not sm._zero(payload, offset + 21, offset + 23):
        return None
    if payload[offset + 23:offset + 27] not in (sm._PROFILE, sm._GEOMETRY):
        return None
    if sm._u16(payload, offset + 27) != 1 or sm._u16(payload, offset + 29) != 0:
        return None
    if payload[offset + 31:offset + 35] != sm._NEG_ONE_F32:
        return None
    if not sm._zero(payload, offset + 35, offset + 37) or sm._u16(payload, offset + 37) not in (0, 4, 5):
        return None
    if not sm._zero(payload, offset + 39, offset + 48) or sm._f64(payload, offset + 48) != 1.0:
        return None
    if not sm._zero(payload, offset + 56, offset + 64) or sm._u16(payload, offset + 64) not in _COORD_TAGS:
        return None
    x, y = struct.unpack_from("<dd", payload, offset + 66)
    if not (math.isfinite(x) and math.isfinite(y)) or max(abs(x), abs(y)) > 100.0:
        return None
    return (x * 1000.0, y * 1000.0, 0.0)


def _decode(payload: bytes, points: list[int], records: list[int], bounds: set[int]) -> dict | None:
    """One sketch block: {"segments", "points"}, or None when a curve is unreadable."""
    by_offset = {}
    for k, offset in enumerate(points):
        point = sm._read_point(payload, offset, bounds)
        if point is None:
            following = points[k + 1] if k + 1 < len(points) else records[0]
            at = _coordinates(payload, offset, following - offset)
            if at is not None:
                point = sm._Point(offset, sm._object_index(payload, offset), at, "config-2025-point")
        if point is not None:
            by_offset[offset] = point
    segments = []
    for offset in records:
        if sm._external_record(payload, offset):
            continue                # a reference to model edges (Convert Entities), not geometry
        selector = sm._u16(payload, offset + 37)
        if (selector & ~_ATTRIBUTE_BITS) not in (4, 12):
            continue                # selector 0 and odd selectors: not part of the sketch's own curves
        view = payload
        if selector & _ATTRIBUTE_BITS:
            # 2025 sets 0x40 / 0x80 on some profile curves; the curve layout is unchanged
            view = bytearray(payload)
            view[offset + 37:offset + 39] = (selector & ~_ATTRIBUTE_BITS).to_bytes(2, "little")
            view = bytes(view)
        curve = sm._framed_form(view, offset, points)
        if curve is None:
            return None
        segment, problem = sm._emit_framed(view, curve, by_offset)
        if segment is None:
            return None
        segment["index"] = len(segments)
        segments.append(segment)
    if not segments:
        return None
    used = sorted({o for o in by_offset})
    return {"segments": segments,
            "points": [{"index": i, "at": list(by_offset[o].at)} for i, o in enumerate(used)]}


def located_blocks(payload: bytes) -> list[tuple[int, dict | None]]:
    """(first point offset, decoded block or None) for every sketch block of the stream."""
    heads = sm._record_heads(payload)
    bounds = set(sm._current_positions(payload)) | {len(payload)}
    out = []
    index = 0
    while index < len(heads):
        found = sm._sketch_at(payload, heads, index)
        if found is None:
            index += 1
            continue
        points, records = found
        out.append((points[0], _decode(payload, points, records, bounds)))
        index += len(points) + len(records)
    return out


def _blocks(payload: bytes) -> list[dict] | None:
    """Every sgSketch block of the stream: [{"segments", "points"}], or None when one is unreadable."""
    out = [block for _offset, block in located_blocks(payload)]
    return None if any(block is None for block in out) else out


def _radial_dimensions(item: dict) -> list[float]:
    radii = []
    for row in item.get("dimensions", ()):
        match = _RADIAL.match(str(row.get("text", "")))
        if match:
            value = float(match.group(2))
            radii.append(value / 2.0 if match.group(1) == "<MOD-DIAM>" else value)
    return radii


def _fits(item: dict, block: dict) -> bool:
    """Every diameter or radius dimension matches a circle or arc of the block, in millimetres or,
    for a part whose dimensions show inches, all of them in inches."""
    return any(_fits_scaled(item, block, scale) for scale in (1.0, _INCH))


def _decimals(text: str) -> int:
    match = re.search(r"\.(\d+)\s*$", str(text))
    return len(match.group(1)) if match else 0


def _fits_scaled(item: dict, block: dict, scale: float) -> bool:
    arcs = [s["radius"] for s in block["segments"] if s["kind"] == "arc"]
    for row in item.get("dimensions", ()):
        match = _RADIAL.match(str(row.get("text", "")))
        if not match:
            continue
        value = float(match.group(2))
        radius = (value / 2.0 if match.group(1) == "<MOD-DIAM>" else value) * scale
        # dimension texts are rounded to the document's decimals (2 here): half a unit of the last place
        tolerance = 0.0051 if scale == 1.0 else (0.5 * 10.0 ** -_decimals(match.group(2)) + 1e-9) * scale
        if not any(abs(radius - arc) <= tolerance + 1e-9 * radius for arc in arcs):
            return False
    return True


_LINEAR = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")


def _lengths_fit(item: dict, block: dict) -> bool:
    """Every plain length dimension is a line length or a horizontal or vertical distance between two
    points of the block, all in millimetres or all in inches; and the sketch has at least one."""
    texts = [str(row.get("text", "")) for row in item.get("dimensions", ())]
    lengths = [text for text in texts if _LINEAR.match(text)]
    if not lengths:
        return False
    ends = [tuple(s[key][:2]) for s in block["segments"] for key in ("start", "end") if s.get(key)]
    measures = [math.dist(s["start"][:2], s["end"][:2]) for s in block["segments"] if s["kind"] == "line"]
    measures += [abs(a[axis] - b[axis]) for a in ends for b in ends for axis in (0, 1)]
    for scale in (1.0, _INCH):
        if all(any(abs(float(text) * scale - measure) <= (0.5 * 10.0 ** -_decimals(text) + 1e-9) * scale
                   for measure in measures) for text in lengths):
            return True
    return False


def annotate(tree: dict, streams: dict[str, bytes], version: int | None) -> bool:
    """Fills the empty 2025 sketches from Contents/Config-0. True when it did."""
    if version is None or version < FIRST_2025 or CONFIG not in streams:
        return False
    empty = [item for item in tree.get("features", ())
             if item.get("type") == "ProfileFeature" and isinstance(item.get("sketch"), dict)
             and item["sketch"].get("to_model") and not item["sketch"].get("segments")]
    if not empty:
        return False
    blocks = _blocks(streams[CONFIG])
    if not blocks or len(blocks) != len(empty):
        return False
    if not all(_fits(item, block) for item, block in zip(empty, blocks)):
        return False
    names = set()
    for item, block in zip(empty, blocks):
        item["sketch"]["segments"] = block["segments"]
        item["sketch"]["points"] = block["points"]
        item["sketch"]["native_config_sketch"] = True
        names.add(item["name"])
    unsupported = "sketch geometry uses unsupported or unresolved native records"
    tree["errors"] = [row for row in tree.get("errors", ())
                      if not (row.get("where") in names and row.get("error") == unsupported)]
    return True


def _legacy_block(payload: bytes, lists, start: int, end: int) -> dict | None:
    """The one legacy record list that a Config-0 sketch name owns, cut at the next name.

    Every point record of the list inside [start, end) must read (a reference to model
    geometry, such as the origin, is skipped) and every curve record there must read;
    records past the next name belong to other objects and are left out.
    """
    from . import legacy_markers as lm

    owned = [record_list for record_list in lists if start <= record_list.first < end]
    if len(owned) != 1:
        return None
    record_list = owned[0]
    if any(not start <= offset < end for offset in record_list.points):
        return None
    roster = [lm._point_coordinates(payload, offset) for offset in record_list.points]
    if any(at is None and not (lm._external_record(payload, offset) or lm._placeholder_record(payload, offset))
           for at, offset in zip(roster, record_list.points)):
        return None
    segments = []
    for offset in record_list.curves:
        if not start <= offset < end:
            continue
        segment, warning = lm._emit_curve(payload, offset, roster)
        if warning is not None:
            return None
        if segment is not None:
            segment["index"] = len(segments)
            segments.append(segment)
    if not any(not segment.get("construction") for segment in segments):
        return None
    points = []
    for at in roster:
        if at is not None:
            points.append({"index": len(points), "at": list(at)})
    return {"segments": segments, "points": points}


def _raw_block(payload: bytes, start: int, end: int) -> dict | None:
    """A raw point table and the curve table after it, both inside [start, end).

    In a Config stream the point records carry their own class tag (0x16 here, 0x1E in
    ResolvedFeatures), so the point table is told by the tag most of its records share; the
    coordinates sit where they do in ResolvedFeatures (x at +66, y at +74, metres). Every curve that
    the curve table keeps must read, and at least one must be a solid (not construction) curve.
    """
    from . import raw_array_sketches as ra

    tables = [table for table in ra._tables(payload, ra._record_heads(payload)) if start <= table[0] < end]
    if len(tables) != 2:
        return None
    (_, point_records, _), (_, curve_records, _) = tables
    if any(not start <= offset < end for offset in point_records + curve_records):
        return None
    tags = [payload[offset + 64:offset + 66] for offset in point_records]
    common = max(set(tags), key=tags.count)
    if tags.count(common) < len(tags) - 1 or common == b"\x00\x00":
        return None
    roster = []
    for offset, tag in zip(point_records, tags):
        x, y = struct.unpack_from("<2d", payload, offset + 66)
        good = tag == common and math.isfinite(x) and math.isfinite(y) and max(abs(x), abs(y)) < 10.0
        roster.append((x * 1000.0, y * 1000.0, 0.0) if good else None)
    segments = []
    for offset in curve_records:
        flags = ra._u16(payload, offset + 37)
        if flags & ra._OLD or not flags & ra._LIVE:
            continue
        segment = ra._segment(payload, offset, roster)
        if segment is None:
            return None
        segment["index"] = len(segments)
        segments.append(segment)
    if not any(not segment.get("construction") for segment in segments):
        return None
    points = [{"index": index, "at": list(at)} for index, at in enumerate(at for at in roster if at is not None)]
    return {"segments": segments, "points": points}


def _legacy_stream(streams: dict[str, bytes]) -> str | None:
    """Contents/Config-0, or the part's one Contents/Config-<n> stream when it has no Config-0."""
    if CONFIG in streams:
        return CONFIG
    others = [name for name in streams if _CONFIG_STREAM.fullmatch(name.replace("\\", "/"))]
    return others[0] if len(others) == 1 else None


def annotate_legacy(tree: dict, streams: dict[str, bytes], version: int | None) -> list[str]:
    """Fills pre-2025 sketches that ResolvedFeatures leaves without a plane or geometry.

    In parts before 2025 a sketch that a global variable or an equation drives (with its
    feature) can be written only in Contents/Config-0, in the legacy record-list layout.
    A sketch is filled only when its name is one NameRecord of that stream, exactly one
    complete legacy record list lies under that name, every point and curve of it reads,
    every radial dimension matches a circle or arc, and (when ResolvedFeatures gave no
    plane) Config-0's own plane records give the support plane. Returns the filled names.
    """
    if version is None or version >= FIRST_2025:
        return []
    filled = []
    stream = _legacy_stream(streams)
    if stream is not None:
        filled += _fill_from(tree, streams[stream], raw_only=False, allow_signed=(
            version == 17000 and stream == CONFIG and
            sum(bool(_CONFIG_STREAM.fullmatch(k.replace(chr(92), "/"))) for k in streams) == 1))
    # The same raw point tables, with their own point tag, also occur in ResolvedFeatures itself
    # (nut_plunger Head Sketch): read them there for a sketch that has its plane but no geometry.
    resolved = [name for name in streams if _RESOLVED_STREAM.fullmatch(name.replace("\\", "/"))]
    if len(resolved) == 1:
        filled += _fill_from(tree, streams[resolved[0]], raw_only=True)
    filled += _origin_circles(tree)
    if filled:
        cleared = ("sketch geometry uses unsupported or unresolved native records",
                   "sketch support plane is unresolved")
        tree["errors"] = [row for row in tree.get("errors", ())
                          if not (row.get("where") in filled and row.get("error") in cleared)]
    return filled


_DIAMETER = re.compile(r"<MOD-DIAM>\s*([0-9]*\.?[0-9]+)\s*$")
_UNIT_MM = {"mm": 1.0, "millimeter": 1.0, "millimeters": 1.0, "inch": _INCH, "in": _INCH, "inches": _INCH}


def _origin_circles(tree: dict) -> list[str]:
    """A sketch that has its plane but no readable geometry, whose only dimension is a diameter, and
    that one extrusion or cut uses alone: one full circle of that diameter at the sketch origin.

    long/short bolt_plunger Sketch6 (SOLIDWORKS 2009): the Head Cut's Ø5.25 circle has no record in
    any stream, while the stored solid holds an r 2.625 circle at (0, 0, 4), the sketch origin on the
    head's top face. The row is marked "native_origin_circle" so the rebuild knows it was inferred.
    """
    features = tree.get("features", [])
    scale = _UNIT_MM.get(str(tree.get("units") or "").lower())
    if scale is None:
        return []
    filled = []
    for index, item in enumerate(features):
        sketch = item.get("sketch")
        if (item.get("type") != "ProfileFeature" or not isinstance(sketch, dict)
                or not isinstance(sketch.get("to_model"), dict) or sketch.get("segments")):
            continue
        dimensions = item.get("dimensions") or []
        if len(dimensions) != 1:
            continue
        match = _DIAMETER.match(str(dimensions[0].get("text") or ""))
        if match is None:
            continue
        users = [g for g in features[index + 1:] if item["name"] in (g.get("parents") or ())]
        if len(users) != 1 or users[0].get("type") not in ("Extrusion", "Cut") or any(
                p != item["name"] and next((h for h in features if h.get("name") == p), {}).get("type")
                == "ProfileFeature" for p in users[0].get("parents") or ()):
            continue
        radius = 0.5 * float(match.group(1)) * scale
        if radius <= 0.0:
            continue
        sketch["segments"] = [{
            "kind": "arc", "construction": False, "center": [0.0, 0.0, 0.0],
            "start": [radius, 0.0, 0.0], "end": [radius, 0.0, 0.0], "radius": radius,
            "full_circle": True, "direction": 1, "index": 0,
        }]
        sketch["points"] = [{"at": [0.0, 0.0, 0.0], "index": 0}, {"at": [radius, 0.0, 0.0], "index": 1}]
        sketch["native_origin_circle"] = True
        filled.append(item["name"])
    return filled


def _fill_from(tree: dict, payload: bytes, raw_only: bool, allow_signed=False) -> list[str]:
    """Fill the tree's empty sketches from one stream; raw_only reads only raw point tables and
    only for sketches that already have their plane."""
    empty = [item for item in tree.get("features", ())
             if item.get("type") == "ProfileFeature"
             and not (item.get("sketch") or {}).get("segments")
             and (not raw_only or (item.get("sketch") or {}).get("to_model"))]
    if not empty:
        return []
    from .archive import read_names
    from .frames import read_sketch_frames
    from . import legacy_markers as lm

    names = read_names(payload)
    offsets = sorted({name.offset for name in names})
    lists = lm._record_lists(payload)
    frames = None
    filled = []
    found = []
    for item in empty:
        owners = [name for name in names if name.value == item.get("name")]
        if len(owners) != 1:
            continue
        start = owners[0].offset
        position = offsets.index(start)
        end = offsets[position + 1] if position + 1 < len(offsets) else len(payload)
        block = None if raw_only else _legacy_block(payload, lists, start, end)
        if block is None and not any(start <= record_list.first < end for record_list in lists):
            block = _raw_block(payload, start, end)
            if block is not None and not _lengths_fit(item, block):
                block = None
        found.append((item, start, end, block))
    # A sketch that an equation reaches first is written inside the equation, before the first
    # feature, and its feature only refers back to it. Such a record list is given to the one empty
    # sketch whose own region holds no record list, when its curves fit every dimension.
    named = [offset for offset, name in ((n.offset, n) for n in names) if name.object_id is not None]
    first = min(named) if named else len(payload)
    early = [record_list for record_list in lists if record_list.first < first]
    bare = [row for row in found if row[3] is None
            and not any(row[1] <= record_list.first < row[2] for record_list in lists)]
    # connector Sketch1 (SOLIDWORKS 2024): the equation-driven sketch's name is not written in the
    # stream at all, so it has no region; it takes the early record list on the same terms when it
    # is the only empty sketch left and already has its plane.
    unnamed = [item for item in empty
               if not any(name.value == item.get("name") for name in names)
               and (item.get("sketch") or {}).get("to_model")]
    if not raw_only and len(early) == 1 and not bare and len(unnamed) == 1 and len(empty) == 1:
        bare = [(unnamed[0], None, None, None)]
        found.append(bare[0])
    if len(early) == 1 and len(bare) == 1 and not raw_only:
        record_list = early[0]
        block = _legacy_block(payload, [record_list], record_list.first,
                              max(record_list.points + record_list.curves) + 1)
        item, start, end, _ = bare[0]
        if block is not None and _fits(item, block) and (
                _lengths_fit(item, block) or
                (allow_signed and start is None and len(lists)==1 and len(empty)==1 and
                 _signed_rectangle(payload,record_list,names,item,block,tree=tree))):
            found[found.index(bare[0])] = (item, start, end, block)
    for item, start, end, block in found:
        if block is None or not _fits(item, block):
            continue
        sketch = item.get("sketch")
        if not isinstance(sketch, dict) or not sketch.get("to_model"):
            if frames is None:
                frames = read_sketch_frames(payload, names, [])
            frame = frames.get(start)
            if frame is None:
                continue
            sketch = {"to_model": frame["to_model"], "relations": [],
                      "dimensions": item.get("dimensions", [])}
            item["parents"] = list(frame.get("parents", []))
            item["sketch"] = sketch
        sketch["segments"] = block["segments"]
        if 'slot_driver' in block:
            sketch['slot_driver']=block['slot_driver']
        sketch["points"] = block["points"]
        sketch["native_raw_sketch" if raw_only else "native_config_sketch"] = True
        filled.append(item["name"])
    return filled


def _shown(text: str) -> tuple[float, float] | None:
    """(value, half of the last shown place) of an "R20" / "R0.75" radius text."""
    match = re.match(r"^\s*R\s*(\d+(?:\.(\d+))?)\s*$", str(text))
    if match is None:
        return None
    places = len(match.group(2) or "")
    return float(match.group(1)), 0.5 * 10.0 ** -places


def annotate_legacy_features(tree: dict, streams: dict[str, bytes], version: int | None) -> list[str]:
    """Pre-2025 parts: the extrusion end, fillet radius and shell face search of Config-0 features.

    A feature that a global variable or an equation drives is written in Contents/Config-0, and
    ResolvedFeatures then keeps no value for its dimensions. A Fillet with no radius takes it from
    the D1 values under its one Config-0 name, and only when exactly one of them rounds to the
    shown "R.." text. An extrusion with no decoded end whose D1 is stored there the same way is
    Blind to that depth. A Shell whose removed faces were not decoded is given the same face search
    as 2025 Shells (the rebuilder keeps a result only when it matches the stored solid).
    Returns the names it changed.
    """
    if version is None or version >= FIRST_2025:
        return []
    features = tree.get("features", ())
    changed = []
    for item in features:
        if (item.get("type") == "Shell" and not item.get("faces") and item.get("thickness")
                and not item.get("native_cylinder_shell") and not item.get("face_search")):
            item["face_search"] = True
            changed.append(item["name"])
    fillets = [item for item in features if item.get("type") == "Fillet" and not item.get("radius")]
    extrusions = [item for item in features if item.get("kind") == "extrude" and item.get("end") is None
                  and not item.get("both_directions")
                  and (item.get("depth") or len(item.get("dimensions") or ()) == 1)]
    stream = _legacy_stream(streams)
    if not (fillets or extrusions) or stream is None:
        return changed
    from .archive import read_names, read_scalars

    payload = streams[stream]
    names = read_names(payload)
    offsets = sorted({name.offset for name in names})
    by_offset = {name.offset: name.value for name in names}
    scalars = read_scalars(payload, names)
    fillet_names = {item.get("name") for item in features if item.get("type") == "Fillet"}
    def stored(item: dict, shown: tuple[float, float], label: str = "D1") -> float | None:
        """The one D1 value (or the value of the feature's one renamed dimension, ``label``) under
        the feature's one Config-0 name that rounds to the shown text."""
        owners = [name.offset for name in names if name.value == item.get("name")]
        if len(owners) != 1:
            return None
        start = owners[0]
        position = offsets.index(start)
        end = offsets[position + 1] if position + 1 < len(offsets) else len(payload)
        # the feature's dimension names follow its own name record up to the next feature name;
        # its own sketch, or the next fillet, can come ahead of its dimensions
        nested = fillet_names | set(item.get("parents", ()))
        while end in by_offset and (re.fullmatch(r"D\d+", by_offset[end]) or by_offset[end] in nested
                                    or by_offset[end] == label):
            position += 1
            end = offsets[position + 1] if position + 1 < len(offsets) else len(payload)
        # the shown text is in the part's length unit: millimetres, else inches
        if label != "D1":
            # a renamed dimension's name is unique in the part: its value is the one scalar under it,
            # wherever the feature's sketch dimensions put it (long bolt_plunger "Head height")
            start, end = -1, len(payload) + 1
        for scale in (1.0, _INCH):
            values = {round(scalar.value * 1000.0, 9) for scalar in scalars
                      if start < scalar.name_offset < end and by_offset.get(scalar.name_offset) == label
                      and abs(scalar.value * 1000.0 - shown[0] * scale) <= shown[1] * scale + 1e-9}
            if values:
                return (values.pop(), scale) if len(values) == 1 else None
        return None

    def decoded_end(item: dict) -> dict:
        """The end spec the operation reader decodes for the feature in this stream: under its own
        name, or under the next name when that is the feature's own sketch (the record follows it)."""
        owners = [name.offset for name in names if name.value == item.get("name")]
        if len(owners) != 1:
            return {}
        position = offsets.index(owners[0])
        keys = [owners[0]]
        if position + 1 < len(offsets) and by_offset.get(offsets[position + 1]) in item.get("parents", ()):
            keys.append(offsets[position + 1])
        rows = [operations[key] for key in keys if operations.get(key, {}).get("end")]
        return rows[0] if len(rows) == 1 else {}

    try:
        from .operations import read_operation_properties

        operations = read_operation_properties(payload, names, [], sw_version=version)
    except Exception:
        operations = {}
    for item in extrusions:
        # a Config-0 extrusion whose one depth dimension is stored there is Blind to that depth
        rows = [d for d in item.get("dimensions", ()) if d.get("name") == f"D1@{item['name']}"]
        if not rows and not item.get("depth"):
            # a renamed depth dimension (long bolt_plunger Head: "Head height@Head", 4 mm), the
            # feature's only one, is stored under its own name
            rows = [d for d in item.get("dimensions", ())
                    if str(d.get("name", "")).endswith("@" + item["name"]) and d.get("system_value") is None]
        label = str(rows[0].get("name", "")).rsplit("@", 1)[0] if len(rows) == 1 else "D1"
        shown = _shown("R" + str(rows[0].get("text", ""))) if len(rows) == 1 else None
        found = stored(item, shown, label) if shown is not None else None
        depth, scale = found if found is not None else (None, 1.0)
        # an inch part's depth taken from the shown text is in inches
        if depth is None or depth <= 0 or (
                item.get("depth") and abs(depth - item["depth"] * scale) > shown[1] * scale + 1e-9):
            continue
        spec = decoded_end(item)
        if spec.get("end") == "mid_plane" and abs(spec.get("depth", depth) - depth) <= shown[1] * scale + 1e-9:
            item["end"] = "mid_plane"            # the stream's own end spec (base_plunger, inches)
        elif scale == 1.0:
            item["end"] = "blind"
        # otherwise, in an inch part only the depth is fixed: the end stays open to the rebuild's search
        item["depth"] = depth
        changed.append(item["name"])
    for item in fillets:
        rows = [d for d in item.get("dimensions", ()) if d.get("name") == f"D1@{item['name']}"]
        shown = _shown(rows[0].get("text", "")) if len(rows) == 1 else None
        found = stored(item, shown) if shown is not None else None
        radius = found[0] if found is not None else None
        if radius is None:
            continue
        if radius <= 0:
            continue
        item["radius"] = radius
        rows[0]["system_value"] = radius / 1000.0
        rows[0]["type"] = 2
        changed.append(item["name"])
    return changed


__all__ = ["annotate", "annotate_legacy", "annotate_legacy_features"]

def _circular_slot_candidate(tree, item):
    """Only admit the off-axis candidate for a dual-variable circular split.

    This is not proof of ownership. The subsequent converted-cap check still
    has to match the two saved producers and the actual oriented arc and line.
    """
    features = [f for f in (tree or {}).get('features', ()) if f.get('type') != 'RefPlane']
    if [f.get('type') for f in features] != [
            'ProfileFeature', 'Extrusion', 'ProfileFeature', 'Cut', 'ProfileFeature', 'Extrusion']:
        return False
    stock_sk, stock, slot, cut, cap, pad = features
    if slot is not item or any(f.get('suppressed') for f in features):
        return False
    if (stock.get('parents') != [stock_sk.get('name')] or cut.get('parents') != [slot.get('name')]
            or pad.get('parents') != [cap.get('name'), cut.get('name')]):
        return False
    stock_edges = (stock_sk.get('sketch') or {}).get('segments', ())
    cap_edges = (cap.get('sketch') or {}).get('segments', ())
    return (len(stock_edges)==1 and stock_edges[0].get('kind')=='arc'
            and stock_edges[0].get('full_circle') is True
            and [g.get('kind') for g in cap_edges]==['line', 'arc'])


def _signed_rectangle(payload, record, names, item, block, *, tree=None):
    """Limited evidence for a single unnamed, equation-driven XY slot in Config-0."""
    if not item.get('name') or (item.get('sketch') or {}).get('to_model') != {
            'rotation': [1,0,0,0,1,0,0,0,1], 'origin': [0,0,0], 'scale': 1}:
        return False
    edges = block.get('segments', ())
    if len(edges) != 4 or any(e.get('kind') != 'line' or e.get('construction') for e in edges):
        return False
    points = [tuple(e[k]) for e in edges for k in ('start', 'end')]
    if any(len(p)!=3 or p[2]!=0 or not all(map(math.isfinite,p)) for p in points):
        return False
    xs, ys = (sorted({p[i] for p in points}) for i in (0,1))
    if len(xs)!=2 or len(ys)!=2 or xs[1]<=0 or not ys[0]<0<ys[1]:
        return False
    corners = [(x,y,0) for x in xs for y in ys]
    required = {frozenset((p,q)) for p in corners for q in corners
                if p!=q and (p[0]==q[0] or p[1]==q[1])}
    if {frozenset((tuple(e['start']),tuple(e['end']))) for e in edges} != required:
        return False
    dims = item.get('dimensions', ())
    if len(dims)!=4:
        return False
    def close(a,b):
        return abs(a-b)<1e-7
    def key(i):
        return 'D%d@%s' % (i,item['name'])
    values = {row.get('name'):str(row.get('text','')) for row in dims}
    measures = (xs[1]-xs[0],ys[1]-ys[0],xs[1],-ys[0])
    for i,measure in enumerate(measures,1):
        text = values.get(key(i),'')
        if not re.fullmatch(r'[0-9]+(?:[.][0-9]+)?',text) or not close(float(text),measure):
            return False
    if not close(ys[0],-ys[1]):
        return False
    # Whitelist the two literal mm records. Never evaluate native expression strings.
    equations = [(m.start(),m.group().decode('utf-16le')) for m in
                 re.finditer(rb'(?:[ -~]\x00){2,}',payload) if m.group().startswith(b'"\x00') and b'=\x00' in m.group()]
    if xs[0] >= 0 and (len(equations)!=4 or not _circular_slot_candidate(tree, item)):
        return False
    if len(equations)==4:
        # This layout stores the width binding before the sketch and the
        # right-wall binding after its four dimension labels.
        labels = [n for n in names if n.object_id is None and re.fullmatch(r'D[0-9]+', n.value)
                  and n.offset > record.first]
        if [n.value for n in labels] != ['D1', 'D2', 'D3', 'D4']:
            return False
        if not (equations[2][0] < record.first < labels[0].offset and
                max(n.offset for n in labels) < equations[3][0]):
            return False
        if len({n.offset for n in labels}) != 4 or len(values) != 4:
            return False
        # Accept only the two numeric globals and the exact observed bindings.
        # No expression text from the file is forwarded to the solver.
        cx = re.fullmatch(r'"Cx"= (-?[0-9]+(?:[.][0-9]+)?)mm', equations[0][1])
        width = re.fullmatch(r'"W"= ([0-9]+(?:[.][0-9]+)?)mm', equations[1][1])
        if not cx or not width or equations[2][1] != '"D1@Sketch2"= "W"' or (
                equations[3][1] != '"D3@Sketch2"= "Cx" + "W" / 2' or item['name'] != 'Sketch2'):
            return False
        x, w = float(cx[1]), float(width[1])
        if not (w > 0 and close(w, measures[0]) and close(x, (xs[0]+xs[1])/2)
                and close(x+w/2, measures[2])):
            return False
        block['slot_driver'] = dict(name='Cx', value=x, width=w, dimensions=measures)
        return True
    if len(equations)!=2 or equations[1][0]>=record.first:
        return False
    driver = re.fullmatch(r'"([A-Za-z][A-Za-z0-9_]*)"\s*=\s*(-?[0-9]+(?:[.][0-9]+)?)mm',equations[0][1])
    if not driver:
        return False
    binding = re.fullmatch(r'"'+re.escape(key(3))+r'"\s*=\s*([0-9]+(?:[.][0-9]+)?)mm\s*\+\s*"'
                           +re.escape(driver[1])+r'"',equations[1][1])
    if not binding or not close(float(binding[1]),measures[0]/2) or not close(
            float(driver[2]),(xs[0]+xs[1])/2):
        return False
    labels = [n.value for n in names if record.first<n.offset and n.object_id is None
              and re.fullmatch(r'D[0-9]+',n.value)]
    if labels!=['D1','D2','D3','D4'] or driver[1]!='Cx':
        return False
    block['slot_driver']=dict(name=driver[1],value=float(driver[2]),base=float(binding[1]),dimensions=measures)
    return True
