"""Author the default four-column parts-only BOM template in the 2024 format."""

from itertools import accumulate
from math import isfinite
from struct import pack, pack_into

from . import general_author_defaults as common
from .bom_headings import BINDINGS, EXTENSION, PLAIN_HEADING, inspect_headings
from .general_author import Archive, EMPTY_TEXT, TEXT_MARKER
from .table_records import require


DEFAULT_HEADINGS = ("ITEM NO.", "PART NUMBER", "DESCRIPTION", "QTY.")
DEFAULT_WIDTHS_MM = (25.88, 46.824451973134074, 74.62450905719442, 21.427203109225204)
ROW_HEIGHTS = (.00732688094132113, .010171960489485947)
LEFT = .025
TOP = .15
HEADING_Y = .14815969250885377
BODY_Y = .13941027179345022
BODY_PART_NUMBER_Y = .14167311905867885
TEXT_HEIGHT = .0048128007773063

FONT_FORMAT = pack("<d24xd16xdII24x", .0035, 1., 1., 400, 1)
LINE_TAIL = common.LINE_TAIL_DEFAULTS[:114] + bytes(20) + b"\xff" * 4
GRID_FORMAT = (EMPTY_TEXT * 2 + pack("<I4d6I", 0, .001, .001, .0005, .0005, 1, 0, 1, 1, 1, 1))


def _text(value):
    return TEXT_MARKER + bytes([len(value)]) + value.encode("utf-16-le")


def _write_line(archive, text, tail):
    out = archive.data
    archive.record("moGenTextDataList_c")
    archive.record("suObArray")
    out.extend(pack("<H", len(text) + 1))
    archive.record("moTextDataLineHead_c")
    head = bytearray(common.LINE_HEAD_DEFAULTS)
    pack_into("<I", head, 4, max(0, len(text) - 1))
    out.extend(head)
    for index, character in enumerate(text):
        archive.record("moTextDataChar_c")
        out.extend(pack("<2I16xI8x", index, index, 1) + character.encode("utf-16-le"))
    out.extend(tail)


def _write_cell(archive, column_id, row_id, text, point, width, height, border_flags):
    out = archive.data
    grid_id = archive.record("moGrid_c")
    out.extend(bytes(14) + pack("<HH", column_id, row_id))
    archive.record("moCellContent_c")
    out.extend(pack("<I", 8))
    archive.record("moGenericText_c")
    out.extend(_text(text))
    out.extend(pack("<3dI", *point, 0., 1))
    archive.record("utCharFormat_c")
    out.extend(_text("Century Gothic") + FONT_FORMAT)
    out.extend(pack("<d12xI2dI2xI8xd4x", 1., 1, width - .001, height, 1, int(height != .000956), 1.))
    _write_line(archive, text, LINE_TAIL)
    out.extend(pack("<I", grid_id) + GRID_FORMAT + pack("<I", border_flags))
    return grid_id


def _write_scratch_and_title(archive):
    out = archive.data
    out.extend(pack("<IIHfHf", 155, 1, 1, -1., 1, -1.))
    archive.record("moGenericText_c")
    out.extend(EMPTY_TEXT + bytes(24) + pack("<IHI", 24, 0, 1) + bytes(24))
    out.extend(pack("<d16x2dI14xd4x", 1., 1e-6, 1e-6, 1, 1.))
    _write_line(archive, "", common.LINE_TAIL_DEFAULTS)
    out.extend(b"\xff" * 4 + _text("BOM Table") + pack("<5xIII20x", 3, 1, 1))


def serialize(widths_mm, headings):
    """Generate a BOM archive from dimensions, heading text and defined bindings."""
    require(len(widths_mm) == len(headings) == len(BINDINGS), "Supply all four BOM widths and headings")
    require(all(isinstance(title, str) and PLAIN_HEADING.fullmatch(title) for title in headings),
            "Use four plain BOM headings starting with a letter or digit")
    require(all(isfinite(width) and 4 <= width <= 300 for width in widths_mm),
            "BOM column widths must be 4 to 300 mm")
    widths = tuple(width / 1000 for width in widths_mm)
    lefts = tuple(accumulate(widths, initial=LEFT))[:-1]
    centers = tuple(left + width / 2 for left, width in zip(lefts, widths, strict=True))
    archive = Archive()
    out = archive.data
    out.extend(pack("<I", 17000))
    archive.record("moDisplayTable_c")
    out.extend(common.DISPLAY_DEFAULTS[:-28] + pack("<2d12x", LEFT, TOP))
    archive.record("moAnnotationTable_c")
    out.extend(common.ANNOTATION_DEFAULTS)
    archive.record("moBomGTable_c")
    out.extend(pack("<H", len(widths)))
    column_ids = []
    for (binding, expression), width in zip(BINDINGS, widths, strict=True):
        column_ids.append(archive.record("moColumn_c"))
        out.extend(pack("<dI", width, 0))
        archive.record("moQueueBomTemplateUserData_c")
        out.extend(pack("<I", binding) + _text(expression) + pack("<i", 3 if binding == 3 else -1))
        out.extend(_text("Default" if binding == 2 else "") + bytes(4) + EMPTY_TEXT)

    out.extend(pack("<H", len(ROW_HEIGHTS)))
    heading_row = archive.record("moRow_c")
    out.extend(pack("<d6x", ROW_HEIGHTS[0]))
    first_height = ROW_HEIGHTS[0] - .002
    first_grid = _write_cell(archive, column_ids[0], heading_row, headings[0],
                             (centers[0], HEADING_Y), widths[0], first_height, 0x3cd)
    out.extend(bytes(8))
    body_row = archive.record("moRow_c")
    out.extend(pack("<d6x", ROW_HEIGHTS[1]))
    body_grid = _write_cell(archive, column_ids[0], body_row, "",
                            (centers[0], BODY_Y), widths[0], first_height, 0x3c5)
    out.extend(pack("<8xHH", 2 * len(widths), first_grid))
    last = len(widths) - 1
    for column in range(1, len(widths)):
        _write_cell(archive, column_ids[column], heading_row, headings[column],
                    (centers[column], HEADING_Y), widths[column], TEXT_HEIGHT,
                    0x3d9 if column == last else 0x3c9)
    out.extend(pack("<H", body_grid))
    for column in range(1, len(widths)):
        # Number cells left-align. The blank Description has no formatted line.
        point = (lefts[column] + .0005, BODY_PART_NUMBER_Y) if column == 1 else (centers[column], BODY_Y)
        _write_cell(archive, column_ids[column], body_row, "", point, widths[column],
                    .000956 if column == 2 else TEXT_HEIGHT,
                    0x3d1 if column == last else 0x3c3)

    _write_scratch_and_title(archive)
    archive.record("moDisplayCellArea_c")
    out.extend(common.DISPLAY_AREA_DEFAULTS)
    require(inspect_headings(out) == tuple(headings), "BOM heading verification failed")
    return bytes(out)

