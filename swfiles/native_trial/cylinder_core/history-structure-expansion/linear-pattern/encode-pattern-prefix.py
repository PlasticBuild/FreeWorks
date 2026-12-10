"""Generate the preceding cut history in the linear pattern's object map."""

from dataclasses import replace
from math import hypot, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack_into


HERE = Path(__file__).resolve().parent
PATTERN = run_path(str(HERE / "encode-pattern.py"))
CUT, RF = PATTERN["CUT"], PATTERN["RF"]
FIRST = CUT["FIRST"]
DECL, WIDE, le = CUT["DECL"], CUT["WIDE"], CUT["le"]


def shifted_words(data, stock_start, positions, increment):
    for position in positions:
        offset = position - stock_start
        old = int.from_bytes(data[offset:offset + 2], "little")
        pack_into("<H", data, offset, old + increment)


def defaults(radius, depth):
    result = bytearray(CUT["default_objects"](radius, depth))
    pack_into("<IH", result, 0, 112, 22)
    pack_into("<H", result, 604, 5)
    for position, revision in ((92, 190), (291, 191), (493, 192), (1230, 193), (1632, 194), (2260, 195),
                               (2496, 196), (2714, 197), (3347, 199), (5229, 200)):
        pack_into("<I", result, position, revision)
    for position in (181, 380, 582, 1319, 1721, 2349, 2585, 2803, 3436, 3641, 4160, 4730):
        pack_into("<I", result, position, 0x6b7f1ce4)
    pack_into("<I", result, 5318, 0x6b7f57c7)
    shifted_words(result, 0, (771, 795, 890, 914, 1009, 1033), 2)
    shifted_words(result, 0, (2017, 2212, 2246, 4005, 4328, 4571, 4898), 5)
    shifted_words(result, 0, (2837, 5649, 5823), 1)
    shifted_words(result, 0, (6057,), 2)
    pack_into("<d", result, 5250, 0.0)
    entry = bytearray(CUT["DEFAULTS"]["history_item"](PATTERN["PATTERN_ID"], first=False))
    shifted_words(entry, 0, (0, 24), 2)
    pack_into("<I", entry, len(entry) - 4, CUT["CUT_TIME"] + 1)
    return bytes(result[:1128] + entry + result[1128:])


def first_sketch(radius, depth):
    result = bytearray(CUT["base_sketch"](radius, depth))
    for position, value in ((6157, 201), (6246, 0x6b7f7f30), (6818, 200)):
        pack_into("<I", result, position - 6073, value)
    shifted_words(result, 6073, (6274, 6794, 7268, 7280, 7548, 7708), 5)
    shifted_words(result, 6073, (7344, 7518, 7544), 1)
    shifted_words(result, 6073, (7857,), 2)
    return bytes(result)


def boss_chooser(owner_path, owner_title, *, map_offset=0):
    face_head, face_tail = RF["face_head"], RF["face_tail"]
    owner = (DECL("moExtObject_c") + DECL("moCStringHandle_c") + WIDE(owner_path)
             + le("H", 0x80ea + map_offset) + WIDE(owner_title) + le("HBI", 2, 0, CUT["DOCUMENT_TIME"])
             + WIDE("") * 3 + bytes(18) + WIDE("Default") + bytes(16))
    producer = le("2H2I", 0x80e6 + map_offset, 0x00e9 + map_offset, CUT["BOSS_ID"], CUT["BOSS_TIME"])
    first_cap = (DECL("moEndFaceSurfIdRep_c") + le("H", 0) + DECL("moFR_c") + owner
                 + le("4I", CUT["BOSS_ID"], CUT["BOSS_TIME"], 0, 0))
    first_wall = DECL("moFromSktEntSurfIdRep_c") + le("H", 0) + producer + le("I", 1)
    second_cap = le("2H", 0x80e4 + map_offset, 0) + producer + le("2I", 1, 0)
    second_wall = le("2H", 0x80ed + map_offset, 0) + producer + le("I", 1)
    first = DECL("moFaceRef_c") + face_head() + first_cap + first_wall + le("H", 0) + face_tail()
    second = le("H", 0x80e2 + map_offset) + face_head() + second_cap + second_wall + le("H", 0) + face_tail()
    return DECL("moPerBodyChooserData_c") + le("H", 2) + first + second + le("2H", 0, 1)


def boss(radius, depth, owner_path, owner_title):
    binding = replace(CUT["BINDING"], sketch_object=194, atom_object=60)
    stamp = replace(CUT["BOSS_STAMP"], revision=202, filetime_low=0x6b7fcf7d)
    boxes = bytearray(CUT["boss_boxes"](radius, depth))
    shifted_words(boxes, 8766, (8844, 8852, 8862, 8866, 8906, 8908, 8932, 8972, 8974, 9002, 9058), 5)
    shifted_words(boxes, 8766, (9074,), 2)
    pack_into("<I", boxes, 9076 - 8766, 33)
    blind = DECL("moEndSpec_c") + le("HIIIHII", 0, 1, 0, 0, 0, 0, 0)
    start = (DECL("moFromEndSpec_c") + le("5I", 0, 0xb660cff2, 0, 0x42f4d989, 0x05a33420)
             + le("Idi", 0, 0.0, -1))
    return (RF["boss_head"](binding, stamp) + boss_chooser(owner_path, owner_title) + boxes
            + blind + CUT["boss_depth_display"](radius, depth) + start)


def previous_cut(radius, depth, hole_x, hole_y, hole_radius):
    sketch_stamp = replace(FIRST["SKETCH"], revision=203, filetime_low=0x6b801b74)
    cut_stamp = replace(FIRST["CUT"], revision=204, filetime_low=0x6b806b38)
    draft = FIRST["encode"](hole_x, hole_y, hole_radius, sketch_stamp=sketch_stamp, cut_stamp=cut_stamp,
                            mark_revision=36, face_ids=(0x0b0c, 0x0a64), outer_radius=radius,
                            depth=depth, plane_reference_id=106)
    sketch, operation, support, ending = [bytearray(segment[2]) for segment in draft.values()]
    shifted_words(sketch, 11181, (11181, 11360, 11604, 12022, 12028, 12078, 12169), 5)
    shifted_words(sketch, 11181, (11844, 12018, 12024), 1)
    shifted_words(operation, 12334, (12405,), 5)
    shifted_words(operation, 12334, (12538, 12546), 1)
    shifted_words(support, 12568, (
        12676, 12716, 12720, 12722, 12736, 12740, 12742, 12762, 12766, 12768, 12836, 12840,
        12915, 12917, 12939, 12943, 12945, 12965, 12969, 12971, 13011, 13051, 13055, 13057,
        13071, 13075, 13077, 13097, 13101, 13103, 13147, 13199, 13207, 13217, 13221, 13261,
        13263, 13267, 13291, 13331, 13333, 13337, 13365, 13417), 5)
    shifted_words(ending, 13433, (13433,), 2)
    shifted_words(ending, 13433, (13501, 13605), 5)
    return bytes(sketch + operation + support + ending[:-4])


def feature_history(owner_path, owner_title, radius, depth, hole_x, hole_y, hole_radius, pitch):
    """Serialize two through holes by patterning the second sketch's cut along +X."""
    dimensions = (radius, depth, hole_x, hole_y, hole_radius, pitch)
    if not all(isfinite(value) for value in dimensions) or min(radius, depth, hole_radius, pitch) <= 0:
        raise ValueError("Expected finite sketch coordinates and positive widths, height, and pitch")
    if max(hypot(x, hole_y) for x in (hole_x, hole_x + pitch)) + hole_radius >= radius or pitch <= 2 * hole_radius:
        raise ValueError("Pattern holes must be disjoint cylinders fully inside the boss")
    return (defaults(radius, depth) + first_sketch(radius, depth) + boss(radius, depth, owner_path, owner_title)
            + previous_cut(radius, depth, hole_x, hole_y, hole_radius) + PATTERN["pattern_records"](pitch, depth))
