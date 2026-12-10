# SPDX-License-Identifier: LGPL-2.1-or-later
"""Restore the measured rounded revolve's full-turn bounds from a partial source."""

from math import hypot
from struct import unpack_from

from .native_full_revolve_records import _fit_header_journal
from .native_partial_revolve_bounds import HEADER, LW, XY_VIEW, _retarget_bounds, _rounded_bounds, bounds, require


def retarget_inverse_bounds(streams, before_deg):
    """Return the four full-turn bounds carriers with the same saved header journal."""
    opening = bounds(before_deg)
    lightweight = streams[LW]
    require(len(lightweight) == 1437, "The inverse viewport is outside the measured layout")
    _fit_header_journal(streams[HEADER], lightweight[:4])
    tight, xy, xz, yz, _ = _rounded_bounds(360.)
    measured_xy = unpack_from("<10d", lightweight, XY_VIEW)
    # Full turns have identical padded X and Z extents. Reusing the qualified
    # XY words keeps the native precision of the stored projection scalars.
    radial = measured_xy[3]
    xz = (*xz[:5], radial, *xz[6:8], -radial, hypot(radial, radial))
    yz = (*yz[:5], radial, *yz[6:8], -radial, measured_xy[9])
    return _retarget_bounds(streams, opening, (tight, xy, xz, yz, radial))
