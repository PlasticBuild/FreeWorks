"""Generate the stock circular boss and through cut preceding the outer fillet."""

from dataclasses import replace
from math import hypot, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack_into


HERE = Path(__file__).resolve().parent
FILLET = run_path(str(HERE / "encode-fillet.py"))
PREFIX = run_path(str(HERE.parent / "linear-pattern" / "encode-pattern-prefix.py"))
RF, CUT = FILLET["RF"], FILLET["CUT"]
DECL, WIDE, le = PREFIX["DECL"], PREFIX["WIDE"], PREFIX["le"]
shift = PREFIX["shifted_words"]
FILETIME_HIGH = 0x01dd7f10


def defaults(radius, depth):
    fields = bytearray(PREFIX["defaults"](radius, depth))
    pack_into("<IH", fields, 0, 110, 22)
    for field, revision in ((92, 130), (291, 131), (493, 132), (1349, 133), (1751, 134), (2379, 135),
                            (2615, 136), (2833, 137), (3466, 139), (5348, 140)):
        pack_into("<I", fields, field, revision)
    for high, low, locations in (
            (FILETIME_HIGH, 0x9ea83cd9, (177, 376, 578, 1434, 1836)),
            (FILETIME_HIGH, 0x9ea8652b, (2464, 2700, 2918, 3551, 3756, 4275, 4845)),
            (FILETIME_HIGH, 0x9ea88b8d, (5433,)),
            (0x01dd7f03, 0xe65d2171, (1633, 3128)),
            (0x01dd7f03, 0xe65cfa66, (2110, 2305))):
        for field in locations:
            pack_into("<2I", fields, field, high, low)
    for field, feature_time in ((767, FILLET["BOSS_TIME"]), (886, FILLET["BOSS_TIME"]),
                               (1005, FILLET["FILLET_TIME"]), (1124, FILLET["FILLET_TIME"]),
                               (1243, FILLET["FILLET_TIME"])):
        pack_into("<I", fields, field, feature_time)
    pack_into("<I", fields, 1239, FILLET["FILLET_ID"])
    shift(fields, 0, (771, 795, 890, 914, 1009, 1033, 1128, 1152, 2136, 2331, 2365, 4124, 4447, 4690, 5017), -2)
    shift(fields, 0, (2956, 5768, 5942), -1)
    shift(fields, 0, (6176,), -4)
    return bytes(fields)


def first_sketch(radius, depth):
    fields = bytearray(PREFIX["first_sketch"](radius, depth))
    origin = 6192
    fields[6243 - origin] = 0xc0
    pack_into("<I", fields, 6276 - origin, 141)
    pack_into("<2I", fields, 6361 - origin, FILETIME_HIGH, 0x9ea8c5a3)
    pack_into("<I", fields, 6937 - origin, 140)
    shift(fields, origin, (6393, 6913, 7387, 7399, 7667, 7827), -2)
    shift(fields, origin, (7463, 7637, 7663), -1)
    shift(fields, origin, (7976,), -4)
    return bytes(fields)


def boss_chooser(owner_path, owner_title):
    face_head, face_tail = RF["face_head"], RF["face_tail"]
    document = (DECL("moExtObject_c") + DECL("moCStringHandle_c") + WIDE(owner_path)
                + le("H", 0x80e8) + WIDE(owner_title) + le("HBI", 2, 0, 0x6b0a7845)
                + WIDE("") * 3 + le("H16x", 0x0800) + WIDE("Default") + bytes(16))
    producer = FILLET["producer"](FILLET["BOSS_ID"], FILLET["BOSS_TIME"])
    first_cap = (DECL("moEndFaceSurfIdRep_c") + le("H", 0) + DECL("moFR_c") + document
                 + le("4I", FILLET["BOSS_ID"], FILLET["BOSS_TIME"], 0, 0))
    first_wall = DECL("moFromSktEntSurfIdRep_c") + le("H", 0) + producer + le("I", 1)
    second_cap, second_wall = FILLET["boss_hops"]()
    first = DECL("moFaceRef_c") + face_head() + first_cap + first_wall + le("H", 0) + face_tail()
    second = le("H", 0x80e0) + face_head() + second_cap + second_wall + le("H", 0) + face_tail()
    return DECL("moPerBodyChooserData_c") + le("H", 2) + first + second + le("2H", 0, 1)


def boss(radius, depth, owner_path, owner_title):
    binding = replace(CUT["BINDING"], sketch_object=192, atom_object=58)
    stamp = replace(CUT["BOSS_STAMP"], revision=142, filetime_high=FILETIME_HIGH, filetime_low=0x9ea9009e)
    head = bytearray(RF["boss_head"](binding, stamp))
    head[58] = 0xc0
    chooser = boss_chooser(owner_path, owner_title)
    original = PREFIX["boss"](radius, depth, owner_path, owner_title)
    ending = bytearray(original[len(head) + len(chooser):])
    origin = 8951
    shift(ending, origin, (9029, 9037, 9047, 9051, 9091, 9093, 9117, 9157, 9159, 9187, 9243, 9259), -2)
    pack_into("<I", ending, 9261 - origin, 23)
    ending[10716 - origin] = 0x82
    pack_into("<I", ending, 11139 - origin, 0x736e6f63)
    pack_into("<I", ending, 11346 - origin, 0x0629a560)
    return bytes(head) + chooser + ending


def prior_cut(radius, depth, hole_x, hole_y, hole_radius):
    fields = bytearray(PREFIX["previous_cut"](radius, depth, hole_x, hole_y, hole_radius))
    origin = 11366
    fields[11395 - origin] = 0xc0
    fields[12569 - origin] = 0xc0
    pack_into("<d", fields, 11449 - origin, 0.016)
    for position, value in ((11428, 143), (12604, 144), (13043, 0x0652), (13214, 0x05aa),
                            (13620, 26), (13812, 0x252ed3d0)):
        pack_into("<I", fields, position - origin, value)
    pack_into("<2I", fields, 11513 - origin, FILETIME_HIGH, 0x9ea927c2)
    pack_into("<2I", fields, 12689 - origin, FILETIME_HIGH, 0x9ea94f71)
    for position in (12913, 12933, 12959, 13136, 13162, 13248, 13268, 13294):
        pack_into("<I", fields, position - origin, FILLET["BOSS_TIME"])
    pack_into("<I", fields, 13108 - origin, FILLET["FILLET_TIME"])
    shift(fields, origin, (12029, 12203, 12209), -1)
    shift(fields, origin, (11366, 11545, 11789, 12207, 12213, 12263, 12354, 12503, 12590, 12731,
                            12861, 12901, 12905, 12907, 12921, 12925, 12927, 12947, 12951, 12953,
                            13021, 13025, 13100, 13102, 13124, 13128, 13130, 13150, 13154, 13156,
                            13196, 13236, 13240, 13242, 13256, 13260, 13262, 13282, 13286, 13288,
                            13332, 13384, 13392, 13402, 13406, 13446, 13448, 13452, 13476, 13516,
                            13518, 13522, 13550, 13602, 13618, 13686, 13790), -2)
    return bytes(fields)


def feature_history(owner_path, owner_title, radius, depth, hole_x, hole_y, hole_radius, fillet_radius):
    """Serialize the circular boss, single hole, and top outer-edge fillet in metres."""
    values = (radius, depth, hole_x, hole_y, hole_radius, fillet_radius)
    if (not all(isfinite(value) for value in values) or min(radius, depth, hole_radius, fillet_radius) <= 0
            or not fillet_radius < depth or hypot(hole_x, hole_y) + hole_radius + fillet_radius >= radius):
        raise ValueError("The interior through-hole must clear the top fillet")
    return (defaults(radius, depth) + first_sketch(radius, depth) + boss(radius, depth, owner_path, owner_title)
            + prior_cut(radius, depth, hole_x, hole_y, hole_radius)
            + FILLET["fillet_records"](radius, depth, fillet_radius))
