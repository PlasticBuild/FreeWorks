# SPDX-License-Identifier: LGPL-2.1-or-later
"""PropertyManager pages for the look's own sketch commands (Fully Define Sketch,
Scan Equal...).

A page sits in the left pane like the relations panel: the command's icon and
name, the green check and red cross, then its groups. While it is open the
relations panel stays away and Esc in the 3D view is the red cross. Each
page's work is one entry in the sketch's history: the check keeps it, the
cross takes it back. Leaving the sketch with a page open keeps what the page
did so far (FreeCAD closes its edit session there) and closes the page.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import contextbar, pagelook, pmundo, relationspm
from .widgets import alive, ui_font
from . import geomkeep

Qt = QtCore.Qt
PAGE = "SketchTool"

_host = None

# sketchtiles-1121 (desktop recording 2026-10-25): the picture buttons (Rectangle Type, Slot Type...) are framed
# tiles; the pressed one is filled
_TOGGLE_QSS = """
QWidget#SWRelationsPM QToolButton[swToggle="true"] { border: 1px solid %s; }
QWidget#SWRelationsPM QToolButton[swToggle="true"]:checked { background: %s; border: 1px solid %s; }
QWidget#SWRelationsPM QToolButton[swToggle="true"]:disabled { border: 1px solid transparent; }
"""


def _shell():
    try:
        from . import shell as shell_module
        return shell_module.shell()
    except Exception as _fw_err:
        _fw_log("sketchtoolpm.py:49", _fw_err)
        return None


def after_click(fn):
    """fix287: run fn once no mouse button is held. A typed value is taken when its field loses focus,
    which a click on another PM control does on its press; doing the page's work (undo, re-make, solve)
    inside that press swallowed the click, so the control did not change (PC TC14: Offset Entities'
    Reverse after a typed distance). SolidWorks takes both."""
    try:
        held = QtWidgets.QApplication.mouseButtons() != QtCore.Qt.NoButton
    except Exception:
        held = False
    if not held:
        fn()
        return
    timer = QtCore.QTimer()
    timer.setInterval(20)
    state = {"left": 250}

    def poll():
        state["left"] -= 1
        try:
            still = QtWidgets.QApplication.mouseButtons() != QtCore.Qt.NoButton
        except Exception:
            still = False
        if still and state["left"] > 0:
            return
        timer.stop()
        _PENDING.discard(timer)
        QtCore.QTimer.singleShot(0, fn)
    timer.timeout.connect(poll)
    _PENDING.add(timer)
    timer.start()


_PENDING = set()


def _focus_left_on_press():
    """fix287-v2: True only for a value taken because its field lost focus to the press of a click
    elsewhere (a mouse button held and the focus no longer in a text field). A held spin arrow keeps
    the focus in its own field, so its changes stay live, as in SolidWorks."""
    try:
        if QtWidgets.QApplication.mouseButtons() == QtCore.Qt.NoButton:
            return False
        w = QtWidgets.QApplication.focusWidget()
        while w is not None:
            if isinstance(w, (QtWidgets.QAbstractSpinBox, QtWidgets.QLineEdit)):
                return False
            w = w.parentWidget()
        return True
    except Exception:
        return False


def current():
    """The open page, else None."""
    return _host.page if _host is not None else None


def _draw_cross(p):
    p.setPen(QtGui.QPen(QtGui.QColor("#d03a3a"), 2.2, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(QtCore.QPointF(4, 4), QtCore.QPointF(12, 12))
    p.drawLine(QtCore.QPointF(12, 4), QtCore.QPointF(4, 12))


# toolmsg-1121: a sketch tool page's Message group is SW's pale yellow box with black text, as on every other PM
# (SW 2025 Dark: Insert Line "Message" in yellow, about 3 px in from the pane's sides)
MESSAGE_QSS = ("QWidget#SWToolMessage { background: #fafd88; margin: 0px 3px 2px 3px; }"
               " QWidget#SWToolMessage QLabel { color: #000000; background: transparent; }")


def _message_box(group):
    try:
        group.body.setObjectName("SWToolMessage")
        group.body.setAttribute(Qt.WA_StyledBackground, True)
        group.body.setStyleSheet(MESSAGE_QSS)
        group.content.setContentsMargins(6, 4, 6, 5)
    except Exception as _fw_err:
        _fw_log("sketchtoolpm.py:message", _fw_err)


# toolglyph-1121: a running tool's Parameters read as the picked entity's (and the 2025 video's): the
# measured thing drawn in the field column and a white field, the label kept as the tooltip
_PARAM_GLYPHS = {"Center X": "cx", "Center Y": "cy", "Radius": "radius", "Radius 1": "radius",
                 "Radius 2": "radius", "Diameter": "diameter", "Angle": "angle", "Arc angle": "sweep",
                 "X": "x", "Y": "y", "Start X": "x1", "Start Y": "y1", "End X": "x2", "End Y": "y2",
                 "Length": "length", "Width": "width", "Sides": "sides", "ΔX": "dx", "ΔY": "dy",
                 "Arc Angle": "sweep",
                 "Point 1 X": "x", "Point 1 Y": "y", "Point 2 X": "x", "Point 2 Y": "y",
                 "Point 3 X": "x", "Point 3 Y": "y", "Point 4 X": "x", "Point 4 Y": "y"}


def _param_rows(page):
    """(label, field) pairs of the page's rows: a QLabel right before its field in a row layout."""
    pairs = []
    for layout in page.findChildren(QtWidgets.QHBoxLayout):
        items = [layout.itemAt(i) for i in range(layout.count())]
        for i, item in enumerate(items[:-1]):
            w, nxt = item.widget(), items[i + 1].widget()
            if isinstance(w, QtWidgets.QLabel) and isinstance(nxt, (QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox)):
                pairs.append((w, nxt))
    return pairs


def _form_rows(page):
    """movepm-1121: the same pairs in form layouts (Move's ΔX/ΔY, Rotate's centre and angle)."""
    pairs = []
    for form in page.findChildren(QtWidgets.QFormLayout):
        for i in range(form.rowCount()):
            label = form.itemAt(i, QtWidgets.QFormLayout.LabelRole)
            field = form.itemAt(i, QtWidgets.QFormLayout.FieldRole)
            label = label.widget() if label is not None else None
            field = field.widget() if field is not None else None
            if isinstance(label, QtWidgets.QLabel) and isinstance(field, (QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox)):
                pairs.append((label, field))
    return pairs


def _param_glyphs(page):
    for label, field in _param_rows(page) + _form_rows(page):
        # Replacing a dynamic caption with a fixed 20 px glyph clips
        # the text when the next unit refresh puts it back.
        if label.property("fw_unit_caption"):
            continue
        key = _PARAM_GLYPHS.get(label.text().replace("&", "").rstrip(":"))
        if key is None or label.pixmap() is not None and not label.pixmap().isNull():
            continue
        text = label.text().replace("&", "").rstrip(":")
        label.setText("")
        label.setPixmap(relationspm._parameter_icon(key).pixmap(16, 16))
        label.setFixedSize(20, 20)
        label.setAlignment(Qt.AlignCenter)
        label.setToolTip(text)
        label.setProperty("fw_param_glyph", key)
        if not field.toolTip():
            field.setToolTip(text)
        if isinstance(field, QtWidgets.QLineEdit):
            field.setProperty("swParamField", True)
            field.style().unpolish(field)
            field.style().polish(field)


class ToolPage(QtWidgets.QWidget):
    """A PropertyManager page. Subclasses build their groups in build() and do their work in
    calculate(); the history entry is opened by begin() and closed by the check or the cross."""

    TITLE = "Sketch Tool"
    ICON = None             # icon family, else a FreeCAD pixmap name in PIXMAP
    PIXMAP = None
    TRANSACTION = None      # history entry name; TITLE when None
    TAKES_PICKS = False     # True: works with picks though it has neither changed() nor finish() of its own
    LOOK_PICKED = False     # its picked lines stay lit in the view, and what it adds is yellow (pagelook.py)
    LOOK_NEW = False

    def __init__(self, sketch, parent=None):
        if _works(type(self)) or self.TAKES_PICKS:
            end_running_tool()
        super().__init__(parent)
        self.sketch = sketch
        self.doc = sketch.Document
        self._open = False
        self._deferred = None   # fix284: (content, properties) while the page works outside history
        self._recorded = False
        self.setObjectName("SWRelationsPM")     # the relations panel's style sheet
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFont(ui_font())
        self._apply_tool_theme()
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(scroll)
        self.body = QtWidgets.QWidget()
        self.body.setObjectName("SWRelationsBody")
        scroll.setWidget(self.body)
        self.column = QtWidgets.QVBoxLayout(self.body)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(0)
        self._build_header()
        self.note = QtWidgets.QLabel("", self.body)
        self.note.setObjectName("SWToolInfo")
        self.note.setWordWrap(True)
        self.note.setContentsMargins(10, 0, 8, 6)
        self.note.hide()
        self.column.addWidget(self.note)
        own = getattr(type(self), "changed", None)
        if own is not None:
            # fix287: a typed value is taken when its field loses focus, on the press of the next click; the
            # page's work then waits for that click to end, so the click is not swallowed (PC TC14)
            def changed(*args, _own=own, _page=self):
                if not _focus_left_on_press():
                    return _own(_page, *args)
                # fix287-v2: one waiting call per page, with the latest values (a held spin arrow
                # repeats; queued calls must not pile up at the release)
                _page._fw_wait_args = args
                if getattr(_page, "_fw_waiting", False):
                    return
                _page._fw_waiting = True

                def run_once(_p=_page):
                    _p._fw_waiting = False
                    if alive(_p) and current() is _p:
                        _own(_p, *getattr(_p, "_fw_wait_args", ()))
                after_click(run_once)
            self.changed = changed
        self.build()
        try:
            _param_glyphs(self)             # toolglyph-1121
        except Exception as _fw_err:
            _fw_log("sketchtoolpm.py:param_glyphs", _fw_err)
        self.column.addStretch(1)

    # ------------------------------------------------------------------ build
    OK_ONLY = False     # SolidWorks shows no red X on the drawing tools' pages (Line, Rectangle, Circle)

    def _apply_tool_theme(self):
        self.setStyleSheet(relationspm._qss() + relationspm._checkbox_qss() + _TOGGLE_QSS % (
            relationspm._tok("line_mid", "#a9a9a9").name(),
            relationspm._tok("down", "#cce4f7").name(), relationspm._tok("accent", "#5a9bd5").name()))
        if relationspm._dark():
            self.setPalette(QtGui.QPalette())
        else:
            try:
                from . import propertymanager
                self.setPalette(propertymanager._light_palette(QtWidgets.QApplication.palette()))
            except Exception as _fw_err:
                _fw_log("sketchtoolpm.py:86", _fw_err)

    def _tool_help_icon(self):
        try:
            from . import icons, propertymanager
            help_icon = icons.family("PM_HELP")
            if help_icon.isNull():
                help_icon = propertymanager._drawn("PM_HELP")
            if help_icon.isNull():
                self.help.setText("?")
            else:
                self.help.setText("")
                self.help.setIcon(help_icon)
        except Exception:
            self.help.setText("?")

    def _tool_check_icon(self):
        try:
            from . import propertymanager
            green = propertymanager.OK_GREEN
        except Exception:
            green = "#74a257"
        return relationspm._pack_or("CHECK_MARK", relationspm._draw_check, green)

    def retheme(self):
        """The shell changed colours while a sketch tool is still running."""
        relationspm._icons.clear()
        self._apply_tool_theme()
        self.refresh_icons()

    def refresh_icons(self):
        """Refresh pictures in place so a partly typed dimension survives."""
        pix = self.title_icon()
        if pix is not None and not pix.isNull():
            self._tool_title_icon.setPixmap(pix.pixmap(16, 16))
        else:
            self._tool_title_icon.clear()
        self._tool_help_icon()
        self.ok.setIcon(self._tool_check_icon())
        for group in self.findChildren(relationspm.Group):
            group._update_fold()
        for label in self.findChildren(QtWidgets.QLabel):
            key = label.property("fw_param_glyph")
            if key:
                label.setPixmap(relationspm._parameter_icon(key).pixmap(16, 16))
        for button in self.findChildren(QtWidgets.QToolButton):
            source = getattr(button, "_fw_toggle_icon", None)
            if source:
                icon, key = source
                button.setIcon(icon(key))
        for button in self.findChildren(relationspm.RelationButton):
            button.setIcon(relationspm.relation_icon(button.key))
        self.update()

    def _build_header(self):
        header = QtWidgets.QWidget(self.body)
        header.setObjectName("SWStyle_PMHeader")
        outer = QtWidgets.QVBoxLayout(header)
        outer.setContentsMargins(8, 8, 8, 6)
        outer.setSpacing(6)
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(6)
        icon = self._tool_title_icon = QtWidgets.QLabel(header)
        icon.setFixedSize(20, 20)
        pix = self.title_icon()
        if pix is not None and not pix.isNull():
            icon.setPixmap(pix.pixmap(16, 16))
        from .i18n import tr
        self.title = QtWidgets.QLabel(tr(self.TITLE), header)
        self.title.setObjectName("SWStyle_PMTitle")
        self.title.setWordWrap(True)
        top.addWidget(icon, 0, Qt.AlignTop)
        top.addWidget(self.title, 1)
        # SolidWorks' "?" at the right of the title, on every PropertyManager (2024 Rectangle, Dimension)
        self.help = QtWidgets.QToolButton(header)
        self.help.setObjectName("SWToolHelp")
        self.help.setAutoRaise(True)
        self.help.setIconSize(QtCore.QSize(20, 20))
        self.help.setToolTip("Help")
        self.help.setFocusPolicy(Qt.NoFocus)
        self._tool_help_icon()
        self.help.clicked.connect(self.show_help)
        top.addWidget(self.help, 0, Qt.AlignTop)
        outer.addLayout(top)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(2)
        self.ok = self._header_button(header, "OK", self._tool_check_icon())
        self.cancel = self._header_button(header, "Cancel", relationspm._icon(_draw_cross))
        self.ok.setObjectName("SWToolOK")
        self.cancel.setObjectName("SWToolCancel")
        self.ok.clicked.connect(self.accept)
        self.cancel.clicked.connect(self.reject)
        row.addWidget(self.ok)
        row.addWidget(self.cancel)
        row.addStretch(1)
        outer.addLayout(row)
        self.column.addWidget(header)
        if self.OK_ONLY:
            self.cancel.hide()      # SolidWorks' drawing tools show only the green check (Esc ends them)

    def show_help(self):
        # MERGE-CHECK: frozen and live both changed this block; kept frozen (live text in swstylemerge050 README)
        ""
        from .i18n import tr
        title = self.title.text()
        if not title or title == tr(self.TITLE):
            title = self.TITLE
        try:
            from . import pmhelp
            if title not in pmhelp.HELP and title in getattr(relationspm, "SKETCH_HELP", {}):
                pmhelp.HELP[title] = relationspm.SKETCH_HELP[title]
            return pmhelp.show(self, title)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: no help for %s (%s)\n" % (title, error))
            return None

    def _header_button(self, parent, tip, icon):
        b = QtWidgets.QToolButton(parent)
        b.setAutoRaise(True)
        b.setIconSize(QtCore.QSize(16, 16))
        b.setFixedSize(24, 22)
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.setIcon(icon)
        return b

    def title_icon(self):
        try:
            from . import icons
            if self.ICON:
                icon = icons.family(self.ICON)
                if not icon.isNull():
                    return icon
            own = _button_picture(self.TITLE)
            if own is not None:
                return own          # no icon pack: the drawn picture its Sketch tab button shows (fix242)
            if self.PIXMAP:
                return Gui.getIcon(pixmap_of(self.PIXMAP))
        except Exception as _fw_err:
            _fw_log("sketchtoolpm.py:169", _fw_err)
        return None

    def group(self, title):
        g = relationspm.Group(title, self.body)
        if title == "Message":
            _message_box(g)
        self.column.addWidget(g)
        return g

    def build(self):
        pass

    def show_note(self, text, warning=False):
        """A line under the title: what the page did (plain) or why it could not (red)."""
        self.note.setObjectName("SWRelationsNote" if warning else "SWToolInfo")
        self.note.style().unpolish(self.note)
        self.note.style().polish(self.note)
        self.note.setText(text)
        # its place stays once it was there: the rows below must not move away from under the pointer
        if text and self.note.width() > 0:
            keep = self.note.sizePolicy()
            keep.setRetainSizeWhenHidden(True)
            self.note.setSizePolicy(keep)
            room = self.body.width() if self.note.isHidden() else self.note.width()
            self.note.setMinimumHeight(max(self.note.minimumHeight(), self.note.heightForWidth(room)))
        self.note.setVisible(bool(text))

    def toggles(self, group, keys, icon, checked, per_row=5, rows=None, big=False):
        """SolidWorks' rows of picture buttons that stay pressed: {key: button}. rows gives the
        number of buttons on each row (SolidWorks' Rectangle Type: 2 then 3); big gives SolidWorks'
        large type buttons."""
        grid = QtWidgets.QGridLayout()
        grid.setSpacing(6 if big else 2)
        out = {}
        places = []
        if rows:
            for r, n in enumerate(rows):
                places += [(r, c) for c in range(n)]
            per_row = max(rows)
        for i, key in enumerate(keys):
            b = QtWidgets.QToolButton(group.body)
            b.setCheckable(True)
            b.setChecked(checked(key))
            b.setIcon(icon(key))
            b._fw_toggle_icon = icon, key
            if big:
                b.setIconSize(QtCore.QSize(32, 32))
                b.setFixedSize(46, 46)
            else:
                b.setIconSize(QtCore.QSize(16, 16))
                b.setFixedSize(26, 24)
            b.setToolTip(key)
            b.setObjectName("SWToggle" + key)
            b.setProperty("swToggle", True)
            out[key] = b
            r, c = places[i] if i < len(places) else (i // per_row, i % per_row)
            grid.addWidget(b, r, c)
        grid.setColumnStretch(per_row, 1)
        group.content.addLayout(grid)
        return out

    # ------------------------------------------------------------------ history
    def begin(self):
        """Opens the page's history entry (once)."""
        if not self._open:
            self._look()
            self._look_ids = pagelook.geometry_ids(self.sketch) if self.LOOK_NEW or self.LOOK_PICKED else None
            self._snapshot = _sketch_state(self.sketch)
            self._deferred = None
            if type(self).__name__ in KEEP_REDO_PAGES and not getattr(self, "_no_defer", False):
                self._deferred = _deferred_start(self.sketch)
            if self._deferred is not None:
                # fix284 (item 8): with Redo waiting, any recorded change (even one aborted) wipes
                # FreeCAD's Redo; SolidWorks' Esc leaves it. The preview works outside history and
                # OK records the result as one step
                self._open = True
                return
            try:
                # kept open past the command's own end: opened inside Activated (picks made first),
                # FreeCAD closes a plain transaction when the command returns, so Cancel could not take it back
                App.setActiveTransaction(self.TRANSACTION or self.TITLE, True)
            except Exception as _fw_err:
                _fw_log("sketchtoolpm.py:begin", _fw_err)
            self.doc.openTransaction(self.TRANSACTION or self.TITLE)
            self._open = True

    def _look(self):
        """The marks in the view follow, once the work of this moment is done."""
        if _host is not None and _host.page is self and _host.look is not None:
            _host.look.soon()

    def undo_work(self, refresh=True):
        """Takes back what the page did so far and leaves the entry closed. When the aborted
        history entry did not bring the sketch back (an edit committed it on the way: tester
        SK9-09 left a pattern, SK9-12 moved lines after Cancel), the sketch as it was when the
        work began is put back."""
        self._look()
        if self._open and self._deferred is not None:
            content, props = self._deferred
            self._deferred = None
            self._open = False
            self._snapshot = None
            _deferred_restore(self.sketch, content, props)
            if refresh:
                _refresh(self.sketch)
            return
        if self._open:
            self.doc.abortTransaction()
            try:
                App.closeActiveTransaction(True)      # the kept entry opened in begin()
            except Exception as _fw_err:
                _fw_log("sketchtoolpm.py:abort-close", _fw_err)
            self._open = False
            snap = getattr(self, "_snapshot", None)
            if snap is not None and _sketch_key(self.sketch) != snap[2]:
                try:
                    self.sketch.Geometry = [g.clone() for g in snap[0]]
                    self.sketch.Constraints = list(snap[1])
                    for i, v in enumerate(snap[3]):
                        if v:
                            self.sketch.setVirtualSpace(i, True)
                    self.sketch.solve()
                    self.sketch.recompute()
                except Exception as error:
                    App.Console.PrintWarning("FreeCAD: %s: putting the sketch back: %s\n" % (self.TITLE, error))
            self._snapshot = None
            if refresh:
                _refresh(self.sketch)
            else:
                # FreeCAD 26.3: once a step was cancelled, delGeometries() takes EVERY relation of the sketch with it
                # until the sketch was solved (Edit Pattern takes the old copies out next)
                self.sketch.solve()

    def keyPressEvent(self, event):
        """Enter in a field of the page (Radius, Distance ...) is OK, as in a SolidWorks PropertyManager: the
        field has taken its typed value on the same Return before the key reaches the page."""
        try:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter) \
                    and not (event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier)):
                ok = getattr(self, "ok", None)
                if ok is None or (alive(ok) and ok.isEnabled() and ok.isVisible()):
                    event.accept()
                    QtCore.QTimer.singleShot(0, self.accept)
                    return
        except Exception as _fw_err:
            _fw_log("sketchtoolpm.py:enter", _fw_err)
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ check and cross
    def calculate(self):
        pass

    def finish(self):
        """Called by the check before the work is kept; a page may calculate here."""

    def _active_spin(self):
        spin = QtWidgets.QApplication.focusWidget()
        if isinstance(spin, QtWidgets.QLineEdit):
            spin = spin.parentWidget()
        if isinstance(spin, QtWidgets.QAbstractSpinBox) and self.isAncestorOf(spin):
            return spin
        return None

    def _take_active_spin(self, spin=None):
        # OK leaves the editor focused. A viewport click can move focus
        # first, in which case the page passes its placement control.
        if spin is None:
            spin = self._active_spin()
        if spin is not None and spin.isEnabled() and spin.isVisible() and spin.lineEdit().isModified():
            valid = spin.hasAcceptableInput()
            if valid and (spin.property("fw_sketch_length") or spin.property("fw_sketch_angle")):
                # The arithmetic event filter removes the line editor's
                # validator. Check the spin box as well before closing.
                from PySide import QtGui
                edit = spin.lineEdit()
                valid = spin.validate(edit.text(), edit.cursorPosition())[0] == QtGui.QValidator.Acceptable
            if not valid:
                spin.selectAll()
                return False
            spin.interpretText()
        return True

    def _take_pattern_edits(self, callouts):
        if callouts:
            from . import filletpm
            return filletpm.Callout.take_pending(callouts)
        return True

    def accept(self):
        if not self._take_active_spin():
            return False
        self._deferred_commit()
        try:
            # A tool that has already restored its failed edit may keep
            # the page open for correction. Existing pages return None.
            if self.finish() is False:
                return False
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s: %s\n" % (self.TITLE, error))
            from .fwsketch import toolbase
            toolbase.tell("%s could not finish: %s" % (self.TITLE, error))
        if self._open:
            self.doc.commitTransaction()
            try:
                App.closeActiveTransaction()      # the kept entry opened in begin(): the next edit is its own step
            except Exception as _fw_err:
                _fw_log("sketchtoolpm.py:commit-close", _fw_err)
            self._open = False
        close(self)

    def leave(self):
        """The sketch closed under the page: keep its work, as the sketch's own edits are kept."""
        self._deferred_commit()
        self._record_work()
        if self._open:
            try:
                self.doc.commitTransaction()
                App.closeActiveTransaction()
            except Exception as _fw_err:
                _fw_log("sketchtoolpm.py:263", _fw_err)
            self._open = False
        close(self)

    def _record_work(self):
        """The sketch closes and the work stays in it: what the check writes about it is written too, or Edit Pattern
        and Edit Text do not find it. Called while the sketch is closing, so it belongs to the page's step."""
        if self._open and self._deferred is None and not self._recorded and type(self).__name__ in RECORDED_PAGES:
            self._recorded = True
            try:
                self.finish()
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: %s: %s\n" % (self.TITLE, error))

    def reject(self):
        self.undo_work()
        close(self)

    def closing(self):
        """The page goes away; subclasses drop their observers here."""

    def _deferred_commit(self):
        """fix284: the work done outside history is made again inside a history step (one step, as
        before; this wipes Redo, as any new work does in SolidWorks)."""
        if not (self._open and self._deferred is not None):
            return
        content, _props = self._deferred
        try:
            unchanged = self.sketch.dumpContent() == content[0]
        except Exception:
            unchanged = False
        self._no_defer = True
        try:
            self.undo_work(refresh=unchanged)       # back as it was, unrecorded
            if not unchanged:
                type(self).changed(self)      # the same work again, now in the page's history step (at once: fix287)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s: %s\n" % (self.TITLE, error))
        finally:
            self._no_defer = False


def _sketch_key(sketch):
    """What the sketch holds, to tell whether an undo brought it back."""
    try:
        return ([repr(g) for g in sketch.Geometry],
                [(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Third, c.ThirdPos, round(c.Value, 9), c.Name)
                 for c in sketch.Constraints])
    except Exception:
        return None


# fix284: the pages whose preview may work outside history while Redo waits (each rebuilds its work
# in changed()): Esc in them leaves Undo and Redo as they were (tracker item 8)
KEEP_REDO_PAGES = ("OffsetPage", "LinearPatternPage", "CircularPatternPage")
# the pages whose check writes a record of the work, by which its Edit page finds it again, or finishes it (Fit Spline:
# the fitted lines become construction lines and the spline follows them)
RECORDED_PAGES = ("LinearPatternPage", "CircularPatternPage", "SketchTextPage", "FitSplinePage")


def shows_work(page):
    """The page works with the values typed on it (Offset, the patterns, Move, Sketch Fillet ...). The pages of the
    drawing tools (Line, Circle ...), of a dimension and of the hole positions do not: a tool runs beside them."""
    return alive(page) and _works(type(page))


def _works(cls):
    return not getattr(cls, "TOOL_IS_PAGE", False) and (
        getattr(cls, "changed", None) is not None or cls.finish is not ToolPage.finish)


def make_way():
    """Before Display/Delete Relations or Add Relations opens: the running tool and the open page go, or the relations page
    does not show beside them and the click does nothing. The Hole Position page stays, it holds a hole being made."""
    page = current()
    if page is not None:
        if getattr(page, "TOOL_IS_PAGE", False):
            return
        page.reject()
    end_running_tool()


def end_running_tool():
    """A page that takes its own picks (Offset, Mirror, Move ...) ends the sketch tool that still runs, as one tool ends the
    other: else Smart Dimension took the same clicks and added a dimension of its own to the sketch."""
    try:
        from .fwsketch import toolbase
        tool = toolbase.active()
        if tool is not None:
            tool.end()
        else:
            from . import nativepms
            nativepms._end_tool()       # FreeCAD's own sketch tool (from its menu), as toolbase.begin does
    except Exception as _fw_err:
        _fw_log("sketchtoolpm.py:running tool", _fw_err)


def _deferred_start(sketch):
    """fix284: (content, property names) of the sketch when the page may work outside history:
    Redo is waiting and nothing is recorded yet. The command's own entry is closed first (it holds
    nothing, so Redo stays). None: work in a history entry as before."""
    try:
        doc = sketch.Document
        if not doc.RedoNames or doc.HasPendingTransaction:
            return None
        content = (sketch.dumpContent(), list(sketch.ExpressionEngine))
        props = set(sketch.PropertiesList)
        App.closeActiveTransaction()
        if not doc.RedoNames:
            return None
        return content, props
    except Exception as _fw_err:
        _fw_log("sketchtoolpm.py:deferred", _fw_err)
        return None


def _restore_content(sketch, content, engine=None):
    """restoreContent with the expression keeper (fwsketch.exprkeep) quiet: the content brings its own
    expressions back, the keeper's re-mapping would be a stray "Delete" history step."""
    try:
        from .fwsketch import exprkeep
        keeper = exprkeep._keeper
    except Exception:
        keeper = None
    was = keeper.busy if keeper is not None else None
    if keeper is not None:
        keeper.busy = True
    try:
        want = dict(engine) if engine is not None else None
        if want is not None:
            # restoreContent leaves expressions set since the dump in place: take them out first,
            # while the constraints they sit on are still there
            gone = [path for path, _expr in sketch.ExpressionEngine if path not in want]
            from .fwsketch import holdstill
            if len(gone) > 1 and len(sketch.Constraints) > holdstill.MANY:
                # an open sketch is solved at each: with its relations off, which the content brings back, at no cost
                sketch.Constraints = [holdstill.altered(c, IsActive=0) for c in sketch.Constraints]
            for path in gone:
                try:
                    sketch.setExpression(path, None)
                except Exception as _fw_err:
                    _fw_log("sketchtoolpm.py:deferred-expr", _fw_err)
        sketch.restoreContent(content)
        if want is not None:
            have = dict(sketch.ExpressionEngine)
            for path, expr in want.items():
                if have.get(path) != expr:
                    sketch.setExpression(path, expr)
    finally:
        if keeper is not None:
            keeper.busy = was
            keeper.before.pop(sketch, None)
            keeper.pending.discard(sketch)


def _deferred_restore(sketch, content, props):
    """fix284: the sketch as it was when the page began, unrecorded (Redo stays)."""
    try:
        for name in set(sketch.PropertiesList) - set(props):
            try:
                sketch.removeProperty(name)                  # added by the preview (Edit Pattern's record)
            except Exception as _fw_err:
                _fw_log("sketchtoolpm.py:deferred-prop", _fw_err)
        _restore_content(sketch, content[0], content[1])
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: putting the sketch back: %s\n" % error)


def _sketch_state(sketch):
    """(geometry copies, constraints, key, virtual space flags) of the sketch now."""
    try:
        n = len(sketch.Constraints)
        return ([g.clone() for g in geomkeep.read(sketch)], list(sketch.Constraints), _sketch_key(sketch),
                [bool(sketch.getVirtualSpace(i)) for i in range(n)])
    except Exception:
        return None


def settle(sketch, solved=False):
    """_refresh() for work in an open sketch: solved once, not again when the tool's last step was a solve, and not
    rebuilt (0.7 s in a sketch with 475 relations). What is built on the sketch follows when it is left, as after every
    drawing tool. solved: the caller has just solved it."""
    from .fwsketch import dragwatch, overdefined, relations
    if solved:
        relations.mark_solved(sketch)
    dragwatch.settle(sketch)
    overdefined.solved()
    try:
        Gui.updateGui()
    except Exception as _fw_err:
        _fw_log("sketchtoolpm.py:settle", _fw_err)


def _refresh(sketch, update_gui=True):
    try:
        sketch.solve()
        sketch.recompute()
    except Exception as _fw_err:
        _fw_log("sketchtoolpm.py:300", _fw_err)
    if not update_gui:
        return
    try:
        vp = sketch.ViewObject
        if vp is not None and hasattr(vp, "Proxy") is False:
            Gui.updateGui()
    except Exception as _fw_err:
        _fw_log("sketchtoolpm.py:306", _fw_err)


def window_of(sketch):
    """The (Gui) document in whose window the sketch is open: its own, or the assembly's in which its part is being edited;
    None when it is not open."""
    own = Gui.getDocument(sketch.Document.Name)
    if getattr(own.getInEdit(), "Object", None) is sketch:
        return own
    for name in App.listDocuments():
        try:
            gdoc = Gui.getDocument(name)
        except Exception:
            continue                # opened without a window
        if getattr(gdoc.getInEdit(), "Object", None) is sketch:
            return gdoc
    return None


def elsewhere(page):
    """toolpage r2: the user switched to another document window while this tool page's sketch is still being
    edited in its own window (or in its assembly's). The page stays (SolidWorks keeps the PropertyManager of the
    window behind) and comes back with that window. Param ToolPageKeepsPane."""
    try:
        from . import paths
        if not paths.params().GetBool("ToolPageKeepsPane", True):
            return False
        sketch = getattr(page, "sketch", None)
        front = Gui.ActiveDocument
        if sketch is None or front is None:
            return False
        home = window_of(sketch)
        return home is not None and home.Document is not front.Document
    except Exception:
        return False


class _Host(QtCore.QObject):
    """Shows one page at a time in the left pane and closes it when the sketch closes."""

    def __init__(self):
        super().__init__()
        self.page = None
        self.pane = None
        self.look = None
        self.view = []
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._check)
        Gui.addDocumentObserver(self)

    def slotResetEdit(self, view):
        """The sketch closes with the page open; its history step is still open. _check then closes the page."""
        page = self.page
        try:
            if page is not None and alive(page) and getattr(view, "Object", None) is page.sketch:
                page._record_work()
        except Exception as _fw_err:
            _fw_log("sketchtoolpm.py:closing sketch", _fw_err)

    def open(self, page):
        if self.page is not None:
            self.page.reject()
        shell = _shell()
        pane = getattr(shell, "left_pane", None) if shell is not None else None
        if pane is None or not alive(pane):
            return False
        self.page, self.pane = page, pane
        shell.sketch_tool_page = page
        old = pane.pages.get(PAGE)
        if old is not None and alive(old):
            pane.stack.removeWidget(old)
        pane._add_page(PAGE, page)
        pane.select_name(PAGE)
        try:
            pane.header.set_current(relationspm.PM_TAB)
        except Exception as _fw_err:
            _fw_log("sketchtoolpm.py:338", _fw_err)
        self._watch_view(shell, True)
        if page.LOOK_PICKED or page.LOOK_NEW:
            self.look = pagelook.Look(page)
            self.look.soon()
        self.timer.start()
        pmundo.clear()
        QtCore.QTimer.singleShot(0, self._watch_fields)
        return True

    def _watch_fields(self):
        """Undo with the page open takes back the last value typed on it (see pmundo.py)."""
        page = self.page
        if page is not None and alive(page) and shows_work(page):
            pmundo.install(page)

    def close(self, page):
        if page is not self.page:
            return
        self.timer.stop()
        look, self.look = self.look, None
        if look is not None:
            look.page = None
            look.clear()
        shell = _shell()
        self._watch_view(shell, False)
        # The check or cross already finished the history step. Hiding the
        # outgoing page must not fire valueChanged and start another preview.
        if alive(page) and hasattr(page, "_active_spin"):
            spin = page._active_spin()
            if spin is not None:
                spin.blockSignals(True)
        try:
            page.closing()
        except Exception as _fw_err:
            _fw_log("sketchtoolpm.py:352", _fw_err)
        pane = self.pane
        self.page = None
        pmundo.clear()
        if shell is not None:
            shell.sketch_tool_page = None
        if pane is not None and alive(pane):
            pane.pages.pop(PAGE, None)
            if alive(page):
                pane.stack.removeWidget(page)
            pane.restore_user_page()
        if alive(page):
            page.setParent(None)
            page.deleteLater()
        if shell is not None and getattr(shell, "relations_pm", None) is not None:
            shell.relations_pm.soon()
        view = shell.view_widget() if shell is not None else None
        # A tool can finish on the idle timer after the user has
        # already started typing into the S palette or another popup.
        if (view is not None and alive(view)
                and QtWidgets.QApplication.activePopupWidget() is None
                and QtWidgets.QApplication.activeModalWidget() is None):
            view.setFocus(Qt.OtherFocusReason)

    def _check(self):
        page = self.page
        if page is not None and alive(page) and elsewhere(page):
            # another document window is in front; the sketch is still open in its own. That window
            # shows its tree; the page comes back with the sketch's window (toolpage r2).
            pane = self.pane
            if pane is not None and alive(pane) and pane.current_name() == PAGE:
                pane.select_name("Model")
            self.away = True
            return
        if getattr(self, "away", False):
            self.away = False
            pane = self.pane
            if page is not None and alive(page) and pane is not None and alive(pane) \
                    and pane.pages.get(PAGE) is page and pane.current_name() != PAGE:
                pane.select_name(PAGE)
        if page is None:
            self.timer.stop()
            return
        self._watch_fields()            # some fields come in sight later
        if not alive(page):
            self.close(page)
        elif hasattr(page, "part_dimension_active"):
            if not page.part_dimension_active():
                page.leave()
        elif contextbar.sketch_in_edit() is not page.sketch:
            page.leave()
        elif self.look is not None:
            self.look.watch()

    def _watch_view(self, shell, on):
        for w in self.view:
            if alive(w):
                w.removeEventFilter(self)
        self.view = []
        view = shell.view_widget() if (on and shell is not None) else None
        if view is not None and alive(view):
            self.view = [view] + ([view.viewport()] if hasattr(view, "viewport") and view.viewport() else [])
            for w in self.view:
                w.installEventFilter(self)

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide can hand a filter a stale wrapper (QLayoutItem) instead of the event
        try:
            return self._fw_filter379(obj, event)
        except Exception as exc:
            import FreeCAD
            FreeCAD.Console.PrintWarning("FreeCAD event filter sketchtoolpm.py: %s\n" % exc)
            return False

    def _fw_filter379(self, obj, event):
        t = event.type()
        if t in (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress) and event.key() == Qt.Key_Escape \
                and self.page is not None:
            shell = _shell()
            if shell is not None and contextbar.tool_running(shell):
                return False
            if t == QtCore.QEvent.KeyPress:
                QtCore.QTimer.singleShot(0, self.page.reject)
            event.accept()
            return True
        if t == QtCore.QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.page is not None \
                and not (event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier)):
            # pkg239: Enter in the graphics area is the page's OK, as in SolidWorks (Hole Wizard
            # Positions, Mirror / Offset Entities); a running sketch tool keeps its own Enter
            shell = _shell()
            if shell is not None and contextbar.tool_running(shell) and not getattr(self.page, "TOOL_IS_PAGE", False):
                return False
            ok = getattr(self.page, "ok", None)
            if ok is not None and alive(ok) and not ok.isEnabled():
                return False
            QtCore.QTimer.singleShot(0, self.page.accept)
            event.accept()
            return True
        return False


def open_page(page):
    global _host
    if _host is None:
        _host = _Host()
    return _host.open(page)


def close(page):
    if _host is not None:
        _host.close(page)


# --------------------------------------------------------------------------- pick boxes
class PickObserver:
    """Hands each sketch pick to the page while it is open."""

    def __init__(self, page):
        self.page = page

    def addSelection(self, doc, obj, sub, pnt):
        page = self.page
        if page is None or not alive(page) or obj != page.sketch.Name or doc != page.doc.Name or not sub:
            return
        name = sub.rsplit(".", 1)[-1]
        if name.startswith("Constraint"):
            name = under_label(page.sketch, name) or name
        QtCore.QTimer.singleShot(0, lambda s=name: page.picked(s))

    def removeSelection(self, doc, obj, sub):
        page = self.page
        if page is not None and alive(page):
            QtCore.QTimer.singleShot(0, page.selection_changed)

    def clearSelection(self, doc):
        page = self.page
        if page is not None and alive(page):
            QtCore.QTimer.singleShot(0, page.selection_changed)


def under_label(sketch, sub):
    """The name of the point or curve under the pointer when the click went to a dimension's thin lines or to a relation's
    symbol lying over it: a tool's page picks entities, and FreeCAD gives such a click to the constraint. None on a
    dimension's value, and where nothing is under it."""
    try:
        from .fwsketch import dimension, toolbase
        window = window_of(sketch)
        view = window.ActiveView if window is not None else None
        if view is None:
            return None
        x, y = view.getCursorPos()
        p, beside = (toolbase.sketch_point(sketch, view, x + dx, y) for dx in (0, 10))
        px = (beside - p).Length / 10.0 * view.graphicsView().viewport().devicePixelRatioF()
        index = int(sub[len("Constraint"):]) - 1
        c = sketch.Constraints[index]
        if c.Type in dimension.DIMENSIONAL and dimension.on_label_text(index, (p.x, p.y), px):
            return None
        pick = dimension.element_under(sketch, (p.x, p.y), px * 6.0, external=True)
        return pick.name if pick is not None else None
    except Exception as _fw_err:
        _fw_log("sketchtoolpm.py:under-label", _fw_err)
        return None


def item_of(sketch, sub):
    items = relationspm.items_of(sketch, [sub])
    return items[0] if items else None


def point_name(sketch, geo, pos):
    """SolidWorks' name for a sketch point: Point1@Origin, the end of Line2 is Point3..."""
    if (geo, pos) == (-1, 1):
        return "Point1@Origin"
    names = relationspm._entity_names(sketch.Geometry)
    if 0 <= geo < len(names):
        return "%s (%s)" % (names[geo], {1: "start", 2: "end", 3: "centre"}.get(pos, "point"))
    return "Point"


def _button_picture(title):
    """FreeWorks' own picture (pack FW_<key>, then the drawn set) of the catalog command named title, or None."""
    try:
        from . import catalog, icons
        for cmd in catalog.BY_KEY.values():
            if title and title in (cmd.label, cmd.caption.replace("\n", " ")):
                for icon in (icons.family("FW_" + cmd.key), icons.drawn(cmd.key)):
                    if icons.paints(icon):
                        return icon
                break
    except Exception as _fw_err:
        _fw_log("sketchtoolpm:button_picture", _fw_err)
    return None


def pixmap_of(name):
    """A page's PIXMAP may name a command (Std_ViewLoadImage, Sketcher_Dimension): FreeCAD has no icon by
    that name ("Cannot find icon" in the Report view), so take the command's own pixmap."""
    try:
        if name in Gui.listCommands():
            pm = Gui.Command.get(name).getInfo().get("pixmap") or ""
            if pm:
                return pm
    except Exception as _fw_err:
        _fw_log("sketchtoolpm.py:489", _fw_err)
    return name
