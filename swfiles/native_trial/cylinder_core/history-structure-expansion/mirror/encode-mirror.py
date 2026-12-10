"""Serialize the measured version-17000 feature mirror with one Cut seed."""

from argparse import ArgumentParser
from dataclasses import replace
from math import isfinite
from pathlib import Path
from runpy import run_path


HERE = Path(__file__).resolve().parent
PATTERN = run_path(str(HERE.parent / "linear-pattern" / "encode-pattern.py"))
RF = PATTERN["RF"]
DISPLAY, DECL, le = PATTERN["DISPLAY"], PATTERN["DECL"], PATTERN["le"]
START = 24555
END = 25741
MIRROR_ID = 48
PATTERN_BODY = 103
MIRROR_BODY = 104
CUT_SEED = 0x011c
RIGHT_PLANE = 4
STAMP = replace(RF["STABLE_BOSS"], revision=243, filetime_high=0x01dd7f07, filetime_low=0x6bce46d9)


def body_header():
    result = le("4HI3H4IH", 1, 0, 1, 58, 1, 1, 59, 0, 1, MIRROR_BODY, 0, 0, 0)
    return bytes(6) + result + le("4xI12xIH", 1, 1, 1)


def body_support():
    version = RF["VERSION"]
    component = (le("3H3x2I28x", 0x802b, 2, 0, PATTERN_BODY, PATTERN_BODY)
                 + bytes([255]) * 16 + le("20xI", version))
    boss = le("2H2I", 0x80ea, 0x00ed, PATTERN["CUT"]["BOSS_ID"], PATTERN["CUT"]["BOSS_TIME"])
    wall = le("2H", 0x80f1, 0) + boss + le("I", 1)
    cap = le("2H", 0x80e8, 0) + boss
    caps = cap + le("2IH", 1, 0, 0) + cap + le("2IH", 0, 0, 0)
    signature = RF["FACE_NAMESPACE"]
    face = le("H5I2QH", 0x80e6, 1, 0, 5, 0, 0, signature, signature, 0)
    return le("H", 0x811e) + component + face + wall + caps + RF["face_tail"]()


def body_selection(mark_revision):
    old = le("8I", 3, PATTERN_BODY, PATTERN["PREVIOUS_BODY_ID"], 101,
             PATTERN["CUT"]["BOSS_ID"], MIRROR_BODY, 27, 1)
    return old + le("HI62x", 0x806a, mark_revision)


def seed_list(*objects):
    return le("H", 0x8055) + PATTERN["seed_list"](*objects)[2:]


def mirror_settings(seed_reference):
    selectors = DISPLAY["Layout"](192)
    selectors.set(7, "B", 1)
    selectors.set(14, "2B", 1, 1)
    for offset in (30, 111):
        selectors.set(offset, "I", 1)
    for offset in (64, 145):
        selectors.set(offset, "q", -1)
    for offset in (92, 173):
        selectors.set(offset, "i", -1)
    directions = le("IHH3x", 1, 0, 1)
    return (seed_list(seed_reference) + seed_list() + directions + seed_list()
            + bytes(selectors.raw) + seed_list()[:-2] + bytes(15))


def right_plane(radius, depth, plane_reference):
    component = le("H", 0x80c2) + RF["component"](0)
    plane = le("IIHIIH2xI12x3iII12xi", RIGHT_PLANE, RF["TEMPLATE_TIME"], 0, 1, 1, 0,
               plane_reference, -12345, -12345, -12345, 0, RF["VERSION"], -1)
    depth_extent = depth * .55
    radius_extent = radius * 1.1
    extents = le("4d", depth_extent, -depth_extent, radius_extent, -radius_extent)
    normal = le("6d", 0, 0, 0, 1, 0, 0)
    basis = le("B13d", 1, -0.0, 0.0, 1.0, -0.0, 1.0, 0.0,
               -1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    return component + plane + extents + normal + basis + bytes(29)


def mirror_records(radius=.024, depth=.016, *, stamp=STAMP, mark_revision=58,
                   plane_reference=242, seed_reference=CUT_SEED):
    """Build the native Mirror1 suffix. Distances are in metres."""
    if not all(isfinite(value) and value > 0 for value in (radius, depth)):
        raise ValueError("Positive finite stock radius and depth are required")
    header = (DECL("moMirrorPattern_c") + RF["named_feature"]("Mirror1", MIRROR_ID)
              + RF["feature_block"](stamp))
    return (header + body_header() + body_support() + body_selection(mark_revision)
            + mirror_settings(seed_reference) + right_plane(radius, depth, plane_reference))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("witness", type=Path)
    args = parser.parse_args()
    history = RF["API"]["read_archive"](args.witness).streams[RF["RESOLVED"]].expanded
    RF["qualify"](history, {"Mirror1": (START, END, mirror_records())})
