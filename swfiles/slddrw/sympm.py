# SPDX-License-Identifier: LGPL-2.1-or-later
"""Double-click a surface finish symbol, datum tag or geometric tolerance of an opened SOLIDWORKS drawing: its
PropertyManager opens with its texts, as in SOLIDWORKS. OK redraws the symbol and keeps the new texts on it
(annsave.TEXT_PROP); Save As writes them natively (symedit.edit_texts) or refuses with the reason.

On by default since SOLIDWORKS opened FreeCAD-saved edits (opencheck-sym050): Preferences "SymbolTextEdit".
"""

import json

from . import annsave, annshow, symedit

PARAM = "SymbolTextEdit"
TITLES = {"surface_finish": "Surface Finish", "datum": "Datum Feature", "gtol": "Geometric Tolerance"}
PIXMAPS = {"surface_finish": "TechDraw_SurfaceFinishSymbols", "datum": "TechDraw_Annotation",
           "gtol": "TechDraw_Annotation"}
# (field, label) as SOLIDWORKS's PropertyManager names them; surface finish fields are the stored text indices
FIELDS = {
    "surface_finish": [("4", "Maximum roughness:"), ("5", "Minimum roughness:"), ("2", "Production method:"),
                       ("0", "Machining allowance:"), ("3", "Sampling length:"), ("1", "Other roughness value:"),
                       ("6", "Roughness spacing:")],
    "datum": [("label", "Label:")],
    "gtol": [("tolerance", "Tolerance 1:"), ("0", "Primary:"), ("1", "Secondary:"), ("2", "Tertiary:")],
}


def enabled():
    try:
        from .. import params
        return params().GetBool(PARAM, True)
    except Exception:
        return True


def layout_symbol(obj):
    """(layout, symbol entry) when obj is a surface finish, datum tag or GD&T frame opened from a SOLIDWORKS
    drawing, else (None, None)."""
    from . import fcbridge
    doc = getattr(obj, "Document", None)
    try:
        layout = json.loads(doc.Meta.get(fcbridge.META_LAYOUT) or "{}")
    except Exception:
        return None, None
    for a in layout.get("symbols", []):
        if a.get("object") == obj.Name and a.get("kind") in FIELDS:
            return layout, a
    return None, None


def current_texts(obj, a):
    """{field: text} as the symbol shows now (edited texts on the object, else the ones read on open)."""
    now = annsave.symbol_texts(a)
    try:
        now.update(json.loads(getattr(obj, annsave.TEXT_PROP, "") or "{}"))
    except ValueError:
        pass
    return now


def check(a, texts):
    """A plain sentence when the new texts cannot be saved in SOLIDWORKS format, else None (the same rules as
    symedit.edit_texts, so OK never keeps an edit Save As would refuse)."""
    old = annsave.symbol_texts(a)
    for field, label in FIELDS[a["kind"]]:
        if field not in old:
            continue
        new = texts.get(field, old[field])
        if new == old[field]:
            continue
        if a["kind"] == "datum" and symedit.datum_label_ok(new):
            return ("The label must be one or two capital letters." if symedit.datum_lengths_on()
                    else "The label must be one capital letter.")
        if "\n" in new:
            return "%s must be one line." % label.rstrip(":")
        if len(new) != len(old[field]) and symedit.length_ok(a["kind"], field, old[field], new):
            if a["kind"] == "gtol" and field != "tolerance" and not (old[field] and new):
                return "%s: %s." % (label.rstrip(":"), symedit.length_ok(a["kind"], field, old[field], new))
            if a["kind"] == "gtol" and symedit.gtol_lengths_on():
                return "%s: %s." % (label.rstrip(":"), symedit.length_ok(a["kind"], field, old[field], new))
            return ("%s keeps %d character%s: texts of another length cannot be saved in SOLIDWORKS format yet."
                    % (label.rstrip(":"), len(old[field]), "" if len(old[field]) == 1 else "s"))
    return None


def apply(obj, a, texts):
    """Keep the new texts on obj and redraw its picture in place (its centre shift noted, so it is not a move)."""
    import FreeCAD as App
    b = dict(a)
    t = list(a.get("texts") or []) + [""] * 10
    for field, value in texts.items():
        if a["kind"] == "surface_finish":
            t[int(field)] = value
        elif a["kind"] == "gtol" and field != "tolerance":
            d = list(b.get("datums") or [])
            if int(field) == len(d) and value:
                d.append(value)   # a secondary datum added (symedit.gtol_datum_ok)
            if int(field) < len(d):
                d[int(field)] = value
                while d and not d[-1]:
                    d.pop()
                b["datums"] = d
        else:
            b[field] = value
    if a["kind"] == "surface_finish":
        b["texts"] = t[:10]
    b["position"] = tuple(a["position"])
    svg, centre = annshow.MAKERS[a["kind"]](b).write()
    if annsave.TEXT_PROP not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", annsave.TEXT_PROP, "FreeCAD", "symbol texts edited in FreeCAD")
        obj.setEditorMode(annsave.TEXT_PROP, 2)
    if annsave.SHIFT_PROP not in obj.PropertiesList:
        obj.addProperty("App::PropertyVector", annsave.SHIFT_PROP, "FreeCAD", "picture centre shift (mm)")
        obj.setEditorMode(annsave.SHIFT_PROP, 2)
    old_shift = getattr(obj, annsave.SHIFT_PROP)
    shift = App.Vector(centre[0] - a["xy"][0], centre[1] - a["xy"][1], 0)
    moved = (obj.X.Value - a["xy"][0] - old_shift.x, obj.Y.Value - a["xy"][1] - old_shift.y)
    setattr(obj, annsave.TEXT_PROP, json.dumps(texts, sort_keys=True))
    setattr(obj, annsave.SHIFT_PROP, shift)
    obj.Symbol = svg
    obj.X, obj.Y = a["xy"][0] + shift.x + moved[0], a["xy"][1] + shift.y + moved[1]


def _panel_class():
    import FreeCAD as App  # noqa: F401  (D._Panel needs a running FreeCAD)
    from PySide import QtWidgets
    from swstyle import drawings as D

    class SymbolTextPanel(D._Panel):
        """SOLIDWORKS-style PropertyManager for an opened symbol's texts."""

        def __init__(self, obj, a):
            self.obj, self.a = obj, a
            self.TITLE, self.PIXMAP = TITLES[a["kind"]], PIXMAPS[a["kind"]]
            page = next((p for p in obj.InList if p.TypeId == "TechDraw::DrawPage"), None)
            super().__init__(page)

        def build(self):
            self.say("Edit the texts, then OK. Texts keep their number of characters for now (the SOLIDWORKS "
                     "drawing saves them in place).")
            now = current_texts(self.obj, self.a)
            box, lay = D._group("Symbol Layout" if self.a["kind"] == "surface_finish" else
                                "Label Settings" if self.a["kind"] == "datum" else "Frame", self.form)
            grid = QtWidgets.QGridLayout()
            self.edits = {}
            row = 0
            if self.a["kind"] == "gtol":
                sym = annshow.GTOL_SYMBOLS.get(self.a.get("symbol"), self.a.get("symbol") or "")
                grid.addWidget(QtWidgets.QLabel("Symbol:", box), row, 0)
                shown = QtWidgets.QLineEdit(sym, box)
                shown.setReadOnly(True)
                shown.setToolTip("Changing the symbol is not saved in SOLIDWORKS format yet.")
                grid.addWidget(shown, row, 1)
                row += 1
            for field, label in FIELDS[self.a["kind"]]:
                if field not in now:
                    continue
                grid.addWidget(QtWidgets.QLabel(label, box), row, 0)
                e = QtWidgets.QLineEdit(now[field], box)
                e.setObjectName("SWSymbolText_" + field)
                if not now[field] and not (self.a["kind"] == "gtol" and field == "1"
                                           and symedit.gtol_datum_on()):
                    e.setReadOnly(True)      # an empty text cannot keep its length once filled in
                    e.setToolTip("Adding a text is not saved in SOLIDWORKS format yet.")
                grid.addWidget(e, row, 1)
                self.edits[field] = e
                row += 1
            lay.addLayout(grid)
            self.lay.addWidget(box)

        def texts(self):
            return {f: e.text() for f, e in self.edits.items()}

        def accept(self):
            why = check(self.a, self.texts())
            if why:
                self.say(why)
                return False
            return super().accept()

        def finish(self):
            texts = self.texts()
            if texts != current_texts(self.obj, self.a):
                apply(self.obj, self.a, texts)

    return SymbolTextPanel


def open_for(obj):
    """Opens the symbol's PropertyManager; returns it, or None when obj is not an opened symbol."""
    import FreeCADGui as Gui
    layout, a = layout_symbol(obj)
    if a is None or Gui.Control.activeDialog():
        return None
    panel = _panel_class()(obj, a)
    Gui.Control.showDialog(panel)
    SHOWN[:] = [panel]
    return panel


SHOWN = []      # the PropertyManager open now (for checks)


_FILTER = []


def hook():
    """Once per session: a double-click on the sheet with one opened symbol selected opens its PropertyManager."""
    import FreeCAD as App
    if _FILTER or not App.GuiUp or not enabled():
        return
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets

    class _DoubleClick(QtCore.QObject):
        def eventFilter(self, watched, event):
            try:
                if event.type() != QtCore.QEvent.MouseButtonDblClick:
                    return False
                if not isinstance(watched.parent(), QtWidgets.QGraphicsView) or not enabled():
                    return False
                sel = Gui.Selection.getSelection()
                if len(sel) != 1 or sel[0].TypeId != "TechDraw::DrawViewSymbol":
                    return False
                if layout_symbol(sel[0])[1] is None:
                    return False
                QtCore.QTimer.singleShot(0, lambda o=sel[0]: open_for(o))
                return True
            except Exception as error:      # a stale wrapper or a closed document: leave the click alone
                import FreeCAD as App
                App.Console.PrintLog("FreeCAD: symbol double-click: %s\n" % error)
                return False

    f = _DoubleClick()
    QtWidgets.QApplication.instance().installEventFilter(f)
    _FILTER.append(f)
