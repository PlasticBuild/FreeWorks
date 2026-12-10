"""Rebuild the plain-text note records in the measured native A4 drawing layout."""

from argparse import ArgumentParser
from itertools import accumulate
from pathlib import Path
import re
from runpy import run_path
from struct import pack, pack_into, unpack, unpack_from
import sys


HERE = Path(__file__).resolve().parent
ARCHIVE_MODULE = HERE.parent / "standalone-feature-writer.py"
NOTE_MODULE = HERE / "standalone-note.py"
if not NOTE_MODULE.is_file():
    NOTE_MODULE = HERE.parent / "drawing-oracle/standalone-note.py"
DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
KEYWORDS = "swXmlContents/KeyWords"
STRING_PREFIX = b"\xff\xfe\xff"
GLYPH_TAG = 0x8099
GLYPH_SIZE = 40
FONT_FIELDS = bytes.fromhex("47 4c 94 3b 42 60 65 3b 98 70 86 3a")
ADVANCE_UNITS = {
    "F": 465, "W": 922, "N": 710, "O": 834, "T": 409, "E": 515, ":": 266,
    **dict.fromkeys("0123456789", 532), "R": 583, "C": 780, "H": 656,
    "K": 567, " ": 266, "A": 710, "!": 283, "L": 443, "S": 478, "U": 629,
}

# Object references after the drawing's moAbsoluteView marker. Each value was
# checked against independently shortened and lengthened native saves.
REFERENCE_OFFSETS = {
    0x00AA: (322, 1299, 1482, 6734), 0x00A8: (324, 1301, 1563, 2717),
    0x00B7: (1006,), 0x80B0: (1673,), 0x00B3: (1677,),
    0x80CE: (2201, 2221, 2241, 27320, 27344, 27364, 27384),
    0x00D0: (2203, 2223, 2243, 27322, 27346, 27366, 27386),
    0x80D2: (2217, 2237, 27340, 27360, 27380),
    0x80A3: (2667,), 0x00C4: (3116,), 0x80A5: (3220,), 0x00DD: (4388,),
    0x00E8: (6247,), 0x00E1: (6704,), 0x00EB: (6708,), 0x00BA: (6710,),
    0x80FE: tuple(range(25030, 26151, 140)), 0x010A: (26504,),
    0x80CA: (27276,), 0x80CC: (27316,),
    0x8123: (27651, 27704, 27793, 27858, 27927, 27980),
}
LAST_REFERENCE = 0x812D


def require(condition, message):
    if not condition:
        raise ValueError(message)


def single(data, marker):
    require(data.count(marker) == 1, f"Expected a single {marker!r} marker")
    return data.index(marker)


def widths(text):
    require(3 <= len(text) <= 22 and text == text.strip()
            and all(char in ADVANCE_UNITS for char in text),
            "Expected 3–22 measured plain-text characters")
    return tuple(ADVANCE_UNITS[char] * 7 / 1440000 for char in text)


def encode_string(text):
    return STRING_PREFIX + bytes((len(text),)) + text.encode("utf-16-le")


def find_note(keywords):
    note = re.findall(rb"<Note>([ A-Z:0-9!]+)</Note>", keywords)
    require(len(note) == 1 and keywords.count(b"<Note>") == 1 and b">A4</PaperSize>" in keywords,
            "Expected one plain-text A4 drawing note")
    return note[0].decode("ascii")


def find_strings(data, text):
    record = encode_string(text)
    require(data.count(record) == 2, "Expected two complete native note strings")
    first = data.index(record) + 4
    second = data.index(record, first) + 4
    delta = len(text) - 9
    require(second - first == 1439 + 42 * delta, "Unexpected native note character-array size")
    return first, second


def glyph_table(text, advances):
    font_size, ascent, descent = unpack("<3f", FONT_FIELDS)
    glyphs = bytearray()
    for index, (char, advance, position) in enumerate(
            zip(text[:-1], advances[1:], accumulate(advances[:-1]), strict=True), 1):
        glyphs.extend(pack("<HHII4f6xf2x", ord(char), GLYPH_TAG, index, index,
                           font_size, advance, ascent, descent, position))
    glyphs.extend(pack("<H", ord(text[-1])))
    return glyphs


def rewrite_definition(data, old, new, advances):
    original = encode_string(old)
    replacement = encode_string(new)
    first, second = find_strings(data, old)
    delta = len(old) - 9
    absolute = single(data, b"moAbsoluteView")
    require(absolute - second == 252 + 2 * delta, "Unexpected layout following the note")
    glyph_start = first + 420 + 2 * delta
    glyph_end = glyph_start + GLYPH_SIZE * (len(old) - 1) + 2
    require(all(unpack_from("<H", data, glyph_start + GLYPH_SIZE * index)[0] == ord(char)
                for index, char in enumerate(old)), "Expected editable glyph records")
    anchor = unpack_from("<d", data, first + len(old.encode("utf-16-le")))[0]
    require(anchor + sum(advances) <= .297, "The note must fit on the A4 sheet")
    changed = bytearray(data)
    before_glyphs = first + 2 * delta
    require(unpack_from("<H", data, before_glyphs + 186)[0] == len(old) + 1
            and unpack_from("<I", data, before_glyphs + 218)[0] == len(old) - 1,
            "Unexpected glyph-array cardinality")
    sample = unpack_from("<f", pack("<f", sum(advances)))[0]
    for fmt, offset, value in (
        ("d",100,sample), ("H",186,len(new)+1), ("I",218,len(new)-1),
        ("f",226,sample), ("f",396,advances[0]),
    ):
        pack_into("<" + fmt, changed, before_glyphs + offset, value)
    growth = len(new) - len(old)
    for index, targets in REFERENCE_OFFSETS.items():
        for rel in targets:
            offset = absolute + rel
            require(offset + 2 <= len(data) and unpack_from("<H", data, offset)[0] == index + delta,
                    f"Unexpected downstream object reference at {rel}")
            pack_into("<H", changed, offset, index + delta + growth)
    # The names of late property records change their offsets between otherwise
    # identical saves. Their references include a following CString header.
    pattern = pack("<H", LAST_REFERENCE + delta) + STRING_PREFIX
    after = absolute + 27982
    offsets = [after + match.start() for match in re.finditer(re.escape(pattern), data[after:])]
    require(len(offsets) == 39, "Unexpected late property reference entries")
    for offset in offsets:
        pack_into("<H", changed, offset, LAST_REFERENCE + delta + growth)
    for start, stop, patch in (
        (second - 4, second - 4 + len(original), replacement),
        (glyph_start, glyph_end, glyph_table(new, advances)),
        (first - 4, first - 4 + len(original), replacement),
    ):
        changed[start:stop] = patch
    return bytes(changed)


def rewrite_display(data, old, new, advances):
    start = 3559
    string_end = start + 4 + 2 * len(old)
    require(data[start:start + 4] == STRING_PREFIX + bytes((len(old),))
            and len(data) == 5090 + 6 * (len(old) - 9),
            "Expected the measured note display record")
    require(unpack_from("<I", data, 3511)[0] == 236 + 6 * (len(old) - 9)
            and unpack_from("<HI", data, string_end) == (1, len(old)),
            "Unexpected note display sizes")
    changed = bytearray(data)
    pack_into("<I", changed, 3511, 236 + 6 * (len(new) - 9))
    changed[start:string_end + 6 + 4 * len(old)] = (
        encode_string(new) + pack("<HI", 1, len(new)) + pack(f"<{len(new)}f", *advances)
    )
    return bytes(changed)


def replacement_streams(definition, display, keywords, old, new):
    widths(old)
    advances = widths(new)
    return {
        DEFINITION: rewrite_definition(definition, old, new, advances),
        DISPLAY: rewrite_display(display, old, new, advances),
        KEYWORDS: keywords.replace(b"<Note>" + old.encode("ascii") + b"</Note>",
                                   b"<Note>" + new.encode("ascii") + b"</Note>"),
    }


def write(source, target, text):
    archive = run_path(str(ARCHIVE_MODULE))
    original = archive["read_archive"](source)
    data = {name: original.streams[name].expanded for name in (DEFINITION, DISPLAY, KEYWORDS)}
    old = find_note(data[KEYWORDS])
    replacements = replacement_streams(data[DEFINITION], data[DISPLAY], data[KEYWORDS], old, text)
    result = archive["rewrite_archive"](original, replacements, relocate=True)
    verified = archive["parse_archive"](result)
    require(all(verified.streams[name].expanded == payload for name, payload in replacements.items()),
            "The rewritten archive has different note content")
    with target.open("xb") as output:
        output.write(result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("text")
    args = parser.parse_args()
    guard = run_path(str(NOTE_MODULE))["reject_external_access"]
    sys.addaudithook(guard)
    write(args.source, args.target, args.text)


if __name__ == "__main__":
    main()
