# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: table equations and property links follow Insert / Delete / Move / Sort.

In SolidWorks a table equation's references follow the table's edits: insert a row above the rows a =SUM(B2:B5)
adds and it becomes =SUM(B3:B6); insert one inside the range and the range grows; delete a row it reads and the
range shrinks (a reference to the deleted cell itself turns into an error); moving a column or sorting the rows
takes the equation cell and its references along. With tableeq050 / tablelink050 the equations and links were
kept by row and column and did not move: after Insert Row the equation's cell no longer showed its result, so the
equation was dropped.

On, drawtableedit's insert_row, insert_column, delete_row, delete_column, move_column and sort_rows also move
the table's equations (SWTableEquations) and property links (SWTableLinks) with their cells, and rewrite each
equation's references: a cell reference follows its cell (deleted: #REF, the equation then shows #ERR); a range's
ends follow their cells, growing with rows / columns inserted inside it and shrinking with rows / columns deleted
from it (all deleted: #REF). The equations are then worked out again. A table with no equations or links is
edited exactly as before.

Off by default until the PC check passes: Preferences parameter "TableReferenceShift" (Mod/FreeWorks/Drawings) =
True, read live (off: as tableeq050 / tablelink050 left it). install() (drawannot calls it when it loads) wraps
those drawtableedit functions when drawtableedit is loaded, else on the first sheet tick.
"""

import json
import re
import sys

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "TableReferenceShift"
EQS = "SWTableEquations"
LINKS = "SWTableLinks"
REF = "#REF"
REF_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]+)(\d+)(?::([A-Za-z]+)(\d+))?(?![A-Za-z0-9_(])")

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def col_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def col_letters(i):
    out = ""
    i += 1
    while i > 0:
        i, rem = divmod(i - 1, 26)
        out = chr(65 + rem) + out
    return out


# --------------------------------------------------------------------------- one axis
class Axis:
    """How one edit moves indexes along rows (or columns): cell(i) -> new index or None (deleted);
    span(a, b) -> the range's new ends or None."""

    def __init__(self, kind, at=None, perm=None):
        self.kind, self.at, self.perm = kind, at, perm or {}

    def cell(self, i):
        if self.kind == "insert":
            return i + 1 if i >= self.at else i
        if self.kind == "delete":
            return None if i == self.at else (i - 1 if i > self.at else i)
        if self.kind == "map":
            return self.perm.get(i, i)
        return i

    def span(self, a, b):
        lo, hi = min(a, b), max(a, b)
        if self.kind == "insert":
            return (lo + 1 if lo >= self.at else lo), (hi + 1 if hi >= self.at else hi)
        if self.kind == "delete":
            if lo == hi == self.at:
                return None
            nlo = lo if lo <= self.at else lo - 1
            nhi = hi - 1 if hi >= self.at else hi
            return nlo, nhi
        if self.kind == "map":
            if lo == hi:
                return self.cell(lo), self.cell(lo)
            idx = [self.cell(i) for i in range(lo, hi + 1)]
            return min(idx), max(idx)             # a sorted range: the rows it read, wherever they went
        return lo, hi


SAME = Axis("none")


def shift_formula(f, rows, cols):
    """formula with its references moved by the row and column edits."""
    def one(m):
        c0, r0 = col_index(m.group(1)), int(m.group(2)) - 1
        if m.group(3) is None:
            r, c = rows.cell(r0), cols.cell(c0)
            if r is None or c is None:
                return REF
            return "%s%d" % (col_letters(c), r + 1)
        c1, r1 = col_index(m.group(3)), int(m.group(4)) - 1
        rs, cs = rows.span(r0, r1), cols.span(c0, c1)
        if rs is None or cs is None:
            return REF
        return "%s%d:%s%d" % (col_letters(cs[0]), rs[0] + 1, col_letters(cs[1]), rs[1] + 1)
    return REF_RE.sub(one, f)


def _load(t, name):
    try:
        return json.loads(getattr(t, name, "") or "{}") if name in t.PropertiesList else {}
    except ValueError:
        return {}


def _save(t, name, data):
    if name in t.PropertiesList:
        text = json.dumps(data, sort_keys=True)
        if getattr(t, name) != text:
            setattr(t, name, text)


def move_cells(t, rows, cols, rewrite=True):
    """The table's equations and links moved by the edit (their formulas rewritten). True when it had any."""
    had = False
    for name in (EQS, LINKS):
        data = _load(t, name)
        if not data:
            continue
        had = True
        out = {}
        for key, e in data.items():
            r, c = (int(x) for x in key.split(","))
            nr, nc = rows.cell(r), cols.cell(c)
            if nr is None or nc is None:
                continue                          # its cell was deleted
            if name == EQS and rewrite:
                e = dict(e, f=shift_formula(e["f"], rows, cols))
            out["%d,%d" % (nr, nc)] = e
        _save(t, name, out)
    return had


def _refresh(t):
    try:
        from . import drawtableedit as DTE, drawtableeq as TQ
        if TQ.enabled():
            TQ.recompute(DTE, t)
    except Exception as error:
        _fw_log("drawtableshift recompute", error)


def _has_any(t):
    return any(getattr(t, n, "") for n in (EQS, LINKS) if n in getattr(t, "PropertiesList", ()))


def _sort_map(before, after):
    """{old row: new row} from the rows before and after a sort (equal rows taken in order)."""
    used, perm = set(), {}
    for i, row in enumerate(before):
        for j, other in enumerate(after):
            if j not in used and other == row:
                used.add(j)
                perm[i] = j
                break
    return perm


def _wrap():
    from . import drawtableedit as DTE
    if getattr(DTE, "_fw_table_shift", False):
        return
    ins_r, ins_c, del_r, del_c = DTE.insert_row, DTE.insert_column, DTE.delete_row, DTE.delete_column
    mov_c, sort_r = DTE.move_column, DTE.sort_rows

    def active(t):
        return enabled() and _has_any(t)

    def insert_row(t, r, above=False, _f=ins_r):
        if not active(t):
            return _f(t, r, above)
        at = _f(t, r, above)
        move_cells(t, Axis("insert", at), SAME)
        _refresh(t)
        return at

    def insert_column(t, c, right=True, _f=ins_c):
        if not active(t):
            return _f(t, c, right)
        at = _f(t, c, right)
        move_cells(t, SAME, Axis("insert", at))
        _refresh(t)
        return at

    def delete_row(t, r, _f=del_r):
        if not active(t):
            return _f(t, r)
        ok = _f(t, r)
        if ok:
            move_cells(t, Axis("delete", r), SAME)
            _refresh(t)
        return ok

    def delete_column(t, c, _f=del_c):
        if not active(t):
            return _f(t, c)
        n = len(DTE.rows(t)[0]) if DTE.rows(t) else 0
        out = _f(t, c)
        if n > 1:
            try:
                move_cells(t, SAME, Axis("delete", c))
                _refresh(t)
            except Exception as error:
                _fw_log("drawtableshift delete column", error)
        return out

    def move_column(t, c, left=True, _f=mov_c):
        if not active(t):
            return _f(t, c, left)
        d = c - 1 if left else c + 1
        ok = _f(t, c, left)
        if ok:
            move_cells(t, SAME, Axis("map", perm={c: d, d: c}))
            _refresh(t)
        return ok

    def sort_rows(t, c, ascending=True, _f=sort_r):
        if not active(t):
            return _f(t, c, ascending)
        before = [list(r) for r in DTE.rows(t)]
        ok = _f(t, c, ascending)
        if ok:
            perm = _sort_map(before, DTE.rows(t))
            move_cells(t, Axis("map", perm=perm), SAME)
            _refresh(t)
        return ok
    DTE.insert_row, DTE.insert_column, DTE.delete_row, DTE.delete_column = \
        insert_row, insert_column, delete_row, delete_column
    DTE.move_column, DTE.sort_rows = move_column, sort_rows
    DTE._fw_table_shift = True


def install(DA):
    if getattr(DA, "_fw_table_shift", False):
        return
    pkg = DA.__name__.rsplit(".", 1)[0]
    if pkg + ".drawtableedit" in sys.modules:
        try:
            _wrap()
        except Exception as error:
            _fw_log("drawtableshift wrap", error)
    from . import drawattach as AT
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        try:
            _wrap()
        except Exception as error:
            _fw_log("drawtableshift wrap", error)
        return changed
    AT.follow_scale = follow_scale
    DA._fw_table_shift = True
