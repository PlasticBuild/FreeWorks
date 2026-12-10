"""Serialize the default SOLIDWORKS 2024 Revision table layout."""

from itertools import accumulate
from math import isfinite
from struct import pack, pack_into

from . import general_author_defaults as common, revision_author_defaults as defaults
from .general_author import Archive, EMPTY_TEXT, TEXT_MARKER
from .revision_headings import EXTENSION, TITLE
from .table_records import require


DEFAULT_HEADINGS = ("ZONE", "REV.", "DESCRIPTION", "DATE", "APPROVED")
DEFAULT_WIDTHS_MM = (10.16, 15.24, 76.2, 30.48, 30.48)
ROW_HEIGHT_MM = 7.62
LEFT = .035
TOP_ROW_CENTER = .14233882537977183


def _text(value):
    return TEXT_MARKER + bytes([len(value)]) + value.encode("utf-16-le")


def _write_cell(archive, column_id, row_id, text, x, y, width, border_flags):
    out = archive.data
    grid_id = archive.record("moRevisionTableGrid_c")
    out.extend(bytes(14) + pack("<HH", column_id, row_id))
    archive.record("moCellContent_c")
    out.extend(bytes(4))
    archive.record("moGenericText_c")
    out.extend(_text(text))
    out.extend(pack("<3dI", x, y, 0., 1))
    archive.record("utCharFormat_c")
    out.extend(defaults.CHAR_FORMAT_DEFAULTS)
    style = bytearray(defaults.TEXT_STYLE_DEFAULTS)
    pack_into("<dd", style, 26, width - .001, ROW_HEIGHT_MM / 1000 - .00006)
    out.extend(style)
    archive.record("moGenTextDataList_c")
    archive.record("suObArray")
    out.extend(pack("<H", len(text) + 1))
    archive.record("moTextDataLineHead_c")
    line = bytearray(common.LINE_HEAD_DEFAULTS)
    pack_into("<I", line, 4, max(0, len(text) - 1))
    out.extend(line)
    for index, symbol in enumerate(text):
        archive.record("moTextDataChar_c")
        out.extend(pack("<II", index, index) + bytes(16) + pack("<I", 1)
                   + bytes(8) + symbol.encode("utf-16-le"))
    out.extend(common.LINE_TAIL_DEFAULTS)
    out.extend(pack("<II", 0xffffffff, grid_id))
    tail = bytearray(defaults.GRID_TAIL_DEFAULTS)
    pack_into("<I", tail, 8, int(not text))
    out.extend(tail)
    out.extend(pack("<I", border_flags))
    return grid_id


def serialize(widths_mm, headings):
    """Build a five-column Revision template with independently bound headings."""
    require(len(widths_mm) == len(headings) == len(DEFAULT_HEADINGS),
            "Supply all five Revision column widths and headings")
    require(all(isinstance(title, str) and TITLE.fullmatch(title) for title in headings),
            "Use plain Revision headings starting with a letter or digit")
    require(all(isfinite(width) and 4 <= width <= 300 for width in widths_mm),
            "Revision column widths must be 4 to 300 mm")
    widths = tuple(width / 1000 for width in widths_mm)
    edges = tuple(accumulate(widths, initial=LEFT))
    centers = tuple((left + right) / 2 for left, right in zip(edges, edges[1:]))
    archive = Archive()
    out = archive.data
    out.extend(pack("<I", 17000))
    archive.record("moDisplayTable_c")
    out.extend(common.DISPLAY_DEFAULTS[:-28] + defaults.DISPLAY_PLACEMENT)
    archive.record("moAnnotationTable_c")
    out.extend(common.ANNOTATION_DEFAULTS)
    archive.record("moRevisionTable_c")
    out.extend(pack("<H", len(widths)))
    column_ids = []
    for binding, (label, width) in enumerate(zip(DEFAULT_HEADINGS, widths, strict=True)):
        column_ids.append(archive.record("moRevisionTableColumn_c"))
        out.extend(pack("<dI", width, 0))
        archive.record("moRevisionTableTemplateUserData_c")
        out.extend(_text(label) + pack("<IH", binding, 0) + EMPTY_TEXT * 2 + bytes(2))

    out.extend(pack("<H", 2))
    row_height = ROW_HEIGHT_MM / 1000
    top_row_id = archive.record("moRevisionTableRow_c")
    out.extend(pack("<d", row_height) + bytes(6))
    merged = _write_cell(archive, column_ids[0], top_row_id, "REVISIONS",
                         (edges[0] + edges[-1]) / 2, TOP_ROW_CENTER, sum(widths), 0x3cd)
    out.extend(bytes(26))
    bottom_row_id = archive.record("moRevisionTableRow_c")
    out.extend(pack("<d", row_height) + bytes(6))
    bottom_y = TOP_ROW_CENTER - row_height
    bottom_first = _write_cell(archive, column_ids[0], bottom_row_id,
                               headings[0], centers[0], bottom_y, widths[0], 0x3e5)
    out.extend(bytes(26) + pack("<HH", 2 * len(widths), merged))
    # The remaining top cells are blank, covered by the merged title. Their
    # text extents retain the remaining span from each column to the right edge.
    for index, column_id in enumerate(column_ids[1:], 1):
        flags = 0x3d9 if index == len(widths) - 1 else 0x3c9
        _write_cell(archive, column_id, top_row_id, "", 0., 0., sum(widths[index:]), flags)
    out.extend(pack("<H", bottom_first))
    for index, column_id in enumerate(column_ids[1:], 1):
        flags = 0x3f1 if index == len(widths) - 1 else 0x3e1
        _write_cell(archive, column_id, bottom_row_id, headings[index],
                    centers[index], bottom_y, widths[index], flags)

    # The default scratch text and title data follow the visible grid.
    scratch = bytearray(defaults.SCRATCH_AND_TITLE_DEFAULTS)
    for at, name in ((0x14, "moGenericText_c"), (0x36, "utCharFormat_c"),
                     (0xfe, "moGenTextDataList_c"), (0x100, "suObArray"),
                     (0x104, "moTextDataLineHead_c")):
        scratch[at:at + 2] = archive.alias(name)
    out.extend(scratch)
    archive.record("moDisplayCellArea_c")
    area = bytearray(common.DISPLAY_AREA_DEFAULTS)
    area[2] = 0x10
    out.extend(area)
    return bytes(out)
