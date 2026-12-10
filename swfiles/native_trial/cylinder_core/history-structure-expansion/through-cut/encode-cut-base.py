"""Generate the default objects and cylindrical boss that precede the through cut."""

from dataclasses import replace
from math import hypot, isfinite, sqrt
from pathlib import Path
from runpy import run_path
from struct import pack_into


HERE = Path(__file__).resolve().parent
FIRST = run_path(str(HERE / "encode-first-cut.py"))
DEFAULTS = run_path(str(HERE.parent / "resolved-defaults" / "encode-defaults.py"))
DISPLAY = run_path(str(HERE.parent / "resolved-displays" / "encode-displays.py"))
RF, P = FIRST["RF"], FIRST["P"]
DECL, WIDE, le = FIRST["DECL"], FIRST["WIDE"], FIRST["le"]
BOSS_ID = 32
BOSS_TIME = 1795849771
CUT_TIME = 1795849772
DOCUMENT_TIME = 1795849768
BINDING = RF["Binding"]("", "", boss_id=BOSS_ID)
SKETCH_STAMP = replace(RF["STABLE_SKETCH"], revision=166, filetime_high=0x01dd7f07,
                       filetime_low=1798017992, cached_value=0.0)
BOSS_STAMP = replace(RF["STABLE_BOSS"], revision=167, filetime_high=0x01dd7f07, filetime_low=1798033276)


def default_objects(radius, depth):
    options = DEFAULTS["Defaults"](visible_objects=23, boss_id=BOSS_ID, environment_object=71)
    records = bytearray(DEFAULTS["encode"](options))
    for position, revision in ((92, 155), (291, 156), (493, 157), (992, 158), (1394, 159), (2022, 160),
                               (2258, 161), (2476, 162), (3109, 164), (4991, 165)):
        pack_into("<I", records, position, revision)
    dates = (
        (0x6b2af4fa, (177, 376, 578, 1077, 1479, 2107, 2343, 2561)),
        (0x687bb603, (1276, 1753, 1948, 2771)),
        (0x6b2b1bcd, (3194, 3399, 3918, 4488)),
        (0x6b2b42d4, (5076,)),
    )
    for stamp, offsets in dates:
        for position in offsets:
            pack_into("<2I", records, position, 0x01dd7f07, stamp)
    pack_into("<H", records, 604, 4)
    for time_position in (767, 886):
        pack_into("<I", records, time_position, BOSS_TIME)
    for position, token in ((1779, 0x8091), (1974, 0x0092), (2008, 0x0094), (3767, 0x80a5),
                            (4090, 0x80a8), (4333, 0x80a5), (4660, 0x80a8), (5411, 0x8053), (5585, 0x8053)):
        pack_into("<H", records, position, token)

    radius_margin = radius + radius / 10
    half_depth = depth / 2
    depth_margin = half_depth + depth / 20
    top_low, top_high = half_depth - depth_margin, half_depth + depth_margin
    for position, values in (
            (3533, (-radius_margin, radius_margin, 0.0)), (3680, (radius_margin, -radius_margin) * 2),
            (4052, (-radius_margin, 0.0, top_low)), (4246, (radius_margin, -radius_margin, depth_margin, -depth_margin)),
            (4309, (half_depth,)), (4622, (0.0, radius_margin, top_high)),
            (4816, (depth_margin, -depth_margin, radius_margin, -radius_margin)), (4879, (half_depth,)),
            (5012, (depth,))):
        pack_into(f"<{len(values)}d", records, position, *values)
    pack_into("<I", records, 5819, 105)
    added = b"".join(DEFAULTS["history_item"](object_id, first=False)[:-4] + le("I", CUT_TIME)
                     for object_id in (33, 40))
    return bytes(records[:890] + added + records[890:])


def base_region():
    # These are the earlier declarations of the classes reused by the cut sketch.
    encoded = FIRST["sketch_region"]()
    return (DECL("moSketchRegion_c") + encoded[3:57]
            + DECL("moSketchChain_c") + encoded[59:])


def base_sketch(radius, depth):
    feature = bytearray(RF["user_sketch_head"](BINDING, SKETCH_STAMP))
    pack_into("<H", feature, len(feature) - 16, 0x80b3)
    corner = P["build_pieces"](radius * 1000, depth * 1000)["center and rim points"][2]
    projection = bytearray(RF["projected_origin"](replace(BINDING, origin_projection_id=165)))
    pack_into("<H", projection, 195, 0x80b5)
    arc = FIRST["circle_records"](0.0, 0.0, radius)[-112:]
    relation = bytearray(RF["center_coincidence"]())
    for offset in (52, 64):
        pack_into("<H", relation, offset, 0x80b5)
    pack_into("<2H", relation, 128, 0x8053, 0)
    settings = bytearray(FIRST["sketch_settings"]()[50:]) + b"\0"
    pack_into("<I", settings, 20, 4)
    support = le("H", 0x80b9) + RF["front_plane"](replace(BINDING, plane_reference_id=106))
    return bytes(feature + corner + projection + arc + bytes(24) + relation + settings + base_region() + support)


def boss_chooser(owner_path, owner_title):
    face_head, face_tail = RF["face_head"], RF["face_tail"]
    owner = (DECL("moExtObject_c") + DECL("moCStringHandle_c") + WIDE(owner_path)
             + le("H", 0x80e5) + WIDE(owner_title) + le("HBI", 2, 0, DOCUMENT_TIME)
             + WIDE("") * 3 + bytes(18) + WIDE("Default") + bytes(16))
    producer = le("2H2I", 0x80e1, 0x00e4, BOSS_ID, BOSS_TIME)
    first_cap = (DECL("moEndFaceSurfIdRep_c") + le("H", 0) + DECL("moFR_c") + owner
                 + le("4I", BOSS_ID, BOSS_TIME, 0, 0))
    first_wall = DECL("moFromSktEntSurfIdRep_c") + le("H", 0) + producer + le("I", 1)
    second_cap = le("2H", 0x80df, 0) + producer + le("2I", 1, 0)
    second_wall = le("2H", 0x80e8, 0) + producer + le("I", 1)
    first = DECL("moFaceRef_c") + face_head() + first_cap + first_wall + le("H", 0) + face_tail()
    second = le("H", 0x80dd) + face_head() + second_cap + second_wall + le("H", 0) + face_tail()
    return DECL("moPerBodyChooserData_c") + le("H", 2) + first + second + le("2H", 0, 1)


def boss_boxes(radius, depth):
    half_depth = depth / 2
    diameter = 2 * sqrt(2 * radius * radius + half_depth * half_depth)
    coordinates = le("I4d2I", 1, 0.0, 0.0, half_depth, diameter, 0, 0)
    first = (DECL("moBBoxCenterData_c") + coordinates
             + le("2I3HIHI3H", 1, 0, 0, 217, 1, 1, 217, 1, 1, 1, 0x80db))
    faces = le("H", 2) + b"".join(
        le("H", 0x80dd) + RF["face_head"]() + le("3H", cap, wall, 0) + RF["face_tail"]()
        for cap, wall in ((0x00e0, 0x00e9), (0x00ec, 0x00ee))
    )
    second = le("3H", 0, 1, 0x80f0) + coordinates + le("2I3H3I", 1, 0, 0, 217, 0, 0, 0, 1)
    mark = le("HI", 0x8067, 19) + bytes(62)
    return first + faces + second + mark


def boss_depth_display(radius, depth):
    placement = bytearray(DISPLAY["boss_placement"](radius, depth))
    for offset, value in ((286, 0.2 * radius), (366, -depth), (390, -depth)):
        pack_into("<d", placement, offset, value)
    return (DISPLAY["dimension_style"]("moDisplayDistanceDim_c", 200, (0.0, 0.0, 0.0), 18)
            + DISPLAY["boss_handle"]() + DECL("moLengthParameter_c") + P["parameter"](depth, 27)
            + placement + DECL("moFavoriteHandle_c") + DISPLAY["boss_favorite"]()[2:])


def boss(radius, depth, owner_path, owner_title):
    binding = replace(BINDING, sketch_object=189, atom_object=59)
    blind = DECL("moEndSpec_c") + le("HIIIHII", 0, 1, 0, 0, 0, 0, 0)
    start = (DECL("moFromEndSpec_c") + le("5I", 0, 0xb660cff2, 0, 0x42f4d989, 0x05a33420)
             + le("Idi", 0, 0.0, -1))
    return (RF["boss_head"](binding, BOSS_STAMP) + boss_chooser(owner_path, owner_title)
            + boss_boxes(radius, depth) + blind + boss_depth_display(radius, depth) + start)


def feature_history(owner_path, owner_title, outer_radius_m, depth_m, center_x_m, center_y_m, hole_radius_m):
    """Serialize the version-17000 cylindrical blind boss and off-axis through-all cut."""
    r, depth, x, y, hole_r = outer_radius_m, depth_m, center_x_m, center_y_m, hole_radius_m
    if (not all(isfinite(value) for value in (r, depth, x, y, hole_r))
            or min(r, depth, hole_r) <= 0 or hypot(x, y) + hole_r >= r):
        raise ValueError("Expected finite positive cylinders with the entire hole inside the boss")
    prefix = default_objects(r, depth) + base_sketch(r, depth) + boss(r, depth, owner_path, owner_title)
    suffix = FIRST["encode"](x, y, hole_r, outer_radius=r, depth=depth)
    return prefix + b"".join(part[2] for part in suffix.values())
