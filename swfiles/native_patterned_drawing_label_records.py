# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the measured sheet position and leader of patterned-bore RD1."""

from math import hypot, isfinite
from struct import pack_into, unpack_from

from . import native_patterned_drawing as drawing


def leader(point, center, radius, view_scale=1.):
    x, y = point
    dx, dy = (x - center[0]) / view_scale, (y - center[1]) / view_scale
    distance = hypot(dx, dy)
    drawing.require(all(map(isfinite, point)) and 0 < dx and 0 < dy and x < .297 and y < .210 and distance > radius,
                    "Keep the diameter leader beyond its bore in the upper-right area of the sheet")
    return dx/distance, dy/distance, 0., distance/radius, distance-radius


def move(definition, data, position_mm, radius_m, *, view_xy_mm=None, view_scale=None,
         owner_aliases=(0x802C, 0x802E)):
    """Rewrite the owned leader operands and preserve its model-edge selection."""
    radial = drawing.unique(definition, drawing.declaration("moDisplayRadialDim_c"))
    attachment = drawing.edge_attachment(definition, data.model_leaf, owner_aliases=owner_aliases)
    slots = radial + 446, attachment.footer + 236, attachment.footer + 430
    original = unpack_from("<2d", definition, slots[0])
    target = tuple(value/1000 for value in position_mm)
    center = tuple(paper/1000 + data.view_scale * local for paper, local in
                   zip(data.view_xy_mm, data.center_m[:2], strict=True))
    expected = leader(original, center, data.radius_m, data.view_scale)
    ux, uy, side, ratio, gap = unpack_from("<5d", definition, slots[1])
    # A stock radius edit slides the label and preserves the original ratio.
    drawing.require(drawing.close_points((ux, uy, side, gap), (*expected[:3], expected[4]))
                    and isfinite(ratio) and ratio > 1
                    and drawing.close_points(unpack_from("<3d", definition, slots[2]), expected[:3]),
                    "The original dimension leader disagrees with its linked circle")
    if (view_xy_mm is None and view_scale is None and drawing.close_points(original, target)
            and drawing.near(radius_m, data.radius_m)):
        return definition
    scale = data.view_scale if view_scale is None else view_scale
    origin = data.view_xy_mm if view_xy_mm is None else view_xy_mm
    center = tuple(paper/1000 + scale * local for paper, local in zip(origin, data.center_m[:2], strict=True))
    values = leader(target, center, radius_m, scale)
    updated = bytearray(definition)
    pack_into("<2d", updated, slots[0], *target)
    if scale != data.view_scale:
        pack_into("<d", updated, slots[0] + 16, -data.center_m[2] * scale / 2)
    pack_into("<5d", updated, slots[1], *values)
    pack_into("<3d", updated, slots[2], *values[:3])
    return bytes(updated)
