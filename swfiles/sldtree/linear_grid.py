# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recover two edge directions and the offset mirror datum in the native grid stack."""

from math import isclose
from struct import unpack_from


LAYOUTS = {11000: (368, ((1017, 874),)), 17000: (372, ((1078, 923), (1110, 955), (1142, 987)))}
SELECTION = bytes.fromhex("7dc39425ad49b2547dc39425ad49b254")
REFERENCE_KIND = bytes.fromhex("fe16066b")
LINE_REF = b"\xff\xff\x01\x00\x0b\x00moLineRef_w\xff\xff\x01\x00\x0c\x00moCompEdge_c"
SKIP_ARRAY = b"\xff\xff\x01\x00\x09\x00suObArray"
SKIP_ITEM = b"\xff\xff\x01\x00\x12\x00moLPatternItemId_c"
REPEAT_ITEM = b"\xc6\x81"
SKIP_TAIL = b"\x01\x00\x00\x00\x00\x56\x80"
SKIP_OFFSET = 628
SKIP_ITEM_BYTES = 17
MIRROR_PLANE_REF = bytes.fromhex("310000000017066b00")
INVERSE_AXES = (0., 0., 1., 0., 1., 0., -1., 0., 0.)
FORWARD_AXES = (0., 0., -1., 0., 1., 0., 1., 0., 0.)
FEATURE_IDS = (25, 33, 34, 40, 47, 49, 50, 56, 57)
FEATURE_LABELS = dict(zip(FEATURE_IDS, (
    "SK_Plate", "Boss-Plate", "SK_Hole", "Cut-Hole", "LPattern-Holes", "Plane-Mid", "SK_Boss", "Boss-Pin", "Mirror-Pin",
)))
FEATURE_TYPES = ("ProfileFeature", "Extrusion", "ProfileFeature", "Cut", "LPattern", "RefPlane",
                 "ProfileFeature", "Extrusion", "MirrorPattern")


def name_shift(record):
    return len(record.value.encode("utf-16-le")) - 2 * len(FEATURE_LABELS[record.object_id])


def feature_records(names):
    records = [record for record in names if record.object_id in FEATURE_LABELS]
    if tuple(record.object_id for record in records) != FEATURE_IDS:
        raise ValueError("Expected the original native grid feature IDs in timeline order")
    return {record.object_id: record for record in records}


def skip_array_size(count):
    if not count:
        return 2  # Zero count without an array declaration.
    return len(SKIP_ARRAY) + 2 + len(SKIP_ITEM) + count * SKIP_ITEM_BYTES + (count - 1) * len(REPEAT_ITEM)


def skipped_records(pattern, counts, *, name_bytes=0):
    """Read the measured 2024 list of zero-based (column, row) pairs."""
    head = pattern.find(SKIP_ARRAY, 0, 1024)
    if head < 0:
        if b"moLPatternItemId_c" in pattern[:1024]:
            raise ValueError("Unmeasured pattern skip array")
        return ()
    count_at = head + len(SKIP_ARRAY)
    count, = unpack_from("<H", pattern, count_at)
    columns, rows = counts
    if head != SKIP_OFFSET + name_bytes or not 0 < count < columns * rows:
        raise ValueError("Unexpected pattern skip array owner or count")
    result = []
    at = count_at + 2
    for index in range(count):
        declaration = SKIP_ITEM if index == 0 else REPEAT_ITEM
        if not pattern.startswith(declaration, at):
            raise ValueError("Unexpected pattern skip item declaration")
        at += len(declaration)
        end = at + SKIP_ITEM_BYTES
        if len(pattern) < end or pattern[at + 8:end] != bytes(9):
            raise ValueError("Unexpected pattern skip item payload")
        column, row = unpack_from("<II", pattern, at)
        if column >= columns or row >= rows or (column, row) == (0, 0):
            raise ValueError("Skipped pattern cell is out of range or selects the seed")
        result.append((column, row))
        at = end
    if not pattern.startswith(SKIP_TAIL, at) or len(set(result)) != count:
        raise ValueError("Invalid pattern skip array trailer or duplicate cells")
    return tuple(sorted(result))


def selected_edge(block, marker, pad_id, roles):
    return all(block[marker + at:marker + at + 4] == REFERENCE_KIND
               and unpack_from("<I", block, marker + at - 4)[0] == pad_id
               and unpack_from("<I", block, marker + at + 4)[0] == role
               for at, role in zip((30, 50, 74, 94), roles))


def annotate(tree, raw, history, names, version):
    layout = LAYOUTS.get(version)
    timeline = tree["features"]
    if history is None or layout is None or len(timeline) != 12 or any(f.get("suppressed") for f in timeline):
        return
    features = timeline[3:]
    if tuple(f["type"] for f in features) != FEATURE_TYPES:
        return
    ids = {f["name"]: f["source_id"] for f in raw if f.get("source_id") is not None}
    if tuple(ids.get(f["name"]) for f in features) != FEATURE_IDS:
        return
    records = [[r for r in names if r.object_id == identifier and r.value == f["name"]]
               for f, identifier in zip(features, FEATURE_IDS)]
    if any(len(group) != 1 for group in records):
        return
    _, _, _, _, pattern_name, plane_name, boss_sketch_name, _, mirror_name = (group[0] for group in records)
    pattern_at, plane_at, mirror_at = pattern_name.offset, plane_name.offset, mirror_name.offset
    plane_frame, mirror_layouts = layout
    plane_frame += name_shift(plane_name)
    mirror_bytes = name_shift(mirror_name)
    if not pattern_at < plane_at < boss_sketch_name.offset < mirror_at:
        return
    if (history[pattern_at - 12:pattern_at] != b"moLPattern_c"
            or history[mirror_at - 17:mirror_at] != b"moMirrorPattern_c"):
        return

    pattern = history[pattern_at:plane_at]
    line = pattern.find(LINE_REF)
    if line < 12 or pattern[line - 5] not in (0, 1) or pattern[line - 4:line] != bytes(4):
        return
    edge1 = pattern.find(SELECTION, line + len(LINE_REF))
    edge2 = pattern.find(SELECTION, edge1 + len(SELECTION)) if edge1 >= 0 else -1
    if (edge1 < 0 or edge2 < 0 or edge2 + 102 > len(pattern)
            or not selected_edge(pattern, edge1, FEATURE_IDS[1], (1, 0, 4, 2))
            or not selected_edge(pattern, edge2, FEATURE_IDS[1], (4, 0, 3, 1))):
        return

    rectangle, pad, hole_sketch, cut, grid, plane, boss_sketch, boss, mirror = features
    segments = rectangle.get("sketch", {}).get("segments", ())
    if len(segments) != 4 or any(s["kind"] != "line" or s["construction"] for s in segments):
        return
    corners = {tuple(s[k]) for s in segments for k in ("start", "end")}
    x = max(p[0] for p in corners)
    y = max(p[1] for p in corners)
    if not (x > 0 and y > 0 and corners == {(0., 0., 0.), (x, 0., 0.), (0., y, 0.), (x, y, 0.)}):
        return
    outline = rectangle["sketch"]
    outline_dims = {dim["name"].partition("@")[0]: dim for dim in rectangle["dimensions"]}
    if (not outline.get("corner_on_origin") or set(outline_dims) != {"D1", "D2"}
            or any(not isclose(outline_dims[key].get("system_value", 0.) * 1000, size, rel_tol=0., abs_tol=1e-7)
                   for key, size in (("D1", x), ("D2", y)))):
        return
    if (pad.get("end") != "blind" or pad.get("reverse") or cut.get("end") != "through_all"
            or cut.get("reverse") or boss.get("end") != "blind" or boss.get("reverse")):
        return
    for profile in (hole_sketch, boss_sketch):
        sketch = profile.get("sketch", {})
        curves = sketch.get("segments", ())
        if (len(curves) != 1 or not curves[0].get("full_circle") or curves[0]["construction"]
                or sketch["to_model"]["origin"] != [0., 0., pad.get("depth")]):
            return

    if plane_at + plane_frame + 104 > boss_sketch_name.offset:
        return
    frame = unpack_from("<13d", history, plane_at + plane_frame)
    mirror_block = history[mirror_at:]
    witnesses = [offset for offset, at in ((offset + mirror_bytes, at + mirror_bytes) for offset, at in mirror_layouts)
                 if offset + 104 <= len(mirror_block)
                 and mirror_block.startswith(MIRROR_PLANE_REF, at)
                 and unpack_from("<13d", mirror_block, offset) == frame]
    depth = -frame[11]
    dims = plane["dimensions"]
    if (len(witnesses) != 1 or frame[:11] != INVERSE_AXES + (0., 0.) or frame[12] != 1.
            or not 0 < depth < x / 1000 or len(dims) != 1
            or not isclose(depth, dims[0].get("system_value", 0.), rel_tol=0., abs_tol=1e-12)):
        return

    count = [grid.get(f"D{i}TotalInstances", 0) for i in (1, 2)]
    pitch = [grid.get(f"D{i}Spacing", 0.) for i in (1, 2)]
    if not all(1 < n <= 100 for n in count) or not all(0 < p < max(x, y) for p in pitch):
        return
    try:
        skipped = skipped_records(pattern, count, name_bytes=name_shift(pattern_name)) if version == 17000 else ()
    except ValueError:
        return
    outline["dimensions"] = [{**outline_dims[key], "axis": axis, "driving": True}
                             for key, axis in (("D1", "x"), ("D2", "y"))]
    grid.update(kind="native_linear_grid", parents=[cut["name"], pad["name"]],
                axis_ends=[([0., 0., 0.], [x, 0., 0.]), ([0., y, 0.], [0., 0., 0.])],
                reverse_second=bool(pattern[line - 5]))
    if skipped:
        grid["skipped_cells"] = skipped
    plane.update(rotation=FORWARD_AXES, origin=[depth * 1000, 0., 0.], native_x_offset=depth * 1000)
    for profile, support in ((hole_sketch, pad), (boss_sketch, grid)):
        profile["parents"] = [support["name"]]
        profile["sketch"]["native_grid_support"] = support["name"]
    mirror.update(kind="native_grid_mirror", parents=[boss["name"], plane["name"]])
    tree["native_linear_grid"] = True
