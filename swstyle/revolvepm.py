# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Revolve / Cut-Revolve PropertyManager on FreeCAD's Revolution and Groove panels.

- Axis of Revolution comes first, as a pick box: light blue (SolidWorks 2024's active box) while
  it waits for a click, plain once it holds the axis ("Line4@Sketch"). Any line of the sketch, a model edge, an axis or a
  construction line picks it, tool first or pick first; no drop-down or "Select reference"
  step. A sketch with one centreline (construction line) takes it at once, as SolidWorks does.
  Clicking the box again waits for another axis.
- Reverse Direction is a button left of the end condition (FreeCAD: a check box further down).
- "Recompute on change" and FreeCAD's Preview box are hidden (SolidWorks always previews).
- Axis of Revolution is a box of its own above Direction 1 (FreeCAD: inside the one box).
- Direction 1's End Condition is SolidWorks' list: Blind, Up To Vertex, Up To Surface, Offset From
  Surface (a first turn to a local datum can use a native end cut, otherwise an arc offset), Mid Plane
  (FreeCAD: Blind, Through All, Up To Next, Up To Surface, Two Directions + a Mid Plane box).
  Up To Vertex is a pick box: the angle to the picked vertex about the axis (FreeCAD has no such
  type). Up To Surface is a pick box over FreeCAD's Face button.
- Direction 2 is a check box box with its own angle (FreeCAD: the Two Directions type).
- Cut-Revolve: Flip side to cut under the angle (SolidWorks 2024; flipside.py).
- FreeCAD 26.3+ (native sides, Mod/FreeWorks NativeRevolveSides, on by default there): FreeCAD's
  own Sides list (One sided / Two sided / Symmetric) carries Direction 2 and Mid Plane, and its
  side 2 type carries Direction 2's Up To Surface, so that end stays linked to the face (before
  26.3 it is an angle worked out once). Direction 1 Up To Surface can then have a Direction 2,
  as in SolidWorks. Nothing changes on FreeCAD 1.1.x.

install(view) is idempotent; pmfields.install calls it on every refresh of the panel.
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
from weakref import WeakSet

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import axisside, cleansketch, extrudepm, otherbody, pmboxes, turnends
from . import pmfields

DONE = "freeworks_revolvepm"
TYPES = ("PartDesign::Revolution", "PartDesign::Groove")
SELECT_CONTEXT = "PartDesignGui::TaskRevolutionParameters"
SELECT_LABELS = ("Select reference…", "Select reference...", "Select reference")
_AXIS_BOXES = WeakSet()


def _alive(w):
    return extrudepm._alive(w)


def _profile(feature):
    try:
        profile = feature.Profile
        return profile[0] if isinstance(profile, (list, tuple)) else profile
    except (AttributeError, IndexError, RuntimeError):
        return None


def _sketch_reference_index(combo, feature):
    """The native row order for a sketch profile and a PartDesign Body in FreeCAD 1.1.4."""
    if feature is not None:
        try:
            sketch = _profile(feature)
            body = feature.getParentGeoFeatureGroup()
            if sketch.TypeId == "Sketcher::SketchObject" and body.TypeId == "PartDesign::Body":
                from . import revolveaxis
                index = 5 + len(revolveaxis.centerlines(sketch))   # V/H, construction lines, X/Y/Z, picker
                if index < combo.count():
                    return index
        except (AttributeError, RuntimeError, TypeError):
            pass
    return -1


def _translated_reference_index(combo):
    """Find the unique native picker when the feature has a different profile type."""
    labels = set(SELECT_LABELS)
    labels.update(QtCore.QCoreApplication.translate(SELECT_CONTEXT, label) for label in SELECT_LABELS)
    matches = [index for index in range(combo.count()) if combo.itemText(index) in labels]
    return matches[0] if len(matches) == 1 else -1


SWEEP_LIMIT = "The two revolution angles must add up to 360° or less."


def excessive_sweep(feature):
    """FreeCAD silently caps two blind angles at one full turn."""
    try:
        return (getattr(feature, "SideType", None) == "Two sides"
                and feature.Type == "Angle" and feature.Type2 == "Angle"
                and feature.Angle.Value + feature.Angle2.Value > 360.0 + 1e-9)
    except (AttributeError, ReferenceError, RuntimeError):
        return False


def missing_end(feature):
    """Validate only the pick boxes for this edit, even in collapsed groups."""
    for axis in tuple(_AXIS_BOXES):
        fields = getattr(axis, "fields", None)
        if (fields is not None and axis.feature == feature and _alive(axis.combo)
                and _alive(fields.end)):
            return fields.missing_end()
    return None


def waiting_for_axis(feature):
    """Report picker state only for the controller of the active edited feature."""
    return any(box.feature == feature and _alive(box.box) and box.box.isVisible() and
               _alive(box.combo) and box.is_select()
               for box in tuple(_AXIS_BOXES))


def _sketch_axis_name(obj, sub):
    """The sketch's name of the axis obj's sub is. With Thin Feature, From, Selected Contours or Flip side to cut on,
    the profile is a helper object made from the sketch, and its own axis stands for the sketch's centreline."""
    from . import contours, flipside
    if contours.is_helper(obj):
        return obj.AxisRef if sub == "V_Axis" and getattr(obj, "AxisRef", "") else sub
    if sub in ("Axis", "Axis0") and flipside.AXIS in obj.PropertiesList:
        return obj.getPropertyByName(flipside.AXIS) or sub
    return sub


def _own_sketch(feature):
    """The person's sketch: the profile, or what the helper object that is the profile was made from."""
    from . import contours, flipside
    profile = _profile(feature)
    if contours.is_helper(profile):
        return profile.Sketch
    if flipside.PROP in profile.PropertiesList:
        return profile.getPropertyByName(flipside.PROP)
    return profile


def _construction(text, feature):
    """"Construction line 2" -> "Line6@Sketch": the sketch's second construction line."""
    try:
        n = int(text.split()[-1])
        sketch = _own_sketch(feature)
        count = 0
        for i, geo in enumerate(sketch.Geometry):
            if sketch.getConstruction(i) and "Line" in type(geo).__name__:
                count += 1
                if count == n:
                    return "Line%d@%s" % (i + 1, sketch.Label)
    except Exception as _fw_err:
        _fw_log("revolvepm.py:69", _fw_err)
    return text


def sw_name(text, feature=None):
    """The combo's text as SolidWorks names it: "Sketch:Edge4" -> "Line3@Sketch1"."""
    if text.lower().startswith("construction line") and feature is not None:
        return _construction(text, feature)
    if ":" not in text:
        return text
    name, sub = text.split(":", 1)              # FreeCAD writes the object's internal name, not its label
    doc = feature.Document if feature is not None else App.ActiveDocument
    obj = doc.getObject(name) if doc is not None else None
    if obj is None and doc is not None:
        obj = next(iter(doc.getObjectsByLabel(name)), None)
    label = obj.Label if obj is not None else name
    if not sub.startswith("Edge"):
        return "%s@%s" % (sub, label)
    n = sub[4:]
    if obj is not None and obj.TypeId == "Sketcher::SketchObject" and n.isdigit():
        from . import pmboxes                   # EdgeN counts the shape's edges, not the sketch's entities
        entity = pmboxes.sketch_entity(obj, int(n))
        if entity:
            return "%s@%s" % (entity, label)
    return "Edge<%s>@%s" % (n, label)


def _axis_label(feature, text):
    try:
        axis = feature.ReferenceAxis if feature is not None else None
    except (AttributeError, RuntimeError):
        axis = None
    if axis and axis[0] and axis[0].isDerivedFrom("Part::Part2DObject") and len(axis[1]) == 1:
        sub = axis[1][0]
        sub = _sketch_axis_name(axis[0], sub)
        labels = {"V_Axis": "Vertical sketch axis", "H_Axis": "Horizontal sketch axis"}
        if sub in labels:
            return QtCore.QCoreApplication.translate("QObject", labels[sub])
        if sub == "Axis" or (sub.startswith("Axis") and sub[4:].isdigit()):
            number = 1 if sub == "Axis" else int(sub[4:]) + 1
            return _construction("Construction line %d" % number, feature)
    return sw_name(text, feature)


_QUIET = {"owner": None, "was": None}
_QUIET_NAMES = ("ReportOutput", "NotificationAreaObserver", "StatusBar")


def _quiet(owner, on):
    """revquiet-1127 (GitHub #4): while the Axis of Revolution box waits for a pick, FreeCAD still computes the
    feature about the sketch's vertical axis on every change, and each compute put "Revolve axis intersects the
    sketch" in the Report view and the notification area (4 and 5 times in the reporter's shots). SolidWorks shows
    nothing until the axis is picked, so errors stay out of those three while it waits (the log file keeps them)."""
    try:
        if on and _QUIET["owner"] is None:
            _QUIET["was"] = [(n, App.Console.GetStatus(n, "Err")) for n in _QUIET_NAMES]
            for n, was in _QUIET["was"]:
                if was:
                    App.Console.SetStatus(n, "Err", False)
            _QUIET["owner"] = owner
        elif not on and _QUIET["owner"] is owner:
            for n, was in _QUIET["was"] or ():
                if was:
                    App.Console.SetStatus(n, "Err", True)
            _QUIET.update(owner=None, was=None)
    except Exception as _fw_err:
        _fw_log("revolvepm.py:quiet", _fw_err)


def _quiet_release(*_args):
    """The panel is gone (its widgets deleted with it): errors are shown again whoever held them."""
    owner = _QUIET["owner"]
    if owner is not None:
        _quiet(owner, False)


class AxisBox(QtCore.QObject):
    """The Axis of Revolution pick box over FreeCAD's hidden axis drop-down."""

    def __init__(self, view, combo, label, fresh, feature=None):
        super().__init__(combo)
        self.view, self.combo = view, combo
        self.feature = feature
        self._axis_profile = _profile(feature)
        self._axis_row = _sketch_reference_index(combo, feature)
        self.waiting = False
        self._axis_generation = 0
        self.combo.currentIndexChanged.connect(self._selection_changed)
        self.combo.destroyed.connect(_quiet_release)     # revquiet-1127
        panel = combo.parentWidget()
        self.title = QtWidgets.QLabel("Axis of Revolution", panel)
        self.title.setObjectName("SWStyle_AxisTitle")
        font = self.title.font()
        font.setBold(True)
        self.title.setFont(font)
        self.box = QtWidgets.QListWidget(panel)
        self.box.setObjectName("SWStyle_AxisOfRevolution")
        self.box.setFixedHeight(26)
        self.box.setToolTip("Axis of Revolution: click a line, an edge or an axis")
        self.box.viewport().installEventFilter(self)
        from . import pmtakeover
        self._viewport = pmtakeover.view_widget()
        self._blocked_preview = None
        self.combo.destroyed.connect(lambda *_: self._preview_pickable(True))
        self._press = None
        if self._viewport is not None:
            self._viewport.installEventFilter(self)
        lay = panel.layout()
        if isinstance(lay, QtWidgets.QBoxLayout):
            lay.insertWidget(0, self.title)
            lay.insertWidget(1, self.box)
        combo.hide()
        if label is not None:
            label.hide()
        self.timer = QtCore.QTimer(self)
        from . import safetimer
        self.timer.timeout.connect(safetimer.calm(self.sync))
        self.timer.start(150)
        _AXIS_BOXES.add(self)

        # while a value is typed, so the next click on a line or axis still goes into it
        for name in ("revolveAngle", "revolveAngle2"):
            spin = view.findChild(QtWidgets.QAbstractSpinBox, name)
            if spin is not None:
                try:
                    spin.valueChanged.connect(lambda *_a: QtCore.QTimer.singleShot(0, self._rearm))
                except Exception as _fw_err:
                    _fw_log("revolvepm.py:rearm", _fw_err)
                spin.editingFinished.connect(lambda: QtCore.QTimer.singleShot(0, self._rearm))
        if fresh:
            QtCore.QTimer.singleShot(0, self.first)
        self.sync()

    def first(self):
        """A centreline in the sketch is the axis (SolidWorks); else wait for a click."""
        if not _alive(self.combo):
            return
        # Two sketch axes, exactly one construction line, three body axes.
        # With several candidates only the user knows which to revolve about.
        if self._native_axis_row() == 6:
            if self._choose(2):   # First native construction axis after V/H.
                generation = self._axis_generation
                QtCore.QTimer.singleShot(0, lambda: self._frame_profile(generation))
            return
        self.wait()
        self._frame_profile()

    def _frame_profile(self, generation=None):
        """Frame the sketch, or the whole turn when one centreline was selected."""
        try:
            auto = generation is not None
            if auto and (not _alive(self.combo) or self._axis_generation != generation
                         or self.combo.currentIndex() != 2):
                return
            feat = self.feature
            if (feat is None or feat.TypeId not in TYPES
                    or (feat.TypeId == "PartDesign::Revolution" and feat.BaseFeature is not None)
                    or extrudepm._edited() is not feat or (not auto and not self.is_select())):
                return
            from . import namedviews
            from pivy import coin
            view = Gui.ActiveDocument.ActiveView
            cam = view.getCameraNode()
            w, h = view.getSize()
            sk = _profile(feat)
            box = sk.Shape.BoundBox
            if auto and feat.isValid() and not feat.Shape.isNull():
                box.add(feat.Shape.BoundBox)
            if not hasattr(cam, "height") or min(w, h) <= 0 or not box.isValid():
                return
            place = App.Placement()
            parent = sk.getParentGeoFeatureGroup()
            while parent is not None:
                place = parent.Placement.multiply(place)
                parent = parent.getParentGeoFeatureGroup()
            center = place.multVec(box.Center)
            corners = [place.multVec(App.Vector(x, y, z))
                       for x in (box.XMin, box.XMax) for y in (box.YMin, box.YMax)
                       for z in (box.ZMin, box.ZMax)]
            if not extrudepm._looks_flat(feat):
                pixels = [viewpixel.on_screen(view, pt)[:2] for pt in corners]
                if all(0 <= x <= w and 0 <= y <= h for x, y in pixels):
                    return
            # Keep a useful oblique zoom above. When a cut needs reframing,
            # include the uncut stock so the line can be located on the part.
            if feat.TypeId == "PartDesign::Groove" and feat.BaseFeature is not None:
                stock = feat.BaseFeature.Shape.BoundBox
                if stock.isValid():
                    box.add(stock)
                    center = place.multVec(box.Center)
                    corners.extend(place.multVec(App.Vector(x, y, z))
                                   for x in (stock.XMin, stock.XMax)
                                   for y in (stock.YMin, stock.YMax)
                                   for z in (stock.ZMin, stock.ZMax))
            rotation = namedviews.standard_rotation("Trimetric", feat.Document)
            inverse = rotation.inverted()
            points = [inverse.multVec(pt - center) for pt in corners]
            extent = max(max(abs(pt.y) / h, abs(pt.x) / w) for pt in points) * viewpixel.across(w, h)
            if extent <= 1e-7:
                return
            direction = rotation.multVec(App.Vector(0, 0, -1))
            view.stopAnimating()
            cam.orientation.setValue(coin.SbRotation(*rotation.Q))
            cam.position.setValue(*tuple(center - direction * cam.focalDistance.getValue()))
            cam.height.setValue(2.65 * extent)
        except Exception as error:
            _fw_log("revolvepm.py:frame profile", error)

    def _native_axis_row(self):
        # Native axesInList is populated once in this edit and later appends custom references.
        if 0 <= self._axis_row < self.combo.count() and self._axis_profile == _profile(self.feature):
            return self._axis_row
        return -1

    def _select_index(self):
        row = self._native_axis_row()
        return row if row >= 0 else _translated_reference_index(self.combo)

    def is_select(self):
        index = self.combo.currentIndex()
        return index >= 0 and index == self._select_index()

    def _choose(self, index):
        if not _alive(self.combo):
            return False
        self.combo.setCurrentIndex(index)
        if not _alive(self.combo) or self.combo.currentIndex() != index:
            return False
        generation = getattr(self, "_axis_generation", 0)
        QtCore.QTimer.singleShot(0, lambda: self._activate(index, generation))
        return True

    def _selection_changed(self, _index):
        # Any real change, including away/back, invalidates older deferred callbacks.
        self._axis_generation = getattr(self, "_axis_generation", 0) + 1
        if hasattr(self, "_blocked_preview"):
            self._preview_pickable(not self.is_select())

    def _activate(self, index, generation):
        # Let first()/wait() return before FreeCAD's native activated handler runs.
        # A closing panel or a superseded selection must not emit a stale activation.
        if not _alive(self.combo) or generation != getattr(self, "_axis_generation", 0) \
                or self.combo.currentIndex() != index:
            return
        self.combo.activated.emit(index)

    def _rearm(self):
        """Still waiting for the axis after a value change: put FreeCAD back in picking."""
        if self.waiting and _alive(self.combo) and self.is_select():
            index = self.combo.currentIndex()
            generation = getattr(self, "_axis_generation", 0)
            QtCore.QTimer.singleShot(0, lambda: self._activate(index, generation))

    def wait(self):
        i = self._select_index()
        if i < 0:
            return
        if not self._choose(i):
            return
        self.waiting = True
        self.sync()

    def _preview(self, on):
        """SolidWorks shows no revolve until there is an axis: FreeCAD previews about the sketch's
        vertical axis meanwhile (tester run 4). The hidden "Show preview overlay" box is off while
        the axis box waits."""
        if getattr(self, "_previewing", None) == on:
            return
        box = self.view.findChild(QtWidgets.QCheckBox, "showTransparentPreviewCheckBox") if _alive(self.view) else None
        if box is None:
            return
        self._previewing = on
        if box.isChecked() != on:
            box.setChecked(on)

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if watched is self._viewport:
            kind = event.type()
            if kind not in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease):
                return False
            try:
                point = event.pos()
                pressed, self._press = self._press, None
                if (event.button() != QtCore.Qt.LeftButton or event.modifiers()
                        or not self.box.isVisible() or not self.is_select()):
                    return False
                if kind == QtCore.QEvent.MouseButtonPress:
                    candidate = self._edge_at(point)
                    if candidate is not None:
                        self._press = point, self._axis_generation, candidate
                        return True
                elif (pressed and (pressed[0] - point).manhattanLength() <= 3
                      and pressed[1] == self._axis_generation):
                    # Native release can take the transient Revolution edge
                    # instead of the coincident sketch edge and fail on its index.
                    QtCore.QTimer.singleShot(0, lambda: self._take_edge(*pressed[1:]))
                    return True
            except Exception as error:
                _fw_log("revolvepm.py:axis press", error)
            return False
        if event.type() == QtCore.QEvent.MouseButtonPress:
            try:
                self.wait()
            except Exception as _fw_err:
                _fw_log("revolvepm.py:192", _fw_err)
        return False

    def _take_edge(self, generation, candidate):
        try:
            if (not _alive(self.combo) or not _alive(self.box) or not self.box.isVisible()
                    or generation != self._axis_generation or not self.is_select()
                    or extrudepm._edited() is not self.feature):
                return
            sk, edge = candidate
            # Ending a typed angle can drop the native selection gate and
            # queue a rearm that would discard the first click. Arm now.
            self._activate(self._select_index(), generation)
            if (_alive(self.combo) and self._axis_generation == generation
                    and self.is_select() and _profile(self.feature) is sk):
                Gui.Selection.addSelection(sk.Document.Name, sk.Name, edge)
        except Exception as error:
            _fw_log("revolvepm.py:take axis", error)

    def _preview_pickable(self, on):
        # FreeCAD exposes the same sketch edge through the temporary result.
        # Hovering Edge4 through a three-edge cylinder then throws a native
        # shape index error. Suppress just that duplicate while choosing an axis.
        try:
            if on:
                vo, self._blocked_preview = self._blocked_preview, None
                if vo is not None:
                    vo.Selectable = True
            elif self._blocked_preview is None and self.feature is not None:
                vo = self.feature.ViewObject
                if vo.Selectable:
                    vo.Selectable = False
                    self._blocked_preview = vo
        except (AttributeError, RuntimeError, ReferenceError):
            pass  # A cancelled new feature may have already been removed.

    def _edge_at(self, point):
        """A shaded contour can hide a pickable sketch line at the same pixel."""
        try:
            if (not _alive(self.combo) or not _alive(self.box) or not self.box.isVisible()
                    or not self.is_select()
                    or extrudepm._edited() is not self.feature):
                return
            sk = _profile(self.feature)
            if sk is None or sk.TypeId != "Sketcher::SketchObject":
                return
            w = self._viewport
            view = Gui.ActiveDocument.ActiveView
            scale = w.devicePixelRatioF()
            x = round(point.x() * scale)
            y = round((w.height() - point.y()) * scale)
            candidates = set()
            # Probe two device pixels away only if the native hit list has no edge.
            for ring in (((0, 0),), ((-2, 0), (2, 0), (0, -2), (0, 2))):
                for dx, dy in ring:
                    hits = view.getObjectsInfo((x + dx, y + dy)) or ()
                    for hit in hits:
                        if hit.get("Object") == self.feature.Name:
                            continue
                        if hit.get("Object") != sk.Name:
                            break
                        sub = hit.get("Component", "")
                        if sub.startswith("Vertex"):
                            return
                        if sub.startswith("Edge") and sub[4:].isdigit():
                            candidates.add(sub)
                if candidates:
                    break
            if len(candidates) == 1:
                edge = candidates.pop()
                if sk.Shape.getElement(edge).Curve.TypeId == "Part::GeomLine":
                    return sk, edge
        except Exception as error:
            _fw_log("revolvepm.py:axis recovery", error)

    def sync(self):
        if not _alive(self.combo) or not _alive(self.box):
            self.timer.stop()
            _quiet(self, False)
            return
        self.waiting = self.is_select()
        _quiet(self, self.waiting)
        shown = "" if self.waiting else _axis_label(self.feature, self.combo.currentText())
        if self.box.count() != (1 if shown else 0) or (shown and self.box.item(0).text() != shown):
            self.box.clear()
            if shown:
                self.box.addItem(shown)
        hint = missing_end(self.feature) or (SWEEP_LIMIT if excessive_sweep(self.feature) else None)
        last = getattr(self, "_end_hint", None)
        if last and hint != last:
            from . import pmmessage
            label = pmmessage._banner(self.view, make=False)
            if label is not None and label.text() == last and not pmmessage.blocked(self.view):
                label.hide()
            bar = Gui.getMainWindow().statusBar()
            if bar.currentMessage() == last:
                bar.clearMessage()
        self._end_hint = hint
        # The native overlay only knows the covering half-turn. Show
        # the actual end cut via pmpreview instead of drawing both.
        trimmed = (getattr(self.feature, "SWNativeTrim", False)
                   and getattr(self.feature, "SWParallelOffset", False))
        self._preview(not trimmed and not self.waiting and not hint and self.feature.isValid()
                      and not axisside.text(self.feature))
        pmboxes.mark(self.box, self.waiting)
        if self.combo.isVisible():
            self.combo.hide()


SW_ITEMS = ["Blind", "Up To Vertex", "Up To Surface", "Offset From Surface", "Mid Plane"]
FC_MODE = {"Blind": "Blind", "Up To Vertex": "Blind", "Up To Surface": "Up To Surface",
           "Offset From Surface": "Blind", "Mid Plane": "Blind"}
OFFSET = "Offset From Surface"
TWO = "Two Directions"


def _row_of(layout, widget):
    """The layout under layout that holds widget, and its index there."""
    if layout is None:
        return None, -1
    i = layout.indexOf(widget)
    if i >= 0:
        return layout, i
    for k in range(layout.count()):
        found, j = _row_of(pmfields.sub_layout(layout, k), widget)
        if found is not None:
            return found, j
    return None, -1


def _grid_rows(grid, at_row, widgets):
    """FreeCAD 26.3's Revolve panel is one grid: put widgets on new full-width rows at at_row (the rows below move
    down). QGridLayout cannot insert a row, so its items are taken out and put back one row lower."""
    n = len(widgets)
    if n == 0:
        return
    cols = max(1, grid.columnCount())
    held = [grid.getItemPosition(k) for k in range(grid.count())]
    items = [grid.takeAt(0) for _k in range(grid.count())]
    for item, (r, c, rs, cs) in zip(items, held):
        nr = r + n if r >= at_row else r
        if item.widget() is not None:
            grid.addWidget(item.widget(), nr, c, rs, cs)
        elif item.layout() is not None:
            grid.addLayout(item.layout(), nr, c, rs, cs)
        else:
            grid.addItem(item, nr, c, rs, cs)
    for k, w in enumerate(widgets):
        grid.addWidget(w, at_row + k, 0, 1, cols)


def _grid_row_of(layout, widget):
    """(grid, row) when widget sits in a QGridLayout under layout (26.3), else (None, -1)."""
    holder, i = _row_of(layout, widget)
    if isinstance(holder, QtWidgets.QGridLayout) and i >= 0:
        return holder, holder.getItemPosition(i)[0]
    return None, -1


def _index_of_layout(outer, inner):
    for k in range(outer.count()):
        if pmfields.sub_layout(outer, k) is inner:
            return k
    return -1


def _offset_default(doc):
    """Fresh Revolve offset in mm. The two templates have separate defaults."""
    from . import pmlength
    return 2.54 if pmlength.unit(doc)[0] in ("in", "ft") else 10.0


def _centre(feat):
    """The profile's middle. With Flip side to cut the profile is the outside of the sketch: the sketch's middle."""
    from . import flipside
    flipped = feat.TypeId == "PartDesign::Groove" and flipside.is_flipped(feat)
    return (_own_sketch(feat) if flipped else _profile(feat)).Shape.BoundBox.Center


def angle_to_vertex(feat, point):
    """The revolve angle (degrees, signed about the axis) from the profile to point."""
    import math
    base = App.Vector(feat.Base)
    d = App.Vector(feat.Axis)
    if d.Length < 1e-9:
        raise RuntimeError("Pick the Axis of Revolution first.")
    d.normalize()
    try:
        c = _centre(feat)
    except Exception:
        raise RuntimeError("Up To Vertex needs the profile sketch.")

    def across(p):
        v = p - base
        v = v - d * v.dot(d)
        if v.Length < 1e-9:
            raise RuntimeError("That vertex lies on the axis.")
        v.normalize()
        return v
    u, v = across(c), across(point)
    return math.degrees(math.atan2(u.cross(v).dot(d), u.dot(v)))


def _parallel_end(feat, face, offset, reverse):
    """A first, one-sided turn to a plane normal to the starting radius.
    For a detached rectangular profile every point must reach the plane.
    Return the envelope angle, inward normal and plane position.
    """
    import math
    import Part
    if (feat.TypeId != "PartDesign::Revolution" or feat.BaseFeature is not None
            or getattr(feat, "StartType", "Profile plane") != "Profile plane"
            or getattr(feat, "SideType", "") != "One side" or feat.Type != "Angle"
            or not isinstance(face.Surface, Part.Plane) or feat.ExpressionEngine
            or abs(feat.StartOffset.Value) > 1e-8):
        return None
    sketch = _profile(feat)
    if sketch is None or sketch.TypeId != "Sketcher::SketchObject":
        return None
    shape = sketch.Shape
    if (shape.countElement("Edge") != 4 or shape.countElement("Vertex") != 4
            or any(not isinstance(e.Curve, Part.Line) for e in shape.Edges)):
        return None
    base = App.Vector(feat.Base)
    axis = App.Vector(feat.Axis)
    axis.normalize()
    n = App.Vector(face.Surface.Axis)
    if abs(n.dot(axis)) > 1e-8:
        return None
    if (shape.BoundBox.Center - base).dot(n) < 0:
        n = -n
    radii = []
    for v in shape.Vertexes:
        delta = v.Point - base
        if abs(delta.dot(axis.cross(n))) > 1e-6:
            return None
        radii.append(delta.dot(n))
    inner = min(radii)
    if inner <= 1e-6:
        return None
    distance = (face.Surface.Position - base).dot(n) + (-offset if reverse else offset)
    if abs(distance) >= inner - 1e-6:
        raise ValueError("The offset plane must cross the entire revolved profile.")
    # Sweep just far enough to include the entire terminal section.
    end = 90.0 + max(0.0, math.degrees(math.asin(-distance / inner)))
    return min(180.0, end + 0.01), n, base + n * distance


def parallel_trim(feat):
    """Identify only the native cut created for this Revolution."""
    if not getattr(feat, "SWNativeTrim", False):
        return None
    for obj in feat.InList:
        if (obj.TypeId == "PartDesign::SubtractiveBox" and obj.BaseFeature is feat
                and getattr(obj, "SWRevolveEnd", False)):
            return obj
    return None


def _bind_trim(box, rev):
    """A half turn and a native cut survive a rebuild with no add-on.

    The box is two bounding diagonals wide, centered on the projection
    of the sweep center onto the offset plane. The positive box Z axis
    points away from the starting profile. Keep rotation-vector products
    on the LEFT of dot products. FreeCAD drops some parentheses on save.
    """
    name = rev.Name
    on = name + ".SWParallelOffset"
    ref = name + ".SWEndRef[0].Placement"
    prof = name + ".Profile[0].Shape"
    center = name + ".Shape.BoundBox.Center"
    span = f"({name}.Shape.BoundBox.DiagonalLength + 1)"
    normal = f"({ref}.Rotation * vector(0; 0; 1))"
    flip = f"({normal} * ({prof}.BoundBox.Center - {name}.Base) > 0)"
    rot = f"({ref}.Rotation * ({flip} ? rotation(0; 0; 180) : rotation(0; 0; 0)))"
    outward = f"({rot} * vector(0; 0; 1))"
    offset = f"({name}.SWEndReverse ? 1 : -1) * {name}.SWEndOffset"
    distance = f"({outward} * ({ref}.Base - {center}) + {offset})"
    origin = f"{center} + {outward} * {distance} - {rot} * vector(1; 1; 0) * {span}"
    for prop in ("Length", "Width"):
        box.setExpression(prop, f"2 * {span} * 1 mm")
    # Refuse a partial intersection after moving the datum. Native box
    # validation fails and retains the last solid rather than silently
    # cutting into the starting profile.
    delta = f"abs({outward} * ({ref}.Base - {name}.Base) + {offset})"
    radii = [f"({outward} * ({name}.Base - {prof}.Vertexes[{i}].Point))" for i in range(4)]
    valid = delta + " < min(" + "; ".join(radii) + ")"
    # An angle edit outside the panel or a tilted plane must not silently
    # expose an abbreviated sweep. The axis need not be a unit vector.
    axis = f"vnormalize({name}.Axis)"
    across = f"vcross({axis}; {prof}.BoundBox.Center - {name}.Base)"
    last = f"({prof}.Vertexes[3].Point - {prof}.Vertexes[-1].Point)"
    error = (f"abs({name}.Angle / 1 deg - 180) + abs({name}.StartOffset / 1 deg)"
             f" + {name}.SideType + {name}.StartType + {name}.Type"
             f" + abs({outward} * {axis}) + abs({outward} * {across}) + {last} * {last}")
    height = f"({on} ? ({error} < 0.000001 ? ({valid} ? 2 : 0) : 0) : 2)"
    box.setExpression("Height", f"{height} * {span} * 1 mm")
    # Leave the tool outside the solid in other modes to preserve links
    # from downstream features. Native suppression resets Placement.
    idle = f"placement({center} + vector(2; 0; 0) * {span}; rotation(0; 0; 0))"
    box.setExpression("Placement", f"{on} ? placement({origin}; {rot}) : {idle}")


def _prepare_trim(feat, ref):
    body = feat.getParentGeoFeatureGroup()
    plane, sub = ref
    if (sub or plane.TypeId not in ("App::Plane", "PartDesign::Plane")
            or body is None or plane.getParentGeoFeatureGroup() is not body):
        raise ValueError("For a parallel offset, select a plane in this Body.")
    box = parallel_trim(feat)
    if box is not None:
        return box
    if body.Tip is not feat:
        raise ValueError("Create the offset before adding features to this Revolution.")
    if not hasattr(feat, "SWNativeTrim"):
        feat.addProperty("App::PropertyBool", "SWNativeTrim", "End Condition")
        feat.setEditorMode("SWNativeTrim", 2)
    feat.SWNativeTrim = True
    box = body.newObject("PartDesign::SubtractiveBox", "RevolveTrim")
    box.Label = "Revolve end cut"
    box.addProperty("App::PropertyBool", "SWRevolveEnd", "End Condition")
    box.SWRevolveEnd = True
    box.setEditorMode("SWRevolveEnd", 2)
    box.Visibility = False
    _bind_trim(box, feat)
    return box


def _trim_first_turn(feat):
    """Finish the unmerged revolution before dependent features recompute."""
    import Part
    end = recall(feat, "")
    if not end or end[0] != OFFSET or end[1] is None:
        return
    data = _parallel_end(feat, _ref_shape(*end[1], feat=feat), end[2], end[3])
    if data is None:
        return
    angle, normal, point = data
    if abs(feat.Angle.Value - angle) > 1e-4:
        return
    shape = feat.Shape
    if shape.isNull():
        return
    box = shape.BoundBox
    size = 2 * (box.DiagonalLength + (box.Center - point).Length + 1)
    half = Part.makeBox(2*size, 2*size, size, App.Vector(-size, -size, 0))
    half.Placement = App.Placement(point, App.Rotation(App.Vector(0, 0, 1), normal)).multiply(half.Placement)
    exact = shape.common(half)
    if len(exact.Solids) != 1 or not exact.isValid():
        raise ValueError("No valid solid at the offset plane.")
    feat.Shape = exact.Solids[0]


def angle_to_face(feat, face, offset=0.0, reverse=False):
    """Offset From Surface: the revolve angle (degrees, signed) from the profile round the axis to
    the face, less the offset (an arc of that length at the profile's centre; Reverse offset: past
    the face)."""
    import math
    import Part
    base, d = App.Vector(feat.Base), App.Vector(feat.Axis)
    if d.Length < 1e-9:
        raise RuntimeError("Pick the Axis of Revolution first.")
    d.normalize()
    c = _centre(feat)
    foot = base + d * (c - base).dot(d)
    r = (c - foot).Length
    if r < 1e-9:
        raise RuntimeError("The profile lies on the axis.")
    hits = Part.makeCircle(r, foot, d).section(face).Vertexes
    angles = [angle_to_vertex(feat, v.Point) for v in hits]
    angles = [a for a in angles if abs(a) > 1e-6]
    if not angles:
        raise RuntimeError("The revolve does not reach that face.")
    a = min(angles, key=abs)
    step = math.degrees(offset / r) * (1 if reverse else -1)
    return math.copysign(_beyond(abs(a) + step), a)


class OffsetTooLarge(ValueError):
    pass


def _beyond(angle):
    """The angle, when the offset leaves something of the turn."""
    if angle < 0.01:
        raise OffsetTooLarge("The offset is larger than the turn to that face.")
    return angle


def angle_round(feat, point, sense):
    """The angle (degrees, 0..360) from the profile round the axis to point, going the sense way
    (+1: the right-hand way about the axis)."""
    a = angle_to_vertex(feat, point) * sense
    return a % 360.0


def angle_to_face_way(feat, face, sense, offset=0.0, reverse=False):
    """angle_to_face going one way round (Direction 2 goes the other way from Direction 1)."""
    import math
    import Part
    base, d = App.Vector(feat.Base), App.Vector(feat.Axis)
    if d.Length < 1e-9:
        raise RuntimeError("Pick the Axis of Revolution first.")
    d.normalize()
    c = _centre(feat)
    foot = base + d * (c - base).dot(d)
    r = (c - foot).Length
    if r < 1e-9:
        raise RuntimeError("The profile lies on the axis.")
    hits = Part.makeCircle(r, foot, d).section(face).Vertexes
    angles = [angle_round(feat, v.Point, sense) for v in hits]
    angles = [a for a in angles if 1e-6 < a < 360 - 1e-6]
    if not angles:
        raise RuntimeError("The revolve does not reach that face.")
    step = math.degrees(offset / r) * (1 if reverse else -1)
    return _beyond(min(angles) + step)


def _radial_angle(feat, face, which):
    """A plane containing the entire axis gives a constant angular limit.
    An offset, oblique or curved surface must stay with the native solver.
    """
    import Part
    plane = face.Surface
    if (not isinstance(plane, Part.Plane) or abs(plane.Axis.dot(feat.Axis)) > 1e-9 or
            abs((plane.Position - feat.Base).dot(plane.Axis)) > 1e-7):
        raise ValueError("The end plane must contain the axis of revolution.")
    sense = -1 if feat.Reversed else 1
    return angle_to_face_way(feat, face, -sense if which else sense)


def _parent_frame(obj):
    parent = obj.getParentGeoFeatureGroup()
    return parent.getGlobalPlacement() if parent is not None else App.Placement()


def _ref_shape(o, sub, feat=None):
    """Express a pick in the frame used by Base, Axis and the profile.
    Shape already includes the source object's own placement. A datum
    plane instead supplies a complete world placement.
    """
    import Part
    if sub:
        el = o.Shape.getElement(sub)
        if feat is not None:
            delta = _parent_frame(feat).inverse().multiply(_parent_frame(o))
            if el.ShapeType == "Vertex":
                return delta.multVec(el.Point)
            el = el.copy()
            el.Placement = delta.multiply(el.Placement)
        return el.Point if el.ShapeType == "Vertex" else el
    pl = o.getGlobalPlacement()
    if feat is not None:
        pl = _parent_frame(feat).inverse().multiply(pl)
    return Part.Plane(pl.Base, pl.Rotation.multVec(App.Vector(0, 0, 1))).toShape(-1e4, 1e4, -1e4, 1e4)


END_PROPS = ("SWEndCondition", "SWEndRef", "SWEndOffset", "SWEndReverse")


def remember(feat, which, choice, ref=None, offset=0.0, reverse=False):
    """Keeps SolidWorks' end condition on the feature where FreeCAD has none of its own (Up To
    Vertex, Offset From Surface, and every Direction 2 one but Blind), so Edit Feature reads it back."""
    # A picked plane or vertex may be in a different body of the same
    # document. Do not change the type of existing saved properties.
    kinds = ("App::PropertyString", "App::PropertyLinkSubGlobal", "App::PropertyFloat", "App::PropertyBool")
    for name, kind in zip(END_PROPS, kinds):
        if not hasattr(feat, name + which):
            if not choice:
                return
            feat.addProperty(kind, name + which, "End Condition", "End condition kept for Edit Feature")
            try:
                feat.setEditorMode(name + which, 2)
            except Exception as _fw_err:
                _fw_log("revolvepm.py:remember mode", _fw_err)
    if not which and choice != OFFSET and getattr(feat, "SWParallelOffset", False):
        feat.SWParallelOffset = False
    setattr(feat, "SWEndCondition" + which, choice or "")
    setattr(feat, "SWEndRef" + which, ref if (choice and ref) else None)
    setattr(feat, "SWEndOffset" + which, float(offset))
    setattr(feat, "SWEndReverse" + which, bool(reverse))
    exact = turnends.EXACT + which
    if choice != OFFSET and getattr(feat, exact, False):
        setattr(feat, exact, False)
    if choice and ref:
        _watch(feat)


def _keep_offset(feat, which, ref, offset, reverse, picked):
    """Keeps Offset From Surface on the feature. A new pick ends parallel to its face (turnends); a feature made earlier
    keeps its flat end until its face is picked again. Returns why the end cannot follow the face, or ""."""
    remember(feat, which, OFFSET, ref, offset, reverse)
    exact = turnends.EXACT + which
    if picked and not getattr(feat, exact, False):
        if exact not in feat.PropertiesList:
            feat.addProperty("App::PropertyBool", exact, "End Condition", "Ends parallel to its face", 0, False, True)
        setattr(feat, exact, True)
    return turnends.can_offset(feat, which) if getattr(feat, exact, False) and turnends.enabled() else ""


def _keep_offset_up(feat):
    """The offset can change without the angle: the shape follows all the same."""
    if getattr(feat, turnends.EXACT, False) or getattr(feat, turnends.EXACT + "2", False):
        if "Touched" in feat.State:
            feat.Document.recompute()


def recall(feat, which):
    """(choice, (object, sub), offset, reverse) kept on the feature, or None."""
    try:
        choice = getattr(feat, "SWEndCondition" + which, "")
        if not choice:
            return None
        ref = getattr(feat, "SWEndRef" + which, None)
        if ref is not None and isinstance(ref, tuple) and ref[0] is not None:
            subs = ref[1] if isinstance(ref[1], (list, tuple)) else [ref[1]]
            ref = (ref[0], subs[0] if subs else "")
        else:
            ref = None
        return choice, ref, float(getattr(feat, "SWEndOffset" + which, 0.0)), bool(getattr(feat, "SWEndReverse" + which, False))
    except Exception as _fw_err:
        _fw_log("revolvepm.py:recall", _fw_err)
        return None


ITEMS2 = ["Blind", "Up To Vertex", "Up To Surface", "Offset From Surface"]
UP_TO_FACE = 3          # FreeCAD 26.3's side type list: Angle, To last / Through all, To first, Up to face
NATIVE_HIDE = ("sidesLabel", "sidesMode", "side1Label", "line1", "side2Label", "line2", "typeLabel2",
               "changeMode2", "buttonFace2", "lineFaceName2")


def native_sides_on():
    """FreeCAD 26.3+ and Mod/FreeWorks NativeRevolveSides (default on)."""
    try:
        if tuple(int(x) for x in App.Version()[:2]) < (26, 3):
            return False
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeRevolveSides", True)
    except Exception:
        return False


def _native_sides(panel):
    """FreeCAD 26.3's Sides list (One sided, Two sided, Symmetric), or None (1.1.x, or switched off)."""
    if not native_sides_on():
        return None
    box = panel.findChild(QtWidgets.QComboBox, "sidesMode")
    mode2 = panel.findChild(QtWidgets.QComboBox, "changeMode2")
    if box is None or mode2 is None or box.count() < 3 or mode2.count() <= UP_TO_FACE:
        return None
    return box


class RevolveFields(QtCore.QObject):
    """SolidWorks' Direction 1 and Direction 2 over FreeCAD's Revolve Type, Mid Plane and Face."""

    def __init__(self, view, mode, feat):
        super().__init__(mode)
        self.view, self.mode, self.feat = view, mode, feat
        panel = mode.parentWidget()
        self.midplane = panel.findChild(QtWidgets.QCheckBox, "checkBoxMidplane")
        self.face_button = panel.findChild(QtWidgets.QAbstractButton, "buttonFace")
        self.face_line = panel.findChild(QtWidgets.QLineEdit, "lineFaceName")
        self.angle2 = panel.findChild(QtWidgets.QAbstractSpinBox, "revolveAngle2")
        self.label2 = panel.findChild(QtWidgets.QLabel, "labelAngle2")
        self.choice = None          # "Up To Vertex" (FreeCAD cannot tell it from Blind)
        self._shorter_way = False   # Offset From Surface: a new pick turns the shorter way to its face
        self._profile_seen = None   # the profile the offset was last worked out for
        # FreeCAD 26.3+: its own Sides list and side 2 type (None before 26.3)
        self.sides = _native_sides(panel)
        self.mode2 = panel.findChild(QtWidgets.QComboBox, "changeMode2") if self.sides is not None else None
        self.face_button2 = panel.findChild(QtWidgets.QAbstractButton, "buttonFace2") if self.sides is not None else None
        self.face_line2 = panel.findChild(QtWidgets.QLineEdit, "lineFaceName2") if self.sides is not None else None
        if self.sides is not None:
            self.midplane = None    # 26.3: Mid Plane is the Symmetric side type (the old box is legacy)
        self.surface = None
        self.vertex = None          # (label, point) picked for Up To Vertex
        row, i = _row_of(panel.layout(), mode)
        self.end = QtWidgets.QComboBox(panel)
        self.end.setObjectName("SWStyle_EndCondition")
        self.end.addItems(SW_ITEMS)
        self.end.setSizePolicy(mode.sizePolicy())
        grid = row if isinstance(row, QtWidgets.QGridLayout) else None     # FreeCAD 26.3: the panel is one grid
        if grid is not None:
            r, c, rs, cs = grid.getItemPosition(i)
            grid.addWidget(self.end, r, c, rs, cs)
        elif row is not None:
            row.insertWidget(i, self.end)
        mode.hide()
        label = panel.findChild(QtWidgets.QLabel, "labelAngle")
        if label is not None:
            label.setText("Angle")
        if self.midplane is not None:
            self.midplane.hide()
        # Up To Vertex / Up To Surface pick boxes, under the end condition
        outer = panel.layout()
        at = _index_of_layout(outer, row) + 1 if row is not None else 2
        self.vertex_box = QtWidgets.QListWidget(panel)
        self.vertex_box.setObjectName("SWStyle_UpToVertex")
        self.vertex_box.setFixedHeight(26)
        self.vertex_box.setToolTip("Vertex: click the vertex the revolve goes up to")
        self.vertex_box.viewport().installEventFilter(self)
        self.face_box = QtWidgets.QListWidget(panel)
        self.face_box.setObjectName("SWStyle_UpToSurface")
        self.face_box.setFixedHeight(26)
        self.face_box.setToolTip("Face/Plane: click the face the revolve goes up to")
        self.face_box.viewport().installEventFilter(self)
        if grid is None:
            outer.insertWidget(at, self.face_box)
            outer.insertWidget(at, self.vertex_box)
        # Offset From Surface: the face, the offset distance and Reverse offset
        self.offset_face = None     # (label, face shape)
        self.offset_box = QtWidgets.QListWidget(panel)
        self.offset_box.setObjectName("SWStyle_OffsetSurface")
        self.offset_box.setFixedHeight(26)
        self.offset_box.setToolTip("Face/Plane: click the face the revolve stops short of")
        self.offset_box.viewport().installEventFilter(self)
        self.offset = QtWidgets.QDoubleSpinBox(panel)
        self.offset.setObjectName("SWStyle_OffsetDistance")
        self.offset.setRange(0.0, 1e5)
        self.offset.setDecimals(8)
        self.offset.setKeyboardTracking(False)
        self.offset.setProperty("fw_fine_length", True)
        self.offset.setValue(_offset_default(feat.Document))
        self.offset.setSuffix(" mm")
        self.offset.setToolTip("Offset distance from the face")
        pmboxes.bind(self.vertex_box, lambda row: self.take_out("vertex"), lambda: self.take_out("vertex"))
        pmboxes.bind(self.face_box, lambda row: self.take_out("face"), lambda: self.take_out("face"))
        pmboxes.bind(self.offset_box, lambda row: self.take_out("offset"), lambda: self.take_out("offset"))
        try:
            # Up To Surface / Offset From Surface waiting for the face: a click by its edge stays on the face
            from . import facehover
            facehover.faces_only(self, lambda me: me.face_button is not None and _alive(me.face_button)
                                 and me.face_button.isChecked() and me.face_button.window().isVisible())
        except Exception:
            pass
        self.offset_reverse = QtWidgets.QCheckBox("Reverse offset", panel)
        self.offset_reverse.setObjectName("SWStyle_ReverseOffset")
        if grid is None:
            for w in (self.offset_reverse, self.offset, self.offset_box):
                outer.insertWidget(at + 2, w)
        else:
            # under the end condition: Vertex, Face, then Offset From Surface's face, distance, Reverse offset
            mrow = grid.getItemPosition(grid.indexOf(self.end))[0]
            _grid_rows(grid, mrow + 1, [self.vertex_box, self.face_box, self.offset_box, self.offset,
                                        self.offset_reverse])
        self.offset.valueChanged.connect(lambda v: self._apply_offset())
        self.offset_reverse.toggled.connect(lambda on: self._apply_offset())
        # Direction 2: a check box box with its own angle (FreeCAD: the Two Directions type)
        self.second = QtWidgets.QCheckBox("Direction2", panel)
        self.second.setObjectName("SWStyle_Direction2")
        row2, _j = _row_of(outer, self.angle2) if self.angle2 is not None else (None, -1)
        k = _index_of_layout(outer, row2) if row2 is not None else -1
        g2 = None
        if grid is not None and self.mode2 is not None:
            g2, r2 = _grid_row_of(outer, self.mode2)
        if g2 is not None:
            _grid_rows(g2, r2, [self.second])          # 26.3: just above side 2's type
        elif k >= 0:
            outer.insertWidget(k, self.second)
        else:
            outer.addWidget(self.second)
        extrudepm.section_header(self.second)
        if self.label2 is not None:
            self.label2.setText("Angle")
            self.label2.setProperty("swRevolveAngle", "angle2")
        first_label = panel.findChild(QtWidgets.QLabel, "labelAngle")
        if first_label is not None:
            first_label.setProperty("swRevolveAngle", "angle1")
        # Direction 2's own End Condition (SolidWorks): Blind, Up To Vertex, Up To Surface, Offset From
        # Surface; FreeCAD's second angle is set from the pick
        self.choice2, self.ref2, self.arm2 = None, None, False      # ref2: (label, point or face, (object, sub))
        self.offset_ref = None
        self.end2 = QtWidgets.QComboBox(panel)
        self.end2.setObjectName("SWStyle_EndCondition2")
        self.end2.addItems(ITEMS2)
        self.end2.setSizePolicy(mode.sizePolicy())
        self.box2 = QtWidgets.QListWidget(panel)
        self.box2.setObjectName("SWStyle_UpToRef2")
        self.box2.setFixedHeight(26)
        self.box2.viewport().installEventFilter(self)
        self.offset2 = QtWidgets.QDoubleSpinBox(panel)
        self.offset2.setObjectName("SWStyle_OffsetDistance2")
        self.offset2.setRange(0.0, 1e5)
        self.offset2.setDecimals(8)
        self.offset2.setProperty("fw_fine_length", True)
        self.offset2.setValue(_offset_default(feat.Document))
        self.offset2.setSuffix(" mm")
        self.offset2.setToolTip("Offset distance from the face")
        self.reverse2 = QtWidgets.QCheckBox("Reverse offset", panel)
        self.reverse2.setObjectName("SWStyle_ReverseOffset2")
        if g2 is not None:
            r2 = g2.getItemPosition(g2.indexOf(self.second))[0]
            _grid_rows(g2, r2 + 1, [self.end2, self.box2, self.offset2, self.reverse2])
            # Keep the symbol column clear, as in Direction 1.
            if self.angle2 is not None and g2.indexOf(self.angle2) >= 0:
                _, col, _, span = g2.getItemPosition(g2.indexOf(self.angle2))
                g2.removeWidget(self.end2)
                g2.addWidget(self.end2, r2 + 1, col, 1, span)
        else:
            k2 = outer.indexOf(self.second) + 1
            for w in (self.reverse2, self.offset2, self.box2, self.end2):
                outer.insertWidget(k2, w)
        self.limit_labels = []
        if grid is not None:
            self._align_limits(grid, self.end, ((self.vertex_box, "point"), (self.face_box, "faces"),
                                               (self.offset_box, "faces"), (self.offset, "depth1"),
                                               (self.offset_reverse, None)))
        if g2 is not None:
            self._align_limits(g2, self.end2, ((self.box2, "faces"), (self.offset2, "depth2"),
                                              (self.reverse2, None)))
        for w in (self.end2, self.box2, self.offset2, self.reverse2):
            w.hide()
        pmboxes.bind(self.box2, lambda row: self.take_out("ref2"), lambda: self.take_out("ref2"))
        self.end2.activated.connect(self._end2_picked)
        self.offset2.valueChanged.connect(lambda v: self._apply2())
        self.reverse2.toggled.connect(lambda on: self._apply2())
        rev = view.findChild(QtWidgets.QCheckBox, "checkBoxReversed")
        if rev is not None:
            rev.toggled.connect(lambda on: QtCore.QTimer.singleShot(0, self._reverse_ends))
        self.end.activated.connect(self._end_picked)
        self.second.toggled.connect(self._second_toggled)
        mode.currentIndexChanged.connect(lambda i: self.sync())
        if self.midplane is not None:
            self.midplane.toggled.connect(lambda on: self.sync())
        if self.sides is not None:
            self.sides.currentIndexChanged.connect(lambda i: self.sync())
            self.mode2.currentIndexChanged.connect(lambda i: self.sync())
            if self.face_line2 is not None:
                self.face_line2.textChanged.connect(lambda t: self.sync())
        if self.face_line is not None:
            self.face_line.textChanged.connect(lambda t: self.sync())
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(200)
        try:
            self._recall()
        except Exception as _fw_err:
            _fw_log("revolvepm.py:recall fields", _fw_err)
        self.sync()

    def _align_limits(self, grid, combo, rows):
        """Align the pick and distance fields with their own end condition."""
        if grid.indexOf(combo) < 0:
            return
        _, col, _, span = grid.getItemPosition(grid.indexOf(combo))
        if col < 1:
            return
        from . import pmlayout
        for field, icon in rows:
            index = grid.indexOf(field)
            if index < 0:
                continue
            row, _, height, _ = grid.getItemPosition(index)
            grid.removeWidget(field)
            grid.addWidget(field, row, col, height, span)
            if icon is None:
                continue
            label = QtWidgets.QLabel(field.parentWidget())
            label.setObjectName("SWStyle_RefSymbol_" + field.objectName())
            label.setFixedWidth(pmlayout.SIZE + 6)
            label.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
            grid.addWidget(label, row, col - 1)
            self.limit_labels.append((field, label, icon))

    def _recall(self):
        """Edit Feature: SolidWorks' end conditions kept on the feature come back."""
        r = recall(self.feat, "")
        if r and r[0] in ("Up To Vertex", OFFSET, "Up To Surface") and self._fc() in ("Blind", TWO) and \
                not (self.midplane is not None and self.midplane.isChecked()):
            choice, ref, off, rv = r
            self.choice = choice
            if ref is not None:
                shape = _ref_shape(*ref, feat=self.feat)
                label = "%s@%s" % (ref[1] or "Plane", ref[0].Label)
                if choice == "Up To Vertex":
                    self.vertex = (label, shape)
                elif choice == "Up To Surface":
                    self.surface = (label, shape, ref)
                else:
                    self.offset_face = (label, shape)
                    self.offset_ref = ref
            for w, v in ((self.offset, off), (self.offset_reverse, rv)):
                w.blockSignals(True)
                w.setValue(v) if w is self.offset else w.setChecked(v)
                w.blockSignals(False)
        if self._native_face2():
            self.choice2 = "Up To Surface"
            return
        r2 = recall(self.feat, "2")
        if r2 and self._fc() == TWO and r2[0] in ITEMS2[1:]:
            choice, ref, off, rv = r2
            self.choice2 = choice
            if ref is not None:
                self.ref2 = ("%s@%s" % (ref[1] or "Plane", ref[0].Label), _ref_shape(*ref, feat=self.feat), ref)
            for w, v in ((self.offset2, off), (self.reverse2, rv)):
                w.blockSignals(True)
                w.setValue(v) if w is self.offset2 else w.setChecked(v)
                w.blockSignals(False)

    # --- FreeCAD's state as SolidWorks' list
    def _fc(self):
        if self._native():
            if self.sides.currentIndex() == 1:
                return TWO
            return pmfields.native_name(self.mode, last="Two Directions")
        return pmfields.native_name(self.mode, last="Two Directions")

    def _native(self):
        return self.sides is not None and _alive(self.sides)

    def _own_faces(self):
        """FreeCAD reads a face of another body as if that body stood where this one does: the revolve can't be made then,
        or ends at the wrong angle without a message. So it gets the same face of a hidden copy in its own body, as an
        extrude does."""
        try:
            changed = False
            for which, line in (("", self.face_line), ("2", self.face_line2)):
                link = getattr(self.feat, "UpToFace" + which, None)
                if getattr(self.feat, "Type" + which, "") != "UpToFace" or line is None or not _alive(line) or \
                        not link or link[0] is None:
                    continue
                obj, sub = link[0], (list(link[1]) or [""])[0]
                mine, element = otherbody.here(self.feat, obj, sub)
                if mine is obj:
                    continue
                setattr(self.feat, "UpToFace" + which, (mine, [element]) if mine is not None else None)
                line.blockSignals(True)
                line.setProperty("FeatureName", mine.Name if mine is not None else None)    # (what OK writes)
                line.setProperty("FaceName", element if mine is not None else None)
                if mine is None:
                    line.clear()
                line.blockSignals(False)
                changed = True
            if changed:
                otherbody.tidy(self.feat)
                self.feat.Document.recompute()
                self.sync()
        except Exception as _fw_err:
            _fw_log("revolvepm.py:own faces", _fw_err)

    def _face_text(self, line, which):
        """The box's text for the face that FreeCAD's own field names: the one that was picked, not its hidden copy."""
        text = line.text() if line is not None and _alive(line) else ""
        if ":" in text:
            a, b = text.split(":", 1)
            link = getattr(self.feat, "UpToFace" + which, None)
            if link and link[0] is not None and getattr(link[0], "FwDatumRef", ""):
                a = otherbody.source(link[0]).Label
            text = "%s@%s" % (b, a)
        return text

    def _native_face2(self):
        """26.3: Direction 2 is FreeCAD's own Up to face (kept linked to the face)."""
        return self._native() and self.sides.currentIndex() == 1 and self.mode2 is not None and \
            _alive(self.mode2) and self.mode2.currentIndex() == UP_TO_FACE

    def _mid_plane(self):
        if self._native():
            return self.sides.currentIndex() == 2
        return self.midplane is not None and self.midplane.isChecked()

    def _set_sides(self, index):
        if self._native() and self.sides.currentIndex() != index:
            self.sides.setCurrentIndex(index)

    def _set_mode2(self, index):
        if self.mode2 is not None and _alive(self.mode2) and self.mode2.currentIndex() != index:
            self.mode2.setCurrentIndex(index)

    def current(self):
        if self._mid_plane():
            return "Mid Plane"
        if self.mode.currentIndex() == UP_TO_FACE:
            return "Up To Surface"
        if self.choice in ("Up To Vertex", OFFSET, "Up To Surface"):
            return self.choice
        return "Blind"

    def _set_mode(self, text):
        i = pmfields.native_index(self.mode, text, last="Two Directions")
        if i >= 0:
            if self.mode.currentIndex() != i:
                self.mode.setCurrentIndex(i)
                self.mode.activated.emit(i)
            return

    def missing_end(self):
        cur = self.current()
        if cur == OFFSET and self.offset_face is not None and getattr(self, "_offset_error", ""):
            return self._offset_error
        if (cur == OFFSET and self.offset_face is not None
                and getattr(self.feat, "SWNativeTrim", False) and getattr(self.feat, "SWParallelOffset", False)):
            box = parallel_trim(self.feat)
            if box is None or not box.isValid():
                return "Check the Revolve end cut, plane and profile."
        if self._native() and self._flipped():
            self._own_angles()      # OK can come before the next tick; what is left at UP_TO_FACE now is no plane through the axis
            for which, on in ((1, self.mode.currentIndex() == UP_TO_FACE and self.face_box.count()),
                              (2, self._native_face2() and self.box2.count())):
                if on:
                    return "Flip side to cut stops only at a plane through the axis. Select another one for Direction %d." % which
        if cur == "Up To Vertex" and self.vertex is None:
            return "Select a vertex away from the axis for Direction 1."
        if ((cur == OFFSET and self.offset_face is None) or
                (cur == "Up To Surface" and not self.face_box.count())):
            return "Select a face or plane the profile reaches for Direction 1."
        if self._fc() == TWO and self.choice2 and not self.box2.count():
            if self.choice2 == "Up To Vertex":
                return "Select a vertex away from the axis for Direction 2."
            return "Select a face or plane the profile reaches for Direction 2."
        if self._fc() == TWO and self.choice2 == OFFSET and getattr(self, "_offset2_error", ""):
            return self._offset2_error
        return None

    def _discard_pending_trim(self):
        # Only a tool created in this edit, never an accepted feature.
        box = getattr(self, "_pending_trim", None)
        if box is None or box is not parallel_trim(self.feat):
            return
        body = self.feat.getParentGeoFeatureGroup()
        if body.Tip is box and all(parent is body for parent in box.InList):
            self._pending_trim = None
            self.feat.SWParallelOffset = self.feat.SWNativeTrim = False
            self.feat.Document.removeObject(box.Name)
            body.Tip = self.feat

    def _end_picked(self, index):
        item = self.end.itemText(index)
        if item != OFFSET:
            self._discard_pending_trim()
        # Both face-based modes refer to the same pick. Cache it before
        # changing the native combo, which can clear the native face link.
        previous = self.surface if self.current() == "Up To Surface" else None
        if item == OFFSET and self.current() == "Up To Surface" and previous is None:
            link = self.feat.UpToFace
            if link and link[0] is not None and self.face_box.count() and self.feat.isValid():
                obj, subs = link
                sub = subs[0] if subs else ""
                try:
                    previous = ("%s@%s" % (sub or "Plane", otherbody.source(obj).Label),
                                _ref_shape(obj, sub, self.feat), (obj, sub))
                except Exception as error:
                    _fw_log("revolvepm.previous", error)
        self.surface = None
        self.choice = item if item in ("Up To Vertex", OFFSET) else None
        self.arm2 = False
        if self.choice is None:
            remember(self.feat, "", "")
        if self.midplane is not None and self.midplane.isChecked() != (item == "Mid Plane"):
            self.midplane.setChecked(item == "Mid Plane")
        # FreeCAD before 26.3: Up To Surface and Mid Plane have no second angle; 26.3 (and SolidWorks):
        # only Mid Plane has no Direction 2
        no_second = ("Mid Plane",) if self._native() else ("Up To Surface", "Mid Plane")
        if self.second.isChecked() and item in no_second:
            self.second.blockSignals(True)
            self.second.setChecked(False)
            self.second.blockSignals(False)
        if self._native():
            self._set_mode(FC_MODE[item])
            self._set_sides(2 if item == "Mid Plane" else 1 if self.second.isChecked() else 0)
        else:
            self._set_mode(TWO if self.second.isChecked() else FC_MODE[item])
        if item == "Up To Surface":
            self._arm_face()
        if item in ("Up To Vertex", OFFSET):
            self.vertex = None
            self.offset_face = self.offset_ref = None
            if item == OFFSET and previous is not None:
                self.offset_face, self.offset_ref = previous[:2], previous[2]
                self._disarm_vertex()
                self._apply_offset(picked=True)
            else:
                self._arm_vertex()
        else:
            self._disarm_vertex()
        self.sync()

    def _second_toggled(self, on):
        if self._native():
            if on:
                if self.current() == "Mid Plane":
                    self.choice = None
                    remember(self.feat, "", "")
                    self._set_mode("Blind")
                self._set_sides(1)
                # First Blind toggle mirrors angles below a half turn.
                # Reserve 10 degrees when they fit strictly inside the
                # remaining sweep. Keep an angle already set by the user.
                if (self.current() == "Blind" and not self.choice2
                        and self.angle2 is not None and self.mode2.currentIndex() == 0
                        and self.angle2.property("rawValue") == 0):
                    angle = self.feat.Angle.Value
                    if 0.0 < angle < 350.0:
                        self.angle2.setProperty("rawValue", angle if angle < 180.0 else 10.0)
            else:
                self._set_sides(0)
                self._set_mode2(0)
        elif on:
            if self.current() in ("Up To Surface", "Mid Plane"):
                self.choice = None
                remember(self.feat, "", "")
            if self.midplane is not None and self.midplane.isChecked():
                self.midplane.setChecked(False)
            self._set_mode(TWO)
        else:
            self._set_mode("Blind")
        if not on:
            self.choice2, self.ref2 = None, None
            remember(self.feat, "2", "")
            if self.arm2:
                self.arm2 = False
                self._disarm_vertex()
        if self.current() == OFFSET and self.offset_face is not None:
            self._apply_offset()
        self.sync()

    # --- Direction 2's end condition
    def _end2_picked(self, index):
        item = self.end2.itemText(index)
        self.choice2 = None if item == "Blind" else item
        self.ref2 = None
        if self._native():
            # 26.3: Up To Surface is FreeCAD's own side 2 Up to face (its Face button takes the click);
            # the others are an angle, as before
            self._set_mode2(UP_TO_FACE if item == "Up To Surface" else 0)
            if item == "Up To Surface":
                remember(self.feat, "2", "")
                self.arm2 = False
                self._disarm_vertex()
                if self.face_button2 is not None and _alive(self.face_button2) and not self.face_button2.isChecked():
                    self.face_button2.click()
                self.sync()
                return
        if self.choice2 is None:
            remember(self.feat, "2", "")
            self.arm2 = False
            self._disarm_vertex()
        else:
            self.arm2 = True
            self._arm_vertex()
        self.sync()

    def _pick2(self, doc, obj, sub):
        o = App.getDocument(doc).getObject(obj)
        want = self.choice2
        try:
            if want == "Up To Vertex":
                if not sub.startswith("Vertex"):
                    return
                self.ref2 = ("%s@%s" % (sub, o.Label), _ref_shape(o, sub, self.feat), (o, sub))
            elif want in ("Up To Surface", OFFSET):
                plane = not sub and o is not None and o.TypeId in ("App::Plane", "PartDesign::Plane")
                if not (sub.startswith("Face") or plane):
                    return
                self.ref2 = ("%s@%s" % (sub or "Plane", o.Label), _ref_shape(o, sub, self.feat), (o, sub))
            else:
                return
        except Exception as error:
            App.Console.PrintError("FreeCAD: Direction 2 %s: %s\n" % (want, error))
            return
        self.arm2 = False
        self._picked2 = True
        QtCore.QTimer.singleShot(0, Gui.Selection.clearSelection)
        # Keep the current observer on invalid picks. Removing then adding
        # it again inside addSelection can re-dispatch that same pick forever.
        self._apply2()
        if self.ref2 is not None:
            self._disarm_vertex()
        self.sync()

    def _reverse_ends(self):
        if not _alive(self.end):
            return
        if self.surface is not None and self.choice == "Up To Surface":
            try:
                angle = _radial_angle(self.feat, self.surface[1], "")
            except (ValueError, RuntimeError):
                self._arm_face()
            else:
                spin = self.view.findChild(QtWidgets.QAbstractSpinBox, "revolveAngle")
                if spin is not None:
                    spin.setProperty("rawValue", angle)
                    spin.editingFinished.emit()
        elif self.current() == "Up To Vertex" and self.vertex is not None:
            try:
                self._turn(angle_round(self.feat, self.vertex[1], self._sense()))
            except RuntimeError as error:
                Gui.getMainWindow().statusBar().showMessage(str(error), 4000)
        elif self.current() == OFFSET and self.offset_face is not None:
            self._shorter_way = False
            self._apply_offset()
        self._apply2()

    def _profile_moved(self):
        """Offset From Surface is an arc at the profile's middle: another contour, or Thin Feature, has another
        middle, so another angle. The page works it out at once instead of leaving it to the next rebuild."""
        first, second = self.current() == OFFSET and self.offset_face is not None, self.choice2 == OFFSET and self.ref2 is not None
        if not (first or second) or not self.feat.isValid():
            self._profile_seen = None
            return
        middle = _centre(self.feat)
        was, self._profile_seen = self._profile_seen, middle
        if was is None or (was - middle).Length < 1e-7:
            return
        if first:
            self._apply_offset()
        if second:
            self._apply2()

    def _sense(self):
        """+1 when Direction 1 goes the right-hand way about the axis, -1 with Reverse Direction."""
        rev = self.view.findChild(QtWidgets.QCheckBox, "checkBoxReversed")
        return -1 if rev is not None and rev.isChecked() else 1

    def _turn(self, angle):
        """Direction 1's angle, in FreeCAD's field."""
        spin = self.view.findChild(QtWidgets.QAbstractSpinBox, "revolveAngle")
        if spin is None or angle <= 1e-6 or abs(float(spin.property("rawValue")) - angle) < 1e-9:
            return
        spin.setProperty("rawValue", angle)
        spin.editingFinished.emit()

    def _apply2(self):
        """Direction 2's angle up to the picked vertex or face (less or past the offset)."""
        if not self.choice2 or self.ref2 is None or not _alive(self.end2):
            return
        rev = self.view.findChild(QtWidgets.QCheckBox, "checkBoxReversed")
        sense = 1 if (rev is not None and rev.isChecked()) else -1       # the other way from Direction 1
        off = self.choice2 == OFFSET
        try:
            if self.choice2 == "Up To Vertex":
                a = angle_round(self.feat, self.ref2[1], sense)
            else:
                a = angle_to_face_way(self.feat, self.ref2[1], sense, self.offset2.value() if off else 0.0,
                                      off and self.reverse2.isChecked())
            self._offset2_error = ""
        except OffsetTooLarge as error:
            self._offset2_error = str(error)
            Gui.getMainWindow().statusBar().showMessage(str(error), 4000)
            return
        except Exception as error:
            self.ref2 = None
            self.arm2 = True
            self._arm_vertex()
            self.sync()
            Gui.getMainWindow().statusBar().showMessage(str(error), 4000)
            return
        picked, self._picked2 = getattr(self, "_picked2", False), False
        said = _keep_offset(self.feat, "2", self.ref2[2], self.offset2.value(), self.reverse2.isChecked(), picked) if off else ""
        if self.angle2 is not None and _alive(self.angle2):
            self.angle2.setProperty("rawValue", a)
            try:
                self.angle2.editingFinished.emit()
            except Exception as _fw_err:
                _fw_log("revolvepm.py:angle2", _fw_err)
        if off:
            _keep_offset_up(self.feat)
            if said:
                Gui.getMainWindow().statusBar().showMessage(said, 8000)
        else:
            remember(self.feat, "2", self.choice2, self.ref2[2], self.offset2.value(), self.reverse2.isChecked())

    # --- Up To Surface: FreeCAD's Face button takes the next face click
    def _arm_face(self):
        if self.choice == "Up To Surface":
            self.choice = self.surface = None
            remember(self.feat, "", "")
            self._set_mode("Up To Surface")
        if self.face_button is not None and not self.face_button.isChecked():
            self.face_button.click()

    # --- Up To Vertex: the next vertex click sets the angle
    def _arm_vertex(self):
        if getattr(self, "_observing", False):
            return
        self._observing = True
        Gui.Selection.addObserver(self)
        Gui.Selection.clearSelection()

    def _disarm_vertex(self):
        if getattr(self, "_observing", False):
            self._observing = False
            try:
                Gui.Selection.removeObserver(self)
            except Exception as _fw_err:
                _fw_log("revolvepm.py:453", _fw_err)

    def addSelection(self, doc, obj, sub, pnt):
        if self.arm2 and _alive(self.end2):
            self._pick2(doc, obj, sub)
            return
        if self.choice == OFFSET and _alive(self.end):
            o = App.getDocument(doc).getObject(obj)
            if sub.startswith("Face") or (not sub and o is not None and o.TypeId in ("App::Plane", "PartDesign::Plane")):
                try:
                    face = _ref_shape(o, sub, self.feat)
                    self.offset_face = ("%s@%s" % (sub or "Plane", o.Label), face)
                    self.offset_ref = (o, sub)
                    self._apply_offset(picked=True)
                except Exception as error:
                    App.Console.PrintError("FreeCAD: Offset From Surface: %s\n" % error)
                QtCore.QTimer.singleShot(0, Gui.Selection.clearSelection)
                if self.offset_face is not None:
                    self._disarm_vertex()
                self.sync()
            return
        if not sub.startswith("Vertex") or not _alive(self.end):
            return
        try:
            o = App.getDocument(doc).getObject(obj)
            p = _ref_shape(o, sub, self.feat)
            angle = angle_to_vertex(self.feat, p)
        except Exception as error:
            Gui.getMainWindow().statusBar().showMessage(str(error), 4000)
            return
        self.vertex = ("%s@%s" % (sub, o.Label), p)
        remember(self.feat, "", "Up To Vertex", (o, sub))
        spin = self.view.findChild(QtWidgets.QAbstractSpinBox, "revolveAngle")
        rev = self.view.findChild(QtWidgets.QCheckBox, "checkBoxReversed")
        if rev is not None and rev.isChecked() != (angle < 0):
            rev.setChecked(angle < 0)
        if spin is not None:
            spin.setProperty("rawValue", abs(angle))
            try:
                spin.editingFinished.emit()
            except Exception as _fw_err:
                _fw_log("revolvepm.py:493", _fw_err)
        QtCore.QTimer.singleShot(0, Gui.Selection.clearSelection)
        self._disarm_vertex()
        self.sync()

    def _apply_offset(self, picked=False):
        """The angle up to the face, less the offset, as the Blind angle. A pick turns the shorter way to its
        face; after that Direction 1 keeps the way it has, also when Reverse Direction was pressed."""
        if self.offset_face is None or not _alive(self.end):
            return
        if picked:
            self._shorter_way = self._picked1 = True        # until the offset fits: it may be larger than that turn at first
        try:
            feat = self.feat
            off, past = self.offset.value(), self.offset_reverse.isChecked()
            self._offset_error = ""
            try:
                exact = _parallel_end(feat, self.offset_face[1], off, past)
            except ValueError as error:
                # A partially typed unit like 10m in 10mm can temporarily
                # exceed the inner radius. Keep the pick and block OK.
                self._offset_error = str(error)
                Gui.getMainWindow().statusBar().showMessage(str(error), 4000)
                return
            if exact and self.offset_ref is not None:
                if not hasattr(feat, "SWParallelOffset"):
                    feat.addProperty("App::PropertyBool", "SWParallelOffset", "End Condition",
                                     "Trim first revolution to a parallel plane during recompute")
                    feat.setEditorMode("SWParallelOffset", 2)
                try:
                    create = parallel_trim(feat) is None
                    box = _prepare_trim(feat, self.offset_ref)
                    if create:
                        self._pending_trim = box
                except Exception as error:
                    self._offset_error = str(error)
                    Gui.getMainWindow().statusBar().showMessage(str(error), 4000)
                    return
                remember(feat, "", OFFSET, self.offset_ref, off, past)
                spin = self.view.findChild(QtWidgets.QAbstractSpinBox, "revolveAngle")
                spin.setProperty("rawValue", 180.0)
                spin.editingFinished.emit()
                feat.SWParallelOffset = True
                feat.touch()
                feat.Document.recompute()
                if not box.isValid() or box.Shape.isNull() or len(box.Shape.Solids) != 1:
                    self._offset_error = "Check the offset plane and the profile."
                return
            self._discard_pending_trim()
            if getattr(feat, "SWParallelOffset", False):
                feat.SWParallelOffset = False
            angle = angle_to_face(feat, self.offset_face[1], off, past)
            sense = self._sense()
            if not self._shorter_way and angle * sense < 0:
                angle = angle_to_face_way(feat, self.offset_face[1], sense, off, past) * sense
                _long_way(feat, True)
            else:
                _long_way(feat, False)
            self._shorter_way = False
        except OffsetTooLarge as error:         # maybe half typed: the pick stays, OK waits for a smaller one
            self._offset_error = str(error)
            Gui.getMainWindow().statusBar().showMessage(str(error), 4000)
            return
        except Exception as error:
            self.offset_face = self.offset_ref = None
            self._arm_vertex()
            self.sync()
            Gui.getMainWindow().statusBar().showMessage(str(error), 4000)
            return
        spin = self.view.findChild(QtWidgets.QAbstractSpinBox, "revolveAngle")
        rev = self.view.findChild(QtWidgets.QCheckBox, "checkBoxReversed")
        if rev is not None and rev.isChecked() != (angle < 0):
            rev.setChecked(angle < 0)
        said = ""
        if self.offset_ref is not None:         # before the angle: that rebuilds the feature
            said = _keep_offset(feat, "", self.offset_ref, off, past, getattr(self, "_picked1", False))
            self._picked1 = False
        if spin is not None:
            spin.setProperty("rawValue", abs(angle))
            try:
                spin.editingFinished.emit()
            except Exception as _fw_err:
                _fw_log("revolvepm.py:516", _fw_err)
        _keep_offset_up(feat)
        if said:
            Gui.getMainWindow().statusBar().showMessage(said, 8000)

    def removeSelection(self, *args):
        pass

    def setSelection(self, *args):
        pass

    def clearSelection(self, *args):
        pass

    def take_out(self, which):
        """Delete / Clear Selections in a pick box: the pick goes, the box takes the next one."""
        try:
            if which == "ref2" and self.choice2 == "Up To Surface" and self._native():
                self.ref2 = None
                remember(self.feat, "2", "")
                self._set_mode2(UP_TO_FACE)
                if self.face_button2 is not None and _alive(self.face_button2) and not self.face_button2.isChecked():
                    self.face_button2.click()
            elif which == "ref2":
                self.ref2 = None
                self.arm2 = True
                self._arm_vertex()
            elif which == "vertex":
                self.arm2 = False
                self.vertex = None
                self._arm_vertex()
            elif which == "offset":
                self.arm2 = False
                self.offset_face = None
                self._arm_vertex()
            else:
                self.arm2 = False
                self._arm_face()
            self.sync()
        except Exception as _fw_err:
            _fw_log("revolvepm.py:540", _fw_err)

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() == QtCore.QEvent.MouseButtonPress:
            try:
                if watched is self.box2.viewport():
                    self.take_out("ref2")
                elif watched is self.vertex_box.viewport():
                    self.arm2 = False
                    self.vertex = None
                    self._arm_vertex()
                elif watched is self.offset_box.viewport():
                    self.arm2 = False
                    self.offset_face = None
                    self._arm_vertex()
                elif watched is self.face_box.viewport():
                    self.arm2 = False
                    self._arm_face()
                self.sync()
            except Exception as _fw_err:
                _fw_log("revolvepm.py:557", _fw_err)
        return False

    def _flipped(self):
        from . import flipside
        return self.feat.TypeId == "PartDesign::Groove" and flipside.is_flipped(self.feat)

    def _radial_limit(self, which):
        # The native task can retain the last Blind shape after rejecting
        # a radial plane. Recover only when an exact angle exists.
        link = getattr(self.feat, "UpToFace" + which, None)
        if not link or link[0] is None:
            return
        obj, subs = link
        sub = subs[0] if subs else ""
        if not sub and obj.TypeId not in ("App::Plane", "PartDesign::Plane"):
            return
        try:
            face = _ref_shape(obj, sub, self.feat)
            angle = _radial_angle(self.feat, face, which)
        except Exception:
            return
        label = "%s@%s" % (sub or "Plane", otherbody.source(obj).Label)
        item = (label, face, (obj, sub))
        spin = self.view.findChild(QtWidgets.QAbstractSpinBox, "revolveAngle" + which)
        if spin is None:
            return
        other = self.face_button if which else self.face_button2
        waiting = other is not None and _alive(other) and other.isChecked()
        if which:
            self.ref2 = item
            self.choice2 = "Up To Surface"
            self._set_mode2(0)
        else:
            self.surface = item
            self.choice = "Up To Surface"
            self._set_mode("Blind")
        spin.setProperty("rawValue", angle)
        spin.editingFinished.emit()
        remember(self.feat, which, "Up To Surface", item[2])
        if waiting and _alive(other) and not other.isChecked():
            other.click()       # the change of type ends FreeCAD's picking; the other direction was still waiting for its face
        self.sync()

    def _own_angles(self):
        """Up To Surface as an exact angle where FreeCAD's own does not get there. It refuses most planes through the axis; with
        Flip side to cut it goes all the way round instead of stopping at the plane, and calls that valid."""
        if not self._native() or waiting_for_axis(self.feat) or not (self._flipped() or not self.feat.isValid()):
            return
        for which, box, button in (("", self.mode, self.face_button), ("2", self.mode2, self.face_button2)):
            if (box is not None and box.currentIndex() == UP_TO_FACE and
                    button is not None and not button.isChecked() and
                    (not which or self._native_face2())):
                self._radial_limit(which)

    def _tick(self):
        if not _alive(self.end):
            self.timer.stop()
            self._disarm_vertex()
            return
        from . import safetimer
        if safetimer.rebuilding():
            return          # the end's angle is a shape operation: at the next tick
        self._own_faces()
        self._own_angles()
        # FreeCAD re-shows its Mid Plane box and re-labels the angle on every mode change
        for w in (self.face_button, self.face_line, self.midplane):
            if w is not None and not w.isHidden():
                w.hide()
        if self._native():      # 26.3 re-shows its side rows on every side change
            for name in NATIVE_HIDE:
                w = self.view.findChild(QtWidgets.QWidget, name)
                if w is not None and _alive(w) and not w.isHidden():
                    w.hide()
        for name in ("labelAngle", "labelAngle2"):
            label = self.view.findChild(QtWidgets.QLabel, name)
            if label is not None and label.text() not in ("Angle", "") and not label.property("swlayout"):
                label.setText("Angle")      # pkg90: pmlayout shows the angle glyph instead
        # FreeCAD 26.3 fills its face names and unchecks its Face buttons with their signals blocked (QSignalBlocker in
        # onSelectionChanged / setSelectionMode), so the Up To Surface boxes would never hear of a picked face
        seen = tuple((w.text() if isinstance(w, QtWidgets.QLineEdit) else w.isChecked()) if w is not None and _alive(w)
                     else None for w in (self.face_line, self.face_button, self.face_line2, self.face_button2))
        if seen != getattr(self, "_faces_seen", seen):
            self._faces_seen = seen
            self.sync()
        self._faces_seen = seen
        self._profile_moved()

    def sync(self):
        if not _alive(self.end):
            return
        cur = self.current()
        if self.end.currentText() != cur:
            self.end.setCurrentIndex(max(0, self.end.findText(cur)))
        two = self._fc() == TWO
        if self.second.isChecked() != two:
            self.second.blockSignals(True)
            self.second.setChecked(two)
            self.second.blockSignals(False)
        self.vertex_box.setVisible(cur == "Up To Vertex")
        self.face_box.setVisible(cur == "Up To Surface")
        for w in (self.offset_box, self.offset, self.offset_reverse):
            w.setVisible(cur == OFFSET)
        if cur == OFFSET:
            self._fill(self.offset_box, self.offset_face[0] if self.offset_face else "", not self.offset_face)
        if cur == "Up To Vertex":
            text = self.vertex[0] if self.vertex else ""
            waiting = not self.vertex
            self._fill(self.vertex_box, text, waiting)
        if cur == "Up To Surface" and self.choice == "Up To Surface":
            self._fill(self.face_box, self.surface[0] if self.surface else "", not self.surface)
        elif cur == "Up To Surface":
            text = self._face_text(self.face_line, "")
            self._fill(self.face_box, text, not text or (self.face_button is not None and self.face_button.isChecked()))
        # Up To Vertex / Offset From Surface: the angle comes from the pick (SolidWorks shows no angle)
        picked = cur in ("Up To Vertex", OFFSET, "Up To Surface")
        for name in ("revolveAngle", "labelAngle"):
            w = self.view.findChild(QtWidgets.QWidget, name)
            if w is not None and _alive(w):
                if picked and not w.isHidden():
                    w.hide()
                elif cur in ("Blind", "Mid Plane") and w.isHidden():
                    w.show()
        c2 = self.choice2 or "Blind"
        if self.end2.currentText() != c2:
            self.end2.setCurrentIndex(max(0, self.end2.findText(c2)))
        self.end2.setVisible(two)
        self.box2.setVisible(two and c2 != "Blind")
        for w in (self.offset2, self.reverse2):
            w.setVisible(two and c2 == OFFSET)
        if two and c2 != "Blind":
            self.box2.setToolTip("Vertex: click the vertex Direction 2 goes up to" if c2 == "Up To Vertex"
                                 else "Face/Plane: click the face Direction 2 goes up to")
            if self._native_face2():
                text = self._face_text(self.face_line2, "2")
                self._fill(self.box2, text, not text or (self.face_button2 is not None and _alive(self.face_button2)
                                                         and self.face_button2.isChecked()))
            else:
                self._fill(self.box2, self.ref2[0] if self.ref2 else "", self.arm2 or not self.ref2)
        for w in (self.label2, self.angle2):
            if w is not None:
                pmfields.set_shown(w, two and c2 == "Blind")
        if self.limit_labels:
            from . import pmlayout
            for field, label, icon in self.limit_labels:
                show = not field.isHidden()
                if show:
                    if field is self.box2 and c2 == "Up To Vertex":
                        icon = "point"
                    label.setProperty(pmlayout.GLYPH, icon)
                    label.setToolTip(field.toolTip())
                    label.setPixmap(pmlayout.pixmap(icon))
                label.setVisible(show)

    def _fill(self, box, text, waiting):
        if box.count() != (1 if text else 0) or (text and box.item(0).text() != text):
            box.clear()
            if text:
                box.addItem(text)
        pmboxes.mark(box, waiting)


def _own_box(view, axis_box):
    """Axis of Revolution as a box of its own: the panel's box takes that title and a Direction 1
    title follows the axis box (as extrudepm's From box)."""
    panel = axis_box.box.parentWidget()
    group = panel
    while group is not None and not group.inherits("QSint::ActionGroup"):
        group = group.parentWidget()
    if group is None:
        return
    for header in group.findChildren(QtWidgets.QWidget):
        if header.inherits("QSint::TaskHeader"):
            labels = [l for l in header.findChildren(QtWidgets.QWidget)
                      if hasattr(l, "text") and callable(l.text) and l.text() == "Direction 1"]
            if labels:
                labels[0].setText("Axis of Revolution")
            break
    axis_box.title.hide()
    d1 = QtWidgets.QLabel("Direction1", panel)     # SolidWorks' Revolve writes Direction1 / Direction2 (no space)
    d1.setObjectName("SWStyle_Direction1Title")
    lay = panel.layout()
    lay.insertWidget(lay.indexOf(axis_box.box) + 1, d1)
    extrudepm.section_header(d1)


def install(view):
    feat = extrudepm._edited()
    if feat is None or feat.TypeId not in TYPES:
        return
    combo = view.findChild(QtWidgets.QComboBox, "axis")
    if combo is None or combo.property(DONE):
        return
    combo.setProperty(DONE, True)
    fresh = _just_made(feat)     # made by the command just now (not an edit)
    axis_box = AxisBox(view, combo, view.findChild(QtWidgets.QLabel, "textLabel1"), fresh, feat)
    rev = view.findChild(QtWidgets.QCheckBox, "checkBoxReversed")
    mode = view.findChild(QtWidgets.QComboBox, "changeMode")
    if rev is not None and mode is not None:
        extrudepm.ReverseButton(view, rev, mode)
    if mode is not None:
        axis_box.fields = RevolveFields(view, mode, feat)
    try:
        _own_box(view, axis_box)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: revolve boxes: %s\n" % error)
    if feat.TypeId == "PartDesign::Groove":
        angle = view.findChild(QtWidgets.QAbstractSpinBox, "revolveAngle")
        if angle is not None:
            try:
                extrudepm._flip_side(view, angle)     # SolidWorks 2024: Cut-Revolve's Flip side to cut
            except Exception as error:
                App.Console.PrintLog("FreeCAD: Cut-Revolve Flip side to cut: %s\n" % error)
    _hide_native(view, feat)
    tidy = QtCore.QTimer(combo)
    tidy.timeout.connect(lambda: _alive(view) and _hide_native(view, feat))
    tidy.start(150)


def _hide_native(view, feat):
    """FreeCAD's rows SolidWorks' page does not have. 26.3's Start is one: SolidWorks' Revolve has no From (a revolve
    that has a start keeps the rows)."""
    extrudepm._hide_native_extras(view)
    try:
        from . import contours
        contours.hide_start_rows(view, feat)
    except ReferenceError:
        pass        # the feature is gone, its page is closing


_made = {}


def _just_made(feat):
    # The command owns only the first panel. A quick second edit must
    # preserve the axis the user just accepted.
    step = _made.pop(feat.Document.Name + "." + feat.Name, None)
    return step is not None and step == App.getActiveTransaction()     # not one an import or a macro added


# Track only constraints created with global links. Legacy LinkSub fields
# recorded a one-time decision and may have been edited independently.
_follow = {}


def _watch(feat):
    _follow.setdefault(feat.Document.Name, {}).setdefault(feat.Name, {})


def _key(obj, frame):
    pl = _parent_frame(obj) if hasattr(obj, "Shape") else obj.getGlobalPlacement()
    delta = frame.inverse().multiply(pl)
    return (obj.Name, tuple(delta.Base), tuple(delta.Rotation.Q),
            obj.Shape.hashCode() if hasattr(obj, "Shape") else None)


def _long_way(feat, on):
    """Offset From Surface that goes round the longer way to its face (Reverse Direction pressed after the pick):
    the offset is then taken off that way. Kept on the feature; parts saved without it keep their shape."""
    if on and "SWEndLongWay" not in feat.PropertiesList:
        feat.addProperty("App::PropertyBool", "SWEndLongWay", "End Condition", "Goes the longer way round to its end")
        feat.setEditorMode("SWEndLongWay", 2)
    if "SWEndLongWay" in feat.PropertiesList and feat.SWEndLongWay != bool(on):
        feat.SWEndLongWay = bool(on)


def _refresh_ends(feat, seen):
    if (feat.TypeId not in TYPES or getattr(feat, "SideType", "") == "Symmetric"
            or any(axis.feature == feat and _alive(axis.combo) for axis in tuple(_AXIS_BOXES))):
        return
    updates = {}
    keys = {}
    two = getattr(feat, "SideType", "") == "Two sides"
    for which in (("", "2") if two else ("",)):
        end = recall(feat, which)
        if not end or end[0] not in ("Up To Vertex", OFFSET, "Up To Surface"):
            continue
        if (getattr(feat, "Type" + which, "") != "Angle" or
                feat.getTypeIdOfProperty("SWEndRef" + which) != "App::PropertyLinkSubGlobal"):
            continue
        prop = "Angle" + which
        if any(name.split(".")[0] == prop for name, expr in feat.ExpressionEngine):
            continue
        if not end[1]:
            raise ValueError("Missing reference for " + end[0])
        choice, (obj, sub), off, reverse = end
        frame = _parent_frame(feat)
        key = (choice, sub, off, reverse, _key(obj, frame), tuple(feat.Base),
               tuple(feat.Axis), feat.Profile[0].Shape.hashCode(), feat.Reversed)
        keys[which] = key
        if key == seen.get(which):
            continue
        ref = _ref_shape(obj, sub, feat)
        if (not which and choice == OFFSET and getattr(feat, "SWParallelOffset", False)
                and not two):
            exact = _parallel_end(feat, ref, off, reverse)
            if not exact:
                raise ValueError("The profile or reference no longer permits a parallel offset.")
            angle = 180.0 if getattr(feat, "SWNativeTrim", False) else exact[0]
        elif choice == "Up To Surface":
            angle = _radial_angle(feat, ref, which)
        elif which:
            sense = 1 if feat.Reversed else -1
            angle = (angle_round(feat, ref, sense) if choice == "Up To Vertex"
                     else angle_to_face_way(feat, ref, sense, off, reverse))
        elif choice == OFFSET and getattr(feat, "SWEndLongWay", False):
            angle = angle_to_face_way(feat, ref, -1 if feat.Reversed else 1, off, reverse)
        else:
            angle = (angle_to_vertex(feat, ref) if choice == "Up To Vertex"
                     else angle_to_face(feat, ref, off, reverse))
            angle *= -1 if feat.Reversed else 1
            if angle < 0:
                angle += 360
        if angle <= 1e-6 or angle > 360:
            raise ValueError("Invalid revolve end angle")
        if abs(getattr(feat, prop).Value - angle) > 1e-6:
            updates[prop] = angle
    if (updates and two and feat.Type == "Angle" and feat.Type2 == "Angle" and
            updates.get("Angle", feat.Angle.Value) + updates.get("Angle2", feat.Angle2.Value) > 360.000001):
        raise ValueError(SWEEP_LIMIT)
    for prop, value in updates.items():
        setattr(feat, prop, value)
    seen.clear()
    seen.update(keys)


class _AppObserver:
    def slotRecomputedObject(self, feat):
        # Only legacy offsets without a native end cut used observer trimming.
        if (feat.TypeId != "PartDesign::Revolution" or not getattr(feat, "SWParallelOffset", False)
                or getattr(feat, "SWNativeTrim", False)):
            return
        try:
            _trim_first_turn(feat)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: check the Revolve offset: %s\n" % error)

    def slotDeletedDocument(self, doc):
        _follow.pop(doc.Name, None)

    def after_restore(self, doc):
        for type_id in TYPES:
            for obj in doc.findObjects(type_id):
                if hasattr(obj, "SWEndRef") or hasattr(obj, "SWEndRef2"):
                    _watch(obj)

    def slotBeforeRecomputeDocument(self, doc):
        entries = _follow.get(doc.Name)
        if not entries or doc.Restoring or getattr(doc, "Transacting", False):
            return
        for name, seen in tuple(entries.items()):
            feat = doc.getObject(name)
            if feat is None:
                continue
            try:
                _refresh_ends(feat, seen)
            except Exception as exc:
                message = str(exc)
                if seen.get("warning") != message:
                    seen["warning"] = message
                    App.Console.PrintWarning("FreeCAD: %s retained its previous angle. "
                                             "Check the end reference. %s\n" % (feat.Label, message))

    def slotCreatedObject(self, obj):
        try:
            if (obj.TypeId in TYPES and not obj.Document.Restoring
                    and not getattr(obj.Document, "Transacting", False)):
                _made[obj.Document.Name + "." + obj.Name] = App.getActiveTransaction()      # the command's undo step
        except Exception as _fw_err:
            _fw_log("revolvepm.py:686", _fw_err)


_observers = []


def startup():
    cleansketch.install()       # first: what the others look at is built from a clean sketch
    axisside.install()
    turnends.install()          # Up To Surface ends on its face
    if not _observers:
        o = _AppObserver()
        App.addDocumentObserver(o)
        _observers.append(o)
        from . import restorehook
        restorehook.on_restored(o.after_restore)
        for doc in App.listDocuments().values():
            if not doc.Restoring and restorehook.fired(doc.Name):
                o.after_restore(doc)
