# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the patterned Front plane records around its separate bore extents."""

from dataclasses import dataclass
from math import isfinite, sqrt
from struct import pack_into, unpack_from


from .. import native_patterned_drawing as drawing


PLANE = drawing.declaration("moDrawingRefPlnData_c")
MANAGER = drawing.declaration("moRelMgr_c")
PREFIX_SIZE = 2142
GENERIC_SUFFIX = 2146
SUPPORT_WIDTH = 92
COMMON_SUFFIX_SIZE = 1705
INLINE_SUPPORT_ROWS = {
    4: ((9, 9, 15), (14, 10, 12), (13, 11, 11), (6, 12, 7), (14, 13, 19), (18, 14, 16)),
    5: ((9, 9, 15), (14, 10, 12), (13, 11, 19), (18, 12, 16), (17, 13, 11),
        (6, 14, 7), (14, 15, 15), (18, 16, 23), (22, 17, 20)),
}


def require_a4_position(view_xy_m, outer_m):
    margin = outer_m + .0042
    x, y = view_xy_m
    drawing.require(isfinite(outer_m) and outer_m > 0 and margin < x < .297 - margin and margin < y < .210 - margin,
                    "The orthogonal Front outline must fit on landscape A4")


def front_rectangles(view_xy_m, outer_m):
    x, y = view_xy_m
    actual = (x - outer_m, y - outer_m, x + outer_m, y + outer_m)
    padded = (actual[0] - .0042, actual[1] - .0042, actual[2] + .0042, actual[3] + .0042)
    return actual, padded


@dataclass(frozen=True)
class PlaneLayout:
    view_xy_m: tuple[float, float] = (.140, .102)
    outer_m: float = .0555
    depth_m: float = 20.15 / 1000
    stored_bores: int = 3
    support_owner_id: int = 104
    native_resave_flags: bool = False
    terminal_projection_flag: int = 0
    sketch_clock: tuple[int, int] = (0x01DD7FF1, 0xBDFCA56D)
    secondary_plane_clock: tuple[int, int] = (0x01DD7FF1, 0xBE444818)
    projected_view_clock: tuple[int, int] = (0x01DD7FF1, 0xBDFC7E54)
    display_settings: tuple[float, float, float] = (.03730947600883355, .003955678041203031, .9623268757980665)
    inline_count_layout: bool = False
    role_class_shift: int = 0
    view_scale: float = 1.

    @classmethod
    def fresh(cls, instances):
        drawing.require(type(instances) is int and instances in (2, 3, 4),
                        "Expected two to four measured pattern instances")
        return cls(stored_bores=instances + 1, inline_count_layout=instances > 2)

    @property
    def extra_classes(self):
        extra = self.stored_bores - 3
        return (2 * extra if self.inline_count_layout else (0, 3, 5)[extra]) + self.role_class_shift

    def validate(self):
        drawing.require(self.stored_bores in (3, 4, 5) and 0 < self.support_owner_id < 256 and
                        (not self.inline_count_layout or self.stored_bores in INLINE_SUPPORT_ROWS) and
                        (self.role_class_shift == 0 or self.role_class_shift in (-2, 4)
                         and self.inline_count_layout == (self.stored_bores > 3)) and
                        self.terminal_projection_flag in (0, 1), "Unmeasured patterned plane allocation")
        drawing.require(all(map(isfinite, (*self.view_xy_m, self.outer_m, self.depth_m, *self.display_settings))) and
                        0 < self.outer_m and 0 < self.depth_m, "Expected finite Front-view geometry")
        require_a4_position(self.view_xy_m, self.outer_m * self.view_scale)


def _neutral_plane(front):
    """Use the generic named Front record generator as the shared schema."""
    key = drawing.DEFINITION
    size, fields = front["RECORDS"][key]
    strings = {name: " " * width for _, name, width in front["SPEC"]["TEXT"][key]}
    fixed = front["EMIT"](size, fields, strings=strings)
    start = drawing.unique(fixed, PLANE)
    stop = drawing.unique(fixed, MANAGER)
    plane = fixed[start:stop]
    wide = front["WIDE"]
    drawing.require(len(plane) == 3943 and plane.startswith(PLANE) and
                    all(plane.startswith(wide(name), at) for at, name in
                        ((210, "Sketch2"), (871, "Plane3"), (1317, "Sketch3"), (3599, "*Front"))),
                    "The shared authored Front plane frame changed")
    return plane


def _assign(payload, fields):
    for offset, format, value in fields:
        pack_into("<" + format, payload, offset, value)


def emit_projection_prefix(front, layout=PlaneLayout()):
    """Emit the upper plane and projected owner records through bore-extents start."""
    layout.validate()
    neutral = _neutral_plane(front)
    result = bytearray(neutral[:PREFIX_SIZE])
    # The generic Front has a four-byte extra fit record before this support tail.
    result[2072:PREFIX_SIZE] = neutral[2076:GENERIC_SUFFIX]
    x, y = layout.view_xy_m
    scale = layout.view_scale
    half_depth = layout.depth_m / 2
    # Preserve the measured rounding of this local extent independently of placement.
    span = .140 - (.140 - layout.outer_m - .0025)
    plane_z = 0. if scale == 1. else -0.
    pack_into("<3d", result, 27, x, y, plane_z)
    for at in (76, 804):
        pack_into("<4d", result, at, -x / scale, -y / scale, -plane_z, 1. / scale)
    for offset, clock in ((353, layout.sketch_clock), (1012, layout.secondary_plane_clock),
                          (1460, layout.secondary_plane_clock)):
        pack_into("<2I", result, offset, *clock)
    release_flag = 0xC0 if layout.native_resave_flags else 0x40
    _assign(result, (
        (206, "H", 0x807A), (208, "H", 0x8035), (235, "B", release_flag),
        (385, "H", 0x807D), (487, "B", 3), (495, "B", 2), (601, "B", 5),
        (702, "H", 0x8081), (704, "H", 0x805C),
        (797, "H", 0x010F + layout.extra_classes), (851, "I", layout.support_owner_id),
        (867, "H", 0x8075), (869, "H", 0x8035), (894, "B", release_flag),
        (1144, "d", half_depth), (1166, "H", 0x8078), (1184, "d", half_depth), (1233, "d", -half_depth),
        (1313, "H", 0x807A), (1315, "H", 0x8035), (1342, "B", release_flag),
        (1492, "H", 0x807D), (1494, "I", 4 * (layout.stored_bores + 1)),
        (1582, "d", span), (1724, "d", -span), (1858, "d", -span), (2000, "d", span),
        (2066, "I", 0), (2072, "I", 11),
    ))
    pack_into("<d8xH", result, 2124, 1., 30)
    return bytes(result)


def _support_reference(group_owner, item, next_group):
    """Encode a projected support reference and its three roster operands."""
    result = bytearray(SUPPORT_WIDTH)
    pack_into("<H4xd8xIIBQf", result, 0, group_owner, -1., item, 0x001FFFFF, 3, 0xFFFFFFFFFFFFFFFF, -1.)
    pack_into("<3H2xf2xI", result, 49, 5, 1, 1, -1., 4)
    pack_into("<d8xH", result, 74, 1., next_group)
    return bytes(result)


def _terminal_record(neutral, layout):
    x, y = layout.view_xy_m
    scale = layout.view_scale
    outer, depth = layout.outer_m, layout.depth_m
    half_depth = depth / 2
    extra = layout.stored_bores - 3
    extra_classes = layout.extra_classes
    first_support = 13 + 4 * extra if layout.inline_count_layout else (13, 18, 22)[extra]
    result = bytearray(neutral[-COMMON_SUFFIX_SIZE:])
    _assign(result, (
        (0, "H", first_support), (108, "I", 21 + 4 * extra), (112, "I", 12 + 3 * extra),
        (222, "I", 18 + 3 * extra), (323, "H", 0x8081), (325, "H", 0x805C),
        (418, "H", 0x011A + extra_classes), (441, "d", -half_depth),
        (875, "H", 0x0113 + extra_classes), (879, "H", 0x011D + extra_classes), (881, "B", 0x9A),
        (905, "B", 0x8A), (945, "B", 0x98), (948, "B", 0), (1080, "d", half_depth),
        (1147, "B", layout.terminal_projection_flag), (1544, "B", 0x7B), (1596, "B", 0x85),
    ))
    if layout.stored_bores == 3 and layout.role_class_shift == -2:
        # This value is invariant in the measured two-instance seed template.
        pack_into("<d", result, 521, .016)
    pack_into("<2I", result, 585, *layout.projected_view_clock)
    pack_into("<4d", result, 608, x, y, -half_depth * scale, scale)
    actual, padded = front_rectangles(layout.view_xy_m, outer * scale)
    pack_into("<10d", result, 709, *padded, *actual, x, y)
    pack_into("<2d", result, 797, *drawing.view_scale_ratio(scale))
    fit = sqrt(2*outer*outer + half_depth*half_depth)
    pack_into("<8d", result, 971, half_depth, outer, outer, depth, -outer, -outer, 0., fit)
    pack_into("<4d", result, 1291, *actual)
    pack_into("<2d", result, 1509, 1., 2.)
    pack_into("<2d", result, 1563, *layout.display_settings[:2])
    pack_into("<d", result, 1587, layout.display_settings[2])
    return bytes(result)


def emit_projection_suffix(front, layout=PlaneLayout()):
    """Emit the support owner list and terminal through the relation manager seam."""
    layout.validate()
    base = ((2, 2, 0), (1, 5, 7), (6, 6, 4), (5, 7, 11), (10, 8, 8))
    if layout.inline_count_layout:
        base += INLINE_SUPPORT_ROWS[layout.stored_bores]
    else:
        base += ((9, 9, 11), (6, 10, 15), (14, 11, 12))
        if layout.stored_bores >= 4:
            base += ((13, 12, 19), (18, 13, 16), (17, 14, 7))
        if layout.stored_bores == 5:
            base += ((18, 15, 23), (22, 16, 20), (21, 17, 19))
    return b"".join(_support_reference(*row) for row in base) + _terminal_record(_neutral_plane(front), layout)
