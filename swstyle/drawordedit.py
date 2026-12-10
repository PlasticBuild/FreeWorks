# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a placed ordinate dimension set opens a PropertyManager on a pick, as the other symbols do
(drawannotedit, symbolpick050).

The Ordinate Dimension PM on the picked set:
- Ordinate: Horizontal or Vertical (a change puts the text line on the matching side, as Re-Align does).
- Text Line: which side of the view the values are on (Above/Below, or Right/Left) and how far from the view,
  in sheet mm, and Re-Align (back to the document's offset from the model). SolidWorks drags the line of values;
  the set is tied to its view here (it moves with it), so its line is set in the PM.
- Options: Unit precision, Jog lines, Display as chain dimension.
Each change redraws the set in place (same zero, same points, still following the model); OK keeps the changes as
one undo step, Cancel takes them back, a click off it closes the PM keeping them. Layer acts on it.

Before this a placed ordinate set opened nothing on a pick: the line of values stayed where the first click put
it (or where Re-Align put it), and the precision and chain display could not be changed at all (only the
right-click Jog, Add To Ordinate and Re-Align Ordinate).

Off by default until the PC check passes: Preferences parameter "OrdinatePickPM" (Mod/FreeWorks/Drawings) = True,
with drawannotedit's "SymbolPickPM" (its pick path). install() (drawannot calls it when it loads) adds the kind to
drawannotedit (KINDS, editable, edit_symbol). Neither drawannotedit.py nor drawdimtools.py is changed.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "OrdinatePickPM"
KIND = "Ordinate"
PRECISIONS = ("None", ".1", ".12", ".123", ".1234")
SIDES = {"h": ("Above", "Below"), "v": ("Right", "Left")}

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


def _view(s):
    return s.Document.getObject(str(getattr(s, "SWOrdinateView", "") or ""))


def editable(obj):
    return (enabled() and getattr(obj, "SWAnnotation", "") == KIND and
            getattr(obj, "TypeId", "") == "TechDraw::DrawViewSymbol" and
            "SWOrdinatePoints" in obj.PropertiesList and _view(obj) is not None)


def line_place(s):
    """(side, distance mm) of the set's text line from its view."""
    from . import drawdimtools as DT
    x0, y0, x1, y1 = DT.view_box(_view(s))
    d = s.SWOrdinateDirection if s.SWOrdinateDirection in SIDES else "h"
    lo, hi = (y0, y1) if d == "h" else (x0, x1)
    line = float(s.SWOrdinateLine)
    if line >= (lo + hi) / 2.0:
        return SIDES[d][0], max(0.0, line - hi)
    return SIDES[d][1], max(0.0, lo - line)


def line_at(s, direction, side, dist):
    """The text line (view-relative mm) on side of the view, dist from it."""
    from . import drawdimtools as DT
    x0, y0, x1, y1 = DT.view_box(_view(s))
    lo, hi = (y0, y1) if direction == "h" else (x0, x1)
    return hi + dist if side == SIDES[direction][0] else lo - dist


def settings(s):
    from . import drawdimtools as DT
    n, jog, chain = DT.ordinate_options(s)
    side, dist = line_place(s)
    return {"direction": s.SWOrdinateDirection, "side": side, "dist": dist, "precision": n, "jog": jog,
            "chain": chain}


def apply(s, v):
    """The set redrawn with settings v."""
    from . import drawdimtools as DT
    d = v["direction"] if v["direction"] in SIDES else "h"
    side = v["side"] if v["side"] in SIDES[d] else SIDES[d][0]
    s.SWOrdinateDirection = d
    s.SWOrdinateLine = line_at(s, d, side, float(v["dist"]))
    DT.set_ordinate_options(s, precision=int(v["precision"]), jog=bool(v["jog"]), as_chain=bool(v["chain"]))
    ok = DT.redraw_ordinate(s)
    if getattr(s, "SWLayer", ""):
        try:
            from . import drawpmparts as PP
            PP.apply_layer(s)                   # the layer's look on the new drawing
        except Exception as error:
            _fw_log("drawordedit layer", error)
    return ok


def _panel_class():
    from PySide import QtWidgets
    from . import drawdimtools as DT, drawings as D

    class OrdinateEditPanel(D._Panel):
        """The Ordinate Dimension PM of a placed ordinate set."""
        TITLE = "Ordinate Dimension"
        PIXMAP = "TechDraw_ExtensionCreateHorizCoordDimension"
        LAYER = True

        def build(self):
            box, lay = D._group("Ordinate", self.form)
            self.dir = QtWidgets.QComboBox(box)
            self.dir.setObjectName("SWOrdEditDirection")
            self.dir.addItems(["Horizontal", "Vertical"])
            lay.addWidget(self.dir)
            self.lay.addWidget(box)
            box, lay = D._group("Text Line", self.form)
            self.side = QtWidgets.QComboBox(box)
            self.side.setObjectName("SWOrdEditSide")
            lay.addWidget(self.side)
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel("Offset from view:", box))
            self.dist = QtWidgets.QDoubleSpinBox(box)
            self.dist.setObjectName("SWOrdEditOffset")
            self.dist.setRange(0.0, 500.0)
            self.dist.setDecimals(2)
            self.dist.setSingleStep(1.0)
            self.dist.setSuffix("mm")
            row.addWidget(self.dist)
            lay.addLayout(row)
            self.realign = QtWidgets.QPushButton("Re-Align", box)
            self.realign.setObjectName("SWOrdEditReAlign")
            self.realign.setToolTip("The line of values back at the document's offset from the model")
            lay.addWidget(self.realign)
            self.lay.addWidget(box)
            box, lay = D._group("Options", self.form)
            self.prec = QtWidgets.QComboBox(box)
            self.prec.setObjectName("SWOrdEditPrecision")
            self.prec.addItems(PRECISIONS)
            self.prec.setToolTip("Unit precision")
            lay.addWidget(self.prec)
            self.jog = QtWidgets.QCheckBox("Jog lines", box)
            self.jog.setObjectName("SWOrdEditJog")
            lay.addWidget(self.jog)
            self.chain = QtWidgets.QCheckBox("Display as chain dimension", box)
            self.chain.setObjectName("SWOrdEditChain")
            lay.addWidget(self.chain)
            self.lay.addWidget(box)
            self.dir.currentIndexChanged.connect(self._sides)

        def _direction(self):
            return "h" if self.dir.currentIndex() == 0 else "v"

        def _sides(self, *_):
            keep = self.side.currentIndex()
            self.side.blockSignals(True)
            self.side.clear()
            self.side.addItems(list(SIDES[self._direction()]))
            self.side.setCurrentIndex(max(0, keep))
            self.side.blockSignals(False)

        def show(self, v):
            self.dir.setCurrentIndex(0 if v["direction"] == "h" else 1)
            self._sides()
            self.side.setCurrentText(v["side"])
            self.dist.setValue(float(v["dist"]))
            self.prec.setCurrentIndex(max(0, min(int(v["precision"]), self.prec.count() - 1)))
            self.jog.setChecked(bool(v["jog"]))
            self.chain.setChecked(bool(v["chain"]))

        def settings(self):
            return {"direction": self._direction(), "side": self.side.currentText(), "dist": self.dist.value(),
                    "precision": max(0, self.prec.currentIndex()), "jog": self.jog.isChecked(),
                    "chain": self.chain.isChecked()}

        def widgets(self):
            return [self.dir, self.side, self.dist, self.prec, self.jog, self.chain]

        def signals(self):
            return [self.dir.currentIndexChanged, self.side.currentIndexChanged, self.dist.valueChanged,
                    self.prec.currentIndexChanged, self.jog.toggled, self.chain.toggled]

        def realign_offset(self):
            return float(DT.offsets(self.doc)[0])
    return OrdinateEditPanel


def edit_ordinate(obj, page=None):
    """The Ordinate Dimension PM on a placed set: its settings shown, each change drawn at once."""
    from PySide import QtCore
    from . import drawannotedit as AE, drawings as D
    if not editable(obj):
        return None
    if page is None:
        page = next((o for o in obj.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = _panel_class()(page)
    pn.editing = obj
    pn.made = [obj]                     # Layer acts on it
    pn.sheet_click = lambda p: False    # clicks go on to the sheet while it is open
    pn.sheet_move = lambda p: None
    for w in pn.widgets():
        w.blockSignals(True)
    try:
        pn.show(settings(obj))
    finally:
        for w in pn.widgets():
            w.blockSignals(False)
    if getattr(obj, "SWLayer", "") and getattr(pn, "layer", None) is not None:
        pn.layer.setCurrentText(obj.SWLayer)
    message = "Change the ordinate dimension's settings, then OK."

    def changed():
        pn._fw_pending = False
        try:
            apply(obj, pn.settings())
            pn.doc.recompute()
            pn.say(message)
        except Exception as error:
            pn.say("The ordinate dimension could not be drawn with these settings: %s" % error)

    def later(*_):
        if not getattr(pn, "_fw_pending", False):
            pn._fw_pending = True
            QtCore.QTimer.singleShot(0, changed)

    def realign():
        pn.dist.setValue(pn.realign_offset())     # its valueChanged redraws
    for sig in pn.signals():
        sig.connect(later)
    pn.realign.clicked.connect(realign)
    pn.say(message)
    D._show(pn)
    AE.EDIT[:] = [pn]
    return pn


def install(DA):
    if getattr(DA, "_fw_ordinate_edit", False):
        return
    from . import drawannotedit as AE
    if KIND not in AE.KINDS:
        AE.KINDS = tuple(AE.KINDS) + (KIND,)
    editable0, edit0 = AE.editable, AE.edit_symbol

    def editable_(obj, _editable0=editable0):
        if getattr(obj, "SWAnnotation", "") == KIND:
            return editable(obj)
        return _editable0(obj)

    def edit_symbol(obj, page=None, _edit0=edit0):
        if getattr(obj, "SWAnnotation", "") == KIND:
            return edit_ordinate(obj, page)
        return _edit0(obj, page)
    AE.editable, AE.edit_symbol = editable_, edit_symbol
    DA._fw_ordinate_edit = True
