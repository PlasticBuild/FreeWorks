# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add a row to a revision table on native Save As (Definition, KeyWords, swXmlContents/Tables).

Measured on runs\\ann-witness-03 T03 against T00 (SOLIDWORKS added revision C below A and B, RtPlate-A09 and RT1-A09,
the RT1 sheet also holding a BOM table). SOLIDWORKS's new row is the last row copied one row height lower:
- Definition: the last moRevisionTableRow_c (with its first column's grid and cells) is copied after itself and the
  four other grids of its row after the last grid; the copy's y values are the last row's less one row height (the
  difference of the last two rows, to the bit), its row id one more, two "last row" bytes cleared (the row's byte 468
  and each text list's byte 6 from its end); the old last row's cell flags become those of the row above it; the
  table's row count, grid count and its two revision counts go up by one. Every later object reference is renumbered
  (mfc/insert.py);
- KeyWords: the new row's cells join the table's cell list;
- swXmlContents/Tables: the row is copied (RowNum, RowId one more, text points one row lower), Num_Rows and
  TotalHeight grow, the body grid lines are written again for the new row count, and the row's RevisionSymbol and the
  table's LastRevisionSymbol take the new row's REV. text.
The new row's texts are then written as cell edits (celledit.py): SOLIDWORKS filled in the next letter and the date,
FreeCAD writes the texts typed in the new row and leaves the other cells empty. Our Definition, Tables and KeyWords
are SOLIDWORKS's apart from save noise and KeyWords' cell order. On by default (SOLIDWORKS opened one,
opencheck-ann050): Preferences "SlddrwAddRevisionRow"
(Mod/FreeWorks).
"""

import re
import struct

from ..sldasm import container
from . import caches, celledit
from .mfc import insert, renumber, reserialize
from .mfc.walker import WalkError
from .symedit import _own_spans

DEFINITION = "Contents/Definition"
TABLES = "swXmlContents/Tables"
PARAM = "SlddrwAddRevisionRow"
TABLE, ROW, GRID = "moRevisionTable_c", "moRevisionTableRow_c", "moRevisionTableGrid_c"


class RevisionRowRefused(celledit.CellRefused):
    pass


def add_on():
    try:
        from .. import params
        return params().GetBool(PARAM, True)
    except Exception:
        return True


def _require(ok, why):
    if not ok:
        raise RevisionRowRefused(why)


def _region(d, r, lo, hi, name, others):
    """(block, sites, host) for host bytes [lo, hi) copied as insert ``name``; others: {name: (lo, hi)}."""
    regions = dict(others)
    regions[name] = (lo, hi)
    sites, host = [], {}

    def sym(idx):
        at = r.objects[idx][1]
        for nm, (l, h) in regions.items():
            if l <= at < h:
                return ("self@%d" % (at - l)) if nm == name else ("ins:%s@%d" % (nm, at - l))
        host["obj:h%d" % idx] = idx
        return "h%d" % idx
    for at, cname, _oi in r.trace:
        if lo <= at < hi:
            _require(d[at:at + 2] != b"\xff\xff", "the revision table's last row is not the measured layout")
            sites.append((at - lo, "class:" + cname))
    for at, idx, kind in r.refs:
        if lo <= at < hi and kind in ("obj", "big"):
            _require(kind == "obj", "the revision table's last row is not the measured layout")
            sites.append((at - lo, "obj:" + sym(idx)))
    for p in renumber.index_fields(r):
        if lo <= p < hi:
            sites.append((p - lo, "u32:" + sym(struct.unpack_from("<I", d, p)[0])))
    return bytearray(d[lo:hi]), sorted(set(sites)), host


def definition_add(d):
    """(new Definition, row height) with the revision table's last row copied below itself."""
    try:
        r = renumber.walk(d)
    except WalkError as exc:
        raise RevisionRowRefused("adding a revision row is not saved yet for this drawing (it holds items the native "
                                 "save does not read yet: %s)" % str(exc).split(" at ")[0])
    a = reserialize.Archive(d, r)
    tables = [o for o, n in a.name.items() if n == TABLE]
    _require(len(tables) == 1, "adding a revision row is measured for a sheet with one revision table")
    t = tables[0]
    kids = a.children[t]
    rows = [x for _at, k, x in kids if k == "new" and a.name[x] == ROW]
    grids = [(at, k, x) for at, k, x in kids if a.name.get(x) == GRID]
    _require(len(rows) >= 4, "adding a revision row is measured below two revision rows")
    ncol = len(grids) // len(rows)
    _require(len(grids) == ncol * len(rows) and ncol >= 2, "the revision table's grid is not the measured layout")
    last, above = rows[-1], rows[-2]
    g = grids[-ncol:]                    # per row: a reference to the row's first grid, then the others
    g_above = grids[-2 * ncol:-ncol]
    _require(g[0][1] == "obj" and all(k == "new" for _a, k, _x in g[1:]),
             "the revision table's grid is not the measured layout")
    lo1, hi1 = a.tag_at[last], r.ends[last]
    lo2, hi2 = g[0][0], r.ends[g[-1][2]]
    b1, s1, h1 = _region(d, r, lo1, hi1, "b1", {"b2": (lo2, hi2)})
    b2, s2, h2 = _region(d, r, lo2, hi2, "b2", {"b1": (lo1, hi1)})
    col0 = [x for _a, k, x in a.children[last] if k == "new" and a.name[x] == GRID]
    col0_above = [x for _a, k, x in a.children[above] if k == "new" and a.name[x] == GRID]
    _require(len(col0) == 1 and len(col0_above) == 1, "the revision table's rows are not the measured layout")
    # the grid list's first entry points at the new row's own first grid
    s2 = [(o, ("obj:ins:b1@%d" % (a.tag_at[col0[0]] - lo1)) if o == 0 else s) for o, s in s2]
    host = dict(h1)
    host.update(h2)
    cells_last = col0 + [x for _a, _k, x in g[1:]]
    cells_above = col0_above + [x for _a, _k, x in g_above[1:]]
    obj_above = [x for c in [above] + cells_above[1:] for x in a.subtree(c)]
    obj_last = [x for c in [last] + cells_last[1:] for x in a.subtree(c)]
    _require([a.name[x] for x in obj_above] == [a.name[x] for x in obj_last],
             "the revision table's last two rows are not alike")
    rb = a.tag_at[last]
    h = struct.unpack_from("<d", d, a.tag_at[above] + 56)[0] - struct.unpack_from("<d", d, rb + 56)[0]
    _require(0.001 < h < 0.1, "the revision table's row height was not found")

    def put(at, data):
        if lo1 <= at < hi1:
            b1[at - lo1:at - lo1 + len(data)] = data
        elif lo2 <= at < hi2:
            b2[at - lo2:at - lo2 + len(data)] = data
        else:
            raise RevisionRowRefused("the revision table's last row is not the measured layout")
    for xa, xl in zip(obj_above, obj_last):
        if r.ends[xa] - a.tag_at[xa] != r.ends[xl] - a.tag_at[xl]:
            continue
        for (sa, ea), (sl, el) in zip(_own_spans(a, r, xa), _own_spans(a, r, xl)):
            for k in range(0, min(ea - sa, el - sl) - 7):
                va = struct.unpack_from("<d", d, sa + k)[0]
                vl = struct.unpack_from("<d", d, sl + k)[0]
                if va != vl and abs((va - vl) - h) < 1e-12 and 0 < abs(vl) < 10:
                    put(sl + k, struct.pack("<d", vl - h))
    put(rb + 658, struct.pack("<I", struct.unpack_from("<I", d, rb + 658)[0] + 1))
    if d[rb + 468] == 2:
        put(rb + 468, b"\0")
    for x in obj_last:
        if a.name[x] == "moGenTextDataList_c":
            s_, e_ = _own_spans(a, r, x)[-1]
            if e_ - s_ == 42 and d[e_ - 6] == 2:
                put(e_ - 6, b"\0")
    edits = []
    for ca, cl in zip(cells_above, cells_last):
        cc_a = [x for x in a.subtree(ca) if a.name[x] == "moCellContent_c"]
        cc_l = [x for x in a.subtree(cl) if a.name[x] == "moCellContent_c"]
        _require(len(cc_a) == len(cc_l), "the revision table's last two rows are not alike")
        for xa, xl in zip(cc_a, cc_l):
            edits.append((r.ends[xl] - 4, 4, d[r.ends[xa] - 4:r.ends[xa]]))
    rc = a.tag_at[rows[0]] - 2
    _require(struct.unpack_from("<H", d, rc)[0] == len(rows), "the revision table's row count was not found")
    edits.append((rc, 2, struct.pack("<H", len(rows) + 1)))
    gc = grids[0][0] - 2
    _require(struct.unpack_from("<H", d, gc)[0] == len(grids), "the revision table's grid count was not found")
    edits.append((gc, 2, struct.pack("<H", len(grids) + ncol)))
    spans = [s for s in _own_spans(a, r, t) if d.find(b"\xff\xfe\xff", s[0], s[1]) >= 0]
    _require(spans, "the revision table's revision count was not found")
    revs = len(rows) - 2
    cnt = [p for p in range(spans[-1][0], spans[-1][1] - 3) if struct.unpack_from("<I", d, p)[0] == revs]
    _require(len(cnt) >= 2, "the revision table's revision count was not found")
    edits += [(p, 4, struct.pack("<I", revs + 1)) for p in cnt[-2:]]
    ins = [dict(name="b1", offset=hi1, block=bytes(b1), sites=s1, host=host),
           dict(name="b2", offset=hi2, block=bytes(b2), sites=s2, host=host)]
    try:
        out = insert.rebuild(d, r, ins, edits)
        renumber.walk(out)
    except Exception as exc:
        raise RevisionRowRefused("the new revision row did not read back (%s)" % exc)
    return out, h


LINE = '<Line Type="0"><StartPt X="%s" Y="%s"/><EndPt X="%s" Y="%s"/></Line>'


def _body_lines(xs, ys):
    """The body grid lines as SOLIDWORKS lists them (T00, T03): the first two column edges row by row, then each
    other edge down every row, then each row's bottom line cell by cell. ys: the body's top and every row bottom."""
    out = []
    for i in range(len(ys) - 1):
        for x in xs[:2]:
            out.append(LINE % (x, ys[i], x, ys[i + 1]))
    for x in xs[2:]:
        for i in range(len(ys) - 1):
            out.append(LINE % (x, ys[i], x, ys[i + 1]))
    for y in ys[1:]:
        for j in range(len(xs) - 1):
            out.append(LINE % (xs[j], y, xs[j + 1], y))
    return "".join(out)


def _set_attr(tag, name, value):
    new, n = re.subn(r' %s="[^"]*"' % name, ' %s="%s"' % (name, value), tag, count=1)
    _require(n == 1, "the table list's revision table has no %s" % name)
    return new


def tables_add(body, h):
    """swXmlContents/Tables with the revision table's last row copied one row lower (texts as they are)."""
    text = body.decode("utf-8")
    starts = [m.start() for m in re.finditer(r'<Table Table_Type="Revision"', text)]
    _require(len(starts) == 1, "the table list does not hold one revision table")
    t0 = starts[0]
    t1 = text.index("</Table>", t0) + len("</Table>")
    table = text[t0:t1]
    head = re.match(r"<Table [^>]*>", table).group(0)
    rows = list(re.finditer(r'<Row RowNum="(\d+)"[^>]*>.*?</Row>', table))
    _require(len(rows) >= 4, "the table list's revision table is not the measured layout")
    last = rows[-1]
    hm = re.search(r'Height="([^"]+)"', last.group(0))
    _require(hm and abs(float(hm.group(1)) - h) < 1e-9, "the table list's row height is not the drawing's")
    row = last.group(0)
    rtag = re.match(r"<Row [^>]*>", row).group(0)
    rid = re.search(r'RowId="(\d+)"', rtag)
    _require(rid is not None, "the table list's revision row has no id")
    ntag = _set_attr(_set_attr(rtag, "RowNum", int(last.group(1)) + 1), "RowId", int(rid.group(1)) + 1)
    new_row = ntag + re.sub(r'(<Point X="[^"]+" Y=")([^"]+)(")',
                            lambda m: m.group(1) + celledit._vb(float(m.group(2)) - h) + m.group(3), row[len(rtag):])
    # grid lines: the second pen group is the body (the title and header rows are the first)
    g0 = table.index("<GridLines>")
    pens = [m.start() for m in re.finditer(r"<Pen ", table[g0:])]
    _require(len(pens) == 2, "the table list's grid lines are not the measured layout")
    p1 = g0 + pens[1]
    p1_end = table.index(">", p1) + 1
    g1 = table.index("</GridLines>", p1)
    lines = re.findall(r'<Line Type="0"><StartPt X="([^"]+)" Y="([^"]+)"/><EndPt X="([^"]+)" Y="([^"]+)"/></Line>',
                       table[p1_end:g1])
    xs = sorted(set(l[0] for l in lines) | set(l[2] for l in lines), key=float)
    ys = sorted(set(l[1] for l in lines) | set(l[3] for l in lines), key=float, reverse=True)
    _require(_body_lines(xs, ys) == table[p1_end:g1], "the table list's grid lines are not the measured layout")
    ys.append(celledit._vb(float(ys[-1]) - h))
    nhead = _set_attr(head, "Num_Rows", int(re.search(r'Num_Rows="(\d+)"', head).group(1)) + 1)
    nhead = _set_attr(nhead, "TotalHeight",
                      celledit._vb(float(re.search(r'TotalHeight="([^"]+)"', head).group(1)) + h))
    out = (nhead + table[len(head):last.end()] + new_row + table[last.end():p1_end] + _body_lines(xs, ys)
           + table[g1:])
    return (text[:t0] + out + text[t1:]).encode("utf-8")


def tables_symbol(body, row, symbol):
    """The revision row's RevisionSymbol and the table's LastRevisionSymbol set to ``symbol``."""
    text = body.decode("utf-8")
    t0 = text.index('<Table Table_Type="Revision"')
    m = re.match(r"<Table [^>]*>", text[t0:])
    head = _set_attr(m.group(0), "LastRevisionSymbol", celledit._attr(symbol))
    text = text[:t0] + head + text[t0 + m.end():]
    rm = re.compile(r'<Row RowNum="%d"[^>]*>' % row).search(text, t0)
    _require(rm is not None, "the new revision row was not found in the table list")
    text = text[:rm.start()] + _set_attr(rm.group(0), "RevisionSymbol", celledit._attr(symbol)) + text[rm.end():]
    return text.encode("utf-8")


def keywords_add(body, texts):
    """KeyWords with the new row's cells added to the revision table's cell list."""
    raw = body
    i = raw.find(b'Type="Revision Table">')
    _require(i >= 0 and raw.find(b'Type="Revision Table">', i + 1) < 0, "KeyWords does not list one revision table")
    end = raw.find(b"</Table>", i)
    _require(end >= 0, "KeyWords does not list the revision table as measured")
    add = "".join("<Cell> %s</Cell>" % celledit._cell_text(t) for t in texts).encode("utf-8")
    return raw[:end] + add + raw[end:]


def add_row(raw):
    """(container bytes with the revision table's last row copied as a new last row, new row number, its column
    count). The copy holds the last row's texts until they are edited."""
    arch = container.parse(raw)
    data = arch.get(DEFINITION)
    kw, tb = arch.get(caches.KEYWORDS), arch.get(TABLES)
    _require(kw is not None and tb is not None, "the drawing has no table list to update")
    layout = celledit.grid(data)
    tis = [i for i, (cls, _p) in enumerate(layout) if cls == TABLE]
    _require(len(tis) == 1, "adding a revision row is measured for a sheet with one revision table")
    pos = layout[tis[0]][1]
    nrow = max(rw for rw, _c in pos) + 1
    ncol = max(c for _r, c in pos) + 1
    texts = [c["text"] for c in celledit.cells(data)[0][tis[0]][1]]
    last_texts = [texts[pos[(nrow - 1, c)]] for c in range(ncol)]
    new_def, h = definition_add(data)
    out = caches.added_view_payload(raw, {DEFINITION: new_def, caches.KEYWORDS: keywords_add(kw, last_texts),
                                          TABLES: tables_add(tb, h)})
    again = celledit.grid(container.parse(out).get(DEFINITION))
    _require(all((nrow, c) in again[tis[0]][1] for c in range(ncol)), "the new revision row did not read back")
    return out, nrow, ncol


def _rev_column(tb, ncol):
    text = tb.decode("utf-8")
    t0 = text.index('<Table Table_Type="Revision"')
    t1 = text.index("</Table>", t0)
    rm = re.search(r'<Row RowNum="1"[^>]*>(.*?)</Row>', text[t0:t1])
    _require(rm is not None, "the revision table's header row was not found")
    for c in range(ncol):
        cm = re.search(r'<Column ColNum="%d">(.*?)</Column>' % c, rm.group(1))
        if cm and re.search(r'<Text_Element Text="REV\.?"', cm.group(1)):
            return c
    raise RevisionRowRefused("the revision table has no REV. column")


def add_and_edit(raw, row_texts):
    """Container bytes with one revision row added below the last and filled with ``row_texts`` {column: text}
    (columns left out are empty), as SOLIDWORKS saves an added row."""
    out, nrow, ncol = add_row(raw)
    _require(all(0 <= c < ncol for c in row_texts), "a new revision cell is outside the table")
    data = container.parse(out).get(DEFINITION)
    layout = celledit.grid(data)
    ti = [i for i, (cls, _p) in enumerate(layout) if cls == TABLE][0]
    pos = layout[ti][1]
    texts = [c["text"] for c in celledit.cells(data)[0][ti][1]]
    edits = [(ti, nrow, c, texts[pos[(nrow, c)]], row_texts.get(c, "")) for c in range(ncol)]
    out = celledit.edit_cells(out, edits)
    arch = container.parse(out)
    rev = _rev_column(arch.get(TABLES), ncol)
    tb = tables_symbol(arch.get(TABLES), nrow, row_texts.get(rev, ""))
    return caches.added_view_payload(out, {TABLES: tb})
