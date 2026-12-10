"""Recognize native slot/arm and symmetric bore bindings in the measured archive layout."""

from math import cos, dist, isclose, sin
from struct import pack, unpack_from

from .archive import read_classes


_POINT, _LINE, _ARC = 0x80AF, 0x80BA, 0x80C8
_RELATIONS = (
    (-918, 17, ((_LINE, 3),)),
    (-650, 9, ((_POINT, 1), (_POINT, 19))),
    (-544, 14, ((_ARC, 3), (_ARC, 2))),
    (-438, 14, ((_ARC, 4), (_ARC, 2))),
    (-332, 14, ((_ARC, 5), (_ARC, 2))),
    (-224, 11, ((_POINT, 11), (_POINT, 9), (_LINE, 0))),
    (-140, 11, ((_POINT, 13), (_POINT, 9), (_LINE, 3))),
    (-56, 11, ((_POINT, 15), (_POINT, 13), (_LINE, 0))),
)
_DIMENSIONS = (
    ("BoreRadius", 35, -1809, 3),
    ("D1", 27, -1633, 1),
    ("D2", 28, -1492, 1),
    ("BoreCenterOffset", 36, -1323, 1),
    ("BoreCenterAngle", 37, -1121, 2),
)
_DIMENSION_HANDLES = (
    (-1766, _ARC, 2),
    (-1280, _POINT, 19),
    (-1268, _POINT, 9),
    (-1078, _LINE, 0),
    (-1066, _LINE, 4),
)


def _bindings(payload, display):
    for delta, operation, operands in _RELATIONS:
        start = display + delta
        flags = pack("<IHIHH", operation, 2, 0, 0xFFFE, 0)
        if payload[start-14:start] != flags:
            return False
        handles = b"".join(pack("<HHii", alias, index, -1, 0) for alias, index in operands)
        if payload[start:start+len(handles)] != handles:
            return False
    return all(payload[display+delta:display+delta+12] == pack("<HHii", alias, index, -1, 0)
               for delta, alias, index in _DIMENSION_HANDLES)


def _matches_geometry(segments, span, width, radius, offset, angle):
    if len(segments) != 11 or sum(bool(row["construction"]) for row in segments) != 3:
        return False
    centers = [(span/2+offset*cos(angle), offset*sin(angle))]
    x, y = centers[0]
    centers.extend(((x,-y),(-x,y),(-x,-y)))
    rings = [row for row in segments if row.get("full_circle") and not row["construction"]]
    if len(rings) != 4 or x <= span/2 or y <= 0:
        return False
    if any(not isclose(row["radius"], radius, abs_tol=1e-8) or
           dist(row["center"], (*center, 0)) > 1e-8 for row, center in zip(rings, centers, strict=True)):
        return False
    if offset+radius >= width/2 or radius >= min(x, y):
        return False
    lines = [row for row in segments if row["kind"] == "line" and row["construction"]]
    return any(dist(row["start"], (span/2,0,0)) <= 1e-8 and dist(row["end"], (x,y,0)) <= 1e-8
               for row in lines)


def annotate_slot_bores(tree, payload, names, scalars, raw_sketches):
    """Attach a solver recipe only when native dimensions and relation operands agree."""
    sketches = [feature for feature in tree["features"] if feature.get("type") == "ProfileFeature"]
    if len(sketches) != 1 or len(raw_sketches) != 1:
        return
    feature = sketches[0]
    model = feature.get("sketch", {})
    if feature.get("parents") != ["Front Plane"] or feature.get("suppressed") or len(model.get("slots", ())) != 1:
        return
    normalized = {entry["name"]: entry for entry in model["dimensions"]}
    if set(normalized) != {f"{label}@{feature['name']}" for label, *_ in _DIMENSIONS}:
        return

    names_at = {entry.offset: entry.value for entry in names}
    native = {entry.object_id: entry for entry in scalars if entry.object_id in {row[1] for row in _DIMENSIONS}}
    classes = [(at, name) for at, name in read_classes(payload) if at >= raw_sketches[0].owner_offset]
    display = next((at for at, name in classes if name == "moDisplayDistanceDim_c"), -1)
    if display < 1809 or len(native) != len(_DIMENSIONS) or not _bindings(payload, display):
        return
    values = {}
    for label, identity, relative, operation in _DIMENSIONS:
        scalar = native[identity]
        if (scalar.offset != display+relative or names_at[scalar.name_offset] != label or
                payload[scalar.offset+29:scalar.offset+37] != pack("<HIH", 0, operation, 2)):
            return
        values[label] = scalar.value if operation == 2 else scalar.value*1000

    width, span = values["D1"], values["D2"]
    dimensions = model["slots"][0]["dimensions"]
    if (not model["slots"][0].get("origin_midpoint")
            or not isclose(dimensions.get("span", {}).get("system_value", 0)*1000, span, abs_tol=1e-8)
            or not isclose(dimensions.get("diameter", {}).get("system_value", 0)*1000, width, abs_tol=1e-8)
            or not _matches_geometry(raw_sketches[0].segments, span, width, values["BoreRadius"],
                                     values["BoreCenterOffset"], values["BoreCenterAngle"])):
        return
    model["slot_bores"] = values
