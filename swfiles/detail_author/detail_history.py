# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the measured Detail creation history, header and view index."""

from dataclasses import dataclass
from math import hypot, isclose
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import Element, ParseError, fromstring, tostring


DEFINITION = "Contents/Definition"
HEADER = "Header2"
KEYWORDS = "swXmlContents/KeyWords"
HEADER_START = 53
DRAW_ID = 0x6AD70B25
MODEL = "FreeWorks-Drawing-Cylinder-R10"
FRONT = "Front XY"
CHILD = "Detail View A (4 : 1)"
NEXT_FRONT_ID = 16
NEXT_DETAIL_ID = 24
CREATED = (
    (17, "Detail Folder3"), (18, "Detail Circle1"), (19, "Drawing View1"),
    (20, "Plane4"), (21, "Sketch4"), (22, "Plane5"), (23, "Sketch5"),
)
# The exact first native R16 crop outline supplies the new sheet aggregate.
CHILD_OUTLINE = (.17861528605405638, .03905660313228199, .26381528537451493, .12425653972486088)
FRONT_AGGREGATE = (.12275, .081625, 0, .14695, .105825, 0, .09855, .057425, 0, .034223968209428905)
EARLY_ALIASES = (0x8005, 0x800A, 0x800C, 0x800A, 0x800C, 0x800A, 0x800C, 0x800A, 0x800C,
                 0x800C, *((0x800A, 0x800C) * 10))
LATE_ALIASES = (0x802F, 0x802D, 0x802F, 0x802F, 0x8008)


@dataclass(frozen=True)
class HeaderDraft:
    definition_prefix: bytes
    header2: bytes
    source_body_at: int
    history_insert_at: int
    history_bytes: int
    new_aliases: tuple[int, ...]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wide(value):
    text = value.encode("utf-16le")
    require(len(text) // 2 < 255, "Expected a short native wide string")
    return b"\xff\xfe\xff" + bytes((len(text) // 2,)) + text


def class_tag(name):
    text = name.encode("ascii")
    return b"\xff\xff\x01\x00" + pack("<H", len(text)) + text


def anchor(data, token):
    require(data.count(token) == 1, f"Unqualified native anchor {token.hex()}")
    return data.index(token)


def creation_records(stamp):
    require(isinstance(stamp, int) and 0 < stamp < 2**32, "Expected a native unsigned creation stamp")
    entries = bytearray()
    aliases = []
    for number, name in CREATED:
        aliases.extend((len(entries), len(entries) + 4))
        entries.extend(pack("<4H2I", 0x800A, 1, 0x800C, 0, 1, stamp))
        entries.extend(wide("Created") + pack("<I", number) + wide(name))
    require(len(entries) == 428, "Native Detail history size changed")
    return bytes(entries), tuple(aliases)


def derive_header2(shared_header, aliases):
    """Translate the qualified Definition class aliases to Header2's map."""
    result = bytearray(shared_header)
    for offset in aliases:
        value, = unpack_from("<H", result, offset)
        require(0x8002 <= value <= 0x80FF, f"Invalid header class alias at {offset}")
        pack_into("<H", result, offset, value - 2)
    return bytes(result)


def read_front_header(definition, header2):
    # The counted model path and drawing title make the header variable length.
    # The shared Definition copy and exact alias map identify this layout.
    require(160 <= len(header2) <= 4096, "Unexpected Front Header2 size")
    start, end = HEADER_START, HEADER_START + len(header2)
    shared = definition[start:end]
    require(len(shared) == len(header2) and shared.startswith(class_tag("moHeader_c")) and
            definition.startswith(class_tag("moDrawing_c"), 36), "Unqualified native drawing header envelope")
    aliases = tuple(i for i, (left, right) in enumerate(zip(shared, header2, strict=True)) if left != right)
    values = tuple(unpack_from("<H", shared, at)[0] for at in aliases)
    require(values == EARLY_ALIASES + LATE_ALIASES and derive_header2(shared, aliases) == header2,
            "Unqualified Header2 alias table")
    return shared, aliases, end


def expand_front_header(definition, header2, *, creation_stamp, save_stamp=None):
    """Produce a typed header prerequisite, leaving the Definition body to its author."""
    shared, aliases, body_at = read_front_header(definition, header2)
    rows, new_aliases = creation_records(creation_stamp)
    if save_stamp is None:
        save_stamp = creation_stamp
    require(isinstance(save_stamp, int) and 0 < save_stamp < 2**32, "Expected a native unsigned save stamp")
    line = bytearray(shared)
    trailer = anchor(line, pack("<II", DRAW_ID + 1, NEXT_FRONT_ID))
    require(aliases[-6] < trailer < aliases[-5], "Unexpected Front history trailer location")
    count = anchor(line, class_tag("suObList") + pack("<H", 15)) + len(class_tag("suObList"))
    require(count < trailer, "Unexpected native object-list count location")
    pack_into("<H", line, count, 15 + len(CREATED))
    pack_into("<I", line, trailer + 4, NEXT_DETAIL_ID)

    post_model_count = aliases[-4] - 36
    require(unpack_from("<I", line, post_model_count)[0] == 1, "Unqualified native model/view bookkeeping count")
    pack_into("<I", line, post_model_count, 2)
    for offset in aliases[-5:-1]:
        value, = unpack_from("<H", line, offset)
        pack_into("<H", line, offset, value + len(new_aliases))

    save_marker = pack("<I", DRAW_ID) + wide("") * 3 + b"\x00\x08"
    save_at = anchor(line, save_marker) + len(save_marker)
    require(unpack_from("<I", line, save_at + 4)[0] == 1, "Unqualified native save stamp record")
    pack_into("<I", line, save_at, save_stamp)

    aggregate_at = len(line) - 160
    old = unpack_from("<10d", line, aggregate_at)
    require(all(isclose(a, b, abs_tol=1e-12, rel_tol=0) for a, b in zip(old, FRONT_AGGREGATE, strict=True)),
            "Unexpected Front aggregate geometry")
    left, bottom, right, top = CHILD_OUTLINE
    left, bottom, right, top = min(left, old[6]), min(bottom, old[7]), max(right, old[3]), max(top, old[4])
    pack_into("<10d", line, aggregate_at, (left + right) / 2, (bottom + top) / 2, 0,
              right, top, 0, left, bottom, 0, hypot(right - left, top - bottom) / 2)
    line[trailer:trailer] = rows
    relocated = tuple(offset if offset < trailer else offset + len(rows) for offset in aliases)
    additions = tuple(trailer + offset for offset in new_aliases)
    final_aliases = tuple(sorted(relocated + additions))
    return HeaderDraft(definition[:HEADER_START] + bytes(line), derive_header2(line, final_aliases),
                       body_at, HEADER_START + trailer, len(rows), final_aliases)


def expand_front_keywords(source):
    """Build the matching view history index from one eligible Front index."""
    require(source.startswith(b"\x86<?xml") and len(source) < 100000 and b"<!" not in source,
            "Unqualified native Front Keywords XML")
    try:
        root = fromstring(source[1:])
    except (ParseError, UnicodeError) as exc:
        raise ValueError("Invalid native Front Keywords XML") from exc
    sheets = root.findall("./Sheet")
    require(root.tag == "Keywords" and root.get("id") == str(DRAW_ID) and len(sheets) == 1,
            "Expected the measured native drawing identity and one sheet")
    sheet, = sheets
    require(sheet.get("Name") == "CheckA4" and sheet.get("id") == "4" and sheet.findtext("PaperSize") == "A4" and
            sheet.findtext("ScaleNumerator") == "2.000000" and sheet.findtext("ScaleDenominator") == "1.000000",
            "Expected the measured 2:1 A4 sheet")
    for owner in (root, sheet):
        views = owner.findall("./View")
        require(len(views) == 1 and views[0].attrib == {"id": "0", "Name": FRONT, "Description": "Default"} and
                (views[0].text or "").casefold() == (MODEL + ".SLDPRT").casefold(),
                "Expected one measured Front view and model link")
        front, = views
        child = Element("View", {**front.attrib, "Name": CHILD})
        child.text = front.text
        owner.insert(list(owner).index(front) + 1, child)

    existing = {item.get("id") for item in root if item.tag in {"Feature", "Sketch", "Reference"}}
    require(existing == {"-1", *(str(i) for i in range(1, 16) if i != 4 and i != 11)},
            "Unexpected native Front feature IDs")
    original_ref = root.find('./Reference[@id="9"]')
    require(original_ref is not None and original_ref.get("Name") == MODEL + "-1", "Missing native Front component")
    additions = (
        Element("Feature", id="17", Name="Detail Folder3", Type="Detail Folder"),
        Element("Feature", id="18", Name="Detail Circle1", Type="Detail Circle"),
        Element("Feature", id="20", Name="Plane4", Type="Plane"),
        Element("Feature", id="22", Name="Plane5", Type="Plane"),
        Element("Sketch", id="21", Name="Sketch4", Type="Sketch"),
        Element("Sketch", id="23", Name="Sketch5", Type="Sketch"),
        Element("Reference", {**original_ref.attrib, "id": "16", "Name": MODEL + "-2"}),
        Element("Note"),
    )
    for item in additions:
        peers = root.findall("./" + item.tag)
        root.insert(list(root).index(peers[-1]) + 1, item)
    return b"\x86" + tostring(root, encoding="utf-8", xml_declaration=True) + b"\r\n"
