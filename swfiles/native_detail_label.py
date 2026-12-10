# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and relabel the measured SOLIDWORKS circular Detail A/B drawing."""

from dataclasses import dataclass
from math import isclose, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, unpack, unpack_from
from xml.etree import ElementTree as ET


CODEC = Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"
DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
KEYWORDS = "swXmlContents/KeyWords"
PROPERTIES = "docProps/ISolidWorksInformation.xml"
MODEL = "FreeWorks-Drawing-Cylinder-R10.sldprt"
SHEET = "CheckA4"
PARENT = "Front XY"
MODEL_PROPERTY = b'<property name="SW-Config-Model-View-Sheet-List" pid="30"><vt:lpstr>'
LETTER_ADVANCE = {"A": bytes.fromhex("b230623b"), "B": bytes.fromhex("4f892f3b")}
PARENT_GAP = {"A": float.fromhex("0x1.c63e3d5270e80p-10"), "B": float.fromhex("0x1.5cd0f8ca25900p-10")}
TITLE_PREFIX_ADVANCES = bytes.fromhex("ec76633b4b11243b5e4c023bb230623b44438a3a45210d3bbf7ba93a")
LINE_HEIGHT = bytes.fromhex("474c943b")
FONT_SIZE = bytes.fromhex("4260653b")
DESCENDER = bytes.fromhex("9870863a")
DEFINITION_LAYOUTS = {(49538, 16106), (49448, 16148)}
DEFINITION_OWNERS = (
    ("moDetailCircle_c", 0),
    ("moDetailView", 1387),
    ("moDetailViewLabel_c", 1648),
    ("moLabelAttachPoint_c", 1819),
    ("moTextDataLabel_c", 2380),
    ("moCompDetailCircle_c", 9092),
)


@dataclass(frozen=True)
class DetailLabel:
    label: str
    parent_x: float
    child_x: float
    child_label_center_x: float


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _counted(text):
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16le")


def _class_offset(data, name):
    tag = b"\xff\xff\x01\x00" + pack("<H", len(name)) + name.encode("ascii")
    _require(data.count(tag) == 1, f"Unrecognized {name} record")
    return data.index(tag)


def _owners(data):
    owners = tuple(_class_offset(data, name) for name, _ in DEFINITION_OWNERS)
    circle = owners[0]
    _require((len(data), circle) in DEFINITION_LAYOUTS and
             all(offset == circle+relative for offset, (_, relative) in zip(owners, DEFINITION_OWNERS, strict=True)),
             "Unsupported Detail owner layout")
    return owners


def _view(label):
    return f"Detail View {label} (4 : 1)"


def _f32(value):
    return unpack("<f", pack("<f", value))[0]


def _width(label):
    total = 0.0
    for advance in unpack("<8f", TITLE_PREFIX_ADVANCES + LETTER_ADVANCE[label]):
        total = _f32(total + advance)
    return total


def _origin(label, state):
    return state.parent_x - PARENT_GAP[label], state.child_label_center_x - _width(label) / 2


def _name_token(label):
    return f'<View id="0" Name="{_view(label)}" Description="Default">'.encode("ascii")


def _property_index(raw, label):
    _require(raw.count(MODEL_PROPERTY) == 1 and raw.count(_view(label).encode("ascii")) == 1,
             "Expected one native model/view/sheet property binding")
    begin = raw.index(MODEL_PROPERTY) + len(MODEL_PROPERTY)
    end = raw.find(b"</vt:lpstr></property>", begin)
    _require(end > begin, "Incomplete native model/view/sheet property")
    fields = raw[begin:end].split(b"@")
    _require(len(fields) == 12 and fields[:4] == [b"2:", b"", b"Default", b"0"] and
             fields[5:9] == [PARENT.encode(), SHEET.encode(), b"Default", b"0"] and
             fields[10:] == [_view(label).encode(), SHEET.encode()] and fields[4] == fields[9] and
             fields[4].replace(b"\\", b"/").rsplit(b"/", 1)[-1].lower() == MODEL.lower().encode(),
             "Detail and Front property rows do not bind the same native model and sheet")
    return begin, end


def _read_index(raw, label):
    _require(raw[:6] == b"\x86<?xml" and len(raw) < 100000 and b"<!" not in raw,
             "Unrecognized native view index")
    try:
        root = ET.fromstring(raw[1:])
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError("Invalid native view index XML") from exc
    sheets = root.findall("./Sheet")
    _require(root.tag == "Keywords" and len(sheets) == 1, "Expected one native Detail sheet")
    sheet, = sheets
    _require(sheet.get("Name") == SHEET and sheet.findtext("PaperSize") == "A4" and
             sheet.findtext("ScaleNumerator") == "2.000000" and sheet.findtext("ScaleDenominator") == "1.000000",
             "Unexpected native Detail sheet or scale")
    _require(root.find('./Feature[@id="18"][@Name="Detail Circle1"][@Type="Detail Circle"]') is not None,
             "Expected original native Detail Circle1 owner ID 18")
    expected = {(PARENT, MODEL.lower()), (_view(label), MODEL.lower())}
    for owner in (root, sheet):
        rows = owner.findall("./View")
        _require(len(rows) == 2 and {(row.get("Name"), (row.text or "").lower()) for row in rows} == expected,
                 "Detail and Front view index rows do not bind the same native model")
    _require(raw.count(_name_token(label)) == raw.count(_view(label).encode()) == 2,
             "Expected two independent Detail view name tokens")


def _definition_fields(label, owners):
    circle, _, view_label, _, text, _ = owners
    glyph = LETTER_ADVANCE[label]
    return {
        circle+199: _counted(label),
        view_label+592: LINE_HEIGHT + pack("<f", _width(label)) + FONT_SIZE,
        text+569: LINE_HEIGHT + glyph + FONT_SIZE + DESCENDER,
        text+605: _counted(label),
        text+627: LINE_HEIGHT + glyph + FONT_SIZE,
        text+777: LINE_HEIGHT + glyph + FONT_SIZE + DESCENDER,
        text+805: label.encode("utf-16le"),
        text+2889: _counted("DETAIL") + _counted(label) + _counted("SCALE") + _counted("4 : 1"),
    }


def _display_fields(label, state):
    parent_origin, child_origin = _origin(label, state)
    glyph = LETTER_ADVANCE[label]
    return {
        4353: pack("<d", parent_origin),
        4393: _counted(label) + pack("<HI", 1, 1) + glyph,
        6226: pack("<d", child_origin),
        6266: _counted(f"DETAIL {label}") + pack("<HI", 1, 8) + TITLE_PREFIX_ADVANCES + glyph,
    }


def _match(raw, fields):
    for pos, token in fields.items():
        _require(raw.startswith(token, pos), f"Unexpected native Detail label field at {pos}")


def _replace(raw, current, desired):
    _match(raw, current)
    out = bytearray(raw)
    for pos, token in desired.items():
        _require(len(token) == len(current[pos]), "Detail label field changes its record length")
        out[pos:pos+len(token)] = token
    return bytes(out)


def _inspect(streams):
    _require({DEFINITION, DISPLAY, KEYWORDS, PROPERTIES, "_MO_VERSION_17000/History"} <= streams.keys(),
             "Incomplete native Detail drawing")
    definition, display = streams[DEFINITION], streams[DISPLAY]
    _require(len(display) == 7305, "Unsupported Detail display layout")
    owners = _owners(definition)
    circle, child, view_label, attachment, text, crop_ref = owners
    _require(definition.startswith(_counted("Detail Circle1"), circle+24) and
             definition.startswith(_counted("Detail Folder3"), child+84) and
             definition.startswith(_counted("DetailItem3"), view_label+119), "Native Detail reference owners differ")
    matched = [label for label in LETTER_ADVANCE if definition.startswith(_counted(label), circle+199)]
    _require(len(matched) == 1, "Only measured Detail A/B glyphs are supported")
    label, = matched
    parent_x, parent_y, parent_z = unpack_from("<3d", definition, circle+205)
    child_x, child_y, child_z = unpack_from("<3d", definition, text+4167)
    center_x, = unpack_from("<d", definition, attachment+50)
    _require((parent_x, parent_y, parent_z) == (0.13874999999999998, 0.10128825714285716, 0.0) and
             (child_y, child_z) == (0.0816565621153457, 0.0) and isfinite(child_x) and .180 < child_x < .225 and
             isclose(center_x-child_x, .03200000332297908, rel_tol=0., abs_tol=1e-12),
             "Unexpected parent anchor or Detail child placement")
    _require(all(unpack_from("<d", definition, pos) == (center_x,) for pos in (attachment+277, text+2144, text+2176)) and
             all(unpack_from("<d", definition, pos) == (child_x,) for pos in (crop_ref-478, crop_ref-313)),
             "Detail child placement records disagree")
    _require(all(display.startswith(_counted("Century Gothic"), pos) for pos in (4297, 6170)),
             "The native Detail label uses a different font")
    result = DetailLabel(label, parent_x, child_x, center_x)
    _match(definition, _definition_fields(label, owners))
    _match(display, _display_fields(label, result))
    _read_index(streams[KEYWORDS], label)
    _property_index(streams[PROPERTIES], label)
    return result, owners


def inspect(streams):
    """Require a measured 4:1 Detail owner layout and its matching title and display."""
    return _inspect(streams)[0]


def rewrite_streams(streams, label):
    """Return four fixed-length expanded stream changes after guarded A/B readback."""
    _require(label in LETTER_ADVANCE, "Only measured Detail labels A and B are supported")
    current, owners = _inspect(streams)
    before = current.label
    if before == label:
        return {}
    properties = streams[PROPERTIES]
    beg, end = _property_index(properties, before)
    old_view, new_view = (b"@" + _view(value).encode() + b"@" + SHEET.encode() for value in (before, label))
    edited = {
        DEFINITION: _replace(streams[DEFINITION], _definition_fields(before, owners), _definition_fields(label, owners)),
        DISPLAY: _replace(streams[DISPLAY], _display_fields(before, current), _display_fields(label, current)),
        KEYWORDS: streams[KEYWORDS].replace(_name_token(before), _name_token(label)),
        PROPERTIES: properties[:beg] + properties[beg:end].replace(old_view, new_view) + properties[end:],
    }
    result = inspect({**streams, **edited})
    _require(result == DetailLabel(label, current.parent_x, current.child_x, current.child_label_center_x),
             "Detail label edit changed its parent or child placement")
    return edited


def rewrite(payload, label, *, codec=None):
    """Repack the controlled drawing and reread every archive member."""
    if codec is None:
        codec = run_path(str(CODEC))
    archive = codec["parse_archive"](payload)
    streams = {key: row.expanded for key, row in archive.streams.items()}
    changed = rewrite_streams(streams, label)
    if not changed:
        return payload
    output = codec["rewrite_archive"](archive, changed, relocate=True)
    checked = codec["parse_archive"](output)
    _require(checked.streams.keys() == archive.streams.keys(), "Detail archive member inventory changed")
    for name, old in archive.streams.items():
        new = checked.streams[name]
        _require(new.expanded == changed.get(name, old.expanded), f"Invalid Detail archive member {name}")
        if name not in changed:
            _require(payload[old.payload:old.end] == output[new.payload:new.end], f"Packed member {name} changed")
    return output
