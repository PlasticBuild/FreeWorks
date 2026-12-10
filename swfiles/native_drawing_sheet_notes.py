# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the verified plain, left-aligned notes on the two physical sheets."""

from collections import defaultdict, deque
from dataclasses import dataclass, replace
from itertools import accumulate
from math import hypot, isclose, isfinite
from re import sub
from struct import pack, pack_into, unpack_from

from . import native_drawing_sheet_positions as drawing
from .native_drawing_sheets import _sheet_ranges, model_roster, read_sheets


ADVANCES = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    710, 551, 780, 714, 515, 465, 837, 656, 217, 463, 567, 443, 882,
    710, 834, 568, 836, 583, 478, 409, 629, 674, 922, 585, 568, 461), strict=True))
ADVANCES.update(zip("abcdefghijklmnopqrstuvwxyz", (
    656, 655, 621, 658, 624, 301, 646, 585, 192, 195, 482, 192, 900,
    585, 629, 655, 655, 289, 373, 325, 584, 532, 798, 461, 515, 408), strict=True))
ADVANCES.update(dict.fromkeys("0123456789", 532))
ADVANCES.update({" ": 266, ":": 266, "!": 283, "-": 319, ".": 266, ",": 266, "/": 420})
ADVANCES.update({"?": 567, "+": 582, "_": 480, "(": 354, ")": 354, "[": 337, "]": 337})
FONT = bytes.fromhex("47 4c 94 3b 42 60 65 3b 98 70 86 3a")
BASELINE = 0.004525694530457258
STRING = b"\xff\xfe\xff"
GLYPH_TAG = 0x80ae
DISTINCT_GLYPH_TAG = 0x80b1
require = drawing.require

# These operands were measured in independent growth and shrink saves. Offsets
# are local to the first note end, second glyph-array end, or second note end.
FIRST_MIDDLE = {
    0xbd: (558, 1535, 1797, 2951), 0xbf: (556, 1533, 1716, 6968), 0xc8: (1911,),
    0xcc: (1240,), 0xcf: (6944,), 0xd9: (3350,), 0xe5: (2437, 2457, 2477),
    0xf2: (4622,), 0xf6: (6938,), 0xfd: (6481,), 0x100: (6942,), 0x10a: (8855,),
    0x114: (9110, 9258), 0x80b8: (2901,), 0x80ba: (3454,), 0x80c5: (1907,),
    0x80e3: (2435, 2455, 2475), 0x80e7: (2451, 2471),
}
FIRST_AFTER_GLYPHS = {0x116: (40,), 0x80b8: (225,)}
FIRST_TAIL = {
    0xe5: (1714, 1738, 1758, 1778, 26808, 26832, 26852, 26872),
    0x108: (26151,), 0x10d: (6859,), 0x114: (6911,), 0x80b8: (2202,),
    0x80ba: (38, 2731), 0x80bc: (206,), 0x80c1: (483,), 0x80c3: (491,),
    0x80c5: (493, 1577), 0x80c7: (497,), 0x80c9: (501,), 0x80cb: (507,), 0x80ce: (616,),
    0x80d1: (1304,), 0x80d3: (1312,), 0x80d5: (1396,), 0x80d8: (1452,),
    0x80da: (1573,), 0x80dc: (1575,), 0x80df: (1668, 26762), 0x80e1: (1708, 26802),
    0x80e3: (1712, 1736, 1756, 1776, 26806, 26830, 26850, 26870),
    0x80e7: (1732, 1752, 1772, 26826, 26846, 26866), 0x80ef: (2625,), 0x80f4: (3102,),
}
BOTH_TAIL = {
    0x12b: (489, 1310, 1506, 2252), 0x12d: (487, 1308, 1448, 6220), 0x132: (1581,),
    0x134: (1043,), 0x136: (6196,), 0x13c: (2627,), 0x14c: (3874,),
    0x14f: (6190,), 0x156: (5733,), 0x159: (6194,), 0x178: (25990,),
    0x816c: tuple(range(24516, 25637, 140)), 0x8191: (27137, 27190, 27279, 27344, 27413, 27466),
}
MODEL_REFERENCES = (26808, 26832, 26852, 26872)
EXPANDED_REFERENCE_SIZE = 77


@dataclass(frozen=True)
class Record:
    text: str
    center: tuple[float, float]
    start: int
    second: int
    glyph: int
    glyph_end: int
    size: int
    display: int
    origin: tuple[float, float]
    vector_z: float
    glyph_tag: int = GLYPH_TAG


def _widths(text):
    require(3 <= len(text) <= 43 and text == text.strip() and all(char in ADVANCES for char in text),
            "Use 3–43 measured plain-text characters in the sheet note")
    return tuple(ADVANCES[char] * 7 / 1440000 for char in text)


def _float32(value):
    return unpack_from("<f", pack("<f", value))[0]


def _glyphs(text, advances, glyph_tag=GLYPH_TAG):
    font, ascent, descent = unpack_from("<3f", FONT)
    fields = bytearray()
    for index, (char, advance, position) in enumerate(
            zip(text[:-1], advances[1:], accumulate(advances[:-1]), strict=True), 1):
        fields.extend(pack("<HHII4f6xf2x", ord(char), glyph_tag, index, index, font, advance,
                           ascent, descent, position))
    fields.extend(pack("<H", ord(text[-1])))
    return fields


def _close(a, b, tolerance=1e-12):
    return isclose(a, b, rel_tol=0, abs_tol=tolerance)


def _inspect(streams, layout):
    definition, display = (streams[label] for label in (drawing.DEFINITION, drawing.DISPLAY))
    require(tuple(sheet.name for sheet in layout.sheets) == ("FreeWorks-Sheet", "Inspection")
            and all(len(sheet.notes) == len(sheet.views) == 1 for sheet in layout.sheets),
            "Expected one plain note and one view on both physical sheets")
    _, ranges = _sheet_ranges(definition, streams["Header2"],
                              ((sheet.name, sheet.object_id) for sheet in layout.sheets))
    glyph_tag = DISTINCT_GLYPH_TAG if len(model_roster(layout)) == 2 else GLYPH_TAG
    records = {}
    display_growth = 0
    for index, (sheet, (lo, hi)) in enumerate(zip(layout.sheets, ranges, strict=True)):
        note, = sheet.notes
        text = note.text
        widths = _widths(text)
        token = drawing.counted(text)
        size = len(token)
        starts = drawing.positions(definition, token, lo, hi)
        cache = (3559, 4341)[index] + display_growth
        require(len(starts) == 2 and display.startswith(token, cache),
                "The sheet note text does not own the expected display record")
        start, second = starts
        glyph = start + size + (402, 322)[index]
        glyph_end = glyph + 40 * (len(text) - 1) + 2
        require(second - glyph_end == (693, 670)[index] and
                definition[glyph_end:second][-10:] == b"\0" * 10,
                "The sheet note glyph array has unexpected framing")
        # Native builds can round the float32 cumulative advance differently.
        expected = _glyphs(text, widths, glyph_tag)
        for p in range(glyph, glyph_end - 2, 40):
            source = definition[p:p + 40]
            i = p - glyph
            require(source[:34] == expected[i:i + 34] and source[38:] == expected[i + 38:i + 40] and
                    _close(unpack_from("<f", source, 34)[0], unpack_from("<f", expected, i + 34)[0], 2e-8),
                    "The native glyphs or measured font disagree with the note text")
        require(definition[glyph_end - 2:glyph_end] == expected[-2:], "The final glyph disagrees with the note")
        size_slot, count_slot, total_slot, width_slot = ((-234, -202, -194, -320), (-190, -182, -174, -240))[index]
        total, = unpack_from("<f", definition, glyph + total_slot)
        require(unpack_from("<H", definition, glyph + size_slot) == (len(text) + 1,) and
                unpack_from("<I", definition, glyph + count_slot) == (len(text) - 1,) and
                unpack_from("<d", definition, glyph + width_slot) == (total,) and
                _close(total, sum(widths), 2e-8) and
                definition[glyph - 24:glyph - 20] == pack("<f", widths[0]),
                "The native note dimensions or glyph counts disagree")

        end = cache + size
        require(unpack_from("<I", display, cache - 48) == (146 + 10 * len(text),)
                and display[cache - 44:cache - 40] == pack("<I", 18)
                and unpack_from("<HI", display, end) == (1, len(text)) and
                display[end + 6:end + 6 + 4 * len(text)] == pack(f"<{len(text)}f", *widths),
                "The native note search text and display advances disagree")
        x, y, z = drawing.ordinal(definition, start + size, 3)
        vx, vy, vz, length = drawing.ordinal(definition, second - 42, 4)
        dx, dy, dz = drawing.ordinal(display, cache - 40, 3)
        require(all(_close(a, b) for a, b in zip((x, y), (value / 1000 for value in note.center), strict=True))
                and _close(dx, x) and _close(y - dy, BASELINE) and _close(z, dz) and _close(z, 0)
                and _close(hypot(vx, vy, vz), 1) and isfinite(length) and length > 0,
                "The note anchors or alternate placement vector disagree")
        records[sheet.name] = Record(text, (x, y), start, second, glyph, glyph_end, size, cache,
                                     (x - vx * length, y - vy * length), z - vz * length, glyph_tag=glyph_tag)
        display_growth += 6 * (len(text) - (9, 10)[index])
    return records


def _indices(definition, at, fields, original, change, inserts=()):
    for index, positions in fields.items():
        for offset in positions:
            if offset in inserts:
                continue  # The inline model record replaced this two-byte reference.
            shift = (EXPANDED_REFERENCE_SIZE - 2) * sum(mark < offset for mark in inserts)
            slot = at + offset + shift
            # The four inline model records precede these late class IDs.
            expected = index + original + (len(inserts) if index >= 0x8191 else 0)
            require(unpack_from("<H", definition, slot) == (expected,),
                    "A downstream typed drawing reference differs from the measured layout")
            pack_into("<H", definition, slot, expected + change)


def _model_reference_inserts(definition, tail):
    length = len(definition) - tail
    if length == 30505:
        return ()
    extra = EXPANDED_REFERENCE_SIZE - 2
    require(length == 30505 + extra * len(MODEL_REFERENCES),
            "Unmeasured downstream model reference layout")
    extended = []
    for index, mark in enumerate(MODEL_REFERENCES):
        start = tail + mark + extra * index
        extended.append(definition[start:start + EXPANDED_REFERENCE_SIZE])
    exemplar = extended[0]
    require(all(block == exemplar for block in extended)
            and exemplar.startswith(b"\x42\x80\x45\0\x46\0\x02\0\0")
            and exemplar.count(drawing.counted("Default")) == 1,
            "The four inline model references do not match their measured class and configuration")
    return MODEL_REFERENCES


def _relocate(definition, records, targets):
    first, second = records.values()
    lengths = tuple(len(note.text) - base for note, base in zip((first, second), (9, 10), strict=True))
    changes = tuple(len(target) - len(note.text) for (target, _), note in
                    zip(targets, (first, second), strict=True))
    if changes == (0, 0):
        return
    require(first.glyph_tag == second.glyph_tag == GLYPH_TAG,
            "A drawing with two distinct parts currently needs same-length note text")
    tail = second.second + second.size
    inserts = _model_reference_inserts(definition, tail)
    # These references either follow the first glyph array alone or both.
    _indices(definition, first.second + first.size, FIRST_MIDDLE, lengths[0], changes[0])
    _indices(definition, second.glyph_end, FIRST_AFTER_GLYPHS, lengths[0], changes[0])
    _indices(definition, tail, FIRST_TAIL, lengths[0], changes[0], inserts)
    _indices(definition, tail, BOTH_TAIL, sum(lengths), sum(changes), inserts)
    late_start = tail + 27468 + (EXPANDED_REFERENCE_SIZE - 2) * len(inserts)
    property_index = 0x819b + sum(lengths) + len(inserts)
    late = drawing.positions(definition, pack("<H", property_index) + STRING, late_start)
    require(len(late) == 39, "The downstream drawing property reference roster changed")
    for offset in late:
        pack_into("<H", definition, offset, property_index + sum(changes))


def _patch_note(definition, display, index, record, text, center):
    widths = _widths(text)
    x, y = center
    require(all(isfinite(value) for value in center) and 0 < x and x + sum(widths) < .297 and
            BASELINE < y < .210, "Place the note completely inside the A4 sheet")
    if center != record.center:
        ox, oy = record.origin
        vector = x - ox, y - oy, -record.vector_z
        length = hypot(*vector)
        require(length > 1e-10, "Choose a note position away from its placement vector origin")
        pack_into("<3d", definition, record.start + record.size, x, y, 0.)
        pack_into("<4d", definition, record.second - 42, *(value / length for value in vector), length)
        pack_into("<3d", display, record.display - 40, x, y - BASELINE, 0.)
    if text == record.text:
        return
    glyph = record.glyph
    size_slot, count_slot, total_slot, width_slot = ((-234, -202, -194, -320), (-190, -182, -174, -240))[index]
    total = _float32(sum(widths))
    for fmt, offset, value in (
            ("H", size_slot, len(text) + 1), ("I", count_slot, len(text) - 1),
            ("f", total_slot, total), ("d", width_slot, total), ("f", -24, widths[0])):
        pack_into("<" + fmt, definition, glyph + offset, value)
    token = drawing.counted(text)
    definition[record.second:record.second + record.size] = token
    definition[glyph:record.glyph_end] = _glyphs(text, widths, record.glyph_tag)
    definition[record.start:record.start + record.size] = token
    # The native field grows by ten per glyph even though the encoded string
    # and advance array occupy only six more bytes.
    pack_into("<I", display, record.display - 48, 146 + 10 * len(text))
    end = record.display + record.size + 6 + 4 * len(record.text)
    display[record.display:end] = token + pack(f"<HI{len(text)}f", 1, len(text), *widths)


def rewrite(payload, changes):
    """Carry the note text and anchors while retaining the complete linked drawing."""
    from .native_drawing_sheet_model_edit import CACHES, _omit_previews

    codec = drawing.archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    streams = {name: record.expanded for name, record in archive.streams.items()}
    layout = read_sheets(streams)
    records = _inspect(streams, layout)
    require(changes.keys() <= records.keys(), "The note does not belong to a measured sheet")
    targets = tuple((changes[page][0], tuple(value / 1000 for value in changes[page][1]))
                    if page in changes else (record.text, record.center)
                    for page, record in records.items())
    definition, display = (bytearray(streams[label]) for label in (drawing.DEFINITION, drawing.DISPLAY))
    _relocate(definition, records, targets)
    updates = tuple(zip(records.values(), targets, strict=True))
    for index, (record, target) in reversed(tuple(enumerate(updates))):
        _patch_note(definition, display, index, record, *target)

    keywords = streams[drawing.KEYWORDS]
    replacements = defaultdict(deque)
    for record, (text, _) in zip(records.values(), targets, strict=True):
        old = f"<Note>{record.text}</Note>".encode("ascii")
        replacements[old].append(f"<Note>{text}</Note>".encode("ascii"))
    require(all(keywords.count(token) == len(values) for token, values in replacements.items()),
            "The searchable note copies differ from the physical sheet notes")
    # Search entries have no owner ID and can appear in native save order.
    # Physical ownership is validated through the definition and display.
    keywords = sub(rb"<Note>[^<]+</Note>",
                   lambda match: replacements[match[0]].popleft() if match[0] in replacements else match[0], keywords)
    edited = {drawing.DEFINITION: bytes(definition), drawing.DISPLAY: bytes(display), drawing.KEYWORDS: keywords}
    candidate = parse(codec["rewrite_archive"](archive, edited, relocate=True))
    check = {name: record.expanded for name, record in candidate.streams.items()}
    actual = read_sheets(check)
    expected = replace(layout, sheets=tuple(
        replace(sheet, notes=(replace(sheet.notes[0], text=text, center=tuple(value * 1000 for value in xy)),))
        for sheet, (text, xy) in zip(layout.sheets, targets, strict=True)))
    require(check == streams | edited and actual == expected and len(_inspect(check, actual)) == len(records),
            "The native note rewrite changed other drawing content or failed readback")
    return _omit_previews(candidate, parse, names=CACHES - {"Contents/VBLists"})
