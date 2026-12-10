# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate the measured patterned bore's RD1 producers and leader payload."""

from math import hypot, isfinite
from struct import pack, pack_into


from .. import native_patterned_drawing as drawing
from ..native_drawing_copy_refs import _path, _write_wide
from ..native_patterned_cut_radius_author import wide


PATTERN = "moLPatternSurfIdRep_c"
CUT = "moFromSktEnt3IntSurfIdRep_c"
CAP = "moEndFaceSurfIdRep_c"
MIRROR = "moMirPatternSurfIdRep_c"
FAVORITE = "moFavoriteHandle_c"
SURFACE_ALIAS = 0x80A8
INLINE_CAP_ALIAS = 0x80AE


def _feature_reference(data, owner, document_stamp):
    if owner is None:
        model_owner = pack("<H", 47)
    else:
        path = _path(str(owner), ".sldprt", permit_leaf=True)
        drawing.require(path.name.casefold() == data.model_leaf.casefold(), "The repeated model owner differs")
        model_owner = pack("<H", 0x802E) + _write_wide(str(path))
    if document_stamp is None:
        # The linked authored writer's document epoch precedes the pattern by five.
        document_stamp = data.pattern_stamp - 5
    return (drawing.declaration("moFR_c")
            + pack("<H", 0x802C) + model_owner + pack("<HHBI", 48, 2, 0, document_stamp)
            + wide("") * 3 + pack("<BI", 0, 8) + bytes(13)
            + wide("Default") + bytes(16))


def pattern_reference(data, *, owner=None, document_stamp=None):
    """Emit the pattern producer and its inline or counted model owner."""
    return (drawing.declaration(PATTERN) + pack("<H", 0) + _feature_reference(data, owner, document_stamp)
            + pack("<2I", 47, data.pattern_stamp))


def seed_reference(data, occurrence):
    """Emit the sketch-through-cut side producer and its selected pattern copy."""
    drawing.require(type(occurrence) is int and 1 <= occurrence <= 3,
                    "Expected a measured copy of the linear pattern")
    return drawing.declaration(CUT) + pack("<3H3Ii3I", 0, SURFACE_ALIAS, 0xAA, 40,
                                          data.cut_stamp, 1, -1, 0, occurrence, 0)


def leader_operands(data, retained=None):
    """Calculate a fresh leader or qualify the native values kept during a resize."""
    direction = tuple((label-view)/1000/data.view_scale - coordinate for label, view, coordinate in
                      zip(data.label_xy_mm, data.view_xy_mm, data.center_m[:2], strict=True))
    distance = hypot(*direction)
    drawing.require(all(isfinite(value) for value in (*direction, data.radius_m)) and
                    0 < data.radius_m < distance and all(value > 0 for value in direction),
                    "The native RD1 label must be outside its bore in the upper-right leader quadrant")
    unit = tuple(value/distance for value in direction)
    expected = (*unit, 0., distance/data.radius_m, distance-data.radius_m)
    if retained is None:
        return expected
    drawing.require(len(retained) == 5 and drawing.close_points(retained[:3], expected[:3]) and
                    isfinite(retained[3]) and retained[3] > 1 and drawing.near(retained[4], expected[4]),
                    "The retained native leader differs from the current diameter geometry")
    return tuple(retained)


def cap_reference(data, *, projected_edge_id, repeated_owner=False, leader=None, side=1,
                  cap_alias=INLINE_CAP_ALIAS):
    """Write the upper cap, its two aliases, and the qualified selected-edge payload."""
    drawing.require(type(side) is int and side == 1, "Only the measured upper boss cap is qualified")
    drawing.require(type(projected_edge_id) is int and 0 < projected_edge_id < 0xFFFFFFFF,
                    "Expected a native projected edge identity")
    drawing.require(data.center_m[2] > 0, "Expected an upper circular rim")
    result = bytearray(546)
    cap = pack("<3H4I", 0, SURFACE_ALIAS, 0xAA, 32, data.cap_stamp, side, 0)
    alias = pack("<H", cap_alias + int(repeated_owner))
    producer = drawing.declaration(CAP) + cap + (alias + cap) * 2
    result[:len(producer)] = producer
    pack_into("<I", result, 104, 17000)
    pack_into("<IIHI", result, 186, projected_edge_id, 2, 1, 1)
    result[200:236] = wide("<MOD-DIAM>") + wide("") * 3

    state = leader_operands(data, leader)
    pack_into("<5d", result, 236, *state)
    pack_into("<2d", result, 276, 2 * data.radius_m, -1.)
    for at in (292, 340):
        pack_into("<3d", result, at, *data.center_m[:2], 0.)
    pack_into("<4H3d", result, 422, 19, 2, 3, 2, *state[:3])
    pack_into("<4H", result, 482, 2, 2, 0x427, 0x8000)
    result[498:502] = wide("")
    pack_into("<I", result, 506, 0xFFFFFFFF)
    pack_into("<4Id", result, 518, 8, 16, 1, 1, 2 * data.radius_m)
    result[542:546] = wide("")
    return bytes(result)


def producer_records(data, *, projected_edge_id, owner=None, occurrence=1, side=1, leader=None, document_stamp=None):
    """Emit the bore producers and common upper-rim geometry before Favorite."""
    if occurrence > 0:
        return (pattern_reference(data, owner=owner, document_stamp=document_stamp)
                + seed_reference(data, occurrence)
                + cap_reference(data, projected_edge_id=projected_edge_id, repeated_owner=owner is not None,
                                leader=leader, side=side))
    feature = _feature_reference(data, owner, document_stamp)
    if occurrence == 0:
        return (drawing.declaration(CUT) + pack("<H", 0) + feature + pack("<3IiI", 40, data.cut_stamp, 1, -1, 0)
                + cap_reference(data, projected_edge_id=projected_edge_id, repeated_owner=owner is not None,
                                leader=leader, side=side, cap_alias=0x80AB))
    drawing.require(occurrence == -1 and type(data.mirror_stamp) is int and data.mirror_stamp > 0,
                    "Expected the mirrored bore's native producer epoch")
    mirror = pack("<3H2I", 0, SURFACE_ALIAS, 0xAA, 48, data.mirror_stamp)
    cut = pack("<3H3IiI", 0, SURFACE_ALIAS, 0xAA, 40, data.cut_stamp, 1, -1, 0)
    owned = int(owner is not None)
    alternate_faces = pack("<H", 0x80AB + owned) + mirror + pack("<H", 0x80AE + owned) + cut
    rim = cap_reference(data, projected_edge_id=projected_edge_id, leader=leader, side=side)
    return (drawing.declaration(CAP) + pack("<H", 0) + feature + pack("<4I", 32, data.cap_stamp, side, 0)
            + drawing.declaration(MIRROR) + mirror + drawing.declaration(CUT) + cut
            + alternate_faces * 2 + rim[96:])
