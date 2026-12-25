# SPDX-License-Identifier: LGPL-2.1-or-later
"""The value boxes of a dimension on stock FreeCAD: SolidWorks' Modify box (packages 12 and 15c,
EditDatumDialog.cpp) and the "Make Dimension Driven?" question (package 12b, Utils.cpp
askDrivenState). The Modify box edits the dimension inside the transaction that is open when it
runs: the check (Enter) commits it, the cross (Esc) aborts it; rebuild puts the value into the
sketch with the box still open; reverse negates a horizontal or vertical dimension; the thumbwheel
steps the value (Alt a tenth, Ctrl ten steps); Units shows the value in another unit."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


from .. import viewpixel
import math
import re

import FreeCAD as App
import FreeCADGui as Gui

from PySide import QtCore, QtGui, QtWidgets

try:
    from PySide import QtSvg
except ImportError:  # pragma: no cover
    QtSvg = None

SKETCHER_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher"

CHECK_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="M2.5 8.5l3.5 3.5 7.5-8" '
             'fill="none" stroke="#1e9e3a" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>')
CROSS_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9" '
             'fill="none" stroke="#d6282b" stroke-width="2.4" stroke-linecap="round"/></svg>')
REBUILD_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
               '<rect x="4.5" y="0.75" width="7" height="14.5" rx="3.5" fill="#3a3a3a"/>'
               '<circle cx="8" cy="4.6" r="2.3" fill="#f2c200"/><circle cx="8" cy="11.4" r="2.3" fill="#29b34a"/></svg>')
REVERSE_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
               '<path d="M1.5 8h13M1.5 8l3.5-3.5M1.5 8l3.5 3.5M14.5 8L11 4.5M14.5 8L11 11.5" fill="none" '
               'stroke="#2b5fb4" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>')
LENGTH_UNITS = (("Millimeters", "mm", 1.0), ("Centimeters", "cm", 10.0), ("Meters", "m", 1000.0),
                ("Microns", "um", 0.001), ("Inches", "in", 25.4), ("Feet", "ft", 304.8))
ANGLE_UNITS = (("Degrees", "deg", 1.0), ("Radians", "rad", 180.0 / math.pi))

DIMENSIONAL = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle", "Weight", "SnellsLaw")

DRIVEN, DRIVING, CANCEL = "driven", "driving", "cancel"
MARK_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
            '<rect x="2" y="3" width="12" height="10" fill="none" stroke="#555" stroke-width="1.2"/>'
            '<path d="M4 10h8M4 10l2-1.5M4 10l2 1.5M12 10l-2-1.5M12 10l-2 1.5M5 5.5h6" fill="none" '
            'stroke="#2b5fb4" stroke-width="1.2" stroke-linecap="round"/></svg>')
FUNCTIONS = ("sin", "cos", "tan", "sec", "cosec", "cotan", "arcsin", "arccos", "atn", "arcsec", "arccosec",
             "arccotan", "abs", "exp", "log", "sqr", "int", "sgn", "pi")
# SolidWorks' function names that FreeCAD's expressions spell otherwise
FREECAD_FUNCTIONS = {"atn": "atan", "arcsin": "asin", "arccos": "acos", "sqr": "sqrt", "int": "trunc",
                     "sgn": "sgn", "log": "log"}


FLAT = 1e-7             # rv30: a line shorter or a radius smaller than this (mm) has no shape
FLAT_ERROR = "the value leaves a line with no length or a circle with no radius"


def set_datum(sketch, index, quantity, kind=None):
    from ..ordinatealign import keep_outside_rows
    with keep_outside_rows(sketch):
        if kind in (None, "DistanceX"):
            from . import holdstill
            if holdstill.resize_floating_rectangle(sketch, index, quantity):
                return
        if kind in (None, "Radius", "Diameter", "Distance"):
            from . import holdstill
            if kind in (None, "Distance") and holdstill.resize_free_gap(sketch, index, quantity):
                return
            if kind != "Distance" and holdstill.resize_free_arc(sketch, index, quantity):
                return
        set_value(sketch, index, quantity)


def set_value(sketch, index, quantity, hold=None):
    """A new value for dimension index. With Mod/FreeWorks NativeSketchDimHold on (swfiles.sw_dim_hold, off by
    default), the end SOLIDWORKS keeps stays put and the other end moves (featcap-08/09); otherwise, or without
    that module, FreeCAD's plain setDatum (its solver spreads the change over both ends).
    hold: what to keep still instead (holdstill.set_datum)."""
    try:
        native = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeSketchDimHold", False)
    except Exception:
        native = False
    if not native:
        # holdstill050: Sketcher/General FwSolveMoveLeast (on by default) holds the start and the line's direction
        # (featcapr5 107). NativeSketchDimHold, when on, wins: it was there first.
        from . import holdstill
        # a feature's own dimension comes here too, dressed as a sketch (featuredimshow._Adapter): it has no lines to hold
        if holdstill.enabled() and getattr(sketch, "TypeId", "") == "Sketcher::SketchObject":
            holdstill.set_datum(sketch, index, quantity, hold)
            return
    try:
        from swfiles import sw_dim_hold
    except ImportError:
        sketch.setDatum(index, quantity)
        return
    sw_dim_hold.set_datum(sketch, index, quantity)


def freecad_expression(doc, text, target=None):
    """A typed equation (SolidWorks' form: "Width" * 2, sqr(...)) as a FreeCAD expression; target, (sketch, path),
    is the dimension it goes on (its numbers are in the part's unit)."""
    out = text.strip().lstrip("=")
    try:
        from .. import equations
        out = equations.to_freecad(doc, out, target=target)
    except Exception as _fw_err:
        _fw_log("fwsketch/modifybox.py:71", _fw_err)
    def fn(m):
        return FREECAD_FUNCTIONS.get(m.group(1).lower(), m.group(1)) + "("
    out = __import__("re").sub(r"\b(atn|arcsin|arccos|sqr|int)\s*\(", fn, out)
    out = __import__("re").sub(r"\bsec\s*\(([^()]*)\)", r"(1/cos(\1))", out)
    out = __import__("re").sub(r"\bcosec\s*\(([^()]*)\)", r"(1/sin(\1))", out)
    out = __import__("re").sub(r"\bcotan\s*\(([^()]*)\)", r"(1/tan(\1))", out)
    out = __import__("re").sub(r"\barcsec\s*\(([^()]*)\)", r"acos(1/(\1))", out)
    out = __import__("re").sub(r"\barccosec\s*\(([^()]*)\)", r"asin(1/(\1))", out)
    out = __import__("re").sub(r"\barccotan\s*\(([^()]*)\)", r"atan(1/(\1))", out)
    return out


def global_variables(doc):
    try:
        from .. import equations
        return [n for n, _v, _e in equations.variables(doc)]
    except Exception:
        return []


MARK_PROP = "FWDimensionMarks"


def marked(sketch, index):
    """Mark dimension to be imported into a drawing: on unless taken off (SolidWorks' default)."""
    name = sketch.Constraints[index].Name or ""
    off = (getattr(sketch, MARK_PROP, "") or "").split("\n")
    return not name or name not in off


def set_marked(sketch, index, on):
    c = sketch.Constraints[index]
    if not c.Name:
        n = 1
        used = {k.Name for k in sketch.Constraints if k.Name}
        while "D%d" % n in used:
            n += 1
        sketch.renameConstraint(index, "D%d" % n)
    name = sketch.Constraints[index].Name
    if MARK_PROP not in sketch.PropertiesList:
        sketch.addProperty("App::PropertyString", MARK_PROP, "FreeCAD", "Dimensions not imported into drawings")
        try:
            sketch.setEditorMode(MARK_PROP, 2)
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:116", _fw_err)
    off = [n for n in (getattr(sketch, MARK_PROP, "") or "").split("\n") if n and n != name]
    if not on:
        off.append(name)
    setattr(sketch, MARK_PROP, "\n".join(off))

CONFIG_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
              '<rect x="1.5" y="2" width="7" height="5" fill="#d8a43a" stroke="#6b4e12"/>'
              '<rect x="4.5" y="6" width="7" height="5" fill="#e8c35c" stroke="#6b4e12"/>'
              '<path d="M12 12.5l2 2.5 2-2.5z" fill="#3a3a3a"/></svg>')
THIS_CONFIG, ALL_CONFIGS = "this", "all"


def _configs():
    """The ConfigurationManager helper (swstyle/configs.py, the assemblies thread), or None."""
    try:
        from .. import configs
        return configs
    except Exception:
        return None


def unique_dimension_name(sketch, index=None):
    """SolidWorks' D1, D2, ... for a dimension with no name."""
    from .. import configs
    used = {c.Name for c in sketch.Constraints if c.Name}
    used |= configs.names_in_table(sketch)      # a deleted D1 that has sizes per configuration: not used again
    n = 1
    # Reserve names for the unnamed dimensions that came before this one.
    # These are display names only. Leave model constraints untouched.
    prior = 0 if index is None else sum(
        not c.Name and c.Type in DIMENSIONAL for c in sketch.Constraints[:index])
    for _ in range(prior + 1):
        while "D%d" % n in used:
            n += 1
        n += 1
    return "D%d" % (n - 1)


def _frame_scaled_sketch(sketch, factor=None):
    """Keep the first scaled sketch in place on screen, fitting if it still clips."""
    try:
        if App.ActiveDocument != sketch.Document:
            return
        view = Gui.ActiveDocument.ActiveView
        width, height = view.getSize()
        if min(width, height) <= 0:
            return
        # The cached Shape may still have the pre-edit bounds until recompute.
        # Project the solved local geometry through the sketch and its parent.
        if hasattr(sketch, "getGlobalPlacementOf"):
            owner, path = sketch, ""
            while True:
                parent = owner.getParentGeoFeatureGroup()
                if parent is None:
                    break
                path = owner.Name + "." + path
                owner = parent
            placement = sketch.getGlobalPlacementOf(sketch, owner, path)
        else:
            placement = sketch.getGlobalPlacement()
        if factor is not None and factor > 0:
            try:
                camera = view.getCameraOrientation()
                node = view.getCameraNode()
                if hasattr(node, "height"):
                    # The sketch scales about its local origin. Scale only the
                    # in-plane pan and orthographic field, keeping depth intact.
                    normal = camera.multVec(App.Vector(0, 0, 1))
                    old = App.Vector(*node.position.getValue().getValue())
                    delta = old - placement.Base
                    pan = delta - normal * delta.dot(normal)
                    field_height = node.height.getValue() * factor
                    if 1e-7 < field_height < 1e12:
                        node.position.setValue(*tuple(old + pan * (factor - 1)))
                        node.height.setValue(field_height)
            except Exception as error:
                _fw_log("modifybox.py:first scale camera", error)
        for g in sketch.Geometry:
            box = g.toShape().BoundBox
            if not box.isValid():
                continue
            for x in (box.XMin, box.XMax):
                for y in (box.YMin, box.YMax):
                    point = placement.multVec(App.Vector(x, y, 0))
                    px, py = viewpixel.on_screen(view, point)[:2]
                    if not (0 <= px <= width and 0 <= py <= height):
                        viewpixel.fit(view)
                        return
    except Exception as error:
        _fw_log("modifybox.py:scaled sketch", error)


# tests replace these with answers of their own
ASK_DRIVEN = []       # callables() -> DRIVEN | DRIVING | CANCEL | None (None = show the box)
BOX_HOOKS = []        # callables(box) called when a Modify box opens, before exec
_running_box = None


def editor_open():
    return _running_box is not None


def svg_icon(svg, size=16):
    from .. import hidpi as _hidpi   # hidpi-1119: drawn at the screen's scale
    try:
        from .. import style as _style
        if _style.dark():       # Dark: the traffic-light housing, the frame and the blue arrows read on a dark button
            for a, b in (("#3a3a3a", "#9a9a9a"), ("#555", "#b0b0b0"), ("#2b5fb4", "#6f9be0")):
                svg = svg.replace(a, b)
    except Exception as _fw_err:
        _fw_log("modifybox.py:svg_icon dark", _fw_err)
    pm = _hidpi.canvas(size, size)
    pm.fill(QtCore.Qt.transparent)
    if QtSvg is not None:
        r = QtSvg.QSvgRenderer(QtCore.QByteArray(svg.encode("utf-8")))
        p = QtGui.QPainter(pm)
        r.render(p)
        p.end()
    return QtGui.QIcon(pm)


def status(text, ms=5000):
    try:
        Gui.getMainWindow().showMessage(text, ms)
    except Exception as _fw_err:
        _fw_log("fwsketch/modifybox.py:166", _fw_err)


def beside_pointer(w):
    """Move the window beside the pointer, kept inside the main window."""
    try:
        frame = Gui.getMainWindow().geometry()
        at = QtGui.QCursor.pos() + QtCore.QPoint(16, 16)
        x = min(max(at.x(), frame.left() + 10), max(frame.left() + 10, frame.right() - w.width() - 10))
        y = min(max(at.y(), frame.top() + 10), max(frame.top() + 10, frame.bottom() - w.height() - 10))
        w.move(x, y)
    except Exception as _fw_err:
        _fw_log("fwsketch/modifybox.py:178", _fw_err)


def dimension_zone(text=""):
    """Where the dimension being edited is on screen: around the pointer (the double-click, or the
    place the new dimension was put), as wide as its text."""
    at = QtGui.QCursor.pos()
    try:
        fm = QtGui.QFontMetrics(Gui.getMainWindow().font())
        k = max(1.0, fm.height() / 16.0)
        half_w = max(60, fm.horizontalAdvance(text or "000.00") + 24)
        half_h = int(fm.height() * 0.9 + 6 * k)
    except Exception:
        half_w, half_h = 80, 22
    return QtCore.QRect(at.x() - half_w, at.y() - half_h, 2 * half_w, 2 * half_h)


def clear_of_dimension(w, text=""):
    """SolidWorks 2026: the Modify box goes where it does not cover the dimension being edited:
    under it, or over it when there is no room under it, kept inside the main window."""
    try:
        frame = Gui.getMainWindow().geometry()
        zone = dimension_zone(text)
        at = QtGui.QCursor.pos()
        x = min(max(at.x() - 20, frame.left() + 10), max(frame.left() + 10, frame.right() - w.width() - 10))
        y = zone.bottom() + 4
        if y + w.height() > frame.bottom() - 10:
            y = zone.top() - w.frameGeometry().height() - 4
        y = max(frame.top() + 10, y)
        w.move(x, y)
    except Exception:
        beside_pointer(w)


def kind_of(constraint):
    t = constraint.Type
    return {"Angle": "Angle", "Radius": "Radius", "Diameter": "Diameter", "Count": "Number of instances"}.get(t, "Distance")


# --- Make Dimension Driven? (12b) ----------------------------------------------------------------
def prompt_driven_state():
    return App.ParamGet(SKETCHER_GROUP).GetBool("PromptDrivenState", True)


def driven_when_over_defining():
    return App.ParamGet(SKETCHER_GROUP).GetBool("DrivenWhenOverDefining", True)


def ask_driven_state():
    """The box: Make this dimension driven / Leave this dimension driving / Cancel; Don't show
    again turns the prompt off and keeps the answer as the default."""
    for hook in ASK_DRIVEN:
        answer = hook()
        if answer is not None:
            return answer
    grp = App.ParamGet(SKETCHER_GROUP)
    dlg = QtWidgets.QDialog(Gui.getMainWindow())
    dlg.setObjectName("SketcherMakeDimensionDriven")
    dlg.setWindowTitle("Make Dimension Driven?")
    dlg.setWindowFlags(QtCore.Qt.Dialog | QtCore.Qt.WindowTitleHint | QtCore.Qt.WindowCloseButtonHint
                       | QtCore.Qt.CustomizeWindowHint)
    layout = QtWidgets.QVBoxLayout(dlg)
    top = QtWidgets.QHBoxLayout()
    icon = QtWidgets.QLabel(dlg)
    icon.setPixmap(dlg.style().standardIcon(QtWidgets.QStyle.SP_MessageBoxWarning).pixmap(32, 32))
    icon.setAlignment(QtCore.Qt.AlignTop)
    top.addWidget(icon)
    text = QtWidgets.QLabel("Adding this dimension will make the sketch over defined or unable to solve. "
                            "Do you want to add it as a driven dimension instead?", dlg)
    text.setWordWrap(True)
    top.addWidget(text, 1)
    layout.addLayout(top)
    driven = QtWidgets.QRadioButton("Make this dimension driven", dlg)
    driving = QtWidgets.QRadioButton("Leave this dimension driving", dlg)
    (driven if driven_when_over_defining() else driving).setChecked(True)
    layout.addWidget(driven)
    layout.addWidget(driving)
    no_more = QtWidgets.QCheckBox("Don't show again", dlg)
    layout.addWidget(no_more)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, dlg)
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    layout.addWidget(buttons)
    dlg.setFixedWidth(360)
    dlg.adjustSize()
    beside_pointer(dlg)
    if dlg.exec() != QtWidgets.QDialog.Accepted:
        return CANCEL
    choice = DRIVEN if driven.isChecked() else DRIVING
    if no_more.isChecked():
        grp.SetBool("PromptDrivenState", False)
        grp.SetBool("DrivenWhenOverDefining", choice == DRIVEN)
    return choice


def settle_over_defining(sketch, index):
    """After the dimension was made driven while placed: the answer, applied (settleOverDefining)."""
    if not prompt_driven_state():
        return DRIVEN
    choice = ask_driven_state()
    if choice == DRIVING:
        sketch.setDriving(index, True)
        status("The sketch is over defined")
    return choice


# --- the Modify box (12, 15c) -----------------------------------------------------------------------
class Thumbwheel(QtWidgets.QWidget):
    """SolidWorks' thumbwheel under the value: drag or turn the mouse wheel and the value steps."""

    def __init__(self, parent, step, done):
        super().__init__(parent)
        self.step, self.done = step, done
        self.setObjectName("SketcherModifyThumbwheel")
        self.setFixedHeight(9)
        self.setCursor(QtCore.Qt.SizeHorCursor)
        self.setToolTip("Drag to change the value (Alt: finer, Ctrl: coarser)")
        self.last_x = 0
        self.turned = 0
        self.dragging = False

    def paintEvent(self, _event):
        p = QtGui.QPainter(self)
        shade = QtGui.QLinearGradient(0, 0, 0, self.height())
        shade.setColorAt(0.0, QtGui.QColor(110, 110, 110))
        shade.setColorAt(0.5, QtGui.QColor(225, 225, 225))
        shade.setColorAt(1.0, QtGui.QColor(110, 110, 110))
        p.fillRect(self.rect(), shade)
        p.setPen(QtGui.QColor(70, 70, 70))
        pitch = 4
        x = ((self.turned % pitch) + pitch) % pitch
        while x < self.width():
            p.drawLine(x, 1, x, self.height() - 2)
            x += pitch
        p.end()

    @staticmethod
    def factor(modifiers):
        if modifiers & QtCore.Qt.AltModifier:
            return 0.1
        return 10.0 if modifiers & QtCore.Qt.ControlModifier else 1.0

    def mousePressEvent(self, event):
        self.last_x = int(event.position().x()) if hasattr(event, "position") else event.pos().x()
        self.dragging = True

    def mouseMoveEvent(self, event):
        if not self.dragging:
            return
        x = int(event.position().x()) if hasattr(event, "position") else event.pos().x()
        notches = int((x - self.last_x) / 4)
        if notches:
            self.last_x += notches * 4
            self.turned += notches * 4
            self.step(notches * self.factor(event.modifiers()))
            self.update()

    def mouseReleaseEvent(self, _event):
        if self.dragging:
            self.dragging = False
            self.done()

    def wheelEvent(self, event):
        notches = int(event.angleDelta().y() / 120)
        if notches:
            self.turned += notches * 4
            self.step(notches * self.factor(event.modifiers()))
            self.update()
            self.done()
        event.accept()


UNITS_LENGTH = ("mm", "in", "cm", "m", "ft")    # the PM boxes' order (pmvalues)
UNITS_ANGLE = ("deg", "rad")
_NUMBER_TAIL = re.compile(r"(-?\d+(?:[.,]\d*)?)\s*([A-Za-z]*)$")


class UnitSuggest(QtCore.QObject):
    """SolidWorks 2026 numeric input: while a number is typed, a short list under the box offers
    it in each unit (25 mm, 25 cm, 25 in...). Typing goes on in the box; Down/Up pick a row and
    Enter or Tab puts that unit in; Enter with no row picked commits the value as typed."""

    def __init__(self, edit, angle):
        super().__init__(edit)
        self.edit = edit
        self.units = UNITS_ANGLE if angle else UNITS_LENGTH
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("SWUnitSuggest")
        self.list.destroyed.connect(self._popup_closed)
        self.list.setWindowFlags(QtCore.Qt.ToolTip | QtCore.Qt.FramelessWindowHint)
        self.list.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)
        self.list.setFocusPolicy(QtCore.Qt.NoFocus)
        self.list.itemClicked.connect(lambda item: self.chosen(item.text()))
        edit.textEdited.connect(self.typed)
        edit.installEventFilter(self)
        box = edit.parentWidget()
        if isinstance(box, QtWidgets.QAbstractSpinBox):
            box.installEventFilter(self)      # the spin box has the focus and gets the keys
        edit.destroyed.connect(self.list.deleteLater)

    def _popup_closed(self):
        # Top-level suggestion windows can be destroyed before the editor.
        self.list = None

    def typed(self, text):
        if self.list is None:
            return
        from .. import pmunits
        m = _NUMBER_TAIL.search(text or "")
        if not m or text.lstrip().startswith("=") or not pmunits.suggestions_enabled():
            self.list.hide()
            return
        number, unit = m.group(1), m.group(2).lower()
        head = text[:m.start()]
        options = [u for u in self.units if u.startswith(unit)] if unit else []
        if not options or (unit in self.units and len(options) == 1):
            self.list.hide()
            return
        self.list.clear()
        rows = ["%s%s %s" % (head, number, u) for u in options]
        for r in rows:
            self.list.addItem(r)
        self.list.setCurrentRow(-1)
        row = self.list.sizeHintForRow(0) if self.list.count() else 16
        from ..pmvalues import place_suggestions
        _with_box(self.list, self.edit)
        place_suggestions(self.edit, self.list, max(self.edit.width(), 80), row * self.list.count() + 4,
                          panel=self.edit.window())
        self.list.show()

    def chosen(self, text):
        self.edit.setText(text)
        self.list.hide()

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        if self.list is None:
            return False
        t = event.type()
        if t in (QtCore.QEvent.FocusOut, QtCore.QEvent.Hide):
            self.list.hide()
            return False
        if t != QtCore.QEvent.KeyPress or not self.list.isVisible():
            return False
        k = event.key()
        if k in (QtCore.Qt.Key_Down, QtCore.Qt.Key_Up):
            n = self.list.count()
            r = self.list.currentRow()
            r = (r + (1 if k == QtCore.Qt.Key_Down else -1)) % n if r >= 0 else (0 if k == QtCore.Qt.Key_Down else n - 1)
            self.list.setCurrentRow(r)
            return True
        if k in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter, QtCore.Qt.Key_Tab) and self.list.currentRow() >= 0:
            self.chosen(self.list.currentItem().text())
            return True
        if k == QtCore.Qt.Key_Escape:
            picked = self.list.currentRow() >= 0
            self.list.hide()
            # a row arrowed into: Esc only closes the list; none: Esc goes on to the box, which
            # closes and drops the typed value in one press (SolidWorks)
            return picked
        if k in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            self.list.hide()
        return False


def unit_row_on():
    """unitrow r1: Mod/FreeWorks UnitRowSW (default on): the Modify box's units follow SolidWorks 2026 (PC read
    12-18): a "Units >" row under the box after the first character, its flyout lists the units, a pick appends
    one; a letter typed by hand hides the row and marks the text yellow with a green check. Off = the older list."""
    try:
        from .. import paths
        return paths.params().GetBool("UnitRowSW", True)
    except Exception:
        return True


UNIT_ROW_YELLOW = "#b5a800"     # r2 (live SW 2024 read): the TEXT turns olive-yellow, the field stays white


def _green_check():
    pix = QtGui.QPixmap(14, 14)
    pix.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setPen(QtGui.QPen(QtGui.QColor(0x1E, 0x9E, 0x3A), 2.2))
    p.drawPolyline([QtCore.QPointF(2, 7), QtCore.QPointF(6, 11), QtCore.QPointF(12, 3)])
    p.end()
    return QtGui.QIcon(pix)


def _with_box(popup, edit):
    """The Modify box is modal, and a modal window keeps the mouse from every window that is not its
    child: the Units row and the "=" list showed under it but no click on them did anything."""
    top = edit.window()
    if top is not popup.parentWidget():
        popup.setParent(top, popup.windowFlags())


def _empty_rows_on():
    """recentvals r2: Mod/FreeWorks RecentValuesSW also gives the Modify box its emptied-box rows."""
    try:
        from .. import pmvalues
        return pmvalues.recent_values_on()
    except Exception:
        return False


class UnitRow(QtCore.QObject):
    """unitrow r1, SolidWorks 2026 Modify box (PC read 12-18): no unit row until the first character is typed;
    then one collapsed "Units >" row under the value box. Clicking it opens a flyout to the right (A, cm, ft, in, m,
    uin, um, mil, mm, nm); a pick appends that suffix to the number ("25mm") and the row hides. A letter typed by
    hand hides the row and the text turns yellow with a green check; nothing is completed."""

    def __init__(self, edit, angle):
        super().__init__(edit)
        from .. import pmunits
        self.edit = edit
        self.units = UNITS_ANGLE if angle else tuple(u for u, _f in pmunits.UNITS)
        self.row = QtWidgets.QListWidget()
        self.row.setObjectName("SWUnitRow")
        self.row.setWindowFlags(QtCore.Qt.ToolTip | QtCore.Qt.FramelessWindowHint)
        self.row.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)
        self.row.setFocusPolicy(QtCore.Qt.NoFocus)
        self.row.addItem("Units  \u25b8")
        self.row.itemClicked.connect(self._clicked)
        if _empty_rows_on():
            # recentvals: a side list opens on hover; with RecentValuesSW off the row opens on a click only,
            # as unitrow r3 (review N1)
            from ..pmvalues import RowRest
            self._rest = RowRest(self.row, lambda item: True, self._clicked, lambda: None)
        self.row.destroyed.connect(self._row_gone)
        self.menu = None
        self.check = None
        self.marked = False
        edit.textEdited.connect(self.typed)
        edit.installEventFilter(self)
        box = edit.parentWidget()
        if isinstance(box, QtWidgets.QAbstractSpinBox):
            box.installEventFilter(self)
        edit.destroyed.connect(self.row.deleteLater)

    @property
    def list(self):
        """unitrow r3: ModifyBox and EquationList read unit_suggest.list (UnitSuggest's list): here the row."""
        return self.row

    def _row_gone(self):
        self.row = None

    def _letters(self, text):
        return any(ch.isalpha() or ch in "\u00c5\u00b5\u03bc" for ch in text)

    def unfinished_unit(self, text):
        """r2: letters after the number that are not (yet) a whole unit name: "25c", "2c" (not "25cm")."""
        m = re.search(r"([A-Za-z\u00c5\u00b5\u03bc]+)\s*$", text)
        if not m:
            return self._letters(text)
        word = m.group(1).lower()
        return word not in [u.lower() for u in self.units] + ["a"]

    def typed(self, text):
        from .. import pmunits
        if self.menu is not None and self.menu.isVisible():
            self.menu.close()       # the row is made again for the new text
        text = text or ""
        if getattr(self, "_linkblue", False) and not text.lstrip().startswith('"'):
            self._linkblue = False
            self.edit.setStyleSheet("")
        if text.lstrip().startswith("=") or text.lstrip().startswith('"'):
            self.hide_row()
            self.mark(False)
            return
        if self._letters(text):
            self.hide_row()
            self.mark(self.unfinished_unit(text))
            return
        self.mark(False)
        if not text.strip():
            # recentvals r2 (SOLIDWORKS 2024 read): an emptied Modify box lists Functions > and File Properties >
            # (no recent values there)
            if _empty_rows_on():
                self.show_row(("Functions  \u25b8", "File Properties  \u25b8"))
            else:
                self.hide_row()
            return
        if not pmunits.suggestions_enabled():
            self.hide_row()
            return
        self.show_row()

    def _clicked(self, item):
        if item is None:
            return
        t = item.text()
        if t.startswith("Units"):
            if self.menu is None or not self.menu.isVisible() or self.menu.objectName() != "SWUnitRowUnits":
                self.open_menu()
        elif t.startswith("Functions"):
            self._side("SWUnitRowFunctions", item)
        elif t.startswith("File Properties"):
            self._side("SWUnitRowFileProps", item)

    def _side(self, name, item):
        if self.menu is not None and self.menu.isVisible():
            if self.menu.objectName() == name:
                return
            self.menu.close()
        from .. import equations, pmvalues
        menu = pmvalues.SideMenu(self.edit, self.row)
        menu.setObjectName(name)
        if name == "SWUnitRowFunctions":
            for f in pmvalues.FUNCTIONS:
                menu.addAction(f, lambda f=f: self._put("=" + f, f))
        else:
            for n in equations.FILE_PROPERTIES_LIST:
                act = menu.addAction(pmvalues.file_prop_icon(), n, lambda n=n: self._put('"%s"' % n, None, link=True))
                act.setEnabled(equations.file_property_ready(App.ActiveDocument, n))
        self.menu = menu
        rect = self.row.visualItemRect(item)
        self.row.setCurrentItem(item)
        menu.popup(self.row.viewport().mapToGlobal(QtCore.QPoint(rect.right() + 2, rect.top())))
        return menu

    def _put(self, text, func, link=False):
        self.hide_row()
        self.edit.setText(text)
        at = len(text)
        if func and "(" in func:
            at = 1 + func.index("(") + 1
        self.edit.setCursorPosition(at)
        if link:
            from .. import pmvalues
            self.edit.setStyleSheet("QLineEdit { color: %s; }" % pmvalues.LINK_BLUE)
            self._linkblue = True
        self.edit.setFocus()
        if not link:
            self.edit.textEdited.emit(text)     # the "=" list follows the function (a whole link needs no list)

    def show_row(self, items=("Units  \u25b8",)):
        if self.row is None:
            return
        if [self.row.item(i).text() for i in range(self.row.count())] != list(items):
            self.row.clear()
            for t in items:
                self.row.addItem(t)
        try:
            from .. import pmvalues
            self.row.setStyleSheet(pmvalues.RECENT_ROW_STYLE if _empty_rows_on() else "")
            if _empty_rows_on() and not isinstance(self.row.itemDelegate(), pmvalues._SubArrow):
                self._arrows = pmvalues._SubArrow(self.row)
                self.row.setItemDelegate(self._arrows)
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:row-style", _fw_err)
        from ..pmvalues import place_suggestions
        _with_box(self.row, self.edit)
        h = (self.row.sizeHintForRow(0) or 18) * self.row.count() + 2 * self.row.frameWidth() + 2
        w = max(110, self.row.sizeHintForColumn(0) + 16)
        place_suggestions(self.edit, self.row, w, h, panel=self.edit.window())
        self.row.setCurrentRow(-1)
        self.row.show()
        self.row.raise_()

    def hide_row(self):
        if self.menu is not None and self.menu.isVisible():
            self.menu.close()
        if self.row is not None:
            self.row.hide()

    def visible(self):
        return self.row is not None and self.row.isVisible()

    def open_menu(self):
        if self.row is None:
            return None
        if self.menu is not None and self.menu.isVisible():
            self.menu.close()
        from ..pmvalues import SideMenu
        menu = SideMenu(self.edit, self.row)
        menu.setObjectName("SWUnitRowUnits")
        for unit in self.units:
            menu.addAction(unit, lambda u=unit: self.pick(u))
        self.menu = menu
        rect = self.row.visualItemRect(self.row.item(0))
        self.row.setCurrentRow(0)
        menu.popup(self.row.viewport().mapToGlobal(QtCore.QPoint(rect.right() + 2, rect.top())))
        return menu

    def pick(self, unit):
        from .. import pmunits
        text = self.edit.text().strip()
        bare = pmunits.number_text(text) or text
        self.edit.setText(bare + unit)
        self.edit.setCursorPosition(len(self.edit.text()))
        self.hide_row()
        self.edit.setFocus()

    def mark(self, on):
        if on == self.marked:
            return
        self.marked = on
        box = self.edit.parentWidget()
        spin = box if isinstance(box, QtWidgets.QAbstractSpinBox) else None
        if on:
            # r2: olive-yellow text on the normal field; the green check takes the spin arrows' place
            self.edit.setStyleSheet("QLineEdit { color: %s; }" % UNIT_ROW_YELLOW)
            if self.check is None:
                self.check = self.edit.addAction(_green_check(), QtWidgets.QLineEdit.TrailingPosition)
                self.check.setObjectName("SWUnitRowCheck")
            self.check.setVisible(True)
            if spin is not None:
                self._arrows = spin.buttonSymbols()
                w = self.edit.width()
                spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
                QtCore.QTimer.singleShot(0, lambda w=w: self._keep_width(w))
        else:
            self.edit.setStyleSheet("")
            if self.check is not None:
                self.check.setVisible(False)
            if spin is not None and getattr(self, "_arrows", None) is not None:
                spin.setButtonSymbols(self._arrows)
                self._arrows = None

    def _keep_width(self, w):
        """The 26.3 theme can collapse a spin box's line edit when its arrows go (pmvalues note): give it back."""
        try:
            if self.edit.width() < max(20, w // 2):
                self.edit.setMinimumWidth(w)
        except RuntimeError:
            pass

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        t = event.type()
        if t in (QtCore.QEvent.FocusOut, QtCore.QEvent.Hide):
            self.hide_row()
            return False
        if t == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            self.hide_row()
        return False


def _starts(shown, key):
    """The "=" list's filter: the typed word starts the row (its quotes aside; modifyeq-050: or the $ of $PRP)."""
    try:
        from .. import modifyeq
        if modifyeq.enabled():
            return modifyeq.matches(shown, key)
    except Exception as _fw_err:
        _fw_log("fwsketch/modifybox.py:modifyeq-filter", _fw_err)
    return shown.lstrip('"').lower().startswith(key)


class EquationList(QtCore.QObject):
    """SolidWorks: "=" typed in the Modify box drops down a list under the value with the part's
    Global Variables and the functions. Typing goes on in the box and narrows the list to the word
    being typed; Down/Up pick a row, Enter or a click puts it in, Esc closes the list only."""

    def __init__(self, box):
        super().__init__(box)
        self.box = box
        self.edit = box.line_edit()
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("SketcherModifyEquationList")
        self.list.destroyed.connect(self._popup_closed)
        self.list.setWindowFlags(QtCore.Qt.ToolTip | QtCore.Qt.FramelessWindowHint)
        self.list.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)
        self.list.setFocusPolicy(QtCore.Qt.NoFocus)
        self.list.itemClicked.connect(self.pick)
        # a row lights up under the pointer, and a press puts it in at once: the release can come after
        # the box lost the focus to the list window (Windows), which used to hide the list first
        self.list.viewport().setMouseTracking(True)
        self.list.viewport().installEventFilter(self)
        self.edit.textEdited.connect(self.typed)
        self.edit.installEventFilter(self)
        spin = self.edit.parentWidget()
        if isinstance(spin, QtWidgets.QAbstractSpinBox):
            spin.installEventFilter(self)
        self.edit.destroyed.connect(self.list.deleteLater)

    def _word(self):
        text = self.edit.text()[:self.edit.cursorPosition()]
        m = re.search(r'"?[A-Za-z_][\w@]*$', text)
        return (m.start(), m.group(0)) if m else (len(text), "")

    def rows(self):
        out = []
        doc = self.box.sketch.Document
        names = global_variables(doc)
        if names:
            out.append(("Global Variables", None))
            out += [('"%s"' % n, '"%s"' % n) for n in names]
        out.append(("Functions", None))
        out += [(f, f if f == "pi" else f + "()") for f in FUNCTIONS]
        try:        # modifyeq-050: Dimensions, File Properties and Measure... (switch, off by default)
            from .. import modifyeq
            out = modifyeq.rows(self.box, out)
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:modifyeq-rows", _fw_err)
        return out

    def _popup_closed(self):
        # Top-level suggestion windows can be destroyed before the editor.
        self.list = None

    def typed(self, text):
        if self.list is None:
            return
        if not text.lstrip().startswith("="):
            self.list.hide()
            return
        units = getattr(self.box.unit_suggest, "list", None)     # unitrow r3: UnitRow's list is its row
        if units is not None:
            units.hide()
        _at, word = self._word()
        key = word.lstrip('"').lower()
        self.list.clear()
        head = None
        for shown, insert in self.rows():
            if insert is None:
                head = shown
                continue
            if key and not _starts(shown, key):
                continue
            if head is not None:
                h = QtWidgets.QListWidgetItem(head)
                h.setFlags(QtCore.Qt.NoItemFlags)
                f = h.font()
                f.setBold(True)
                h.setFont(f)
                self.list.addItem(h)
                head = None
            item = QtWidgets.QListWidgetItem("    " + shown)
            item.setData(QtCore.Qt.UserRole, insert)
            self.list.addItem(item)
        if not self.list.count():
            self.list.hide()
            return
        self.list.setCurrentRow(-1)
        row = self.list.sizeHintForRow(0) or 16
        from ..pmvalues import place_suggestions
        _with_box(self.list, self.edit)
        place_suggestions(self.edit, self.list, max(self.edit.width(), 150), row * min(self.list.count(), 12) + 4,
                          panel=self.edit.window())
        self.list.show()
        self.list.raise_()

    def pick(self, item):
        insert = item.data(QtCore.Qt.UserRole) if item is not None else None
        if not insert:
            return
        at, word = self._word()
        text = self.edit.text()
        pos = self.edit.cursorPosition()
        try:        # modifyeq-050: Measure... is worked out now; a typed $ goes with $PRP
            from .. import modifyeq
            if modifyeq.enabled():
                placed = modifyeq.place(self.box, text, at, insert)
                if placed is None:
                    return
                at, insert = placed
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:modifyeq-pick", _fw_err)
        self.edit.setText(text[:at] + insert + text[pos:])
        self.edit.setCursorPosition(at + (insert.index("(") + 1 if insert.endswith("()") else len(insert)))
        self.edit.setFocus()
        self.list.hide()

    def _move(self, down):
        rows = [i for i in range(self.list.count()) if self.list.item(i).flags() & QtCore.Qt.ItemIsSelectable]
        if not rows:
            return
        cur = self.list.currentRow()
        if cur not in rows:
            self.list.setCurrentRow(rows[0] if down else rows[-1])
            return
        i = rows.index(cur) + (1 if down else -1)
        self.list.setCurrentRow(rows[max(0, min(len(rows) - 1, i))])

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        if self.list is None:
            return False
        t = event.type()
        if obj is self.list.viewport():
            if t == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
                self.pick(self.list.itemAt(event.position().toPoint() if hasattr(event, "position") else event.pos()))
                return True
            if t in (QtCore.QEvent.MouseMove, QtCore.QEvent.Enter):
                item = self.list.itemAt(self.list.viewport().mapFromGlobal(QtGui.QCursor.pos()))
                if item is not None and item.flags() & QtCore.Qt.ItemIsSelectable:
                    self.list.setCurrentItem(item)       # the row under the pointer lights up
            return False
        if t == QtCore.QEvent.FocusOut and self.list.isVisible() and \
                self.list.geometry().contains(QtGui.QCursor.pos()):
            return False      # a press on the list itself: keep it up for the pick
        if t in (QtCore.QEvent.FocusOut, QtCore.QEvent.Hide):
            self.list.hide()
            return False
        if t != QtCore.QEvent.KeyPress or not self.list.isVisible():
            return False
        k = event.key()
        if k in (QtCore.Qt.Key_Down, QtCore.Qt.Key_Up):
            self._move(k == QtCore.Qt.Key_Down)
            return True
        if k in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter, QtCore.Qt.Key_Tab) and self.list.currentRow() >= 0:
            self.pick(self.list.currentItem())
            return True
        if k == QtCore.Qt.Key_Escape:
            self.list.hide()
            return True
        if k in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            self.list.hide()
        return False


INCREMENT_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
                 '<path d="M1 4h6M4 1v6M1 11h5" stroke="#54728d" stroke-width="1.8"/>'
                 '<path d="M9 6a4.5 4.5 0 1 1-1 6M8 3v4h4" stroke="#3196d6" fill="none" '
                 'stroke-width="1.6" stroke-linejoin="round"/></svg>')
_STEP_HISTORY = {}


def _step_units(box):
    from .. import optionsextras as options
    if box.angle:
        return "angle", 1., "°", options.SPIN_ANGLE
    if box.quantity:
        _, factor, unit = App.Units.Quantity(abs(box.initial) or 1., App.Units.Length).getUserPreferred()
        if unit in options.ENGLISH_UNITS:
            return "english", float(factor), unit, options.SPIN_ENGLISH
        return "metric", float(factor), unit, options.SPIN_METRIC
    from ..unitbox import sketch_unit
    unit, factor = sketch_unit(box.sketch)
    if unit in options.ENGLISH_UNITS:
        return "english", factor, unit, options.SPIN_ENGLISH
    return "metric", factor, unit, options.SPIN_METRIC


def _step_value(text, angle, factor):
    if not re.fullmatch(r"\+?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[Ee][+-]?\d+)?\s*[A-Za-z°µμ'\x22]*",
                        text.strip()):
        raise ValueError("Invalid increment")
    target = "deg" if angle else "mm"
    q = App.Units.Quantity(text.strip().replace("°", " deg"))
    step = float(q.Value) * factor if q.Unit == App.Units.Unit() else float(q.getValueAs(target))
    if not math.isfinite(step) or step <= 0:
        raise ValueError("Invalid increment")
    return step


class IncrementPicker(QtWidgets.QFrame):
    """A local spin increment unless Make Default is explicitly selected."""

    def __init__(self, box):
        super().__init__(box, QtCore.Qt.Popup)
        self.setObjectName("SketcherModifyIncrementPicker")
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        self.box = box
        self.kind, self.factor, self.unit, self.key = _step_units(box)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 3, 4, 4)
        layout.setSpacing(2)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Increment", self), 1)
        close = QtWidgets.QToolButton(self)
        close.setIcon(svg_icon(CROSS_SVG))
        close.setAutoRaise(True)
        close.setToolTip("Cancel")
        close.clicked.connect(self.close)
        row.addWidget(close)
        layout.addLayout(row)
        active = box.increment()
        self.edit = QtWidgets.QLineEdit(self.label(active), self)
        self.edit.setAccessibleName("Increment")
        self.edit.returnPressed.connect(self.commit)
        layout.addWidget(self.edit)
        self.list = QtWidgets.QListWidget(self)
        self.list.setFixedHeight(94)
        from .. import optionsextras as options
        values = set(_STEP_HISTORY.get(self.kind, ()))
        values.update((active, options.increment(self.kind)))
        for value in sorted(values, reverse=True):
            item = QtWidgets.QListWidgetItem(self.label(value), self.list)
            item.setData(QtCore.Qt.UserRole, value)
            if value == active:
                self.list.setCurrentItem(item)
        self.list.itemClicked.connect(self.choose)
        self.list.itemActivated.connect(self.choose)
        layout.addWidget(self.list)
        self.warning = QtWidgets.QLabel("Enter a positive " + ("angle" if box.angle else "length"), self)
        self.warning.hide()
        layout.addWidget(self.warning)
        self.default = QtWidgets.QCheckBox("Make Default", self)
        layout.addWidget(self.default)
        self.setFixedWidth(max(136, self.warning.sizeHint().width() + 12, self.default.sizeHint().width() + 12))

    def label(self, value):
        return "%.12g%s" % (value / self.factor, self.unit)

    def open_at(self, button):
        self.adjustSize()
        p = button.mapToGlobal(button.rect().center()) - self.rect().center()
        area = button.screen().availableGeometry()
        self.move(max(area.left(), min(p.x(), area.right() - self.width() + 1)),
                  max(area.top(), min(p.y(), area.bottom() - self.height() + 1)))
        self.show()
        self.edit.setFocus()
        self.edit.selectAll()

    def choose(self, item):
        if self.isVisible():
            self.commit(item.data(QtCore.Qt.UserRole))

    def commit(self, value=None):
        if value is None:
            try:
                value = _step_value(self.edit.text(), self.box.angle, self.factor)
            except Exception:
                self.warning.show()
                self.adjustSize()
                self.edit.selectAll()
                return
        from .. import optionsextras as options
        history = _STEP_HISTORY.setdefault(self.kind, [])
        for step in (self.box.increment(), value):
            if step in history:
                history.remove(step)
            history.insert(0, step)
        del history[12:]
        if self.default.isChecked():
            scale = options.MM_PER_INCH if self.kind == "english" else 1.
            options._p().SetFloat(self.key, value / scale)
        self.box.set_increment(value)
        self.close()
        self.box.select_number()


class ModifyBox(QtWidgets.QDialog):
    """A small window titled Modify at the pointer: check, cross, rebuild (and reverse), the name,
    the value, the thumbwheel and the Units row. run() returns True when the value was kept."""

    def __init__(self, sketch, index, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.sketch, self.index = sketch, index
        self.constraint = sketch.Constraints[index]
        self.success = False
        self.scale_first = False   # a dimension being created: the first one scales the sketch
        self.scaled_by = None
        self.angle = self.constraint.Type == "Angle"
        self.setObjectName("SketcherModifyBox")
        self.setWindowTitle("Modify")
        self.setWindowFlags(QtCore.Qt.Tool | QtCore.Qt.WindowTitleHint | QtCore.Qt.WindowCloseButtonHint
                            | QtCore.Qt.CustomizeWindowHint)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 6)
        layout.setSpacing(3)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(1)
        self.check = self.button(CHECK_SVG, "Save the current value and exit the dialog.", self.accept)
        self.check.setDefault(True)
        self.cross = self.button(CROSS_SVG, "Restore the original value and exit the dialog.", self.reject)
        self.rebuild_button = self.button(REBUILD_SVG, "Regenerate the model with the current value.", self.rebuild)
        for b in (self.check, self.cross, self.rebuild_button):
            row.addWidget(b)
        # SolidWorks' Mark dimension to be imported into a drawing: on for a new dimension
        self.mark_button = self.button(MARK_SVG, "Mark dimension to be imported into a drawing.", self.toggle_mark)
        self.mark_button.setObjectName("SketcherModifyMark")
        self.mark_button.setCheckable(True)
        self.mark_button.setChecked(marked(sketch, index))
        self._mark0 = self.mark_button.isChecked()
        self.own_transaction = False   # True: the box's transaction holds only its own change (no empty undo step)
        self.reverse_button = None
        if self.constraint.Type in ("DistanceX", "DistanceY"):
            self.reverse_button = self.button(REVERSE_SVG, "Reverse the sense of the dimension.", self.reverse)
            row.addWidget(self.reverse_button)
        self.increment_button = self.button(INCREMENT_SVG, "Reset spin increment value.", self.show_increment)
        self.increment_button.setObjectName("SketcherModifyIncrement")
        row.addWidget(self.increment_button)
        row.addWidget(self.mark_button)
        # SolidWorks' configurations button: only in a part with more than one configuration
        self.config_scope = None
        self.config_button = None
        self.config_column = None
        cfg = _configs()
        try:
            several = cfg is not None and cfg.several(sketch.Document)
        except Exception:
            several = False
        if several:
            self.config_scope = THIS_CONFIG
            self.config_column = self._column_now(cfg)
            b = self.button(CONFIG_SVG, "This Configuration", self.show_config_menu)
            b.setObjectName("SketcherModifyConfigurations")
            m = QtWidgets.QMenu(b)
            self.config_actions = {}
            group = QtGui.QActionGroup(m) if hasattr(QtGui, "QActionGroup") else QtWidgets.QActionGroup(m)
            for key, label in ((THIS_CONFIG, "This Configuration"), (ALL_CONFIGS, "All Configurations"),
                               ("specify", "Specify Configurations...")):
                a = m.addAction(label)
                a.setCheckable(True)
                group.addAction(a)
                a.triggered.connect(lambda _c=False, k=key: self.pick_scope(k))
                self.config_actions[key] = a
            self.config_actions[THIS_CONFIG].setChecked(True)
            self.config_menu = m
            self.config_button = b
            row.addWidget(b)
        row.addStretch(1)
        layout.addLayout(row)
        # SolidWorks shows the full name, D2@Sketch1, also for a dimension not named yet (fix233, look audit U5)
        self.name = QtWidgets.QLineEdit(self._name_text(self.constraint.Name), self)
        self.name.setPlaceholderText("Name")
        self.name.setToolTip(kind_of(self.constraint))
        layout.addWidget(self.name)
        self.value = self.make_value_widget()
        self._full_value_text()
        self.value.setToolTip("%s (Enter a value or start with = to create an equation)" % kind_of(self.constraint))
        self.unit_suggest = self.unit_helper()
        self.equation_list = EquationList(self)
        # SolidWorks: a dimension an equation drives opens with its equation (="Width" * 2); one on
        # a linked value opens with its value, and a new value changes every dimension on it
        self.expr_path, self.expr0 = self._expression_now()
        self.link_name = None
        self.table_link = self._table_link()
        if self.expr0 and not self.table_link:      # a value of the configuration table shows as a value
            try:
                from .. import equations
                self.link_name = equations.linked_name(sketch, self.expr_path)
                if self.link_name is None:
                    shown = self.expr0
                    if getattr(self, "extra", 0.0):
                        from .. import dimensionpm
                        shown = dimensionpm._shown_edge_expression(sketch, index, shown)
                    self.line_edit().setText("=" + equations.to_sw(sketch.Document, shown, owner=sketch))
            except Exception as _fw_err:
                _fw_log("fwsketch/modifybox.py:expr", _fw_err)
        # Enter in the value keeps it and closes the box, also after arithmetic (25*2) that the
        # quantity box would only work out on the first Enter
        self.line_edit().installEventFilter(self)
        self._user_typed = False
        self.line_edit().textEdited.connect(self._typed_now)
        if isinstance(self.value, QtWidgets.QAbstractSpinBox):
            self.value.installEventFilter(self)
        vrow = QtWidgets.QHBoxLayout()
        vrow.setSpacing(1)
        vrow.addWidget(self.value, 1)
        # SolidWorks' arrow at the value: Global Variables, Functions, Link Value
        self.value_menu_button = QtWidgets.QToolButton(self)
        self.value_menu_button.setObjectName("SketcherModifyValueMenu")
        self.value_menu_button.setText("\u25be")
        self.value_menu_button.setToolTip("Global Variables, Functions, Link Value")
        self.value_menu_button.setFocusPolicy(QtCore.Qt.NoFocus)
        self.value_menu_button.setAutoRaise(True)
        self.value_menu_button.clicked.connect(self.show_value_menu)
        vrow.addWidget(self.value_menu_button)
        layout.addLayout(vrow)
        self.linked = False
        self.wheel = Thumbwheel(self, self.step_value, self.rebuild)
        layout.addWidget(self.wheel)
        units = QtWidgets.QPushButton("Units", self)
        units.setObjectName("SketcherModifyUnits")
        units.setFlat(True)
        units.setAutoDefault(False)
        units.setFocusPolicy(QtCore.Qt.NoFocus)
        units.setStyleSheet("QPushButton { text-align: left; padding: 2px 4px; }")
        arrow = QtWidgets.QLabel(">", units)
        arrow.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        ul = QtWidgets.QHBoxLayout(units)
        ul.setContentsMargins(0, 0, 6, 0)
        ul.addStretch(1)
        ul.addWidget(arrow)
        menu = QtWidgets.QMenu(units)
        for label, unit, factor in (ANGLE_UNITS if self.angle else LENGTH_UNITS):
            menu.addAction(label, lambda u=unit, f=factor: self.show_in_unit(u, f))
        units.clicked.connect(lambda: menu.popup(units.mapToGlobal(QtCore.QPoint(units.width(), 0))))
        self.units = units
        # SolidWorks' Modify box has no Units row (fix233, look audit U5): the units are under the
        # value's arrow (and a unit can be typed with the value)
        units.hide()
        self.setMinimumWidth(170)
        self.adjustSize()
        edit = self.line_edit()
        # the value as shown (to the display precision): kept as it is, not rounded to it, when
        # the box is closed untouched (SolidWorks: Enter on a 36.06 shown keeps 36.0555...)
        self._shown_text = edit.text().strip() if edit is not None else None
        self.initial = self.current_value()

        from .. import optionsextras as options
        self.set_increment(options.increment(_step_units(self)[0]))

    def unit_helper(self):
        """What offers units while a value is typed; None for a value without a unit."""
        return (UnitRow if unit_row_on() else UnitSuggest)(self.line_edit(), self.angle)

    def increment(self):
        # QuantitySpinBox steps in display units, rawValue is always mm or degrees.
        return float(self.value.property("singleStep")) * self._step_factor

    def set_increment(self, step):
        # The Qt fallback holds mm even when its displayed unit is inches.
        self._step_factor = _step_units(self)[1] if self.quantity else 1.
        edit = self.line_edit()
        text = edit.text()
        self.value.setProperty("swModifyStep", True)
        self.value.setProperty("singleStep", step / self._step_factor)
        if edit.text() != text:
            edit.setText(text)

    def show_increment(self):
        picker = IncrementPicker(self)
        picker.open_at(self.increment_button)

    def _expression_now(self):
        """(path, expression) of the expression on this dimension, else (None, None)."""
        name = self.constraint.Name or ""
        for path, expr in getattr(self.sketch, "ExpressionEngine", []) or []:
            p = path.lstrip(".")
            if p == "Constraints[%d]" % self.index or (name and p == "Constraints." + name):
                return path, expr
        return None, None

    def _table_link(self):
        try:
            from .. import configmanager
            return bool(self.expr0) and configmanager.is_link(self.sketch.Document, self.expr0)
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:table link", _fw_err)
            return False

    def _table_untouched(self):
        """The value of this configuration as it was: nothing to write."""
        edit = self.line_edit()
        return (self.table_link and self.config_scope in (None, THIS_CONFIG) and edit is not None
                and not self.linked and not getattr(self, "_expr_cleared", False)
                and (self._as_opened(edit.text().strip()) or not self.expression()
                     and abs(float(self.current_value()) - float(self.initial)) <= 1e-12 * (1.0 + abs(float(self.initial)))))

    def _as_opened(self, text):
        """The text the box opened with: the full value it shows, or the quantity box's own
        rounded form of it (the box writes "36.06 mm" back over "36.0555 mm" when it takes the
        focus): either one keeps the exact value."""
        if getattr(self, "_user_typed", False) and text != getattr(self, "_shown_text", None):
            return False
        return text in (getattr(self, "_shown_text", None), getattr(self, "_box_text", None))

    def _typed_now(self, _text):
        self._unit_preview = None
        self._user_typed = True
        if self.quantity:
            self._typed_raw = self.value.property("rawValue")

    def _equation_back(self):
        """The quantity box writes its number over the text when it is shown or takes the focus:
        the equation goes back in."""
        edit = self.line_edit()
        shown = getattr(self, "_shown_text", None) or ""
        if getattr(self, "_user_typed", False):
            return
        if edit is not None and shown.startswith("=") and edit.text().strip() != shown:
            edit.setText(shown)

    def eventFilter(self, obj, event):
        if isinstance(event, QtCore.QEvent) and event.type() == QtCore.QEvent.KeyPress \
                and event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter) and self.isVisible():
            # unitrow r3: the Units row holds no value to pick (its flyout does), so Enter always takes the value
            pickable = None if isinstance(self.unit_suggest, UnitRow) else getattr(self.unit_suggest, "list", None)
            for chooser in (pickable, self.equation_list.list):
                if chooser is not None and chooser.isVisible() and chooser.currentRow() >= 0:
                    return False        # Enter picks the row first
            for chooser in (getattr(self.unit_suggest, "list", None), self.equation_list.list):
                if chooser is not None:
                    chooser.hide()
            self.accept()
            return True
        return False

    def button(self, svg, tip, slot):
        b = QtWidgets.QPushButton(self)
        b.setObjectName("SketcherModifyButton")
        b.setFlat(True)
        b.setAutoDefault(False)
        b.setFocusPolicy(QtCore.Qt.NoFocus)
        b.setIcon(svg_icon(svg))
        b.setIconSize(QtCore.QSize(16, 16))
        b.setFixedSize(24, 22)
        b.setToolTip(tip)
        b.clicked.connect(slot)
        return b

    # --- the value ------------------------------------------------------------------------------
    def make_value_widget(self):
        value = self.constraint.Value
        if self.angle:
            value = math.degrees(value)
        else:
            # SolidWorks: a dimension to a circle's far edge (Arc Condition Max) shows and takes that
            # value; the sketch keeps the near-edge distance
            try:
                from .. import dimensionpm
                self.edge_sign, self.extra, _, self.edge_limit = dimensionpm._edge_measure(self.sketch, self.index)
            except Exception:
                self.edge_sign, self.extra, self.edge_limit = 1, 0.0, None
            value = self.edge_sign * value + self.extra
        self._exact = value
        w = None
        try:
            w = Gui.UiLoader().createWidget("Gui::QuantitySpinBox")
            w.setParent(self)
            w.setProperty("unit", "deg" if self.angle else "mm")
            # Match the precision of the Modify editor. Otherwise focusing or
            # stepping repaints the spin box at the document's label precision.
            w.setProperty("decimals", max(8, int(w.property("decimals") or 0)))
            w.setProperty("rawValue", value)
            self.quantity = True
        except Exception:
            w = None
        if w is None:
            w = QtWidgets.QDoubleSpinBox(self)
            w.setDecimals(8)
            w.setRange(-1e9, 1e9)
            if self.angle:
                w.setSuffix(" deg")
            else:
                from .. import pmlength
                pmlength.sketch_length(w, self.sketch.Document)
            w.setValue(value)
            self.quantity = False
        w.setObjectName("DatumValue")
        w.setKeyboardTracking(False)
        return w

    def line_edit(self):
        return self.value.findChild(QtWidgets.QLineEdit) or self.value.lineEdit()

    def typed_value(self):
        """The number typed in the box, in degrees for an angle, else in millimetres; None for an
        equation or text that is no quantity. The spin box takes typed text only when it loses
        the focus, and the check mark takes no focus: a value typed and then the check mark
        clicked (SolidWorks' way) would otherwise be lost (relations stock-08, real-click run)."""
        edit = self.line_edit()
        text = edit.text().strip() if edit is not None else ""
        if not text or text.startswith("=") or text.startswith('"') or self._as_opened(text):
            return None
        try:
            from .. import unitbox
            if self.angle and unitbox._incompatible_sum(text, "angle"):
                return None
            if not self.angle:
                text = unitbox.length_text(text)
                if not text:
                    return None
                symbol, factor = unitbox.sketch_unit(self.sketch)
                if not self.quantity:
                    symbol = self.value.property("fw_length_symbol") or symbol
                    factor = self.value.property("fw_length_factor") or factor
                parsed = unitbox.parse_length(text, symbol, factor)
                if parsed is not None:
                    return parsed
            if "Å" in text or "in" in text:
                from ..pmunits import native_lengths
                text = native_lengths(text)
            q = App.Units.Quantity(text)
            if q.Unit == App.Units.Unit():
                # a bare number is in the unit the box shows (SolidWorks: 3 in an IPS part is 3 in)
                value = float(q.Value) * (1.0 if self.angle else self.length_factor())
            else:
                value = float(q.getValueAs("deg" if self.angle else "mm"))
            return value if math.isfinite(value) else None
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:614", _fw_err)
            return None

    def length_factor(self):
        """Millimetres per unit of the length the box shows (1 in MMGS, 25.4 in IPS)."""
        try:
            from ..unitbox import sketch_unit
            return sketch_unit(self.sketch)[1]
        except Exception:
            return 1.0

    def current_value(self):
        """The value in the box, in degrees for an angle, else in millimetres."""
        preview = getattr(self, "_unit_preview", None)
        if preview and self.line_edit().text().strip() == preview[0]:
            return preview[1]
        typed = self.typed_value()
        if typed is not None:
            if self.quantity and hasattr(self, "_step_factor"):
                raw = float(self.value.property("rawValue"))
                # The focused edit can only print eight decimal places. After
                # a native step keep its raw result, including fractional inches.
                was = getattr(self, "_typed_raw", self._exact)
                if raw != was and abs(raw - typed) <= self._step_factor * 5.1e-9:
                    return raw
            return typed
        edit = self.line_edit()
        if getattr(self, "_exact", None) is not None and edit is not None \
                and self._as_opened(edit.text().strip()):
            return self._exact      # untouched: the exact value, not the rounded one the box shows
        if self.quantity:
            return float(self.value.property("rawValue"))
        return float(self.value.value())

    def set_value(self, v):
        self._unit_preview = None
        if self.quantity:
            self.value.setProperty("rawValue", v)
        else:
            self.value.setValue(v)
        self.select_number()

    def select_number(self):
        edit = self.line_edit()
        if edit is not None:
            self.value.setFocus()
            edit.selectAll()

    def step_value(self, steps):
        step = self.increment()
        self.set_value(self.current_value() + steps * step)

    def quantity_text(self):
        v = self.current_value()
        return "%.15g %s" % (v, "deg" if self.angle else "mm")

    def expression(self):
        edit = self.line_edit()
        text = edit.text().strip() if edit is not None else ""
        if re.fullmatch(r'"[^"]+"', text):
            return text             # recentvals r3: a picked File Property ("SW-Mass") is a link
        return text[1:].strip() if text.startswith("=") else None

    def apply_value(self, first=False):
        if self.linked:
            return          # Link Value tied the value to the shared one
        if self._table_untouched():
            return
        expr = self.expression()
        extra = 0.0 if self.angle else getattr(self, "extra", 0.0)
        edit = self.line_edit()
        if expr and self.expr0 and edit is not None and self._as_opened(edit.text().strip()):
            return          # the equation it opened with, untouched
        sign = getattr(self, "edge_sign", 1)
        limit = getattr(self, "edge_limit", None)
        if not expr and (extra or limit is not None):
            from .. import dimensionpm
            raw = dimensionpm._edge_datum(self.current_value(), sign, extra, limit)
        if not expr and self.link_name:
            # a linked value: the new value is the shared one, so every dimension on it follows
            if edit is not None and self._as_opened(edit.text().strip()):
                return
            from .. import equations
            equations.set_variable(self.sketch.Document, self.link_name, "%.12g %s" % (
                raw if extra else self.current_value(), "deg" if self.angle else "mm"))
            return
        if self.expr0 and not getattr(self, "_expr_cleared", False):
            # a new value or a new equation replaces the one there (SolidWorks)
            self.sketch.setExpression(self.expr_path, None)
            self._expr_cleared = True
        if expr:
            path = self.expr_path or ("Constraints[%d]" % self.index)
            fc = freecad_expression(self.sketch.Document, expr, target=(self.sketch, "." + path.lstrip(".")))
            try:
                from .. import equations
                name = equations.sw_name(*equations._own_dimension(self.sketch, path))
                if extra or limit is not None:
                    from .. import dimensionpm
                    dimensionpm._accept_dimension_expression(self.sketch, self.index, path, fc, name)
                else:
                    equations.accept_expression(self.sketch.Document, self.sketch, path, fc, name)
            except ValueError:
                if self.expr0 and self.expr_path:
                    self.sketch.setExpression(self.expr_path, self.expr0)     # the old equation stays
                    self._expr_cleared = False
                raise
        elif extra or limit is not None:
            dimensionpm._set_edge_datum(self.sketch, self.index, raw, setter=set_datum)
        else:
            if first and self.scale_first and not self.angle:
                from . import firstdim
                self.scaled_by = firstdim.on_first_dimension(self.sketch, self.index, self.current_value())
            set_datum(self.sketch, self.index, App.Units.Quantity(self.quantity_text()), self.constraint.Type)

    # --- the buttons ----------------------------------------------------------------------------
    def _no_flat_geometry(self, before):
        """rv30: a value that leaves a line with no length or a circle with no radius (a 0 height on a
        rectangle) is refused, as SolidWorks refuses it ("would result in invalid geometry")."""
        from . import invalid
        if invalid.degenerate(self.sketch, FLAT) - before:
            raise ValueError(FLAT_ERROR)

    def rebuild(self):
        from . import invalid
        try:
            before = invalid.degenerate(self.sketch, FLAT)
            value0 = self.sketch.Constraints[self.index].Value
        except Exception:
            before, value0 = None, None
        try:
            self.apply_value()
            self.sketch.solve()
            if before is not None:
                self._no_flat_geometry(before)
        except Exception as e:
            if FLAT_ERROR in str(e) and value0 is not None:
                try:   # rv30: Rebuild is not an undo step of its own, so the value it tried goes back here
                    self.sketch.setDatum(self.index, value0)
                except Exception as _fw_err:
                    _fw_log("fwsketch/modifybox.py:rebuild flat", _fw_err)
            self.value_failed(e)
        self.select_number()

    def value_failed(self, error):
        """SolidWorks (package 37): a value the solver cannot reach gets its own box and the old
        value comes back; other errors go to the status bar."""
        from . import invalid
        if invalid.value_error(error) or FLAT_ERROR in str(error):
            invalid.value_box(self)   # FreeCAD's setDatum (or rv30's check) has put the old value back
        else:
            status("Value Error: %s" % error)
        self.sketch.solve()

    def reverse(self):
        self.set_value(-self.current_value())

    # --- the value's menu ---------------------------------------------------------------------------
    def value_menu(self):
        """The arrow's menu: Global Variables (the part's), Functions and Link Value."""
        m = QtWidgets.QMenu(self)
        m.setObjectName("SketcherModifyValueMenuList")
        self._submenus = []
        gv = QtWidgets.QMenu("Global Variables", m)
        m.addMenu(gv)
        self._submenus.append(gv)
        names = global_variables(self.sketch.Document)
        for name in names:
            gv.addAction(name, lambda n=name: self.insert_text('"%s"' % n))
        gv.addSeparator()
        gv.addAction("Create Global Variable...", self.create_variable)
        fn = QtWidgets.QMenu("Functions", m)
        m.addMenu(fn)
        self._submenus.append(fn)
        for f in FUNCTIONS:
            fn.addAction(f, lambda t=f: self.insert_text(t if t == "pi" else t + "("))
        try:        # modifyeq-050: Dimensions, File Properties, Measure... (switch, off by default)
            from .. import modifyeq
            modifyeq.add_menus(self, m)
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:modifyeq-menu", _fw_err)
        m.addAction("Link Value...", self.link_value)
        um = QtWidgets.QMenu("Units", m)
        m.addMenu(um)
        self._submenus.append(um)
        for label, unit, factor in (ANGLE_UNITS if self.angle else LENGTH_UNITS):
            um.addAction(label, lambda u=unit, f=factor: self.show_in_unit(u, f))
        return m

    def show_value_menu(self):
        self._menu = self.value_menu()
        b = self.value_menu_button
        self._menu.popup(b.mapToGlobal(QtCore.QPoint(0, b.height())))

    def insert_text(self, text):
        """Puts text into the value as an equation (SolidWorks: picking a variable or a function
        starts one with =)."""
        edit = self.line_edit()
        if edit is None:
            return
        now = edit.text().strip()
        if not now.startswith("="):
            now = "="
        edit.setText(now + text)
        edit.setFocus()
        edit.end(False)

    def create_variable(self, name=None, value=None):
        """A new global variable with the box's value, used in the box (= "name")."""
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, "Global Variable", "Name:")
            if not ok or not name.strip():
                return None
        name = name.strip()
        v = self.current_value() if value is None else value
        try:
            from .. import equations
            # Create must not resize other features driven by an existing
            # variable. Existing names can be selected in the same submenu.
            if any(key == name for key, _, _ in equations.variables(self.sketch.Document)):
                status('"%s" already exists. Select it under Global Variables or choose a new name.' % name)
                return None
            # The editor returns mm or degrees. Bare lengths in equations
            # would instead be interpreted in the document's display unit.
            equations.set_variable(self.sketch.Document, name,
                                   "%.15g %s" % (v, "deg" if self.angle else "mm"))
        except Exception as error:
            status("Global Variable: %s" % error)
            return None
        edit = self.line_edit()
        if edit is not None:
            edit.setText('="%s"' % name)
        return name

    def link_value(self, name=None):
        """SolidWorks' Link Value: this dimension and others under one name keep one value; the
        first one to take the name holds it, the others follow it."""
        try:
            from .. import equations
        except Exception:
            equations = None
        if equations is not None and hasattr(equations, "link_value"):
            # part-wide, as the right-click Link Values (rcextras): across sketches and features
            if name is None:
                names = equations.linked_values(self.sketch.Document)
                name, ok = QtWidgets.QInputDialog.getItem(self, "Shared Values", "Name:", names or [""], 0, True)
                if not ok or not (name or "").strip():
                    return False
            try:
                path = self.expr_path or ("Constraints[%d]" % self.index)
                if equations.new_link_name(self.sketch, path, name) and not self.expression() and not self.link_name:
                    self.apply_value()      # the value typed so far is the one a new name takes
                equations.link_value(self.sketch, path, name.strip())
            except Exception as error:
                status("Link Value: %s" % error)
                return False
            self.linked = True
            self.sketch.solve()
            status("Linked to %s" % name.strip())
            self.accept()
            return True
        if name is None:
            try:
                from .. import rcextras
                names = rcextras.linked_names(self.sketch)
            except Exception:
                names = []
            name, ok = QtWidgets.QInputDialog.getItem(self, "Shared Values", "Name:", names or [""], 0, True)
            if not ok or not (name or "").strip():
                return False
        safe = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in name.strip())
        if safe[:1].isdigit():
            safe = "_" + safe
        sk = self.sketch
        master = next((i for i, c in enumerate(sk.Constraints) if c.Name == safe and i != self.index), None)
        try:
            from .. import rcextras
            flags = rcextras._flags(sk, rcextras.DISPLAY_PROP)
        except Exception:
            rcextras, flags = None, None
        if master is None:
            set_datum(self.sketch, self.index, App.Units.Quantity(self.quantity_text()), self.constraint.Type)
            sk.renameConstraint(self.index, safe)
            if rcextras is not None:
                rcextras._set_flags(sk, rcextras.DISPLAY_PROP, flags + ["%s:LinkMaster" % safe])
            self.name.setText(self._name_text(safe))
        else:
            if (sk.Constraints[master].Type == "Angle") != self.angle:
                status("An angle cannot share a value with a length")
                return False
            sk.setExpression("Constraints[%d]" % self.index, "Constraints.%s" % safe)
            self.linked = True
        sk.solve()
        status("Linked to %s" % safe)
        self.accept()
        return True

    def toggle_mark(self):
        set_marked(self.sketch, self.index, self.mark_button.isChecked())

    def show_config_menu(self):
        b = self.config_button
        self.config_menu.popup(b.mapToGlobal(QtCore.QPoint(0, b.height())))

    def pick_scope(self, key):
        """This Configuration / All Configurations, or the Specify Configurations box's names."""
        labels = {THIS_CONFIG: "This Configuration", ALL_CONFIGS: "All Configurations"}
        if key != "specify":
            self.config_scope = key
            self.config_button.setToolTip(labels[key])
            return

        def chosen(names):
            names = list(names or [])
            if names:
                self.config_scope = names
                self.config_button.setToolTip("Specify Configurations: %s" % ", ".join(names))
                self.config_actions["specify"].setChecked(True)
            self.select_number()
        # the Specify box stays open over this one (it calls chosen on OK); until then the old choice holds
        cur = self.config_scope
        self.config_actions["specify" if isinstance(cur, list) else cur].setChecked(True)
        try:
            try:
                _configs().specify(self.sketch.Document, chosen, parent=self)
            except TypeError:
                _configs().specify(self.sketch.Document, chosen)
        except Exception as e:
            status("Specify Configurations: %s" % e)

    def _column_now(self, cfg):
        """The configuration table's column the dimension follows as the box opens: a new value takes its formula off,
        and with a new name in the same box its sizes in the other configurations were not found again."""
        name = self.sketch.Constraints[self.index].Name
        if not name or getattr(self.sketch, "TypeId", "") != "Sketcher::SketchObject":
            return None
        try:
            return cfg.bound(cfg.table(self.sketch.Document, create=False), self.sketch, "Constraints.%s" % name)
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:column", _fw_err)
            return None

    def apply_to_configurations(self):
        """The kept value through the ConfigurationManager, for the scope picked on the button."""
        if not self.sketch.Constraints[self.index].Name:
            self.sketch.renameConstraint(self.index, unique_dimension_name(self.sketch, self.index))
            self.name.setText(self._name_text(self.sketch.Constraints[self.index].Name))
        name = self.sketch.Constraints[self.index].Name
        unit = "deg" if self.angle else "mm"
        _configs().set_value(self.sketch, "Constraints.%s" % name, App.Units.Quantity(self.quantity_text()),
                             self.config_scope or THIS_CONFIG, old=App.Units.Quantity("%.8g %s" % (self.initial, unit)),
                             column=self.config_column)

    def show_in_unit(self, unit, factor):
        edit = self.line_edit()
        if edit is not None:
            # Display conversion alone must never round a stored datum.
            value = self.current_value()
            text = "%.10g %s" % (value / factor, unit)
            edit.setText(text)
            # The compact spin suffix can change "36.99 deg" to "36.99deg"
            # synchronously. Match the actual preview to retain the exact
            # datum. A user edit clears it in _typed_now.
            self._unit_preview = (edit.text().strip(), value)
            self.select_number()

    def _name_text(self, name):
        """D2@Sketch1: the dimension's name, or the D# it would get, and its sketch."""
        try:
            return "%s@%s" % (name or unique_dimension_name(self.sketch, self.index), self.sketch.Label)
        except Exception:
            return name or ""

    def _typed_name(self):
        """The name typed, without its @Sketch1; "" when an unnamed dimension's D# is left as shown."""
        text = self.name.text().strip()
        tail = "@" + (getattr(self.sketch, "Label", "") or "")   # a feature's own dimension (Pad depth) has no sketch
        if text.endswith(tail):
            text = text[:-len(tail)].strip()
        if not self.constraint.Name and text == unique_dimension_name(self.sketch, self.index):
            return ""
        return text

    def _full_value_text(self):
        """SolidWorks' Modify box shows the value as it is (64.9106mm), at least to the document's
        decimals, not rounded to them (fix233, look audit U5)."""
        try:
            edit = self.line_edit()
            v = getattr(self, "_exact", None)
            if edit is None or v is None or not self.quantity:
                return
            self._box_text = edit.text().strip()
            try:
                from .. import unitspage
                least = int(unitspage.angle_decimals(self.sketch.Document) if self.angle else unitspage.decimals())
            except Exception:
                least = 2
            if self.angle:
                shown, unit = v, "°"
            else:
                from ..unitbox import sketch_unit
                unit, factor = sketch_unit(self.sketch)
                shown = v / factor
            text = "%.8f" % shown
            whole, _, frac = text.partition(".")
            frac = frac.rstrip("0")
            if len(frac) < least:
                frac = frac + "0" * (least - len(frac))
            number = whole + ("." + frac if frac else "")
            edit.setText("%s %s" % (number, unit) if unit != "°" else number + unit)
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:full value", _fw_err)

    def accept(self):
        from . import invalid
        edit = self.line_edit()
        if (not self.angle and self._user_typed and not self.expression() and not self.linked
                and not self._as_opened(edit.text().strip()) and self.typed_value() is None):
            invalid._box(QtWidgets.QMessageBox.Warning, "Modify", "Enter a length, for example 12.7 mm.",
                         "InvalidDimensionLength", self)
            self.select_number()
            return
        typed = self._typed_name()
        from .. import formulanames
        pending = typed and not formulanames.fits(self.sketch, typed) and self.expression()
        if invalid.unsafe_linked_name(self.sketch, self.index, typed, pending):
            invalid._box(QtWidgets.QMessageBox.Warning, "Dimension Name", invalid.LINKED_NAME_TEXT,
                         "LinkedDimensionName", self)
            self.name.setFocus()
            self.name.selectAll()
            return
        if invalid.bad_name(typed):
            # SolidWorks (package 38): the name is refused and the box stays open
            invalid.name_box(self)
            self.name.setFocus()
            self.name.selectAll()
            return
        try:   # nothing changed: write nothing, so no undo step and Redo stays (SolidWorks)
            if self.own_transaction and self._untouched(self._typed_name() or (self.constraint.Name or "")):
                self._drop_own_step()
                self.success = True
                super().accept()
                return
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:untouched", _fw_err)
        try:
            from . import invalid as _invalid
            before = _invalid.degenerate(self.sketch, FLAT)
            self.apply_value(first=True)
            self.sketch.solve()
            self._no_flat_geometry(before)
            name = self._typed_name()
            if name and name != (self.constraint.Name or ""):
                try:
                    self.sketch.renameConstraint(self.index, name)
                except Exception as _fw_err:
                    _fw_log("fwsketch/modifybox.py:866", _fw_err)
            if (self.config_scope is not None or self.table_link and not self.linked) and not self.expression() \
                    and not self._table_untouched():
                self.apply_to_configurations()
            if self.own_transaction and self._untouched(name or (self.constraint.Name or "")):
                self._drop_own_step()     # nothing changed: no empty undo step
            else:
                self.sketch.Document.commitTransaction()
            self.sketch.solve()
            self.success = True
            if self.scaled_by:
                sketch = self.sketch
                factor = self.scaled_by
                QtCore.QTimer.singleShot(0, lambda: _frame_scaled_sketch(sketch, factor))
        except Exception as e:
            from . import invalid
            if self.expression() and type(e).__name__ == "Refused":
                # nothing was written: the reason is shown and the equation can be put right
                invalid._box(QtWidgets.QMessageBox.Warning, "Modify", str(e), "InvalidEquation", self)
                self.select_number()
                return
            self.sketch.Document.abortTransaction()
            if invalid.value_error(e) or FLAT_ERROR in str(e):
                invalid.value_box()
            else:
                status("Value Error: %s" % e)
            self.sketch.solve()
        super().accept()

    def _untouched(self, name):
        """The box changed nothing: same value, no equation or link, same name and mark, no
        configurations (their table is written on every accept), the sketch not scaled."""
        try:
            v0, v = float(self.initial), float(self.current_value())
        except Exception:
            return False
        return (abs(v - v0) <= 1e-12 * (1.0 + abs(v0)) and not self.expression() and not self.linked
                and name == (self.constraint.Name or "") and self.mark_button.isChecked() == self._mark0
                and (self.config_scope is None or self._table_untouched()) and not self.scaled_by)

    def _drop_own_step(self):
        """Abort the box's step. A step that recorded nothing yet stays armed in FreeCAD after
        abortTransaction (it opens on the next change, e.g. the recompute below, and wipes Redo),
        so the box's own step is also closed at application level."""
        self.sketch.Document.abortTransaction()
        if self.own_transaction:
            try:
                if App.getActiveTransaction():
                    App.closeActiveTransaction(True)
            except Exception as _fw_err:
                _fw_log("fwsketch/modifybox.py:drop step", _fw_err)

    def reject(self):
        try:   # the sketch may be gone when the box is closed with its document (window closed)
            self._drop_own_step()
            self.sketch.recompute()
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:887", _fw_err)
        super().reject()

    def run(self):
        """Show the box beside the pointer and wait; True when the value was kept."""
        global _running_box
        if editor_open():
            raise RuntimeError("A sketch dimension is already being modified")
        _running_box = self
        try:
            return self._run_dialog()
        finally:
            _running_box = None
            self.deleteLater()

    def _run_dialog(self):
        try:        # modifyeq-050: what is picked now, for Measure... (the box blocks the graphics area)
            from .. import modifyeq
            modifyeq.snapshot(self)
        except Exception as _fw_err:
            _fw_log("fwsketch/modifybox.py:modifyeq-snapshot", _fw_err)
        for hook in BOX_HOOKS:
            hook(self)
        self.setWindowModality(QtCore.Qt.ApplicationModal)
        self.show()
        self._equation_back()
        try:
            shown = "%s" % self.line_edit().text() if self.line_edit() is not None else ""
        except Exception:
            shown = ""
        clear_of_dimension(self, shown)
        self.raise_()
        self.activateWindow()
        self.value.setFocus()
        self._equation_back()
        self.select_number()
        # the window's activation can come after this and put the caret back (Windows, a box after the
        # first): select the whole value again once it is up, unless something was typed already
        opened = self.line_edit().text() if self.line_edit() is not None else None

        def again():
            if not self.isVisible():
                return
            self._equation_back()
            edit = self.line_edit()
            if edit is not None and edit.text() == opened and not edit.hasSelectedText():
                self.select_number()
        for ms in (0, 80, 250):
            QtCore.QTimer.singleShot(ms, self, again)
        self.exec()
        return self.success
