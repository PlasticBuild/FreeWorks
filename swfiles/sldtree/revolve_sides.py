# SPDX-License-Identifier: LGPL-2.1-or-later
"""SOLIDWORKS 2024 (17000) revolve with two Blind directions: Direction 2's own angle.

Measured on the EDIT94 pair (60 and 30 degrees, then only Direction 2 changed to 45) against the one-direction
revolves of the 2024 corpus. The end specification starts with 1 for one direction and 0 for two; the 24 bytes
after it are zero when every end is Blind. D1 is Direction 1's angle and D2 Direction 2's, in file order.

Behind each angle's value stand the model points (m) its dimension is drawn between: from, to and centre. From is
on the profile for both, so the two "to" points show which way each direction turns."""

from math import dist, isclose, isfinite, tau
from struct import pack, unpack_from

from .stock_axis import END_SPEC

SPEC_CLASS = "moRevEndSpec_c"
VERSION = 17000
_POINTS_MM = 1e-6
TWO_SIDED_END_SPEC = END_SPEC[:-52] + pack("<I24x2d8x", 0, 0.01, 0.01)


class RevolveSidesConflict(ValueError):
    """The file says two directions, but their two angles cannot be told apart safely."""


def _drawn(payload, row, end):
    """The from, to and centre points (mm) of an angle dimension, or None when they are not there."""
    at = row.offset + 31
    if at + 72 > end or any(payload[row.offset + 8:row.offset + 11]) or any(payload[row.offset + 15:at]):
        return None
    values = [value * 1000.0 for value in unpack_from("<9d", payload, at)]
    if not all(isfinite(value) and abs(value) < 1e6 for value in values):
        return None
    start, stop, centre = values[:3], values[3:6], values[6:]
    arm = dist(start, centre)
    return (start, stop, centre) if arm > _POINTS_MM and isclose(dist(stop, centre), arm, rel_tol=0, abs_tol=_POINTS_MM) else None


def read_second_angle(payload, owner, end, names, classes, scalars, sw_version):
    """(Direction 2's angle in radians, [profile point, Direction 1's end, Direction 2's end, centre] or None), or
    None for any other revolve (its reading does not change)."""
    if sw_version not in (None, VERSION):
        return None
    specs = [at for at, label in classes if owner.offset < at < end and label == SPEC_CLASS]
    if len(specs) != 1 or not payload.startswith(TWO_SIDED_END_SPEC, specs[0]):
        return None
    labels = {name.offset: name.value for name in names}
    rows = sorted((row for row in scalars if specs[0] + len(END_SPEC) < row.name_offset < end and not row.retired
                   and labels.get(row.name_offset) in ("D1", "D2")), key=lambda row: row.name_offset)
    if ([labels[row.name_offset] for row in rows] != ["D1", "D2"] or not all(row.object_id for row in rows)
            or rows[0].object_id == rows[1].object_id):
        raise RevolveSidesConflict("The two revolve directions do not have one angle each")
    first, second = (row.value for row in rows)
    if not (isfinite(first) and isfinite(second) and first > 0 and second > 0 and first + second <= tau + 1e-9):
        raise RevolveSidesConflict("The two revolve angles are not a possible turn")
    one, two = (_drawn(payload, row, end) for row in rows)
    if one is None or two is None or dist(one[0], two[0]) > _POINTS_MM or dist(one[2], two[2]) > _POINTS_MM:
        return second, None
    return second, [one[0], one[1], two[1], one[2]]
