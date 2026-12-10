# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the second row of a feature control frame is a full frame (the Geometric Tolerance PM's Composite
Frame group, as SolidWorks' Geometric Tolerance Properties' second row).

- Composite frame: the lower row shares the symbol cell, and now takes Diameter, its tolerance, a material
  condition, and Primary, Secondary and Tertiary datums each with its material condition (before: a tolerance
  and one datum only);
- Stacked frame: a second frame under the first with its own symbol (SolidWorks: the second row with Composite
  frame off), with the same fields. Composite and Stacked turn each other off.

Editing a placed frame is drawannotedit's (symbolpick050, "SymbolPickPM"): its PM keeps and restores these fields
too (they are named SWGtol* controls), and its redraw goes through place(), so a stacked frame redraws stacked.

Off by default until the PC check passes: Preferences parameter "GeometricToleranceSecondRow"
(Mod/FreeWorks/Drawings) = True, read each time the PM opens. install() (drawannot calls it when it loads) wraps
GeometricTolerancePanel's build and second_row, and drawannot.gtol_svg (the stacked frame).
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "GeometricToleranceSecondRow"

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


class Stacked(list):
    """A second row that is a frame of its own (its own symbol cell), not a composite frame's lower row."""


# --------------------------------------------------------------------------- the stacked frame drawn
def _frame_width(DA, cells):
    size = DA.TEXT_SIZE
    return sum(max(size * 2.0, DA._text_width(c, size) + 2.5) for c in cells)


def stacked_svg(DA, gtol0, cells, second, at, tip=None, angle=0.0, **kw):
    """Two frames, the second under the first, left edges in line; the leader leaves the first."""
    top, reach = gtol0(cells, at, tip, None, angle=angle, **kw)
    plain = dict((k, v) for k, v in kw.items() if k in ("frame_dash", "frame_width"))
    low, _r = gtol0(list(second), at, None, None, angle=0.0, **plain)
    h = DA.TEXT_SIZE * 2.0
    w1, w2 = _frame_width(DA, cells), _frame_width(DA, second)
    move = "translate(%g %g)" % (-w1 / 2.0 + w2 / 2.0, h)
    if angle:
        move = "rotate(%g) %s" % (-angle, move)
    body = top + '<g transform="%s">%s</g>' % (move, low)
    return body, max(reach, max(w1, w2) / 2.0 + 2 * h)


# --------------------------------------------------------------------------- the PM's second row
def _second_fields(panel):
    """Diameter, condition and three datums with conditions for the lower row, and the Stacked frame choice."""
    from PySide import QtWidgets
    from . import drawannot as DA
    box = panel.composite.parentWidget()
    lay = box.layout()
    panel.stacked = QtWidgets.QCheckBox("Stacked frame", box)
    panel.stacked.setObjectName("SWGtolStacked")
    panel.stacked.setToolTip("A second frame under the first, with its own symbol")
    lay.insertWidget(lay.indexOf(panel.composite) + 1, panel.stacked)
    grid = QtWidgets.QGridLayout()
    panel.csymbol = QtWidgets.QComboBox(box)
    panel.csymbol.setObjectName("SWGtolSymbol2")
    panel.csymbol.addItems([n for n, _ in DA.GTOL])
    panel.csymbol.setCurrentText("Position")
    panel.csymbol_label = QtWidgets.QLabel("Symbol:", box)
    panel.cdia = QtWidgets.QCheckBox("Diameter", box)
    panel.cdia.setObjectName("SWGtolCompositeDiameter")
    panel.cmat = QtWidgets.QComboBox(box)
    panel.cmat.setObjectName("SWGtolCompositeMaterial")
    panel.cmat.addItems([n for n, _ in DA.MATERIAL])
    grid.addWidget(panel.csymbol_label, 0, 0)
    grid.addWidget(panel.csymbol, 0, 1)
    grid.addWidget(panel.cdia, 1, 0)
    grid.addWidget(QtWidgets.QLabel("Condition:", box), 2, 0)
    grid.addWidget(panel.cmat, 2, 1)
    panel.cdatum_mats = []
    panel.cdatums = [panel.cdatum]
    m = QtWidgets.QComboBox(box)
    m.setObjectName("SWGtolCompositePrimaryMaterial")
    m.addItems([k for k, _ in DA.MATERIAL])
    m.setToolTip("Primary datum material condition")
    panel.cdatum_mats.append(m)
    row = 3
    grid.addWidget(QtWidgets.QLabel("Primary condition:", box), row, 0)
    grid.addWidget(m, row, 1)
    for name in ("Secondary", "Tertiary"):
        row += 1
        e = QtWidgets.QLineEdit(box)
        e.setObjectName("SWGtolComposite" + name)
        m = QtWidgets.QComboBox(box)
        m.setObjectName("SWGtolComposite%sMaterial" % name)
        m.addItems([k for k, _ in DA.MATERIAL])
        m.setToolTip("%s datum material condition" % name)
        cell = QtWidgets.QHBoxLayout()
        cell.setSpacing(2)
        cell.addWidget(e, 3)
        cell.addWidget(m, 2)
        grid.addWidget(QtWidgets.QLabel(name + ":", box), row, 0)
        grid.addLayout(cell, row, 1)
        panel.cdatums.append(e)
        panel.cdatum_mats.append(m)
    for cb in [panel.csymbol, panel.cmat] + panel.cdatum_mats:
        cb.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(4)
        cb.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
    lay.addLayout(grid)

    def shown(*_):
        try:
            panel.csymbol.setVisible(panel.stacked.isChecked())          # composite: the first frame's symbol
            panel.csymbol_label.setVisible(panel.stacked.isChecked())
        except RuntimeError:
            return                                                       # the PM is closed

    def one_of(box_on, other):
        if box_on.isChecked() and other.isChecked():
            other.setChecked(False)
        shown()
    panel.stacked.toggled.connect(lambda *_: one_of(panel.stacked, panel.composite))
    panel.composite.toggled.connect(lambda *_: one_of(panel.composite, panel.stacked))
    shown()
    from PySide import QtCore
    QtCore.QTimer.singleShot(0, shown)      # again once an edit has set the fields (its signals blocked)


def second_row(panel):
    """The lower row's cells: composite (the first frame's symbol) or stacked (its own); None when neither."""
    from . import drawannot as DA
    stacked = getattr(panel, "stacked", None)
    on_stacked = stacked is not None and stacked.isChecked()
    if not (panel.composite.isChecked() or on_stacked):
        return None
    name = panel.csymbol.currentText() if on_stacked else panel.symbol.currentText()
    sym = dict(DA.GTOL).get(name, name)
    tol = ("⌀" if panel.cdia.isChecked() else "") + panel.ctol.text().strip() + \
        (dict(DA.MATERIAL).get(panel.cmat.currentText(), "") or "")
    cells = [sym, tol]
    for e, m in zip(panel.cdatums, panel.cdatum_mats):
        t = e.text().strip()
        if t:
            cells.append(t + (dict(DA.MATERIAL).get(m.currentText(), "") or ""))
    return Stacked(cells) if on_stacked else cells


# --------------------------------------------------------------------------- into drawannot
def install(DA):
    if getattr(DA, "_fw_gtol_edit", False):
        return
    gtol0 = DA.gtol_svg

    def gtol_svg(cells, at, tip=None, second=None, angle=0.0, _gtol0=gtol0, **kw):
        if isinstance(second, Stacked) and second:
            return stacked_svg(DA, _gtol0, cells, second, at, tip, angle, **kw)
        return _gtol0(cells, at, tip, second, angle=angle, **kw)
    DA.gtol_svg = gtol_svg
    P = DA.GeometricTolerancePanel
    build0, second0 = P.build, P.second_row

    def build(self, _build0=build0):
        out = _build0(self)
        if enabled():
            try:
                _second_fields(self)
            except Exception as error:
                _fw_log("drawgtoledit fields", error)
        return out

    def second(self, _second0=second0):
        if getattr(self, "stacked", None) is None:
            return _second0(self)
        return second_row(self)
    P.build, P.second_row = build, second
    DA._fw_gtol_edit = True
