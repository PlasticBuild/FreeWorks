# SPDX-License-Identifier: LGPL-2.1-or-later
"""What every FreeWorks sketch tool shares on stock FreeCAD.

A tool takes the left button and pointer moves in the 3D view away from FreeCAD's sketcher with
a Qt event filter on the view (middle button, wheel and other buttons pass through, so the view
still pans, turns and zooms), snaps the pointer with snap.Snapper, draws its own preview,
inference lines and markers (scene.Scene), shows the relations about to be added as glyphs on
the pointer (cursor.ToolCursor) and writes geometry and relations with the SketchObject API,
one undo step per element.

Mouse, as SolidWorks (patch 08): click-click places points; a press, drag and release from the
tool's first point places the next point at the release. A press and release closer than the
drag distance stay a click. Esc ends the tool (Mod/Sketcher EscapeEndsTool, default on; off =
FreeCAD: Esc works like a right click). A right click cancels what is being drawn, and ends the
tool when nothing is (DrawSketchDefaultHandler rightButtonOrEsc). Ctrl suppresses inference,
Shift snaps lengths and arc angles (snap.py).

Subclasses implement: icon_name(), is_first_state(), on_move(decision) -> suggestions for the
pointer glyphs, on_click(decision), and may override after_click_drag(), on_key(key),
cancel_current() and reset()."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import math

import FreeCAD as App
import FreeCADGui as Gui

from PySide import QtCore, QtGui, QtWidgets

from .vec import sub, mul, length, Gauge, FLAT
from . import inference as I
from . import snap as S
from . import relations as R
from .scene import Scene
from .cursor import ToolCursor, glyphs_for, HORIZONTAL, VERTICAL

SKETCHER_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher"
GENERAL_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"

_active = None


def _redraw_tool_buttons():
    """Request a repaint on tool transitions without changing QAction state."""
    try:
        from .. import shell
        host = shell.shell()
        if host is None or not host.enabled:
            return
        for binding in tuple(host.bindings.values()):
            if any(n.startswith(("FreeWorks_", "SWStyle_TF_FreeWorks_")) for n in (binding.cmd.natives or ())):
                binding.changed.emit()
    except Exception as error:
        _fw_log("fwsketch/toolbase.py:command-paint", error)


def _finish_quick_snap():
    """Do not transfer an unfinished pick to the next sketch command."""
    try:
        from ..quicksnaps import ONE_SHOT
        if ONE_SHOT.key is not None:
            ONE_SHOT.finish()
            return True
    except Exception as error:
        _fw_log("toolbase.py:cancel quick snap", error)
    return False


class _EditEnd:
    """fix237 (look audit AC5): Exit Sketch (or any end of the sketch edit) with a tool still on
    and no pointer move after it left the tool running, its hint and prompt on the status bar
    through the next features. The tool now ends with the edit. Gui observer (slotResetEdit only)."""

    def slotResetEdit(self, _vp):
        QtCore.QTimer.singleShot(0, self._check)

    def _check(self):
        global _active
        tool = _active
        if tool is None:
            return
        try:
            if not tool._still_editing():
                tool.end()
        except Exception as _fw_err:
            _fw_log("fwsketch/toolbase.py: edit end", _fw_err)
            if _active is tool:
                _active = None      # the document is gone
                _redraw_tool_buttons()


_edit_watch = [None]


def _watch_edit():
    if _edit_watch[0] is None:
        try:
            watch = _EditEnd()
            Gui.addDocumentObserver(watch)
            _edit_watch[0] = watch
        except Exception as _fw_err:
            _fw_log("fwsketch/toolbase.py: edit watch", _fw_err)
            _edit_watch[0] = False


def active():
    """The running tool, or None."""
    return _active


# Undo or Redo under a running tool (Ctrl+Z while a chain is drawn): what the tool remembers of the
# sketch (the chain's last line, the entities picked so far) is gone or renumbered. Seen as: Ctrl+Z
# in a line chain, the next line got "Coincident" between its own two ends and the sketch no longer
# solved. An App document observer tells the tool (SketchTool.after_undo).
_step_watch = [None]


class _StepWatch:
    def slotUndoDocument(self, doc):
        _stepped(doc)

    def slotRedoDocument(self, doc):
        _stepped(doc)


def _stepped(doc):
    try:
        name = doc.Name
    except Exception:
        return
    QtCore.QTimer.singleShot(0, lambda: _prune_selection(name))     # once the step is in the sketch
    tool = _active
    if tool is None:
        return
    try:
        if tool.sketch.Document.Name != name:
            return
        tool.after_undo()
    except Exception as error:
        App.Console.PrintLog("Sketch tool after Undo: %s\n" % error)


def _prune_selection(doc_name):
    """Undo took entities away that were selected: FreeCAD keeps their names selected, and the next
    Delete then fails ("Not able to delete geometries" in the Report view). SolidWorks has nothing
    selected after such an Undo: the selection is cleared when it names something that is gone."""
    try:
        try:
            _gdoc, sketch = edited_sketch()
        except RuntimeError:
            return
        if sketch.Document.Name != doc_name:
            return
        stale = False
        for ex in Gui.Selection.getSelectionEx(doc_name):
            if ex.Object is None or ex.Object.Name != sketch.Name:
                continue
            for sub in ex.SubElementNames:
                if sub.startswith("Edge") and sub[4:].isdigit():
                    stale = stale or int(sub[4:]) > sketch.GeometryCount
                elif sub.startswith("Vertex") and sub[6:].isdigit():
                    stale = stale or sketch.getGeoVertexIndex(int(sub[6:]) - 1)[0] == -2000
                elif sub.startswith("Constraint") and sub[10:].isdigit():
                    stale = stale or int(sub[10:]) > sketch.ConstraintCount
                elif sub.startswith("ExternalEdge") and sub[12:].isdigit():
                    stale = stale or int(sub[12:]) > len(sketch.ExternalGeo) - 2
        if stale:
            Gui.Selection.clearSelection()
    except Exception as error:
        App.Console.PrintLog("Sketch selection after Undo: %s\n" % error)


def _watch_steps():
    if _step_watch[0] is None:
        try:
            watch = _StepWatch()
            App.addDocumentObserver(watch)
            _step_watch[0] = watch
        except Exception as error:
            App.Console.PrintLog("Sketch tools: no Undo watch: %s\n" % error)
            _step_watch[0] = False


def other_buttons(event):
    """True when a button other than the left one is held during this mouse event (the view is
    being panned or turned). Integers, not Qt's flag objects: on Windows' PySide the flag
    arithmetic read a middle-button drag as no button (stock runs 2-4)."""
    try:
        held = event.buttons()
        value = getattr(held, "value", None)      # PySide6 enum flags carry .value; int() may not take them
        if value is None:
            value = int(held)
        return bool(int(value) & ~1)              # Qt.LeftButton == 1
    except Exception:
        try:
            return bool(event.buttons() & ~QtCore.Qt.LeftButton)
        except Exception:
            return False


def preselected_subs(sketch):
    """The sub-elements of sketch under the pointer (FreeCAD's preselection), as "Edge1", "Vertex3"...
    A sketch edited through its Body (the Sketch button on a picked plane) is preselected as the Body
    with "Sketch.Edge1": both forms count."""
    try:
        pre = Gui.Selection.getPreselection()
        if pre.DocumentName != sketch.Document.Name:
            return []
        out = []
        for sub in pre.SubElementNames:
            # "Edge1", "Sketch.Edge1", or with a mapped name "Sketch.;g2;SKT.Edge2"
            parts = sub.split(".")
            objects = [x for x in parts[:-1] if x and not x.startswith(";")]
            owner = objects[-1] if objects else pre.ObjectName
            if owner == sketch.Name and parts[-1]:
                out.append(parts[-1])
        if out:
            from . import leftbehind
            if leftbehind.drop(sketch, out[0]):     # the pointer has moved on
                return []
        return out
    except Exception:
        return []


def prune_unused_references(sketch, before):
    """A model edge referenced for an automatic relation the solver then refused: the reference
    goes again (SolidWorks keeps no copy of an edge no relation uses). before: ExternalGeo count
    before the references were made; nothing is done when none was added. Only at the end of a step:
    a reference taken away renumbers the ones after it."""
    try:
        if len(sketch.ExternalGeo) > before:
            from . import references
            references.prune(sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/toolbase.py: prune references", _fw_err)


def automatic_relations():
    """SolidWorks' Tools > Sketch Settings > Automatic Relations (FreeCAD's Auto constraints): off,
    the tools still snap and show their inferences, but add no relation of their own."""
    try:
        gdoc = Gui.ActiveDocument
        vp = gdoc.getInEdit() if gdoc is not None else None
        if vp is not None and hasattr(vp, "Autoconstraints"):
            return bool(vp.Autoconstraints)
    except Exception as _fw_err:
        _fw_log("fwsketch/toolbase.py:106", _fw_err)
    return param_bool(GENERAL_GROUP, "AutoConstraints", True)


def _digit(key):
    if QtCore.Qt.Key_0 <= key <= QtCore.Qt.Key_9:
        return chr(ord("0") + key - QtCore.Qt.Key_0)
    if key in (QtCore.Qt.Key_Period, QtCore.Qt.Key_Comma):
        return "."
    return None


def _input_value(edit, *, angle=False):
    """Read a floating sketch field. Only bare lengths use the document's unit."""
    from ..unitbox import parse
    text = edit.text().strip()
    if angle:
        value = parse(text.replace("°", " deg"), unit="deg")
    else:
        from ..unitbox import parse_length
        factor, symbol = length_unit()
        value = parse_length(text, symbol, factor)
    if value is not None and math.isfinite(value) and (angle or value > 1.e-9):
        return value
    _retry_input(edit, "Enter an angle." if angle else "Enter a positive length.")
    return None


def _retry_input(edit, note):
    edit.setFocus()
    edit.selectAll()
    QtWidgets.QToolTip.showText(edit.mapToGlobal(edit.rect().bottomLeft()), note, edit)


class ValuesBox(QtCore.QObject):
    """SolidWorks' on-screen numeric input: one box per value beside the pointer; Tab goes to the
    next, Enter keeps them, Esc closes only the boxes."""
    accepted = QtCore.Signal(object)
    cancelled = QtCore.Signal()

    def __init__(self, parent, labels, first):
        super().__init__(parent)
        self.frame = QtWidgets.QFrame(parent)
        self.frame.setObjectName("FreeWorksValuesBox")
        lay = QtWidgets.QHBoxLayout(self.frame)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.edits = []
        for i, label in enumerate(labels):
            e = QtWidgets.QLineEdit(self.frame)
            e.setObjectName("FreeWorksValue%d" % (i + 1))
            e.setPlaceholderText(label)
            e.setToolTip(label)
            e.setFixedWidth(80)
            e.installEventFilter(self)
            e.returnPressed.connect(self._accept)
            lay.addWidget(e)
            self.edits.append(e)
        self.edits[0].setText(first)

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        try:
            if event.type() == QtCore.QEvent.KeyPress:
                if event.key() == QtCore.Qt.Key_Escape:
                    self.cancelled.emit()
                    return True
                if event.key() in (QtCore.Qt.Key_Tab, QtCore.Qt.Key_Backtab) and obj in self.edits:
                    k = self.edits.index(obj)
                    nxt = self.edits[(k + (1 if event.key() == QtCore.Qt.Key_Tab else -1)) % len(self.edits)]
                    nxt.setFocus()
                    nxt.selectAll()
                    return True
        except Exception:
            return False
        return False

    def _accept(self):
        values = []
        # One blank rectangle dimension follows the pointer. Require at least one value.
        any_text = any(e.text().strip() for e in self.edits)
        for e in self.edits:
            if any_text and not e.text().strip():
                values.append(None)
                continue
            value = _input_value(e, angle="Angle" in (e.placeholderText() or ""))
            if value is None:
                return
            values.append(value)
        self.accepted.emit(values)

    def move(self, x, y):
        self.frame.move(x, y)

    def show(self):
        self.frame.adjustSize()
        self.frame.show()
        self.frame.raise_()
        self.edits[0].setFocus()
        self.edits[0].end(False)

    def close(self):
        self.frame.hide()
        self.frame.deleteLater()
        self.deleteLater()


def toward(origin, cur, dist):
    """The point dist from origin in the direction of cur (along x when cur is origin)."""
    dx, dy = (cur[0] - origin[0], cur[1] - origin[1]) if cur is not None else (0.0, 0.0)
    n = math.hypot(dx, dy)
    ux, uy = (dx / n, dy / n) if n > 1e-12 else (1.0, 0.0)
    return (origin[0] + ux * dist, origin[1] + uy * dist)


def side_of(value):
    return -1.0 if value < 0 else 1.0


def lines_of(sketch, geos):
    """The (geo, horizontal-ish) of the solid lines among geos."""
    out = []
    for g in geos:
        try:
            geo = sketch.Geometry[g]
            if type(geo).__name__ != "LineSegment" or sketch.getConstruction(g):
                continue
            d = geo.EndPoint - geo.StartPoint
            out.append((g, abs(d.x) >= abs(d.y)))
        except Exception:
            continue
    return out


def param_bool(group, name, default):
    try:
        return App.ParamGet(group).GetBool(name, default)
    except Exception:
        return default


def continuous_mode():
    return param_bool(SKETCHER_GROUP, "ContinuousCreationMode", True)


def escape_ends_tool():
    return param_bool(SKETCHER_GROUP, "EscapeEndsTool", True)


def click_drag_drawing():
    return param_bool(SKETCHER_GROUP, "ClickDragDrawing", True)


def show_cursor_coords():
    return param_bool(GENERAL_GROUP, "ShowCursorCoords", True)


def midpoint_wake_on():
    """midsnap r1: Mod/Sketcher/Snap FwMidpointWakeSW (default on): a line snapped at its midpoint is drawn as in
    SolidWorks (pale dotted, blue end squares, yellow midpoint square). Off = the orange outline and dot."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/Snap").GetBool("FwMidpointWakeSW", True)
    except Exception:
        return True


def previous_line_lit_on():
    """Mod/Sketcher/Snap FwPreviousLineLit (default on): the segment a chain goes on from stays lit while the next one
    is drawn, as in SolidWorks."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/Snap").GetBool("FwPreviousLineLit", True)
    except Exception:
        return True


def length_unit():
    """(mm per unit, symbol) of the document's length unit, the one the status bar shows: inches in an
    IPS part. FreeCAD's US customary schema changes unit with the size (thou below a tenth of an inch,
    yards above a yard); SolidWorks keeps the document unit, so take the unit of one inch."""
    if App.ActiveDocument is not None and hasattr(App.ActiveDocument, "UnitSystem"):
        from ..unitbox import sketch_unit
        symbol, factor = sketch_unit()
        return factor, symbol
    try:
        _text, factor, unit = App.Units.schemaTranslate(App.Units.Quantity(25.4, App.Units.Length), App.Units.getSchema())
        if factor > 0 and unit:
            return float(factor), unit
    except Exception as _fw_err:
        _fw_log("fwsketch/toolbase.py:257", _fw_err)
    return 1.0, "mm"


def _decimals():
    try:
        return max(0, min(8, App.ParamGet("User parameter:BaseApp/Preferences/Units").GetInt("Decimals", 2)))
    except Exception:
        return 2


def _trim(text):
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def fmt_length(value, decimals=None):
    """A length as SolidWorks' pointer readout shows it: the document's decimals with the trailing
    zeros dropped and no unit ("23.14", "30.8", "25"), in the document's unit."""
    factor, _unit = length_unit()
    return _trim("%.*f" % (_decimals() if decimals is None else decimals, value / factor))


def fmt_angle(degrees, decimals=None):
    return _trim("%.*f" % (_decimals() if decimals is None else decimals, degrees)) + "°"


class ViewMath:
    """The view of the edited sketch: device pixels to sketch coordinates and back."""

    def setup_view(self, gdoc, sketch):
        self.gdoc, self.sketch = gdoc, sketch
        self.vp = gdoc.getObject(sketch.Name)
        self.view = gdoc.ActiveView
        self.quarter = self.view.graphicsView()
        self.viewport = self.quarter.viewport()
        self.matrix = gdoc.EditingTransform
        self.to_local = self.matrix.inverse()
        self.ratio = self.viewport.devicePixelRatioF()

    def _grid_size(self):
        try:
            return float(self.vp.GridSize)
        except Exception:
            return 0.0

    def plane_point(self, x, y):
        """Sketch coordinates where the view ray through device pixel (x, y) meets the sketch."""
        p = self.view.getPoint(int(x), int(y))
        d = self.view.getViewDirection()
        o = self.matrix.multVec(App.Vector(0, 0, 0))
        n = self.matrix.multVec(App.Vector(0, 0, 1)) - o
        denom = d.dot(n)
        if abs(denom) < 1e-12:
            return None
        t = (o - p).dot(n) / denom
        local = self.to_local.multVec(p + d * t)
        return (local.x, local.y)

    def pixel_size(self, x, y):
        """Sketch units per logical pixel around device pixel (x, y)."""
        a, b = self.plane_point(x, y), self.plane_point(x + 10, y)
        if a is None or b is None:
            return 0.0
        return length(sub(b, a)) / 10.0 * self.ratio

    def gauge(self, x, y):
        """Distances as they look around device pixel (x, y): vec.Gauge."""
        o, a, b = self.plane_point(x, y), self.plane_point(x + 10, y), self.plane_point(x, y + 10)
        if o is None or a is None or b is None:
            return FLAT
        k = self.ratio / 10.0
        return Gauge(mul(sub(a, o), k), mul(sub(b, o), k))

    def _view_box(self):
        w, h = self.view.getSize()
        corners = [self.plane_point(0, 0), self.plane_point(w, 0), self.plane_point(0, h), self.plane_point(w, h)]
        if any(c is None for c in corners):
            return None
        xs, ys = [c[0] for c in corners], [c[1] for c in corners]
        margin = 0.1 * max(max(xs) - min(xs), max(ys) - min(ys))
        return (min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin)

    def event_pixel(self, at):
        """Map a recorded global mouse position to the view's device pixels."""
        pos = self.viewport.mapFromGlobal(at)
        scale = self.viewport.devicePixelRatioF()
        x = int(pos.x() * scale + 0.5)
        y = self.view.getSize()[1] - 1 - int(pos.y() * scale + 0.5)
        return x, y

    def pointer(self):
        """(sketch point under the pointer or None, sketch units per pixel there)."""
        x, y = self.view.getCursorPos()
        return self.plane_point(x, y), self.pixel_size(x, y)


def sketch_point(sketch, view, x, y):
    """The place in the sketch (z = 0) that is seen at device pixel (x, y), also in a view that is tilted and
    in a part edited inside its assembly. view.getPoint alone is a point in front of the sketch."""
    p, d = view.getPoint(int(x), int(y)), view.getViewDirection()
    back = None
    try:
        gdoc = Gui.ActiveDocument
        vp = gdoc.getInEdit() if gdoc is not None else None
        if vp is not None and vp.Object is sketch:
            back = gdoc.EditingTransform.inverse()
    except Exception as _fw_err:
        _fw_log("fwsketch/toolbase.py:sketch_point", _fw_err)
    if back is None:
        back = sketch.getGlobalPlacement().inverse().toMatrix()
    a, b = back.multVec(p), back.multVec(p + d)
    along = b - a
    if abs(along.z) > 1e-9 * max(along.Length, 1e-300):
        a = a - along * (a.z / along.z)
    return App.Vector(a.x, a.y, 0)


def _ensure_cursor(viewport, cursor):
    # setCursor dispatches CursorChange even for the same crosshair.
    # Check the live widget so that a temporary replacement or an
    # inherited cursor is corrected on the very next move.
    if not viewport.testAttribute(QtCore.Qt.WA_SetCursor) or viewport.cursor() != cursor:
        viewport.setCursor(cursor)


def tell(text):
    """One line in the status bar: why a click did nothing. The report view alone is not seen."""
    try:
        import FreeCADGui
        FreeCADGui.getMainWindow().statusBar().showMessage(text, 6000)
    except Exception as err:
        _fw_log("toolbase.py:tell", err)


class SketchTool(QtCore.QObject, ViewMath):
    """A tool on the sketch being edited in gdoc's active view."""

    # state names shared by the tools
    FIRST, SECOND, THIRD = 0, 1, 2

    def __init__(self, gdoc, sketch, construction=False):
        super().__init__()
        self.setup_view(gdoc, sketch)
        self.construction = construction  # the geometry is drawn as construction (Centerline)
        self.snapper = S.Snapper(sketch, grid_size=self._grid_size, view_box=self._view_box)
        self.scene = None
        self.cursor = None
        self.tail = None
        self.decision = None         # of the last move
        self.suggestions = []        # of the last move
        self.seen = FLAT             # distances as they look around the pointer (vec.Gauge)
        self.created = []            # geo ids this tool added
        self.placements = []         # the geo ids of each placement (paramedit: Parameters boxes)
        self.log = []                # (winner, position, suggestion keys, crossing) per move, for tests
        self.state = self.FIRST
        self._press = None           # (global QPoint, was first state) of the left press being held
        self._dragged = False
        self._other_down = False     # a middle (or other) button is held: the view navigates
        self._hinted = None          # the state the status-bar hints were last shown for
        self._app = QtWidgets.QApplication.instance()

    # --- for subclasses --------------------------------------------------------------------
    def icon_name(self):
        return "Sketcher_Pointer_Create_Lineset"

    def icon_badge(self):
        """A 16 px icon drawn on the crosshair instead of a pointer icon of its own."""
        return None

    def is_first_state(self):
        return self.state == self.FIRST

    def starts_click_drag(self):
        """The next press places the tool's first point: a drag from it places the second."""
        return self.is_first_state()

    def on_move(self, d):
        """Update the preview for the snapped decision d; return the suggestions to show."""
        return []

    def on_click(self, d):
        pass

    def after_click_drag(self):
        pass

    def on_key(self, key):
        """A key while the pointer is over the view; True when the tool used it."""
        return False

    def cancel_current(self):
        """A right click while something is being drawn: drop it, keep the tool."""
        self.reset()

    def reset(self):
        self._discard_numeric_input()
        self.state = self.FIRST
        self.suggestions = []
        self.snapper.set_reference(None)
        if self.scene is not None:
            self.scene.clear()

    def after_undo(self):
        """Undo or Redo ran while the tool is up: the element being drawn is dropped and the tool
        waits for its first point again (SolidWorks: Ctrl+Z takes the last entity back and the tool
        stays, with no rubber band)."""
        self._press = None
        self._dragged = False
        self.reset()
        self._count_after = None
        self.snapper.sketch_changed()
        self._hinted = None
        self.show_hints()

    def title(self):
        return "Sketch tool"

    # --- life --------------------------------------------------------------------------------
    def begin(self):
        global _active
        # This snapper was constructed before the previous tool ended.
        # Reload its options if it inherited the one-shot filter.
        if _finish_quick_snap():
            self.snapper.p = S.Params()
        if _active is not None:
            try:
                _active.end()
            except Exception as _fw_err:
                # crash hunt 12-10: a tool whose document closed under it must not block the next tool
                _fw_log("fwsketch/toolbase.py: stale tool end", _fw_err)
            _active = None
        else:
            # a stock Sketcher tool still running (its own toolbar button, continuous mode): end it
            # first, as SolidWorks swaps tools, while no FreeWorks filter is up yet; its page's Esc
            # later would otherwise end this new tool at once (fix158)
            try:
                from .. import nativepms
                nativepms._end_tool()
            except Exception as _fw_err:
                _fw_log("fwsketch/toolbase.py:421", _fw_err)
        _active = self
        _watch_steps()
        _watch_edit()
        self.scene = Scene(self.view, self.matrix, self.ratio)
        self.cursor = ToolCursor(self.icon_name(), self.ratio, self.icon_badge())
        from .cursor import Tail
        self.tail = Tail(self.viewport, self.cursor)
        for w in (self.viewport, self.quarter):
            w.installEventFilter(self)
        from . import appevents
        appevents.listen(self, (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease, QtCore.QEvent.MouseButtonDblClick, QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.MouseMove, QtCore.QEvent.ShortcutOverride))   # one application filter (fix65)
        self.viewport.setCursor(self.cursor.cursor())
        try:
            self.quarter.setFocus()
        except RuntimeError as _fw_err:
            _fw_log("fwsketch/toolbase.py:435", _fw_err)
        self.reset()
        self._hinted = None
        self.show_hints()
        _redraw_tool_buttons()

    def hint_state(self):
        """The state the status-bar hints are for (hints.HINTS[title][state])."""
        return self.state

    def show_hints(self):
        state = self.hint_state()
        if state == self._hinted:
            return
        self._hinted = state
        try:
            from . import hints
            hints.show(self.title(), state)
        except Exception as _fw_err:
            _fw_log("fwsketch/toolbase.py:453", _fw_err)

    def end(self):
        global _active
        self._discard_numeric_input()
        for w in (self.viewport, self.quarter):
            try:
                w.removeEventFilter(self)
            except RuntimeError as _fw_err:
                _fw_log("fwsketch/toolbase.py:461", _fw_err)
        from . import appevents
        appevents.stop(self)
        try:
            from . import hints
            hints.hide()
        except Exception as _fw_err:
            _fw_log("fwsketch/toolbase.py:468", _fw_err)
        try:
            self.viewport.unsetCursor()
        except RuntimeError as _fw_err:
            _fw_log("fwsketch/toolbase.py:472", _fw_err)
        if getattr(self, "tail", None) is not None:
            self.tail.close()
            self.tail = None
        if self.scene is not None:
            self.scene.remove()
            self.scene = None
        self.snapper.reset()
        if _active is self:
            _active = None
            _redraw_tool_buttons()
            _finish_quick_snap()

    def finish_or_continue(self):
        """The element is done (a chain ended, a shape placed): stay for the next one in
        continuous mode, else end the tool."""
        if continuous_mode():
            self.reset()
            self._move()
        else:
            self.end()

    # --- events ----------------------------------------------------------------------------------
    TOOL_KEYS = (QtCore.Qt.Key_Escape, QtCore.Qt.Key_A, QtCore.Qt.Key_M)

    @staticmethod
    def _lkey(event):
        """filterkeys-1126: the key as the tool knows it (A, the line/arc switch, follows Customize > Keyboard)."""
        try:
            from .. import filterkeys
            return filterkeys.logical(event.key(), event.modifiers())[0]
        except Exception:
            return event.key()

    def claims_key(self, key):
        """Keys the tool takes ahead of FreeCAD's shortcuts while the pointer is over the view."""
        if _digit(key) is not None and self._numeric_spec_now() is not None:
            return True     # a typed number goes to the on-screen numeric input (fix65)
        return key in self.TOOL_KEYS

    # --- SolidWorks' on-screen numeric input (fix65), for tools that give numeric_spec() ---------
    def numeric_spec(self):
        """None, or (labels, place) for the step being drawn: place(values) gives the sketch point
        the typed values stand for (a value left empty: None, the pointer's)."""
        return None

    def _numeric_spec_now(self):
        if getattr(self, "numeric", None) is not None or self.decision is None:
            return None
        if not param_bool(GENERAL_GROUP, "OnScreenNumericInput", False):
            return None
        try:
            return self.numeric_spec()
        except Exception:
            return None

    def _discard_numeric_input(self):
        # In particular, a radius entered before Undo must not become a
        # driving dimension on the next arc.
        self.typed = {}
        if getattr(self, "numeric", None) is not None:
            self._close_values_box(focus=False)

    def _bind_numeric(self, box, accept):
        """Ignore delivery from an old editor, tool, step or document."""
        from ..paramedit import document_ready
        step = self.state
        count = self.sketch.GeometryCount

        def commit(value):
            if self.numeric is not box:
                return
            if (active() is not self or self.state != step or not document_ready(self.sketch)
                    or self.sketch.GeometryCount != count):
                self._close_values_box(focus=False)
                return
            accept(value)

        def cancel():
            if self.numeric is box:
                self._close_values_box(focus=active() is self)

        self.numeric = box
        box.accepted.connect(commit)
        box.cancelled.connect(cancel)

    def _open_values_box(self, first):
        spec = self._numeric_spec_now()
        if spec is None:
            return False
        labels, place, keys = (tuple(spec) + (None,))[:3]
        box = ValuesBox(self.viewport, labels, first)
        self._bind_numeric(box, lambda values: self._typed_values(place, values, keys))
        pos = self.viewport.mapFromGlobal(QtGui.QCursor.pos())
        box.move(pos.x() + 18, pos.y() + 18)
        box.show()
        return True

    def _close_values_box(self, *, focus=True):
        box, self.numeric = getattr(self, "numeric", None), None
        if box is not None:
            try:
                box.close()
            except RuntimeError as _fw_err:
                _fw_log("fwsketch/toolbase.py:537", _fw_err)
        if not focus:
            return
        try:
            self.quarter.setFocus()
        except (RuntimeError, AttributeError) as _fw_err:
            _fw_log("fwsketch/toolbase.py:541", _fw_err)

    def after_typed_move(self, values):
        """After the preview follows a typed point: a tool fixes what a point cannot say (the
        sweep of an arc typed past 180 degrees)."""

    def typed_dimensions(self, geos, typed):
        """[Sketcher constraints] for the values typed for the entity just written (geos: its
        geometry ids); SolidWorks keeps a typed value as a dimension."""
        return []

    def _typed_values(self, place, values, keys=None):
        self._close_values_box()
        try:
            pos = place(values)
        except Exception:
            pos = None
        if pos is None:
            return
        if self.state == self.FIRST or not hasattr(self, "typed"):
            self.typed = {}
        for k, v in zip(keys or (), values):
            if v is not None:
                self.typed[k] = v
        self._entities_gone()
        S.FORCED[0] += 1
        try:
            self.suggestions = list(self.on_move(pos, self.pixel) or [])
            self.after_typed_move(values)
            d = self.decision
            if d is not None:
                d.position = pos
                self.on_click(d)
        finally:
            S.FORCED[0] -= 1
        self._move()

    def _add_typed_dimensions(self, geos):
        typed, self.typed = getattr(self, "typed", None) or {}, {}
        if not typed or not geos or not param_bool(GENERAL_GROUP, "NumericInputAddsDimension", True):
            return
        for c in self.typed_dimensions(list(geos), typed) or []:
            try:
                self.sketch.addConstraint(c)
            except Exception as error:
                App.Console.PrintLog("FreeCAD: typed dimension: %s\n" % error)

    def _text_has_focus(self):
        w = QtWidgets.QApplication.focusWidget()
        return isinstance(w, (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit,
                              QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox))

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide on Windows can hand a filter a stale wrapper (a QWidgetItem) instead
        # an exception out of a Qt override takes FreeCAD down: keep them in here
        try:
            if (obj is self.viewport or obj is self.quarter) and isinstance(event, QtGui.QMouseEvent):
                token = S.mouse_modifiers.set(event.modifiers())
                try:
                    return self._filter(obj, event)
                finally:
                    S.mouse_modifiers.reset(token)
            return self._filter(obj, event)
        except ReferenceError:
            # the sketch (or its document) is gone under the running tool: end it quietly
            # (tester E12-17: the Circle tool's moves kept failing on a deleted sketch)
            try:
                self.end()
            except Exception as _fw_err:
                _fw_log("fwsketch/toolbase.py:604", _fw_err)
            return False
        except Exception:
            import traceback
            App.Console.PrintError("FreeCAD sketch tool: %s" % traceback.format_exc())
            return False

    def _filter(self, obj, event):
        t = event.type()
        if obj is not self.viewport and obj is not self.quarter:
            # the application filter: keys for the tool reach it from anywhere in the window while
            # the pointer is over the view, ahead of FreeCAD's shortcuts on the same letters
            # (patch 05 ShortcutListener); everything else is not ours
            if t in (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease) and isinstance(event, QtGui.QKeyEvent) \
                    and event.key() in (QtCore.Qt.Key_Control, QtCore.Qt.Key_Shift) and not event.isAutoRepeat():
                # Ctrl or Shift with the focus outside the view (the PC, 11-08 step 4): the hover
                # is replayed at once, so the glyphs and the snap show the key as SolidWorks does
                QtCore.QTimer.singleShot(0, self._move)
                return False
            if t in (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress) and isinstance(event, QtGui.QKeyEvent) \
                    and not self._text_has_focus():
                try:
                    over = self.viewport.underMouse()
                except RuntimeError:
                    return False
                if over and self.claims_key(self._lkey(event)):
                    if t == QtCore.QEvent.ShortcutOverride:
                        event.accept()
                        return True
                    return self._key(self._lkey(event))
            return False
        if t == QtCore.QEvent.ShortcutOverride and self.claims_key(self._lkey(event)):
            event.accept()
            return True
        if t == QtCore.QEvent.KeyPress:
            if event.key() in (QtCore.Qt.Key_Control, QtCore.Qt.Key_Shift):
                self._move()  # replay the hover with the new modifier
                return False
            return self._key(self._lkey(event))
        if t == QtCore.QEvent.KeyRelease and event.key() in (QtCore.Qt.Key_Control, QtCore.Qt.Key_Shift):
            self._move()
            return False
        if t == QtCore.QEvent.MouseMove:
            if self._other_down or other_buttons(event):
                return False  # panning or turning the view: FreeCAD's navigation handles it
            if self._press is not None and not self._dragged:
                start = self._press[0]
                now = self._global(event)
                if (now - start).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
                    self._dragged = True
            self._move()
            return True
        if t in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick):
            if t == QtCore.QEvent.MouseButtonDblClick and event.button() == QtCore.Qt.LeftButton \
                    and self.on_double_click():
                self._press = None
                return True
            if event.button() == QtCore.Qt.LeftButton:
                self._left_press(event)
                return True
            if event.button() == QtCore.Qt.RightButton:
                return True
            self._other_down = True   # middle button (or another): the view's own navigation
            return False
        if t == QtCore.QEvent.MouseButtonRelease:
            if event.button() == QtCore.Qt.LeftButton:
                self._release_at = self._global(event)
                try:
                    self._left_release()
                finally:
                    self._release_at = None
                return True
            if event.button() == QtCore.Qt.RightButton:
                self._context_click()
                return True
            self._other_down = False
            return False
        return False

    def on_double_click(self):
        """A double-click's second press; True when the tool used it (Line: SolidWorks' End Chain)."""
        return False

    @staticmethod
    def _global(event):
        try:
            return event.globalPosition().toPoint()
        except AttributeError:
            return event.globalPos()

    def _key(self, key):
        typed = _digit(key)
        if typed is not None and self._numeric_spec_now() is not None:
            return self._open_values_box(typed)
        if key == QtCore.Qt.Key_Escape:
            self.typed = {}
            if escape_ends_tool():
                self.end()
            else:
                self._right_click()
            return True
        return bool(self.on_key(key))

    def _entities_gone(self):
        """Delete (the key, the menu) took entities away while the tool is up: the chain's last
        entity and the picks the tool remembers may be gone or renumbered (monkey 11-19: the next
        line got a malformed Coincident). As after an Undo, the tool starts again from its first point."""
        seen = getattr(self, "_count_after", None)
        try:
            gone = seen is not None and self.sketch.GeometryCount < seen
        except Exception:
            gone = False
        if gone:
            self.after_undo()

    def _left_press(self, event):
        self._entities_gone()
        at = self._global(event)
        # Qt can transfer focus before delivering this press, or leave
        # the panel focused. Let the owning page handle either route once.
        if _active is self:
            from .. import sketchtoolpm
            page = sketchtoolpm.current()
            take = getattr(page, "_take_view_press", None)
            if (take is not None and getattr(page, "_tool", None) is self
                    and page.sketch is self.sketch and page.isVisible() and take(self, at)):
                self._press = None
                self._dragged = False
                return
        first = self.starts_click_drag() and click_drag_drawing()
        self._press = (at, first)
        self._dragged = False
        self._move(self._press[0])
        if self.decision is not None:
            self.on_click(self.decision)
            if _active is self:
                self._move()

    def _left_release(self):
        press, self._press = self._press, None
        if press is None or _active is not self:
            return
        end = getattr(self, "_release_at", None)
        # Qt may coalesce the last move or send no move before release.
        if press[1] and end is not None:
            self._dragged |= (end - press[0]).manhattanLength() >= QtWidgets.QApplication.startDragDistance()
        if press[1] and self._dragged and not self.starts_click_drag():
            # dragged from the first point: the release places the next one, as a click would
            self._move(end)
            if self.decision is not None:
                self.on_click(self.decision)
                if _active is self:
                    self.after_click_drag()
                    if _active is self:
                        self._move()
        self._dragged = False

    def _context_click(self):
        """A real right-click (not Escape): SolidWorks' right-click menu, owned by swstyle.rcmenus
        (tool_menu(tool) returns True when it showed one); otherwise the old _right_click."""
        try:
            from swstyle import rcmenus
            if rcmenus.tool_menu(self):
                self._press = None
                return
        except ImportError:
            pass
        except Exception as e:
            App.Console.PrintError("FreeCAD right-click menu: %s\n" % e)
        self._right_click()

    def _right_click(self):
        self._press = None
        if self.is_first_state():
            self.end()
        else:
            self.cancel_current()
            if _active is self:
                self._move()

    # --- moves -------------------------------------------------------------------------------------
    def _move(self, at=None):
        try:
            self._move_now(at)
        except ReferenceError:
            try:
                self.end()      # the sketch is gone (deleted, its document closed)
            except Exception as _fw_err:
                _fw_log("fwsketch/toolbase.py:759", _fw_err)

    def _still_editing(self):
        """The tool's sketch is still the one in edit (it can be deleted, or the edit closed, under
        a running tool: tester E12-17)."""
        try:
            vp = self.gdoc.getInEdit()
            obj = getattr(vp, "Object", None) if vp is not None else None
            return obj is not None and obj.Name == self.sketch.Name and obj.Document.Name == self.sketch.Document.Name
        except Exception:
            return False

    def _move_now(self, at=None):
        if _active is not self or self.scene is None:
            return
        if not self._still_editing():
            self.end()
            return
        if at is None:
            x, y = self.view.getCursorPos()
        else:
            # Clicks are queued. Read the recorded position, even if the
            # system pointer has already moved on to the next corner.
            x, y = self.event_pixel(at)
        p, px = self.plane_point(x, y), self.pixel_size(x, y)
        self.seen = self.gauge(x, y)
        if p is None:
            if at is not None:
                self.decision = None
            return
        self.pixel = px
        self.suggestions = list(self.on_move(p, px) or [])
        self.show_hints()
        d = self.decision
        if d is None:
            return
        self.log.append((d.winner, d.position, [s.key() for s in self.suggestions], self.snapper.last_guides.crossing))
        self._draw_common(d)

    def snap(self, p, px, allow_point=True, allow_edge=True, allow_angle=True, allow_grid=True):
        """Snap the pointer and remember the decision."""
        self.decision = self.snapper.snap(p, px, allow_point, allow_edge, allow_angle, allow_grid, gauge=self.seen)
        return self.decision

    def seek(self, position, direction, target=R.VERTEX):
        return R.seek(self.snapper, position, direction, target)

    def _draw_common(self, d):
        sc = self.scene
        cand, rel, snaps = self.snapper.guide_lines(d)
        sc.lines("candidates", cand)
        sc.lines("relations", rel)
        sc.lines("snaps", snaps)
        hints, act = self.snapper.markers(d)
        wake = self._midpoint_wake(d)
        at_middle = wake is not None
        if wake is None:
            wake = self._previous_line_lit(d)
        if at_middle:
            # midsnap r1: SolidWorks' look replaces the orange outline and the orange dot on that midpoint
            act = [p for p in act if length(sub(p, wake[2])) > 1e-6 * (1.0 + length(wake[2]))]
        if "middles" in getattr(sc, "markers", ()) and previous_line_lit_on():
            # the middle of the line under the pointer has the yellow square of a lit line (shots 33 to 36), like
            # the yellow diamonds on the quadrants of a circle
            sc.points("middle_edges", hints)
            sc.points("middles", hints)
            hints = []
        sc.points("hints", hints)
        sc.points("quadrants", getattr(self.snapper, "quadrant_marks", []))
        sc.points("active", act)
        sc.lines("hover", self._hovered_curves(d) if not at_middle else [])
        self._draw_wake(wake)
        glyphs = glyphs_for(self.suggestions) if not S.inference_suppressed() else []
        for g in getattr(self, "preview_glyphs", ()):     # what the segment itself is (a tangent arc's Tangent)
            if g not in glyphs:
                glyphs.insert(0, g)
        glyphs += [g for g in getattr(self, "preview_glyphs_after", ()) if g not in glyphs]
        white = list(getattr(self, "preview_alignments", ()))
        first = [g for g in getattr(self, "center_alignments", ()) if g not in glyphs]
        white += [g for g in first if g not in white]
        h, v = self.snapper.last_alignments_at(d.position)
        ah, av = self.snapper.axis_alignment_at(d, self.suggestions) if not S.inference_suppressed() else (False, False)
        h = h or (ah and HORIZONTAL not in glyphs)
        v = v or (av and VERTICAL not in glyphs)
        if h and HORIZONTAL not in white:
            white.append(HORIZONTAL)
        if v and VERTICAL not in white:
            white.append(VERTICAL)
        try:
            _ensure_cursor(self.viewport, self.cursor.cursor())
            if getattr(self, "tail", None) is not None:
                self.tail.lead = tuple(first)
                self.tail.show(glyphs, white)
        except RuntimeError as _fw_err:
            _fw_log("fwsketch/toolbase.py:822", _fw_err)

    def center_level(self, d, center):
        """The white Horizontal or Vertical symbol while the pointer is level with, or straight above or below, the
        center of the circle or polygon being drawn. It places the point and adds no relation: SolidWorks 2024
        (T1 read 5 and snap read 02 G18: a white Vertical, then the yellow Tangent; G21: Horizontal at a
        polygon's corner). Switch: Mod/Sketcher/Snap FwCenterLevelSymbol."""
        try:
            if d is None or center is None or d.winner in (S.FREE, S.SUPPRESSED, S.DISABLED) \
                    or not param_bool("User parameter:BaseApp/Preferences/Mod/Sketcher/Snap", "FwCenterLevelSymbol", True):
                return ()
            dx, dy = sub(d.position, center)
            n = length((dx, dy))
            tiny = 1e-7 * (1.0 + n)
            if n <= tiny:
                return ()
            return (HORIZONTAL,) if abs(dy) <= tiny else (VERTICAL,) if abs(dx) <= tiny else ()
        except Exception as _fw_err:
            _fw_log("fwsketch/toolbase.py:center_level", _fw_err)
            return ()

    ON_CURVE = (S.SKETCH_CURVE, S.MIDPOINT, S.QUADRANT, S.TANGENT_POINT, S.NORMAL_POINT, S.INTERSECTION)

    def _midpoint_wake(self, d):
        """midsnap r1: (start, end, middle) of the sketch line the pointer snaps to at its midpoint, drawn the way
        SolidWorks shows it (shots 33, 35). None otherwise, or with Mod/Sketcher/Snap FwMidpointWakeSW off."""
        if d is None or d.winner != S.MIDPOINT or S.inference_suppressed() or not midpoint_wake_on():
            return None
        if param_bool("User parameter:BaseApp/Preferences/Mod/Sketcher/Snap", "FwMidpointHoverOrange", True) and \
                (previous_line_lit_on() or getattr(self, "state", None) == getattr(self, "FIRST", object())):
            # SolidWorks 2024 (T1 read 2, snap read 02 G12): hovering a line's middle turns the line orange with the
            # Midpoint tile, as every line under the pointer. The pale dotted line of shots 33 to 36 is the segment
            # drawn just before, with the pointer far from it: _previous_line_lit.
            return None
        geo = getattr(d, "geo", I.GEO_UNDEF)
        if geo in (None, I.GEO_UNDEF):
            return None
        try:
            import Part
            g = self.snapper.geometry(geo)
            if not isinstance(g, Part.LineSegment):
                return None
            a, b = (g.StartPoint.x, g.StartPoint.y), (g.EndPoint.x, g.EndPoint.y)
            return a, b, ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        except Exception:
            return None

    def _previous_line_lit(self, d):
        """(start, end, middle) of the line segment drawn just before in the running chain: SolidWorks 2024 shows it
        pale and dotted, with blue squares on its ends and a yellow one on its middle, while the next segment is
        drawn (shots 33 to 36). None while the pointer snaps onto that line, which turns it orange."""
        if d is None or getattr(self, "previous_curve", -1) < 0 or getattr(self, "first_segment", True) \
                or getattr(self, "state", None) == getattr(self, "FIRST", object()) or not previous_line_lit_on():
            return None
        if d.winner in self.ON_CURVE and self.previous_curve in (d.geo, getattr(d, "geo2", I.GEO_UNDEF)):
            return None
        try:
            import Part
            g = self.snapper.geometry(self.previous_curve)
            if not isinstance(g, Part.LineSegment):
                return None
            a, b = (g.StartPoint.x, g.StartPoint.y), (g.EndPoint.x, g.EndPoint.y)
            return a, b, ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        except Exception as _fw_err:
            _fw_log("fwsketch/toolbase.py:_previous_line_lit", _fw_err)
            return None

    def _draw_wake(self, wake):
        sc = self.scene
        if sc is None or not hasattr(sc, "markers") or "wake_mid" not in sc.markers:
            return
        px = self.snapper.pixel_size
        shown = None if wake is None else (wake, px, previous_line_lit_on())
        if shown == sc.lit:
            return                  # it stays the same from one pointer move to the next
        sc.lit = shown
        a, b, m = wake if wake is not None else (None, None, None)
        sc.lines("wake_base", [] if wake is None else [[a, b]])
        sc.lines("wake_dots", [] if wake is None else [[a, b]])
        sc.points("wake_edges", [] if wake is None else [a, b, m])
        sc.points("wake_ends", [] if wake is None else [a, b])
        sc.points("wake_mid", [] if wake is None else [m])
        if "wake_ticks" in getattr(sc, "sets", ()):
            from .scene import middle_ticks
            sc.lines("wake_ticks", middle_ticks(m, px) if shown is not None and shown[2] and px > 0.0 else [])

    def _hovered_curves(self, d):
        """The entity (or both, at a crossing) the pointer snaps onto, outlined in the preselection
        colour, as SolidWorks lights up the edge under the pointer while sketching (tester EX502)."""
        if d is None or d.winner not in self.ON_CURVE or S.inference_suppressed():
            return []
        out = []
        for geo in (d.geo, getattr(d, "geo2", I.GEO_UNDEF) if d.winner == S.INTERSECTION else I.GEO_UNDEF):
            if geo in (None, I.GEO_UNDEF):
                continue
            try:
                g = self.snapper.geometry(geo)
                if g is None:
                    continue
                from .dragwatch import outline
                pts = outline(g)
                if not pts and hasattr(g, "discretize"):
                    pts = [(q.x, q.y) for q in g.discretize(48)]
                if pts:
                    out.append(pts)
            except Exception:
                continue
        return out

    def readout(self, position, text):
        if self.scene is not None:
            self.scene.label(position, "  " + text if text and show_cursor_coords() else "")

    def preview(self, polylines, construction=(), points=()):
        if self.scene is not None:
            polylines, construction, points = list(polylines), list(construction), list(points)
            mirrored = _dynamic_mirror_preview(self.sketch, polylines, construction, points)
            if mirrored is not None:
                polylines, construction, points = mirrored
            self.scene.lines("preview", polylines)
            self.scene.lines("construction", construction)
            self.scene.points("points", points)

    # --- writing ---------------------------------------------------------------------------------------
    def transaction(self, name, body):
        """Run body() inside one undo step of the document; recompute after."""
        doc = self.sketch.Document
        doc.openTransaction(name)
        before = len(self.created)
        R.still_solved(self.sketch)   # forget an older note
        references = len(self.sketch.ExternalGeo)
        self._relating = True
        try:
            result = body()
            # not after each point's relations: with an edge left over from a deleted line still referenced, the
            # first point's relations dropped that reference and gave its number to another edge, so the line's
            # other end jumped to the wrong edge
            prune_unused_references(self.sketch, references)
            if getattr(self, "typed", None):
                self._add_typed_dimensions(self.created[before:])      # in the same undo step
            doc.commitTransaction()
            if len(self.created) > before:
                from ..paramedit import Placement
                self.placements.append(Placement(self.sketch, self.created[before:]))
        except Exception:
            doc.abortTransaction()
            raise
        finally:
            self._relating = False
        if App.ParamGet(SKETCHER_GROUP).GetBool("AutoRecompute", False):
            doc.recompute()
        else:
            # Automatic Solve off (Sketcher's AutoRecompute, FreeCAD's default): the sketch is
            # solved and the part waits for Rebuild or the sketch's exit, as in stock FreeCAD's
            # tools. A document recompute per tool action cost 0.5 s in a 960-relation sketch
            # (review 1119 perf3). Not twice when the body's last step solved it already
            if not R.still_solved(self.sketch):
                self.sketch.solve()
        self.snapper.sketch_changed()
        try:
            self._count_after = self.sketch.GeometryCount
        except Exception:
            self._count_after = None
        # A second click in a chain can arrive before the 150 ms poll.
        # Restore the user's snaps once this tool has committed geometry.
        # Keep the timer for cancellation and geometry created elsewhere.
        try:
            from ..quicksnaps import ONE_SHOT
            if (ONE_SHOT.key and ONE_SHOT.sketch is self.sketch
                    and self._count_after is not None and self._count_after > ONE_SHOT.count):
                ONE_SHOT.finish()
        except Exception as error:
            _fw_log("toolbase.py:finish quick snap", error)
        return result

    def add_geometry(self, geometry, construction=None):
        if construction is None:
            construction = self.construction
        geo = self.sketch.addGeometry(geometry, construction)
        self.created.append(geo)
        return geo

    def add_constraint(self, constraint):
        return self.sketch.addConstraint(constraint)

    def add_relations(self, suggestions, geo, pos):
        """The automatic relations of suggestions on point pos of geo (createAutoConstraints)."""
        if not automatic_relations():
            return 0
        pending = []
        e0 = len(self.sketch.ExternalGeo)
        R.generate(pending, R.resolve_model(self.snapper, list(suggestions)), geo, pos, self.snapper.geometry)
        n0 = len(self.sketch.Constraints)
        added = R.add_without_redundancy(self.sketch, pending, avoid_redundant=True)
        try:
            # On edge at a circular arc's middle: SolidWorks' Midpoint, held by a hidden helper (review 1119)
            from . import helpers
            helpers.lock_new_arc_midpoints(self.sketch, suggestions, geo, pos, n0)
        except Exception as _fw_err:
            _fw_log("fwsketch/toolbase.py: arc midpoint", _fw_err)
        if not getattr(self, "_relating", False):
            prune_unused_references(self.sketch, e0)        # else transaction() does it after the last relation
        return added

    def select_new(self, geos):
        """Keep the new geometry picked (SelectNewRectangle, package 29; stock default off)."""
        if not param_bool(GENERAL_GROUP, "SelectNewRectangle", False):
            return
        try:
            Gui.Selection.clearSelection()
            for geo in geos:
                Gui.Selection.addSelection(self.sketch.Document.Name, self.sketch.Name, "Edge%d" % (geo + 1))
        except Exception as _fw_err:
            _fw_log("fwsketch/toolbase.py:910", _fw_err)


def edited_sketch():
    """(gdoc, sketch) of the sketch being edited, or raises."""
    gdoc = Gui.ActiveDocument
    vp = gdoc.getInEdit() if gdoc else None
    if getattr(vp, "Object", None) is None or not vp.Object.isDerivedFrom("Sketcher::SketchObject"):
        raise RuntimeError("open a sketch first")
    return gdoc, vp.Object


def _dynamic_mirror_preview(sketch, polylines, construction, points):
    """SolidWorks' Dynamic Mirror Entities shows the mirrored copy live while you sketch: with it
    on for this sketch, the preview also gets its mirror image about the picked line, and so do the
    entities the tool has already made but Dynamic Mirror has not copied yet (it copies them when
    the tool is done with them). None when Dynamic Mirror is off."""
    try:
        from .. import dimcommands as DC
        dm = DC._dynamic_mirror
        if dm is None or not dm.active() or dm.sketch is not sketch:
            return None
        a, b = DC._axis_ends(sketch, dm.axis)
        a, b = App.Vector(a.x, a.y, 0), App.Vector(b.x, b.y, 0)
        if (b - a).Length < 1e-9:
            return None
    except Exception:
        return None

    def m(p):
        q = DC._mirror(App.Vector(p[0], p[1], 0), a, b)
        return (q.x, q.y)
    from .dragwatch import outline
    made, made_c = [], []
    try:
        for g in range(dm.count, len(sketch.Geometry)):
            if g == dm.axis:
                continue
            pts = outline(sketch.Geometry[g])
            if pts:
                (made_c if sketch.getConstruction(g) else made).append(pts)
    except Exception as _fw_err:
        _fw_log("fwsketch/toolbase.py:952", _fw_err)
    lines = polylines + [[m(p) for p in poly] for poly in polylines + made]
    cons = construction + [[m(p) for p in poly] for poly in list(construction) + made_c]
    return lines, cons, points + [m(p) for p in points]
