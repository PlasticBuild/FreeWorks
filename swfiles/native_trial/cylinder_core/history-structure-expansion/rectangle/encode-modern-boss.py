"""Generate the full native blind-boss record used by the 17000 corner rectangle."""

from dataclasses import replace
from math import sqrt
from pathlib import Path
from runpy import run_path
from struct import pack_into


HERE = Path(__file__).resolve().parent
PROBE = run_path(str(HERE / "probe-modern-rectangle.py"))
DISPLAYS = run_path(str(HERE.parent / "resolved-displays" / "encode-displays.py"))
RF, OLD_RECTANGLE = PROBE["RF"], PROBE["LEGACY"]
DECL, WIDE, le = PROBE["DECL"], PROBE["WIDE"], PROBE["le"]
BINDING = PROBE["BINDING"]
FEATURE_TIME = 1795861959
DOCUMENT_TIME = 1795861956
BODY_STAMP = replace(RF["STABLE_BOSS"], revision=119, filetime_high=0x01dd7f23, filetime_low=0xcaebdf5a)
END = DECL("moEndSpec_c") + le("HIIIHII", 0, 1, 0, 0, 0, 0, 0)


def topology_header():
    namespace = RF["FACE_NAMESPACE"]
    return le("5I2QH", 1, 0, 6, 0x300, 0, namespace, namespace, 0)


def document(binding):
    return (DECL("moExtObject_c") + DECL("moCStringHandle_c") + WIDE(binding.owner_path)
            + le("H", 0x8103) + WIDE(binding.owner_title) + le("HBI", 2, 0, DOCUMENT_TIME)
            + WIDE("") * 3 + bytes(18) + WIDE(binding.configuration) + bytes(16))


def producer(binding, *, first=False):
    prefix = DECL("moFR_c") + document(binding) if first else le("2H", 0x80ff, 0x0102)
    return prefix + le("2I", binding.boss_id, FEATURE_TIME)


def wall(binding, curve_id, *, first=False):
    tag = DECL("moFromSktEntSurfIdRep_c") if first else le("H", 0x8106)
    return tag + le("H", 0) + producer(binding) + le("I", curve_id)


def face_tail():
    return bytes(8) + le("3I", RF["VERSION"], 0, 0)


def chooser(binding):
    first_cap = (DECL("moFaceRef_c") + topology_header() + DECL("moEndFaceSurfIdRep_c") + le("H", 0)
                 + producer(binding, first=True) + le("2I", 0, 0))
    second_cap = le("H", 0x80fb) + topology_header() + le("2H", 0x80fd, 0) + producer(binding) + le("2I", 1, 0)
    first_walls = wall(binding, 4, first=True) + b"".join(wall(binding, index) for index in (3, 2, 1))
    second_walls = b"".join(wall(binding, index) for index in (4, 1, 2, 3))
    return (DECL("moPerBodyChooserData_c") + le("H", 2) + first_cap + first_walls + le("H", 0) + face_tail()
            + second_cap + second_walls + le("H", 0) + face_tail() + le("2H", 0, 1))


def box_selection(hops):
    return le("H", 0x80fb) + topology_header() + le("6H", *hops, 0) + face_tail()


def chooser_boxes(width, height, depth):
    values = (width / 2, height / 2, depth / 2, sqrt(width * width + height * height + depth * depth))
    coordinates = le("I4d2I", 1, *values, 0, 0)
    first = (DECL("moBBoxCenterData_c") + coordinates
             + le("2I3HIHI3H", 1, 0, 0, 247, 1, 1, 247, 1, 1, 1, 0x80f9))
    faces = (le("H", 2) + box_selection((0xfe, 0x107, 0x109, 0x10b, 0x10d))
             + box_selection((0x110, 0x112, 0x114, 0x116, 0x118)))
    second = le("3H", 0, 1, 0x811a) + coordinates + le("2I3H3I", 1, 0, 0, 247, 0, 0, 0, 1)
    mark = le("HI", 0x8067, 7) + bytes(62)
    return first + faces + second + mark


def boss_dimension(width, height, depth):
    style = DISPLAYS["dimension_style"]("moDisplayDistanceDim_c", 201, (0.0, 0.0, 0.0), 18)
    display = le("H", 0x80e1) + style[len(DECL("moDisplayDistanceDim_c")):]
    display += (DECL("moFeatureDimHandle_c") + DISPLAYS["handle_component"]() + DECL("ParallelPlaneDistanceDim_c")
                + le("IH", 2, 0x80cf) + OLD_RECTANGLE["parameter"]("D1", depth, 29))
    placement = DISPLAYS["boss_placement"](width, depth)
    for position, value in ((8, height), (32, height), (213, -height), (286, 0.004), (366, -depth), (390, -depth)):
        pack_into("<d", placement, position, value)
    favorite = le("H", 0x80e5) + DISPLAYS["boss_favorite"]()[2:]
    return display + placement + favorite


def encode(binding, width, height, depth, *, display_box=None):
    """Generate the modern corner-rectangle boss from metre dimensions and identities."""
    bbox = (width, height, depth) if display_box is None else display_box
    start = (DECL("moFromEndSpec_c") + le("5I", 0, 0xb660cff2, 0, 0x42f4d989, 0x0357e980)
             + le("Idi2H", 0, 0.0, -1, 0, 0))
    return (RF["boss_head"](binding, BODY_STAMP) + chooser(binding) + chooser_boxes(*bbox) + END
            + boss_dimension(width, height, depth) + start)
