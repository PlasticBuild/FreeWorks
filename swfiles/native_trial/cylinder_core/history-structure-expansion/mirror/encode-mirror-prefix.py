"""Generate the cut and linear-pattern history which precedes the native mirror."""

from dataclasses import replace
from math import hypot, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack_into


HERE = Path(__file__).resolve().parent
PREFIX = run_path(str(HERE.parent / "linear-pattern" / "encode-pattern-prefix.py"))
MIRROR = run_path(str(HERE / "encode-mirror.py"))
PATTERN, CUT, RF = PREFIX["PATTERN"], PREFIX["CUT"], PREFIX["RF"]
shift = PREFIX["shifted_words"]


def defaults(radius, depth):
    result = bytearray(PREFIX["defaults"](radius, depth))
    pack_into("<IH", result, 0, 113, 23)
    pack_into("<H", result, 604, 6)
    for position, revision in ((92, 227), (291, 228), (493, 229), (1349, 230), (1751, 231), (2379, 232),
                               (2615, 233), (2833, 234), (3466, 236), (5348, 237)):
        pack_into("<I", result, position, revision)
    for position in (181, 380, 582, 1438, 1840, 2468, 2704, 2922, 3555, 3760, 4279, 4849):
        pack_into("<I", result, position, 0x6bccab7b)
    pack_into("<I", result, 5437, 0x6bccfa02)
    shift(result, 0, (771, 795, 890, 914, 1009, 1033, 1128, 1152, 2956, 5768, 5942), 1)
    shift(result, 0, (2136, 2331, 2365, 4124, 4447, 4690, 5017), 4)
    shift(result, 0, (6176,), 2)
    history = bytearray(CUT["DEFAULTS"]["history_item"](48, first=False))
    shift(history, 0, (0, 24), 3)
    pack_into("<I", history, len(history) - 4, CUT["CUT_TIME"] + 1)
    return bytes(result[:1247] + history + result[1247:])


def first_sketch(radius, depth):
    result = bytearray(PREFIX["first_sketch"](radius, depth))
    for position, value in ((6276, 238), (6365, 0x6bcd2120), (6937, 237)):
        pack_into("<I", result, position - 6192, value)
    shift(result, 6192, (6393, 6913, 7387, 7399, 7667, 7827), 4)
    shift(result, 6192, (7463, 7637, 7663), 1)
    shift(result, 6192, (7976,), 2)
    return bytes(result)


def boss(radius, depth, owner_path, owner_title):
    old = PREFIX["boss"](radius, depth, owner_path, owner_title)
    binding = replace(CUT["BINDING"], sketch_object=198, atom_object=61)
    stamp = replace(CUT["BOSS_STAMP"], revision=239, filetime_low=0x6bcd4810, cached_value=0.015)
    head = RF["boss_head"](binding, stamp)
    chooser = PREFIX["boss_chooser"](owner_path, owner_title, map_offset=4)
    ending = bytearray(old[len(head) + len(chooser):])
    shift(ending, 8885, (8963, 8971, 8981, 8985, 9025, 9027, 9051, 9091, 9093, 9121, 9177), 4)
    shift(ending, 8885, (9193,), 1)
    pack_into("<I", ending, 9195 - 8885, 51)
    return head + chooser + ending


def previous_cut(radius, depth, hole_x, hole_y, hole_radius):
    result = bytearray(PREFIX["previous_cut"](radius, depth, hole_x, hole_y, hole_radius))
    origin = 11300
    for position, value in ((11362, 240), (11451, 0x6bcd6f3e), (12538, 241), (12627, 0x6bcdbd4d),
                            (12977, 0x1034), (13148, 0x0f8c), (13554, 54)):
        pack_into("<I", result, position - origin, value)
    shift(result, origin, (11963, 12137, 12143, 12657, 12665, 13552), 1)
    shift(result, origin, (12437,), 2)
    shift(result, origin, (
        11300, 11479, 11723, 12141, 12147, 12197, 12288, 12524, 12795, 12835, 12839, 12841,
        12855, 12859, 12861, 12881, 12885, 12887, 12955, 12959, 13034, 13036, 13058, 13062,
        13064, 13084, 13088, 13090, 13130, 13170, 13174, 13176, 13190, 13194, 13196, 13216,
        13220, 13222, 13266, 13318, 13326, 13336, 13340, 13380, 13382, 13386, 13410, 13450,
        13452, 13456, 13484, 13536, 13620, 13724), 4)
    return bytes(result)


def previous_pattern(pitch, depth, *, instances=2):
    result = bytearray(PATTERN["pattern_records"](pitch, depth, instances=instances))
    origin = PATTERN["HEAD_START"]
    for position, value in ((13844, 242), (13933, 0x6bcdf81c), (14268, 56), (21111, 241)):
        pack_into("<I", result, position - origin, value)
    shift(result, origin, (13963, 13971, 14266, 14334, 14340, 14355, 14587), 1)
    shift(result, origin, (
        13993, 14080, 14120, 14124, 14126, 14140, 14144, 14146, 14166, 14170, 14172, 14338,
        15178, 15777, 16161, 16719, 16828, 16834, 17463, 17901, 18455, 18564, 18570, 19013,
        19397, 19951, 20060, 20066, 20541, 21002, 21263, 21817, 21926, 21932, 22407, 22845,
        23399, 23508, 23514, 23989), 4)
    # A following object replaces the final four bytes of the last-object zero tail.
    return bytes(result[:-4])


def before_mirror(owner_path, owner_title, radius, depth, hole_x, hole_y, hole_radius, pitch, *, instances=2):
    return (defaults(radius, depth) + first_sketch(radius, depth) + boss(radius, depth, owner_path, owner_title)
            + previous_cut(radius, depth, hole_x, hole_y, hole_radius)
            + previous_pattern(pitch, depth, instances=instances))


def feature_history(owner_path, owner_title, radius, depth, hole_x, hole_y, hole_radius, pitch, *, instances=2):
    """Serialize the cylindrical boss, cut, linear pattern, and Right Plane mirror."""
    dimensions = (radius, depth, hole_x, hole_y, hole_radius, pitch)
    if not all(isfinite(value) for value in dimensions) or min(radius, depth, hole_radius, pitch) <= 0:
        raise ValueError("Expected finite sketch coordinates and positive widths, height, and pitch")
    if not isinstance(instances, int) or not 2 <= instances < 2**31:
        raise ValueError("Expected at least two linear pattern instances")
    last = hole_x + (instances - 1) * pitch
    mirror_overlap = any(abs(2*hole_x + index*pitch) <= 2*hole_radius
                         for index in range(instances))
    if (max(hypot(hole_x, hole_y), hypot(last, hole_y)) + hole_radius >= radius
            or pitch <= 2*hole_radius or mirror_overlap):
        raise ValueError("Pattern and mirror holes must be disjoint cylinders fully inside the boss")
    prefix = before_mirror(owner_path, owner_title, *dimensions, instances=instances)
    return prefix + MIRROR["mirror_records"](radius, depth)
