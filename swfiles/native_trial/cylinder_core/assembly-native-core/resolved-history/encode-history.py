"""Generate the measured empty assembly's default feature-tree records."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from runpy import run_path
from struct import calcsize, pack_into


WORK = Path(__file__).resolve().parents[2]
PART = run_path(str(WORK / "history-structure-expansion" / "resolved-defaults" / "encode-defaults.py"))
DECL, WIDE, le = (PART[key] for key in ("DECL", "WIDE", "le"))
named, feature = PART["named"], PART["feature_block"]
RESOLVED = "Contents/Config-0-ResolvedFeatures"

ASSEMBLY_DATUM_TIME = (31285340, 3696564862)
ASSEMBLY_FOLDER_TIME = (31293207, 1956479029)
ASSEMBLY_ORIGIN_TIME = (31285340, 3696584913)
ASSEMBLY_EQUATION_TIME = (31285340, 3696650084)
ASSEMBLY_TEMPLATE_EPOCH = 1792477984
DATUM_FEATURE_EPOCH = 1795862774
DATUM_NAME = "FreeWorks-Front-Offset-12p5mm"


@dataclass(frozen=True)
class Defaults:
    comments_revision: int = 101
    map_index: int = 91
    visible_objects: int = 16
    display_width: float = .08899
    display_height: float = .05500000000000001


def folder(tag, name, object_id, stamp, *, revision=101, suffix=1):
    return (DECL(tag) + named(name, object_id) + feature(revision, *stamp, created=True, suffix=suffix)
            + bytes(4))


def annotations(class_bias=0):
    def notes(first):
        tag = DECL("moNotesAreaFtrFolder_c") if first else le("H", 0x8073 + class_bias)
        title, object_id = ("Notes", 17) if first else ("Notes1___EndTag___", 18)
        return tag + named(title, object_id) + feature(101, 31293207, 1956469043, suffix=1) + bytes(4)

    selection = le("H", 0x0074 + class_bias) + bytes(8) + le("6IH", 1, 1, 1, 0, 1, 1, 0x0076 + class_bias)
    cabinet = (DECL("moDetailCabinet_c") + named("Annotations", 2) + le("IHH", 0, 0, 2)
               + notes(True) + notes(False) + selection + feature(101, *ASSEMBLY_DATUM_TIME, created=True, inline=True))
    return cabinet + le("H2d", 0, 1.0, 1.0) + bytes(10) + le("H", 58)


def folders(options, *, datum=False):
    out = bytearray(le("IH", options.map_index, options.visible_objects))
    out.extend(folder("moCommentsFolder_c", "Comments", 9, ASSEMBLY_ORIGIN_TIME,
                      revision=options.comments_revision, suffix=0))
    out.extend(folder("moFavoriteFolder_c", "Favorites", 21, ASSEMBLY_FOLDER_TIME) + le("II", 0, 1))
    out.extend(folder("moHistoryFolder_c", "History", 22, ASSEMBLY_FOLDER_TIME) + le("H", int(datum)))
    if datum:
        out.extend(PART["history_item"](25, True)[:-4] + le("I", DATUM_FEATURE_EPOCH))
    out.extend(folder("moSelectionSetFolder_c", "Selection Sets", 23, ASSEMBLY_FOLDER_TIME) + le("HI", 0, 1))
    out.extend(folder("moSensorFolder_c", "Sensors", 20, ASSEMBLY_FOLDER_TIME))
    out.extend(folder("moLiveSectionFolder_c", "Live Section Planes", 10, ASSEMBLY_ORIGIN_TIME) + le("I", 1))
    out.extend(folder("moDocsFolder_c", "Design Binder", 8, ASSEMBLY_ORIGIN_TIME))
    out.extend(annotations(7 if datum else 0))
    out.extend(folder("moInkMarkupFolder_c", "Markups", 19, ASSEMBLY_FOLDER_TIME))
    out.extend(folder("moEqnFolder_c", "Equations", 16, ASSEMBLY_EQUATION_TIME))
    return bytes(out)


def default_planes(options, class_bias=0):
    width, height = options.display_width, options.display_height
    records = (
        ("Front Plane", 3, (0, 0, 1), None, (-width, height, 0), ASSEMBLY_DATUM_TIME),
        ("Top Plane", 4, (0, 1, 0), (1, 0, 0, 0, 0, 1, 0, -1, 0), (-width, 0, -height), ASSEMBLY_DATUM_TIME),
        ("Right Plane", 5, (1, 0, 0), (-0.0, 0, 1, -0.0, 1, 0, -1, 0, 0), (0, height, width), ASSEMBLY_ORIGIN_TIME),
    )
    out = bytearray()
    for index, (name, object_id, normal, pose, bounds, time) in enumerate(records):
        tag = DECL("moRefPlane_c") if index == 0 else le("H", 0x807e + class_bias)
        out.extend(tag + named(name, object_id, geometric=True) + feature(101, *time))
        out.extend(bytes(34) + le("I", 1) + bytes(16) + le("I", 1) + bytes(54) + le("3dI", *bounds, 5) + bytes(10))
        data = DECL("moDefaultRefPlnData_c") if index == 0 else le("H", 0x8081 + class_bias)
        rotation = le("B", 0) if pose is None else le("B9d", 1, *pose)
        out.extend(data + le("6d", 0, 0, 0, *normal) + rotation)
        out.extend(le("4dB4d", 0, 0, 0, 1, 0, width, -width, height, -height))
        out.extend(bytes(6) + le("2iB3dI", -4, -4, 0, 0, 0, 0, 1) + bytes(12))
    return bytes(out)


def origin():
    rf = PART["RF"]
    head = (DECL("moOriginProfileFeature_c") + named("Origin", 6, geometric=True)
            + feature(101, *ASSEMBLY_ORIGIN_TIME) + bytes(10))
    sketch = DECL("sgSketch") + le("I3HI", 1, 0, 0, 0, 1)
    standard = rf["PREVIOUS"]["record_head"](1, (4, 2), 0)
    point = standard + le("H2d2H", 0x1f, 0, 0, 1, 0) + bytes(6) + le("i", -2) + bytes(46)
    fixed = (bytes(10) + le("H", 1) + bytes(8) + le("i", -1) + bytes(16) + le("IIHI", 17, 2, 0, 0xfffe)
             + DECL("sgPointHandle") + PART["POINT_HANDLE"]() + bytes(14) + le("2H", 0x8046, 0))
    settings = bytes(12) + le("2H4I", 2, 1, 1, 2, 1, 1) + le("10I", *([1] * 10)) + le("II", 0, 1) + bytes(8)
    settings += WIDE("") + le("HfiiI", 0xffff, -1.0, -1, 1, 0xffffffff)
    settings += bytes(24) + le("I", 1) + bytes(32)
    profile = le("2H", 0x8046, 0) + bytes(38) + le("IBIHII2H", 3, 1, 0, 0, 0, 100000, 0, 0)
    plane = (DECL("moCompRefPlane_c") + rf["component"](0)
             + le("II3HB4d", 3, ASSEMBLY_TEMPLATE_EPOCH, 0, 3, 0, 0, 0, 0, 0, 1)
             + bytes(3) + le("IiIIIHH", 4, -7, 0, 101, 0, 0, 0) + bytes(4))
    return head + sketch + point + bytes(36) + fixed + settings + profile + plane


def mate_group():
    return folder("moMateGroup_c", "Mates", 11, ASSEMBLY_ORIGIN_TIME, suffix=0) + bytes(8)


def encode_empty(options=Defaults()):
    return folders(options) + default_planes(options) + origin() + mate_group()


def field_table(size, fields):
    """Serialize a class's measured scalar properties with reserved zero bytes."""
    body = bytearray(size)
    written = set()
    for offset, fmt, *values in fields:
        end = offset + calcsize("<" + fmt)
        locations = set(range(offset, end))
        if offset < 0 or end > size or written & locations:
            raise ValueError(f"Overlapping or out-of-range datum field at {offset}")
        pack_into("<" + fmt, body, offset, *values)
        written.update(locations)
    return bytes(body)


def face_reference(options, distance):
    width, height = options.display_width, options.display_height
    bounds = le("4d", width, -width, height, -height)
    plane = le("6dB", -0.0, -0.0, distance, 0, 0, 1, 0) + le("4dB", 0, 0, -distance, 1, 0) + bounds
    front_ref = (le("6xIIBI12xH", 1, 2, 0, 5, 0x8099) + PART["RF"]["component"](0)
                 + le("II3H3I12x3iII12xI", 3, ASSEMBLY_TEMPLATE_EPOCH, 0, 3, 0, 1, 0, 103,
                      -12345, -12345, -12345, 0, 17000, 1))
    return DECL("moFaceRefPlnData_c") + plane + front_ref + bounds + le("40xd25xd25x", 1, 1)


def display_dimension():
    body = field_table(556, (
        (16, "H", 0xffff), (20, "BI", 3, 0xffffffff), (29, "f", -1), (47, "I", 17000),
        (55, "HI", 0x0080, 8), (142, "d", 1), (151, "2I", 1, 200), (178, "d", -1),
        (190, "I", 1), (196, "f", -1), (204, "I", 1), (210, "f", -1),
        (226, "Q", 0xffffffffffffffff), (238, "I", 1), (248, "f", -1), (268, "I", 4),
        (368, "I", 2), (380, "d", 1), (404, "d", 1), (420, "4s", WIDE("")),
        (448, "I", 18), (482, "d", 1), (506, "2d", 1e-6, 1e-6), (540, "d", 1), (552, "I", 1),
    ))
    handle = DECL("moFeatureDimHandle_c") + le("42x4i20xI15xi6x", -1, -1, -1, -1, 17000, -1)
    return DECL("moDisplayDistanceDim_c") + body + handle + DECL("ParallelPlaneDistanceDim_c") + le("I", 2)


def offset_parameter(distance):
    label = le("H", 0x8004) + WIDE("D1") + le("IHBBII", 0, 0, 0, 0x40, 0xffffffff, 0) + WIDE("")
    parameter = label + le("HdBHI", 0, distance, 0, 0, 24) + bytes(16)
    if len(parameter) != 63:
        raise ValueError("Unexpected driving datum parameter prefix")
    fields = (
        (79, "d", distance), (135, "H4d", 1, -0.0, -0.0, -1, 1), (185, "HBd", 1, 1, 1),
        (228, "d", 1), (244, "d", -1), (260, "4d", -0.0, distance, -0.0, 1),
        (295, "HI", 1, 1), (301, "16s", WIDE("") * 4), (317, "d", 1),
        (341, "2d", .5, distance*.1), (365, "d", -1), (429, "d", distance), (453, "d", distance),
        (503, "4H3d", 5, 2, 2, 2, -0.0, 1, -0.0), (563, "4H", 2, 2, 0x0427, 0x8000),
        (579, "4s", WIDE("")), (587, "id4Id4s", -1, distance, 8, 16, 1, 1, distance, WIDE("")),
    )
    fields = ((offset-63, fmt, *values) for offset, fmt, *values in fields)
    return DECL("moLengthParameter_c") + parameter + field_table(564, fields)


def favorite_handle():
    body = field_table(452, (
        (4, "i", -1), (12, "d2HI", -1, 4, 0xffff, 0xe0e241fd), (64, "dI", -25, 1),
        (78, "d", 1), (110, "d", 1), (142, "dIH", 1, 1, 0x7ffc), (182, "d", 1), (198, "d", 1),
        (206, "16s", WIDE("") * 4), (226, "iI", -1, 1), (240, "I", 0x000f5a75),
        (262, "2I", 1, 1), (314, "8si", WIDE("") * 2, -1), (334, "4s", WIDE("")),
        (342, "H", 0x0dfa), (345, "B", 6), (378, "4s", WIDE("")), (440, "I", 1),
    ))
    return DECL("moFavoriteHandle_c") + body


def datum_plane(options, distance, name):
    head = (le("H", 0x8085) + named(name, 25)
            + feature(101, 31293221, 2966305392, created=True))
    positioning = (le("34xI16xI54x3dI10x", 1, 1, -options.display_width, options.display_height, distance, 4))
    return head + positioning + face_reference(options, distance) + display_dimension() + offset_parameter(distance) + favorite_handle()


def encode_datum(distance=.0125, name=DATUM_NAME):
    if not isfinite(distance) or not 0 < distance < .100:
        raise ValueError("The recorded positive datum layout requires a depth below 100 mm")
    layout = Defaults(map_index=93, visible_objects=17)
    return (folders(layout, datum=True) + default_planes(layout, class_bias=7) + origin()
            + datum_plane(layout, distance, name) + mate_group())
