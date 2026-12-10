"""Serialize General tables with the measured SOLIDWORKS 2024 record layout."""

from dataclasses import dataclass
from itertools import accumulate
from math import isfinite
import re
from struct import pack, pack_into, unpack_from

from . import general_author_defaults as defaults
from .table_records import require, tag


DEFAULT_WIDTH_MM = 44.87944814324379
DEFAULT_HEIGHT_MM = 5.525694530457258
ORIGIN = (-0.05436244276941525, 0.22291793726523085, -1.6601536207178556e-15)
EXTENSION = ".sldtbt"
TEXT_MARKER = b"\xff\xfe\xff"
EMPTY_TEXT = TEXT_MARKER + b"\0"
PLAIN_TEXT = re.compile(r"[A-Z0-9 .,:()/_-]{0,24}")


class Archive:
    """Allocate a class ID on its first use, then one ID per serialized object."""

    def __init__(self):
        self.data = bytearray()
        self.classes = {}
        self.next_id = 1

    def record(self, name):
        if name in self.classes:
            self.data.extend(self.alias(name))
        else:
            self.classes[name] = self.next_id
            self.next_id += 1
            self.data.extend(tag(name))
        object_id = self.next_id
        self.next_id += 1
        return object_id

    def alias(self, name):
        return pack("<H", self.classes[name] | 0x8000)


@dataclass(frozen=True)
class SourceLayout:
    anchors: tuple[tuple[float, float, float], ...]
    format_empty: bool
    scratch_flag: int


def cell_matrix(table):
    columns = len(table.columns)
    return tuple(tuple(cell.text for cell in table.cells[row:row + columns])
                 for row in range(0, len(table.cells), columns))


def recognize(content, table):
    """Admit only the measured default-style layouts and preserve their anchors."""
    if table.version_code != 17000 or not table.cells or any(c.data_kind is not None for c in table.columns):
        return None
    area = content.index(tag("moDisplayCellArea_c"))
    scratch_at = area - len(defaults.SCRATCH_DEFAULTS)
    if scratch_at < max(cell.text_end for cell in table.cells) + 24:
        return None
    flag = content[scratch_at + 0x32]
    if flag not in (9, 24):
        return None
    anchors = tuple(unpack_from("<3d", content, cell.text_end) for cell in table.cells)
    if not all(isfinite(value) and abs(value) <= 10 for point in anchors for value in point):
        return None
    for format_empty in (False, True):
        try:
            predicted = serialize([c.width_mm for c in table.columns], table.row_heights_mm, cell_matrix(table),
                                  format_empty=format_empty, anchors=anchors, scratch_flag=flag)
        except ValueError:
            return None
        if predicted == content:
            return SourceLayout(anchors, format_empty, flag)
    return None


def serialize(widths, heights, cell_texts, *, format_empty=False, anchors=None, scratch_flag=9):
    """Build a table from dimensions in millimetres and rows of plain text."""
    rows, columns = len(heights), len(widths)
    require(1 <= rows <= 8 and 1 <= columns <= 8, "General tables require one to eight rows and columns")
    require(len(cell_texts) == rows and all(len(row) == columns for row in cell_texts),
            "Expected exactly one text value per General cell")
    require(all(isinstance(text, str) and PLAIN_TEXT.fullmatch(text) for row in cell_texts for text in row),
            "General cells support up to 24 uppercase letters, digits, spaces and basic punctuation")
    require(all(isfinite(w) and 12 <= w <= 100 for w in widths), "General column widths must be 12 to 100 mm")
    require(all(isfinite(h) and 4 <= h <= 30 for h in heights), "General row heights must be 4 to 30 mm")
    widths = tuple(w / 1000 for w in widths)
    heights = tuple(h / 1000 for h in heights)
    # The GenericText origin is the cell centre. With unequal sizes, centre
    # spacing is the sum of the two half-sizes, rather than the preceding size.
    x_offsets = tuple(accumulate(((a + b) / 2 for a, b in zip(widths, widths[1:])), initial=ORIGIN[0]))
    y_offsets = tuple(accumulate((-(a + b) / 2 for a, b in zip(heights, heights[1:])), initial=ORIGIN[1]))
    if anchors is not None:
        require(len(anchors) == rows * columns, "Unexpected number of saved General table anchors")
    archive = Archive()
    out = archive.data
    out.extend(pack("<I", 17000))
    archive.record("moDisplayTable_c")
    out.extend(defaults.DISPLAY_DEFAULTS)
    archive.record("moAnnotationTable_c")
    out.extend(defaults.ANNOTATION_DEFAULTS)
    archive.record("moGTable_c")
    out.extend(pack("<H", columns))
    column_ids = []
    for width in widths:
        column_ids.append(archive.record("moColumn_c"))
        out.extend(pack("<d", width) + bytes(10) + EMPTY_TEXT)
    out.extend(pack("<H", rows))
    row_ids, first_grid_ids = [], []

    def add_cell(row, column):
        text = cell_texts[row][column]
        has_format = bool(text) or format_empty
        grid_id = archive.record("moGrid_c")
        out.extend(bytes(14) + pack("<HH", column_ids[column], row_ids[row]))
        archive.record("moCellContent_c")
        out.extend(bytes(4))
        archive.record("moGenericText_c")
        out.extend(TEXT_MARKER + bytes([len(text)]) + text.encode("utf-16-le"))
        point = (x_offsets[column], y_offsets[row], ORIGIN[2]) if anchors is None else anchors[row * columns + column]
        out.extend(pack("<3dI", *point, 1 if has_format else 9))
        if has_format:
            archive.record("utCharFormat_c")
            out.extend(defaults.CHAR_FORMAT_DEFAULTS)
        style = bytearray(defaults.TEXT_STYLE_DEFAULTS)
        pack_into("<dd", style, 54, widths[column] - .001, heights[row] - .00006)
        out.extend(style)
        archive.record("moGenTextDataList_c")
        archive.record("suObArray")
        out.extend(pack("<H", len(text) + 1))
        archive.record("moTextDataLineHead_c")
        line = bytearray(defaults.LINE_HEAD_DEFAULTS)
        pack_into("<I", line, 4, max(0, len(text) - 1))
        out.extend(line)
        for index, symbol in enumerate(text):
            archive.record("moTextDataChar_c")
            out.extend(pack("<II", index, index) + bytes(16) + pack("<I", 1)
                       + bytes(8) + symbol.encode("utf-16-le"))
        out.extend(defaults.LINE_TAIL_DEFAULTS)
        out.extend(pack("<II", 0xffffffff, grid_id))
        tail = bytearray(defaults.GRID_TAIL_DEFAULTS)
        top, bottom, left, right = row == 0, row == rows - 1, column == 0, column == columns - 1
        border_codes = tuple(4 if edge else 1 for edge in (top, bottom, left, right))
        border_flags = 0x3c1 + 8 * top + 32 * bottom + 4 * left + 16 * right
        pack_into("<5I", tail, 52, *border_codes, border_flags)
        out.extend(tail if column == 0 else tail[:-8])
        return grid_id

    # The display grid serializes column zero as part of the row declarations.
    # The following list starts by referencing its first cell, then visits the
    # other columns row by row, referencing column zero at each row transition.
    for row, height in enumerate(heights):
        row_ids.append(archive.record("moRow_c"))
        out.extend(pack("<d", height) + bytes(6))
        first_grid_ids.append(add_cell(row, 0))
    out.extend(pack("<HH", rows * columns, first_grid_ids[0]))
    for row in range(rows):
        for column in range(1, columns):
            add_cell(row, column)
        if row < rows - 1:
            out.extend(pack("<H", first_grid_ids[row + 1]))
    scratch = bytearray(defaults.SCRATCH_DEFAULTS)
    scratch[0x32] = scratch_flag
    for at, name in ((0x14, "moGenericText_c"), (0x9a, "moGenTextDataList_c"),
                     (0x9c, "suObArray"), (0xa0, "moTextDataLineHead_c")):
        scratch[at:at + 2] = archive.alias(name)
    out.extend(scratch)
    archive.record("moDisplayCellArea_c")
    out.extend(defaults.DISPLAY_AREA_DEFAULTS)
    return bytes(out)
