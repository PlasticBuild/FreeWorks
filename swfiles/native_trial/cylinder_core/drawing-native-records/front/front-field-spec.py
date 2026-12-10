"""Stable field names and class-map transitions in the measured Front-view records."""

from struct import unpack_from

DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
VERTICES = "Contents/VBLists"
PROPERTIES = "Contents/CusProps"
HEADER = "Header2"
KEYWORDS = "swXmlContents/KeyWords"

LAYOUTS = {
    DEFINITION: (
        ("Drawing identity and creation history", 0),
        ("Document units, scale, and default tree folders", 2164),
        ("A4 sheet, sheet sketch, and measured note", 5247),
        ("Absolute Front view, model binding, and center mark", 8935),
        ("Drafting styles, layers, and drawing model reference", 16157),
    ),
    DISPLAY: (
        ("Display line and layer definitions", 0),
        ("Sheet annotation and active layer", 3226),
        ("Front-view display primitives", 4000),
    ),
    VERTICES: (
        ("View-bucket identity and transforms", 0),
        ("Linked model, lighting, and appearance", 3634),
        ("Cylinder edge and face tessellation", 5421),
        ("Body properties and standard reference geometry", 12571),
    ),
    PROPERTIES: (("Drawing format-size custom property", 0),),
}

# Offset, parameter name, and code-unit width in the qualification witness.
# The measured note's individual character and line boxes require its original text.
TEXT = {
    DEFINITION: (
        (96, "author", 6),
        (473, "sheet", 15),
        (851, "view", 13),
        (1176, "model_path", 129),
        (1440, "model_title", 30),
        (1569, "drawing_path", 127),
        (1829, "drawing_title", 28),
        (2190, "drawing_title", 28),
        (5264, "sheet", 15),
        (6895, "note_name", 14),
        (7114, "note", 12),
        (8679, "note", 12),
        (8959, "view", 13),
        (9427, "model_alias", 32),
        (9524, "model_alias", 32),
        (10804, "model_source", 107),
        (35749, "model_title", 30),
        (36075, "model_monitor", 33),
        (36149, "model_lower", 30),
        (39387, "author", 6),
    ),
    DISPLAY: ((3559, "note", 12), (3755, "sheet_active", 22)),
    VERTICES: (
        (3634, "bucket_title", 46),
        (3850, "model_source", 107),
        (5033, "render_texture", 63),
    ),
    PROPERTIES: (),
}

# Header2 starts at the staged header's class declaration. It has two fewer
# preceding archive classes than the copy in Definition. These are reference
# tokens within that shared object sequence, not stream lengths or byte offsets.
HEADER_START = 53
HEADER_END = 2164
HEADER_REFERENCES = (
    59, 160, 164, 224, 228, 292, 296, 350, 354, 384, 454, 458, 508,
    512, 564, 568, 634, 638, 690, 694, 760, 764, 828, 832, 882, 886,
    938, 942, 992, 996, 1385, 1512, 1514, 1774, 1935,
)

FRONT_ORIGIN = (0.1605, 0.1055)
NOTE = "RECHECK R10!"
STOCK_TEXTURE = r"<SystemTexture>\graphics\materials\color.p2m"


def header_from_fixed_definition(definition):
    result = bytearray(definition[HEADER_START:HEADER_END])
    for offset in HEADER_REFERENCES:
        before = unpack_from("<H", result, offset)[0]
        if not 0x8002 <= before <= 0x80ff:
            raise ValueError(f"Header2 class reference is outside the qualified map at {offset}")
        result[offset] -= 2
    return bytes(result)
