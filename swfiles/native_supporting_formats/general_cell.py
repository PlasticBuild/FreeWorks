"""Read and write the measured editable General table cells in a 2024 template."""

from dataclasses import dataclass
import re
from struct import pack, pack_into, unpack_from

from .table_records import inspect_layout, require, tag, unicode_string


EXTENSION = ".sldtbt"
POSITION = (1, 3)
DATE_POSITION = (0, 5)
NOTE_POSITION = (0, 2)
NAME_POSITION = (0, 4)
FONT_MARKUP = "<FONT size=1.778>"
TEXT_RULES = {
    POSITION: re.compile(r"[A-Z]{4,8}"),
    DATE_POSITION: re.compile(r"[A-Z]{3,8}"),
    NOTE_POSITION: re.compile(r"[A-Z0-9][A-Z0-9 :]{26}"),
    NAME_POSITION: re.compile(r"[A-Z]{2,8}"),
}
TEXT_ERRORS = {
    POSITION: "Use four to eight uppercase letters for the General table cell",
    DATE_POSITION: "Use three to eight uppercase letters for the General date cell",
    NOTE_POSITION: "Use exactly 27 uppercase letters, digits, spaces or colons for the General note cell",
    NAME_POSITION: "Use two to eight uppercase letters for the formatted General name cell",
}
OWNERS = ((8, 32), (9, 17), (10, 17), (11, 17), (12, 17), (13, 17),
          (14, 17), (15, 17), (9, 32), (10, 32), (11, 32), (12, 32),
          (13, 32), (14, 32), (15, 32))
# Absolute object IDs in the paired NAME, DATE and DRAWN controls. Each glyph added to
# a measured cell consumes one ID before the next cell's owned grid object.
REFERENCE_IDS = (89, 102, 113, 135, 142, 149, 288, 300, 307, 314, 321)
GRID = pack("<H", 0x8012) + bytes(14)
GRID_RECORD = re.compile(re.escape(GRID))
CELL_TEXT = pack("<HIH", 0x8014, 0, 0x8016)
LINE = re.compile(rb"\x1a\x80\x1c\x80..\x1e\x80", re.DOTALL)
GLYPH_ALIAS = pack("<H", 0x8036)
GLYPH_DECLARATION = tag("moTextDataChar_c")
GLYPH_SIZE = 40
LINE_HEAD_PAYLOAD_SIZE = 148
FONT_DECLARATION = tag("moTextDataFont_c")
REFERENCE = re.compile(rb"\xff{4}.{4}(?:\xff\xfe\xff\x00){2}[\x00-\x03]\x00{3}"
                       + re.escape(pack("<d", .001)), re.DOTALL)


@dataclass(frozen=True)
class CellLayout:
    text: str
    text_at: int
    text_end: int
    line_at: int
    glyphs_at: int
    glyphs_end: int
    first_glyph_prefix: bytes
    markup: str
    references: tuple[int, ...]


def _font_end(data, start, end):
    header = FONT_DECLARATION + pack("<II", 0, len(FONT_MARKUP) - 1)
    require(data.startswith(header, start, end), "Expected the General cell's font declaration")
    at = start + len(header)
    for expected in ("", "1.778", "", "", ""):
        value, at = unicode_string(data, at, end)
        require(value == expected, "Unexpected General cell font properties")
    require(data.startswith(bytes(36), at, end), "Unexpected General cell font style record")
    return at + 36


def inspect_cell(data, position=POSITION):
    table, _ = inspect_layout(data, EXTENSION, include_cells=True)
    require(table.version_code == 17000 and table.rows == 2 and len(table.columns) == 8,
            "Unsupported General table cell grid")
    require(position in TEXT_RULES, "Unsupported General table cell position")
    row, column = position
    cell = table.cells[row * len(table.columns) + column]
    markup = FONT_MARKUP if position == NAME_POSITION else ""
    visible = cell.text.removeprefix(markup)
    require((cell.row, cell.column) == position and cell.text.startswith(markup)
            and TEXT_RULES[position].fullmatch(visible), "Unexpected text for this General table cell")

    grid_at = data.index(tag("moGrid_c"))
    grid_end = data.index(tag("moDisplayCellArea_c"), grid_at)
    records = tuple(match.start() for match in GRID_RECORD.finditer(data, grid_at, grid_end))
    owners = tuple(unpack_from("<HH", data, at + len(GRID)) for at in records)
    require(owners == OWNERS,
            "Unexpected General table cell ownership order")
    target_index = OWNERS.index((cell.owner_column_pid, cell.owner_row_pid))
    text_at = records[target_index] + len(GRID) + 4 + len(CELL_TEXT)
    require(data[text_at - len(CELL_TEXT):text_at] == CELL_TEXT, "Unsupported General table cell flags")
    end = records[target_index + 1]
    text, text_end = unicode_string(data, text_at, end)
    count = len(text)
    require(text == cell.text and data[text_at + 3] == count, "Invalid General table cell text")

    lines = list(LINE.finditer(data, text_end, end))
    require(len(lines) == 1, "Expected one General table glyph line")
    line = lines[0]
    require(unpack_from("<H", data, line.start() + 4)[0] == len(visible) + 1 + bool(markup)
            and line.end() + 8 <= end and unpack_from("<II", data, line.end()) == (0, count - 1),
            "General table glyph counts do not match the text")
    first_prefix = GLYPH_DECLARATION if position == NOTE_POSITION else GLYPH_ALIAS
    glyphs_at = line.end() + LINE_HEAD_PAYLOAD_SIZE
    if markup:
        glyphs_at = _font_end(data, glyphs_at, end)
    first_payload = glyphs_at + len(first_prefix)
    glyphs_end = first_payload + GLYPH_SIZE * len(visible) - len(GLYPH_ALIAS)
    require(glyphs_end <= end and data[glyphs_end:glyphs_end + 2] != GLYPH_ALIAS,
            "Ambiguous General table glyph records")
    glyph_format = data[first_payload + 8:first_payload + GLYPH_SIZE - 4]
    at = glyphs_at
    for index, character in enumerate(visible, len(markup)):
        prefix = first_prefix if index == len(markup) else GLYPH_ALIAS
        expected = prefix + pack("<II", index, index) + glyph_format + character.encode("utf-16-le")
        require(data[at:at + len(expected)] == expected, "General table glyph differs from its cell text")
        at += len(expected)

    name_delta = len(table.cells[4].text) - len(FONT_MARKUP) - 4
    date_delta = len(table.cells[5].text) - 4
    drawn_delta = len(table.cells[11].text) - 5
    references = []
    starts = records[4:]
    for index, (start, stop, original_id) in enumerate(zip(starts, (*starts[1:], grid_end), REFERENCE_IDS, strict=True), 4):
        matches = list(REFERENCE.finditer(data, start, stop))
        require(len(matches) == 1, "Ambiguous downstream General table text reference")
        at = matches[0].start() + 4
        earlier_glyphs = ((name_delta if index > 4 else 0) + (date_delta if index > 5 else 0)
                          + (drawn_delta if index > 10 else 0))
        require(unpack_from("<I", data, at)[0] == original_id + earlier_glyphs,
                "Unexpected downstream General table text reference ID")
        if index > target_index:
            references.append(at)
    return CellLayout(visible, text_at, text_end, line.start(), glyphs_at, glyphs_end, first_prefix, markup,
                      tuple(references))


def replace_cell(data, text, position=POSITION):
    require(position in TEXT_RULES, "Unsupported General table cell position")
    require(isinstance(text, str) and TEXT_RULES[position].fullmatch(text), TEXT_ERRORS[position])
    layout = inspect_cell(data, position)
    result = bytearray(data)
    if layout.text == text:
        return result
    count = len(text)
    markup_count = len(layout.markup)
    shift = count - len(layout.text)
    for at in layout.references:
        pack_into("<I", result, at, unpack_from("<I", data, at)[0] + shift)
    first_payload = layout.glyphs_at + len(layout.first_glyph_prefix)
    glyph_format = data[first_payload + 8:first_payload + GLYPH_SIZE - 4]
    result[layout.glyphs_at:layout.glyphs_end] = b"".join(
        (layout.first_glyph_prefix if index == markup_count else GLYPH_ALIAS)
        + pack("<II", index, index) + glyph_format + character.encode("utf-16-le")
        for index, character in enumerate(text, markup_count)
    )
    pack_into("<H", result, layout.line_at + 4, count + 1 + bool(layout.markup))
    pack_into("<I", result, layout.line_at + 12, count + markup_count - 1)
    result[layout.text_at:layout.text_end] = (b"\xff\xfe\xff" + bytes([count + markup_count])
                                          + (layout.markup + text).encode("utf-16-le"))
    require(inspect_cell(result, position).text == text, "General table cell verification failed")
    return result
