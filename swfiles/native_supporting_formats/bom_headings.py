"""Edit the displayed headings of measured four-column parts-only BOM templates."""

from dataclasses import dataclass
from itertools import accumulate
from math import isclose, isfinite
import re
from struct import pack, pack_into, unpack_from

from .table_records import Cell, inspect_layout, require, tag, unicode_string


EXTENSION = ".sldbomtbt"
BINDINGS = ((1, "$i"), (0, "$n"), (3, '$PRP:"Description"'), (2, "$d"))
POSITIONS = ((0, 0), (1, 0), (0, 1), (0, 2), (0, 3), (1, 1), (1, 2), (1, 3))
PLAIN_HEADING = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{0,253}")
GRID_ALIAS = b"\x13\x80" + bytes(14)
CHAR_ALIAS = b"\x21\x80"
CHAR_DECLARATION = tag("moTextDataChar_c")
LINE_DECLARE = tag("moTextDataLineHead_c")
LINE_ALIASES = b"\x1b\x80\x1d\x80"
LINE_ALIAS = b"\x1f\x80"
TEXT_MARKER = b"\xff\xfe\xff"
GRID_REFERENCE_SUFFIX = (TEXT_MARKER + b"\0") * 2 + bytes(4) + pack("<d", .001)


@dataclass(frozen=True)
class TextLayout:
    first_line_offset: int
    line_offset: int
    line_bytes: int
    glyph_bytes: int
    glyph_tail_bytes: int
    reference_marker: bytes


LAYOUTS = {
    5000: TextLayout(284, 224, 100, 38, 98, bytes(4)),
    17000: TextLayout(288, 228, 148, 40, 138, b"\xff" * 4),
}


@dataclass(frozen=True)
class CellRecord:
    cell: Cell
    text_at: int
    line_count_at: int
    line_at: int
    glyphs_at: int
    reference_at: int
    glyph_format: bytes
    declared: bool


def _cell_record(data, cell, end, layout, declared):
    text = cell.text
    count = len(text)
    text_at = cell.text_end - (4 + 2 * count)
    require(unicode_string(data, text_at, end) == (text, cell.text_end),
            "Unexpected BOM cell text encoding")
    if declared:
        line_at = cell.text_end + layout.first_line_offset
        require(data.startswith(LINE_DECLARE, line_at), "Expected the BOM glyph line declaration")
        line_count_at = line_at - 2
        line_at += len(LINE_DECLARE)
    else:
        aliases_at = cell.text_end + layout.line_offset
        line_count_at = aliases_at + len(LINE_ALIASES)
        require(data.startswith(LINE_ALIASES, aliases_at)
                and data.startswith(LINE_ALIAS, line_count_at + 2), "Expected the BOM glyph line aliases")
        line_at = line_count_at + 2 + len(LINE_ALIAS)
    glyphs_at = line_at + layout.line_bytes
    reference_at = glyphs_at + count * layout.glyph_bytes + layout.glyph_tail_bytes
    first_tag = CHAR_DECLARATION if declared else CHAR_ALIAS
    reference_at += len(first_tag) - len(CHAR_ALIAS)
    require(reference_at + 4 + len(GRID_REFERENCE_SUFFIX) <= end
            and data[reference_at - 4:reference_at] == layout.reference_marker
            and data.startswith(GRID_REFERENCE_SUFFIX, reference_at + 4),
            "Unexpected BOM cell grid reference position")
    require(unpack_from("<H", data, line_count_at)[0] == count + 1
            and unpack_from("<II", data, line_at) == (0, max(0, count - 1)),
            "BOM glyph counts do not match the displayed heading")
    fmt = b""
    if count:
        body = glyphs_at + len(first_tag)
        fmt = data[body + 8:body + layout.glyph_bytes - len(CHAR_ALIAS) - 2]
        at = glyphs_at
        for index, character in enumerate(text):
            prefix = first_tag if index == 0 else CHAR_ALIAS
            glyph = prefix + pack("<II", index, index) + fmt + character.encode("utf-16-le")
            require(data.startswith(glyph, at), "BOM glyph does not match its heading")
            at += len(glyph)
    return CellRecord(cell, text_at, line_count_at, line_at, glyphs_at, reference_at, fmt, declared)


def _layout(data):
    table, _ = inspect_layout(data, EXTENSION, include_cells=True)
    layout = LAYOUTS.get(table.version_code)
    require(layout is not None and table.rows == 2
            and tuple((col.data_kind, col.label_or_expression) for col in table.columns) == BINDINGS,
            "Unsupported BOM heading grid or column bindings")
    cells = sorted(table.cells, key=lambda cell: cell.text_end)
    require(tuple((c.row, c.column) for c in cells) == POSITIONS
            and all(c.cell_flags == 8 and (not c.text if c.row else PLAIN_HEADING.fullmatch(c.text)) for c in cells),
            "Expected plain BOM headings followed by a blank template data row")
    area = data.index(tag("moDisplayCellArea_c"))
    starts = [c.text_end - 4 - 2 * len(c.text) - 28 for c in cells[1:]]
    require(all(data.startswith(GRID_ALIAS, at) for at in starts), "Unexpected BOM grid boundaries")
    records = tuple(_cell_record(data, c, end, layout, index == 0)
                    for index, (c, end) in enumerate(zip(cells, [*starts, area], strict=True)))

    ids = tuple(unpack_from("<I", data, r.reference_at)[0] for r in records)
    require(ids[0] == 20 and ids[1] == ids[0] + 15 + len(cells[0].text)
            and all(next_id == old_id + 7 + len(cell.text)
                    for old_id, next_id, cell in zip(ids[1:-1], ids[2:], cells[1:-1], strict=True)),
            "Unexpected BOM grid reference sequence")
    row_link = starts[4] - 2
    require(unpack_from("<HH", data, starts[1] - 4) == (len(records), ids[0])
            and unpack_from("<H", data, row_link)[0] == ids[1]
            and all(c.owner_row_pid == ids[1] - 1 for c in cells if c.row),
            "Unexpected BOM row or grid back-reference")
    return records, layout, row_link


def inspect_headings(data):
    records, _, _ = _layout(data)
    return tuple(record.cell.text for record in records if record.cell.row == 0)


def replace_headings(data, headings):
    records, layout, row_link = _layout(data)
    require(len(headings) == len(BINDINGS)
            and all(isinstance(title, str) and PLAIN_HEADING.fullmatch(title) for title in headings),
            "Use four plain BOM headings starting with a letter or digit")
    result = bytearray(data)
    extra_first = len(headings[0]) - len(records[0].cell.text)
    pack_into("<H", result, row_link, unpack_from("<H", data, row_link)[0] + extra_first)
    shift = 0
    for record in records:
        cell = record.cell
        if cell.row:
            # Row 1 is allocated after the first heading and before the others.
            pack_into("<H", result, record.text_at - 10, cell.owner_row_pid + extra_first)
        pack_into("<I", result, record.reference_at, unpack_from("<I", data, record.reference_at)[0] + shift)
        if cell.row == 0:
            shift += len(headings[cell.column]) - len(cell.text)
    for record in reversed(records):
        cell = record.cell
        if cell.row != 0 or headings[cell.column] == cell.text:
            continue
        title = headings[cell.column]
        extra_tag = len(CHAR_DECLARATION) - len(CHAR_ALIAS) if record.declared else 0
        glyphs = b"".join(
            (CHAR_DECLARATION if record.declared and index == 0 else CHAR_ALIAS)
            + pack("<II", index, index) + record.glyph_format + character.encode("utf-16-le")
            for index, character in enumerate(title)
        )
        record_end = record.glyphs_at + len(cell.text) * layout.glyph_bytes + extra_tag
        result[record.glyphs_at:record_end] = glyphs
        pack_into("<H", result, record.line_count_at, len(title) + 1)
        pack_into("<I", result, record.line_at + 4, len(title) - 1)
        result[record.text_at:cell.text_end] = TEXT_MARKER + bytes([len(title)]) + title.encode("utf-16-le")
    require(inspect_headings(result) == tuple(headings), "BOM heading verification failed")
    return result


def refresh_column_geometry(data, widths):
    """Keep the measured 2024 cell geometry consistent with its column widths."""
    try:
        records, layout, _ = _layout(data)
    except ValueError:
        return
    if layout != LAYOUTS[17000]:
        return

    # A heading and its placeholder share the same text extent. The partly
    # populated styles may either center or left-align the blank Part Number.
    extent_offsets = [record.cell.text_end + (200 if record.declared else 182) for record in records]
    centers = {}
    cached_widths = {}
    left_aligned = set()
    for record, offset in zip(records, extent_offsets, strict=True):
        cell = record.cell
        x = unpack_from("<d", data, cell.text_end)[0]
        extent = unpack_from("<d", data, offset)[0]
        if not (isfinite(x) and .0005 <= extent <= 1.):
            return
        if not cell.row:
            centers[cell.column] = x
            cached_widths[cell.column] = extent + .001

    def close(a, b):
        return isclose(a, b, rel_tol=0, abs_tol=1e-9)

    left = centers[0] - cached_widths[0] / 2
    old_widths = [cached_widths[index] for index in range(len(widths))]
    old_lefts = tuple(accumulate(old_widths, initial=left))
    if not all(close(centers[column], old_lefts[column] + size / 2)
               for column, size in enumerate(old_widths)):
        return
    for record, offset in zip(records, extent_offsets, strict=True):
        cell = record.cell
        x = unpack_from("<d", data, cell.text_end)[0]
        extent = unpack_from("<d", data, offset)[0]
        if not close(extent + .001, cached_widths[cell.column]):
            return
        if close(x, centers[cell.column]):
            continue
        if (cell.row, cell.column) != (1, 1) or not close(x, old_lefts[cell.column] + .0005):
            return
        left_aligned.add((cell.row, cell.column))

    new_lefts = tuple(accumulate(widths, initial=left))
    for record, offset in zip(records, extent_offsets, strict=True):
        cell = record.cell
        width = widths[cell.column]
        inset = .0005 if (cell.row, cell.column) in left_aligned else width / 2
        pack_into("<d", data, cell.text_end, new_lefts[cell.column] + inset)
        pack_into("<d", data, offset, width - .001)
