# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the radius and translated fixed-size lip in the measured full-turn sketch."""

from math import hypot, isclose, isfinite
from struct import error as StructError, pack_into, unpack_from

from . import native_full_revolve_history as history


STOCK_INNER_M = .004
STOCK_OUTER_M = .009
LIP_M = .002
STOCK_DIAGONAL_M = float.fromhex("0x1.c0187d374993ap-6")
INNER_X_FIELDS = (6118, 6939)
OUTER_X_FIELDS = (6296, 6458)
LIP_X_FIELDS = (6635, 6777)
BOX_DIAGONALS = (52, 270)


def _read_fields(raw, offsets):
    return tuple(unpack_from("<d", raw, offset)[0] for offset in offsets)


def _write_fields(raw, offsets, value):
    for offset in offsets:
        pack_into("<d", raw, offset, value)


def _write_outline(raw, diagonal_offsets, inner_m, outer_m, diagonal_m):
    edited = bytearray(raw)
    _write_fields(edited, INNER_X_FIELDS, inner_m)
    _write_fields(edited, OUTER_X_FIELDS, outer_m)
    _write_fields(edited, LIP_X_FIELDS, outer_m - LIP_M)
    _write_fields(edited, diagonal_offsets, diagonal_m)
    return bytes(edited)


def _inspect(raw):
    try:
        inner, top_inner = _read_fields(raw, INNER_X_FIELDS)
        outer, top_outer = _read_fields(raw, OUTER_X_FIELDS)
        center, tangent = _read_fields(raw, LIP_X_FIELDS)
        history.require(inner == top_inner and isfinite(outer) and outer == top_outer
                        and center == tangent == outer - LIP_M and 0. < inner < center,
                        "The full revolve must retain the positive bore, vertical outer wall and 2 mm lip")
        boxes = [offset for offset, name in history.read_classes(raw) if name == history.BOX]
        history.require(len(boxes) == 1, "Expected one full-turn sketch bounds declaration")
        box, = boxes
        offsets = tuple(box + relative for relative in BOX_DIAGONALS)
        half_height, = _read_fields(raw, (box + 36,))
        leading, backup = _read_fields(raw, offsets)
        diagonal = 2 * hypot(outer, half_height, outer)
        history.require(isfinite(diagonal) and leading == backup
                        and isclose(leading, diagonal, rel_tol=2e-15, abs_tol=0.),
                        "The two full-turn history bounds must match the current outer radius")
        canonical = _write_outline(raw, offsets, STOCK_INNER_M, STOCK_OUTER_M, STOCK_DIAGONAL_M)
        history.inspect_full_history(canonical)
        return inner, outer, half_height, offsets, canonical
    except (IndexError, StructError, UnicodeError) as error:
        raise ValueError("Incomplete or malformed rounded full-turn outline") from error


def inspect_outline_radii(raw):
    """Return the verified inner and outer profile radii in mm."""
    inner, outer, *_ = _inspect(raw)
    return inner * 1000., outer * 1000.


def inspect_outer_radius(raw):
    """Return the verified outer profile radius in mm."""
    return inspect_outline_radii(raw)[1]


def normalize_outline_history(raw):
    """Return checked RF with the two profile radii normalized to 4 and 9 mm."""
    return _inspect(raw)[-1]


def rewrite_outline_radii(raw, *, inner_mm=None, outer_mm=None):
    """Return expanded RF with the requested fixed-height, fixed-lip outline."""
    inner, outer, half_height, offsets, _ = _inspect(raw)
    inner_m = inner if inner_mm is None or inner_mm == inner * 1000. else inner_mm / 1000.
    outer_m = outer if outer_mm is None or outer_mm == outer * 1000. else outer_mm / 1000.
    history.require(isfinite(outer_m) and 0. < inner_m < outer_m - LIP_M,
                    "Choose a positive bore and an outer radius more than 2 mm larger")
    if (inner_m, outer_m) == (inner, outer):
        return raw
    diagonal = 2 * hypot(outer_m, half_height, outer_m)
    history.require(isfinite(diagonal), "The edited full revolve bounds must be finite")
    result = _write_outline(raw, offsets, inner_m, outer_m, diagonal)
    history.require(inspect_outline_radii(result) == (inner_m * 1000., outer_m * 1000.),
                    "The rounded sketch outline failed readback")
    return result


def rewrite_outer_radius(raw, target_radius_mm):
    """Move the outer wall and its R2 lip while keeping the current bore."""
    return rewrite_outline_radii(raw, outer_mm=target_radius_mm)
