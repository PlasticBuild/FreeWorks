# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget the native tight and view boxes of a rounded full-turn profile."""

from math import hypot, isfinite
from struct import pack_into, unpack_from

from .native_partial_revolve_bounds import HEADER, LW, XY_VIEW, XZ_VIEW, YZ_VIEW, _retarget_bounds, near, require
from .native_revolve_header_journal import fit_header_journal


HALF_HEIGHT = .005000000000000001
# The XY and XZ view records repeat their padded X limits before the next view.
PROJECTED_LIMITS = 204
VIEW_PLANE = b"\xff\xfe\xff\x15" + "moDefaultRefPlnData_c".encode("utf-16-le")


def _limits(radius):
    height = HALF_HEIGHT
    # The native projection adds the extension to each limit independently.
    padding, padded_height = radius + .1 * radius, height + .1 * height
    radial_diagonal = hypot(padding, padded_height)
    tight = (0., height, 0., radius, 2 * height, radius, -radius, 0., -radius,
             hypot(radius, height, radius))
    xy = (0., height, 0., padding, height + padded_height, 0.,
          -padding, height - padded_height, 0., radial_diagonal)
    xz = (0., 0., 0., padding, 0., padding, -padding, 0., -padding, hypot(padding, padding))
    yz = (0., height, 0., 0., height + padded_height, padding,
          0., height - padded_height, -padding, radial_diagonal)
    return tight, xy, xz, yz, padding


def retarget_outer_bounds(streams, before_mm, after_mm):
    """Return the four full-turn envelope streams, retaining the original save journal."""
    require(all(isfinite(radius) and radius > 0. for radius in (before_mm, after_mm)),
            "The outer radius must be a positive finite value")
    source, result = (_limits(radius / 1000.) for radius in (before_mm, after_mm))
    fit_header_journal(streams[HEADER], streams[LW][:4])
    replacements = _retarget_bounds(streams, source, result)
    lw = bytearray(replacements[LW])
    prior = streams[LW]
    padded_y = HALF_HEIGHT + .1 * HALF_HEIGHT
    for start, secondary in ((XY_VIEW, padded_y), (XZ_VIEW, source[4]), (YZ_VIEW, padded_y)):
        position = start + PROJECTED_LIMITS
        measured = unpack_from("<4d", prior, position)
        expected = (source[4], -source[4], secondary, -secondary)
        require(prior[position-4:position] == b"\xfc\xff\xff\xff"
                and prior.startswith(VIEW_PLANE, position + 32)
                and all(near(before, measured_value) for before, measured_value in zip(expected, measured, strict=True)),
                "The saved projection limits disagree with the full revolve")
        if start != YZ_VIEW and source[4] != result[4]:
            pack_into("<2d", lw, position, result[4], -result[4])
    replacements[LW] = bytes(lw)
    return replacements
