# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bounded child-X edit of two measured 4:1 native Detail A/B layouts."""

from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isclose, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree import ElementTree


DEFINITION = "Contents/Definition"
HEADER = "Header2"
DISPLAY = "Contents/DisplayLists"
KEYWORDS = "swXmlContents/KeyWords"
PROPERTIES = "docProps/ISolidWorksInformation.xml"
HISTORY = "_MO_VERSION_17000/History"
CODEC = Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"
STOCK_SHA = "6b022de65f82c679f05f48d6d53a6496f36f1a5b572291d504600a7a559d1a7a"
MODEL_SHA = "4cd43bd07f6727fb28b8f3f7be59cb97cf6815fe929eb1fe9b276421d3995175"
MODEL = "FreeWorks-Drawing-Cylinder-R10.SLDPRT"
START = .18921528239130653
END = .20659028239130653
VIEW_Y = .0816565621153457
SCALE = 4.
LABEL_PAPER_Y = .03972160313228199
PAPER_X = .22121528571428561
TITLE_X = {"A": .2115319533083012, "B": .21191841119857335}
SUBTITLE_X = .20893125830175185
OUTER_BOTTOM, OUTER_TOP = .03905660313228199, .12425653972486088
CLASS_TAG = bytes.fromhex("ffff0100")
AGGREGATE = {DEFINITION: 2454, HEADER: 2401}
ATTACH_LOCAL = (17951, 20686)
ATTACH_PAPER = (17975, 18202, 20630, 20662)
INVERSE_X = (22702, 23430)
DETAIL_X = (22653, 24720, 24885)
OUTLINE_X = (24821, 24837, 24853, 24869, 25518, 25534)
OUTLINE_AT_START = (.17861528605405638, .26381528537451493, .1828152860540564,
                    .25961528537451495, .14921528239130652, .22921528239130654)
DISPLAY_X = (6226, 6520, 6769, 6806, 6822, 6838, 6854, 7153)
CLASSES = (
    (16106, "moDetailCircle_c"),
    (17493, "moDetailView"),
    (17754, "moDetailViewLabel_c"),
    (17925, "moLabelAttachPoint_c"),
    (18486, "moTextDataLabel_c"),
    (25198, "moCompDetailCircle_c"),
)

# Require each local owner and its surrounding bytes at the measured offsets.
# The 35 writable f64s are checked separately after these static guards.
# The aggregate mask also covers one native no-edit resave flag per mirror.
OWNER_RECORDS = {
    DEFINITION: (
        (2446, 2542, "drawing aggregate", (2534,),
         "5b2399015259f74c55bb9fa713961bacc0bc5a43f1aeaae4dc3c0d51810680ef"),
        (16106, 17493, "parent crop", (),
         "7675ad28d989fff16bd1c1d4217f228cd6390607c7459e33a61307bd587e5694",
         "89926473cb56dbcaccb69db15ebb781b25c29c8aa4a726292bf422fb9ef8ae7d"),
        (17493, 18000, "view and label attachment", (),
         "d614268e779e363cdcbd1d060074878d68152dfa20e41170f4ab08c3eaf5e9a6"),
        (18186, 18234, "paper attachment", (),
         "0350332ea0c88667c0cc078668b6052fbac6992c43ed9c0da85ed70d955cb2a2"),
        (18334, 19315, "label records", (),
         "d8736c2e6165df464fe85aca9aa756ae6a287721f204f04c0f0f5c771d123d28",
         "fff4e0232a8a7e59813e47052e3756a0d37c25180c75a6d741c860eb4f3da3e9"),
        (20614, 20726, "paired attachments", (),
         "8c6d7f955adf87bd30d70a8c0aefc725349ad0162cdac50882c747e855344b91"),
        (21360, 21425, "label template", (),
         "59033bfa3a1508a4e904b27fc06b243657b813f712b2af118507979425a67aea",
         "7295f20e8871dd26935f564794ab6445fb6fa891553da07914c7f4153d40502e"),
        (22637, 22742, "component placement", (),
         "071114abb3286b368d6d11640bf5b0f43d3066417ff973083130b1f200628296"),
        (23414, 23462, "inverse component placement", (),
         "9a2b72d643430f4ae56237f76e9a2b4716557e5a61de9d605a077e7bf961cabc"),
        (24704, 24925, "view transform and projected bounds", (),
         "79c50a77341233b16924b265ab5ed3af3ef822b0a1730906f39ee851498d1145"),
        (25198, 25238, "projected circle owner", (),
         "1ee925a842307593dd3a494a7fe584bc89e761d4152ff47483ae45241fb317b0"),
        (25502, 25566, "projected circle bounds", (),
         "9d78c1926dd9ab5a64922f67f3ab8abf3e09bb2a1be74918270bbefe2b41592c"),
    ),
    HEADER: (
        (2393, 2489, "header aggregate", (2481,),
         "5b2399015259f74c55bb9fa713961bacc0bc5a43f1aeaae4dc3c0d51810680ef"),
    ),
    DISPLAY: (
        (4297, 4420, "parent glyph", (),
         "93403193fc90ea508c47aee5e4911a87195f8019a3276cf0b250208140741603",
         "f5a98a16b38dfb7295c32a5d8e688dae87227fe6f5445ac5052ff9982fc9d93d"),
        (6170, 7190, "child display", (),
         "65cec8e3e2f67b0d15c056082f34bb6a94455775d91e419ea53c965057a694be",
         "eb5e7c02d6f27360afa1ea5ae3baaf492eaf10e112247a2070244055a48e743e"),
    ),
}


@dataclass(frozen=True)
class DetailLayout:
    definition_shift: int
    aggregate_shift: int

    def offset(self, stream, position):
        if stream == HEADER or (stream == DEFINITION and position < 16106):
            return position + self.aggregate_shift
        if stream == DEFINITION:
            return position + self.definition_shift
        return position


LAYOUTS = {
    (49538, 2561, 7305): DetailLayout(definition_shift=0, aggregate_shift=0),
    (49448, 2589, 7305): DetailLayout(definition_shift=42, aggregate_shift=28),
}


def require(test, message):
    if not test:
        raise ValueError(message)


def close(left, right):
    return isclose(left, right, rel_tol=0., abs_tol=1e-12)


def doubles(payload, offset, count=1):
    require(0 <= offset <= len(payload) - 8 * count, "Detail operand outside its record")
    return unpack_from(f"<{count}d", payload, offset)


def expect(payload, offset, *values):
    require(all(close(a, b) for a, b in zip(doubles(payload, offset, len(values)), values, strict=True)),
            f"Inconsistent Detail operands at byte {offset}")


def detail_layout(members):
    require({DEFINITION, HEADER, DISPLAY} <= members.keys(), "Incomplete native Detail records")
    lengths = tuple(len(members[name]) for name in (DEFINITION, HEADER, DISPLAY))
    require(lengths in LAYOUTS, "Unqualified native Detail record lengths")
    return LAYOUTS[lengths]


def detail_label(definition, layout):
    start = layout.offset(DEFINITION, 16305)
    require(definition[start:start + 4] == b"\xff\xfe\xff\x01" and
            definition[start + 4:start + 6] in (b"A\0", b"B\0"), "Expected a measured Detail A or B label")
    return chr(definition[start + 4])


def xml_root(xml):
    require(len(xml) < 100_000 and xml.startswith(b"<?xml") and b"<!" not in xml,
            "Unqualified Detail XML format")
    try:
        return ElementTree.fromstring(xml)
    except (ElementTree.ParseError, UnicodeError) as exc:
        raise ValueError("Invalid native Detail XML") from exc


def verify_binding(members, label):
    keyword_xml = members[KEYWORDS]
    require(keyword_xml.startswith(b"\x86<?xml"), "Unqualified Detail Keywords format")
    root = xml_root(keyword_xml[1:])
    sheets = root.findall("./Sheet")
    require(root.tag == "Keywords" and len(sheets) == 1, "Expected a single native Detail sheet")
    sheet, = sheets
    require(sheet.get("Name") == "CheckA4" and sheet.get("id") == "4" and
            sheet.findtext("PaperSize") == "A4" and sheet.findtext("ScaleNumerator") == "2.000000" and
            sheet.findtext("ScaleDenominator") == "1.000000", "Unqualified Detail sheet")
    require(len(root.findall('./Feature[@id="18"][@Name="Detail Circle1"][@Type="Detail Circle"]')) == 1,
            "Expected native Detail Circle1 owner ID 18")
    view_name = f"Detail View {label} (4 : 1)"
    for owner in (root, sheet):
        views = owner.findall("./View")
        require(len(views) == 2 and {row.get("Name") for row in views} == {"Front XY", view_name} and
                all(row.get("id") == "0" and row.get("Description") == "Default" and
                    (row.text or "").casefold() == MODEL.casefold() for row in views),
                "Unqualified Detail model bindings")

    properties = xml_root(members[PROPERTIES])
    model_bindings = properties.findall(
        './propertySection/property[@name="SW-Config-Model-View-Sheet-List"][@pid="30"]/{*}lpstr'
    )
    require(len(model_bindings) == 1, "Expected one native Detail model/view/sheet binding")
    fields = (model_bindings[0].text or "").split("@")
    require(len(fields) == 12 and fields[:4] == ["2:", "", "Default", "0"] and
            fields[5:9] == ["Front XY", "CheckA4", "Default", "0"] and
            fields[10:] == [view_name, "CheckA4"] and fields[4] == fields[9] and
            fields[4].replace("\\", "/").rsplit("/", 1)[-1].casefold() == MODEL.casefold(),
            "Unqualified Detail and parent model paths")


def verify_owners(members, label, fields, layout):
    for stream, records in OWNER_RECORDS.items():
        covered = set()
        for start, end, name, save_flags, *digests in records:
            shift = layout.offset(stream, start) - start
            start, end = start + shift, end + shift
            block = bytearray(members[stream][start:end])
            for flag in save_flags:
                block[flag + shift - start] = 0
            for offset in fields[stream]:
                if start <= offset and offset + 8 <= end:
                    block[offset - start:offset - start + 8] = b"\0" * 8
                    covered.add(offset)
            expected = digests[-1] if label == "B" else digests[0]
            require(sha256(block).hexdigest() == expected, f"Unqualified Detail {name} record")
        require(covered == fields[stream].keys(), f"Detail operands lack an owner in {stream}")


def verify_geometry(members, x=None, *, moved=None):
    require({DEFINITION, HEADER, DISPLAY, KEYWORDS, PROPERTIES, HISTORY} <= members.keys(),
            "Incomplete native Detail drawing")
    definition = members[DEFINITION]
    layout = detail_layout(members)
    for offset, name in CLASSES:
        encoded = CLASS_TAG + pack("<H", len(name)) + name.encode("ascii")
        require(definition.count(encoded) == 1 and definition.startswith(encoded, layout.offset(DEFINITION, offset)),
                f"Unqualified native Detail class {name}")
    source_x, = doubles(definition, layout.offset(DEFINITION, DETAIL_X[0]))
    require(START - 1e-12 <= source_x <= END + 1e-12, "Source Detail X is outside the measured interval")
    require(x is None or close(source_x, x), "Unexpected Detail child position")
    label = detail_label(definition, layout)
    verify_binding(members, label)

    offsets = operands(members, source_x)
    verify_owners(members, label, offsets, layout)
    local_offsets = [layout.offset(DEFINITION, offset) for offset in ATTACH_LOCAL]
    local_fields = {offset + step for offset in local_offsets for step in (0, 8, 16)}
    for stream, fields in offsets.items():
        for offset, value in fields.items():
            if stream != DEFINITION or offset not in local_fields:
                expect(members[stream], offset, value)

    paper_x, = doubles(definition, layout.offset(DEFINITION, ATTACH_PAPER[0]))
    local = view_local_attachment(paper_x, source_x)
    paper_style = (paper_x, .06919657142857144, 0.)
    attachment = doubles(definition, local_offsets[0], 3)
    is_local = all(close(actual, expected) for actual, expected in zip(attachment, local, strict=True))
    require(moved is None or is_local == moved, "Unexpected Detail label attachment coordinates")
    require(is_local or close(source_x, START), "Unmoved Detail label attachment on a moved view")
    for offset in local_offsets:
        expect(definition, offset, *(local if is_local else paper_style))
    return source_x, label


def view_local_attachment(paper_x, x):
    return (paper_x - x) / SCALE, (LABEL_PAPER_Y - VIEW_Y) / SCALE, .030 / SCALE


def operands(stock, x):
    """Calculate the same placement from the measured baseline on every edit."""
    shift = x - START
    layout = detail_layout(stock)
    label = detail_label(stock[DEFINITION], layout)
    paper_x = PAPER_X + shift
    outline = [value + shift for value in OUTLINE_AT_START]
    right = outline[1]
    local = view_local_attachment(paper_x, x)
    fields = {DEFINITION: {}, HEADER: {}, DISPLAY: {}}
    for stream, offset in AGGREGATE.items():
        fields[stream].update({
            offset: (.09855 + right) / 2,
            offset + 24: right,
            offset + 72: hypot(right - .09855, OUTER_TOP - OUTER_BOTTOM) / 2,
        })
    fields[DEFINITION].update((offset, paper_x) for offset in ATTACH_PAPER)
    for offset in ATTACH_LOCAL:
        fields[DEFINITION].update((offset + i * 8, value) for i, value in enumerate(local))
    fields[DEFINITION].update((offset, x) for offset in DETAIL_X)
    fields[DEFINITION].update((offset, -x / SCALE) for offset in INVERSE_X)
    fields[DEFINITION].update(zip(OUTLINE_X, outline, strict=True))
    display_x = (TITLE_X[label] + shift, SUBTITLE_X + shift, x, *outline[:4], x)
    fields[DISPLAY].update(zip(DISPLAY_X, display_x, strict=True))
    return {stream: {layout.offset(stream, offset): value for offset, value in entries.items()}
            for stream, entries in fields.items()}


def rewrite(raw, x_mm, *, codec=None):
    """Return a scratch qualified Detail X candidate; no native application required."""
    require(isfinite(x_mm) and START * 1000 <= x_mm <= END * 1000,
            "Detail X is outside the same-fixture measured interval")
    x = x_mm / 1000
    if codec is None:
        codec = run_path(str(CODEC))
    archive = codec["parse_archive"](raw)
    original = {name: entry.expanded for name, entry in archive.streams.items()}
    source_x, label = verify_geometry(original)
    if close(x, source_x):
        return raw
    fields = operands(original, x)
    changed = {}
    for stream, entries in fields.items():
        data = bytearray(original[stream])
        for offset, value in entries.items():
            pack_into("<d", data, offset, value)
        changed[stream] = bytes(data)
    require(verify_geometry({**original, **changed}, x, moved=True)[1] == label, "Detail label changed")
    result = codec["rewrite_archive"](archive, changed, relocate=True)
    output = codec["parse_archive"](result)
    require(archive.streams.keys() == output.streams.keys(), "Detail archive inventory changed")
    for name, entry in output.streams.items():
        old = archive.streams[name]
        require(entry.expanded == changed.get(name, original[name]), f"Detail stream {name} changed unexpectedly")
        if name not in changed:
            require(result[entry.payload:entry.end] == raw[old.payload:old.end],
                    f"Packed Detail stream {name} changed unexpectedly")
    require(verify_geometry({name: entry.expanded for name, entry in output.streams.items()}, x, moved=True)[1] == label,
            "Repacked Detail label changed")
    return result
