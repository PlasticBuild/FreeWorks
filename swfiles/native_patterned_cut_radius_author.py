# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build the driving radius records for the measured seven-feature serializer.

The input is the current call to the generated combined-filleted history. The
record builders receive ordinary numeric values and the existing display codec.
No CAD file is used by this module.
"""

from math import cos, hypot, isclose, isfinite, radians, sin
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree import ElementTree

from .native_patterned_cut_layout import Layout
from .native_patterned_cut_radius_records import HEADER, KEYWORDS, PARTITION, PMI, RF, archive_codec, inspect_driver, near


COMPACT_MEMBERS = frozenset((
    "Contents/CMgr", "Contents/CnfgObjs", "Contents/Config-0", HEADER, PARTITION, RF,
    "Contents/Definition", "Contents/eModelLic", "_MO_VERSION_17000/Biography", "_MO_VERSION_17000/History",
    "swXmlContents/Features", KEYWORDS,
))
DISPLAY_CODEC = (Path(__file__).with_name("native_trial") / "cylinder_core/history-structure-expansion"
                 / "resolved-displays/encode-displays.py")

def declaration(name):
    text = name.encode("ascii")
    return pack("<3H", 0xffff, 1, len(text)) + text


def wide(value=""):
    text = value.encode("utf-16-le")
    return b"\xff\xfe\xff" + pack("<B", len(text) // 2) + text


def require(condition, message):
    if not condition:
        raise ValueError(message)


def position(data, mark, start=0):
    offset = data.find(mark, start)
    require(offset >= 0 and data.find(mark, offset + len(mark)) < 0,
            f"Expected one authored owner for {mark!r}")
    return offset


def circle_dimension(radius):
    # One sgCircleDim. The existing length parameter class is archive alias
    # 0x810b. ID 51 comes from the incoming ModelHeader allocator.
    parameter = (pack("<HH", 0x810b, 0x8004) + wide("D1")
                 + pack("<IHBBII", 0, 0, 0, 0x40, 0xffffffff, 0) + wide()
                 + pack("<HdBHI", 0, radius, 0, 0, 51) + bytes(16))
    # One arc operand and one edge handle within the existing single-circle
    # Sketch2. The parameter's reference-dimension flag above is zero.
    operands = (pack("<IHIHHHii", 3, 2, 0, 0, 0x80cc, 0, -1, 0)
                + declaration("sgEntHandle") + pack("<HiiH", 0x777f, -2, -1, 0))
    return (pack("<H", 1) + declaration("sgCircleDim") + pack("<I", 0)
            + parameter + operands + bytes(10) + pack("<d", 1) + bytes(14))


def radial_handle(radius, center_x, center_y, dx, dy):
    norm = hypot(dx, dy)
    direction = dx / norm, dy / norm
    body = bytearray(340)
    pack_into("<6H", body, 0, 0x0114, 0, 0, 1, 1, 0)
    body[12:18] = wide("R")
    for start in (18, 22, 26, 292, 336):
        body[start:start + 4] = wide()
    # In the stock display these two leader values remain unchanged across
    # radius edits. Derive them for a fresh dimension at the current radius.
    pack_into("<7d", body, 30, *direction, 0, norm / radius, norm - radius, radius, -1)
    pack_into("<2d", body, 86, center_x, center_y)
    pack_into("<2d", body, 134, center_x, center_y)
    pack_into("<4H2d", body, 216, 4, 2, 3, 2, *direction)
    pack_into("<4H", body, 276, 2, 2, 0x427, 0x8000)
    pack_into("<id4Id", body, 300, -1, hypot(center_x, center_y), 8, 16, 1, 1, radius)
    return declaration("moSkDimHandleRadial_c") + body


def display_records(radius, center_x, center_y, codec):
    dx, dy = .0052, .00825
    text = (center_x + dx, center_y + dy, 0.)
    style = bytearray(codec["dimension_style"]("moDisplayRadialDim_c", 200, text, 20))
    require(len(style) == 582 and style[63] == 10, "Unexpected native radius style layout")
    style[63] = 11
    handle = radial_handle(radius, center_x, center_y, dx, dy)
    head = len(declaration("moSkDimHandleRadial_c"))
    favorite = bytearray(codec["favorite_base"](radial=True))
    require(len(favorite) == 436 and favorite[342:346] == b"e_Ef", "Unexpected native radius favorite layout")
    favorite[342:346] = b"one1"
    settings = bytes(52) + wide() + bytes(16)
    return (pack("<H", 1) + style + handle[:head] + codec["handle_component"]()
            + handle[head:] + pack("<H", 0x810e) + favorite + settings)


# Only short CArchive references and aliases identified by structural role are
# moved. Producer IDs, analytic fields, saved-body match IDs and stamps are
# independent and keep their freshly generated values.
CUT_AND_PATTERN_REFERENCES = (
    (852, 0x011f), (860, 0x011f), (914, 0x012e), (916, 0x0130), (920, 0x0132),
    (984, 0x0135), (986, 0x0137), (990, 0x0139), (1070, 0x011f),
    (1527, 0x8121), (1872, 0x011f), (5435, 0x8154), (6098, 0x8157),
    (6104, 0x8159), (12228, 0x8121), (12551, 0x011f),
)
FILLET_SELECTION_REFERENCES = ((319, 0x0193), (358, 0x0193), (647, 0x019d))
FILLET_TAIL_REFERENCES = (
    (1061, 0x81a7), (1149, 0x019d), (1428, 0x8199), (1518, 0x81a7),
    (1606, 0x819c), (1854, 0x81a7), (1942, 0x819c),
)


def replace_u16(body, offset, old, new):
    require(unpack_from("<H", body, offset)[0] == old,
            f"Unexpected generated archive reference at {offset}")
    pack_into("<H", body, offset, new)


def rebase(body, references):
    # The driver allocates 4 class records and 8 object records. Do not add
    # twelve to roles whose objects were declared before the new dimension.
    for offset, old in references:
        replace_u16(body, offset, old, old + 12)


def build(history, *, radius_m, display_codec):
    """Return a generated ResolvedFeatures stream with an editable D1."""
    require(isfinite(radius_m) and radius_m > 0, "Unsupported driving circle radius")
    sketch = position(history, pack("<H", 0x8004) + wide("Sketch2"))
    cut = position(history, pack("<H", 0x8004) + wide("Cut-Extrude1"), sketch)
    fillet = position(history, pack("<H", 0x8004) + wide("Fillet1"), cut)
    require((cut - sketch, fillet - cut, len(history) - fillet) == (1164, 13166, 3705),
            "Different seven-feature history structure")

    old = bytearray(history[sketch:cut])
    cx, cy = unpack_from("<2d", old, 259)
    require(isfinite(cx) and isfinite(cy), "Invalid cut center for the driving arc")
    rim = unpack_from("<2d", old, 401)
    want = cx + radius_m * cos(radians(17)), cy + radius_m * sin(radians(17))
    require(all(isclose(x, y, rel_tol=0., abs_tol=2e-13) for x, y in zip(rim, want, strict=True)),
            "The generated full circle does not match its radius")
    require(old[520] == 0 and bytes(old[637:663]) == bytes(24) + pack("<H", 0x8055),
            "Unexpected unconstrained sketch record boundaries")
    old[520] = 1
    first = circle_dimension(radius_m)
    second = display_records(radius_m, cx, cy, display_codec)
    require((len(first), len(second)) == (173, 1568), "Incorrect driving record lengths")
    driven = old[:637] + first + old[637:663] + second + old[663:]

    middle = bytearray(history[cut:fillet])
    rebase(middle, CUT_AND_PATTERN_REFERENCES)
    suffix = bytearray(history[fillet:])
    rebase(suffix, FILLET_SELECTION_REFERENCES)
    mark = declaration("moDisplayRadialDim_c")
    require(suffix[763:763 + len(mark)] == mark, "Missing prior first display class declaration")
    # Sketch2 already declared the display class. The fillet uses its class
    # alias, which removes the previous declaration's allocation from the map.
    local = 1515
    relation = declaration("ThreeDRadiusDim_c")
    operand = local - 38
    require(suffix[operand - len(relation):operand] == relation and
            unpack_from("<I", suffix, operand)[0] == 5, "Unexpected fillet radius relation")
    pack_into("<I", suffix, operand, 3)
    tail = bytearray(suffix[local:])
    rebase(tail, FILLET_TAIL_REFERENCES)
    return (history[:sketch] + driven + middle + suffix[:763] + pack("<H", 0x811e)
            + suffix[763 + len(mark):local] + tail)


def patch_allocator(header):
    """Reserve ID 51 for the dimension, retaining 31 feature-history rows."""
    offset = allocator_offset(header)
    result = bytearray(header)
    require(unpack_from("<I", result, offset)[0] == 51, "Unexpected ModelHeader object ID allocator")
    pack_into("<I", result, offset, 52)
    return bytes(result)


def allocator_offset(header):
    objects = position(header, declaration("suObList")) + len(declaration("suObList"))
    owner = position(header, declaration("moExtObject_c"), objects)
    require(unpack_from("<H", header, objects)[0] == 31, "Unexpected authored ModelHeader object log")
    return owner - 10


def driving_keywords(keywords, radius_m):
    """Add the named Sketch2 dimension to the generated keyword index."""
    require(keywords[:1] == b"\x86" and isfinite(radius_m) and radius_m > 0,
            "Unexpected generated keyword carrier")
    tree = ElementTree.fromstring(keywords[1:])
    sketches = tree.findall("Sketch[@id='33'][@Name='Sketch2']")
    require(len(sketches) == 1 and not len(sketches[0]), "Unexpected Sketch2 keyword owner")
    ElementTree.SubElement(sketches[0], "Dimension", Name="D1").text = f"R{radius_m / .0254:.2f}"
    return keywords[:1] + ElementTree.tostring(tree, encoding="utf-8")


def authored_variant(payload):
    """Recognize the generated part envelope and its linked-face variant."""
    archive = archive_codec()["parse_archive"](payload)
    members = archive.streams.keys()
    if members not in (COMPACT_MEMBERS, COMPACT_MEMBERS | {PMI}):
        return None
    header = archive.streams[HEADER].expanded
    if wide("FreeWorks") in header and unpack_from("<I", header, allocator_offset(header))[0] == 52:
        return "linked" if PMI in members else "compact"
    return None


def build_streams(writer, target, schema, sizes, *, instances=2, reference_ready=False):
    outer, depth, x, y, radius, pitch, fillet = (value / 1000 for value in sizes)
    layout = Layout(outer, depth, x, y, pitch, fillet)
    layout.check_radius(radius, instances=instances)
    streams = writer["payloads"](target, schema, *sizes, instances=instances)
    require(streams.keys() == COMPACT_MEMBERS, "The authored SOLIDWORKS part had an unexpected envelope")
    streams[RF] = build(streams[RF], radius_m=radius, display_codec=run_path(str(DISPLAY_CODEC)))
    streams[HEADER] = patch_allocator(streams[HEADER])
    streams[KEYWORDS] = driving_keywords(streams[KEYWORDS], radius)
    stored, driving, _offset = inspect_driver(streams, layout)
    require(driving and near(stored, radius), "The generated Sketch2 radius failed native record readback")
    if reference_ready:
        from .native_patterned_cut_attribution import attribute_partition
        from .native_patterned_cut_count_records import inspect_count
        from .native_patterned_pmi import part_database

        streams[PARTITION] = attribute_partition(streams[PARTITION], layout, radius, instances, writer)
        streams[PMI] = part_database(target.stem, layout, radius, instances)
        require(inspect_count(streams).count == instances, "The linked part metadata did not retain the pattern count")
    return streams


def write_new(writer, target, schema, sizes, *, instances=2, reference_ready=False):
    streams = build_streams(writer, target, schema, sizes, instances=instances, reference_ready=reference_ready)
    writer["CORE"]["write_part"](target, *sizes[:2], streams)
