# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native SOLIDWORKS save of revision table and BOM cell texts edited in FreeCAD, measured on SOLIDWORKS's own
one-edit saves (annladder050-r6, runs\\ann-witness-03: T01 empty revision description cell filled in, T02 a date
made shorter, RT1 T05 a BOM header made shorter, each against T00). The Definition matches SOLIDWORKS's (T01, T02 on
RtPlate and RT1), and so do swXmlContents/Tables and the KeyWords cell list (r9, runs\\ann-witness-06: every
capital, digit and punctuation mark, two cells, the APPROVED cell). Save As calls this module while the
TableCellEdit preference is on (the default since SOLIDWORKS opened a FreeCAD-saved edited table, opencheck-cells050).
An emptied cell matches SOLIDWORKS's too (r9 C05). A BOM header cell (it takes the table's format until its first
edit) gets its own character format, its BOM column takes the new title (T05, r10c B01 B02 B04, matched in all
three streams) while Preferences SlddrwBomHeaderEdit is on (on by default: SOLIDWORKS opened one,
opencheck-ann050). g j p q y in a revision table cell: SOLIDWORKS raises the row's texts and flags the row (r9 C02,
r10c D01-D08); written while Preferences SlddrwTableHangingLetters is on (on by default: SOLIDWORKS opened one,
opencheck-hang050). An emptied REV. flags its row (r10c E03). Refused in plain words:
g j p q y in a BOM, a raised row losing its last hanging letter, unmeasured characters, the quantity column's
header (SOLIDWORKS kept it, r10c B03 B04).

What SOLIDWORKS writes for one cell (moCellContent_c > moGenericText_c > moGenTextDataList_c > suObArray):
- the cell's text CString (moGenericText_c, right after its tag);
- one moTextDataChar_c object (40 bytes) per character, after the line head: index twice, font size, the
  character's advance, ascent, descent, the running x, the character; an empty cell has none;
- the suObArray count (characters + 1), the line head's last index (characters - 1, 0 when empty) and its width
  total (float32 of the summed advances).
Every later object reference is renumbered (mfc/insert.py, as for note texts). Advances: the measured 8 pt pixel
widths (PX), or the table font's advance table (textedit.ADVANCES) scaled as the table's other characters are.
"""

import re
import struct

from ..sldasm import container
from . import caches, textedit
from .mfc import insert, renumber, reserialize
from .mfc.walker import WalkError

DEFINITION = "Contents/Definition"
TABLE_CLASSES = ("moRevisionTable_c", "moBomGTable_c", "moGeneralTable_c")
CHAR = struct.Struct("<HII4f6xf2xH")      # tag, index, index, font, advance, ascent, descent, x, character


class CellRefused(Exception):
    """A cell edit the native save does not write; the message says why in plain words."""


def _cstr(data, at):
    if data[at:at + 3] != b"\xff\xfe\xff" or data[at + 3] == 0xFF:
        return None
    n = data[at + 3]
    return data[at + 4:at + 4 + 2 * n].decode("utf-16-le"), 4 + 2 * n


def _cstr_bytes(text):
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16-le")


def cells(data, r=None, a=None):
    """[(table object, [cell dicts in archive order])] for every table of a walked Definition. A cell dict holds
    the text, its moGenericText_c, suObArray, line head and character objects."""
    r = r or renumber.walk(data)
    a = a or reserialize.Archive(data, r)
    out = []
    for t, name in sorted(a.name.items(), key=lambda kv: a.tag_at[kv[0]]):
        if name not in TABLE_CLASSES:
            continue
        sub = sorted(a.subtree(t), key=lambda x: a.tag_at[x])
        found = []
        for c in sub:
            if a.name[c] != "moCellContent_c":
                continue
            inner = sorted(a.subtree(c), key=lambda x: a.tag_at[x])
            texts = [x for x in inner if a.name[x] == "moGenericText_c"]
            formats = [x for x in inner if a.name[x] == "utCharFormat_c"]
            arrays = [x for x in inner if a.name[x] == "suObArray"]
            heads = [x for x in inner if a.name[x] == "moTextDataLineHead_c"]
            chars = [x for x in inner if a.name[x] == "moTextDataChar_c"]
            if len(texts) != 1 or len(arrays) != 1 or len(heads) != 1:
                raise CellRefused("a table cell has an unexpected layout")
            got = _cstr(data, a.body_at[texts[0]])
            if got is None:
                raise CellRefused("a table cell has no text of its own")
            found.append({"text": got[0], "text_at": a.body_at[texts[0]], "text_len": got[1],
                          "array": arrays[0], "head": heads[0], "chars": chars, "format": bool(formats)})
        out.append((t, found))
    return out, r, a


def _check_line(data, a, r, cell):
    """The stored line of a cell: (font, ascent, descent, advances, k) checked against its text."""
    text, chars = cell["text"], cell["chars"]
    count = struct.unpack_from("<H", data, a.body_at[cell["array"]])[0]
    hb = a.body_at[cell["head"]]
    last, font, total = struct.unpack_from("<IIf", data, hb)[1], struct.unpack_from("<f", data, hb + 8)[0], \
        struct.unpack_from("<f", data, hb + 12)[0]
    if count != len(text) + 1 or len(chars) != len(text) or last != max(len(text) - 1, 0):
        raise CellRefused("table cell %r: its character records do not match its text" % text)
    rows = [CHAR.unpack_from(data, a.tag_at[c]) for c in chars]
    run = 0.0
    for i, (row, ch) in enumerate(zip(rows, text)):
        if row[1] != i or row[2] != i or row[-1] != ord(ch) or abs(row[7] - textedit._f32(run)) > 2e-9:
            raise CellRefused("table cell %r: its character records do not match its text" % text)
        run += row[4]
    if rows and total != _f32_total([row[4] for row in rows]):
        raise CellRefused("table cell %r: its width does not match its characters" % text)
    return font, rows


# Table text at 8 pt (font 0.0028222 m) is laid out on a pixel grid: each advance is font * px / 720 with a whole
# px. The px are measured ones only (r6 and r9 witnesses: ann-witness-03, ann-witness-06 C01-C03, every printable
# ASCII character but \\ ^ ` { | } ~): the font's advance table gives them only to a pixel (U: 629 units, 471 px,
# where 0.75 * 629 rounds to 472), so an unmeasured character is refused. Other sizes (the 12.8 pt title row) scale
# linearly.
PX_PER_FONT = 720
DESCENDERS = "gjpqy"
PX = {" ": 199, "!": 212, '"': 223, "#": 519, "$": 399, "%": 558, "&": 545, "'": 142, "(": 266, ")": 266, "*": 306,
      "+": 436, ",": 199, "-": 239, ".": 199, "/": 315, "0": 399, "1": 399, "2": 399, "3": 399, "4": 399, "5": 399,
      "6": 399, "7": 399, "8": 399, "9": 399, ":": 199, ";": 199, "<": 436, "=": 436, ">": 436, "?": 425, "@": 624,
      "A": 533, "B": 413, "C": 585, "D": 536, "E": 386, "F": 349, "G": 628, "H": 492, "I": 163, "J": 347, "K": 425,
      "L": 333, "M": 662, "N": 533, "O": 626, "P": 426, "Q": 627, "R": 437, "S": 359, "T": 307, "U": 471, "V": 506,
      "W": 691, "X": 438, "Y": 426, "Z": 346, "[": 253, "]": 253, "_": 360, "a": 492, "b": 491, "c": 466, "d": 493,
      "e": 468, "f": 226, "g": 484, "h": 439, "i": 144, "j": 146, "k": 361, "l": 144, "m": 675, "n": 439, "o": 471,
      "p": 491, "q": 491, "r": 217, "s": 279, "t": 244, "u": 438, "v": 399, "w": 598, "x": 346, "y": 386, "z": 306}


def _px(ch):
    return PX.get(ch)


def _scale(data, a, r, table_cells, font):
    """A function character -> advance for the table's font, from the table's own characters in that font: linear
    (advance = k * font units) or on the pixel grid. Raises CellRefused when neither fits them all."""
    seen, metrics = [], set()
    for cell in table_cells:
        if not cell["chars"]:
            continue
        f, rows = _check_line(data, a, r, cell)
        if f != font:
            continue
        for row, ch in zip(rows, cell["text"]):
            if ch in textedit.ADVANCES:
                seen.append((row[4], ch))
            metrics.add((row[5], row[6]))
    if not seen or len(metrics) != 1:
        raise CellRefused("the table's font is not the measured default font")
    asc, desc = metrics.pop()
    k = seen[0][0] / textedit.ADVANCES[seen[0][1]]
    if all(abs(w - textedit._f32(textedit.ADVANCES[ch] * k)) < 2e-9 for w, ch in seen):
        return (lambda ch: textedit._f32(textedit.ADVANCES[ch] * k)), asc, desc
    size = round(font / 0.0254 * 72 * 4) / 4 * 0.0254 / 72     # the font size in whole quarter points, exact
    grid = lambda ch: None if _px(ch) is None else textedit._f32(size * _px(ch) / PX_PER_FONT)
    if all(grid(ch) is not None and abs(w - grid(ch)) < 2e-12 for w, ch in seen):
        return grid, asc, desc
    raise CellRefused("the table's font is not the measured default font")


def _f32_total(widths):
    """The line's width total as SOLIDWORKS sums it: in float32, one character at a time (T01)."""
    t = 0.0
    for w in widths:
        t = textedit._f32(t + w)
    return t


def _char_block(tag_size, text, widths, font, asc, desc):
    """New moTextDataChar_c objects for text (their 2-byte class tags are written by insert.rebuild)."""
    out = bytearray()
    run = 0.0
    for i, ch in enumerate(text):
        out += CHAR.pack(0, i, i, font, widths[i], asc, desc, textedit._f32(run), ord(ch))
        run += widths[i]
    return bytes(out)


FORMAT_TAIL = bytes.fromhex("000000000000000000000000000000000000000000000000000000000000"
                            "f03f00000000000000000000000000000000000000000000f03f90010000")


def _own_format(data, cell, old):
    """The insert that gives a cell its own character format where it took the table's (BOM header): the
    format flag (0x18, no object) becomes 1 and a utCharFormat_c follows, the table font at its height in metres
    (T05, r10c B01 B02 B04: Century Gothic 0.0035, points 0)."""
    at = cell["text_at"] + 4 + 2 * len(cell["text"]) + 24
    if data[at:at + 6] != b"\x18\0\0\0\0\0":
        raise CellRefused("table cell %r: its text format is not the measured layout" % old)
    face, height = TABLE_FONT
    name = face.encode("utf-16-le")
    body = b"\xff\xfe\xff" + bytes([len(face)]) + name + struct.pack("<d", height) + FORMAT_TAIL
    return dict(offset=at, replace=6, block=b"\x01\0\0\0" + b"\0\0" + body,
                sites=[(4, "class:utCharFormat_c")], host={})


BOM_HEADER_PARAM = "SlddrwBomHeaderEdit"


def bom_header_on():
    try:
        from .. import params
        return params().GetBool(BOM_HEADER_PARAM, True)
    except Exception:
        return True


# the table font SOLIDWORKS gave the BOM header cells of these drawings (T05, r10c B01 B02 B04), and the text box
# height it wrote with it (0.003 before, the same bits in all four saves)
TABLE_FONT = ("Century Gothic", 0.0035)
FORMAT_LINE = 0.0036716741702379945


def _own_format_height(data, cell, old):
    """The field edit of the cell's text box height for its new format (60 bytes after the format flag's null)."""
    at = cell["text_at"] + 4 + 2 * len(cell["text"]) + 24 + 6 + 60
    if data[at - 12:at - 8] != b"\x01\0\0\0" or struct.unpack_from("<d", data, at)[0] != 0.003:
        raise CellRefused("table cell %r: its text box is not the measured layout" % old)
    return (at, 8, struct.pack("<d", FORMAT_LINE))


def _bom_column(data, a, r, old, new):
    """(insert, field edit) for the BOM column whose title is the header cell's text: the title CString (12 bytes
    into the column) takes the new text and the column's first u16 gets 0x80, "title edited" (r10c B01 B02 B04).
    A column whose first u16 is not 0 (QTY.: 1) kept its title in SOLIDWORKS (B03, B04) and is refused."""
    cols = [o for o, n in a.name.items() if n == "bomTableColumn_c"
            and _cstr(data, a.body_at[o] + 12) is not None and _cstr(data, a.body_at[o] + 12)[0] == old]
    if len(cols) != 1:
        raise CellRefused("table cell %r: its BOM column was not found once" % old)
    b = a.body_at[cols[0]]
    flag = struct.unpack_from("<H", data, b)[0]
    if flag == 1:
        raise CellRefused("table cell %r: the quantity column's header follows the quantity and is not edited "
                          "(as in SOLIDWORKS)" % old)
    if flag not in (0, 0x80):
        raise CellRefused("table cell %r: its BOM column is not the measured layout" % old)
    n = _cstr(data, b + 12)[1]
    return (dict(offset=b + 12, replace=n, block=_cstr_bytes(new), sites=[], host={}),
            (b, 2, struct.pack("<H", 0x80)))


DESCENDERS_PARAM = "SlddrwTableHangingLetters"
# measured on revision tables in the 8 pt table font (line head font 0.0028222222 m): SOLIDWORKS raises every text of
# a row that gets a g j p q y by 1397.25 / 5300000 m in the Definition (bit for bit, r10c D01-D04 D07 D08, both
# drawings) and by 0.000261648394675 m in swXmlContents/Tables, and sets bit 0x20 of the row's byte 10
RAISE_DEF = 1397.25 / 5300000
RAISE_XML = 0.000261648394675
RAISE_FONT = struct.unpack("<f", bytes.fromhex("08f5383b"))[0]     # 8 pt in metres, as float32


def descenders_on():
    try:
        from .. import params
        return params().GetBool(DESCENDERS_PARAM, True)
    except Exception:
        return True


def _cell_row(data, r, a, c):
    """The row object of a cell (its grid object's row pointer, as grid() reads it)."""
    owner = next(o for o in a.name if a.name[o] == "moCellContent_c" and a.tag_at[o] < c["text_at"] < r.ends[o])
    text = next(x for x in a.subtree(owner) if a.name[x] == "moGenericText_c")
    g = struct.unpack_from("<I", data, r.ends[text])[0]
    if g not in a.name or a.name[g] not in ("moRevisionTableGrid_c", "moGrid_c"):
        raise CellRefused("a table cell's grid position was not found")
    b = a.body_at[g]
    col = _target(r, a, b + 14)
    row_at = r.ends[col] if a.tag_at.get(col) == b + 14 else b + 16
    return _target(r, a, row_at)


def _raise_rows(data, r, a, tables, edits, raised_out=None):
    """Field edits raising each revision table row that gets its first g j p q y (r10c): the row's flag bit 0x20
    and every cell's text y (the double 8 bytes after its CString). A raised row that would lose its last hanging
    letter is refused (SOLIDWORKS's lowering is not measured)."""
    fields = []
    new_text = {(ti, ci): new for ti, ci, _old, new in edits}
    done = set()
    for ti, ci, old, new in edits:
        if new == old or a.name[tables[ti][0]] != "moRevisionTable_c":
            continue
        found = tables[ti][1]
        row = _cell_row(data, r, a, found[ci])
        if row is None or a.name.get(row) != "moRevisionTableRow_c" or row in done:
            continue
        done.add(row)
        mates = [k for k, c in enumerate(found) if _cell_row(data, r, a, c) == row]
        hangs = any(set(new_text.get((ti, k), found[k]["text"])) & set(DESCENDERS) for k in mates)
        flag_at = a.tag_at[row] + 10
        raised = data[flag_at] & 0x20
        if raised and not hangs:
            raise CellRefused("table cell %r: the row's last lowercase g j p q y would go; SOLIDWORKS then lowers "
                              "the row's text, which is not saved yet" % old)
        if raised or not hangs:
            continue
        if not descenders_on():
            raise CellRefused("table cell %r: lowercase g j p q y are not saved in a table cell yet (Preferences "
                              "%s is off)" % (new, DESCENDERS_PARAM))
        for k in mates:
            c = found[k]
            if struct.unpack_from("<f", data, a.body_at[c["head"]] + 8)[0] != RAISE_FONT:
                raise CellRefused("table cell %r: hanging letters are measured for the 8 pt table font only" % new)
            y_at = c["text_at"] + c["text_len"] + 8
            y = struct.unpack_from("<d", data, y_at)[0]
            if not 0 < y < 10:
                raise CellRefused("table cell %r: its row's text line is not the measured layout" % new)
            fields.append((y_at, 8, struct.pack("<d", y + RAISE_DEF)))
        fields.append((flag_at, 1, bytes([data[flag_at] | 0x20])))
        if raised_out is not None:
            raised_out.append((ti, ci))
    return fields


def definition_edit(data, edits, widths_out=None, raised_out=None, rev_emptied=()):
    """New Definition with table cell texts changed. edits: [(table index, cell index, old, new)]. widths_out (a
    dict) gets {(table index, cell index): [advance per character]} of the new texts; raised_out (a list) gets
    (table index, cell index) of one cell of each row raised for hanging letters (_raise_rows); rev_emptied:
    (table index, cell index) of emptied REV. cells, whose row's u32 at 662 becomes 1 (r10c E03)."""
    try:
        tables, r, a = cells(data)
    except WalkError as exc:
        raise CellRefused("table edits are not saved yet for this drawing (it holds items the native save does not "
                          "read yet: %s)" % str(exc).split(" at ")[0])
    inserts, fields = [], []
    for ti, ci, old, new in edits:
        if ti >= len(tables) or ci >= len(tables[ti][1]):
            raise CellRefused("table cell %r was not found" % old)
        table_cells = tables[ti][1]
        cell = table_cells[ci]
        if cell["text"] != old:
            raise CellRefused("table cell %r was not found" % old)
        if new == old:
            continue
        if not cell["format"]:
            # a cell that takes the table's format (BOM header): SOLIDWORKS gives it a character format of its own
            # on the first edit (T05, r10c B01 B02 B04); behind its own preference (on: SOLIDWORKS opened one,
            # opencheck-ann050)
            if not bom_header_on():
                raise CellRefused("table cell %r: editing a cell with the table's own text format is not saved yet "
                                  "(Preferences %s is off)" % (old, BOM_HEADER_PARAM))
            inserts.append(_own_format(data, cell, old))
            fields.append(_own_format_height(data, cell, old))
            col_ins, col_field = _bom_column(data, a, r, old, new)
            inserts.append(col_ins)
            fields.append(col_field)
        if len(new) > 254 or "\n" in new or new != new.strip():
            raise CellRefused("table cell %r: use one line of text without leading or trailing spaces" % new)
        bad = sorted(set(c for c in new if c not in PX))
        if bad:
            raise CellRefused("table cell %r: %s is not measured for table text yet (use letters, digits and "
                              "common punctuation)" % (new, " ".join(bad)))
        low = sorted(set(c for c in new if c in DESCENDERS))
        if low and not (a.name[tables[ti][0]] == "moRevisionTable_c" and descenders_on()):
            # r9: SOLIDWORKS raises the whole row's text (and marks the row) for a cell with g j p q y (C02); other
            # lowercase letters keep the layout (C04 "Second"). Written for revision tables (_raise_rows, r10c).
            raise CellRefused("table cell %r: the lowercase letters %s are not saved in a table cell yet (they hang "
                              "below the line; use capitals)" % (new, " ".join(low)))
        hb = a.body_at[cell["head"]]
        font = struct.unpack_from("<f", data, hb + 8)[0]
        if cell["chars"]:
            _check_line(data, a, r, cell)
        else:
            count = struct.unpack_from("<H", data, a.body_at[cell["array"]])[0]
            if count != 1 or struct.unpack_from("<I", data, hb + 4)[0] != 0:
                raise CellRefused("table cell %r: its line is not the usual empty line" % old)
        advance, asc, desc = _scale(data, a, r, table_cells, font)
        known = {}
        for c in table_cells:
            if c["chars"]:
                f, rows = _check_line(data, a, r, c)
                if f == font:
                    for row, ch in zip(rows, c["text"]):
                        known.setdefault(ch, row[4])
        widths = [known[ch] if ch in known else advance(ch) for ch in new]
        if None in widths:
            raise CellRefused("table cell %r: the width of %s at this size is not measured yet"
                              % (new, "".join(sorted(set(ch for ch, w in zip(new, widths) if w is None)))))
        if widths_out is not None:
            widths_out[(ti, ci)] = widths
        block = _char_block(2, new, widths, font, asc, desc)
        sites = [(40 * i, "class:moTextDataChar_c") for i in range(len(new))]
        if cell["chars"]:
            start, end = a.tag_at[cell["chars"][0]], r.ends[cell["chars"][-1]]
        else:
            start = end = r.ends[cell["head"]]
        inserts.append(dict(offset=cell["text_at"], replace=cell["text_len"], block=_cstr_bytes(new), sites=[],
                            host={}))
        inserts.append(dict(offset=start, replace=end - start, block=block, sites=sites, host={}))
        fields += [(a.body_at[cell["array"]], 2, struct.pack("<H", len(new) + 1)),
                   (hb + 4, 4, struct.pack("<I", max(len(new) - 1, 0))),
                   (hb + 12, 4, struct.pack("<f", _f32_total(widths)))]
    if not inserts:
        return data
    fields += _raise_rows(data, r, a, tables, edits, raised_out)
    for ti, ci in rev_emptied:
        row = _cell_row(data, r, a, tables[ti][1][ci])
        if row is None or a.name.get(row) != "moRevisionTableRow_c" \
                or struct.unpack_from("<I", data, a.tag_at[row] + 662)[0] != 0:
            raise CellRefused("table cell %r: its revision row is not the measured layout" % tables[ti][1][ci]["text"])
        fields.append((a.tag_at[row] + 662, 4, struct.pack("<I", 1)))
    out = insert.rebuild(data, r, inserts, fields)
    renumber.walk(out)
    return out


def table_cells_in_order(raw):
    """[[cell texts in archive order] per table] of a drawing (what definition_edit's indices count)."""
    tables, _r, _a = cells(container.parse(raw).get(DEFINITION))
    return [[c["text"] for c in found] for _t, found in tables]


def edit(raw, edits):
    """Container bytes with table cell texts changed (edits as for definition_edit). Raises CellRefused."""
    arch = container.parse(raw)
    data = definition_edit(arch.get(DEFINITION), edits)
    if data is arch.get(DEFINITION):
        return raw
    again = table_cells_in_order(caches.added_view_payload(raw, {DEFINITION: data}))
    for ti, ci, _old, new in edits:
        if again[ti][ci] != new:
            raise CellRefused("the table cell edit did not read back")
    return caches.added_view_payload(raw, {DEFINITION: data})


# ---------------------------------------------------------------- grid positions and swXmlContents

KEYWORDS = "swXmlContents/KeyWords"
TABLES = "swXmlContents/Tables"
XML_TYPE = {"moRevisionTable_c": "Revision", "moBomGTable_c": "BOM", "moGeneralTable_c": "General"}


def _target(r, a, at):
    """The object index a pointer at `at` names (a new object written there, or a reference)."""
    for o, t in a.tag_at.items():
        if t == at:
            return o
    for off, idx, kind in r.refs:
        if off == at and kind == "obj":
            return idx
    return None


def grid(data):
    """[(table class, {(row, column): cell index in archive order})] for every table. Each cell holds the map
    index of its grid object (moCellContent_c, a plain u32 after its text); the grid object points to its column
    and its row (r6 T00: columns and rows numbered by their object order, which is SOLIDWORKS's left-to-right and
    top-to-bottom: T01 row 2 column 2 and T02 row 2 column 3 are the cells SOLIDWORKS changed)."""
    tables, r, a = cells(data)
    out = []
    for t, found in tables:
        refs = []
        for c in found:
            owner = next(o for o in a.name if a.name[o] == "moCellContent_c" and c["text_at"] > a.tag_at[o]
                         and c["text_at"] < r.ends[o])
            text = next(x for x in a.subtree(owner) if a.name[x] == "moGenericText_c")
            g = struct.unpack_from("<I", data, r.ends[text])[0]
            if g not in a.name or a.name[g] not in ("moRevisionTableGrid_c", "moGrid_c"):
                raise CellRefused("a table cell's grid position was not found")
            b = a.body_at[g]
            col = _target(r, a, b + 14)
            row_at = r.ends[col] if a.tag_at.get(col) == b + 14 else b + 16
            row = _target(r, a, row_at)
            if col is None or row is None:
                raise CellRefused("a table cell's grid position was not found")
            refs.append((col, row))
        cols = sorted(set(c for c, _ in refs))
        rows = sorted(set(w for _, w in refs))
        pos = {}
        for i, (c, w) in enumerate(refs):
            key = (rows.index(w), cols.index(c))
            if key in pos:
                raise CellRefused("two table cells share one grid position")
            pos[key] = i
        out.append((a.name[t], pos))
    return out


def _vb(v):
    """A double as SOLIDWORKS writes it in swXmlContents: 15 significant digits, fixed while the digits after the
    point (leading zeros included) number at most 15, else E notation (r9: 0.066538518819958 but
    6.82161730378866E-02 and 2.67353857594728E-02)."""
    import math
    if v == 0:
        return "0"
    m = "%.14E" % v                                            # 15 significant digits
    mant, e = m.split("E")
    e = int(e)
    digits = mant.lstrip("-").replace(".", "").rstrip("0") or "0"
    if e < -1 and (-e - 1) + len(digits) > 15:
        mant = mant.rstrip("0").rstrip(".")
        return "%sE-%02d" % (mant, -e)
    return "%.15G" % v


def _attr(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _cell_text(text):
    """A cell as the KeyWords list holds it: element text, so quotes stay as they are (r9 C03)."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def keywords_edit(body, changes):
    """KeyWords with the cell texts changed: one "<Cell> old</Cell>" each becomes "<Cell> new</Cell>" (SOLIDWORKS
    keeps the cells as an unordered list, one entry per cell, a space before the text: T01, T02)."""
    head, text = body[:1], body[1:].decode("utf-8")
    for old, new in changes:
        was = "<Cell> %s</Cell>" % _cell_text(old)
        if was not in text:
            raise CellRefused("table cell %r was not found in the drawing's search keywords" % old)
        text = text.replace(was, "<Cell> %s</Cell>" % _cell_text(new), 1)
    return head + text.encode("utf-8")


CHARFORMAT = ('<Charformat TypeFace="Century Gothic" PtSize="8" Effects="0" Escapement="0" Line_Spacing="0" '
              'Line_Width="0" WidthFactor="1" UseNewFontWidth="0"/>')


def tables_edit(body, which, changes, raise_rows=()):
    """swXmlContents/Tables with cell texts changed. which: (Table_Type, n-th table of that type); changes:
    [(row, column, old, new, widths)]. A text cell holds three character formats and a Text_Element (text, the
    widths to 6 decimals, its start point: centred in the column, on its row's text line); an empty cell holds one
    format (T00 against T01, T02)."""
    import re
    text = body.decode("utf-8")
    starts = [m.start() for m in re.finditer(r'<Table Table_Type="%s"' % which[0], text)]
    if which[1] >= len(starts):
        raise CellRefused("the table was not found in the drawing's table list")
    t0 = starts[which[1]]
    t1 = text.index("</Table>", t0)
    table = text[t0:t1]
    head = re.match(r'<Table [^>]*TotalWidth="([^"]+)"', table)
    left = re.search(r'<TopleftPt X="([^"]+)"', table)
    widths = {int(m.group(1)): float(m.group(2)) for m in re.finditer(r'<ColumnData Num="(\d+)" Width="([^"]+)"', table)}
    if not head or not left or not widths:
        raise CellRefused("the table's layout was not found in the drawing's table list")
    total, x0 = float(head.group(1)), float(left.group(1))
    if which[0] == "Revision":
        # a revision table lists each column's width to the table's right edge (r6, r9)
        edges = [x0 + total - widths[i] for i in range(len(widths))] + [x0 + total]
    else:
        # a BOM lists each column's own width (r10c B01 B02 B04)
        edges = [x0]
        for i in range(len(widths)):
            edges.append(edges[-1] + widths[i])
    for row in raise_rows:
        # a row raised for hanging letters: every text point of the row moves up (r10c D01-D08)
        rm = re.search(r'<Row RowNum="%d"[^>]*>' % row, table)
        if not rm:
            raise CellRefused("a raised table row was not found in the drawing's table list")
        r_end = table.index("</Row>", rm.end())
        seg = re.sub(r'(<Point X="[^"]+" Y=")([^"]+)(")',
                     lambda m: m.group(1) + _vb(float(m.group(2)) + RAISE_XML) + m.group(3), table[rm.end():r_end])
        table = table[:rm.end()] + seg + table[r_end:]
    for row, col, old, new, ws in changes:
        rm = re.search(r'<Row RowNum="%d"[^>]*>' % row, table)
        if not rm:
            raise CellRefused("table cell %r was not found in the drawing's table list" % old)
        if 'TitleRow="1"' in rm.group(0):
            # a shown title: SOLIDWORKS writes it in every column of the row, centred over the table (ann-witness-18
            # E01, E02); not written here yet (slddrwtabletitle051)
            raise CellRefused("table title %r: editing a shown table title is not saved yet" % old)
        r_end = table.index("</Row>", rm.end())
        cm = re.search(r'<Column ColNum="%d"><Cell [^>]*>' % col, table[rm.end():r_end])
        if not cm:
            raise CellRefused("table cell %r was not found in the drawing's table list" % old)
        c0 = rm.end() + cm.end()
        c1 = table.index("</Cell>", c0)
        cell = table[c0:c1]
        te = re.search(r'<Text_Element Text="([^"]*)"', cell)
        if (te.group(1) if te else "") != _attr(old):
            raise CellRefused("table cell %r: the drawing's table list holds another text" % old)
        props = re.match(r'<CellProps [^>]*/>', cell)
        if not props or (cell.count("<Charformat ") != (3 if te else 1)):
            raise CellRefused("table cell %r: its entry in the drawing's table list is not the usual one" % old)
        # the cell's own character format (a BOM's is in metres, Size="0.0035"; a revision table's in points)
        fmt = re.search(r'<Charformat [^>]*/>', cell)
        fmt = fmt.group(0) if fmt else CHARFORMAT
        if not new:
            # an emptied cell keeps its properties and one character format, as a never-filled one (r9 C05)
            table = table[:c0] + props.group(0) + fmt + table[c1:]
            continue
        ys = [float(y) for y in re.findall(r'<Point X="[^"]+" Y="([^"]+)"/>', table[rm.end():r_end])]
        if not ys:
            raise CellRefused("table cell %r: its row has no text to take its line from" % old)
        x = (edges[col] + edges[col + 1]) / 2 - _f32_total(ws) / 2     # the line width as stored (float32)
        element = ('<Text_Element Text="%s" Angle="0" CellWidthArray="%s"><Point X="%s" Y="%s"/></Text_Element>'
                   % (_attr(new), "".join("%.6f " % w for w in ws), _vb(x), _vb(ys[0])))
        cell = props.group(0) + fmt * 3 + element
        table = table[:c0] + cell + table[c1:]
    return (text[:t0] + table + text[t1:]).encode("utf-8")


def _table_span(text, which):
    starts = [m.start() for m in re.finditer(r'<Table Table_Type="%s"' % which[0], text)]
    if which[1] >= len(starts):
        raise CellRefused("the table was not found in the drawing's table list")
    t0 = starts[which[1]]
    return t0, text.index("</Table>", t0)


def _rev_column(tb, which):
    """The column whose header (row 1) reads REV. in the table list, or None."""
    text = tb.decode("utf-8")
    t0, t1 = _table_span(text, which)
    rm = re.search(r'<Row RowNum="1"[^>]*>(.*?)</Row>', text[t0:t1])
    if rm:
        for cm in re.finditer(r'<Column ColNum="(\d+)">(.*?)</Column>', rm.group(1)):
            if re.search(r'<Text_Element Text="REV\.?"', cm.group(2)):
                return int(cm.group(1))
    return None


def _revision_symbol(tb, which, row, symbol, last):
    """The table list with a revision row's RevisionSymbol (and LastRevisionSymbol for the last row) = symbol."""
    text = tb.decode("utf-8")
    t0, t1 = _table_span(text, which)
    table = text[t0:t1]
    rm = re.search(r'<Row RowNum="%d"[^>]*>' % row, table)
    if not rm:
        raise CellRefused("a revision row was not found in the drawing's table list")
    tag, n = re.subn(r' RevisionSymbol="[^"]*"', ' RevisionSymbol="%s"' % _attr(symbol), rm.group(0), count=1)
    if n != 1:
        raise CellRefused("a revision row in the drawing's table list has no revision symbol")
    table = table[:rm.start()] + tag + table[rm.end():]
    if last:
        table, n = re.subn(r' LastRevisionSymbol="[^"]*"', ' LastRevisionSymbol="%s"' % _attr(symbol), table,
                           count=1)
        if n != 1:
            raise CellRefused("the revision table in the drawing's table list has no last revision symbol")
    return (text[:t0] + table + text[t1:]).encode("utf-8")


def edit_cells(raw, edits):
    """Container bytes with table cell texts changed as SOLIDWORKS saves them: the Definition, the search
    keywords and the table list. edits: [(table index, row, column, old, new)], rows and columns as SOLIDWORKS
    numbers them (row 0 at the top, the title row included). Raises CellRefused with the reason."""
    arch = container.parse(raw)
    data = arch.get(DEFINITION)
    try:
        layout = grid(data)
    except WalkError as exc:
        raise CellRefused("table edits are not saved yet for this drawing (it holds items the native save does not "
                          "read yet: %s)" % str(exc).split(" at ")[0])
    by_cell, nth = [], {}
    seen = {}
    for i, (cls, _pos) in enumerate(layout):
        nth[i] = (XML_TYPE.get(cls, "?"), seen.get(cls, 0))
        seen[cls] = seen.get(cls, 0) + 1
    for ti, row, col, old, new in edits:
        if ti >= len(layout) or (row, col) not in layout[ti][1]:
            raise CellRefused("table cell %r was not found" % old)
        by_cell.append((ti, layout[ti][1][(row, col)], old, new))
    kw = arch.get(KEYWORDS)
    tb = arch.get(TABLES)
    # REV. cells: the row's RevisionSymbol (and the table's LastRevisionSymbol for the last row) follow the text;
    # an emptied REV. also flags its row (r10c E03; the last row's is not measured)
    rev_emptied, symbols = [], []
    for ti, row, col, old, new in edits:
        if new == old or layout[ti][0] != "moRevisionTable_c" or tb is None:
            continue
        if col != _rev_column(tb, nth[ti]):
            continue
        last = row == max(rw for rw, _c in layout[ti][1])
        if not new and last:
            raise CellRefused("table cell %r: emptying the last revision's REV. is not saved yet" % old)
        if not old:
            raise CellRefused("table cell %r: filling an empty REV. is not saved yet" % new)
        if not new:
            rev_emptied.append((ti, layout[ti][1][(row, col)]))
        symbols.append((ti, row, new, last))
    widths, raised = {}, []
    new_data = definition_edit(data, by_cell, widths, raised, rev_emptied)
    if new_data is data:
        return raw
    if kw is None or tb is None:
        raise CellRefused("the drawing has no table list to update")
    changed = [(ti, ci, old, new) for ti, ci, old, new in by_cell if new != old]
    kw = keywords_edit(kw, [(old, new) for _ti, _ci, old, new in changed])
    for ti in sorted(set(e[0] for e in changed)):
        rc = {ci: rcp for rcp, ci in layout[ti][1].items()}
        tb = tables_edit(tb, nth[ti], [rc[ci] + (old, new, widths[(ti, ci)])
                                       for t2, ci, old, new in changed if t2 == ti],
                         raise_rows=[rc[ci][0] for t2, ci in raised if t2 == ti])
    for ti, row, new, last in symbols:
        tb = _revision_symbol(tb, nth[ti], row, new, last)
    out = caches.added_view_payload(raw, {DEFINITION: new_data, KEYWORDS: kw, TABLES: tb})
    again = table_cells_in_order(out)
    for ti, ci, _old, new in by_cell:
        if again[ti][ci] != new:
            raise CellRefused("the table cell edit did not read back")
    return out


PARAM = "TableCellEdit"     # FreeWorks preference: write edited table cells natively (on: SOLIDWORKS opened one, r9)


def enabled():
    try:
        from .. import params
        return params().GetBool(PARAM, True)
    except Exception:
        return True


KIND_CLASS = {"revision": "moRevisionTable_c", "bom": "moBomGTable_c", "general": "moGeneralTable_c"}


def _rc(addr):
    m = re.match(r"^([A-Z]+)(\d+)$", addr)
    if not m:
        raise CellRefused("table cell %s is not a cell address" % addr)
    col = 0
    for ch in m.group(1):
        col = col * 26 + ord(ch) - 64
    return int(m.group(2)) - 1, col - 1


def edit_by_address(raw, kind, before, after):
    """edit_cells for a table shown as a spreadsheet: kind ("revision", "bom"), before {address: text as opened},
    after {address: new text}. The table is the one of that kind whose cells hold the opened texts."""
    data = container.parse(raw).get(DEFINITION)
    try:
        layout = grid(data)
        texts = [[c["text"] for c in found] for _t, found in cells(data)[0]]
    except WalkError as exc:
        raise CellRefused("table edits are not saved yet for this drawing (it holds items the native save does not "
                          "read yet: %s)" % str(exc).split(" at ")[0])
    want = KIND_CLASS.get(kind)
    hits = []
    for ti, (cls, pos) in enumerate(layout):
        if cls != want:
            continue
        ok = True
        for addr, t in before.items():
            rc = _rc(addr)
            if rc in pos and texts[ti][pos[rc]] != t:
                ok = False
        if ok:
            hits.append(ti)
    if len(hits) != 1:
        raise CellRefused("the %s table was not found in the drawing" % kind)
    edits, added = [], {}
    pos = layout[hits[0]][1]
    last_row = max(rw for rw, _c in pos)
    for addr, new in sorted(after.items()):
        row, col = _rc(addr)
        if (row, col) not in pos:
            # one new revision row below the last (revrowadd.py, behind its own switch)
            if kind == "revision" and row == last_row + 1 and any((last_row, col) == k for k in pos):
                from . import revrowadd
                if revrowadd.add_on():
                    added[col] = new
                    continue
                raise CellRefused("adding a revision row is not saved yet (Preferences SlddrwAddRevisionRow is off)")
            raise CellRefused("table cell %s is outside the table" % addr)
        edits.append((hits[0], row, col, texts[hits[0]][pos[(row, col)]], new))
    out = edit_cells(raw, edits)
    if added and any(added.values()):
        from . import revrowadd
        out = revrowadd.add_and_edit(out, added)
    return out
