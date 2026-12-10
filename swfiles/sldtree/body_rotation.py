# SPDX-License-Identifier: LGPL-2.1-or-later
"""Decode the measured native single-axis Move/Copy Body rotation."""

from math import cos, degrees, isclose, isfinite, pi, sin
from struct import unpack_from


MATRIX = 323
SHIFT = 403
PIVOT = 443
ANGLES = 471
EDIT_LIMIT = pi
BASES = ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.))


def native_matrix(axis, angle):
    """The native stored transform enumerates columns of the geometric matrix."""
    c, s = cos(angle), sin(angle)
    matrix = list(value for column in BASES for value in column)
    i, j = (axis + 1) % 3, (axis + 2) % 3
    matrix[4 * i] = matrix[4 * j] = c
    matrix[i * 3 + j], matrix[j * 3 + i] = s, -s
    return tuple(matrix)


def effective_shift(columns, pivot):
    return tuple(pivot[axis] - sum(columns[3 * col + axis] * pivot[col] for col in range(3))
                 for axis in range(3))


def decode_rotation(payload, at):
    if at < 0 or len(payload) < at + 531 or payload[at+26:at+40] != bytes(14):
        return None
    count, object_class, owner_class, selection_kind = unpack_from('<HHHI', payload, at+40)
    if count != 1 or not (object_class & owner_class & 0x8000) or selection_kind != 2:
        return None
    first, repeated = unpack_from('<II', payload, at+53)
    count, primary, previous, sentinel, output_primary, output_copy = unpack_from('<IIIiII', payload, at+299)
    if (count != 2 or first == 0 or primary != first or repeated != first or not previous or sentinel != -1
            or output_primary != 0 or output_copy != 0 or payload[at+519:at+531] != bytes(12)):
        return None
    if (unpack_from('<Q', payload, at+395) != (0,) or unpack_from('<d', payload, at+427) != (1.,)
            or payload[at+435:at+443] != bytes(8) or payload[at+467:at+471] != bytes(4)):
        return None
    angles = unpack_from('<3d', payload, at+ANGLES)
    active = [(index, value) for index, value in enumerate(angles) if value]
    pivot = unpack_from('<3d', payload, at+PIVOT)
    dormant = unpack_from('<3d', payload, at+495)
    if len(active) != 1 or not all(isfinite(value) for value in (*angles, *pivot, *dormant)):
        return None
    axis, angle = active[0]
    if not 1e-10 < abs(angle) <= EDIT_LIMIT:
        return None
    matrix = native_matrix(axis, angle)
    for offsets, expected in ((MATRIX, matrix), (SHIFT, effective_shift(matrix, pivot))):
        observed = unpack_from(f'<{len(expected)}d', payload, at+offsets)
        if not all(isclose(x, y, rel_tol=0, abs_tol=2e-13) for x, y in zip(observed, expected, strict=True)):
            return None
    return {'rotation_axis': BASES[axis], 'rotation_deg': degrees(angle),
            'rotation_pivot_mm': tuple(value * 1000. for value in pivot),
            'translation_mm': (0., 0., 0.), 'copy': False, 'native_body_ids': (primary, previous)}
