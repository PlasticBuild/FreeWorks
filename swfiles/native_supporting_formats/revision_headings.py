"""Read and write the displayed headings of measured SOLIDWORKS revision grids."""

from dataclasses import dataclass
import re
from struct import pack, pack_into, unpack_from

from .table_records import inspect_layout, require, tag, unicode_string


EXTENSION = ".sldrevtbt"
STRIDES = {5000: 38, 17000: 40}
GRID = tag("moRevisionTableGrid_c")
FIRST_CELL = tag("moCellContent_c")
FIRST_TEXT = tag("moGenericText_c")
CELL_TEXT = re.compile(rb"\x17\x80\0{4}\x19\x80\xff\xfe\xff")
GLYPH_LINE = re.compile(rb"\x1d\x80\x1f\x80..\x21\x80", re.DOTALL)
GLYPH_ZERO = pack("<HII", 0x8023, 0, 0)
REFERENCE_TEXT = rb"(?:\xff\xfe\xff\x00){2}[\x00\x01\x04]\x00{3}"
REFERENCE_TAILS = {
    5000: re.compile(rb".{4}" + REFERENCE_TEXT + re.escape(pack("<d", .001)), re.DOTALL),
    17000: re.compile(
        rb"(?<=\xff{4}).{4}" + REFERENCE_TEXT + rb"(?:"
        + b"|".join(re.escape(pack("<d", margin)) for margin in (.001, .00003)) + rb")",
        re.DOTALL,
    ),
}
TITLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{0,253}")
OWNERS = ((8, 45), (11, 20), (13, 20), (15, 20), (17, 20), (11, 45), (13, 45), (15, 45), (17, 45))


@dataclass(frozen=True)
class Heading:
    text: str
    text_at: int
    text_end: int
    line_at: int
    glyphs_at: int
    glyph_stride: int
    cell_end: int


def _heading(data, start, end, stride):
    text_at = start + 8
    text, text_end = unicode_string(data, text_at)
    require(TITLE.fullmatch(text) and data[text_at + 3] == len(text) and text_end < end,
            "Unsupported revision heading text")
    lines = [line for line in GLYPH_LINE.finditer(data, text_end, end)
             if unpack_from("<H", data, line.start() + 4)[0] > 1]
    require(len(lines) == 1, "Expected one glyph line within the revision heading cell")
    line_at = lines[0].start()
    line_head = lines[0].end()
    require(line_head + 8 <= end and unpack_from("<H", data, line_at + 4)[0] == len(text) + 1
            and unpack_from("<II", data, line_head) == (0, len(text) - 1),
            "Revision heading glyph counts do not match the displayed text")
    glyphs_at = data.find(GLYPH_ZERO, line_head, end)
    glyphs_end = glyphs_at + stride * len(text)
    require(glyphs_at >= line_head + 8 and glyphs_end <= end
            and data.find(GLYPH_ZERO, glyphs_at + 1, end) < 0
            and data[glyphs_end:glyphs_end + 2] != GLYPH_ZERO[:2],
            "The revision heading glyph records are ambiguous")
    glyph_format = data[glyphs_at + 10:glyphs_at + stride - 2]
    for index, character in enumerate(text):
        at = glyphs_at + index * stride
        require(data[at:at + stride] == pack("<HII", 0x8023, index, index) + glyph_format
                + character.encode("utf-16-le"), "The revision glyph does not match its heading")
    return Heading(text, text_at, text_end, line_at, glyphs_at, stride, end)


def _layout(data):
    table, _ = inspect_layout(data, EXTENSION)
    stride = STRIDES.get(table.version_code)
    require(stride is not None and table.rows == 2 and tuple(c.data_kind for c in table.columns) == tuple(range(5)),
            "Unsupported revision template heading grid")
    row_tag = tag("moRevisionTableRow_c")
    row = data.index(row_tag)
    grid_at = row + len(row_tag) + 14
    require(data.startswith(GRID, grid_at), "Expected the revision row's grid")
    first_at = grid_at + len(GRID) + 14
    require(data.startswith(pack("<HH", 8, 20) + FIRST_CELL + bytes(4) + FIRST_TEXT, first_at),
            "Expected a declared text cell with the first row and column owners")
    cells_at = first_at + 4 + len(FIRST_CELL) + 4 + len(FIRST_TEXT)
    cells = list(CELL_TEXT.finditer(data, cells_at))
    require(tuple(unpack_from("<HH", data, cell.start() - 4) for cell in cells) == OWNERS,
            "Unexpected revision text cell ownership")
    ends = [cell.start() - 4 for cell in cells[1:]] + [len(data)]
    headings = tuple(_heading(data, cell.start(), end, stride)
                     for cell, end, (_, row_pid) in zip(cells, ends, OWNERS, strict=True) if row_pid == 45)
    references = tuple(match.start() for match in REFERENCE_TAILS[table.version_code].finditer(data, cells_at))
    require(len(references) == len(cells) + 1 and cells_at < references[0] < cells[0].start()
            and all(cell.start() < at < end for cell, end, at in zip(cells, ends, references[1:], strict=True)),
            "Unexpected revision text reference positions")
    # Each glyph consumes a serialized object ID, so inserting or deleting one
    # shifts the text references attached to the cells that follow it.
    lengths = [len(unicode_string(data, cell.start() + 8)[0]) for cell in cells]
    ids = tuple(unpack_from("<I", data, at)[0] for at in references)
    require(ids[:2] == (22, 46) and all(ids[index + 2] - ids[index + 1] == 7 + length
                                      for index, length in enumerate(lengths[:-1])),
            "Unexpected revision text reference sequence")
    return headings, references


def inspect_headings(data):
    return _layout(data)[0]


def replace_headings(data, titles):
    headings, references = _layout(data)
    require(len(titles) == len(headings) and all(isinstance(title, str) and TITLE.fullmatch(title) for title in titles),
            "Use plain revision headings starting with a letter or digit")
    result = bytearray(data)
    for at in references:
        shift = sum(len(title) - len(heading.text)
                    for heading, title in zip(headings, titles, strict=True) if heading.cell_end <= at)
        pack_into("<I", result, at, unpack_from("<I", data, at)[0] + shift)
    # Process later records first so earlier native positions stay valid as text grows.
    for heading, title in reversed(tuple(zip(headings, titles, strict=True))):
        if heading.text == title:
            continue
        count = len(title)
        stride = heading.glyph_stride
        glyphs_at = heading.glyphs_at
        glyph_format = data[glyphs_at + 10:glyphs_at + stride - 2]
        result[glyphs_at:glyphs_at + len(heading.text) * stride] = b"".join(
            pack("<HII", 0x8023, index, index) + glyph_format + character.encode("utf-16-le")
            for index, character in enumerate(title)
        )
        result[heading.line_at + 4:heading.line_at + 6] = pack("<H", count + 1)
        result[heading.line_at + 12:heading.line_at + 16] = pack("<I", count - 1)
        result[heading.text_at:heading.text_end] = b"\xff\xfe\xff" + bytes([count]) + title.encode("utf-16-le")
    require(tuple(heading.text for heading in inspect_headings(result)) == tuple(titles),
            "Revision heading verification failed")
    return result
