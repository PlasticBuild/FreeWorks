"""Read column declarations and source cell text in measured native SOLIDWORKS table templates."""

from argparse import ArgumentParser
from dataclasses import asdict, dataclass, field
import json
from math import isfinite
from pathlib import Path
from struct import pack, pack_into, unpack_from


KINDS = {
    ".sldtbt": ("General", None),
    ".sldbomtbt": ("Bill of Materials", "moQueueBomTemplateUserData_c"),
    ".sldholtbt": ("Hole", "moHoleTableTemplateUserData_c"),
    ".sldbndtbt": ("Bend", "moBendTableTemplateUserData_c"),
    ".sldpuntbt": ("Punch", "moPunchTableTemplateUserData_c"),
    ".sldrevtbt": ("Revision", "moRevisionTableTemplateUserData_c"),
    ".sldwldtbt": ("Weldment Cut List", "moWeldmentTemplateUserData_c"),
}
TABLE_WIDTH = "<dI"
COLUMN_ALIAS = b"\x07\x80"
DATA_ALIAS = b"\x09\x80"
GRID_HEADER_ZEROS = bytes(14)
ROW_RECORD_BYTES = 16


@dataclass(frozen=True)
class Column:
    width_mm: float
    data_kind: int | None
    label_or_expression: str


@dataclass(frozen=True)
class Cell:
    row: int
    column: int
    text: str
    cell_flags: int
    owner_row_pid: int
    owner_column_pid: int
    text_end: int = field(default=0, compare=False, repr=False)


@dataclass(frozen=True)
class Table:
    kind: str
    version_code: int
    rows: int
    initial_row_height_mm: float
    columns: tuple[Column, ...]
    cells: tuple[Cell, ...] = ()
    row_heights_mm: tuple[float, ...] = ()


def tag(name):
    label = name.encode("ascii")
    return pack("<3H", 0xffff, 1, len(label)) + label


def require(value, message):
    if not value:
        raise ValueError(message)


def unicode_string(data: bytes | bytearray, offset: int, limit: int | None = None) -> tuple[str, int]:
    bound = len(data) if limit is None else min(limit, len(data))
    require(offset + 4 <= bound and data[offset : offset + 3] == b"\xff\xfe\xff",
            "Invalid native Unicode table string")
    length = data[offset + 3]
    start = offset + 4
    if length == 255:
        require(start + 2 <= bound, "Table text length header is truncated")
        (length,) = unpack_from("<H", data, start)
        start += 2
    end = start + 2 * length
    require(end <= bound, "Table text is truncated")
    try:
        return data[start:end].decode("utf-16-le", errors="strict"), end
    except UnicodeDecodeError as exc:
        raise ValueError("Invalid native UTF-16LE table text") from exc


def schema_for(ext):
    role, metadata = KINDS[ext]
    if ext==".sldrevtbt":
        return role, metadata, "moRevisionTable_c", "moRevisionTableColumn_c", "moRevisionTableRow_c"
    return role, metadata, "moGTable_c", "moColumn_c", "moRow_c"


def column_end(data, at, final):
    possible = []
    while (at:=data.find(COLUMN_ALIAS,at,final))>=0:
        start = at+len(COLUMN_ALIAS)
        if start+14<=final:
            width, flags = unpack_from(TABLE_WIDTH,data,start)
            if isfinite(width) and .001 <= width <= 1 and flags==0 and data[start+12:start+14] in (DATA_ALIAS,b"\0\0"):
                possible.append(at)
        at = start
    return possible


def _class_alias(pid: int) -> bytes:
    require(1 <= pid < 0x8000, f"Invalid MFC class PID {pid}")
    return pack("<H", 0x8000 | pid)


def _decode_cells(
    data: bytes | bytearray,
    ext: str,
    rows: int,
    column_count: int,
    metadata: str | None,
    row_pos: int,
    row_tag: bytes,
) -> tuple[tuple[Cell, ...], tuple[float, ...]]:
    col_pids: list[int] = []
    pid = 8
    for index in range(column_count):
        col_pids.append(pid)
        pid += 1
        if metadata:
            if index == 0:
                pid += 1  # metadata class declaration (PID 9 / DATA_ALIAS)
            pid += 1  # metadata object instance

    row_cls_pid = pid
    row0_pid = pid + 1
    pid = row0_pid + 1

    grid_data_class = "moRevisionTableGrid_c" if ext == ".sldrevtbt" else "moGrid_c"
    grid_data_tag = tag(grid_data_class)
    cell_tag = tag("moCellContent_c")
    text_tag = tag("moGenericText_c")
    dca_tag = tag("moDisplayCellArea_c")

    require(
        data.count(grid_data_tag) == 1
        and data.count(cell_tag) == 1
        and data.count(text_tag) == 1
        and data.count(dca_tag) == 1,
        "Expected unique native grid, cell, generic text, and display-area declarations",
    )

    grid_pos = data.index(grid_data_tag)
    cell_pos = data.index(cell_tag)
    text_pos = data.index(text_tag)
    dca_pos = data.index(dca_tag)
    require(row_pos < grid_pos < cell_pos < text_pos < dca_pos,
            "Unexpected ordering of native table cell sections")

    between_row_and_grid = data[row_pos + len(row_tag) : grid_pos]
    hole_options_tag = tag("moHoleTableTemplateOptionsUserData_c")
    if ext == ".sldholtbt" and hole_options_tag in between_row_and_grid:
        require(between_row_and_grid.count(hole_options_tag) == 1,
                "Unexpected duplicate hole-table options declaration")
        pid += 2
        remaining = between_row_and_grid.replace(hole_options_tag, b"", 1)
    else:
        remaining = between_row_and_grid
    require(b"\xff\xff\x01\x00" not in remaining,
            "Unexpected native class declaration between row and grid records")

    grid_cls_pid = pid
    cell_cls_pid = pid + 2
    text_cls_pid = pid + 4

    row_alias = _class_alias(row_cls_pid)
    grid_alias = _class_alias(grid_cls_pid)
    cell_alias = _class_alias(cell_cls_pid)
    text_alias = _class_alias(text_cls_pid)

    # Validate initial declared cell (row 0, column 0)
    grid_hdr_start = grid_pos + len(grid_data_tag)
    require(cell_pos - grid_hdr_start == 18, "Unexpected initial grid-to-cell header length")
    require(data[grid_hdr_start : cell_pos - 4] == GRID_HEADER_ZEROS,
            "Unexpected non-zero bytes in initial grid header")
    c0_col_pid, c0_row_pid = unpack_from("<HH", data, cell_pos - 4)
    require(c0_col_pid == col_pids[0] and c0_row_pid == row0_pid,
            "Malformed or ambiguous initial cell owner IDs")
    require(text_pos == cell_pos + len(cell_tag) + 4,
            "Unexpected gap between moCellContent_c and moGenericText_c declarations")
    (c0_flags,) = unpack_from("<I", data, cell_pos + len(cell_tag))
    c0_text_start = text_pos + len(text_tag)

    expected_cells = rows * column_count
    grid_pat = grid_alias + GRID_HEADER_ZEROS
    grid_hits: list[int] = []
    scan = c0_text_start
    while (hit := data.find(grid_pat, scan, dca_pos)) >= 0:
        require(len(grid_hits) + 1 < expected_cells, "Too many native cell records")
        grid_hits.append(hit)
        scan = hit + 1

    require(1 + len(grid_hits) == expected_cells,
            f"Decoded cell record count ({1 + len(grid_hits)}) does not match rows*columns ({expected_cells})")

    # Identify row-record starts preceding subsequent column-0 cells
    hit_meta: list[tuple[int, int, bool]] = []  # (grid_off, record_start, has_row_alias)
    heights_mm = [unpack_from("<d", data, row_pos + len(row_tag))[0] * 1000]
    for g_off in grid_hits:
        has_row = False
        if g_off >= ROW_RECORD_BYTES and data[g_off - ROW_RECORD_BYTES : g_off - ROW_RECORD_BYTES + 2] == row_alias:
            (row_height,) = unpack_from("<d", data, g_off - ROW_RECORD_BYTES + 2)
            require(isfinite(row_height) and 0.0001 <= row_height <= 1,
                    "Unsupported subsequent native row height")
            heights_mm.append(row_height * 1000)
            has_row = True
        rec_start = g_off - ROW_RECORD_BYTES if has_row else g_off
        hit_meta.append((g_off, rec_start, has_row))

    # Bound initial cell text strictly before the second cell/row record
    c0_limit = hit_meta[0][1] if hit_meta else dca_pos
    c0_text, c0_end = unicode_string(data, c0_text_start, c0_limit)

    # Build authoritative ordered row PID list from declared row records
    col_pid_set = set(col_pids)
    row_pids: list[int] = [row0_pid]
    row_pid_set: set[int] = {row0_pid}
    for g_off, _, has_row in hit_meta:
        if has_row:
            require(g_off + 20 <= dca_pos, "Truncated cell owner header after row record")
            cp, rp = unpack_from("<HH", data, g_off + 16)
            require(cp == col_pids[0], "Subsequent row record must own a column-0 cell")
            require(rp not in row_pid_set, f"Ambiguous duplicate row owner ID {rp}")
            require(row_pids[-1] < rp < 0x8000 and rp not in col_pid_set,
                    f"Invalid native row owner ID {rp}")
            row_pids.append(rp)
            row_pid_set.add(rp)

    require(len(row_pids) == rows,
            f"Resolved row owner count ({len(row_pids)}) does not match declared rows ({rows})")

    col_index = {owner_pid: idx for idx, owner_pid in enumerate(col_pids)}
    row_index = {owner_pid: idx for idx, owner_pid in enumerate(row_pids)}

    decoded: list[Cell] = [
        Cell(
            row=0,
            column=0,
            text=c0_text,
            cell_flags=c0_flags,
            owner_row_pid=c0_row_pid,
            owner_column_pid=c0_col_pid,
            text_end=c0_end,
        )
    ]
    seen_positions: set[tuple[int, int]] = {(0, 0)}

    for idx, (g_off, _, _) in enumerate(hit_meta):
        next_limit = hit_meta[idx + 1][1] if idx + 1 < len(hit_meta) else dca_pos
        require(g_off + 28 <= next_limit, "Truncated native cell record")
        cp, rp = unpack_from("<HH", data, g_off + 16)
        require(cp in col_index, f"Unknown or malformed cell column owner ID {cp}")
        require(rp in row_index, f"Unknown or malformed cell row owner ID {rp}")
        require(data[g_off + 20 : g_off + 22] == cell_alias,
                f"Invalid moCellContent_c class reference at offset {g_off + 20}")
        (cflags,) = unpack_from("<I", data, g_off + 22)
        require(data[g_off + 26 : g_off + 28] == text_alias,
                f"Invalid moGenericText_c class reference at offset {g_off + 26}")
        text, text_end = unicode_string(data, g_off + 28, next_limit)

        pos_key = (row_index[rp], col_index[cp])
        require(pos_key not in seen_positions,
                f"Ambiguous duplicate cell ownership at row={pos_key[0]}, column={pos_key[1]}")
        seen_positions.add(pos_key)
        decoded.append(
            Cell(
                row=pos_key[0],
                column=pos_key[1],
                text=text,
                cell_flags=cflags,
                owner_row_pid=rp,
                owner_column_pid=cp,
                text_end=text_end,
            )
        )

    require(len(seen_positions) == expected_cells, "Incomplete cell ownership grid")
    decoded.sort(key=lambda cell: (cell.row, cell.column))
    return tuple(decoded), tuple(heights_mm)


def inspect_layout(data, ext, *, include_cells=False):
    role, metadata, grid_class, column_class, row_class = schema_for(ext)
    require(len(data)>=450 and data[4:4+len(tag("moDisplayTable_c"))]==tag("moDisplayTable_c"),
            "Expected a native display table header")
    version_code, = unpack_from("<I",data)
    grid_tag, row_tag = tag(grid_class), tag(row_class)
    if ext==".sldbomtbt" and version_code==17000:
        bom_grid = tag("moBomGTable_c")
        if bom_grid in data:
            require(grid_tag not in data,"Conflicting native BOM grid declarations")
            grid_tag = bom_grid
    require(data.count(grid_tag)==data.count(row_tag)==1,"Expected unique grid and row declarations")
    first = data.index(grid_tag)+len(grid_tag)
    count, = unpack_from("<H",data,first)
    column = tag(column_class)
    first += 2
    require(data.startswith(column, first) and 1<=count<=128,"Unexpected native column layout")
    row = data.index(row_tag,first)
    column_starts = [first+len(column)]
    aliases = column_end(data,column_starts[0]+12,row-2)
    require(len(aliases)==count-1,"The number of column records does not match the table header")
    column_starts.extend(offset+len(COLUMN_ALIAS) for offset in aliases)
    boundaries = aliases+[row-2]
    cols = []
    for index, (start,end) in enumerate(zip(column_starts,boundaries,strict=True)):
        width, flags = unpack_from(TABLE_WIDTH,data,start)
        require(flags==0 and isfinite(width) and .001<=width<=1,"Unsupported native column width or flags")
        start += 12
        kind = None
        if metadata:
            binding = tag(metadata) if index==0 else DATA_ALIAS
            require(data.startswith(binding,start),"Unexpected native column data type")
            start += len(binding)
            if ext==".sldrevtbt":
                label, end_text = unicode_string(data,start)
                kind, = unpack_from("<I",data,end_text)
            else:
                kind, = unpack_from("<I",data,start)
                label, end_text = unicode_string(data,start+4)
        else:
            require(data[start:start+6]==bytes(6),"Unexpected data on a general column")
            label, end_text = unicode_string(data,start+6)
        require(end_text<=end,"Native column text exceeds its record")
        cols.append(Column(width*1000,kind,label))
    rows, = unpack_from("<H",data,row-2)
    initial_height, = unpack_from("<d",data,row+len(row_tag))
    require(1<=rows<=1000 and isfinite(initial_height) and .0001<=initial_height<=1,
            "Unsupported native row count or height")
    cells, heights = _decode_cells(data, ext, rows, count, metadata, row, row_tag) if include_cells else ((), ())
    return Table(role, version_code, rows, initial_height * 1000, tuple(cols), cells, heights), tuple(column_starts)


def read_table_template(path, *, include_cells=False):
    source = Path(path)
    extension = source.suffix.casefold()
    if extension not in KINDS:
        raise ValueError(f"Unsupported table-template extension {source.suffix}")
    return inspect_layout(source.read_bytes(), extension, include_cells=include_cells)[0]


def write_table_template(content, extension, destination, widths_mm, headings=None, *, general_cells=None):
    destination = Path(destination)
    require(extension in KINDS and destination.suffix.casefold()==extension,
            "The source and output must use the same supported table-template extension")
    old, locations = inspect_layout(content,extension)
    if headings is not None:
        from . import bom_headings, revision_headings

        writer = {bom_headings.EXTENSION: bom_headings.replace_headings,
                  revision_headings.EXTENSION: revision_headings.replace_headings}.get(extension)
        require(writer is not None, "Editable headings require a BOM or Revision table template")
        out = writer(content, headings)
    elif general_cells:
        from .general_cell import EXTENSION, replace_cell

        require(extension == EXTENSION, "Editable General cell text requires a General table template")
        out = content
        for position, text in general_cells.items():
            out = replace_cell(out, text, position)
    else:
        out = bytearray(content)
    for column, width in widths_mm.items():
        require(1<=column<=len(locations) and isfinite(width) and 1<=width<=1000,
                "Column numbers must exist and widths must be between 1 and 1000 mm")
        pack_into("<d",out,locations[column-1],width/1000)
    if widths_mm and extension == ".sldbomtbt" and old.version_code == 17000:
        from . import bom_headings

        bom_headings.refresh_column_geometry(out, [unpack_from("<d", out, at)[0] for at in locations])
    updated, new_locations = inspect_layout(out,extension)
    require(new_locations==locations and old.rows==updated.rows and old.kind==updated.kind,
            "The changed widths affected another table record")
    for index, (before,after) in enumerate(zip(old.columns,updated.columns,strict=True),1):
        require(before.label_or_expression==after.label_or_expression and before.data_kind==after.data_kind
                and abs(widths_mm.get(index,before.width_mm)-after.width_mm)<1e-9,
                "A column failed the width-only verification")
    with destination.open("xb") as target:
        target.write(out)
    return updated


def write_column_widths(source, destination, widths_mm):
    """Write a width-only revision of a table template with a measured layout."""
    source = Path(source)
    return write_table_template(source.read_bytes(), source.suffix.casefold(), destination, widths_mm)


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("paths", type=Path, nargs="+")
    cli.add_argument("--output", type=Path)
    cli.add_argument("--set-width", nargs=2, action="append", metavar=("COLUMN","MM"))
    args = cli.parse_args()
    if args.set_width or args.output:
        if len(args.paths)!=1 or args.output is None or not args.set_width:
            cli.error("Use one source with --output and at least one --set-width COLUMN MM")
        updates = {int(column):float(value) for column,value in args.set_width}
        if len(updates)!=len(args.set_width):
            cli.error("Specify each column width once")
        model = asdict(write_column_widths(args.paths[0],args.output,updates))
        print(json.dumps({"file": args.output.name, **model},ensure_ascii=False))
        raise SystemExit(0)
    for path in args.paths:
        model = asdict(read_table_template(path))
        print(json.dumps({"file": path.name, **model},ensure_ascii=False))
