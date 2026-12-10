# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the typed projected circles and linked hole list of the patterned view."""

from math import isfinite
from pathlib import PureWindowsPath
from struct import pack, pack_into


from .. import native_patterned_drawing as drawing
from ..native_patterned_cut_radius_author import wide


CIRCLE = "<HH4d4IId36x"
HOLE_DECLARATION = drawing.declaration("moHoleWizardInfo_c")
ARRAY_DECLARATION = drawing.declaration("suObArray")


def projected_circle(*, class_alias, owner, center, radius, first, flags, pattern_copy):
    """Emit a circular curve in the native Front-view projected edge roster."""
    drawing.require(class_alias in (0x80d8, 0x80d9) and 1 <= first < 16 and owner > 0
                    and 0 <= flags < 0x10000 and 0 <= pattern_copy <= 3,
                    "Projected circle has an unsupported archive role")
    drawing.require(all(map(isfinite, (*center, radius))) and center[2] > 0 and radius > 0,
                    "Projected circle requires a finite center, depth and positive radius")
    return pack(CIRCLE, class_alias, owner, *center, radius, first, first + 1, flags,
                0xffffffff, pattern_copy, .0025)


def hole_record(owner, diameter, object_index, next_object):
    """Emit one through-bore dimension and its native component owner."""
    result = bytearray(286)
    for at in (40, 44, 48, 88, 92, 104, 108, 232):
        result[at:at + 4] = wide()
    pack_into("<2Id", result, 148, 3, 0, diameter)
    pack_into("<H", result, 166, 1)
    pack_into("<dI", result, 170, -1., 0)
    pack_into("<I", result, 180, 2)
    pack_into("<2I", result, 252, 2, 1)
    pack_into("<H", result, 268, object_index)
    return bytes(result) + wide(owner) + pack("<I", next_object)


def hole_array(model_leaf, radius, instances, *, object_index, array_owner_index, hole_class_alias):
    """Emit the owned through-bore list for the seed, copies and mirrored bore."""
    drawing.require(type(instances) is int and 2 <= instances <= 4 and isfinite(radius) and radius > 0
                    and 0x8100 <= hole_class_alias < 0x8200 and object_index > 0 and array_owner_index > 0,
                    "The drawing hole list needs a measured pattern and owned class")
    owner = PureWindowsPath(model_leaf).stem + "$$0"
    count = instances + 1
    head = ARRAY_DECLARATION + pack("<HI", 0, 1) + wide(owner) + pack("<2I", count, array_owner_index)
    more = pack("<H", hole_class_alias)
    records = (hole_record(owner, radius * 2, object_index, array_owner_index + 2 * (index + 1) if index < count - 1 else 1)
               for index in range(count))
    return head + HOLE_DECLARATION + more.join(records)


def reference_model(model_leaf, owner_state, *, two_views=False):
    """Emit the view-model owner with the same state as the RD1 component reference."""
    result = bytearray(381)
    tag = drawing.declaration("moReferenceModel_c")
    result[:len(tag)] = tag
    for at, form, value in (
        (26, "I", 1), (33, "B", 0x40), (34, "I", 0xffffffff), (66, "I", 101),
        (81, "f", 58.), (95, "I", 2024282), (132, "H", 0xffff), (136, "B", 3),
        (137, "Q", 0xffffffffffffffff), (145, "f", -1.), (163, "I", 5),
        (173, "I", 0xffffffff), (185, "H", 2), (187, "I", 350108),
        (191, "I", 1), (195, "I", 1), (221, "d", 1.), (231, "H", 57 if two_views else 45), (233, "I", 3),
        (269, "I", 102), (283, "I", 0xffffffff), (289, "I", 0xffffffff),
        (353, "I", 101), (361, "I", 101), (377, "I", 0xffffffff),
    ):
        pack_into("<" + form, result, at, value)
    for at in (42, 333, 337):
        result[at:at + 4] = wide()
    result[241:259] = wide("Default")
    for at, value in zip((237, 319, 357), owner_state, strict=True):
        pack_into("<I", result, at, value)
    result[101:131] = wide(PureWindowsPath(model_leaf).stem)
    return bytes(result)


def extremum_point(point, direction, point_id, *, terminal_count=0):
    """Emit a drawing plane's horizontal or vertical point-support record."""
    drawing.require(all(map(isfinite, point)) and direction in (1, 2)
                    and ((point_id > 0 and terminal_count == 0) or
                         (point_id == 0 and 3 <= terminal_count <= 5)), "Unexpected projection point role")
    width = 4 if terminal_count else 0
    result = bytearray(142 + width)
    pack_into("<2d2H", result, 0, *point, 6, direction)
    pack_into("<i", result, 26, -2)
    if terminal_count:
        pack_into("<I", result, 66, 3 * terminal_count)
        pack_into("<I", result, 76, 1)
    else:
        pack_into("<I", result, 72, point_id)
    pack_into("<IBQf", result, 76 + width, 0x001fffff, 3, 0xffffffffffffffff, -1.)
    pack_into("<3H2xf2xI", result, 99 + width, 5, 1, 1, -1., 4)
    pack_into("<d", result, 124 + width, 1.)
    pack_into("<H", result, 140 + width, 3 if terminal_count else 30)
    return bytes(result)


def extrema(center, radius):
    """Calculate model-side extrema including the native 2.5 mm pick allowance."""
    x, y = center
    span = radius + .0025
    return (x, y + span), (x, y - span), (x - span, y), (x + span, y)
