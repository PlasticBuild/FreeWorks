# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the measured SOLIDWORKS straight Section view along its paper X axis."""

from dataclasses import dataclass
from math import hypot, inf, isclose, isfinite, nextafter
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
import xml.etree.ElementTree as ET


DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
HEADER = "Header2"
KEYWORDS = "swXmlContents/KeyWords"
MODEL = "freeworks-drawing-cylinder-r10.sldprt"
VIEW_Y = .081625
LABEL_Y = .055874999999999994
SHEET_LEFT = .09855
SHEET_HIGH = .105825
SHEET_LOW = .057425
MODEL_LOW = .061625
MODEL_HIGH = .10162500000000001
MODEL_HALF_WIDTH = .015000000000000041
TRANSFORM_BACKSET = .014999999999999958
MARGIN = .0042
LABEL_LOCAL = (.005, (LABEL_Y-VIEW_Y)/2, .007499999999999993)
CLASS_TAG = bytes.fromhex("ffff0100")
UNICODE = bytes.fromhex("fffeff")
DISPLAY_X = (6494, 6815, 6852, 6868, 6884, 6900, 7199)
LABEL_HALF_WIDTH = {"A": .01445694360882044, "B": .01368402689695358}


@dataclass(frozen=True)
class SectionPosition:
    label: str
    x_m: float
    definition: tuple
    header: tuple
    display: tuple


def _require(condition, description):
    if not condition:
        raise ValueError(description)


def _unique(data, marker, description):
    _require(data.count(marker) == 1, f"Expected one {description}")
    return data.index(marker)


def _named_class(data, name):
    raw = name.encode("ascii")
    return _unique(data, CLASS_TAG + pack("<H", len(raw)) + raw, name)


def _counted(text):
    return UNICODE + bytes([len(text)]) + text.encode("utf-16le")


def _read(data, offset, count=1):
    _require(0 <= offset <= len(data)-8*count, "Section field is outside its native record")
    return unpack_from(f"<{count}d", data, offset)


def _near(left, right):
    return isclose(left, right, rel_tol=0., abs_tol=1e-12)


def _same(actual, expected):
    return len(actual) == len(expected) and all(_near(a, b) for a, b in zip(actual, expected, strict=True))


def _expect(data, offset, values):
    _require(_same(_read(data, offset, len(values)), values), f"Unexpected section value at offset {offset}")


def _profile(streams):
    _require({DEFINITION, HEADER, DISPLAY, KEYWORDS} <= streams.keys(), "Incomplete native section drawing")
    section_bodies = {name for name in streams if name.startswith(("SectionBodies/", "WeldBodies/"))}
    _require(section_bodies == {"SectionBodies/View-32", "WeldBodies/View-32"}
             and streams["WeldBodies/View-32"] == pack("<I", 1)
             and streams["SectionBodies/View-32"].startswith(bytes.fromhex("010000000100000001")),
             "Expected one section with native body and no weld bodies")
    _require("_MO_VERSION_17000/History" in streams, "Expected the measured native drawing version")
    xml = streams[KEYWORDS]
    _require(len(xml) < 100_000 and b"<!" not in xml, "Invalid drawing view index")
    if xml.startswith(b"\x86"):
        xml = xml[1:]
    try:
        model = ET.fromstring(xml)
    except (ET.ParseError, UnicodeError) as error:
        raise ValueError("Invalid native section drawing XML") from error
    sheets = model.findall(".//Sheet")
    _require(len(sheets) == 1, "Expected one measured drawing sheet")
    sheet, = sheets
    _require(sheet.get("Name") == "CheckA4" and sheet.findtext("PaperSize") == "A4"
             and sheet.findtext("ScaleNumerator") == "2.000000" and sheet.findtext("ScaleDenominator") == "1.000000",
             "Expected the measured 2:1 A4 section sheet")
    view_rows = sheet.findall("View")
    views = {node.get("Name"): (node.text or "").casefold() for node in view_rows}
    _require(len(view_rows) == len(views) == 2 and views.get("Front XY") == MODEL,
             "The measured Front XY view is missing or refers to a different model")
    section, = set(views) - {"Front XY"}
    _require(section in ("Section View A-A", "Section View B-B") and views[section] == MODEL,
             "The measured section child does not share Front's native part")
    return section[-1]


def _aggregate(data, x):
    trail = pack("<5d", SHEET_HIGH, 0., SHEET_LEFT, SHEET_LOW, 0.)
    # The first five values are identical in Header2 and Definition. The
    # computed radius can differ by one rounding bit in a native resave.
    right = _unique(data[:4500], trail, "drawing sheet aggregate bounds") - 8
    left = right-24
    _expect(data, left, ((SHEET_LEFT+x+.0192)/2, VIEW_Y, 0., x+.0192,
                         SHEET_HIGH, 0., SHEET_LEFT, SHEET_LOW, 0.,
                         hypot(x+.0192-SHEET_LEFT, SHEET_HIGH-SHEET_LOW)/2))
    return left, right, right+48


def _attach(data, own, copy, x):
    absolute = (x, LABEL_Y, 0.)
    direct, alias = _read(data, own, 6), _read(data, copy, 6)
    initial = _same(direct, absolute*2) and _same(alias, absolute*2)
    moved = _same(direct, LABEL_LOCAL+absolute) and _same(alias, absolute+LABEL_LOCAL)
    _require(initial or moved, "The section label's local and paper attachment records conflict")


def inspect(streams):
    """Read and verify the source section position, model binding and display frame."""
    label = _profile(streams)
    d, h, display = (streams[key] for key in (DEFINITION, HEADER, DISPLAY))
    section = _named_class(d, "moSection_c")
    cutline = _named_class(d, "moCompSectionLine_c")
    label_at = _named_class(d, "moSectionViewLabel_c")
    attachment = _named_class(d, "moLabelAttachPoint_c") + 26
    text = _named_class(d, "moTextDataLabel_c")
    embedded = _named_class(d, "moReferenceEmbedded_c")
    alignment = _named_class(d, "moDVAlign_c")
    _require(section < cutline and (label_at-cutline, attachment-label_at, text-attachment,
                                   embedded-text, alignment-embedded) == (467, 198, 491, 5179, 607),
             "The section child classes are outside the measured record order")
    x, y, zero = _read(d, embedded-108, 3)
    _require(isfinite(x) and .200 <= x <= .260 and _same((y, zero), (VIEW_Y, 0.)),
             "Expected a centered section in the measured A4 placement region")
    _expect(d, embedded-2700, (x, VIEW_Y))
    _expect(d, embedded-417, (x-.015, VIEW_Y, .01, 2.))
    _expect(d, embedded-417-9*8, (0., 0., -1., 0., 1., 0., 1., 0., 0.))
    _expect(d, embedded-172, (x-.0192, SHEET_LOW, x+.0192, SHEET_HIGH,
                              x-.015, MODEL_LOW, x+.015, MODEL_HIGH, x, VIEW_Y, 0., 2.))
    _expect(d, alignment+452, (x-.015, MODEL_LOW, x+.015, MODEL_HIGH))
    proxy, label_copy = attachment+1691, attachment+1659
    _attach(d, attachment, proxy, x)
    label_fields = (attachment+207, label_copy)
    _require(d[attachment+207-40:attachment+207] == _counted("<VLNAME> <VLLABEL>"),
             "The section label does not have the measured native formatting template")
    for at in label_fields:
        _expect(d, at, (x, LABEL_Y, 0.))
    _require(len(display) == 7351 and display[6534:6560] == _counted(f"SECTION {label}-{label}"),
             "The section display label and cached view bucket disagree")
    _expect(display, DISPLAY_X[0], (x-LABEL_HALF_WIDTH[label], .05134930546954274, 0.))
    _expect(display, DISPLAY_X[1], (x, VIEW_Y))
    _expect(display, DISPLAY_X[2], (x-.0192, SHEET_LOW, x+.0192, SHEET_HIGH,
                                    x-.015, MODEL_LOW, x+.015, MODEL_HIGH))
    _expect(display, DISPLAY_X[-1], (x, VIEW_Y))
    definition = (_aggregate(d, x), attachment, proxy, label_fields, embedded, alignment)
    return SectionPosition(label, x, definition, _aggregate(h, x), DISPLAY_X)


def _write(data, offset, *values):
    pack_into(f"<{len(values)}d", data, offset, *values)


def _write_aggregate(data, offsets, right):
    center_at, right_at, radius_at = offsets
    _write(data, center_at, (SHEET_LEFT+right)/2)
    _write(data, right_at, right)
    _write(data, radius_at, hypot(right-SHEET_LEFT, SHEET_HIGH-SHEET_LOW)/2)


def rewrite_streams(streams, x_mm):
    """Return only the three edited members, or an empty mapping on a no-op."""
    _require(isfinite(x_mm) and 200. <= x_mm <= 260., "Keep the section between X 200 and 260 mm")
    source = inspect(streams)
    new_x = x_mm/1000
    old_x = source.x_m
    if _near(new_x, old_x):
        return {}
    definition, header, display = (bytearray(streams[key]) for key in (DEFINITION, HEADER, DISPLAY))
    aggregate, attach, proxy, label_fields, embedded, alignment = source.definition
    # Measured binary64 half width and transform translation use slightly
    # different rounding. Recompute both from the new center on every edit.
    model_left, model_right = new_x-MODEL_HALF_WIDTH, new_x+MODEL_HALF_WIDTH
    left, right = model_left-MARGIN, model_right+MARGIN
    _write_aggregate(definition, aggregate, right)
    _write_aggregate(header, source.header, right)
    absolute = (nextafter(new_x, -inf), LABEL_Y, 0.)
    _write(definition, attach, *(LABEL_LOCAL+absolute))
    _write(definition, proxy, *(absolute+LABEL_LOCAL))
    for at in label_fields:
        _write(definition, at, absolute[0])
    for at in (embedded-2700, embedded-108):
        _write(definition, at, new_x)
    _write(definition, embedded-417, new_x-TRANSFORM_BACKSET)
    for at, value in ((embedded-172, left), (embedded-156, right), (embedded-140, model_left),
                      (embedded-124, model_right), (alignment+452, model_left), (alignment+468, model_right)):
        _write(definition, at, value)
    text_x = absolute[0] - LABEL_HALF_WIDTH[source.label]
    for at, value in zip(DISPLAY_X, (text_x, new_x, left, right, model_left, model_right, new_x), strict=True):
        _write(display, at, value)
    changed = dict(zip((DEFINITION, HEADER, DISPLAY), map(bytes, (definition, header, display)), strict=True))
    verified = inspect({**streams, **changed})
    _require(verified.label == source.label and _near(verified.x_m, new_x), "Section move failed native record readback")
    return changed


def rewrite(payload, x_mm, *, codec=None):
    """Rewrite a qualified standalone drawing without invoking a CAD process."""
    if codec is None:
        codec = run_path(str(Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"))
    archive = codec["parse_archive"](payload)
    members = {name: row.expanded for name, row in archive.streams.items()}
    updated = rewrite_streams(members, x_mm)
    if not updated:
        return payload
    output = codec["rewrite_archive"](archive, updated, relocate=True)
    checked = codec["parse_archive"](output)
    _require(checked.streams.keys() == archive.streams.keys(), "The section archive stream inventory changed")
    for name, original in archive.streams.items():
        current = checked.streams[name]
        _require(current.expanded == updated.get(name, original.expanded), f"Invalid section archive stream {name}")
        if name not in updated:
            _require(payload[original.payload:original.end] == output[current.payload:current.end],
                     f"The packed section carrier {name} changed")
    return output
