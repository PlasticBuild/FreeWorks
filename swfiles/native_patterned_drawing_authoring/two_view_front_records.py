# SPDX-License-Identifier: LGPL-2.1-or-later
"""Allocate Front records for the measured three-instance, two-view drawing."""

from struct import pack, pack_into, unpack_from

from .. import native_patterned_drawing as drawing


def _word(payload, at, before, after):
    drawing.require(unpack_from("<H", payload, at)[0] == before,
                    f"The generated Front allocation differs at byte {at}")
    pack_into("<H", payload, at, after)


def _references(payload, groups):
    for before, after, positions in groups:
        for at in positions:
            _word(payload, at, before, after)


def allocate_diameter(record):
    """Allocate the counted model owner and RD1's persistent Front references."""
    result = bytearray(record)
    positions = {name: drawing.unique(result, drawing.declaration(name)) for name in
                 ("moExtFeature_c", "moReferenceInternal_c", "moRefDim1E_c", "moCompEdge_c",
                  "moFR_c", "moFromSktEnt3IntSurfIdRep_c", "moEndFaceSurfIdRep_c")}
    external = positions["moExtFeature_c"]
    component = positions["moReferenceInternal_c"]
    _, component_end = drawing._wide(result, component + 29)
    length_change = component_end - (component + 63)
    dimension = positions["moRefDim1E_c"]
    edge = positions["moCompEdge_c"]
    producer = positions["moFR_c"] + len(drawing.declaration("moFR_c"))
    _, owner_end = drawing._wide(result, producer + 4)
    cut = positions["moFromSktEnt3IntSurfIdRep_c"] + len(drawing.declaration("moFromSktEnt3IntSurfIdRep_c"))
    cap = positions["moEndFaceSurfIdRep_c"] + len(drawing.declaration("moEndFaceSurfIdRep_c"))
    _references(result, (
        (138, 150, (28,)), (50, 62, (external + 20,)), (51, 63, (external + 22,)),
        (0x802C, 0x8038, (producer,)), (0x802E, 0x803A, (external + 57, producer + 2)),
        (0x8035, 0x8041, (component + 27, dimension + 47)),
        (45, 57, (component + 322 + length_change,)), (151, 163, (component + 418 + length_change,)),
        (0x8090, 0x809C, (edge + 18,)), (147, 159, (edge + 22,)),
        (48, 60, (owner_end,)),
        (0x80A8, 0x80B4, (cut + 2, cap + 2, cap + 26, cap + 50)),
        (0x00AA, 0x00B6, (cut + 4, cap + 4, cap + 28, cap + 52)),
        (0x80AF, 0x80BB, (cap + 22, cap + 46)),
    ))
    return bytes(result)


def allocate_center_marks(record):
    """Assign the two-view class references in the fixed N3 center-mark sequence."""
    result = bytearray(record)
    surface = (807, 850, 870, 890, 2342, 2358, 2394, 2418, 2442, 4116, 4167, 4183, 4211, 4227, 4255, 4271)
    _references(result, (
        (138, 150, (33, 287, 470, 1938, 2078, 3712, 3852)),
        (136, 148, (35, 289, 551, 1389, 1940, 2136, 2922, 3714, 3910, 4755)),
        (147, 159, (62, 649, 2211, 3985)),
        (0x8090, 0x809C, (58, 645, 2207, 3981)),
        (0x8035, 0x8041, (420, 2028, 3802, 5308)),
        (0x80A1, 0x80AD, (643, 2205, 3979)), (0x80A4, 0x80B0, (736, 2298, 4072)),
        (0x80A8, 0x80B4, surface), (0x00AA, 0x00B6, tuple(at + 2 for at in surface)),
        (0x80CF, 0x80DC, (866, 886)), (0x80B5, 0x80C2, (1892, 3666, 5234)),
        (0x80BE, 0x80CB, (1934, 3708)), (0x80C0, 0x80CD, (1942, 3716)),
        (0x80C2, 0x80CF, (2026, 3800)), (0x80C5, 0x80D2, (2082, 3856)),
        (0x80C7, 0x80D4, (2203, 3977)), (0x80A6, 0x80B2, (2338,)),
        (0x80AB, 0x80B8, (2354, 4179, 4223, 4267)),
        (0x80AE, 0x80BB, (2390, 2414, 2438, 4112)), (0x80D6, 0x80E3, (2872, 4705)),
        (0x80D8, 0x80E5, (3295, 3395, 3495, 5128)), (0x80F2, 0x80FF, (3644,)),
        (0x8101, 0x810E, (4207, 4251)), (0x8075, 0x8081, (5306,)),
        (223, 236, (3297, 3397, 3497)),
        (250, 263, (5130,)),
    ))
    # These small curve and record identifiers accompany the wider class references.
    for at, previous, updated in (
        (1788, 0xC6, 0xD3), (5333, 0x40, 0xC0),
    ):
        drawing.require(result[at] == previous, f"The generated Front center-mark record differs at byte {at}")
        result[at] = updated
    return bytes(result)


def append_top_to_plane(record, top):
    """Assign Front plane IDs and insert the independent Top before the sheet trailer."""
    result = bytearray(record)
    _references(result, (
        (0x807A, 0x8086, (206, 1313)), (0x8035, 0x8041, (208, 869, 1315)),
        (0x807D, 0x8089, (385, 1492)), (0x8081, 0x808D, (702, 5753)),
        (0x805C, 0x8068, (704, 5755)), (0x8075, 0x8081, (867,)),
        (0x8078, 0x8084, (1166,)), (0x0111, 0x011E, (797,)), (0x011C, 0x0129, (5848,)),
        (0x0115, 0x0122, (6305,)), (0x011F, 0x012C, (6309,)),
    ))
    for at, previous, updated in ((6311, 0x9A, 0xA6), (6335, 138, 150),
                                  (6974, 0x7B, 0x87), (7026, 0x85, 0x91)):
        drawing.require(result[at] == previous, "The generated two-view plane allocation differs")
        result[at] = updated
    orientation = "*Front".encode("utf-16-le")
    end = drawing.unique(result, orientation) + len(orientation)
    return bytes(result[:end]) + bytes(9) + pack("<I", 1) + top + bytes(result[end:])
