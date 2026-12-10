# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: an Equation column in a Bill of Materials.

In SolidWorks a BOM column can be an Equation: one equation for the whole column, worked out on every row, from
that row's other columns and its component's custom properties (cost times quantity: each row shows its own
total). Here a BOM column could be Item No., Part Number, Quantity, Custom Property or User Defined only: a
per-row result had to be typed in row by row and did not follow the model.

On:
- the BOM column pop-up's Column type list has Equation, with an Equation box (SWBomColumnEquation); the
  equation is kept with the column (its "eq") and the BOM is updated;
- each row's cell shows the equation worked out for that row: 'TITLE' (single quotes) is that row's value in the
  column titled TITLE ('QTY'), "Property" (double quotes) is the row component's custom property (as a Custom
  Property column reads it: the configuration's, then the custom one), numbers, + - * / and brackets, and
  ROUND(value, places), ABS, MIN, MAX, SUM, AVG of values (table equations' functions: drawtableeq). A text that is
  not a number counts as 0 (SolidWorks' "7*'QTY'" with a text value gives 0); a leading number is read ("12.5 g"
  is 12.5). A wrong equation shows #ERR; the result is written as table equations write it (2 decimals, none for
  a whole number);
- the column follows Update Table and the model as the other columns do, and is kept in a saved BOM template.
A BOM with no Equation column is made exactly as before.

Off by default until the PC check passes: Preferences parameter "BomEquationColumns" (Mod/FreeWorks/Drawings) =
True, read live (off: no Equation in the list; an Equation column keeps its equation, its cells are left empty).
install() (drawannot calls it when it loads) wraps drawtables._column_rows, and drawtablecells' ColumnPopup when
it is loaded (else on the first sheet tick, drawattach.follow_scale).
"""

import re
import sys

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "BomEquationColumns"
KIND = "Equation"
ERR = "#ERR"
QUOTED = re.compile(r"'([^']*)'|\"([^\"]*)\"")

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


def row_value(TQ, eq, titles, row, prop):
    """eq worked out for one row: titles (the column titles), row (its cells), prop(name) its property's text."""
    def num(text):
        v = TQ.number(text)
        return 0.0 if v is None else v

    def one(m):
        if m.group(1) is not None:
            key = m.group(1).strip().upper()
            c = next((i for i, t in enumerate(titles) if str(t).strip().upper() == key), None)
            if c is None:
                raise TQ.FormulaError("no column %r" % m.group(1))
            v = num(row[c] if c < len(row) else "")
        else:
            v = num(prop(m.group(2)))
        return "(%r)" % v
    src = QUOTED.sub(one, eq.strip().lstrip("="))
    if re.search(r"[A-Za-z]+\d", src):
        raise TQ.FormulaError("cell references are for General Tables")
    return TQ.shown(TQ.evaluate(src, lambda r, c: None))


def fill(DT, TQ, rows, metas, cols):
    """rows (from _column_rows) with the Equation columns worked out, row by row."""
    eqs = [(i, c.get("eq", "")) for i, c in enumerate(cols) if c.get("type") == KIND]
    if not eqs:
        return rows
    titles = rows[0]
    for r, meta in enumerate(metas, start=1):
        if r >= len(rows):
            break
        obj, config = meta[4], meta[5]
        for i, eq in eqs:
            if not eq.strip():
                rows[r][i] = ""
                continue
            try:
                rows[r][i] = row_value(TQ, eq, titles, rows[r], lambda p: DT.property_value(obj, p, config))
            except Exception as error:
                _fw_log("drawbomeqcol row", error)
                rows[r][i] = ERR
    return rows


def set_equation_column(DT, t, c, eq, title=None):
    """BOM t's column c made an Equation column with eq; the BOM is updated."""
    from . import drawtablecells as DTC
    cols = DTC._fit_columns(t, DT.columns_of(t))
    old = cols[c]
    if title is None:
        title = old.get("title", "") if old.get("type") in ("User Defined", KIND) else ""
    cols[c] = {"type": KIND, "title": title, "eq": eq}
    doc = t.Document
    doc.openTransaction("Column type")
    try:
        DT.store_columns(t, cols)
        DT.update_table(t)
    finally:
        doc.commitTransaction()
    doc.recompute()
    return cols[c]


def _wrap_popup(DT):
    from . import drawtablecells as DTC
    P = DTC.ColumnPopup
    if getattr(P, "_fw_bom_eq", False):
        return
    init0, apply0 = P.__init__, P.apply

    def __init__(self, t, c, _init0=init0):
        _init0(self, t, c)
        self._fw_eq = None
        if not enabled():
            return
        try:
            from PySide import QtWidgets
            col = DTC._fit_columns(t, DT.columns_of(t))[c]
            if self.kind.findText(KIND) < 0:
                self.kind.addItem(KIND)
            if col.get("type") == KIND:
                self.kind.setCurrentText(KIND)
            self._fw_eq = QtWidgets.QLineEdit(self)
            self._fw_eq.setObjectName("SWBomColumnEquation")
            self._fw_eq.setPlaceholderText("'QTY' * \"Cost\"")
            self._fw_eq.setToolTip("'COLUMN TITLE' is this row's value in that column, \"Property\" its component's "
                                   "custom property; + - * / ( ), ROUND, ABS, MIN, MAX, SUM, AVG")
            self._fw_eq.setText(col.get("eq", ""))
            self.layout().addRow("Equation:", self._fw_eq)
            self._fw_eq.setVisible(col.get("type") == KIND)
            lab = self.layout().labelForField(self._fw_eq)
            if lab is not None:
                lab.setVisible(col.get("type") == KIND)
            self._fw_eq.editingFinished.connect(self.apply)
        except Exception as error:
            _fw_log("drawbomeqcol popup", error)

    def apply(self, *a, _apply0=apply0):
        box = getattr(self, "_fw_eq", None)
        if box is None or not enabled():
            return _apply0(self, *a)
        kind = self.kind.currentText()
        box.setVisible(kind == KIND)
        lab = self.layout().labelForField(box)
        if lab is not None:
            lab.setVisible(kind == KIND)
        self.adjustSize()
        if kind != KIND:
            return _apply0(self, *a)
        self.prop.setEnabled(False)
        col = DTC._fit_columns(self.t, DT.columns_of(self.t))[self.c]
        if col.get("type") == KIND and col.get("eq", "") == box.text():
            return
        set_equation_column(DT, self.t, self.c, box.text())
        s = DTC.STATE.get("overlay")
        if s is not None and getattr(s, "shown", False):
            s.place()
    P.__init__, P.apply = __init__, apply
    P._fw_bom_eq = True


def install(DA):
    if getattr(DA, "_fw_bom_eq", False):
        return
    from . import drawtables as DT
    rows0 = DT._column_rows

    def _column_rows(rows, metas, cols, user, _rows0=rows0):
        out = _rows0(rows, metas, cols, user)
        if enabled() and any(c.get("type") == KIND for c in cols or []):
            try:
                from . import drawtableeq as TQ
                out = fill(DT, TQ, out, metas, cols)
            except Exception as error:
                _fw_log("drawbomeqcol fill", error)
        return out
    DT._column_rows = _column_rows
    pkg = DA.__name__.rsplit(".", 1)[0]
    if pkg + ".drawtablecells" in sys.modules:
        try:
            _wrap_popup(DT)
        except Exception as error:
            _fw_log("drawbomeqcol wrap", error)
    from . import drawattach as AT
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        try:
            _wrap_popup(DT)
        except Exception as error:
            _fw_log("drawbomeqcol wrap", error)
        return changed
    AT.follow_scale = follow_scale
    DA._fw_bom_eq = True
