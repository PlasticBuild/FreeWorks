# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read shared Front and per-child metadata from the measured one/two Detail layouts."""

from dataclasses import dataclass, fields, replace
from hashlib import sha256
from math import dist, hypot, isclose, isfinite
from pathlib import PureWindowsPath
from struct import pack, unpack_from
from xml.etree import ElementTree as ET


DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
HEADER = "Header2"
GEOMETRY = "Contents/VBLists"
KEYWORDS = "swXmlContents/KeyWords"
PROPERTIES = "docProps/ISolidWorksInformation.xml"
MODEL = "FreeWorks-Drawing-Cylinder-R10.SLDPRT"
MODEL_SHA = "4cd43bd07f6727fb28b8f3f7be59cb97cf6815fe929eb1fe9b276421d3995175"
MARKER = "FreeWorksNativeDetailSet"
SOURCE_SHA = "FreeWorksNativeDetailSetSourceSHA"
PARENT = "Front XY"
SHEET = "CheckA4"
NOTE = "RECHECK R10!"


@dataclass(frozen=True)
class Frame:
    circle: int
    circle_name: int
    arc: int
    center: int
    child: int
    child_name: int
    title: int
    attach: int
    text: int
    child_xy: int
    crop_ref: int
    producer: int
    display_crop: int
    display_title: int
    display_model: int
    model_ref: int


@dataclass(frozen=True)
class Detail:
    symbol: str
    name: str
    crop_id: int
    child_id: int
    model_reference_id: int
    child_xy_mm: tuple[float, float]
    outline_mm: tuple[float, float, float, float]
    scale: float
    crop_local_xyz_mm: tuple[float, float, float]
    crop_radius_mm: float
    crop_sheet_xy_mm: tuple[float, float]
    crop_sheet_radius_mm: float
    frame: Frame


@dataclass(frozen=True)
class DetailSet:
    sheet: str
    parent: str
    model: str
    front_xy_mm: tuple[float, float]
    front_scale: float
    model_radius_mm: float
    model_pad_mm: float
    note: str
    note_xy_mm: tuple[float, float]
    children: tuple[Detail, ...]
    sheet_range: tuple[int, int] | None = None


SINGLE = Frame(16168, 16192, 16505, 16532, 17555, 17577, 17816, 17987, 18548,
               22715, 25260, 25371, 3981, 6266, 7153, 21700)
DUAL = (
    Frame(16992, 17016, 17329, 17356, 18829, 18851, 19090, 19261, 19822,
          23989, 26534, 26645, 3981, 6764, 7651, 22974),
    Frame(17477, 17481, 17794, 17806, 26924, 26930, 27169, 27317, 27854,
          32000, 34545, 34632, 4479, 8479, 9366, 30985),
)
PROJECTION_SHA = "e2e8f35da3a0b08f02bd72da1da1f15e19d7712b5b900924112e0dc1407eac30"
RANGE_PREFIX = bytes.fromhex("000000000000000004000000250bd76a")
RANGE_SUFFIX = bytes.fromhex("0000000000000000000001000000")
RANGE_TAIL = bytes.fromhex("ffffffffffffffff02000000000000")
DECLARATIONS = ("moDetailCircle_c", "sgArcHandle", "moDetailView", "moDetailViewLabel_c",
                "moLabelAttachPoint_c", "moTextDataLabel_c", "moCompDetailCircle_c")
B_ALIASES = (0x8111, 0x8114, 0x8119, 0x811e, 0x8123, 0x8129, 0x816d)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def counted(text):
    raw = text.encode("utf-16le")
    require(0 < len(raw) // 2 < 255, "Invalid measured CString")
    return b"\xff\xfe\xff" + bytes([len(raw)//2]) + raw


def declaration(data, offset, name):
    tag = b"\xff\xff\x01\x00" + pack("<H", len(name)) + name.encode("ascii")
    require(data.count(tag) == 1 and data.startswith(tag, offset), "Unexpected native declaration " + name)


def span(data, offset, token, role):
    require(data.startswith(token, offset), f"Unexpected {role} at {offset}")


def unique_offset(data, token, owner):
    require(data.count(token) == 1, f"Expected exactly one native {owner}")
    return data.index(token)


def owner_offset(data, owner):
    token = bytes.fromhex("ffff0100") + pack("<H", len(owner)) + owner.encode("ascii")
    return unique_offset(data, token, owner)


def sheet_range_offset(data, alias):
    token = RANGE_PREFIX + pack("<H", alias) + RANGE_SUFFIX
    offset = unique_offset(data, token, "sheet range") + len(token)
    span(data, offset + 84, RANGE_TAIL, "sheet range terminator")
    return offset


def locate_dual(streams, *, crop_layout=False):
    data, header = streams[DEFINITION], streams[HEADER]
    front, mark, note = (owner_offset(data, name) for name in
                         ("moAbsoluteView", "moDisplayCenterMarkSym_c", "moDisplayNote_c"))
    shift = front - 9829
    supported_shift = shift == -24 if crop_layout else 0 <= shift <= 1024 and shift % 2 == 0
    require(supported_shift and mark == 11092 + shift and note == 7642 + shift,
            "Unexpected dual Detail parent owner framing")
    require(len(streams[DISPLAY]) == 9518 and (crop_layout or sha256(streams[GEOMETRY]).hexdigest() == PROJECTION_SHA),
            "Unexpected two-Detail projection records")
    frames = tuple(replace(frame, **{item.name: getattr(frame, item.name) + shift
                                   for item in fields(frame) if not item.name.startswith("display_")})
                   for frame in DUAL)
    in_definition, in_header = sheet_range_offset(data, 0x8008), sheet_range_offset(header, 0x8006)
    require(in_definition - in_header == 53 and front - in_definition in (6891, 6893)
            and data[in_definition:in_definition + 80] == header[in_header:in_header + 80],
            "Definition and Header2 sheet ranges disagree")
    return front, mark, note, (18047 + shift, 18212 + shift), frames, (in_definition, in_header)

def values(data, offset, count):
    result = unpack_from(f"<{count}d", data, offset)
    require(all(isfinite(item) for item in result), "Nonfinite native Detail geometry")
    return result


def same(first, second):
    return len(first) == len(second) and all(isclose(a, b, rel_tol=0, abs_tol=1e-12)
                                             for a, b in zip(first, second, strict=True))


def millimeters(items):
    return tuple(value * 1000 for value in items)


def model_leaf(value):
    return PureWindowsPath(value).name.casefold()


def parse_xml(raw):
    require(len(raw) < 100000 and raw.startswith(b"<?xml") and b"<!" not in raw, "Invalid native drawing XML frame")
    try:
        return ET.fromstring(raw)
    except (UnicodeError, ET.ParseError) as error:
        raise ValueError("Invalid native drawing XML") from error


def check_index(raw, props, children):
    require(raw[:1] == b"\x86", "Native drawing index marker differs")
    root = parse_xml(raw[1:])
    sheets = root.findall("./Sheet")
    require(root.tag == "Keywords" and len(sheets) == 1, "Expected one A4 drawing sheet")
    sheet, = sheets
    require(sheet.get("id") == "4" and sheet.get("Name") == SHEET and sheet.findtext("PaperSize") == "A4" and
            sheet.findtext("ScaleNumerator") == "2.000000" and sheet.findtext("ScaleDenominator") == "1.000000",
            "Unexpected native paper or parent scale")
    names = {PARENT, *(child.name for child in children)}
    for owner in (root, sheet):
        views = owner.findall("./View")
        require(len(views) == len(names) and {view.get("Name") for view in views} == names and all(
            view.get("id") == "0" and view.get("Description") == "Default" and
            model_leaf(view.text or "") == MODEL.casefold() for view in views), "Native view indexes disagree with the shared part")
    features = [(row.get("id"), row.get("Name")) for row in root.findall('./Feature[@Type="Detail Circle"]')]
    require(len(features) == len(children) and set(features) == {
        (str(child.crop_id), f"Detail Circle{index}") for index, child in enumerate(children, 1)},
        "Native crop feature index disagrees with the typed owners")
    links = [(row.get("id"), row.get("Name")) for row in root.findall("./Reference")]
    stem = PureWindowsPath(MODEL).stem
    expected = {("-1", ""), ("9", stem + "-1"), *((str(child.model_reference_id), f"{stem}-{index}")
                                                     for index, child in enumerate(children, 2))}
    require(len(links) == len(expected) and set(links) == expected, "Unexpected native model occurrence index")

    config = parse_xml(props).findall('./propertySection/property[@name="SW-Config-Model-View-Sheet-List"][@pid="30"]/{*}lpstr')
    require(len(config) == 1, "Missing shared configured model property")
    fields = (config[0].text or "").split("@")
    require(len(fields) == 2 + 5 * len(names) and fields[:2] == [f"{len(names)}:", ""],
            "Unexpected configured model property count")
    groups = [fields[offset:offset+5] for offset in range(2, len(fields), 5)]
    require({row[3] for row in groups} == names and len({row[2].casefold() for row in groups}) == 1 and all(
        row[:2] == ["Default", "0"] and row[4] == SHEET and model_leaf(row[2]) == MODEL.casefold() for row in groups),
        "Configured model properties disagree with Front and Detail views")
    notes = [node.text.strip() for node in root.findall("./Note") if node.text and node.text.strip()]
    require(notes == [NOTE], "Unexpected native sheet note")


def read_child(data, display, front, frame, index):
    symbol, crop_id, child_id, link_id = (("A", 18, 19, 16), ("B", 26, 27, 24))[index]
    offsets = (frame.circle, frame.arc, frame.child, frame.title, frame.attach, frame.text, frame.crop_ref)
    if index == 0:
        for offset, name in zip(offsets, DECLARATIONS, strict=True):
            declaration(data, offset, name)
    else:
        for offset, alias in zip(offsets, B_ALIASES, strict=True):
            span(data, offset, pack("<H", alias), "Detail B class reference")
        span(data, frame.arc, bytes.fromhex("14810100ffffffff00000000"), "Detail B arc flags")
    span(data, frame.circle_name, counted(f"Detail Circle{index+1}"), "crop owner name")
    span(data, frame.circle_name+175, counted(symbol), "crop label")
    span(data, frame.child_name, counted(f"Drawing View{index+1}"), "child owner name")
    require(unpack_from("<I", data, frame.circle_name+40)[0] == unpack_from("<I", data, frame.producer)[0] == crop_id
            and unpack_from("<I", data, frame.child_name+38)[0] == child_id, "Child refers to the wrong crop owner")
    title_at = frame.child_xy-1278
    span(data, title_at, b"".join(counted(text) for text in ("DETAIL", symbol, "SCALE", "4 : 1")), "Detail title")
    span(display, frame.display_title, counted(f"DETAIL {symbol}"), "Detail display title")
    span(display, frame.display_title+294, counted("SCALE 4 : 1"), "Detail display scale text")
    component = counted(PureWindowsPath(MODEL).stem + f"-{index+2}")
    span(data, frame.model_ref, component, "native Detail model occurrence")
    span(data, frame.model_ref+len(component), pack("<dI", 2., link_id), "native Detail model occurrence ID")

    anchor, rim = (values(data, frame.center+offset, 3) for offset in (0, 24))
    radius = dist(anchor, rim)
    expected_x, expected_radius = ((.008, .008), (-.009, .006))[index]
    require(same(anchor, (expected_x, 0, 0)) and same((radius,), (expected_radius,)),
            "Native Detail crop geometry differs from the measured circle")
    expected = (front[0]+2*anchor[0], front[1]+2*anchor[1], 0)
    paper_rim, paper_end, paper_center, normal = (values(display, frame.display_crop+offset, 3)
                                                   for offset in (0, 24, 48, 72))
    label_xy = values(data, frame.circle_name+181, 2)
    require(same(paper_center, expected) and same(paper_rim, paper_end) and same(normal, (0, 0, 1)) and
            same((dist(paper_rim, paper_center), label_xy[0]), (2*radius, expected[0])) and label_xy[1] > expected[1]+2*radius,
            "Parent crop and child display disagree")

    xy = values(data, frame.child_xy, 2)
    forward, copy = (values(data, frame.child_xy+offset, 4) for offset in (2067, 2232))
    require(same(forward, (*xy, -.03, 4.)) and same(copy, (*xy, 0., 4.)) and
            same(values(display, frame.display_model, 4), copy) and all(
        same(values(data, frame.child_xy+offset, 4), (-xy[0]/4, -xy[1]/4, 0., .25)) for offset in (49, 777)),
        "Child placement and scale transforms disagree")
    outline = values(data, frame.child_xy+2168, 4)
    require(0 < outline[0] < outline[2] < .297 and 0 < outline[1] < outline[3] < .210, "Invalid child view outline")
    return Detail(symbol, f"Detail View {symbol} (4 : 1)", crop_id, child_id, link_id, millimeters(xy), millimeters(outline),
                  forward[3], millimeters(anchor), radius*1000, millimeters(paper_center[:2]), radius*2000, frame)


def inspect(streams):
    """Decode the measured Detail set from expanded archive members without CAD."""
    from . import native_detail_dual_crop_b as crop

    require({DEFINITION, DISPLAY, HEADER, GEOMETRY, KEYWORDS, PROPERTIES} <= streams.keys(), "Incomplete native drawing")
    sizes = tuple(len(streams[name]) for name in (DEFINITION, DISPLAY, HEADER, GEOMETRY))
    crop_layout = crop.matches_layout(streams)
    crop_state = crop.inspect(streams) if crop_layout else None
    if sizes == (49468, 7305, 2617, 37173):
        front, mark, note, front_copies, frames, sheet_range = 9401, 10664, 7214, (16773, 16938), (SINGLE,), None
    else:
        front, mark, note, front_copies, frames, sheet_range = locate_dual(streams, crop_layout=crop_layout)
    data, display = streams[DEFINITION], streams[DISPLAY]
    for at, name in ((front, "moAbsoluteView"), (mark, "moDisplayCenterMarkSym_c"), (note, "moDisplayNote_c")):
        declaration(data, at, name)
    span(data, front+24, counted(PARENT), "Front owner title")
    require(streams[HEADER].count(MODEL.encode("utf-16le")) == 1 and data.count(MODEL.encode("utf-16le")) == 2,
            "Unexpected native model path bindings")
    front_xy = values(data, front+3672, 2)
    require(same(front_xy, (.12275, .081625)) and all(same(values(data, at, 2), front_xy) and
            same(values(data, at+24, 1), (2,)) for at in front_copies), "Front transforms disagree")
    if crop_state is None:
        children = tuple(read_child(data, display, front_xy, frame, index) for index, frame in enumerate(frames))
    else:
        children = crop_state.a, crop_state.b
        require(tuple(child.frame for child in children) == frames, "Native Detail crop owner frames disagree")
    if len(children) == 2:
        a, b = children
        require(b.outline_mm[2]+2 < a.outline_mm[0] and dist(a.crop_sheet_xy_mm, b.crop_sheet_xy_mm) >
                a.crop_sheet_radius_mm+b.crop_sheet_radius_mm, "Measured child or parent crops overlap")
    mx, my, depth, px, py, pz = values(data, mark+244, 6)
    radius = hypot(mx, my)
    require(same((radius, depth, px, py, pz), (.010, .015, front_xy[0]+2*mx, front_xy[1]+2*my, depth)),
            "Front center mark disagrees with the shared R10 cylinder")
    note_token = counted(NOTE)
    note_at = data.index(note_token)
    require(data.count(note_token) == 2 and note < note_at < front, "Unexpected native note owner")
    note_xy = values(data, note_at+len(note_token), 2)
    require(0 < note_xy[0] < .297 and 0 < note_xy[1] < .210, "Unexpected native note position")
    check_index(streams[KEYWORDS], streams[PROPERTIES], children)
    return DetailSet(SHEET, PARENT, MODEL, millimeters(front_xy), 2., radius*1000, depth*1000,
                     NOTE, millimeters(note_xy), children, sheet_range)
