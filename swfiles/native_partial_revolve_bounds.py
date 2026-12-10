# SPDX-License-Identifier: LGPL-2.1-or-later
"""Audit and retarget saved bounds of the measured rounded partial revolve."""

from math import hypot, isclose, radians, sin
from struct import pack_into, unpack_from


CONFIG = "Contents/Config-0"
HEADER = CONFIG + "-ModelHeader"
LW = CONFIG + "-LWDATA"
DISPLAY_STAMP = "_DL_VERSION_17000/DLUpdateStamp"
DISPLAY = "Contents/DisplayLists"
GRAPHICS_STREAMS = frozenset({DISPLAY, DISPLAY_STAMP, "Preview", "PreviewPNG"})
PLANE_RECORD = b"\xff\xff\x01\x00\x15\x00moTransRefPlaneData_c"
MODEL_HEADER = b"\xff\xff\x01\x00\x0a\x00moHeader_c"
CONFIG_PLANE_SUFFIX = 22440
CONFIG_TIGHT_DELTA = 52
XY_VIEW = 341
XZ_VIEW = 735
YZ_VIEW = 1133


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def near(actual, expected):
    return isclose(actual, expected, abs_tol=2e-14, rel_tol=0)


def bounds(angle):
    """Return tight and orthographic data for the fixed R9 × H10 mm profile."""
    require(180 < angle < 270, "The measured partial-revolve interval is between 180 and 270 degrees")
    return _rounded_bounds(angle)


def _rounded_bounds(angle):
    radius, half_height = .009, .005
    zmax = radius if angle == 360 else -radius * sin(radians(angle))
    zcenter, zhalf = (zmax - radius) / 2, (zmax + radius) / 2
    tight = (0, half_height, zcenter, radius, 2 * half_height, zmax,
             -radius, 0, -radius, hypot(radius, half_height, zhalf))
    padx, pady, padz = (1.1 * span for span in (radius, half_height, zhalf))
    upper, lower = zcenter + padz, zcenter - padz
    xy = (0, half_height, 0, padx, half_height + pady, 0,
          -padx, half_height - pady, 0, hypot(padx, pady))
    xz = (0, 0, zcenter, padx, 0, upper, -padx, 0, lower, hypot(padx, padz))
    yz = (0, half_height, zcenter, 0, half_height + pady, upper,
          0, half_height - pady, lower, hypot(pady, padz))
    return tight, xy, xz, yz, padz


def retarget_bounds(streams, old_angle, new_angle):
    """Return four expanded replacements while retaining all source context bytes."""
    return _retarget_bounds(streams, bounds(old_angle), bounds(new_angle))


def graphics_omitted(streams):
    return GRAPHICS_STREAMS.isdisjoint(streams)


def _retarget_bounds(streams, expected, updated):
    config, header, lw = (streams[key] for key in (CONFIG, HEADER, LW))
    plane = len(config) - CONFIG_PLANE_SUFFIX
    require(config.find(PLANE_RECORD) == plane and config.rfind(PLANE_RECORD) == plane and plane >= 0,
            "The native Config bounds are outside the measured plane record")
    config_box = plane + CONFIG_TIGHT_DELTA
    require(header == streams['Header2'] and header.startswith(MODEL_HEADER)
            and len(header) >= len(MODEL_HEADER) + 160,
            "The two native model headers disagree or are outside the measured layout")
    stamp = streams.get(DISPLAY_STAMP, b'')
    require(len(lw) == 1437 and len(streams['ModelStamps']) == 12 and lw[:4] == streams['ModelStamps'][4:8]
            and (graphics_omitted(streams) or (len(stamp) == 6 and stamp[:4] == lw[:4])),
            "The saved viewport and document display revisions disagree")
    require(config[config_box:config_box + 80] == header[-160:-80] == lw[4:84],
            "The tight bounds records disagree")

    def patch(payload, position, original, replacement):
        current = unpack_from(f"<{len(original)}d", payload, position)
        require(all(near(raw, measured) for raw, measured in zip(current, original, strict=True)),
                f"The saved bounds at offset {position} do not describe the measured revolve")
        for index, (before, after) in enumerate(zip(original, replacement, strict=True)):
            if before != after:
                pack_into('<d', payload, position + index * 8, after)

    config, header, lw = map(bytearray, (config, header, lw))
    for data, offset in ((config, config_box), (header, len(header) - 160), (lw, 4)):
        patch(data, offset, expected[0], updated[0])
    for index, offset in enumerate((XY_VIEW, XZ_VIEW, YZ_VIEW), 1):
        patch(lw, offset, expected[index], updated[index])
    old_pad, new_pad = expected[4], updated[4]
    for offset in (955, 1337):
        patch(lw, offset, (old_pad, -old_pad), (new_pad, -new_pad))
    return {CONFIG: bytes(config), HEADER: bytes(header), 'Header2': bytes(header), LW: bytes(lw)}
