"""Serialize the 2024 part Definition for a single configuration with default settings."""

from struct import pack, pack_into
from uuid import UUID


LINE_STYLES = (
    ("CONTINUOUS", "Solid", (12.0,), False),
    ("HIDDEN", "Dashed", (0.25, -0.125), False),
    ("PHANTOM", "Phantom", (1.25, -0.25, 0.25, -0.25, 0.25, -0.25), False),
    ("CHAIN", "Chain", (1.25, -0.25, 0.25, -0.25), False),
    ("CENTER", "Center", (3.0, -0.25, 0.25, -0.25), False),
    ("STITCH", "Stitch", (0.0, -0.125), False),
    ("CHAIN_THICK", "Thin/Thick Chain", (1.25, -0.25, 0.25, -0.25), True),
)

# Stable row order from the ordinary part's drawing-settings object. The table
# is generated from the style names and settings, with no serialized row bytes.
FONT_KEYS = (
    "Sketch", "Auxilliary", "ChamferDim", "LinearDim", "LinearDimExt", "ArcLenDim",
    "Hidden", "CosmeticThread", "Explodelines", "Callout", "BendDown", "AngOrdinateDim",
    "Visible", "Detail", "Section", "Dimensions", "BreakLines", "OrdinateDimExt",
    "ChamferDimExt", "Crosshatch", "ViewArrow", "EmphasizedOutline", "AngleDimExt",
    "Adjoining Component", "TanHidden", "ArcLenDimExt", "AngleDim", "DiameterDim",
    "EnvelopComponent", "DiameterDimExt", "OrdinateDim", "CalloutExt", "AngOrdinateDimExt",
    "TanVisible", "RadialDim", "Centerlines", "DetailBorder", "RadialDimExt",
    "SpeedpakVisible", "BendUp",
)

FONT_ALIASES = {
    "Auxilliary": "HIDDEN", "Hidden": "HIDDEN", "BendDown": "HIDDEN",
    "BreakLines": "HIDDEN", "TanHidden": "HIDDEN", "CosmeticThread": "DUMMYTHREAD",
    "Explodelines": "PHANTOM", "Section": "PHANTOM", "ViewArrow": "PHANTOM",
    "Adjoining Component": "PHANTOM", "EnvelopComponent": "PHANTOM",
    "TanVisible": "PHANTOM", "Centerlines": "CENTER",
}


def class_tag(name, schema=1):
    encoded = name.encode("ascii")
    return pack("<HHH", 0xffff, schema, len(encoded)) + encoded


def wide(text):
    encoded = text.encode("utf-16-le")
    code_units = len(encoded) // 2
    if code_units > 254:
        raise ValueError("Expected the compact UTF-16 CString form")
    return b"\xff\xfe\xff" + bytes((code_units,)) + encoded


def camera_defaults():
    # Snapshot a default isometric view with zero pan and one zoom scale.
    # The first nine doubles are the vendor's default isometric basis.
    basis = (
        0.8844181216774213, -0.24036589468392133, 0.400036026779314,
        1.3877787807814457e-17, 0.8571673007021341, 0.5150380749100181,
        -0.4666953889300622, -0.4555090068042732, 0.7580942940502868,
    )
    view_schema = UUID("83a33d30-27c5-11ce-bfd4-00400513bb57")
    return (pack("<5I", 80, 6, 50, 1, 1) + view_schema.bytes_le + pack(">I", 1)
            + pack("<13d", *basis, 0, 0, 0, 1) + bytes(2) + pack("<4d", 0, 0, 0, 1)
            + pack("<3Hf2H", 0x300, 0x100, 0x200, 1.3011772632598877, 9, 0x6004))


def drafting_defaults(*, minimal=False):
    styles = LINE_STYLES[:1] if minimal else LINE_STYLES
    fonts = FONT_KEYS[:1] if minimal else FONT_KEYS
    payload = bytearray(class_tag("moISO_c") + pack("<I", len(styles)))
    for index, (key, label, dash, emphasized) in enumerate(styles):
        payload.extend(class_tag("moLineStyle_c") if index == 0 else pack("<H", 0x8003))
        payload.extend(wide(key) + wide(label) + pack(f"<H{len(dash)}dB", len(dash), *dash, emphasized))
    payload.extend(class_tag("uiLineFontMgr_c") + pack("<H", len(fonts)))
    for index, key in enumerate(fonts):
        payload.extend(wide(key))
        # CArchive assigns an index to each style object in the namespace.
        class_index = 0x8006 + len(styles)
        payload.extend(class_tag("uiLFConfig_c") if index == 0 else pack("<H", class_index))
        style = FONT_ALIASES.get(key, "CONTINUOUS")
        weight = 1 if key == "Visible" else 2 if key in ("Section", "ViewArrow", "EmphasizedOutline") else 0
        overrides = 2 if key == "EmphasizedOutline" else 0
        payload.extend(wide(style) + pack("<HfH", weight, -1.0, overrides))
    return bytes(payload)


def journal_defaults():
    # Measured fixed-size default switches for this journal schema. Collect
    # empty referenced strings and the scale in their normal typed forms.
    settings = bytearray(219)
    switches = (10, 16, 29, 36, 111, 127, 139, 143, 151, 161, 165, 203)
    for offset in switches:
        settings[offset] = 1
    for offset in (47, 53, 59):
        settings[offset:offset + 4] = wide("")
    for offset, value in ((37, 4), (95, 100), (99, 5), (181, 2), (199, 3)):
        settings[offset] = value
    pack_into("<d", settings, 211, 1000.0)
    return class_tag("uoJournal_c", schema=0) + wide("Design Journal.doc") + settings


def encode(*, template=False, minimal_styles=False):
    # This form has no captured user's environment object. The mode byte is
    # sixteen bytes before the shared Definition trailer.
    mode = bytes(6) + bytes([int(template)]) + bytes(15)
    shared_trailer = pack("<QI", 0xffffffffffffffff, 0x00012035) + bytes(1)
    bom_defaults = class_tag("moBomInfoMgr_c") + pack("<IHIIBBH", 0, 1, 0, 0, 3, 2, 0)
    return camera_defaults() + drafting_defaults(minimal=minimal_styles) + mode + shared_trailer + bom_defaults + journal_defaults()
