# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' PropertyManagers for the rest of FreeWorks' own sketch tools (fwsketch, stock
FreeCAD): Insert Line (Line, Centerline, Midpoint Line), Circle (Circle, Perimeter Circle),
Slot (the four slots), Point, Ellipse (Ellipse, Partial Ellipse), Trim Entities and Extend
Entities. The Beginners 1 follow-along (bc01) found Line and Trim opening with nothing in the
left pane: the fwsketch tools had no page while FreeCAD's own tools had one.

Each page rides along with the running tool (nativepms._ToolOptionsPage) and writes its
settings straight to it (tool.construction and the tools' own parameters): the tools add their
relations and dimensions themselves, so the pages never post-process the geometry. The
Parameters groups show the entity being placed, read from the tool as the pointer moves."""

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

from . import nativepms as N
from . import sketchtoolpm
from .widgets import alive

LINE = "FreeWorks_Line"
CENTERLINE = "FreeWorks_Centerline"
MIDPOINT = "FreeWorks_MidpointLine"
GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"    # the slot tool's own options

FW_CIRCLES = (("Circle", "FreeWorks_Circle", "SKETCH_CIRCLE", "Sketcher_CreateCircle"),
              ("Perimeter Circle", "FreeWorks_PerimeterCircle", "SKETCH_CTRPT_CIRCLE", "Sketcher_Create3PointCircle"))
FW_SLOTS = (("Straight Slot", "FreeWorks_StraightSlot", "SKETCH_STRAIGHT_SLOT", "Sketcher_CreateSlot"),
            ("Centerpoint Straight Slot", "FreeWorks_CenterpointStraightSlot", "SKETCH_CTRPT_STRAIGHT_SLOT",
             "Sketcher_CreateSlot"),
            ("3 Point Arc Slot", "FreeWorks_ThreePointArcSlot", "SKETCH_3PT_ARC_SLOT", "Sketcher_CreateArcSlot"),
            ("Centerpoint Arc Slot", "FreeWorks_CenterpointArcSlot", "SKETCH_CTRPT_ARC_SLOT", "Sketcher_CreateArcSlot"))
FW_ELLIPSES = (("Ellipse", "FreeWorks_Ellipse", "SKETCH_ELLIPSE", "Sketcher_CreateEllipseByCenter"),
               ("Partial Ellipse", "FreeWorks_PartialEllipse", "SKETCH_PARTIAL_ELLIPSE", "Sketcher_CreateElliptical_Arc"))


def _tool():
    return N._fw_tool()


def _icon_for(entries):
    try:
        from . import icons
        family = icons.family
    except Exception:
        family = lambda name: QtGui.QIcon()

    def icon(name):
        entry = next(t for t in entries if t[0] == name)
        i = family(entry[2])
        return i if not i.isNull() else Gui.getIcon(entry[3])
    return icon


def _mm(v):
    return "%.2f" % (0.0 if v is None else v)      # SolidWorks 2025: zero until placed, a bare number (look audit: Polygon PM "29.51228486", "59.70166976°")


def _deg(v):
    return "%.2f°" % (0.0 if v is None else v)


class _CircleParameter(QtWidgets.QLineEdit):
    """One Return commits the input. Do not also accept the entire tool page."""

    def keyPressEvent(self, event):
        commit = (event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter)
                  and not (event.modifiers() & (QtCore.Qt.ShiftModifier | QtCore.Qt.ControlModifier |
                                                QtCore.Qt.AltModifier))
                  and self.isModified())
        super().keyPressEvent(event)  # keep validation and editingFinished
        if commit:
            event.accept()
            # New relation rows can push the just-entered size below the
            # scroll area. Reveal it once after layout, without moving focus.
            from . import teardown
            if teardown.alive(self) and not self.isModified() and hasattr(self, "_page_ref"):
                self._reveal_ticket = object()
                ticket = self._reveal_ticket
                # The new Line Properties page is created on a queued turn.
                def after_commit():
                    if ticket is self._reveal_ticket:
                        teardown.later(60, lambda: self._reveal_size(ticket), self)
                teardown.later(0, after_commit, self)

    def track_size(self, page):
        import weakref
        self._page_ref = weakref.ref(page)

    def _reveal_size(self, ticket, prior=None, remaining=4):
        if ticket is not self._reveal_ticket:
            return
        page = self._page_ref()
        if not alive(page) or not page.isVisible() or self.isModified():
            return
        from . import teardown
        tool = _tool()
        if (tool is None or page._own_tool() is not tool or not teardown.alive(page.sketch)
                or page.sketch.Document is not App.ActiveDocument):
            return
        line = getattr(page, "pending_length", None) is self
        if line and not page._properties_mode():
            return
        field = page.current.fields.get("length") if line else self
        if not alive(field) or not field.isVisible():
            return
        # A slow event loop can deliver a timer while the new rows still
        # have their previous positions. Wait for two agreeing samples
        # across event turns, then scroll at most once for this entry.
        for scroll in page.findChildren(QtWidgets.QScrollArea):
            if scroll.widget() is not page.body:
                continue
            position = field.mapTo(scroll.viewport(), QtCore.QPoint())
            layout = (position.y(), field.height(), scroll.verticalScrollBar().maximum(),
                      scroll.viewport().height())
            if layout != prior and remaining:
                teardown.later(16, lambda: self._reveal_size(ticket, layout, remaining - 1), self)
            elif field.visibleRegion().boundingRect().height() < field.height():
                scroll.ensureWidgetVisible(field, 0, 8)
            break


class _TypedPage(N._FwToolPage, N._ToolOptionsPage):
    """A page with SolidWorks' row of type buttons (each starts another FreeWorks tool), For
    construction wired to the tool, and read-only Parameters filled in as the pointer moves."""

    ENTRIES = ()
    KIND = ""
    MESSAGE = ""
    PARAMS = ()         # (key, label, "mm" | "deg")
    TYPE_OPTIONS = False    # SolidWorks keeps the type's own options under the type buttons
    EDIT_KIND = ""          # paramedit kind: the boxes edit the last entity placed
    CURRENT = ()            # geometry types whose last placed entity gets Existing/Add Relations
    BIG_TYPES = False       # SolidWorks' large type buttons (Circle Type)
    TYPE_GROUP = ""         # the type group's title when SolidWorks names it otherwise ("Slot Types")
    TYPE_ROWS = None        # buttons on each row of the type grid (Slot Types: 2 then 2)

    def build(self):
        self._own_tool()
        if self.MESSAGE:        # pkg434: tools SW opens without a Message group leave MESSAGE empty
            self.message(self.MESSAGE)
        type_group = None
        if self.ENTRIES:
            g = self.group(self.TYPE_GROUP or "%s Type" % self.TITLE)
            g.setObjectName("SWGroup_%sType" % self.TITLE.replace(" ", ""))
            self.type_buttons = self.toggles(g, [t[0] for t in self.ENTRIES], _icon_for(self.ENTRIES),
                                             lambda k: k == self.KIND, rows=self.TYPE_ROWS, big=self.BIG_TYPES)
            for name, b in self.type_buttons.items():
                b.clicked.connect(lambda checked=False, n=name: self._switch(n))
            type_group = g
        g = self.group("Options")
        options = g
        self._options_group = g
        self.construction = QtWidgets.QCheckBox("For construction", g.body)
        self.construction.setObjectName("SW%sForConstruction" % self.TITLE.replace(" ", ""))
        tool = _tool()
        self.construction.setChecked(bool(getattr(tool, "construction", False)))
        self.construction.toggled.connect(self._to_tool)
        g.content.addWidget(self.construction)
        self.more_options(type_group if self.TYPE_OPTIONS and type_group is not None else g)
        self.fields = {}
        if self.PARAMS:
            g = self.group("Parameters")
            grid = QtWidgets.QGridLayout()
            grid.setColumnStretch(1, 1)
            g.content.addLayout(grid)
            self._length_labels = []
            for index, (key, label, _unit) in enumerate(self.PARAMS):
                title = QtWidgets.QLabel(label, g.body)
                if _unit == "mm":
                    self._length_labels.append((title, label))
                grid.addWidget(title, index, 0)
                field_type = _CircleParameter if self.EDIT_KIND == "circle" else QtWidgets.QLineEdit
                f = field_type(g.body)
                if self.EDIT_KIND == "circle" and key in ("radius", "diameter"):
                    f.track_size(self)
                title.setBuddy(f)
                f.setObjectName("SW%s%s" % (self.TITLE.replace(" ", ""), key))
                f.setReadOnly(True)     # shows the entity being placed; typed values come with the dimension
                grid.addWidget(f, index, 1)
                self.fields[key] = f
            if self.EDIT_KIND:
                from . import paramedit
                paramedit.wire(self, self.fields, self.EDIT_KIND)
        if self.CURRENT:
            # SolidWorks: the entity just placed shows its Existing Relations and Add Relations
            from . import currententity
            self.current = currententity.CurrentEntity(self, options, parameters=False)
        self.tick()

    def more_options(self, group):
        pass

    def _switch(self, name):
        for n, b in self.type_buttons.items():
            b.setChecked(n == name)
        if name == self.KIND:
            return
        command = next(t[1] for t in self.ENTRIES if t[0] == name)
        construction = self.construction.isChecked()
        try:
            Gui.runCommand(command, 0)
        except Exception:
            return
        tool = _tool()
        if tool is not None and construction:
            tool.construction = True

    def _to_tool(self, *args):
        tool = _tool()
        if tool is not None:
            tool.construction = self.construction.isChecked()

    def values(self, tool):
        return {}

    def tick(self):
        tool = _tool()
        cur = getattr(self, "current", None)
        if cur is not None and tool is not None and alive(self.construction):
            from . import currententity
            cur.follow(currententity.last_placed(self, self.CURRENT))
        if tool is None or not self.fields or not alive(self.construction):
            return
        from . import paramedit
        if not paramedit.refreshing(self):
            return
        try:
            values = self.values(tool)
        except Exception:
            return
        placed = self.EDIT_KIND and not any(v is not None for v in values.values())
        if placed and self.KIND == "Perimeter Circle" and tool.state != tool.FIRST:
            placed = False  # Invalid rim preview, not the last completed circle.
        if placed:
            # between placements SolidWorks shows the last entity placed
            values = paramedit.placed_values(self, self.EDIT_KIND) or values
        values = paramedit.display_values(self, values)
        # While setting the width, the slot path is already fixed.
        # Show the accepted length at its final precision immediately.
        fixed_path = self.EDIT_KIND == "slot" and self._sizing_slot("width")
        for key, _label, unit in self.PARAMS:
            v = values.get(key)
            fixed_center = self.EDIT_KIND == "circle" and key in ("cx", "cy") and self.KIND == "Circle"
            if v is not None and (fixed_center or (fixed_path and key != "width") or
                                  (placed and self.EDIT_KIND in ("circle", "slot", "ellipse", "point"))):
                # Match the committed size without adding jitter during preview.
                from .pmspin import trim
                text = trim("%.8f" % v, ".") + ("°" if unit == "deg" else "")
            else:
                text = _deg(v) if unit == "deg" else _mm(v)
            if self.fields[key].isModified():
                continue
            if self.EDIT_KIND == "circle":
                # A rejected size can lose focus on Tab. Do not show the
                # previous preview next to the user's uncorrected value.
                if key in ("radius", "diameter") and any(
                        self.fields[k].isModified() for k in ("radius", "diameter") if k in self.fields):
                    continue
            if self.EDIT_KIND == "slot" and text == "-0.00":
                text = "0.00"
            if self.fields[key].text() != text:
                self.fields[key].setText(text)


# --------------------------------------------------------------------------- Insert Line
class FwLinePage(N._FwToolPage, N.LinePage):
    """SolidWorks' Insert Line for FreeWorks' own Line, Centerline and Midpoint Line. The
    Orientation (As sketched, Horizontal, Vertical, Angle) goes to Mod/FreeWorks/SketchTools
    where the tool reads it live (fix19 holds the line to it while it is drawn and adds the
    relation itself), For construction goes to the tool, Midpoint line switches the tool."""

    def build(self):
        self._own_tool()
        N.LinePage.build(self)
        # A mouse click must change retention before the pending length is
        # committed. Keep the checkbox reachable from the keyboard.
        self.dimensions.setFocusPolicy(QtCore.Qt.TabFocus)
        self.construction.setFocusPolicy(QtCore.Qt.TabFocus)
        # Qt otherwise redirects the click to the nearest focusable parent,
        # causing editingFinished to run before the checkbox toggles.
        for scroll in self.findChildren(QtWidgets.QScrollArea):
            if scroll.widget() is getattr(self, "body", None):
                scroll.setFocusPolicy(QtCore.Qt.TabFocus)
        self._build_pending_length()
        for spin in (self.length, self.angle):
            spin.installEventFilter(self)
            spin.lineEdit().textChanged.connect(self._clear_size_note)
        for button in self.orientation.buttons():
            button.setFocusPolicy(QtCore.Qt.TabFocus)
        self.orientation.buttonClicked.connect(self._carry_length)
        tool = _tool()
        if self.native == CENTERLINE or (tool is not None and getattr(tool, "construction", False)):
            self.centerline = True
            self.construction.setChecked(True)
        self.midpoint.blockSignals(True)
        self.midpoint.setChecked(self.native == MIDPOINT)
        self.midpoint.setEnabled(True)
        self.midpoint.setToolTip("Sketches a line from its midpoint")
        self.midpoint.blockSignals(False)
        self.construction.toggled.connect(self._to_tool)
        self._to_tool()

    def _build_pending_length(self):
        # Fixed orientations already have a persistent Length setting. A
        # free segment only has a direction after the first point.
        self.pending_row = QtWidgets.QWidget(self.orient_group.body)
        row = QtWidgets.QHBoxLayout(self.pending_row)
        row.setContentsMargins(0, 0, 0, 0)
        self._length_caption = QtWidgets.QLabel("Length", self.pending_row)
        row.addWidget(self._length_caption)
        # As in Circle, Return commits this value only. Letting it reach
        # the page also presses OK and immediately hides Line Properties.
        self.pending_length = _CircleParameter(self.pending_row)
        self.pending_length.track_size(self)
        self.pending_length.setObjectName("SWLinePendingLength")
        self.pending_length.setProperty("swParamField", True)
        # The caption tracks the units in force when typing began. It
        # must remain a text label even if the line tool opens in mm.
        self._length_caption.setProperty("fw_unit_caption", True)
        self._length_caption.setBuddy(self.pending_length)
        from . import unitbox
        unitbox.bind_sketch_unit(self.pending_length, self.sketch)
        self.pending_length.setPlaceholderText("Type a length")
        self.pending_length.setToolTip("Point along the line, then type its length and press Enter.")
        row.addWidget(self.pending_length, 1)
        self.orient_group.content.addWidget(self.pending_row)
        self.pending_row.hide()
        def bind_length(text):
            tool = self._pending_segment()
            if tool is not None and getattr(self, "_length_retry", None) is None:
                self._length_retry = tool.pending_length_target()
        self.pending_length.textEdited.connect(bind_length)
        self.pending_length.editingFinished.connect(self._finish_length)

    def _finish_length(self):
        if not self._view_click():
            self._take_pending_length()

    def show_line(self, geo, *, geometry=None):
        N.LinePage.show_line(self, geo, geometry=geometry)
        for spin in self.current.fields.values():
            if getattr(spin, "_fw_chain_input", False):
                continue
            spin._fw_chain_input = True
            # Put this filter ahead of the arithmetic watcher, which can
            # be attached after the page is shown and commit on FocusOut.
            spin.lineEdit().textEdited.connect(lambda text, box=spin: box.installEventFilter(self))
            spin.lineEdit().textChanged.connect(self._clear_size_note)

    def _clear_size_note(self, text):
        warning = getattr(self, "_size_note", None)
        if warning and self.note.text() == warning:
            self.show_note("")
        self._size_note = None

    def eventFilter(self, obj, event):
        # With a click-focus view, Qt restores the previous spin value
        # before the press reaches the tool. Keep a rejected entry for
        # correction so a click cannot draw with the old settings.
        if not isinstance(event, QtCore.QEvent):
            return False
        try:
            if (isinstance(event, QtGui.QFocusEvent) and event.type() == QtCore.QEvent.FocusOut
                    and event.reason() == QtCore.Qt.MouseFocusReason
                    and isinstance(obj, QtWidgets.QAbstractSpinBox) and self._view_click()):
                edit = obj.lineEdit()
                if edit.isModified() and getattr(obj, "_fw_chain_input", False):
                    return True  # commit the existing segment in _take_view_press
                if edit.isModified() and obj.validate(edit.text(), edit.cursorPosition())[0] != QtGui.QValidator.Acceptable:
                    return True
            return super().eventFilter(obj, event)
        except Exception as error:
            _fw_log("fwtoolpms.py:line-focus", error)
            return False

    def _take_view_press(self, tool, at):
        if self._properties_mode():
            # This press belongs to an edit of the last segment. Do not
            # also add another one or retarget the text to the next line.
            for key, spin in self.current.fields.items():
                if not (spin.isVisible() and spin.isEnabled() and spin.lineEdit().isModified()):
                    continue
                spin.setFocus()
                zero = key == "length" and spin.valueFromText(spin.lineEdit().text()) <= 1e-9
                if zero or not self._take_active_spin(spin):
                    self._size_note = ("Enter an angle from -360 to 360 degrees." if key == "angle" else
                                       "Enter a positive length." if key == "length" else "Enter a valid length.")
                    self.show_note(self._size_note, warning=True)
                    spin.selectAll()
                elif tool is _tool():
                    tool.quarter.setFocus()
                return True
            return False
        if self.chosen() != "As sketched":
            for spin in (self.length, self.angle):
                if not self._take_active_spin(spin):
                    self._size_note = ("Enter a length from 0 to 1000000 mm." if spin is self.length else
                                       "Enter an angle from -360 to 360 degrees.")
                    self.show_note(self._size_note, warning=True)
                    spin.setFocus()
                    spin.selectAll()
                    return True
            return False
        edit = self.pending_length
        if not (edit.isVisible() and edit.isModified() and self._pending_segment() is tool):
            return False
        # The direction comes from this endpoint, even when Qt coalesced
        # the final move. The typed length places the segment itself.
        tool._move(at)
        if self._take_pending_length() is False:
            edit.setFocus()
            edit.selectAll()
        return True

    def _carry_length(self, button):
        # A switch to a fixed orientation should not place the old diagonal.
        edit = self.pending_length
        if self.chosen() == "As sketched" or not edit.isModified() or self.pending_row.isHidden():
            return
        tool = self._own_tool()
        if (tool is None or tool is not _tool() or tool.state != tool.SECOND
                or tool.pending_length_target() is None):
            return
        retry = getattr(self, "_length_retry", None)
        if retry is not None and retry != tool.pending_length_target():
            edit.setText("")
            return
        from . import unitbox
        value = unitbox.sketch_length(edit, tool.sketch)
        if value is None or not math.isfinite(value) or not 1e-8 <= value <= self.length.maximum():
            self.orientation.button(0).setChecked(True)
            self._remember()
            self.show_note("Enter a positive length within the Parameters range.", warning=True)
            edit.setFocus()
            edit.selectAll()
            return
        edit.setModified(False)
        self.length.setValue(value)
        self.show_note("")
        self.tick()

    def _pending_segment(self):
        tool = self._own_tool()
        if (tool is None or tool is not _tool() or tool.sketch is not self.sketch
                or self._properties_mode() or self.chosen() != "As sketched"
                or self.infinite.isChecked() or tool.state != tool.SECOND
                or not hasattr(tool, "pending_length_target") or tool.pending_length_target() is None):
            return None
        return tool

    def _take_pending_length(self):
        from . import unitbox
        edit = self.pending_length
        if not edit.isModified():
            return
        edit.setModified(False)
        tool = self._pending_segment()
        if tool is None:
            return
        from . import paramedit
        if not paramedit.document_ready(tool.sketch):
            self._length_retry = None
            edit.setText("")
            self.show_note("Return to the sketch and finish any other edit before entering a length.", warning=True)
            return False
        # Bind the first keystroke as well as retries to this one segment.
        target = tool.pending_length_target()
        retry = getattr(self, "_length_retry", None)
        self._length_retry = None
        if retry is not None and retry != target:
            edit.setText("")
            return
        value = unitbox.sketch_length(edit, tool.sketch)
        if value is None or not math.isfinite(value) or value <= 1e-9:
            self.show_note("Enter a positive length.", warning=True)
            edit.setModified(True)
            edit.selectAll()
            return False
        if math.hypot(*tool.pending_length_direction()) < 1e-9:
            self.show_note("Point along the line first to set its direction.", warning=True)
            self._length_retry = target
            edit.setModified(True)
            edit.selectAll()
            return False
        try:
            self.show_note("")
            tool._accept_typed_length(value)
            if alive(edit):
                edit.setText("")
        except Exception as error:
            self.show_note(str(error), warning=True)
            return False

    def _to_tool(self, *args):
        if self._properties_mode():
            return      # Line Properties: the box is the current line's, not the next one's
        tool = _tool()
        if tool is not None:
            tool.construction = self.construction.isChecked()

    def accept(self):
        # The green check takes no focus, so finish pending text before
        # the tool is ended or the current line's fields are hidden.
        if not self._take_active_spin():
            return False
        edit = getattr(self, "pending_length", None)
        if edit is not None and edit.isVisible() and edit.isModified():
            if self._take_pending_length() is False:
                edit.setModified(True)
                return False
        # SolidWorks: OK in Line Properties goes back to the settings of the next line
        if self._properties_mode() and _tool() is not None and _tool() is self._own_tool():
            self.show_next()
            return
        N._FwToolPage.accept(self)

    def show_next(self):
        N.LinePage.show_next(self)
        tool = _tool()
        if tool is not None:
            self.construction.blockSignals(True)
            self.construction.setChecked(bool(getattr(tool, "construction", False)))
            self.construction.blockSignals(False)

    def _switch_tool(self, on):
        name = MIDPOINT if on else (CENTERLINE if self.construction.isChecked() else LINE)
        if name == self.native:
            return
        N._centerline_next = self.construction.isChecked()
        self._end_own()
        sketchtoolpm.close(self)        # quietly: the cross would end the next tool too
        QtCore.QTimer.singleShot(0, lambda: Gui.runCommand(name, 0))

    def tick(self):
        if hasattr(self, "pending_row"):
            pending = self._pending_segment()
            show = pending is not None
            target = getattr(self, "_length_retry", None)
            if not show or (target is not None and target != pending.pending_length_target()):
                self.pending_length.setText("")
                self._length_retry = None
            if show:
                from . import unitbox
                bound = getattr(self.pending_length, "_fw_input_unit", None)
                current = unitbox.sketch_unit(self.sketch)
                symbol = (bound or current)[0]
                label = "Length" if symbol == current[0] == "mm" else "Length (%s)" % symbol
                if self._length_caption.text() != label:
                    self._length_caption.setText(label)
            self.pending_row.setVisible(show)
            dims = getattr(self, "dimensions", None)
            if dims is not None:
                numeric = App.ParamGet(N.NUMERIC).GetBool("OnScreenNumericInput", False)
                visible = (show or numeric or self.chosen() != "As sketched") and not self._properties_mode()
                if dims.isHidden() == visible:
                    dims.setVisible(visible)
        # the tool applies Orientation and For construction itself: nothing to post-process
        # (apply_line_options here would double the relations). A new line makes the page that
        # line's Line Properties, as SolidWorks does.
        try:
            n = self.sketch.GeometryCount
            count = getattr(self, "count", n)
            if n > count:
                geos = self.sketch.Geometry
        except Exception:
            return
        # A delete and another placement can happen in a single timer interval.
        # Reset the title and creation controls before fill hides a stale target.
        if self._properties_mode() and not self.current._current():
            self.show_next()
        if n < count:
            self.count = n
            return
        if n == count:
            if self._properties_mode():
                self.current.follow(self.current.geo)
            return
        new = [i for i in range(count, n) if type(geos[i]).__name__ == "LineSegment"]
        self.count = n
        if new:
            # Use this snapshot only for this synchronous display pass.
            self.show_line(new[-1], geometry=geos)


# --------------------------------------------------------------------------- Circle
class FwCirclePage(_TypedPage):
    OK_ONLY = True      # SolidWorks 2024: only the green check
    TITLE = "Circle"
    ICON = "SKETCH_CIRCLE"
    PIXMAP = "Sketcher_CreateCircle"
    ENTRIES = FW_CIRCLES
    KIND = "Circle"
    MESSAGE = ""  # pkg434 Circle: SolidWorks 2024 opens this PM without a Message group (installed reads 11-24/11-25); the status bar guides
    EDIT_KIND = "circle"
    CURRENT = ("Circle",)
    PARAMS = (("cx", "Center X", "mm"), ("cy", "Center Y", "mm"),
              ("radius", "Radius", "mm"), ("diameter", "Diameter", "mm"))
    BIG_TYPES = True

    def more_options(self, group):
        """SolidWorks' Add dimensions and Diameter dimensions (Options), listed while on-screen
        numeric input is on (as the Insert Line page's Add dimensions): a radius typed in the
        on-screen box is kept as a dimension, a diameter one when Diameter dimensions is ticked."""
        general = App.ParamGet(N.NUMERIC)
        self.dims = QtWidgets.QCheckBox("Add dimensions", group.body)
        self.dims.setObjectName("SWCircleAddDimensions")
        self.dims.setFocusPolicy(QtCore.Qt.TabFocus)
        self.construction.setFocusPolicy(QtCore.Qt.TabFocus)
        for scroll in self.findChildren(QtWidgets.QScrollArea):
            if scroll.widget() is getattr(self, "body", None):
                scroll.setFocusPolicy(QtCore.Qt.TabFocus)
        self.dims.setChecked(general.GetBool("NumericInputAddsDimension", True))
        self.dims.setToolTip("Keep a size typed in Parameters or on screen as a dimension")
        self.dims.toggled.connect(lambda on: App.ParamGet(N.NUMERIC).SetBool("NumericInputAddsDimension", bool(on)))
        group.content.addWidget(self.dims)
        self.diameter = QtWidgets.QCheckBox("Diameter dimensions", group.body)
        self.diameter.setObjectName("SWCircleDiameterDimensions")
        self.diameter.setFocusPolicy(QtCore.Qt.TabFocus)
        self.diameter.setChecked(general.GetBool("CircleDiameterDimension", True))
        self.diameter.setToolTip("The kept dimension is the circle's diameter (off: its radius)")
        self.diameter.toggled.connect(lambda on: App.ParamGet(N.NUMERIC).SetBool("CircleDiameterDimension", bool(on)))
        group.content.addWidget(self.diameter)
        self._numeric_rows()

    def _view_field(self, tool, key):
        from .fwsketch import circle
        return (super()._view_field(tool, key) or
                (tool.state == tool.SECOND and tool.method == circle.CENTER and tool.center is not None))

    def _numeric_rows(self):
        # A centre circle now accepts panel input independently of the
        # on-screen popup. Keep the retention options visible throughout.
        numeric = self.KIND == "Circle" or App.ParamGet(N.NUMERIC).GetBool("OnScreenNumericInput", False)
        for box in (self.dims, self.diameter):
            if alive(box) and box.isHidden() == numeric:
                box.setVisible(numeric)

    def tick(self):
        if hasattr(self, "dims"):
            self._numeric_rows()
        _TypedPage.tick(self)

    def values(self, tool):
        c = getattr(tool, "center", None)
        r = getattr(tool, "radius", 0.0) or 0.0
        return {"cx": c[0] if c else None, "cy": c[1] if c else None,
                "radius": r if c and r > 1e-9 else None, "diameter": 2*r if c and r > 1e-9 else None}


class FwPerimeterCirclePage(FwCirclePage):
    KIND = "Perimeter Circle"
    ICON = "SKETCH_CTRPT_CIRCLE"
    PIXMAP = "Sketcher_Create3PointCircle"


# --------------------------------------------------------------------------- Slot
def _slot_length_icon(kind, widget):
    """Original art for the slot length buttons: a slot outline with its dimension, from centre to
    centre (kind 0) or over the whole length (kind 1)."""
    pm = QtGui.QPixmap(64, 64)
    pm.fill(QtCore.Qt.transparent)
    qp = QtGui.QPainter(pm)
    qp.setRenderHint(QtGui.QPainter.Antialiasing)
    ink = widget.palette().color(QtGui.QPalette.WindowText)
    accent = QtGui.QColor(70, 140, 230)
    pen = QtGui.QPen(ink, 3)
    qp.setPen(pen)
    qp.setBrush(QtCore.Qt.NoBrush)
    qp.drawRoundedRect(QtCore.QRectF(6, 30, 52, 22), 11, 11)
    qp.setPen(QtGui.QPen(ink, 2, QtCore.Qt.DashLine))
    qp.drawLine(QtCore.QPointF(17, 41), QtCore.QPointF(47, 41))
    a, b = (17.0, 47.0) if kind == 0 else (6.0, 58.0)
    qp.setPen(QtGui.QPen(accent, 2.5))
    qp.drawLine(QtCore.QPointF(a, 12), QtCore.QPointF(b, 12))
    qp.drawLine(QtCore.QPointF(a, 6), QtCore.QPointF(a, 28))
    qp.drawLine(QtCore.QPointF(b, 6), QtCore.QPointF(b, 28))
    qp.setBrush(accent)
    qp.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(a, 12), QtCore.QPointF(a + 7, 8), QtCore.QPointF(a + 7, 16)]))
    qp.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(b, 12), QtCore.QPointF(b - 7, 8), QtCore.QPointF(b - 7, 16)]))
    qp.end()
    return QtGui.QIcon(pm)


class FwSlotPage(_TypedPage):
    """SolidWorks' Slot: the four slot types, For construction, Add dimensions with Center to
    Center or Overall Length (the tool reads them from Mod/Sketcher/General and draws its own
    centerline and dimensions), and the slot being placed."""

    TYPE_OPTIONS = True
    OK_ONLY = True          # SolidWorks 2024: only the green check
    TYPE_GROUP = "Slot Types"
    TYPE_ROWS = (2, 2)
    BIG_TYPES = True

    TITLE = "Slot"
    ICON = "SKETCH_STRAIGHT_SLOT"
    PIXMAP = "Sketcher_CreateSlot"
    ENTRIES = FW_SLOTS
    KIND = "Straight Slot"
    MESSAGE = ""  # pkg434 Slot: SolidWorks 2024 opens this PM without a Message group (installed reads 11-24/11-25); the status bar guides
    EDIT_KIND = "slot"
    PARAMS = (("sx", "Start X", "mm"), ("sy", "Start Y", "mm"), ("ex", "End X", "mm"), ("ey", "End Y", "mm"),
              ("length", "Length", "mm"), ("width", "Width", "mm"))

    def more_options(self, g):
        general = App.ParamGet(GENERAL)
        self.dims = QtWidgets.QCheckBox("Add dimensions", g.body)
        self.dims.setObjectName("SWSlotAddDimensions")
        # A click changes the placement options before accepting a pending width.
        self.dims.setFocusPolicy(QtCore.Qt.TabFocus)
        self.construction.setFocusPolicy(QtCore.Qt.TabFocus)
        self.dims.setChecked(general.GetBool("SlotAddDimensions", False))
        g.content.addWidget(self.dims)
        self.length_kind = QtWidgets.QButtonGroup(g.body)
        chosen = general.GetString("SlotLength", N.SLOT_LENGTHS[0])
        # SolidWorks: two picture buttons under Add dimensions, Center to Center and Overall Length
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        for i, name in enumerate(N.SLOT_LENGTHS):
            b = QtWidgets.QToolButton(g.body)
            b.setText(name)
            b.setCheckable(True)
            b.setIcon(_slot_length_icon(i, g.body))
            b._fw_toggle_icon = (lambda kind, parent=g.body: _slot_length_icon(kind, parent)), i
            b.setFocusPolicy(QtCore.Qt.TabFocus)
            b.setIconSize(QtCore.QSize(32, 32))
            b.setFixedSize(46, 46)
            b.setToolTip(name)
            b.setProperty("swToggle", True)
            b.setObjectName("SWSlot" + name.title().replace(" ", ""))
            b.setChecked(name == chosen)
            self.length_kind.addButton(b, i)
            row.addWidget(b)
        row.addStretch(1)
        g.content.addLayout(row)
        if self.length_kind.checkedButton() is None:
            self.length_kind.button(0).setChecked(True)
        self.dims.toggled.connect(self._remember)
        self.length_kind.buttonClicked.connect(self._length_picked)
        self._remember()

    def _sizing_slot(self, key):
        if key not in ("length", "clength", "width"):
            return False
        name = "pending_width_target" if key == "width" else "pending_length_target"
        target = getattr(self._tool, name, None)
        return target is not None and target() is not None

    def _view_field(self, tool, key):
        return super()._view_field(tool, key) or self._sizing_slot(key)

    def accept(self):
        # The check mark can confirm a length, but the user has yet to
        # choose a width. Never silently drop the slot or guess that size.
        tool = _tool()
        if tool is not None and tool is self._own_tool() and hasattr(tool, "pending_length_target"):
            from . import paramedit
            current = self.fields.get("length") or self.fields.get("clength")
            if current is not None and current.isModified() and tool.pending_length_target() is not None:
                if not paramedit._typed(self, "length" if "length" in self.fields else "clength", current):
                    return False
            if tool._panel_length and not self.fields["width"].isModified():
                self.tick()
                width = self.fields["width"]
                width.setFocus()
                width.selectAll()
                return False
        return _TypedPage.accept(self)

    def _length_picked(self, *args):
        # no dead (greyed) choice: picking how the slot is dimensioned turns Add dimensions on,
        # which is the only time it counts
        if not self.dims.isChecked():
            self.dims.setChecked(True)      # _remember runs from its toggled signal
        else:
            self._remember()

    def _remember(self, *args):
        on = self.dims.isChecked()
        b = self.length_kind.checkedButton()
        kind = b.text() if b is not None else N.SLOT_LENGTHS[0]
        for button in self.length_kind.buttons():
            button.setEnabled(True)
        general = App.ParamGet(GENERAL)
        general.SetBool("SlotAddDimensions", on)
        general.SetString("SlotLength", kind)
        p = N._params()                 # the FreeCAD-tool Slot page keeps the same choice
        p.SetBool("SlotAddDimensions", on)
        p.SetString("SlotLength", kind)

    def values(self, tool):
        s = getattr(tool, "start", None)
        e = getattr(tool, "second", None)
        if e is None:
            e = getattr(tool, "end_point", None)
        length = getattr(tool, "length", 0.0) or 0.0
        if s is not None and e is not None and not hasattr(tool, "length"):
            # Arc slots expose cap centres but no length property.
            length = math.dist(s, e)
        r = getattr(tool, "r", None)
        if r is None:
            r = getattr(tool, "radius", 0.0) or 0.0
        out = {"sx": s[0] if s else None, "sy": s[1] if s else None,
               "ex": e[0] if e else None, "ey": e[1] if e else None,
               "length": length if s and e and length > 1e-9 else None,
               "width": 2 * r if s and e and r > 1e-9 else None}
        out["cx"] = 0.5 * (s[0] + e[0]) if s and e else None
        out["cy"] = 0.5 * (s[1] + e[1]) if s and e else None
        out["clength"] = out["length"]
        return out

    # ShapeRelations (Mod/FreeWorks/SketchTools, off by default): Existing / Add Relations for the slot
    # just drawn, and a straight slot's Parameters as centre, length and width
    CENTRE_PARAMS = (("cx", "Center X", "mm"), ("cy", "Center Y", "mm"), ("clength", "Length", "mm"),
                     ("width", "Width", "mm"))

    def build(self):
        from . import currententity
        if currententity.shape_relations_on() and "Straight" in self.KIND:
            self.PARAMS = self.CENTRE_PARAMS
        _TypedPage.build(self)
        currententity.attach_shape(self, getattr(self, "_options_group", None))

    def tick(self):
        from . import currententity
        if alive(self.construction):
            currententity.shape_tick(self, ("ArcOfCircle", "LineSegment"))
            tool = _tool()
            if getattr(self, "_slot_length_prompt", False) and not getattr(tool, "_panel_length", False):
                self._slot_length_prompt = False
                self.show_note("")
            warning = getattr(tool, "width_warning", "")
            if warning != getattr(self, "_slot_warning", ""):
                self._slot_warning = warning
                self.show_note(warning, warning=bool(warning))
        _TypedPage.tick(self)


class FwCenterpointSlotPage(FwSlotPage):
    KIND = "Centerpoint Straight Slot"
    ICON = "SKETCH_CTRPT_STRAIGHT_SLOT"


class FwThreePointArcSlotPage(FwSlotPage):
    KIND = "3 Point Arc Slot"
    ICON = "SKETCH_3PT_ARC_SLOT"
    PIXMAP = "Sketcher_CreateArcSlot"


class FwCenterpointArcSlotPage(FwSlotPage):
    KIND = "Centerpoint Arc Slot"
    ICON = "SKETCH_CTRPT_ARC_SLOT"
    PIXMAP = "Sketcher_CreateArcSlot"


# --------------------------------------------------------------------------- Point
class FwPointPage(_TypedPage):
    """SolidWorks' Point: the coordinates of the point last placed (the tool stays for the next)."""
    OK_ONLY = True      # SolidWorks 2024: only the green check

    TITLE = "Point"
    ICON = "SKETCH_POINT"
    PIXMAP = "Sketcher_CreatePoint"
    MESSAGE = "Click in the graphics area to place a point; the tool stays for the next one."
    EDIT_KIND = "point"
    PARAMS = (("x", "X", "mm"), ("y", "Y", "mm"))

    # No intermediate preview. Let tick read the identity-checked last placement.


# --------------------------------------------------------------------------- Ellipse
class FwEllipsePage(_TypedPage):
    OK_ONLY = True      # SolidWorks 2024: only the green check
    TITLE = "Ellipse"
    ICON = "SKETCH_ELLIPSE"
    PIXMAP = "Sketcher_CreateEllipseByCenter"
    ENTRIES = FW_ELLIPSES
    KIND = "Ellipse"
    MESSAGE = "Set the properties of the ellipse, or sketch it in the graphics area."
    EDIT_KIND = "ellipse"
    CURRENT = ("Ellipse", "ArcOfEllipse")
    PARAMS = (("cx", "Center X", "mm"), ("cy", "Center Y", "mm"), ("a", "Radius 1", "mm"), ("b", "Radius 2", "mm"),
              ("phi", "Angle", "deg"))

    def values(self, tool):
        c = getattr(tool, "center", None)
        a = getattr(tool, "a", 0.0) or 0.0
        b = getattr(tool, "b", 0.0) or 0.0
        phi = getattr(tool, "phi", 0.0) or 0.0
        out = {"cx": c[0] if c else None, "cy": c[1] if c else None,
               "a": a if c and a > 1e-9 else None, "b": b if c and b > 1e-9 else None,
               "phi": math.degrees(phi) % 360.0 if c and a > 1e-9 else None}
        sweep = getattr(tool, "sweep", None)
        if sweep is not None:
            out["sweep"] = abs(math.degrees(sweep)) if c and b > 1e-9 and abs(sweep) > 1e-9 else None
        return out


class FwPartialEllipsePage(FwEllipsePage):
    TITLE = "Partial Ellipse"
    KIND = "Partial Ellipse"
    ICON = "SKETCH_PARTIAL_ELLIPSE"
    PIXMAP = "Sketcher_CreateElliptical_Arc"
    PARAMS = FwEllipsePage.PARAMS + (("sweep", "Arc angle", "deg"),)


# --------------------------------------------------------------------------- Trim / Extend
class FwTrimPage(N._FwToolPage, N.TrimPage):
    """SolidWorks' Trim for FreeWorks' own Trim: Power trim (drag across entities, built into the
    tool) and Trim to closest (click), with the Corner and inside/outside modes handled by the
    page as for FreeCAD's Trim; both check boxes go to Mod/Sketcher/General, which the tool reads."""

    def build(self):
        super().build()
        from .fwsketch import trim as T
        T.PAGE = self               # Corner and Trim away inside/outside take the tool's clicks

    def own_mode(self):
        return alive(self) and self.mode() in N.OWN_MODES

    def own_pick(self, geo, at):
        """The tool's click on entity geo at sketch point at, in one of the page's own modes."""
        if self._skip(geo):
            return
        self.picked(geo, self.sketch.getGlobalPlacement().multVec(App.Vector(at[0], at[1], 0)))

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide can hand a filter a stale wrapper (QLayoutItem) instead of the event
        try:
            return self._fw_filter382(obj, event)
        except Exception as exc:
            import FreeCAD
            FreeCAD.Console.PrintWarning("FreeCAD event filter fwtoolpms.py: %s\n" % exc)
            return False

    def _fw_filter382(self, obj, event):
        return False                # the FreeWorks tool takes the clicks and hands them on (own_pick)

    def closing(self):
        from .fwsketch import trim as T
        if T.PAGE is self:
            T.PAGE = None
        try:
            super().closing()
        except AttributeError as _fw_err:
            _fw_log("fwtoolpms.py:414", _fw_err)

    def _end_trim(self):
        self.watch.stop()
        self.clicked = False


class FwExtendPage(N._FwToolPage, N._ToolOptionsPage):
    """SolidWorks' Extend Entities page has only its message: hover an entity to see the
    extension, click once to make it."""

    TITLE = "Extend Entities"
    ICON = "SKETCH_EXTEND_ENTITIES"
    PIXMAP = "Sketcher_Extend"

    def build(self):
        self._own_tool()
        self.message("Move over the end of a line or arc to see how far it extends, then click to extend it.")


class FwSplitPage(N._FwToolPage, N._ToolOptionsPage):
    TITLE = "Split Entities"
    ICON = "SKETCH_SPLIT_ENTITIES"
    PIXMAP = "Sketcher_Split"
    OK_ONLY = False
    FIRST = "Click on the sketch entity to split."
    SECOND = "Click again on the closed sketch entity to split."

    def build(self):
        self._own_tool()
        self.ok.hide()
        self.prompt = self.message(self.FIRST)

    def tick(self):
        waiting = getattr(self._own_tool(), "pending", None) is not None
        text = self.SECOND if waiting else self.FIRST
        if self.prompt.text() != text:
            self.prompt.setText(text)


PAGES = {LINE: FwLinePage, CENTERLINE: FwLinePage, MIDPOINT: FwLinePage,
         "FreeWorks_Circle": FwCirclePage, "FreeWorks_PerimeterCircle": FwPerimeterCirclePage,
         "FreeWorks_StraightSlot": FwSlotPage, "FreeWorks_CenterpointStraightSlot": FwCenterpointSlotPage,
         "FreeWorks_ThreePointArcSlot": FwThreePointArcSlotPage, "FreeWorks_CenterpointArcSlot": FwCenterpointArcSlotPage,
         "FreeWorks_Point": FwPointPage,
         "FreeWorks_Ellipse": FwEllipsePage, "FreeWorks_PartialEllipse": FwPartialEllipsePage,
         "FreeWorks_Trim": FwTrimPage, "FreeWorks_Split": FwSplitPage}
