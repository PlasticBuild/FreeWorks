# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the common inner X position in the measured rounded revolve sketch."""

from math import isfinite, tau
from struct import error as StructError, pack_into, unpack_from

from . import native_full_revolve_history as history


STOCK_RADIUS_M = .004
OUTER_LIP_START_M = .007
# ResolvedFeatures offsets for the bottom and top inner point roles. Each point
# supplies its X coordinate to the adjacent cap line and the shared inner line.
INNER_X_FIELDS = (6118, 6939)


def _coordinates(raw):
    return tuple(unpack_from("<d", raw, offset)[0] for offset in INNER_X_FIELDS)


def _write_coordinates(raw, radius_m):
    edited = bytearray(raw)
    for offset in INNER_X_FIELDS:
        pack_into("<d", edited, offset, radius_m)
    return bytes(edited)


def _validate_partial(raw, sweep):
    from . import native_inverse_revolve_history as inverse
    from . import native_stock_revolve_history as stock

    classes = {name: offset for offset, name in history.read_classes(raw)}
    try:
        width = classes[history.AXIS] - classes[history.BOX]
    except KeyError as error:
        raise ValueError("The partial rounded revolve lacks its bounds or axis record") from error
    if width == inverse.PARTIAL_BOUNDS_WIDTH:
        opening = inverse._partial_history(raw)
        full_box = inverse._full_bounds_history(raw[opening.box:opening.axis], opening.producer)
    elif width == stock.COMPACT_BOX_SIZE:
        opening = stock.inspect_compact_history(raw)
        full_box = stock._full_box(raw[opening.box:opening.axis], opening.owner_record)
    else:
        raise ValueError("Unmeasured partial rounded revolve bounds layout")

    # Reconstruct the full framing in memory to reuse the established strict
    # sketch and axis check. The returned partial history keeps its own angle,
    # cap selectors, geometry caches and body revision record byte for byte.
    end = sweep.end_spec
    tail = bytearray(raw[end:])
    fields, state = history.slots(tau)
    for offset, value in fields.items():
        pack_into("<d", tail, offset, value)
    pack_into("<I", tail, 1904, state)
    closed = (raw[:opening.chooser] + inverse._full_chooser(opening) + full_box
              + raw[opening.axis:end] + tail)
    history.inspect_full_history(closed)


def inspect_inner_radius(raw):
    """Return the measured Sketch1 inner radius in mm after checking its unchanged records."""
    try:
        bottom, top = _coordinates(raw)
        history.require(bottom == top and 0. < bottom < OUTER_LIP_START_M,
                        "The measured inner endpoints must share a positive radius below the lip")
        # Normalize just the two mutable X fields for the existing strict
        # point roster, chooser and bound axis validation.
        normalized = raw if bottom == STOCK_RADIUS_M else _write_coordinates(raw, STOCK_RADIUS_M)
        sweep = history.inspect_turn(normalized)
        if sweep.radians == tau:
            history.inspect_full_history(normalized)
        else:
            _validate_partial(normalized, sweep)
        return bottom * 1000.
    except (IndexError, StructError, UnicodeError) as error:
        raise ValueError("Incomplete or malformed rounded revolve sketch") from error


def rewrite_inner_radius(raw, target_radius_mm):
    """Return expanded native history with both linked inner X positions updated."""
    before = inspect_inner_radius(raw)
    if target_radius_mm == before:
        return raw
    radius_m = target_radius_mm / 1000.
    history.require(isfinite(radius_m) and 0. < radius_m < OUTER_LIP_START_M,
                    "Choose an inner radius strictly between zero and the 7 mm lip start")
    result = _write_coordinates(raw, radius_m)
    history.require(inspect_inner_radius(result) == radius_m * 1000., "The inner-radius sketch edit failed readback")
    return result
