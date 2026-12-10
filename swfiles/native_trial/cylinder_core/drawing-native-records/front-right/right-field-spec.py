"""Measured single-sheet Front/Right layout, with runtime identity fields."""

from struct import unpack_from

DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
VERTICES = "Contents/VBLists"
PROPERTIES = "Contents/CusProps"
HEADER = "Header2"
KEYWORDS = "swXmlContents/KeyWords"
MODEL = "FreeWorks-Drawing-Cylinder-R10.SLDPRT"
NOTE = "RECHECK R10!"
RIGHT = "FreeWorks-Right"
FRONT_X = 160.5
RIGHT_X = 232.0
SHARED_Y = 105.5

LAYOUTS = {
    DEFINITION: (
        ("Drawing header and object creation history", 0),
        ("Drawing settings, folders and sheet sketch and note", 2526),
        ("Absolute Front view and dimension-independent center mark", 9297),
        ("Unfolded Right child and its alignment transform", 16519),
        ("Model resolution, drafting styles and layout tail", 21240),
    ),
    DISPLAY: (
        ("Display settings and sheet annotation", 0),
        ("Front and its center mark", 4000),
        ("Right projected settings and primitve records", 5108),
    ),
    VERTICES: (
        ("Front view bucket and transform", 0),
        ("Right view bucket, base model and display geometry", 8730),
    ),
    PROPERTIES: (("A4 format-size custom property", 0),),
}

TEXT = {
    DEFINITION: (
        (96, "author", 6), (473, "sheet", 15), (851, "view", 13),
        (1209, "right", 15), (1538, "model_path", 129), (1802, "model_title", 30),
        (1931, "drawing_path", 127), (2191, "drawing_title", 28),
        (2552, "drawing_title", 28), (5626, "sheet", 15), (7257, "note_name", 14),
        (7476, "note", 12), (9041, "note", 12), (9321, "view", 13),
        (9789, "model_alias", 32), (9886, "model_alias", 32), (11166, "model_source", 107),
        (16546, "right", 15), (16886, "right_alias", 32), (16958, "right_alias", 32),
        (40832, "model_title", 30), (41158, "model_monitor", 33),
        (41232, "model_lower", 30), (41740, "model_lower", 30), (45286, "author", 6),
    ),
    DISPLAY: ((3559, "note", 12), (3755, "sheet_active", 22)),
    VERTICES: (
        (3634, "bucket_title", 46), (8730, "right_bucket", 48),
        (8966, "model_path", 129), (10193, "render_texture", 77),
    ),
    PROPERTIES: (),
}

HEADER_BOUNDS = (53, 2526)
HEADER_REFERENCES = (
    59, 160, 164, 224, 228, 292, 296, 350, 354, 384, 454, 458, 508, 512,
    564, 568, 634, 638, 690, 694, 760, 764, 828, 832, 882, 886, 938, 942,
    992, 996, 1048, 1052, 1118, 1122, 1190, 1194, 1244, 1248, 1300, 1304,
    1354, 1358, 1747, 1874, 1876, 2136, 2297,
)


def make_header(definition):
    begin, end = HEADER_BOUNDS
    result = bytearray(definition[begin:end])
    for offset in HEADER_REFERENCES:
        if not 0x8002 <= unpack_from("<H", result, offset)[0] <= 0x80ff:
            raise ValueError(f"Unexpected header class reference at {offset}")
        result[offset] -= 2
    return bytes(result)
