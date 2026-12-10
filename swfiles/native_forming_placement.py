# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite the measured circular forming-tool guides including native-save returns."""

from math import isclose, sqrt
from struct import pack, pack_into, unpack_from

if __package__:
    from .native_forming_tool_path import read_tool_paths
else:
    from native_forming_tool_path import read_tool_paths


INITIAL_PREFIX = (
    ("half", (-6242, -3730, -3284, -2746, -1420, -1372, -721, -705)),
    ("full", (-3570,)), ("x", (-4069,)), ("y", (-4061,)),
)
INITIAL_SUFFIX = (
    ("half", (801, 1227, 1805, 2241)), ("full", (951, 1955)),
    ("x", (517, 1511)), ("y", (525, 1519)),
)
RETURN_PREFIX = (
    ("half", (-3726, -1372, -705)), ("full", (-3566,)),
    ("x", (-4065,)), ("y", (-4057,)),
)
RETURN_SUFFIX = (
    ("half", (801, 1805)), ("full", (951, 1955)),
    ("x", (517, 1511)), ("y", (525, 1519)),
)
STALE_PREFIX = (-6238, -3280, -2742, -1420, -721)
STALE_SUFFIX = (1227, 2241)


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _class(data, name):
    marker = b"\xff\xff\x01\x00" + pack("<H", len(name)) + name
    _require(data.count(marker) == 1, f"Expected one native {name.decode()} class")
    return data.index(marker)


def _radius(depth_mm):
    _require(4.75 <= depth_mm <= 5.375, "Unsupported centered forming-tool depth")
    depth = depth_mm / 1000
    separation = .003 + .005
    return (.025 - .003) + sqrt(separation**2 - (separation - depth)**2)


def _close(left, right):
    return isclose(left, right, rel_tol=0, abs_tol=1e-14)


def _value(data, at):
    _require(0 <= at <= len(data)-8, "The saved placement guide is incomplete")
    return unpack_from("<d", data, at)[0]


def rewrite_placement(history, before_mm, after_mm, *, manager=None):
    """Rewrite active guide geometry, retaining measured cached predecessor guide values."""
    old, new = _radius(before_mm), _radius(after_mm)
    outer, tool, flat, fold = (_class(history, name) for name in (
        b"moFormToolInstance_c", b"moFormTool_c", b"moTemplateFlatPattern_c", b"moFoldUpDownSketchFolder_c",
    ))
    _require(outer < tool < flat < fold, "Unsupported outer forming-tool guide order")
    framing = (tool - outer, fold - flat)
    if framing == (6901, 12211):
        qualifiers = read_tool_paths(history, manager=manager)
        _require(qualifiers.outer_alias is not None, "Expected the native-saved guide's three tool paths")
        prefix, suffix = RETURN_PREFIX, RETURN_SUFFIX
        stale = [_value(history, anchor + offset) for anchor, offsets in (
            (tool, STALE_PREFIX), (fold, STALE_SUFFIX),
        ) for offset in offsets]
        starting = stale[0]
        epsilon = 1e-14
        _require(_radius(4.75) / sqrt(2) - epsilon <= starting <= _radius(5.375) / sqrt(2) + epsilon
                 and all(_close(value, starting) for value in stale),
                 "The seven retained guide operands do not share a qualified predecessor radius")
    else:
        _require(framing in ((6889, 12201), (6905, 12201)), "Unsupported outer forming-tool guide framing")
        prefix, suffix = INITIAL_PREFIX, INITIAL_SUFFIX

    slopes = {"half": 1 / sqrt(2), "full": sqrt(2),
              "x": float.fromhex("0x1.e9a0c6e7bdb1fp-1"), "y": float.fromhex("0x1.2b637cf83d5c8p-2")}
    result = bytearray(history)
    for anchor, active in ((tool, prefix), (fold, suffix)):
        for role, offsets in active:
            for offset in offsets:
                at = anchor + offset
                _require(_close(_value(history, at), old * slopes[role]),
                         f"The saved placement guide has conflicting {role} data at {at}")
                if before_mm != after_mm:
                    pack_into("<d", result, at, new * slopes[role])
    return bytes(result)
