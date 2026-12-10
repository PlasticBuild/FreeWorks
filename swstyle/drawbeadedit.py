# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a placed Caterpillar or End Treatment is edited in its PropertyManager.

Picking a caterpillar on the sheet opens the Caterpillar PM on it (bead radius, spacing, Reverse direction as
placed); picking an end treatment opens the End Treatment PM (type Filled / Concave / Convex, weld size). Each
change redraws it at once along the same view edge. Clicking another edge in a view moves it there (a caterpillar
goes along the edge clicked; an end treatment goes to the end of the edge nearest the click). OK keeps the changes
as one undo step; Cancel puts it back. One placed before this (no saved settings) is refused in plain words in
the status bar: delete it and add it again.

Before this a placed caterpillar or end treatment could not be changed: picking it opened nothing.

Off by default until the PC check passes: Preferences parameter "WeldBeadEdit" (Mod/FreeWorks/Drawings) = True,
read each time (no restart). install() (drawannot calls it when it loads) wraps drawannot.make_caterpillar and
make_end_treatment (they keep their settings on the symbol), CaterpillarPanel's and EndTreatmentPanel's
sheet_click, and drawselect's pick watcher.
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "WeldBeadEdit"
OPTIONS = "SWBeadOptions"
KINDS = {"Caterpillar": "CaterpillarPanel", "EndTreatment": "EndTreatmentPanel"}
NAMES = {"Caterpillar": "caterpillar", "EndTreatment": "end treatment"}
REFUSED = ("This %s was added before it could be edited, so its settings were not kept. "
           "Delete it and add it again to edit it.")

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


def options_of(obj):
    try:
        return json.loads(getattr(obj, OPTIONS, "") or "{}") if OPTIONS in obj.PropertiesList else {}
    except Exception:
        return {}


def keep(obj, opts):
    if OPTIONS not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", OPTIONS, "FreeCAD", "settings of the weld bead (edit)")
        try:
            obj.setPropertyStatus(OPTIONS, "Hidden")
        except Exception as error:
            _fw_log("drawbeadedit hide", error)
    setattr(obj, OPTIONS, json.dumps(opts))


class _Target:
    """The edited symbol, standing in for the new one the maker would add: properties it already has are kept."""

    def __init__(self, obj):
        object.__setattr__(self, "_obj", obj)

    def addProperty(self, kind, name, *args):
        if name not in self._obj.PropertiesList:
            self._obj.addProperty(kind, name, *args)
        return self

    def __getattr__(self, name):
        return getattr(self._obj, name)

    def __setattr__(self, name, value):
        setattr(self._obj, name, value)


class _Into:
    """While open: drawannot.svg_symbol draws into obj (its symbol and place) instead of adding a symbol."""

    def __init__(self, DA, obj):
        self.DA, self.obj = DA, obj

    def __enter__(self):
        DA, obj = self.DA, self.obj
        self.make0 = DA.svg_symbol
        target = _Target(obj)

        def svg_symbol(page, name, body, reach, at, label, kind):
            font = DA.doc_font(page.Document)
            if font:
                body = DA.with_font(body, font)
            obj.Symbol = DA.symbol_svg(body, reach)
            obj.X, obj.Y = float(at[0]), float(at[1])
            return target
        DA.svg_symbol = svg_symbol
        return target

    def __exit__(self, *exc):
        self.DA.svg_symbol = self.make0
        return False


def _vec(p):
    return App.Vector(float(p[0]), float(p[1]), 0)


def redraw(DA, panel, obj):
    """The edited caterpillar or end treatment drawn again from the PM's values, on its own edge."""
    o = options_of(obj)
    page = panel.page
    view = page.Document.getObject(o.get("view", ""))
    if view is None:
        panel.say("The view this was on is gone.")
        return
    with _Into(DA, obj):
        if obj.SWAnnotation == "Caterpillar":
            e = dict(DA.edges(view)).get(int(o.get("edge", -1)))
            if e is None:
                panel.say("The edge this was on is gone from the view.")
                return
            DA.make_caterpillar(page, view, int(o["edge"]), e, panel.radius.value(), panel.spacing.value(),
                                panel.flip.isChecked())
        else:
            DA.make_end_treatment(page, view, _vec(o["end"]), _vec(o["other"]), tuple(o["side"]),
                                  panel.kind.currentText(), panel.size.value())


def say_refused(kind):
    text = REFUSED % NAMES.get(kind, "item")
    try:
        import FreeCADGui as Gui
        Gui.getMainWindow().statusBar().showMessage(text, 10000)
    except Exception as error:
        _fw_log("drawbeadedit status", error)
    App.Console.PrintMessage("FreeCAD: %s\n" % text)


def edit_bead(obj, page=None):
    """SolidWorks: picking a caterpillar or end treatment opens its PM on it. The panel, or None (refused)."""
    from . import drawannot as DA, drawings as D, drawpmparts as PP
    kind = getattr(obj, "SWAnnotation", "")
    if kind not in KINDS:
        return None
    o = options_of(obj)
    if not o:
        say_refused(kind)
        return None
    if page is None:
        page = next((p for p in obj.InList if p.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = getattr(DA, KINDS[kind])(page)
    widgets = [pn.radius, pn.spacing, pn.flip] if kind == "Caterpillar" else [pn.kind, pn.size]
    for w in widgets:
        w.blockSignals(True)
    if kind == "Caterpillar":
        pn.radius.setValue(float(o.get("radius", 1.5)))
        pn.spacing.setValue(float(o.get("spacing", 1.5)))
        pn.flip.setChecked(bool(o.get("flip", False)))
    else:
        pn.kind.setCurrentText(str(o.get("kind", "Filled")))
        pn.size.setValue(float(o.get("w", 3.0)))
    for w in widgets:
        w.blockSignals(False)
    layer = getattr(pn, "layer", None)
    if layer is not None:
        name = getattr(obj, "SWLayer", "") or PP.NONE_LAYER
        if layer.findText(name) >= 0:
            layer.setCurrentText(name)
    pn._fw_beadedit = obj
    pn.made = [obj]
    pn.say("Edit the %s, then OK. Click another edge to move it there." % NAMES[kind])

    def go(*_):
        try:
            redraw(DA, pn, obj)
            obj.Document.recompute()
        except Exception as error:
            _fw_log("drawbeadedit redraw", error)
    pn._fw_redraw = go
    if kind == "Caterpillar":
        pn.radius.valueChanged.connect(go)
        pn.spacing.valueChanged.connect(go)
        pn.flip.toggled.connect(go)
    else:
        pn.kind.currentTextChanged.connect(go)
        pn.size.valueChanged.connect(go)
    D._show(pn)
    return pn


# --------------------------------------------------------------------------- into drawannot and drawselect
def install(DA):
    if getattr(DA, "_fw_bead_edit", False):
        return
    cat0, end0 = DA.make_caterpillar, DA.make_end_treatment

    def make_caterpillar(page, view, i, e, radius=1.5, spacing=1.5, flip=False, _cat0=cat0):
        obj = _cat0(page, view, i, e, radius, spacing, flip)
        if obj is not None and enabled():
            try:
                keep(obj, {"view": view.Name, "edge": int(i), "radius": float(radius), "spacing": float(spacing),
                           "flip": bool(flip)})
            except Exception as error:
                _fw_log("drawbeadedit keep caterpillar", error)
        return obj

    def make_end_treatment(page, view, end, other, side, kind="Filled", w=3.0, _end0=end0):
        obj = _end0(page, view, end, other, side, kind, w)
        if obj is not None and enabled():
            try:
                keep(obj, {"view": view.Name, "end": [end.x, end.y], "other": [other.x, other.y],
                           "side": [float(side[0]), float(side[1])], "kind": kind, "w": float(w)})
            except Exception as error:
                _fw_log("drawbeadedit keep end", error)
        return obj
    DA.make_caterpillar, DA.make_end_treatment = make_caterpillar, make_end_treatment
    for name in KINDS.values():
        _wrap_click(DA, getattr(DA, name))
    DA.edit_bead = edit_bead
    DA._fw_bead_edit = True
    try:
        from . import drawselect
        watch(drawselect)
    except Exception as error:
        _fw_log("drawbeadedit watch", error)


def _wrap_click(DA, P):
    click0 = P.sheet_click

    def sheet_click(self, p, _click0=click0):
        obj = getattr(self, "_fw_beadedit", None)
        if obj is None:
            return _click0(self, p)
        with _Into(DA, obj):                 # the edge clicked: the PM's own pick, drawn into the edited one
            out = _click0(self, p)
        self.made = [obj]
        return out
    P.sheet_click = sheet_click


def watch(DS):
    """drawselect's pick watcher: a caterpillar or end treatment picked on the sheet opens its PM."""
    W = DS._Watcher
    update0 = W.update
    if getattr(update0, "_fw_bead_edit", False):
        return

    def update(self, _update0=update0):
        out = _update0(self)
        if not (enabled() and DS.ENABLED[0]):
            return out
        try:
            import FreeCADGui as Gui
            from PySide import QtGui, QtWidgets
            from . import drawings as D
            sel = Gui.Selection.getSelection()
            if len(sel) != 1 or getattr(sel[0], "SWAnnotation", "") not in KINDS:
                return out
            page = D.active_page()
            gv = D.page_view(page) if page is not None else None
            under = QtWidgets.QApplication.widgetAt(QtGui.QCursor.pos())
            if gv is not None and (under is gv.viewport() or DS.FROM_ANYWHERE[0]) and not Gui.Control.activeDialog():
                DS.hook_page(page)
                edit_bead(sel[0], page)
        except Exception as error:
            _fw_log("drawbeadedit pick", error)
        return out
    update._fw_bead_edit = True
    for k in ("_fw_gtol_edit", "_fw_symbol_edit"):
        if getattr(update0, k, False):
            setattr(update, k, True)
    W.update = update
