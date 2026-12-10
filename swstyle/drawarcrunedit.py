# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a placed arc length dimension or angular running dimension opens its PropertyManager on a pick, as
the other symbols do (drawannotedit, symbolpick050; chamfer dimensions: drawchamferedit).

- Arc length: a Dimension PM with Tolerance/Precision (None, Basic, Bilateral, Symmetric, Limit, MIN, MAX, the
  maximum and minimum variation, unit precision) and Dimension Text (the text around <DIM>, Arc symbol). Before
  this an arc length could only show its value at the precision it was made with.
- Angular running: the Angular Running Dimension PM with Unit precision, Extension line arcs and Display as chain
  dimension. Before this those came from Document Properties when it was made and could not be changed.

Each change redraws it in place (same object, same arc or vertices, where it is); OK keeps the changes as one undo
step, Cancel takes them back, a click off it closes the PM keeping them. Layer acts on it. Both still follow the
model afterwards: an angular running dimension keeps its settings through drawdimtools.refresh_angular_running
(it reads SWAngularStyle); an arc length's tolerance and text are put back after drawdimtools.refresh_arc_lengths
redraws it (install() wraps it).

Off by default until the PC check passes: Preferences parameter "ArcAngularDimensionEdit"
(Mod/FreeWorks/Drawings) = True, with drawannotedit's "SymbolPickPM" (its pick path). install() (drawannot calls
it when it loads) adds the kinds to drawannotedit (KINDS, editable, edit_symbol). Neither drawannotedit.py nor
drawdimtools.py is changed.
"""

import re

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "ArcAngularDimensionEdit"
ARC, RUN = "ArcLength", "AngularRunning"
PRECISIONS = ("None", ".1", ".12", ".123", ".1234")
TEXT, TOL, SYMBOL = "SWArcLengthText", "SWArcLengthTolerance", "SWArcLengthSymbol"
ARC_MARK = "⌢"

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


def _page(obj, page=None):
    from . import drawings as D
    return page or next((o for o in obj.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()


def _view(obj, prop):
    return obj.Document.getObject(str(getattr(obj, prop, "") or ""))


def editable(obj):
    if not enabled() or getattr(obj, "TypeId", "") != "TechDraw::DrawViewSymbol":
        return False
    kind = getattr(obj, "SWAnnotation", "")
    if kind == ARC:
        return "SWArcLengthGeom" in obj.PropertiesList and _view(obj, "SWArcLengthView") is not None
    if kind == RUN:
        return "SWAngularPoints" in obj.PropertiesList and _view(obj, "SWAngularView") is not None
    return False


def _new_prop(obj, name, doc):
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", name, "FreeCAD", doc)


# --------------------------------------------------------------------------- arc length
def arc_settings(obj):
    """{precision, tol (kind, max, min), text, symbol} of an arc length dimension."""
    from . import drawdimtools as DT
    bits = (str(getattr(obj, TOL, "") or "None|0|0").split("|") + ["0", "0"])[:3]
    try:
        tol = (bits[0] or "None", float(bits[1]), float(bits[2]))
    except ValueError:
        tol = ("None", 0.0, 0.0)
    sym = str(getattr(obj, SYMBOL, "") or "")
    return {"precision": int(getattr(obj, "SWArcLengthPrecision", 2)), "tol": tol,
            "text": str(getattr(obj, TEXT, "") or "<DIM>"),
            "symbol": DT.arc_symbol(obj.Document) if sym == "" else sym == "1"}


def arc_text(value, s):
    from . import drawdimtools as DT
    n = max(0, int(s["precision"]))
    kind, plus, minus = s["tol"]
    dim = DT.tol_text(value, ("%%.%df" % n) % value, kind, plus, minus, n)
    if s["symbol"]:
        dim = ARC_MARK + dim
    return s["text"].replace("<DIM>", dim) if "<DIM>" in s["text"] else s["text"]


def redraw_arc(obj, s, page=None):
    """The arc length dimension drawn again with settings s, on its arc as the view has it, where it is."""
    from . import drawannot as DA, drawannotedit as AE, drawdimtools as DT, drawings as D
    view = _view(obj, "SWArcLengthView")
    cx, cy, r = (float(v) for v in obj.SWArcLengthGeom.split(","))
    got = DT.follow_arc(view, cx, cy, r)
    if got is None:
        return False
    i, c, rad, a, b = got
    picks = (("arc", i, c, rad), ("point", -1, a), ("point", -1, b))
    page = _page(obj, page)
    x0, y0 = D.view_position(view)
    ax, ay = (float(v) for v in obj.SWArcLengthAt.split(","))
    out, value, reach = DT._arc_body(page, view, picks, (x0 + ax, y0 + ay), int(s["precision"]))
    text = arc_text(value, s)
    out[-1] = re.sub(r">[^<]*</text>$", lambda _m: ">%s</text>" % DA._esc(text), out[-1])
    AE._redraw(obj, lambda: DA.svg_symbol(page, ARC, "".join(out), reach, (x0, y0), obj.Label, ARC))
    obj.SWArcLengthPrecision = int(s["precision"])
    obj.SWArcLengthValue = value
    _new_prop(obj, TOL, "Arc length tolerance: kind|max|min")
    _new_prop(obj, TEXT, "Arc length dimension text (<DIM> = the value)")
    _new_prop(obj, SYMBOL, "Arc symbol: 1 / 0, empty = Document Properties")
    setattr(obj, TOL, "|".join(str(x) for x in s["tol"]))
    setattr(obj, TEXT, s["text"])
    setattr(obj, SYMBOL, "1" if s["symbol"] else "0")
    return True


def _custom(obj):
    return any(getattr(obj, p, "") for p in (TOL, TEXT, SYMBOL))


def _panel_class():
    from PySide import QtWidgets
    from . import drawdimtools as DT, drawings as D

    class ArcLengthPanel(D._Panel):
        """The Dimension PM of a placed arc length dimension."""
        TITLE = "Dimension"
        PIXMAP = "TechDraw_LengthDimension"
        LAYER = True

        def build(self):
            box, lay = D._group("Tolerance/Precision", self.form)
            self.tol = QtWidgets.QComboBox(box)
            self.tol.setObjectName("SWArcLenTolerance")
            self.tol.addItems(DT.CHAMFER_TOLERANCES)
            lay.addWidget(self.tol)
            row = QtWidgets.QHBoxLayout()
            self.plus = QtWidgets.QDoubleSpinBox(box)
            self.plus.setObjectName("SWArcLenMax")
            self.minus = QtWidgets.QDoubleSpinBox(box)
            self.minus.setObjectName("SWArcLenMin")
            for w, t, v in ((self.plus, "Maximum variation", 0.1), (self.minus, "Minimum variation", -0.1)):
                w.setRange(-1000, 1000)
                w.setDecimals(3)
                w.setSingleStep(0.01)
                w.setValue(v)
                w.setToolTip(t)
                row.addWidget(w)
            lay.addLayout(row)
            self.prec = QtWidgets.QComboBox(box)
            self.prec.setObjectName("SWArcLenPrecision")
            self.prec.addItems(PRECISIONS)
            self.prec.setToolTip("Unit precision")
            lay.addWidget(self.prec)
            self.lay.addWidget(box)
            box, lay = D._group("Dimension Text", self.form)
            self.text = QtWidgets.QLineEdit("<DIM>", box)
            self.text.setObjectName("SWArcLenText")
            self.text.setToolTip("<DIM> is the value")
            lay.addWidget(self.text)
            self.symbol = QtWidgets.QCheckBox("Arc symbol", box)
            self.symbol.setObjectName("SWArcLenSymbol")
            lay.addWidget(self.symbol)
            self.lay.addWidget(box)
            self.tol.currentTextChanged.connect(self.spins)
            self.spins(self.tol.currentText())

        def spins(self, kind):
            self.plus.setVisible(kind in ("Bilateral", "Symmetric", "Limit"))     # hidden, never greyed
            self.minus.setVisible(kind in ("Bilateral", "Limit"))

        def settings(self):
            return {"precision": max(0, self.prec.currentIndex()),
                    "tol": (self.tol.currentText(), self.plus.value(), self.minus.value()),
                    "text": self.text.text() or "<DIM>", "symbol": self.symbol.isChecked()}

        def show(self, s):
            self.tol.setCurrentText(s["tol"][0])
            self.plus.setValue(s["tol"][1])
            self.minus.setValue(s["tol"][2])
            self.prec.setCurrentIndex(max(0, min(int(s["precision"]), self.prec.count() - 1)))
            self.text.setText(s["text"])
            self.symbol.setChecked(bool(s["symbol"]))
            self.spins(self.tol.currentText())

        def widgets(self):
            return [self.tol, self.plus, self.minus, self.prec, self.text, self.symbol]

        def signals(self):
            return [self.tol.currentTextChanged, self.plus.valueChanged, self.minus.valueChanged,
                    self.prec.currentIndexChanged, self.text.editingFinished, self.symbol.toggled]
    return ArcLengthPanel


# --------------------------------------------------------------------------- angular running
def run_settings(obj):
    try:
        prec, arcs, chain = (int(v) for v in str(obj.SWAngularStyle).split(","))
    except Exception:
        prec, arcs, chain = 2, 1, 0
    return {"precision": prec, "arcs": bool(arcs), "chain": bool(chain)}


def redraw_run(obj, s, page=None):
    from . import drawannot as DA, drawannotedit as AE, drawdimtools as DT, drawings as D
    view = _view(obj, "SWAngularView")
    pts = [tuple(float(v) for v in q.split(",")) for q in obj.SWAngularPoints.split(";")]
    out, vals, reach = DT._angular_body(view, pts[0], pts[1], pts[2:], int(s["precision"]), bool(s["arcs"]),
                                        bool(s["chain"]))
    page = _page(obj, page)
    x0, y0 = D.view_position(view)
    AE._redraw(obj, lambda: DA.svg_symbol(page, RUN, "".join(out), reach, (x0, y0), obj.Label, RUN))
    obj.SWAngularValues = vals
    obj.SWAngularStyle = "%d,%d,%d" % (int(s["precision"]), bool(s["arcs"]), bool(s["chain"]))
    return True


def run_controls(pn):
    """The Angular Running Dimension PM's options group (its own: the making PM takes Document Properties)."""
    from PySide import QtWidgets
    from . import drawings as D
    box, lay = D._group("Options", pn.form)
    pn.prec = QtWidgets.QComboBox(box)
    pn.prec.setObjectName("SWAngRunPrecision")
    pn.prec.addItems(PRECISIONS)
    pn.prec.setToolTip("Unit precision")
    lay.addWidget(pn.prec)
    pn.arcs = QtWidgets.QCheckBox("Extension line arcs", box)
    pn.arcs.setObjectName("SWAngRunArcs")
    lay.addWidget(pn.arcs)
    pn.chain = QtWidgets.QCheckBox("Display as chain dimension", box)
    pn.chain.setObjectName("SWAngRunChain")
    lay.addWidget(pn.chain)
    pn.lay.insertWidget(max(0, pn.lay.count() - 1), box)       # above the stretch
    pn.settings = lambda: {"precision": max(0, pn.prec.currentIndex()), "arcs": pn.arcs.isChecked(),
                           "chain": pn.chain.isChecked()}

    def show(s):
        pn.prec.setCurrentIndex(max(0, min(int(s["precision"]), pn.prec.count() - 1)))
        pn.arcs.setChecked(bool(s["arcs"]))
        pn.chain.setChecked(bool(s["chain"]))
    pn.show = show
    pn.widgets = lambda: [pn.prec, pn.arcs, pn.chain]
    pn.signals = lambda: [pn.prec.currentIndexChanged, pn.arcs.toggled, pn.chain.toggled]


# --------------------------------------------------------------------------- the PM on a pick
def edit(obj, page=None):
    """The PM on a placed arc length or angular running dimension: its settings shown, each change drawn."""
    from PySide import QtCore
    from . import drawannotedit as AE, drawdimtools as DT, drawings as D
    if not editable(obj):
        return None
    page = _page(obj, page)
    if page is None:
        return None
    _wrap_refresh()
    kind = obj.SWAnnotation
    if kind == ARC:
        pn = _panel_class()(page)
        current, redraw = arc_settings(obj), redraw_arc
        message = "Change the arc length dimension's settings, then OK."
    else:
        pn = DT.AngularRunningPanel(page)
        run_controls(pn)
        current, redraw = run_settings(obj), redraw_run
        message = "Change the angular running dimension's settings, then OK."
    pn.editing = obj
    pn.made = [obj]                     # Layer acts on it
    pn.sheet_click = lambda p: False    # clicks go on to the sheet while it is open
    pn.sheet_move = lambda p: None
    pn.finish = lambda: None            # OK makes nothing new
    for w in pn.widgets():
        w.blockSignals(True)
    try:
        pn.show(current)
    finally:
        for w in pn.widgets():
            w.blockSignals(False)
    if getattr(obj, "SWLayer", "") and getattr(pn, "layer", None) is not None:
        pn.layer.setCurrentText(obj.SWLayer)

    def changed():
        pn._fw_pending = False
        try:
            if not redraw(obj, pn.settings(), page):
                pn.say("The arc is no longer in the view; the dimension is left as it is.")
                return
            pn.doc.recompute()
            pn.say(message)
        except Exception as error:
            pn.say("The dimension could not be drawn with these settings: %s" % error)

    def later(*_):
        if not getattr(pn, "_fw_pending", False):
            pn._fw_pending = True
            QtCore.QTimer.singleShot(0, changed)
    for sig in pn.signals():
        sig.connect(later)
    pn.say(message)
    D._show(pn)
    AE.EDIT[:] = [pn]
    return pn


def _wrap_refresh():
    """An arc length redrawn by the model follow gets its own tolerance, text and arc symbol back."""
    from . import drawdimtools as DT
    if getattr(DT.refresh_arc_lengths, "_fw_arc_keep", False):
        return
    refresh0 = DT.refresh_arc_lengths

    def refresh_arc_lengths(doc, _refresh0=refresh0):
        before = {o.Name: o.Symbol for o in doc.Objects if getattr(o, "SWAnnotation", "") == ARC and _custom(o)}
        out = _refresh0(doc)
        for name, sym in before.items():
            o = doc.getObject(name)
            if o is not None and o.Symbol != sym:
                try:
                    redraw_arc(o, arc_settings(o))
                except Exception as error:
                    _fw_log("drawarcrunedit refresh", error)
        return out
    refresh_arc_lengths._fw_arc_keep = True
    DT.refresh_arc_lengths = refresh_arc_lengths


def install(DA):
    if getattr(DA, "_fw_arc_run_edit", False):
        return
    from . import drawannotedit as AE
    AE.KINDS = tuple(AE.KINDS) + tuple(k for k in (ARC, RUN) if k not in AE.KINDS)
    editable0, edit0 = AE.editable, AE.edit_symbol

    def editable_(obj, _editable0=editable0):
        if getattr(obj, "SWAnnotation", "") in (ARC, RUN):
            return editable(obj)
        return _editable0(obj)

    def edit_symbol(obj, page=None, _edit0=edit0):
        if getattr(obj, "SWAnnotation", "") in (ARC, RUN):
            return edit(obj, page)
        return _edit0(obj, page)
    AE.editable, AE.edit_symbol = editable_, edit_symbol
    DA._fw_arc_run_edit = True
    try:
        _wrap_refresh()             # drawdimtools may not be loaded yet: done again on the first edit
    except Exception as error:
        _fw_log("drawarcrunedit wrap refresh", error)
