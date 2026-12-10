# SPDX-License-Identifier: LGPL-2.1-or-later
"""Scale the measured unmoved circular native Detail View A between 4:1 and 3:1."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from struct import pack, unpack_from
from xml.etree import ElementTree as ET


DEFINITION = "Contents/Definition"
HEADER = "Header2"
DISPLAY = "Contents/DisplayLists"
GEOMETRY = "Contents/VBLists"
KEYWORDS = "swXmlContents/KeyWords"
PROPERTIES = "docProps/ISolidWorksInformation.xml"
MODEL = b"FreeWorks-Drawing-Cylinder-R10.sldprt"
SHEET = b"CheckA4"
PARENT = b"Front XY"
MODEL_PROPERTY = b'<property name="SW-Config-Model-View-Sheet-List" pid="30"><vt:lpstr>'
VB_HASH = "cd1ebb3c782243eea8a5719e80efd7133116f3ceafbaadfb232f0afd8759c8ce"
X, Y = .18921528239130653, .0816565621153457
PAPER_TITLE_Y = .03972160313228199
DISPLAY_TITLE_Y = .035195908601824734
DISPLAY_SUBTITLE_Y = .030670214071367476
MARGIN_PER_SCALE = .000375
COMPONENT_DEPTH_PER_SCALE = .0075
MODEL_RADIUS = .010
LAYOUTS = {
    (49538, 2561, 7305): (0, 0),
    (49444, 2593, 7305): (38, 32),
    (49448, 2589, 7305): (42, 28),
}
DEFINITION_CLASSES = (
    (16106, "moDetailCircle_c"), (17493, "moDetailView"), (17754, "moDetailViewLabel_c"),
    (17925, "moLabelAttachPoint_c"), (18486, "moTextDataLabel_c"), (25198, "moCompDetailCircle_c"),
)
# These source-owned regions normalize only measured scale operands and four
# observed resave bytes. Their remaining bytes must match independent stock.
GUARDS = (
    (DEFINITION, 16106, 17493, (), "parent crop", "7675ad28d989fff16bd1c1d4217f228cd6390607c7459e33a61307bd587e5694"),
    (DEFINITION, 17493, 18486, (), "child view and attachment", "27bf84fd4e0a2d79b6e69f7c09e7322f0912f21e43a69ae4985db35c5cd4c4c9"),
    (DEFINITION, 18486, 22636, (21559, 22119), "child label runs", "da345f48b4233a937251b429eddb2a61421571f5150e36e00b822177e1b6887f"),
    (DEFINITION, 22636, 23500, (23477,), "inverse component transform", "3a07e7c8d18d40da7e64dc51723d42acf40620687add186cd690b84c178761c1"),
    (DEFINITION, 24704, 25566, (), "forward transform and model extents", "5025c5245f19ec57d6575f00b706de811bb52e7106933f37fdd66718e26f4026"),
    (DISPLAY, 3949, 4420, (), "parent crop display", "fabcf502ebfe4ddd0df9f07b22937504e15c953708b05ab3f9c8cec6da5c3d41"),
    (DISPLAY, 6170, 7190, (), "child display", "6ef052a251d86b4f53e414b09d73f5455cff90dc7fb8a9dd70954b2b1b4ce708"),
    (HEADER, 2393, 2489, (2481,), "sheet bounds", "44e42be9516e8beee6dc292874c3fa6bad29c895ebb0cb562b1d7af08e3bd6fa"),
)


@dataclass(frozen=True)
class DetailScale:
    scale: int
    child_xy_m: tuple[float, float]
    crop_anchor_m: tuple[float, float]
    crop_radius_m: float


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _counted(text):
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16le")


def _view(scale):
    return f"Detail View A ({scale} : 1)".encode("ascii")


def _view_token(scale):
    return b'<View id="0" Name="' + _view(scale) + b'" Description="Default">'


def _index(raw, scale):
    require(raw.startswith(b"\x86<?xml") and len(raw) < 100000 and b"<!" not in raw,
            "Unqualified native Detail view index")
    try:
        root = ET.fromstring(raw[1:])
    except (ET.ParseError, UnicodeError) as error:
        raise ValueError("Invalid native Detail view index") from error
    sheets = root.findall("./Sheet")
    require(root.tag == "Keywords" and len(sheets) == 1, "Expected one native Detail sheet")
    sheet, = sheets
    require(sheet.get("Name") == SHEET.decode() and sheet.findtext("PaperSize") == "A4" and
            sheet.findtext("ScaleNumerator") == "2.000000" and sheet.findtext("ScaleDenominator") == "1.000000",
            "Expected the measured 2:1 A4 parent sheet")
    require(len(root.findall('./Feature[@id="18"][@Name="Detail Circle1"][@Type="Detail Circle"]')) == 1,
            "Missing measured Detail Circle1 owner ID 18")
    expected = {PARENT.decode(), _view(scale).decode()}
    for group in (root, sheet):
        rows = group.findall("./View")
        require(len(rows) == 2 and {row.get("Name") for row in rows} == expected and
                all(row.get("id") == "0" and row.get("Description") == "Default" and
                    (row.text or "").casefold() == MODEL.decode().casefold() for row in rows),
                "Detail and Front do not bind the measured native part")
    require(raw.count(_view_token(scale)) == raw.count(_view(scale)) == 2, "Missing the two native Detail scale tokens")


def _property(raw, scale):
    require(raw.count(MODEL_PROPERTY) == raw.count(_view(scale)) == 1, "Expected one Detail view binding")
    begin = raw.index(MODEL_PROPERTY) + len(MODEL_PROPERTY)
    end = raw.find(b"</vt:lpstr></property>", begin)
    require(end > begin, "Incomplete Detail view binding")
    fields = raw[begin:end].split(b"@")
    require(len(fields) == 12 and fields[:4] == [b"2:", b"", b"Default", b"0"] and
            fields[5:9] == [PARENT, SHEET, b"Default", b"0"] and fields[10:] == [_view(scale), SHEET] and
            fields[4] == fields[9] and fields[4].replace(b"\\", b"/").rsplit(b"/", 1)[-1].lower() == MODEL.lower(),
            "Native Detail properties do not bind the measured model and sheet")
    return begin, end


def _fields(scale):
    inverse = 1. / scale
    inverse_x = -X * inverse
    inverse_y = -Y * inverse
    # SOLIDWORKS stores component X again after reversing the inverse transform.
    component_x = inverse_x * -scale
    margins = (MARGIN_PER_SCALE * scale,) * 4
    anchor_shift = MARGIN_PER_SCALE * (4 - scale)
    depth = -COMPONENT_DEPTH_PER_SCALE * scale
    model_half_width = MODEL_RADIUS * scale
    model_box = (X-model_half_width, Y-model_half_width, X+model_half_width, Y+model_half_width)
    definition = {
        **{at: pack("<d", PAPER_TITLE_Y+anchor_shift) for at in (17983, 18210, 20638, 20670)},
        20025: _counted(f"{scale} : 1"),
        20233: str(scale).encode("utf-16le"),
        21411: _counted(f"{scale} : 1"),
        22653: pack("<d", component_x),
        22702: pack("<4d", inverse_x, inverse_y, 0., inverse),
        23430: pack("<4d", inverse_x, inverse_y, 0., inverse),
        24736: pack("<2d", depth, scale),
        24909: pack("<d", scale),
        25027: pack("<4d", *margins),
        25518: pack("<4d", *model_box),
    }
    display = {
        6234: pack("<d", DISPLAY_TITLE_Y+anchor_shift),
        6528: pack("<d", DISPLAY_SUBTITLE_Y+anchor_shift),
        6560: _counted(f"SCALE {scale} : 1"),
        6751: pack("<2d", depth, scale),
        7024: pack("<4d", *margins),
        7153: pack("<d", component_x),
        7177: pack("<d", scale),
    }
    return {DEFINITION: definition, DISPLAY: display}


def _layout(streams):
    require({DEFINITION, HEADER, DISPLAY, GEOMETRY, KEYWORDS, PROPERTIES, "_MO_VERSION_17000/History"} <= streams.keys(),
            "Incomplete native Detail archives")
    sizes = tuple(len(streams[name]) for name in (DEFINITION, HEADER, DISPLAY))
    require(sizes in LAYOUTS, "Unsupported native Detail scale layout")
    definition_shift, header_shift = LAYOUTS[sizes]
    definition = streams[DEFINITION]
    for at, name in DEFINITION_CLASSES:
        tag = b"\xff\xff\x01\x00" + pack("<H", len(name)) + name.encode("ascii")
        require(definition.count(tag) == 1 and definition.startswith(tag, at+definition_shift),
                "Unexpected Detail class " + name)
    return {DEFINITION: definition_shift, HEADER: header_shift, DISPLAY: 0}


def _expect(raw, fields, shift):
    for at, value in fields.items():
        require(raw.startswith(value, at+shift), f"Unqualified native Detail scale operand at byte {at+shift}")


def _set(raw, fields, shift):
    result = bytearray(raw)
    for at, value in fields.items():
        result[at+shift:at+shift+len(value)] = value
    return bytes(result)


def _inspect(streams):
    shifts = _layout(streams)
    value, = unpack_from("<d", streams[DEFINITION], 24744+shifts[DEFINITION])
    require(value in (3., 4.), "Only measured Detail 3:1 and 4:1 scales are supported")
    scale = int(value)
    for key, fields in _fields(scale).items():
        _expect(streams[key], fields, shifts[key])
    normalized = {HEADER: streams[HEADER]}
    normalized.update({key: _set(streams[key], fields, shifts[key]) for key, fields in _fields(4).items()})
    for name, begin, end, save_bytes, role, expected in GUARDS:
        shift = shifts[name]
        block = bytearray(normalized[name][begin+shift:end+shift])
        for at in save_bytes:
            block[at-begin] = 0
        require(sha256(block).hexdigest() == expected, "Unsupported native Detail " + role)
    require(sha256(streams[GEOMETRY]).hexdigest() == VB_HASH, "Unsupported native Detail projected geometry cache")
    _index(streams[KEYWORDS], scale)
    bounds = _property(streams[PROPERTIES], scale)
    return DetailScale(scale, (X, Y), (.008, 0.), .008), shifts, bounds


def inspect(streams):
    """Return the measured native Detail scale, view center and parent-local crop."""
    return _inspect(streams)[0]


def rewrite_streams(streams, scale):
    """Return source-derived expanded carrier edits for a verified 4:1/3:1 transition."""
    require(scale in (3, 4), "Only measured Detail 3:1 and 4:1 scales are supported")
    scale = int(scale)
    before, shifts, (begin, end) = _inspect(streams)
    if before.scale == scale:
        return {}
    props = streams[PROPERTIES]
    rewritten = {name: _set(streams[name], fields, shifts[name]) for name, fields in _fields(scale).items()}
    rewritten[KEYWORDS] = streams[KEYWORDS].replace(_view_token(before.scale), _view_token(scale))
    rewritten[PROPERTIES] = props[:begin] + props[begin:end].replace(_view(before.scale), _view(scale)) + props[end:]
    expected = DetailScale(scale, before.child_xy_m, before.crop_anchor_m, before.crop_radius_m)
    require(inspect({**streams, **rewritten}) == expected, "Invalid native Detail scale after write")
    return rewritten


def rewrite(payload, scale, *, codec=None):
    """Rewrite the bounded native Detail scale without loading a witness file."""
    if codec is None:
        codec = run_path(str(Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"))
    archive = codec["parse_archive"](payload)
    edits = rewrite_streams({name: entry.expanded for name, entry in archive.streams.items()}, scale)
    if not edits:
        return payload
    output = codec["rewrite_archive"](archive, edits, relocate=True)
    checked = codec["parse_archive"](output)
    require(archive.streams.keys() == checked.streams.keys(), "Native Detail scale archive inventory changed")
    for name, before in archive.streams.items():
        after = checked.streams[name]
        require(after.expanded == edits.get(name, before.expanded), "Native Detail archive readback failed for " + name)
        if name not in edits:
            require(payload[before.payload:before.end] == output[after.payload:after.end], "Packed Detail stream changed: " + name)
    return output
