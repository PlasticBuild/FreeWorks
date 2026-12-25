# SPDX-License-Identifier: LGPL-2.1-or-later
"""SOLIDWORKS 2024 (17000) thin boss revolve, one Blind direction and a two-direction wall (class moRevolutionThin_c).

Measured on the EDIT95 pair (walls 1 and 3 mm, then the first one changed to 2 mm). D1 is the angle, D3 the first
and D4 the second thickness. Behind its value every one of these dimensions keeps the three model points it is
drawn between, so the file itself says which way the revolve turns and on which side of the profile each thickness
lies. The axis is the record stock_axis reads, with its sketch-handle class written as a token because the thin
record declared that class before it."""

from math import cos, dist, isclose, isfinite, sin, tau
from struct import pack, unpack_from

from .stock_axis import END_SPEC, INLINE_COMPONENT, LINE_REF, VERSION, _resolve_stock_axis

OWNER = "moRevolutionThin_c"
THIN_SPEC = "moThinSpec_c"
TWO_DIRECTION = 3                       # swThinWallTwoDirection, the only wall type measured
_WALL_TYPE = pack("<2d", 1e-7, -2.0)     # the wall type follows these two numbers, behind the two thicknesses
_TOLERANCE_MM = 1e-6


class ThinRevolveConflict(ValueError):
    """The record is a thin revolve, but it is not the measured one or its parts disagree."""


def _check(condition, message):
    if not condition:
        raise ThinRevolveConflict(message)


def _axis(payload, owner, names, sketch_markers, start, trailer):
    """The construction line the revolve turns about, resolved to the line of its own sketch."""
    raw = payload[start:start + 253 + len(END_SPEC)]
    _check(raw.startswith(LINE_REF) and raw[252:] == b"\0" + END_SPEC, "The thin revolve does not end at one Blind angle")
    frame = LINE_REF + INLINE_COMPONENT + raw[len(LINE_REF) + 2:]
    component, unit = unpack_from("<2H", raw, len(LINE_REF))
    cached, = unpack_from("<I", frame, 163)
    _check(all(0x8000 < token < 0xFFFF for token in (component, unit))
           and frame[48:131] == pack("<H41x16s20xI", 2, b"\xff" * 16, VERSION)
           and frame[143:163] == pack("<i4I", -1, 0, 1, 1, 0)
           and frame[167:223] == pack("<12xiiiII12xi8x", -12345, -12345, -12345, 0, VERSION, -1)
           and trailer is not None and 0 < cached <= 0xFFFF
           and unpack_from("<I", payload, trailer + 42) == (cached + 1,), "Unmeasured thin revolve axis record")
    axis = _resolve_stock_axis(payload, owner, names, sketch_markers, start, frame, cached)
    return {"profile": axis["profile"], "profile_id": axis["profile_id"], "entity_index": axis["entity_index"],
            "origin": axis["origin_mm"], "direction": axis["direction"], "length_mm": axis["length_mm"]}


def _points(payload, row, end):
    """The three model points (mm) a dimension is drawn between: from, to and, for an angle, its centre."""
    at = row.offset + 31
    _check(at + 72 <= end and not any(payload[row.offset + 8:row.offset + 11])
           and not any(payload[row.offset + 15:at]), "Unmeasured thin revolve dimension record")
    values = [value * 1000.0 for value in unpack_from("<9d", payload, at)]
    _check(all(isfinite(value) for value in values), "A thin revolve dimension has no points")
    return values[:3], values[3:6], values[6:]


def _sub(a, b):
    return [x - y for x, y in zip(a, b, strict=True)]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def _turned(arm, axis, angle):
    """arm (square to the unit axis) turned right-handed about it."""
    side = [axis[1] * arm[2] - axis[2] * arm[1], axis[2] * arm[0] - axis[0] * arm[2], axis[0] * arm[1] - axis[1] * arm[0]]
    return [x * cos(angle) + y * sin(angle) for x, y in zip(arm, side, strict=True)]


def _dimensions(payload, owner, end, names, scalars):
    labels = {name.offset: name.value for name in names}
    rows = sorted((row for row in scalars if owner.offset < row.name_offset < end), key=lambda row: row.name_offset)
    found = [labels.get(row.name_offset) for row in rows]
    if found[3:] == ["D7"] and rows[3].value == 0.0:       # the unused corner radius, written once a thickness was edited
        rows, found = rows[:3], found[:3]
    _check(found == ["D1", "D3", "D4"] and all(row.object_id and not row.retired for row in rows)
           and len({row.object_id for row in rows}) == 3, "The thin revolve does not have one angle and two thicknesses")
    return rows


def _wall_type(payload, start, end):
    at = payload.find(_WALL_TYPE, start, end)
    _check(at >= 0 and payload.find(_WALL_TYPE, at + 1, end) < 0 and at + len(_WALL_TYPE) + 4 <= end,
           "The thin wall type is not read")
    return unpack_from("<I", payload, at + len(_WALL_TYPE))[0]


def read_thin_revolve(payload, owner, end, names, classes, scalars, sketch_markers, turns, trailer):
    """The operation properties of a measured thin revolve; ValueError for any other one."""
    inside = [(at, label) for at, label in classes if owner.offset < at < end]
    specs = [at for at, label in inside if label == "moRevEndSpec_c"]
    thin = [at for at, label in inside if label == THIN_SPEC]
    lines = [at for at, label in inside if label == "moLineRef_w"]
    _check(len(specs) == len(thin) == len(lines) == len(turns) == 1 and turns[0][1] == lines[0]
           and lines[0] < specs[0] < thin[0], "Unmeasured thin revolve record")
    reverse = turns[0][0]
    axis = _axis(payload, owner, names, sketch_markers, lines[0], trailer)
    turn, first, second = _dimensions(payload, owner, end, names, scalars)
    _check(turn.name_offset < thin[0] < first.name_offset, "The thicknesses are not in the thin record")
    _check(_wall_type(payload, second.name_offset, end) == TWO_DIRECTION, "The thin wall is not a two-direction wall")
    angle = turn.value
    _check(0.0 < angle <= tau + 1e-9, "The thin revolve has no possible angle")

    start, stop, centre = _points(payload, turn, end)
    arm, turned = _sub(start, centre), _sub(stop, centre)
    direction = axis["direction"]
    reach = _sub(centre, axis["origin"])
    along = _dot(reach, direction)
    _check(dist(reach, [along * d for d in direction]) < _TOLERANCE_MM and abs(_dot(arm, direction)) < _TOLERANCE_MM
           and _dot(arm, arm) > 0.0, "The angle is not drawn about the axis of the thin revolve")
    _check(dist(_turned(arm, direction, -angle if reverse else angle), turned) < _TOLERANCE_MM,
           "The angle is not drawn on the side the thin revolve turns to")

    walls, points = [], []
    for row in (first, second):
        here, there, _unused = _points(payload, row, end)
        thickness = row.value * 1000.0
        _check(thickness > 0.0 and isclose(dist(here, there), thickness, rel_tol=0.0, abs_tol=_TOLERANCE_MM),
               "A thickness is not drawn at its own length")
        walls.append(thickness)
        points.append([here, there])
    _check(dist(points[0][0], points[1][0]) < _TOLERANCE_MM
           and dist([x / walls[0] for x in _sub(points[0][1], points[0][0])],
                    [-x / walls[1] for x in _sub(points[1][1], points[1][0])]) < _TOLERANCE_MM,
           "The two thicknesses are not drawn to opposite sides of the profile")
    return {"operation": "join", "reverse": reverse, "revolution_axis": axis,
            "thin_revolve": {"angle": angle, "walls": walls, "wall_points": points}}
