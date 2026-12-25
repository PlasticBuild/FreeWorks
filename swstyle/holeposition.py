# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Hole Wizard Positions tab, kept in the pane while the hole points are placed.

In SolidWorks the Hole Specification PropertyManager stays in the left pane on its Positions tab
while the points go on the face: the Type / Positions tabs, a message, and the green check that
makes the holes (no Exit Sketch). FreeCAD's hole needs a sketch of points, so holewizard.py opens
one with the Point tool; this page rides along in the pane (sketchtoolpm's host):
- OK (or the confirmation corner, or leaving the sketch) makes the holes from the Type tab's choices;
- the red cross (or Esc once no tool runs) drops the points and the sketch, no hole;
- the Type tab goes back to the Type page with the points kept; its Positions tab opens them again.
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

from . import viewpixel
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import sketchtoolpm
from .widgets import alive

Qt = QtCore.Qt
TITLE = "Hole Position"
SW_SETTING = "HolePositionsSW"      # Mod/FreeWorks: SOLIDWORKS' Positions tab look (shots 54, 54b)
SW_HEADER = "Hole Positions"
SW_BEFORE = ("Do one of the following to position the Holes:\n\n"
             " -Select the face for the hole or slot position.\n"
             " -To select an existing 2D sketch, click 2D Sketch.")
SW_BEFORE_3D = "-To create holes on multiple faces, click 3D Sketch."
SW_AFTER = ("Use the dimensions and other sketch tools to position the hole or slot.\n\n"
            "Click on the 'Type' tab to define the hole or slot specification and size.")


# SOLIDWORKS 2024 read 84 (sw-84-hole-preview.jpg, view normal to the face): a placed hole is a flat olive
# see-through disc (118,129,113 over the 133,155,178 face) with a thin yellow rim (221,241,32).
# Mod/FreeWorks HolePreviewSW (default on); off = the darker fill and gold rim before.
SW_FILL = (0.40, 0.40, 0.19)
SW_FILL_TRANSPARENCY = 0.5
SW_RIM = (0.87, 0.95, 0.13)


def preview_sw():
    try:
        from . import paths
        return paths.params().GetBool("HolePreviewSW", True)
    except Exception:
        return True


def positions_sw():
    """SOLIDWORKS' Positions tab: "Hole Positions", its words in the yellow message box, tab icons."""
    try:
        from . import paths
        return paths.params().GetBool(SW_SETTING, True)
    except Exception:
        return True


def message_box(parent):
    """An empty pale yellow message box (propertymanager's swMessage="info" look) and its layout."""
    box = QtWidgets.QFrame(parent)
    box.setObjectName("SWHolePositionsMessageBox")
    box.setProperty("swMessage", "info")
    box.setAttribute(QtCore.Qt.WA_StyledBackground, True)
    # its own sheet too: the sketch's Hole Position page is not under the feature pages' sheet
    box.setStyleSheet("QFrame#SWHolePositionsMessageBox { background: #fafd88; border: 1px solid #fafd88; }"
                      " QFrame#SWHolePositionsMessageBox QLabel { color: #000000; background: transparent; }")
    lay = QtWidgets.QVBoxLayout(box)
    lay.setContentsMargins(6, 6, 6, 6)
    lay.setSpacing(8)
    return box, lay


def _diameters(spec):
    if spec.get("diameters"):               # a feature with sizes of its own (Advanced Hole)
        return sorted(spec["diameters"])
    from . import holespec
    bore, head = holespec.hole_sizes(spec)[:2]
    if spec.get("custom") and spec.get("cdia"):
        if spec["kind"] == "Hole":
            bore = head = float(spec["cdia"])
        elif spec["kind"] in ("Counterbore", "Countersink"):
            head = float(spec["cdia"])
    if spec.get("near"):
        head = max(head, float(spec.get("near_dia") or 0.0))
    return sorted({d for d in (bore, head) if d > 0})


def _plane(sketch):
    from . import holespec
    return holespec._plane(sketch)


class _Rings:
    """Non-selectable outlines in the active sketch plane. No document features."""

    def __init__(self, sketch, spec):
        import math
        from pivy import coin
        from . import camanim
        self.previous = None
        self._marker = self._edge = None
        self._selecting = False
        self.cursor = self.shift = None
        self.node = None
        self.plane = _plane(sketch)
        self.circles = [[(d / 2 * math.cos(i * math.pi / 32), d / 2 * math.sin(i * math.pi / 32))
                        for i in range(65)] for d in _diameters(spec)]
        view = Gui.activeDocument().activeView()
        self.scene = view.getSceneGraph()
        view.stopAnimating()
        cam = view.getCameraNode()
        state = camanim._state(cam)
        focus = camanim._focal_point(state)
        rotation = self.plane.Rotation
        direction = rotation.multVec(App.Vector(0, 0, -1))
        cam.orientation.setValue(coin.SbRotation(*rotation.Q))
        cam.position.setValue(*[p - state["focal"] * v for p, v in zip(focus, direction)])

    def hide_cursor(self):
        if self.cursor is not None:
            if self.scene.findChild(self.cursor) >= 0:
                self.scene.removeChild(self.cursor)
            self.cursor = self.shift = None

    def move_cursor(self, pos):
        """Translate one reusable outline to the same snapped point that a click places."""
        if not self.circles:
            return
        if self.cursor is None:
            from pivy import coin
            self.shift = coin.SoTranslation()
            self.cursor = self._draw([(0, 0)], self.shift)
        delta = self.plane.Rotation.multVec(App.Vector(pos[0], pos[1], 0))
        self.shift.translation.setValue(delta.x, delta.y, delta.z)

    def clear(self):
        self.hide_cursor()
        self._remove_fixed()

    def selecting(self, on):
        self._selecting = on
        if self._marker is not None:
            self._marker.whichChild = 0 if on else -1
        if self._edge is not None:
            # SOLIDWORKS draws the hole preview the same whether or not its points are being placed (read 84)
            self._edge.rgb.setValue(*(SW_RIM if preview_sw() else ((1., .94, .1) if on else (.72, .73, .28))))

    def _remove_fixed(self):
        self._marker = self._edge = None
        if self.node is not None:
            if self.scene.findChild(self.node) >= 0:
                self.scene.removeChild(self.node)
            self.node = None

    def refresh(self, sketch, centers=None):
        if centers is None:
            centers = _centers(sketch)
        if centers == self.previous:
            return
        self._remove_fixed()
        self.previous = centers
        if not centers or not self.circles:
            return
        self.node = self._draw(centers)

    def _draw(self, centers, translation=None):
        from pivy import coin
        # Share one set of rotated rings. Each center needs only a translation.
        coords = [tuple(self.plane.Rotation.multVec(App.Vector(dx, dy, 0)))
                  for ring in self.circles for dx, dy in ring]
        root = coin.SoSeparator()
        if translation is not None:
            root.addChild(translation)
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        depth = coin.SoDepthBuffer()
        depth.test = False
        depth.write = False
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        sw = preview_sw()
        color = coin.SoBaseColor()
        color.rgb.setValue(*(SW_RIM if sw else (1, 0.88, 0.09)))
        style = coin.SoDrawStyle()
        style.lineWidth = 1.5 if sw else 2.0
        points = coin.SoCoordinate3()
        points.point.setValues(0, len(coords), coords)
        lines = coin.SoLineSet()
        count = len(self.circles)
        lines.numVertices.setValues(0, count, [65] * count)
        for child in (pick, depth, light):
            root.addChild(child)
        copies = coin.SoMultipleCopy()
        matrices = []
        for x, y in centers:
            center = self.plane.multVec(App.Vector(x, y, 0))
            m = coin.SbMatrix()
            m.setTranslate(coin.SbVec3f(*center))
            matrices.append(m)
        copies.matrix.setValues(0, len(matrices), matrices)
        root.addChild(copies)
        copies.addChild(points)
        if translation is None:
            self._edge = color
            fill = coin.SoSeparator()
            mat = coin.SoMaterial()
            mat.diffuseColor.setValue(*(SW_FILL if sw else (.14, .2, .07)))
            mat.transparency.setValue(SW_FILL_TRANSPARENCY if sw else .66)
            face = coin.SoFaceSet()
            face.startIndex = (count - 1) * 65
            face.numVertices.set1Value(0, 64)
            # Delayed transparency can replay all copies once per face. Blend immediately.
            blend = coin.SoTransparencyType()
            blend.value = coin.SoTransparencyType.BLEND
            fill.addChild(blend)
            fill.addChild(mat)
            fill.addChild(face)
            copies.addChild(fill)
        for child in (color, style, lines):
            copies.addChild(child)
        if translation is None:
            # In selection mode each center gets its own high-contrast pick marker.
            dot = coin.SoSeparator()
            paint = coin.SoBaseColor()
            paint.rgb.setValue(1., .14, .86)
            marker = coin.SoDrawStyle()
            marker.pointSize = 6.
            origin = coin.SoCoordinate3()
            origin.point.set1Value(0, coin.SbVec3f(0., 0., 0.))
            for child in (paint, marker, origin, coin.SoPointSet()):
                dot.addChild(child)
            self._marker = coin.SoSwitch()
            self._marker.addChild(dot)
            self.selecting(self._selecting)
            copies.addChild(self._marker)
        self.scene.addChild(root)
        return root


def _centers(sketch):
    from . import holewizard
    from . import sketchstart
    if ((sketchstart.positions(sketch) is not None or sketch.Name in holewizard._edits)
            and holewizard._targets.get(sketch.Name) is sketch):
        return [(p.x, p.y) for p in holewizard._position_plan(sketch, options=holewizard.choices(sketch))[0]]
    import Part
    return [(g.X, g.Y) if isinstance(g, Part.Point) else (g.Center.x, g.Center.y)
            for i, g in enumerate(sketch.Geometry)
            if isinstance(g, (Part.Point, Part.Circle)) and not sketch.getConstruction(i)]


def _resume(sketch, name, spec, rings):
    """Keep the preview during a nested sketch tool. Never take its page or reset the view."""
    from . import holewizard
    from .fwsketch import toolbase
    try:
        if holewizard._specs.get(name) is spec and holewizard._editing() is sketch:
            current = sketchtoolpm.current()
            if not isinstance(current, HolePositionPage):
                if current is None and toolbase.active() is None and not (
                        QtWidgets.QApplication.activeModalWidget() or QtWidgets.QApplication.activePopupWidget()):
                    open_for(sketch, spec, rings)
                    return
                if rings is not None:
                    rings.refresh(sketch)
                QtCore.QTimer.singleShot(230, lambda: _resume(sketch, name, spec, rings))
                return
    except Exception as error:
        _fw_log("Hole Position resume", error)
    if rings is not None:
        rings.clear()


class HolePositionPage(sketchtoolpm.ToolPage):
    TITLE = TITLE
    ICON = "FEATURES_HOLE_WIZARD"
    PIXMAP = "PartDesign_Hole"
    TOOL_IS_PAGE = True     # pkg239: the Point tool runs for the whole tab; Enter is still the page's OK
    HOSTS_TOOLS = ("FreeWorks_Point",)     # hwpos-01: FreeWorks' Point tool runs inside this page (nativepms fix301)

    def __init__(self, sketch, spec, rings=None):
        self._preview = None
        from . import holewizard
        self.spec = spec
        self.options = holewizard.choices(sketch)
        self._wizard_ticket = holewizard._tickets.get(sketch.Name)
        self._viewport = None
        self._listed = ()
        self.done = False
        super().__init__(sketch)
        self.setProperty("swstyle_pm_title", TITLE)
        self.cancel.clicked.disconnect()
        self.cancel.clicked.connect(self.cancel_holes)
        self.watch = QtCore.QTimer(self)
        self.watch.setInterval(300)
        from .holespec import _PreviewWatch
        self._changes = _PreviewWatch()
        self.destroyed.connect(self._changes.close)
        self.watch.timeout.connect(self._poll)
        self.watch.start()
        try:
            from . import holespec
            if spec.get("kind") in holespec.KINDS or spec.get("diameters"):
                self._preview = rings if rings is not None else _Rings(sketch, spec)
                self._count()
        except Exception as error:
            _fw_log("Hole Positions preview", error)
        # SolidWorks 2022: placing a slot, Tab turns it 90 degrees clockwise (each press)
        self._tab_filter = None
        if spec.get("kind") in SLOTS:
            self._tab_filter = _SlotTab(self)
            QtWidgets.QApplication.instance().installEventFilter(self._tab_filter)

    def build(self):
        self.tabs = QtWidgets.QTabBar(self.body)
        self.tabs.setObjectName("SWHolePositionTabs")
        if positions_sw():
            try:
                from . import holespec
                self.tabs.addTab(holespec.type_icon(), "Type")
                self.tabs.addTab(holespec.positions_icon(), "Positions")
            except Exception as _fw_err:
                _fw_log("holeposition.py:tab-icons", _fw_err)
        if self.tabs.count() != 2:
            while self.tabs.count():
                self.tabs.removeTab(0)
            self.tabs.addTab("Type")
            self.tabs.addTab("Positions")
        self.tabs.setCurrentIndex(1)
        self.tabs.setExpanding(True)
        self.tabs.setDrawBase(False)
        self.tabs.currentChanged.connect(self._tab)
        holder = QtWidgets.QWidget(self.body)
        row = QtWidgets.QHBoxLayout(holder)
        row.setContentsMargins(8, 0, 8, 6)
        row.addWidget(self.tabs)
        self.column.addWidget(holder)
        sw = positions_sw()
        g = self.group(SW_HEADER if sw else "Hole Position")
        text = QtWidgets.QLabel(SW_AFTER if sw else (
                                "Click on the face for each hole. Dimensions and relations place the points "
                                "exactly; other sketch tools work here too.\nThe Type tab changes the hole."), g.body)
        text.setObjectName("SWHolePositionMessage")
        text.setWordWrap(True)
        if sw:
            box, box_lay = message_box(g.body)
            box_lay.addWidget(text)
            g.content.addWidget(box)
        else:
            g.content.addWidget(text)
        self.count_label = QtWidgets.QLabel("", g.body)
        self.count_label.setObjectName("SWHolePositionCount")
        g.content.addWidget(self.count_label)
        if self.options is not None:
            self._build_skip()
        self._count()

    def _build_skip(self):
        group = self.group("Instances To Skip")
        self.skip_box = QtWidgets.QListWidget(group.body)
        self.skip_box.setObjectName("SWHoleSkipPositions")
        self.skip_box.setFixedHeight(58)
        self.skip_box.setToolTip("Click here, then click a hole center to skip or restore it.")
        self.skip_box.viewport().installEventFilter(self)
        self.skip_box.itemDoubleClicked.connect(self._restore_skip)
        group.content.addWidget(self.skip_box)
        group = self.group("Sketch Options")
        self.regular = QtWidgets.QCheckBox("Create instances on sketch geometry", group.body)
        self.aux = QtWidgets.QCheckBox("Create instances on construction geometry", group.body)
        for box, value in ((self.regular, self.options.normal), (self.aux, self.options.construction)):
            box.setChecked(value)
            box.toggled.connect(self._options_changed)
            group.content.addWidget(box)

    def _options_changed(self):
        self.options.normal = self.regular.isChecked()
        self.options.construction = self.aux.isChecked()
        self._count()

    def _show_skipped(self):
        rows = tuple((i, key) for i, (key, p) in enumerate(self.options.rows, 1)
                     if key in self.options.skipped) if self.options.skipped else ()
        if rows == self._listed:
            return
        self._listed = rows
        self.skip_box.clear()
        for i, key in rows:
            self.skip_box.addItem("(%d, 1)" % i)

    def _restore_skip(self, item):
        row = self.skip_box.row(item)
        if 0 <= row < len(self._listed):
            self.options.skipped.discard(self._listed[row][1])
            self._count()

    def _start_skip(self):
        if self._viewport is not None or sketchtoolpm.current() is not self:
            return
        from .fwsketch import toolbase
        tool = toolbase.active()
        if tool is not None and getattr(tool, "sketch", None) is self.sketch:
            tool.end()
        self._viewport = Gui.activeDocument().activeView().graphicsView().viewport()
        self._viewport.installEventFilter(self)
        if self._preview is not None:
            self._preview.selecting(True)
        self.skip_box.setStyleSheet("QListWidget { border: 2px solid #3798dd; }")
        self.show_note("Click a center to skip or restore it. Esc ends selection.")

    def _end_skip(self):
        if self._viewport is not None:
            if alive(self._viewport):
                self._viewport.removeEventFilter(self)
            self._viewport = None
            if self._preview is not None:
                self._preview.selecting(False)
            if alive(self.skip_box):
                self.skip_box.setStyleSheet("")
                self.show_note("")

    def _pick_skip(self, at):
        from . import holewizard
        view = Gui.activeDocument().activeView()
        plane = _plane(self.sketch)
        vp = self._viewport
        scale = vp.devicePixelRatioF()
        best, radius2 = None, 12 ** 2
        holewizard._position_plan(self.sketch, options=self.options)
        for key, p in self.options.rows:
            x, y = viewpixel.on_screen(view, plane.multVec(p))
            d2 = (x / scale - at.x()) ** 2 + (vp.height() - y / scale - at.y()) ** 2
            if d2 <= radius2:
                best, radius2 = key, d2
        if best is not None:
            self.options.skipped.symmetric_difference_update((best,))
            self._count()

    def eventFilter(self, obj, event):
        try:
            kind = event.type()
            if obj is self._viewport:
                if kind in (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress) and event.key() == Qt.Key_Escape:
                    if kind == QtCore.QEvent.KeyPress:
                        self._end_skip()
                    event.accept()
                    return True
                if kind in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease,
                            QtCore.QEvent.MouseButtonDblClick) and event.button() == Qt.LeftButton:
                    if kind == QtCore.QEvent.MouseButtonPress:
                        self._pick_skip(event.pos())
                    return True
            elif kind == QtCore.QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                if obj is self.skip_box.viewport():
                    self._start_skip()
        except Exception as error:
            _fw_log("Hole Position skip", error)
        return False

    def points(self):
        try:
            return len(_centers(self.sketch))
        except Exception:
            return 0

    def _poll(self):
        # Explicit placement, skip and option changes still call _count.
        # Avoid reading the entire sketch on every idle timer tick.
        if self._changes.snapshot is None:
            self._count()

    def _count(self):
        if not alive(self) or not hasattr(self, "count_label"):
            return
        try:
            centers = _centers(self.sketch)
            # build() runs before the timer and its observer are installed.
            changes = getattr(self, "_changes", None)
            if changes is not None:
                changes.snapshot = True
        except Exception:
            return
        if self.options is not None:
            self._show_skipped()
        n = len(centers)
        text = "Holes: %d" % n if n else "No hole placed yet."
        if self.spec.get("kind") in SLOTS:
            text += "\nSlot angle: %g\u00b0 (Tab turns it 90\u00b0 clockwise)" % slot_angle(self.spec)
        self.count_label.setText(text)
        if self._preview is not None:
            try:
                self._preview.refresh(self.sketch, centers)
            except Exception as error:
                _fw_log("Hole Positions update", error)
                self._remove_preview()

    def _remove_preview(self):
        rings, self._preview = self._preview, None
        if rings is not None:
            rings.clear()

    def turn_slot(self):
        self.spec["slot_angle"] = (slot_angle(self.spec) - 90.0) % 360.0
        self._count()

    # ----------------------------------------------------------------- the three ways out
    def finish(self):
        self.done = True

    def accept(self):
        """The green check: the holes are made (holewizard makes them as the sketch closes)."""
        from . import holewizard
        if (self.options is not None and (self.sketch.GeometryCount or self.sketch.Name in holewizard._edits)
                and not self.points()):
            self.show_note("Select at least one hole position.", True)
            return
        self.done = True
        sketch = self.sketch
        super().accept()
        QtCore.QTimer.singleShot(0, lambda: _accept_positions(sketch))

    def leave(self):
        self.done = True
        super().leave()

    def reject(self):
        """The host closes the page for another tool's page, or Esc: only Esc drops the holes."""
        if self.done:
            return super().reject()
        self.yield_to_tool(check_escape=True)

    def yield_to_tool(self, check_escape=False):
        self.done = True
        sketch, spec, doc = self.sketch, self.spec, self.doc
        ticket = self._wizard_ticket
        name = sketch.Name
        rings, self._preview = self._preview, None
        if rings is not None:
            rings.hide_cursor()
            rings.selecting(False)
        sketchtoolpm.close(self)

        def after():
            if check_escape and sketchtoolpm.current() is None:
                if rings is not None:
                    rings.clear()
                _cancel(doc, name, sketch, ticket, slip=True)
                return
            _resume(sketch, name, spec, rings)
        QtCore.QTimer.singleShot(0, after)

    def cancel_holes(self):
        self.done = True
        doc, name, sketch = self.doc, self.sketch.Name, self.sketch
        sketchtoolpm.close(self)
        ticket = self._wizard_ticket
        QtCore.QTimer.singleShot(0, lambda: _cancel(doc, name, sketch, ticket))

    def _tab(self, index):
        if index != 0:
            return
        self.done = True
        doc, name, spec, sketch = self.doc, self.sketch.Name, self.spec, self.sketch
        sketchtoolpm.close(self)
        ticket = self._wizard_ticket
        QtCore.QTimer.singleShot(0, lambda: _back_to_type(doc, name, spec, sketch, ticket))

    def closing(self):
        self._end_skip()
        self._remove_preview()
        try:
            self.watch.stop()
            self._changes.close()
        except Exception as _fw_err:
            _fw_log("holeposition.py:150", _fw_err)
        if getattr(self, "_tab_filter", None) is not None:
            try:
                QtWidgets.QApplication.instance().removeEventFilter(self._tab_filter)
            except Exception as _fw_err:
                _fw_log("holeposition.py:155", _fw_err)
            self._tab_filter = None


SLOTS = ("Counterbore Slot", "Countersink Slot", "Slot")


def slot_angle(spec):
    try:
        return float(spec.get("slot_angle") or 0.0) % 360.0
    except Exception:
        return 0.0


def turns_slot(obj, event):
    """A Tab in the graphics area, not one in a typed box or in a dialog of its own."""
    if event.type() != QtCore.QEvent.KeyPress or event.key() != QtCore.Qt.Key_Tab \
            or event.modifiers() & (QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier):
        return False
    typed = (QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox, QtWidgets.QTextEdit,
             QtWidgets.QPlainTextEdit, QtWidgets.QComboBox)
    if isinstance(obj, typed) or isinstance(QtWidgets.QApplication.focusWidget(), typed):
        return False
    return not isinstance(obj, QtWidgets.QWidget) or obj.window() is Gui.getMainWindow()


class _SlotTab(QtCore.QObject):
    """Tab in the graphics area while slots are placed: the slot turns 90 degrees clockwise. Tab in a
    typed box (the point's X/Y fields, the pane) keeps its own meaning."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def eventFilter(self, obj, event):
        try:
            if not turns_slot(obj, event) or not alive(self.page):
                return False
            self.page.turn_slot()
            return True
        except Exception:
            return False


def _accept_positions(sketch):
    """Keep the current Positions view when the user accepts the holes."""
    from . import camanim, holewizard
    if holewizard._editing() is not sketch:
        return
    doc = Gui.ActiveDocument
    try:
        view = doc.activeView()
        state = camanim._state(view.getCameraNode())
    except Exception:
        _leave_sketch()
        return
    _leave_sketch()
    try:
        if Gui.ActiveDocument is doc and doc.getInEdit() is None:
            current = doc.activeView()
            if current.getCameraNode() == view.getCameraNode():
                current.stopAnimating()
                camanim._apply(current.getCameraNode(), state)
    except Exception as error:
        _fw_log("holeposition.accept_view", error)


def _leave_sketch():
    try:
        gdoc = Gui.ActiveDocument
        if gdoc is not None and gdoc.getInEdit() is not None:
            gdoc.resetEdit()
    except Exception as _fw_err:
        _fw_log("holeposition.py:202", _fw_err)


def _current_target(doc, name, sketch):
    # The page can close before its queued action runs. A document or
    # object with the same name may already belong to another edit.
    from . import holewizard
    try:
        return (doc is not None and App.ActiveDocument is doc
                and doc.getObject(name) is sketch
                and holewizard._targets.get(name, sketch) is sketch)
    except (ReferenceError, RuntimeError, AttributeError):
        return False


def _cancel(doc, name, sketch, ticket=None, slip=False):
    """slip: by Esc. What was placed can come back with one Redo."""
    from . import holewizard
    if ticket is None or holewizard._tickets.get(name) is not ticket:
        return
    if not _current_target(doc, name, sketch) or holewizard._targets.get(name) is not sketch:
        return
    editing = holewizard._editing()
    if editing is not None and editing is not sketch:
        return
    edit = holewizard._edits.get(name)
    if edit is not None:
        holewizard.forget(name, sketch, keep_positions=True)
        if editing is sketch:
            _leave_sketch()
        slip = slip and edit.moved()
        edit.cancel(slip)
        if slip:
            _say_redo(doc)
        return
    holewizard.forget(name, sketch, keep_positions=True)
    if editing is sketch:
        _leave_sketch()
    slip = slip and bool(sketch.Geometry)
    give_up(doc, name, sketch, slip)
    if slip:
        _say_redo(doc)


def _say_redo(doc):
    """After Esc: where the hole centers are. Once the view has turned back, which writes its own line."""
    def say():
        try:
            if doc in App.listDocuments().values() and doc.RedoCount and not Gui.Control.activeDialog():
                Gui.getMainWindow().statusBar().showMessage("Canceled. Redo (Ctrl+Y) brings the hole centers back.", 8000)
        except Exception as _fw_err:
            _fw_log("holeposition.py:say-redo", _fw_err)
    QtCore.QTimer.singleShot(1200, say)


def give_up(doc, name, sketch, slip=False):
    """Cancel, on the Positions tab or back on the Type tab: the hole's new sketch goes, a sketch picked first is as it was."""
    from . import holespec, holewizard, sketchstart
    start = holewizard._start.pop(doc.Name, None)
    entry = sketchstart.positions(sketch)
    if (start is not None and _current_target(doc, name, sketch) and holewizard._editing() is None
            and name not in holewizard._targets):
        start.cancel(holespec._body_of(sketch), slip)
    if (entry is not None and _current_target(doc, name, sketch) and not doc.HasPendingTransaction
            and holewizard._editing() is None and name not in holewizard._targets):
        try:
            if sketchstart.positions(sketch, release=True) is entry:
                if not sketchstart.discard(entry[1], positions=True):
                    App.Console.PrintWarning("FreeCAD: the hole sketch was kept. Review it before saving.\n")
        except Exception as _fw_err:
            _fw_log("holeposition.py:219", _fw_err)
    try:
        Gui.getMainWindow().statusBar().showMessage("Hole Wizard canceled.", 3000)
    except Exception as _fw_err:
        _fw_log("holeposition.py:223", _fw_err)


def _back_to_type(doc, name, spec, sketch, ticket=None):
    """Type tab: the points stay in their sketch; the Type page opens with it, and its Positions tab
    opens the same sketch again (holespec's 'sketch picked first' way)."""
    from . import holespec, holewizard, sketchstart
    if not _current_target(doc, name, sketch) or holewizard._editing() is not sketch:
        return
    if ticket is None or holewizard._tickets.get(name) is not ticket or holewizard._targets.get(name) is not sketch:
        return
    options = holewizard._choices.get(name)
    edit = holewizard._edits.get(name)
    holewizard.forget(name, sketch, keep_positions=True)
    _leave_sketch()
    if not _current_target(doc, name, sketch) or holewizard._editing() is not None:
        return
    if edit is not None:
        edit.back(spec, options)
        return
    body = holespec._body_of(sketch)
    if body is None:
        return
    try:
        if spec:
            holespec.remember(dict(spec))
    except Exception as _fw_err:
        _fw_log("holeposition.py:241", _fw_err)
    panel = holespec.show(body, None, holewizard.start_on_face, sketch=sketch)
    panel.position_options, panel.start = options, holewizard._start.get(doc.Name)


def open_for(sketch, spec, rings=None):
    """The page for the Positions sketch just opened by holewizard.start_on_face."""
    if sketch is None or not App.GuiUp:
        return None
    page = HolePositionPage(sketch, spec, rings)
    if not sketchtoolpm.open_page(page):
        page.closing()
        page.deleteLater()
        return None
    return page
