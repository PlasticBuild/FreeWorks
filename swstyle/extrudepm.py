# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Direction 1 / Direction 2 rows on FreeCAD's Extrude and Cut panels, and the
drag arrows on the preview.

- Draft: SolidWorks has a Draft On/Off button beside the angle (greyed until it is on) and a
  "Draft outward" box under it; a draft goes inward unless Draft outward is on. FreeCAD's
  "Taper angle" is always live and a positive angle goes outward, so typing 5 deg drafted the
  wrong way. Here FreeCAD's field is hidden and driven: off = 0, on = -angle (inward) or
  +angle (outward).
- Reverse Direction is SolidWorks' button left of the End Condition list (FreeCAD: a check box
  further down).
- FreeCAD's "Recompute on change" (always on in SolidWorks) and its Preview box ("Show final
  result", "Show preview overlay"; SolidWorks always previews) are hidden.
- Drag arrows: a grey arrow at the end of each direction of the preview (Direction 2 too); drag it
  and the depth follows the pointer, with SolidWorks' ruler beside it (on the ruler the depth snaps
  to its marks) and the Depth field updating as it goes. FreeCAD's own drag handles (1.1
  "gizmos") do not take the pointer under FreeWorks and are switched off while the panel is open.

install(view) is idempotent; pmfields.install calls it on every refresh of the panel.
"""
from . import viewpixel
from . import editobj

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import sys

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import bossthrough, draftends, instant3d, throughboth
from . import pmfields, pmvalues

Qt = QtCore.Qt

DONE = "freeworks_extrudepm"
GIZMOS = "User parameter:BaseApp/Preferences/Gui/Gizmos"
ARROW_GREY = (0.78, 0.78, 0.78) if tuple(map(int, App.Version()[:2])) >= (26, 3) else (0.45, 0.45, 0.45)     # SolidWorks' extrude handle
TYPES = ("PartDesign::Pad", "PartDesign::Pocket")


def _alive(w):
    try:
        w.objectName()
        return True
    except (RuntimeError, AttributeError):
        return False


def _edited():
    try:
        vp = Gui.ActiveDocument.getInEdit() if Gui.ActiveDocument is not None else None
        return editobj.of(vp) if vp is not None else None
    except Exception:
        return None


def _grid_of(widget):
    parent = widget.parentWidget()
    if parent is None:
        return None, None
    stack = [parent.layout()]
    while stack:
        lay = stack.pop()
        if lay is None:
            continue
        index = lay.indexOf(widget)
        if index >= 0:
            return lay, index
        for i in range(lay.count()):
            stack.append(pmfields.sub_layout(lay, i))
    return None, None


def _place_after(widget, new, own_row=True, align_field=False):
    """Put new where widget is (a grid row of its own below it, or after it in a box)."""
    lay, index = _grid_of(widget)
    if isinstance(lay, QtWidgets.QGridLayout):
        r, c, rs, cs = lay.getItemPosition(index)
        if own_row:
            # shift every row below down one
            pmfields.put_grid_rows(lay, pmfields.take_grid_rows(lay, lambda ir: ir <= r))
            if align_field and c > 0:
                # A leading glyph column is present. Anchor to the same grid
                # column as Depth, even before Qt knows the final width.
                from . import pmlayout
                new.setProperty(pmlayout.INDENT, 0)
                lay.addWidget(new, r + 1, c, 1, cs)
            else:
                lay.addWidget(new, r + 1, 0, 1, max(2, lay.columnCount()))
        else:
            lay.addWidget(new, r, c, rs, cs)
    elif isinstance(lay, QtWidgets.QBoxLayout):
        lay.insertWidget(index + 1, new)
    elif lay is not None:
        lay.addWidget(new)


# --------------------------------------------------------------------------- SolidWorks' boxes
SECTION = "swstyle_section"


FOLDS = {}      # (page title, section title) -> folded?  SolidWorks keeps the fold per PropertyManager


def _page_title(widget):
    try:
        from . import propertymanager
        header = propertymanager._header_of(widget)
        return header.title.text() if header is not None else ""
    except Exception:
        return ""


def _widgets_in(lay):
    """Every widget in a layout, sub-layouts included."""
    out = []
    for i in range(lay.count()):
        w = pmfields.sub_widget(lay, i)
        if w is not None:
            out.append(w)
        else:
            sub = pmfields.sub_layout(lay, i)
            if sub is not None:
                out.extend(_widgets_in(sub))
    return out


class _Fold(QtCore.QObject):
    """The chevron at the right of a section title (SolidWorks' group box fold): it hides the
    rows below the title up to the next section, and the page remembers it."""

    def __init__(self, title, lay, row):
        self.button = QtWidgets.QToolButton(title.parentWidget())
        super().__init__(self.button)           # lives with its chevron: fold_of(button)
        self.title, self.lay, self.row = title, lay, row
        self.button.setObjectName("SWStyle_SectionFold")
        self.button.setAutoRaise(True)
        self.button.setArrowType(Qt.UpArrow)
        self.button.setFixedSize(18, 18)
        self.button.setToolTip("Collapse")
        if isinstance(lay, QtWidgets.QGridLayout):
            lay.addWidget(self.button, row, max(1, lay.columnCount() - 1), 1, 1, Qt.AlignRight | Qt.AlignVCenter)
        else:
            # a box layout: the title moves into a row of its own with the chevron at the right
            lay.removeWidget(title)
            line = QtWidgets.QHBoxLayout()
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(title)
            line.addStretch(1)
            line.addWidget(self.button, 0, Qt.AlignRight | Qt.AlignVCenter)
            lay.insertLayout(row, line)
            self.line = line
        self.button.clicked.connect(self.toggle)
        self.folded = False
        self.hidden = []
        QtCore.QTimer.singleShot(0, self._apply_memory)

    def key(self):
        return (_page_title(self.title), self.title.text().replace("&", ""))

    def _stop(self, w):
        return (w.property(SECTION) or w.objectName() == "SWStyle_SectionRule"
                or isinstance(w, QtWidgets.QToolButton) and w.objectName() == "SWStyle_SectionFold" and w is not self.button)

    def _rows(self):
        """The rows of this section: after the title, up to the next section title or rule."""
        out = []
        grid = isinstance(self.lay, QtWidgets.QGridLayout)
        for i in range(self.lay.count()):
            if grid:
                r, c, rs, cs = self.lay.getItemPosition(i)
                if r <= self.row:
                    continue
            elif i <= self.lay.indexOf(self.line):
                continue
            w = pmfields.sub_widget(self.lay, i)
            sub = pmfields.sub_layout(self.lay, i)
            if w is None and sub is not None:
                w = pmfields.sub_widget(sub, 0)
                if w is None or not self._stop(w):
                    out.extend(_widgets_in(sub))
                    continue
            if w is None:
                continue
            if self._stop(w):
                break
            out.append(w)
        return out

    def _apply_memory(self):
        if FOLDS.get(self.key()) and not self.folded:
            self.toggle()

    def toggle(self):
        self.folded = not self.folded
        self.button.setArrowType(Qt.DownArrow if self.folded else Qt.UpArrow)
        self.button.setToolTip("Expand" if self.folded else "Collapse")
        if self.folded:
            self.hidden = [w for w in self._rows() if not w.isHidden()]
            for w in self.hidden:
                w.hide()
        else:
            for w in self.hidden:
                if _alive(w):
                    w.show()
            self.hidden = []
        FOLDS[self.key()] = self.folded


def fold_of(button):
    """The _Fold behind a SWStyle_SectionFold chevron."""
    for child in button.children():
        if isinstance(child, _Fold):
            return child


def section_header(widget, line_above=True):
    """Make a check box or label read as a SolidWorks box title (Direction 2, Thin Feature,
    From): bold, with the box's rule above it. The check box still switches the box on.
    A plain title (Direction 1) gets SolidWorks' fold chevron, remembered per page."""
    if widget is None or not _alive(widget) or widget.property(SECTION):
        return
    widget.setProperty(SECTION, True)
    font = widget.font()
    font.setBold(True)
    widget.setFont(font)
    _rule_above(widget, line_above)
    if isinstance(widget, QtWidgets.QLabel):
        lay0, index0 = _grid_of(widget)
        if isinstance(lay0, QtWidgets.QGridLayout):
            r0, _c, _rs, _cs = lay0.getItemPosition(index0)
            _Fold(widget, lay0, r0)
        elif isinstance(lay0, QtWidgets.QVBoxLayout):
            _Fold(widget, lay0, index0)


def _rule_above(widget, line_above):
    if not line_above:
        return
    parent = widget.parentWidget()
    lay, index = _grid_of(widget)
    rule = QtWidgets.QFrame(parent)
    rule.setObjectName("SWStyle_SectionRule")
    rule.setFrameShape(QtWidgets.QFrame.HLine)
    rule.setFrameShadow(QtWidgets.QFrame.Plain)
    rule.setStyleSheet("color: palette(mid);")
    if isinstance(lay, QtWidgets.QHBoxLayout):
        # a title row of its own (FreeCAD's "Direction 2" row: title, then a line): the title
        # goes first, no extra rule (PC check 11-01 showed the rule pushing it to the right)
        rule.deleteLater()
        if index != 0:
            pmfields.take_item(lay, index)
            lay.insertWidget(0, widget)
        return
    if isinstance(lay, QtWidgets.QBoxLayout):
        lay.insertWidget(index, rule)
    elif isinstance(lay, QtWidgets.QGridLayout):
        r, c, rs, cs = lay.getItemPosition(index)
        # a rule in the row above: shift this row and the rows below down one
        pmfields.put_grid_rows(lay, pmfields.take_grid_rows(lay, lambda ir: ir < r))
        lay.addWidget(rule, r, 0, 1, max(2, lay.columnCount()))
    widget.destroyed.connect(lambda *a, r=rule: _alive(r) and r.deleteLater())


def _move_after(anchor, widget):
    """Takes widget out of its row and puts it on a row of its own after anchor's row."""
    if anchor is None or widget is None or not (_alive(anchor) and _alive(widget)):
        return False
    if widget.property("swstyle_moved"):
        return False
    widget.setProperty("swstyle_moved", True)
    lay, index = _grid_of(widget)
    if lay is not None and index is not None:
        pmfields.take_item(lay, index)
    _place_after(anchor, widget)
    return True


def _split_from(view, length):
    """SolidWorks has From as a box of its own above Direction 1: the panel's box is titled
    From, and a Direction 1 title follows the From fields."""
    start = view.findChild(QtWidgets.QWidget, "SWStyle_From")
    if start is None or start.property("swstyle_split") or start.parentWidget() is not length.parentWidget():
        return
    group = start
    while group is not None and not group.inherits("QSint::ActionGroup"):
        group = group.parentWidget()
    if group is None:
        return
    title = None
    for header in group.findChildren(QtWidgets.QWidget):
        if header.inherits("QSint::TaskHeader"):
            # the title is a QSint::ActionLabel (a tool button), not a QLabel
            labels = [l for l in header.findChildren(QtWidgets.QWidget)
                      if hasattr(l, "text") and callable(l.text) and l.text() == "Direction 1"]
            title = labels[0] if labels else None
            break
    if title is None:
        return
    start.setProperty("swstyle_split", True)
    title.setText("From")
    for label in start.findChildren(QtWidgets.QLabel):
        if label.text() == "From":
            label.hide()            # the box title says it now
            break
    d1 = QtWidgets.QLabel("Direction 1", start.parentWidget())
    d1.setObjectName("SWStyle_Direction1Title")
    _place_after(start, d1)
    section_header(d1)


_picks = []


class DirectionPick(QtCore.QObject):
    """SolidWorks' Direction of Extrusion: a pick box under End Condition, empty for the sketch's
    normal; a click makes it light blue (the active box) and the next edge, axis or face pick is the direction. Drives
    FreeCAD's own Direction/edge list (Sketch normal / Select reference...), which does the work."""

    ACTIVE = "QLineEdit { background: #cce4f7; color: #000000; border: 1px solid #7eb4ea; }"

    def __init__(self, view, combo):
        super().__init__(view)
        self.combo = combo
        group = combo.parentWidget()
        self.box = QtWidgets.QLineEdit(group)
        self.box.setObjectName("SWStyle_DirectionOfExtrusion")
        self.box.setProperty("swpickbox", True)     # a selection box: gets its colour strip
        self.box.setReadOnly(True)
        # Reserve both rows before the first grid layout. Waiting for the
        # next header refresh can overlap Depth and move it under the mouse.
        self.box.setFixedHeight(54)
        self.box.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.box.setToolTip("Direction of Extrusion: pick a line, edge, axis or planar face; "
                            "empty = normal to the sketch")
        self.box.setContextMenuPolicy(Qt.CustomContextMenu)
        lay, index = _grid_of(combo)
        label = view.findChild(QtWidgets.QLabel, "labelEdge")
        if isinstance(lay, QtWidgets.QGridLayout):
            r, c, rs, cs = lay.getItemPosition(index)
            lay.addWidget(self.box, r, 0, 1, max(2, lay.columnCount()))
        elif lay is not None:
            lay.insertWidget(index, self.box)
        for w in (combo, label):
            if w is not None:
                w.hide()
        if isinstance(group, QtWidgets.QGroupBox):
            group.setTitle("")
            group.setFlat(True)
            group.setStyleSheet("QGroupBox { border: none; margin: 0; padding: 0; }")
        self.box.installEventFilter(self)
        # panelleak-1217: the pick goes with its box (it was a child of the task view, which lives all session:
        # one left behind per Extrude/Cut PM)
        self.setParent(self.box)
        self.box.customContextMenuRequested.connect(self._menu)
        combo.currentIndexChanged.connect(self.sync)
        self.sync()

    def waiting(self):
        return _alive(self.combo) and self.combo.currentIndex() == 1 and \
            self.combo.currentText().endswith(("\u2026", "..."))

    def sync(self, *args):
        if not (_alive(self.combo) and _alive(self.box)):
            return
        # FreeCAD shows its X/Y/Z direction and "Length along sketch normal" while it waits for
        # the pick (PC check 11-01): SolidWorks has neither, so they stay hidden
        from . import safe_later as _sl; _sl.later(0, self._hide_extras, self, "box")
        QtCore.QTimer.singleShot(0, self._repair)
        text = self.combo.currentText()
        normal = self.combo.currentIndex() == 0 or text.endswith(":N_Axis")     # dirbox-1127: the profile's normal
        self.box.setText("" if normal or self.waiting() else text)
        self.box.setStyleSheet(self.ACTIVE if self.waiting() else "")

    def _repair(self):
        """FreeCAD's "Sketch normal" entry can name the sketch while the profile is its Selected
        Contours object: the reference follows the profile (ChatGPT 2B02)."""
        try:
            from . import pmfields
            feat = _edited()
            if feat is not None and pmfields.repair_axis(feat):
                feat.Document.recompute()
        except Exception as _fw_err:
            _fw_log("extrudepm.py:378", _fw_err)

    def _hide_extras(self):
        try:
            view = self.box.window()
            for cls, name in ((QtWidgets.QGroupBox, "groupBoxDirection"),
                              (QtWidgets.QCheckBox, "checkBoxAlongDirection")):
                w = view.findChild(cls, name)
                if w is not None and _alive(w) and not w.isHidden():
                    w.hide()
        except RuntimeError as _fw_err:
            _fw_log("extrudepm.py:389", _fw_err)

    def start(self):
        if not self.waiting():
            # as if picked in FreeCAD's list: its panel acts on the user's choice (activated)
            self.combo.setCurrentIndex(1)
            self.combo.activated.emit(1)        # FreeCAD waits for the reference pick
        self.sync()

    def clear(self):
        if _alive(self.combo) and self.combo.currentIndex() != 0:
            self.combo.setCurrentIndex(0)
            self.combo.activated.emit(0)
        self.sync()

    def _menu(self, pos):
        menu = QtWidgets.QMenu(self.box)
        menu.addAction("Clear Selections", self.clear)
        menu.exec(self.box.mapToGlobal(pos))

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        try:
            t = event.type()
            if t == QtCore.QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self.start()
                return False
            if t == QtCore.QEvent.KeyPress and event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
                self.clear()
                return True
        except RuntimeError as _fw_err:
            _fw_log("extrudepm.py:421", _fw_err)
        return False


def finish_rows(view):
    if not _alive(view):
        return
    length = view.findChild(QtWidgets.QAbstractSpinBox, "lengthEdit")
    if length is not None and length.property("fwArrangeExtrusion"):
        length.setProperty("fwArrangeExtrusion", False)
        arrange(view)
        # New widgets otherwise wait for a queued Show event. Give the
        # strip and check-box alignment passes their actual columns now.
        for name in ("SWStyle_DirectionOfExtrusion", "SWStyle_FlipSideToCut"):
            field = view.findChild(QtWidgets.QWidget, name)
            if field is not None:
                field.show()
        grid = length.parentWidget().layout()
        if grid is not None:
            grid.activate()
        return True
    return False


def arrange(view):
    """SolidWorks' order in Boss-Extrude and Cut-Extrude (idempotent):
    Direction 1 = End Condition, Direction of Extrusion, Depth, Merge result, Draft; then the
    Direction 2 box, the Thin Feature box and Selected Contours, each under its own title."""
    try:
        if not _alive(view):
            return
        length = view.findChild(QtWidgets.QAbstractSpinBox, "lengthEdit")
        if length is None:
            return
        direction = view.findChild(QtWidgets.QGroupBox, "groupBox")
        merge = view.findChild(QtWidgets.QCheckBox, "SWStyle_MergeResult")
        end = view.findChild(QtWidgets.QComboBox, "SWStyle_EndCondition")
        if direction is not None and end is not None and direction.parentWidget() is end.parentWidget():
            _move_after(end, direction)
        if merge is not None:
            holder = merge if merge.parentWidget() is length.parentWidget() else merge.parentWidget()
            if holder is not None and holder.parentWidget() is length.parentWidget():
                _move_after(length, holder)
        _split_from(view, length)
        _flip_side(view, length)
        combo = view.findChild(QtWidgets.QComboBox, "directionCB")
        if combo is not None and not combo.property("swstyle_pick"):
            combo.setProperty("swstyle_pick", True)
            _picks[:] = [p for p in _picks if _alive(p.box)]
            _picks.append(DirectionPick(view, combo))
        section_header(view.findChild(QtWidgets.QCheckBox, "SWStyle_Direction2"))
        section_header(view.findChild(QtWidgets.QCheckBox, "SWStyle_ThinFeatureOn"))
    except RuntimeError as _fw_err:
        _fw_log("extrudepm.py:454", _fw_err)


def _editing_type():
    try:
        edit = Gui.ActiveDocument.getInEdit()
        return editobj.type_id(edit) if edit is not None else None
    except Exception:
        return None


def _flip_side(view, length):
    """Cut-Extrude's Flip side to cut, under the depth (SolidWorks): the cut takes the material
    outside the sketch (flipside.py makes the Pocket's profile the outside of the sketch).
    Cut-Revolve has it too (SolidWorks 2024), under the angle."""
    if _editing_type() not in ("PartDesign::Pocket", "PartDesign::Groove") or \
            view.findChild(QtWidgets.QCheckBox, "SWStyle_FlipSideToCut"):
        return
    from . import flipside
    try:
        pocket = Gui.ActiveDocument.getInEdit().Object
    except Exception:
        return
    box = QtWidgets.QCheckBox("Flip side to cut", length.parentWidget())
    box.setObjectName("SWStyle_FlipSideToCut")
    box.setChecked(flipside.is_flipped(pocket))

    def toggled(on, pocket=pocket):
        try:
            if flipside.set_flipped(pocket, on):
                pocket.Document.recompute()
        except Exception as error:
            App.Console.PrintError("FreeCAD: Flip side to cut: %s\n" % error)
            box.blockSignals(True)
            box.setChecked(flipside.is_flipped(pocket))
            box.blockSignals(False)
    box.toggled.connect(toggled)
    _place_after(length, box, align_field=length.objectName() == "lengthEdit")
    sheet_metal = sys.modules.get(__package__ + ".smextrude")       # there once the sheet metal engine is loaded
    if sheet_metal is not None:
        sheet_metal.install(pocket, box)        # Normal cut
    # FreeCAD's Cancel on an edit does not undo the profile change: put it back as it was
    was = flipside.is_flipped(pocket)
    doc_name, name = pocket.Document.Name, pocket.Name

    def cancelled(*args):
        try:
            obj = App.getDocument(doc_name).getObject(name)
        except Exception:
            obj = None
        if obj is None:
            return          # a new cut cancelled: FreeCAD's undo took the helper with it
        try:
            if flipside.set_flipped(obj, was):
                obj.Document.recompute()
        except Exception as error:
            App.Console.PrintLog("FreeCAD: Flip side to cut on Cancel: %s\n" % error)

    def hook():
        for bb in Gui.getMainWindow().findChildren(QtWidgets.QDialogButtonBox):
            b = bb.button(QtWidgets.QDialogButtonBox.Cancel)
            if b is not None and bb.window() is Gui.getMainWindow() and not b.property("swstyle_flip_hook"):
                b.setProperty("swstyle_flip_hook", True)
                # pressed: clicked comes after FreeCAD has already deleted the panel
                b.pressed.connect(lambda *a: QtCore.QTimer.singleShot(300, cancelled))
    QtCore.QTimer.singleShot(0, hook)


class DraftRow(QtCore.QObject):
    """[Draft On/Off] [angle]  /  Draft outward, driving FreeCAD's taper field."""

    def __init__(self, view, taper, label, n):
        super().__init__(taper)
        self.taper = taper
        self.n = n
        self.box = QtWidgets.QWidget(taper.parentWidget())
        self.box.setObjectName("SWStyle_Draft%d" % n)
        lay = QtWidgets.QGridLayout(self.box)
        lay.setContentsMargins(0, 0, 0, 0)
        self.on = QtWidgets.QToolButton(self.box)
        self.on.setObjectName("SWStyle_DraftOnOff%d" % n)
        self.on.setCheckable(True)
        self.on.setToolTip("Draft On/Off")
        from . import icons
        icon = icons.family("FEATURES_DRAFT")
        if icon.isNull():
            self.on.setText("Draft")
        else:
            self.on.setIcon(icon)
        self.angle = QtWidgets.QDoubleSpinBox(self.box)
        self.angle.setObjectName("SWStyle_DraftAngle%d" % n)
        self.angle.setRange(0.0, 89.99)
        self.angle.setDecimals(8)       # what it keeps; pmlength shows the document's decimals
        self.angle.setSuffix("°")
        self.angle.setKeyboardTracking(False)
        from . import pmlength
        pmlength.convert_angle(self.angle)
        self.angle.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.outward = QtWidgets.QCheckBox("Draft outward", self.box)
        self.outward.setObjectName("SWStyle_DraftOutward%d" % n)
        lay.addWidget(self.on, 0, 0, QtCore.Qt.AlignLeft)     # at the left of the draft row (look audit Z2)
        lay.addWidget(self.angle, 0, 1)
        lay.setColumnStretch(1, 1)
        lay.addWidget(self.outward, 1, 1)
        value = self._value()
        self.on.setChecked(abs(value) > 1e-9)
        self.angle.setValue(abs(value) if abs(value) > 1e-9 else 1.0)    # SolidWorks offers 1 deg
        self.outward.setChecked(value > 1e-9)
        self._enable()
        self.on.toggled.connect(self._changed)
        self.angle.valueChanged.connect(self._changed)
        self.outward.toggled.connect(self._changed)
        _place_after(taper, self.box)
        self.label = label
        draftends.listen(self._moved)
        self.destroyed.connect(lambda *a, call=self._moved: draftends.unlisten(call))
        self.tidy()

    def tidy(self):
        """FreeCAD shows its taper field again whenever its mode changes: keep it hidden, and
        show Direction 2's row only with Direction 2."""
        if not (_alive(self.taper) and _alive(self.box)):
            return
        for w in (self.taper, self.label):
            if w is not None and _alive(w) and not w.isHidden():
                w.hide()
        feat = _edited()
        shown = self.n == 1 or (feat is not None and getattr(feat, "SideType", "") == "Two sides"
                                and not throughboth.is_on(feat) and not bossthrough.both(feat))
        pmfields.set_shown(self.box, shown)

    def _value(self):
        """The saved draft: FreeCAD's field, or draftends' own for an End Condition FreeCAD does not taper."""
        feat = _edited()
        if feat is not None and feat.TypeId in TYPES and not draftends.plain(feat, self.n):
            return draftends.angle(feat, self.n)
        try:
            return float(self.taper.property("rawValue"))
        except Exception:
            return 0.0

    def _moved(self, feat):
        """Another End Condition: draftends moved the draft, and FreeCAD's hidden field shows its property again
        (without its signal: the page is in the middle of the change and rebuilds the feature itself)."""
        if not _alive(self.taper) or feat != _edited():
            return
        was = self.taper.blockSignals(True)
        try:
            self.taper.setProperty("rawValue", float(getattr(feat, draftends.TAPERS[self.n - 1]).Value))
        finally:
            self.taper.blockSignals(was)

    def _enable(self):
        # NO DEAD CONTROLS: with draft off the angle and Draft outward are not shown (not greyed);
        # the On/Off button stays at the left of the row
        on = self.on.isChecked()
        for w in (self.angle, self.outward):
            w.setEnabled(True)
            pmfields.set_shown(w, on)

    def _changed(self, *args):
        self._enable()
        if not _alive(self.taper):
            return
        a = self.angle.value() if self.on.isChecked() else 0.0
        a = a if self.outward.isChecked() else -a
        feat = _edited()
        if feat is None or feat.TypeId not in TYPES or draftends.plain(feat, self.n) or not draftends.enabled():
            self.taper.setProperty("rawValue", a)
            return
        draftends.set_angle(feat, a, self.n)
        self._moved(feat)
        feat.recompute()            # FreeCAD's field would do it: the preview follows


class ReverseButton(QtCore.QObject):
    """SolidWorks' Reverse Direction button left of the End Condition list."""

    def __init__(self, view, reversed_box, end):
        super().__init__(reversed_box)
        self.box = reversed_box
        b = QtWidgets.QToolButton(end.parentWidget())
        b.setObjectName("SWStyle_ReverseDirection")
        b.setCheckable(True)
        b.setToolTip("Reverse Direction")
        b.setIcon(pmvalues.reverse_icon())
        b.setIconSize(QtCore.QSize(16, 16))
        b.setChecked(reversed_box.isChecked())
        b.toggled.connect(lambda on: reversed_box.setChecked(on))
        reversed_box.toggled.connect(lambda on: _alive(b) and b.isChecked() != on and b.setChecked(on))
        lay, index = _grid_of(end)
        if isinstance(lay, QtWidgets.QGridLayout):
            r, c, rs, cs = lay.getItemPosition(index)
            label = pmfields.cell_widget(lay, r, 0)
            if label is not None and label is not end:
                label.hide()
                lay.addWidget(b, r, 0, 1, 1, QtCore.Qt.AlignLeft)
        elif isinstance(lay, QtWidgets.QBoxLayout):
            # Revolve: a row "label | list": the button takes the label's place
            for i in range(lay.count()):
                w = pmfields.sub_widget(lay, i)
                if isinstance(w, QtWidgets.QLabel):
                    w.hide()
                    break
            lay.insertWidget(0, b)
        reversed_box.hide()
        self.button = b


def _hide_native_extras(view):
    for name in ("checkBoxUpdateView",):
        w = view.findChild(QtWidgets.QCheckBox, name)
        if w is not None:
            if not w.isChecked():
                w.setChecked(True)
            w.hide()
    overlay = view.findChild(QtWidgets.QCheckBox, "showTransparentPreviewCheckBox")
    if overlay is not None and overlay.isVisible():
        overlay.hide()      # FreeCAD 1.1 Revolve's own "Show preview overlay": SolidWorks has none (revolvepm drives it)
    operation = view.findChild(QtWidgets.QComboBox, "comboOperation")
    if operation is not None and operation.currentIndex() == 0:
        # FreeCAD 26.3's Subtraction / Common on a cut: SolidWorks has none (Flip side to cut). A cut that is set to
        # Common keeps the list, so that it can be set back.
        for w in (operation, view.findChild(QtWidgets.QLabel, "labelOperation")):
            if w is not None:
                w.hide()
    final = view.findChild(QtWidgets.QCheckBox, "showFinalCheckBox")
    if final is not None:
        # the whole Preview box: SolidWorks previews all the time
        box = final
        while box is not None and not box.inherits("QSint::ActionGroup"):
            box = box.parentWidget()
        if box is not None:
            box.hide()


# --------------------------------------------------------------------------- the drag arrows
def _profile_centre(feature):
    sketch = feature.Profile[0] if isinstance(feature.Profile, (list, tuple)) else feature.Profile
    if sketch is None:
        return None, None
    try:
        shape = sketch.Shape
        import Part
        try:
            face = Part.Face(Part.Wire(shape.Wires[0])) if shape.Wires else None
        except Exception:
            face = None
        centre = face.CenterOfMass if face is not None else shape.BoundBox.Center
    except Exception:
        return None, None
    from . import asmincontext
    place = asmincontext.placed(sketch)         # the sketch's shape is in its body's frame, the arrows in the model's
    centre = place.multVec(sketch.Placement.inverse().multVec(App.Vector(centre)))
    return centre, place.Rotation.multVec(App.Vector(0, 0, 1))


class PMArrow(instant3d._Instant3D):
    """One drag arrow (Direction 1 or 2) on the feature being edited; dragging sets the panel's
    Depth field, so FreeCAD's panel stays in charge of the feature and the Undo step."""

    def __init__(self, view, side):
        super().__init__()
        self.pm_view = view
        self.side = side

    def spin(self):
        name = "lengthEdit" if self.side == 1 else "lengthEdit2"
        w = self.pm_view.findChild(QtWidgets.QAbstractSpinBox, name) if _alive(self.pm_view) else None
        return w if w is not None and _alive(w) else None

    def poll(self):
        if self.drag is not None:
            return
        feat = _edited()
        spin = self.spin()
        view = Gui.ActiveDocument.ActiveView if Gui.ActiveDocument is not None else None
        if feat is None or feat.TypeId not in TYPES or spin is None or not spin.isVisible() or view is None \
                or not hasattr(view, "getPoint"):
            self.clear()
            return
        centre, normal = _profile_centre(feat)
        if centre is None:
            self.clear()
            return
        mode = getattr(feat, "SideType", "One side")
        kind = feat.Type if self.side == 1 else getattr(feat, "Type2", "Length")
        if kind not in ("Length", "Dimension") or (self.side == 2 and mode != "Two sides") \
                or bossthrough.has(feat, self.side):
            self.clear()
            return
        out = normal * (1 if feat.TypeId == "PartDesign::Pad" else -1)
        if feat.Reversed:
            out = out * -1
        if self.side == 2:
            out = out * -1
        factor = 1.0
        prop = "Length" if self.side == 1 else "Length2"
        value = getattr(feat, prop).Value
        if mode == "Symmetric":
            factor = 2.0
        base = centre + out * (value / factor)
        length = self._arrow_mm(view, base)
        key = (feat.Name, self.side, tuple(round(x, 6) for x in base), tuple(round(x, 6) for x in out),
               round(length, 4), value, id(view))
        if key == self.key:
            return
        self.clear()
        self.target = (feat, prop, base, out, factor)
        self.length = length
        self.key = key
        self._draw(view)
        if self.parts is not None:
            self.parts[1].diffuseColor.setValue(*ARROW_GREY)

    def _arrow_geometry(self, root, mat, light):
        """Keep the shaft anchored at the profile as the end face moves."""
        from pivy import coin
        size = self.length
        light.model.setValue(coin.SoLightModel.PHONG)
        mat.ambientColor.setValue(.22, .22, .22)
        mat.specularColor.setValue(.9, .9, .9)
        mat.shininess.setValue(.31)
        head = coin.SoSeparator()
        cap = coin.SoTranslation()
        cap.translation.setValue(0, .38 * size, 0)
        cone = coin.SoCone()
        cone.bottomRadius.setValue(.11 * size)
        cone.height.setValue(.28 * size)
        head.addChild(cap)
        head.addChild(cone)
        # A fine edge around the base makes the depth handle legible when
        # looking into its shaded underside. The shaft draws over it.
        import math
        rim_light = coin.SoLightModel()
        rim_light.model.setValue(coin.SoLightModel.BASE_COLOR)
        rim_color = coin.SoBaseColor()
        rim_color.rgb.setValue(.86, .87, .90)
        points = coin.SoCoordinate3()
        radius = .11 * size
        circle = [(radius * math.cos(i * math.pi / 16), -.14 * size,
                   radius * math.sin(i * math.pi / 16)) for i in range(32)]
        points.point.setValues(0, 33, circle + circle[:1])
        rim = coin.SoLineSet()
        rim.numVertices.setValue(33)
        for node in (rim_light, rim_color, points, rim):
            head.addChild(node)
        root.addChild(head)
        shaft = coin.SoSeparator()
        self._stem_pos = coin.SoTranslation()
        self._stem = coin.SoCylinder()
        self._stem.radius.setValue(.044 * size)
        shaft.addChild(self._stem_pos)
        shaft.addChild(self._stem)
        root.addChild(shaft)
        # The value following the arrow uses a flat text colour.
        unlit = coin.SoLightModel()
        unlit.model.setValue(coin.SoLightModel.BASE_COLOR)
        root.addChild(unlit)
        return .52 * size

    def _extent(self):
        feat, prop, _, _, factor = self.target
        if self.drag is not None:
            return self.drag["v0"] / factor + self.drag["shift"]
        return getattr(feat, prop).Value / factor

    def _place(self, xf, base, direction):
        super()._place(xf, base, direction)
        depth = self._extent()
        neck = .24 * self.length
        self._stem_pos.translation.setValue(0, (neck - depth) / 2, 0)
        self._stem.height.setValue(neck + depth)

    def tip_on_screen(self):
        _, _, base, direction, _ = self.target
        end = base + direction * (self.drag["shift"] if self.drag else 0.)
        return (viewpixel.on_screen(self.view, end - direction * self._extent()),
                viewpixel.on_screen(self.view, end + direction * (.52 * self.length)))

    def _set_hover(self, on):
        if self.parts is None or on == self.hover:
            return
        self.hover = on
        self.parts[1].diffuseColor.setValue(*(instant3d.handle_hover() if on else ARROW_GREY))

    def press(self, pos):
        feat, prop, base, direction, factor = self.target
        t0 = instant3d._ray_param(self.view, pos, base, direction)
        if t0 is None:
            return False
        v0 = getattr(feat, prop).Value
        self.drag = {"t0": t0, "v0": v0, "doc": feat.Document, "shift": 0.0, "value": None,
                     "snapped": False, "made": None, "mid": False}
        self._ruler_start()
        _hook(self)
        self._set_hover(True)
        self._show_value(v0)
        return True

    def _apply(self):
        if self.drag is None or self.drag["value"] is None:
            return
        spin = self.spin()
        if spin is not None:
            spin.setProperty("rawValue", float(self.drag["value"]))

    def release(self):
        if self.drag is None:
            return
        if self.recompute_timer is not None:
            self.recompute_timer.stop()
        self._apply()
        self._ruler_clear()
        self.drag = None
        self.key = None
        self._show_value_clear()
        _unhook(self)

    def cancel(self):
        if self.drag is None:
            return
        if self.recompute_timer is not None:
            self.recompute_timer.stop()
        spin = self.spin()
        if spin is not None:
            spin.setProperty("rawValue", float(self.drag["v0"]))
        self._ruler_clear()
        self.drag = None
        self.key = None
        self.swallow = True
        if self.parts is not None:
            self.parts[2].string.setValue("")
        # the release of the held button still comes here (swallow): unhooked on the next press
        # or when the page closes


def _hook(arrow):
    """The drag's mouse and keys through the add-on's one event dispatcher (events.py), as
    Instant3D does; an older tree without it gets the application filter of before."""
    try:
        from . import events
        events.register("extrudepm-%d" % id(arrow), instant3d.DRAG_EVENTS, arrow.filter.eventFilter)
        return
    except Exception as _fw_err:
        _fw_log("extrudepm.py:791", _fw_err)
    QtWidgets.QApplication.instance().installEventFilter(arrow.filter)


def _unhook(arrow):
    try:
        from . import events
        if events.unregister("extrudepm-%d" % id(arrow)):
            return
    except Exception as _fw_err:
        _fw_log("extrudepm.py:801", _fw_err)
    try:
        QtWidgets.QApplication.instance().removeEventFilter(arrow.filter)
    except Exception as _fw_err:
        _fw_log("extrudepm.py:805", _fw_err)


class Arrows(QtCore.QObject):
    """Both arrows for one open panel; they go with the panel. Also keeps the rows tidy."""

    def __init__(self, view, owner, rows=()):
        super().__init__(owner)
        self.view = view
        self.rows = list(rows)
        self.tidy_timer = QtCore.QTimer(self)
        self.tidy_timer.timeout.connect(self.tidy)
        self.tidy_timer.start(150)
        self.arrows = [PMArrow(view, 1), PMArrow(view, 2)]
        self.gizmos = App.ParamGet(GIZMOS)
        self.had = self.gizmos.GetBool("EnableGizmos", True)
        if self.had:
            self.gizmos.SetBool("EnableGizmos", False)
        for a in self.arrows:
            a.start()
        try:
            from . import extrudecallouts      # extrudecallouts-050: Depth callouts at the arrows (switch)
            extrudecallouts.install(self)
        except Exception as _fw_err:
            _fw_log("extrudepm.py:callouts", _fw_err)
        owner.destroyed.connect(self.stop)
        self._prime()

    def _prime(self):
        # Include the first depth handle in the initial paint when its field
        # is visible. Keep the timers for hidden rows and subsequent changes.
        for arrow in self.arrows:
            try:
                arrow.poll()
            except Exception as error:
                _fw_log("extrudepm.initial-arrow", error)

    def tidy(self):
        for r in self.rows:
            r.tidy()
        if _alive(self.view):
            label = self.view.findChild(QtWidgets.QLabel, "side1Label")
            if label is not None and not label.isHidden():
                label.hide()
            _hide_native_extras(self.view)

    def stop(self, *args):
        # The length field owns this group. Do not retain the closed panel,
        # its view and both stopped arrows for the life of the application.
        if self in _arrows:
            _arrows.remove(self)
        try:
            self.tidy_timer.stop()
        except Exception as _fw_err:
            _fw_log("extrudepm.py:840", _fw_err)
        for a in self.arrows:
            try:
                _unhook(a)
                a.stop()
            except Exception as _fw_err:
                _fw_log("extrudepm.py:846", _fw_err)
        try:
            from . import extrudecallouts
            extrudecallouts.remove(self)
        except Exception as _fw_err:
            _fw_log("extrudepm.py:callouts-stop", _fw_err)
        if self.had:
            self.gizmos.SetBool("EnableGizmos", True)


_arrows = []


def cancel_depth_drag():
    """Restore the starting depth, leaving the feature panel open."""
    for group in reversed(_arrows):
        for arrow in group.arrows:
            if arrow.drag is not None:
                arrow.cancel()
                return True
    return False


def startup():
    """FreeCAD 1.1's own drag handles (gizmos) are replaced by the SolidWorks arrows: off while
    FreeWorks runs (read when a panel opens, so set at start-up); restore() puts them back."""
    try:
        from . import uptoends
        uptoends.install()      # Up To Surface, Next and Body end on their faces (before the draft is made)
    except Exception as _fw_err:
        _fw_log("extrudepm.py:uptoends", _fw_err)
    try:
        from . import nextside2
        nextside2.install()     # Up To Next in Direction 2 for a ring over a hole
    except Exception as _fw_err:
        _fw_log("extrudepm.py:nextside2", _fw_err)
    try:
        from . import nextfill
        nextfill.install()      # Up To Next follows an uneven part
    except Exception as _fw_err:
        _fw_log("extrudepm.py:nextfill", _fw_err)
    try:
        from . import otherbody
        otherbody.install()     # after an Undo the copies of picks in another body read them again
    except Exception as _fw_err:
        _fw_log("extrudepm.py:otherbody", _fw_err)
    try:
        bossthrough.install()   # Through All on a boss follows the part
    except Exception as _fw_err:
        _fw_log("extrudepm.py:bossthrough", _fw_err)
    try:
        draftends.install()     # Draft with every End Condition
    except Exception as _fw_err:
        _fw_log("extrudepm.py:draftends", _fw_err)
    try:
        from . import flipside
        flipside.install()      # flipped cuts follow their sketches in parts opened later
    except Exception as _fw_err:
        _fw_log("extrudepm.py:861", _fw_err)
    p = App.ParamGet(GIZMOS)
    ours = App.ParamGet(instant3d.paths.PARAM_PATH + "/Extrude")
    if not ours.GetBool("GizmosTaken", False):
        ours.SetBool("GizmosWere", p.GetBool("EnableGizmos", True))
        ours.SetBool("GizmosTaken", True)
    p.SetBool("EnableGizmos", False)
    from . import revolvepm
    revolvepm.startup()
    try:
        from . import pmfields
        pmfields.watch_axes()       # stale profile-axis references in saved files repair themselves
    except Exception as _fw_err:
        _fw_log("extrudepm.py:874", _fw_err)

def restore():
    ours = App.ParamGet(instant3d.paths.PARAM_PATH + "/Extrude")
    if ours.GetBool("GizmosTaken", False):
        App.ParamGet(GIZMOS).SetBool("EnableGizmos", ours.GetBool("GizmosWere", True))
        ours.SetBool("GizmosTaken", False)


def _needs_turn(cosine):
    # Both face-on and edge-on projections hide one of the three dimensions.
    return abs(cosine) > 0.999 or abs(cosine) < 0.001


def _looks_flat(feat):
    """A sketch seen face-on, or edge-on after FreeCAD restored the prior view."""
    try:
        profile = feat.Profile[0] if isinstance(feat.Profile, (list, tuple)) else feat.Profile
        from . import asmincontext
        normal = asmincontext.placed(profile).Rotation.multVec(App.Vector(0, 0, 1))
        look = App.Vector(*Gui.ActiveDocument.ActiveView.getViewDirection())
        cosine = normal.dot(look)
        if feat.TypeId == "PartDesign::Pocket" and abs(cosine) > 0.999:
            return False   # a face sketch stays normal when starting Cut
        return _needs_turn(cosine)
    except Exception:
        return False


def _profile_in_view(feat):
    """True when the whole profile sketch shows in the 3D view."""
    try:
        profile = feat.Profile[0] if isinstance(feat.Profile, (list, tuple)) else feat.Profile
        profile = getattr(profile, "SWFlipSource", None) or profile      # not the square outside a flipped cut
        box = profile.Shape.BoundBox
        if not box.isValid():
            return True
        view = Gui.ActiveDocument.ActiveView
        w, h = view.getSize()
        # Shape bounds include the sketch placement but not parent placements.
        from . import asmincontext
        parent = asmincontext.placed(profile).multiply(profile.Placement.inverse())
        for x in (box.XMin, box.XMax):
            for y in (box.YMin, box.YMax):
                for z in (box.ZMin, box.ZMax):
                    px, py = viewpixel.on_screen(view, parent.multVec(App.Vector(x, y, z)))
                    if not (0 <= px <= w and 0 <= py <= h):
                        return False
        return True
    except Exception:
        return True


def _frame_depth(feat, opening_cut=False):
    """Fit an opening cut to its stock, or a clipped first pad to its solid."""
    if _edited() is not feat:
        return
    try:
        if (feat.BaseFeature is not None and not opening_cut) or feat.Shape.isNull():
            return
        view = Gui.ActiveDocument.ActiveView
        w, h = view.getSize()
        # Fit to the uncut stock, including any material removed at the edges.
        box = (feat.BaseFeature.Shape if opening_cut else feat.Shape).BoundBox
        if not box.isValid() or min(w, h) <= 0:
            return
        from . import asmincontext
        place = asmincontext.placed(feat).multiply(feat.Placement.inverse())
        corners = [place.multVec(App.Vector(x, y, z))
                   for x in (box.XMin, box.XMax) for y in (box.YMin, box.YMax)
                   for z in (box.ZMin, box.ZMax)]
        projected = [viewpixel.on_screen(view, pt)[:2] for pt in corners]
        if all(0 <= x <= w and 0 <= y <= h for x, y in projected):
            return
        cam = view.getCameraNode()
        if not hasattr(cam, "height"):
            viewpixel.fit(view)
            return
        # Fit the actual extrusion. ViewFit can still be measuring the
        # hidden sketch or an earlier preview while the editor is active.
        center = place.multVec(box.Center)
        relative = [view.getCameraOrientation().inverted().multVec(pt - center) for pt in corners]
        extent = max(max(abs(pt.y) / h, abs(pt.x) / w) for pt in relative) * viewpixel.across(w, h)
        direction = App.Vector(*view.getViewDirection())
        view.stopAnimating()
        cam.position.setValue(*tuple(center - direction * cam.focalDistance.getValue()))
        cam.height.setValue(max(cam.height.getValue(), 2.35 * extent))
    except Exception as error:
        _fw_log("extrudepm.py:frame depth", error)


def frame_profile(feat):
    """The sketch went off-screen (the tester's rectangle at 11:09 needed Fit All): SolidWorks'
    PropertyManager opens with the sketch in sight, so the view fits when it is not."""
    def go():
        if _edited() is feat and not _profile_in_view(feat):
            _fit(getattr(Gui.ActiveDocument, "ActiveView", None) if Gui.ActiveDocument is not None else None)
    QtCore.QTimer.singleShot(700, go)


def _fit(view):
    """Fit All for the extrusion panel. FreeCAD's own fitAll() waits in a nested event loop for
    its zoom animation (0.25-0.8 s), so the panel finished building only after the zoom.
    With the switch PMFitNoWait (default on) the same end view is reached by camanim's
    timer-driven move instead, which returns at once."""
    try:
        if App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("PMFitNoWait", True):
            from . import camanim
            if camanim.animate_to(view, None, True):
                return
    except Exception as error:
        _fw_log("extrudepm.py:fit", error)
    if view is None or not hasattr(view, "fitAll"):
        # (053q r3, review Q1) a drawing page came to the front before the timer fired: as the old ViewFit did
        try:
            Gui.SendMsgToActiveView("ViewFit")
        except Exception as error:
            _fw_log("extrudepm.py:fit page", error)
        return
    viewpixel.fit(view)


def turn_trimetric(feat):
    """Show depth as soon as the extrusion panel opens. Keep oblique views."""
    if not _looks_flat(feat):
        return
    try:
        from . import namedviews
        view = Gui.ActiveDocument.ActiveView
        # Standard-view commands can be disabled while the task is active.
        view.stopAnimating()
        from pivy import coin
        from . import camanim
        cam = view.getCameraNode()
        state = camanim._state(cam)
        focus = camanim._focal_point(state)
        rotation = namedviews.standard_rotation("Trimetric", feat.Document)
        direction = rotation.multVec(App.Vector(0, 0, -1))
        cam.orientation.setValue(coin.SbRotation(*rotation.Q))
        cam.position.setValue(*[p - state["focal"] * v for p, v in zip(focus, direction)])
        if not _profile_in_view(feat):
            # fitAll runs a nested event loop while the panel is being
            # built. Use the known bounds for a first pad or a cut on one body.
            cut = (feat.TypeId == "PartDesign::Pocket" and feat.BaseFeature is not None
                   and len(feat.Document.findObjects("PartDesign::Body")) == 1)
            if ((cut or (feat.TypeId == "PartDesign::Pad" and feat.BaseFeature is None))
                    and hasattr(cam, "height") and not feat.Shape.isNull()):
                _frame_depth(feat, opening_cut=cut)
                if _profile_in_view(feat):
                    return
            _fit(view)
    except Exception as error:
        _fw_log("extrudepm.py:trimetric", error)
        from . import newdoc
        newdoc._trimetric()


def install(view):
    feat = _edited()
    try:
        from . import configedits          # a depth typed here goes into the shown configuration's cell
        configedits.install()
        configedits.arm(view, feat)
    except Exception as _fw_err:
        _fw_log("extrudepm.py:configedits", _fw_err)
    if feat is not None and feat.TypeId in ("PartDesign::Revolution", "PartDesign::Groove"):
        from . import revolvepm
        revolvepm.install(view)
        return
    if feat is not None and feat.TypeId.startswith(("PartDesign::AdditivePipe", "PartDesign::SubtractivePipe",
                                                    "PartDesign::AdditiveLoft", "PartDesign::SubtractiveLoft")):
        from . import sweeploftpm
        sweeploftpm.install(view)
        return
    if feat is None or feat.TypeId not in TYPES:
        return
    try:
        from . import featuremenu
        featuremenu.install()       # SolidWorks' right-click menu while the panel is open
    except Exception as _fw_err:
        _fw_log("extrudepm.py:951", _fw_err)
    end = view.findChild(QtWidgets.QComboBox, "SWStyle_EndCondition")
    length = view.findChild(QtWidgets.QAbstractSpinBox, "lengthEdit")
    if length is None or length.property(DONE):
        return
    length.setProperty(DONE, True)
    try:
        from . import pmfields
        pmfields.watch_axes()
        if pmfields.repair_axis(feat):
            feat.Document.recompute()
    except Exception as _fw_err:
        _fw_log("extrudepm.py:963", _fw_err)
    turn_trimetric(feat)
    frame_profile(feat)
    if feat.TypeId == "PartDesign::Pad" and feat.BaseFeature is None:
        def depth_committed():
            QtCore.QTimer.singleShot(0, lambda: _frame_depth(feat))
        length.editingFinished.connect(depth_committed)
        QtCore.QTimer.singleShot(750, depth_committed)
    rows = []
    for n, (taper, label) in enumerate((("taperEdit", "labelTaperAngle"), ("taperEdit2", "labelTaperAngle2")), 1):
        t = view.findChild(QtWidgets.QAbstractSpinBox, taper)
        if t is not None:
            rows.append(DraftRow(view, t, view.findChild(QtWidgets.QLabel, label), n))
    rev = view.findChild(QtWidgets.QCheckBox, "checkBoxReversed")
    if rev is not None and end is not None:
        ReverseButton(view, rev, end)
    if feat.TypeId == "PartDesign::Pocket" and tuple(map(int, App.Version()[:2])) >= (26, 3):
        # The native through-all tool extends far beyond the body. Display
        # the actual result and the clipped removed volume from pmpreview.
        final = view.findChild(QtWidgets.QCheckBox, "showFinalCheckBox")
        overlay = view.findChild(QtWidgets.QCheckBox, "showTransparentPreviewCheckBox")
        if final is not None and overlay is not None:
            final.setChecked(True)
            overlay.setChecked(False)
    _hide_native_extras(view)
    _arrows.append(Arrows(view, length, rows))
    try:
        from . import linkthick         # sheet metal: Link to thickness (Mod/FreeWorks PMLinkThickness)
        linkthick.install(view, feat)
    except Exception as _fw_err:
        _fw_log("extrudepm.py:linkthick", _fw_err)
    # Finish the rows in this refresh after Merge result and Thin Feature,
    # before pmlayout sizes and aligns the selection box. Keep a fallback
    # for panels installed outside the normal header refresh.
    length.setProperty("fwArrangeExtrusion", True)
    QtCore.QTimer.singleShot(0, lambda: finish_rows(view))
    QtCore.QTimer.singleShot(400, lambda: arrange(view))
