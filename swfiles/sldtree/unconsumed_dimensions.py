# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind named two-point dimensions on unconsumed SOLIDWORKS sketches."""
from bisect import bisect_right
from collections import defaultdict
from math import dist, isclose, isfinite
from struct import pack, unpack_from

from .legacy_markers import _record_fields, _record_lists
from .named_rectangles import handles


def _class(name):
    return b"\xff\xff\x01\x00" + pack("<H", len(name)) + name


_LENGTH = _class(b"moLengthParameter_c")
_POINT = _class(b"sgPointHandle")
_AXES = {"x": _class(b"sgPntPntHorDist"), "y": _class(b"sgPntPntVertDist"), "distance": _class(b"sgPntPntDist")}
_REUSED_HORIZONTAL = pack("<H4xH", 0x80b9, 0x80bb)
_HORIZONTAL_DECLARATION = _AXES["x"] + bytes(4) + _LENGTH
_RETIRED_HORIZONTAL = pack("<BBIii", 0, 0, 1, 0x10002, 0)


def _selector(payload, scalar, owner_start, *, ellipse):
    name = scalar.name_offset
    if not ellipse and payload[name - 8:name] == _REUSED_HORIZONTAL:
        # Re-adding D1 uses class references to the preceding retired D1.
        # Both records must belong to this sketch and name the same dimension.
        # A second re-add (ID 29) chains through the retired re-added record (ID 28).
        if scalar.offset - name != 32:
            return None
        current = name
        for _ in range(2):
            previous = current - 141
            if (previous < owner_start or payload[previous:previous + 10] != payload[name:name + 10]
                    or payload[previous + 61:previous + 75] != _RETIRED_HORIZONTAL):
                return None
            if (previous - len(_HORIZONTAL_DECLARATION) >= owner_start
                    and payload[previous - len(_HORIZONTAL_DECLARATION):previous] == _HORIZONTAL_DECLARATION):
                return "x", 0x80a7
            if payload[previous - 8:previous] != _REUSED_HORIZONTAL:
                return None
            current = previous
        return None
    if payload[name-len(_LENGTH):name] == _LENGTH:
        end = name-len(_LENGTH)
        point_token = 0x80a7
    elif payload[name-2:name] == pack("<H", 0x80ce) and _LENGTH in payload[:name]:
        end = name-2
        point_token = 0x80b0
    else:
        return None
    selector_end = end-4
    if payload[selector_end:end] != bytes(4):
        return None
    axis = next((key for key, declaration in _AXES.items()
                 if selector_end-len(declaration) >= owner_start
                 and payload[selector_end-len(declaration):selector_end] == declaration), None)
    if axis is None:
        return None
    return axis, point_token


def point_dimension(payload, scalar, owner_start, owner_end, *, ellipse=False):
    """Decode the guarded parameter header and its point operands."""
    name = scalar.name_offset
    if scalar.retired or not owner_start < name < scalar.offset < owner_end - 73 or _POINT not in payload[:owner_end]:
        return None
    selector = _selector(payload, scalar, owner_start, ellipse=ellipse)
    if selector is None:
        return None
    axis, point_token = selector
    status = payload[scalar.offset+29:scalar.offset+43]
    if status == pack("<BBIii", 0, 0, 1, 2, 0):
        driving = True
    elif status == pack("<BBIii", 1, 0, 1, 3, 0):
        driving = False
    else:
        return None
    operands = handles(payload, scalar.offset+43, point_token)
    if operands is None and ellipse and point_token == 0x80a7 and axis == "x":
        # Selecting both major apices introduces two class entries before the
        # point reference used by the horizontal dimension.
        alternatives = handles(payload, scalar.offset+43, 0x80a9)
        if alternatives == (5, 3):
            operands = alternatives
    if not operands or operands[0] == operands[1] or payload[scalar.offset+67:scalar.offset+73] != pack("<3H", 1, 1, 1):
        return None
    return axis, driving, operands


def _operands(owned, indices):
    tables = _record_lists(owned)
    if len(tables) != 1 or max(indices) >= len(tables[0].points):
        return None
    points = []
    for index in indices:
        offset = _record_fields(owned, tables[0].points[index])
        if offset is None or offset+18 > len(owned):
            return None
        mask, x, y = unpack_from("<Hdd", owned, offset)
        if mask != 0x1e or not (isfinite(x) and isfinite(y)):
            return None
        points.append((x*1000, y*1000, 0.0))
    return points


def _attachment(segments, points):
    first, second = points
    matches = []
    for seg in segments:
        if seg.get("construction"):
            continue
        if seg["kind"] == "line":
            for position, a, b in ((1, seg["start"], seg["end"]), (2, seg["end"], seg["start"])):
                if dist(first, a) < 1e-7 and dist(second, b) < 1e-7:
                    matches.append((seg["index"], "line", position, False))
        elif seg["kind"] == "ellipse" and dist(seg["start"], seg["end"]) < 1e-7:
            center = seg["center"]
            for role in ("major", "minor"):
                vertex = seg[role]
                opposite = tuple(2*c-v for c, v in zip(center, vertex, strict=True))
                for position, start, end in ((1, opposite, vertex), (2, vertex, opposite)):
                    if dist(second, end) < 1e-7:
                        if dist(first, center) < 1e-7:
                            matches.append((seg["index"], role, position, False))
                        elif dist(first, start) < 1e-7:
                            matches.append((seg["index"], role, position, True))
    return matches[0] if len(matches) == 1 else None


def annotate(tree, payload, names, scalars):
    features = tree["features"]
    owners = {n.offset: n.value for n in names}
    used = {parent.split("<", 1)[0] for f in features for parent in f.get("parents", ())}
    positions = defaultdict(list)
    feature_names = {feature["name"] for feature in features}
    for name in names:
        if name.object_id is not None and name.value in feature_names:
            positions[name.value].append(name.offset)
    boundaries = sorted(offset for offsets in positions.values() for offset in offsets)
    boundaries.append(len(payload))
    for feature in features:
        sketch = feature.get("sketch")
        if not sketch or feature["name"] in used or feature.get("suppressed"):
            continue
        segments, dimensions = sketch["segments"], sketch["dimensions"]
        if not segments or len(dimensions) != 1 or len(positions[feature["name"]]) != 1:
            continue
        start, = positions[feature["name"]]
        end = boundaries[bisect_right(boundaries, start)]
        dimension, = dimensions
        candidates = [s for s in scalars if start < s.name_offset < end
                      and dimension["name"] == owners[s.name_offset]+"@"+feature["name"]]
        ellipse = len(segments) == 1 and segments[0]["kind"] == "ellipse"
        decoded = [(scalar, record) for scalar in candidates
                   if (record := point_dimension(payload, scalar, start, end, ellipse=ellipse)) is not None]
        if len(decoded) != 1:
            continue
        (scalar, record), = decoded
        axis, driving, indices = record
        points = _operands(payload[start:end], indices)
        if points is None:
            continue
        if axis == "distance":
            signed_value = dist(*points)
        else:
            ordinate = 0 if axis == "x" else 1
            signed_value = points[1][ordinate]-points[0][ordinate]
        attachment = _attachment(segments, points)
        if attachment is None or not isclose(abs(signed_value), 1000*scalar.value, abs_tol=1e-7):
            continue
        sketch["native_unconsumed_dimension"] = {
            "attachment": attachment[:3], "full_axis": attachment[3], "axis": axis, "value": signed_value,
            "driving": driving, "name": owners[scalar.name_offset],
        }
