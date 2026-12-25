# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Hole Wizard's and the Hole Series' pages in an assembly, for a new hole and for Edit Feature.

The Hole Wizard's is the page of a part's hole (holespec.HoleSpecPanel) with its Type and Positions tabs; the Hole
Series' is asmfeature.HoleSeriesPanel with its five tabs. The positions are clicks on faces of the components and not a
sketch; Spots shows them on both pages: the list with Delete and Clear Selections, the X, Y and Z of the one that is
chosen, and a ring in the view for each, which can be dragged along the faces. The Hole Wizard's page changes nothing of
the assembly before OK, so Cancel has nothing to take back.
Mod/FreeWorks AsmHolePage = False: the pages as they were (no change of a hole's size or place afterwards)."""
import json
import math

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import asmcore as ac
from . import asmfeature as af
from . import asmholekinds, asmlook, asmsubcut, holeends, holeposition, holespec, pmboxes, selguard, viewpixel

V = App.Vector
SETTING = "AsmHolePage"
SIZED_ENDS = ("Up To Vertex", "Up To Surface", "Offset From Surface")
REACH = 9           # pixels: how close to the middle of a ring a press takes hold of it
CHOSEN = (1.0, 0.55, 0.0)
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def enabled():
    from . import paths
    return paths.params().GetBool(SETTING, True)


# ----------------------------------------------------------------------------- places on faces
def place_on(shape, point):
    """(point on the face, the way out of the material there) for a pick on a face, or None for another shape."""
    if shape is None or shape.ShapeType != "Face":
        return None
    p = V(point) if point is not None else shape.CenterOfMass
    u, v = shape.Surface.parameter(p)
    n = shape.normalAt(u, v)
    n.normalize()
    return shape.Surface.value(u, v), n


def place_in_ring(asm, comp, edge):
    """The same for a pick on a round edge of a flat face: its centre, so that a hole goes on one that is there."""
    if edge is None or edge.ShapeType != "Edge" or edge.Curve.TypeId != "Part::GeomCircle":
        return None
    centre, radius = edge.Curve.Center, edge.Curve.Radius
    for face in _shown(comp).Faces:
        if face.Surface.TypeId != "Part::GeomPlane" or abs(face.Surface.Axis.cross(edge.Curve.Axis).Length) > 1e-6:
            continue
        for other in face.Edges:
            curve = other.Curve
            if curve.TypeId == "Part::GeomCircle" and abs(curve.Radius - radius) < 1e-6 and \
                    (curve.Center - centre).Length < 1e-6:
                n = face.normalAt(0, 0)
                n.normalize()
                return V(centre), n
    return None


def not_cut(asm, comp):
    """Why a hole can't start on this component, or ""."""
    if comp in ac.components(asm) and (comp.TypeId == "App::Link" or ac.is_subassembly(comp) and asmsubcut.on()):
        return ""
    # a part made in the assembly's own file
    return "An assembly's hole does not cut %s. Make the hole in the part." % comp.Label


def _shown(comp):
    """A component's shape in the assembly, with the holes the assembly has cut into it."""
    if isinstance(comp, asmsubcut.Inner):
        return af._local(comp.LinkedObject).transformed(comp.Placement.toMatrix())
    return ac.element(comp, "") or af.global_shape(comp)


def is_flat_there(asm, point, normal):
    """A flat face of a component goes through the point, square to the normal (False: a round one, or none)."""
    import Part
    spot = Part.Vertex(point)
    for comp in af._links(asm):
        try:
            shape = af.global_shape(comp)
            box = shape.BoundBox
            box.enlarge(1e-3)
            if not box.isInside(point):
                continue
            for face in shape.Faces:
                if face.Surface.TypeId == "Part::GeomPlane":
                    continue
                box = face.BoundBox
                box.enlarge(1e-3)
                if box.isInside(point) and face.distToShape(spot)[0] < 1e-4:
                    n = place_on(face, point)[1]
                    if n.cross(normal).Length < 1e-4:
                        return False
        except Exception as error:
            _fw_log("asmholepage:flat", error)
    return True


def _outline(size):
    """65 points round a ring, or round a slot along x: (length, width)."""
    long, wide = size if isinstance(size, tuple) else (size, size)
    r, half = wide / 2.0, max(long - wide, 0.0) / 2.0
    turns = [(i - (i > 32)) * math.pi / 32 - math.pi / 2 for i in range(65)]
    return [(math.cos(a) * r + (half if i <= 32 else -half), math.sin(a) * r, 0.0) for i, a in enumerate(turns)] \
        if half else [(math.cos(i * math.pi / 32) * r, math.sin(i * math.pi / 32) * r, 0.0) for i in range(65)]


class _Rings:
    """What is drawn in the view for the positions. Not in the document, not to be picked."""

    def __init__(self, asm):
        self.node = self.scene = None
        try:
            self.view = Gui.getDocument(asm.Document.Name).activeView()
            self.scene = self.view.getSceneGraph()
        except Exception as error:
            self.view = None
            _fw_log("asmholepage:view", error)

    def clear(self):
        try:
            if self.node is not None and self.scene.findChild(self.node) >= 0:
                self.scene.removeChild(self.node)
        except Exception as error:      # (the window is gone)
            _fw_log("asmholepage:rings", error)
        self.node = None

    def draw(self, points, normals, sizes, chosen, turned=None):
        """sizes: the diameters of the rings, or (length, width) for a slot, the largest last. turned(normal): the
        rotation from the z axis to a face, for what is not round."""
        from pivy import coin
        hp = holeposition
        self.clear()
        if self.scene is None or not points:
            return
        root = coin.SoSeparator()
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        depth = coin.SoDepthBuffer()
        depth.test = False
        depth.write = False
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        outlines = []
        for size in sizes:
            corners = coin.SoCoordinate3()
            corners.point.setValues(0, 65, _outline(size))
            outlines.append(corners)
        ring = coin.SoLineSet()
        ring.numVertices.setValue(65)
        disc = coin.SoFaceSet()
        disc.numVertices.setValue(64)
        blend = coin.SoTransparencyType()
        blend.value = coin.SoTransparencyType.BLEND
        for child in (pick, depth, light, blend):
            root.addChild(child)
        for row, (point, normal) in enumerate(zip(points, normals)):
            one = coin.SoSeparator()
            at = coin.SoTransform()
            at.translation.setValue(*point)
            at.rotation.setValue(*(turned(normal) if turned else App.Rotation(V(0, 0, 1), normal)).Q)
            one.addChild(at)
            for i, corners in enumerate(outlines):
                part = coin.SoSeparator()
                part.addChild(corners)
                if i == len(outlines) - 1:
                    fill = coin.SoSeparator()
                    look = coin.SoMaterial()
                    look.diffuseColor.setValue(*hp.SW_FILL)
                    look.transparency.setValue(hp.SW_FILL_TRANSPARENCY)
                    fill.addChild(look)
                    fill.addChild(disc)
                    part.addChild(fill)
                color = coin.SoBaseColor()
                color.rgb.setValue(*(CHOSEN if row == chosen else hp.SW_RIM))
                line = coin.SoDrawStyle()
                line.lineWidth = 2.5 if row == chosen else 1.5
                for child in (color, line, ring):
                    part.addChild(child)
                one.addChild(part)
            dot = coin.SoBaseColor()
            dot.rgb.setValue(*(CHOSEN if row == chosen else hp.SW_RIM))
            style = coin.SoDrawStyle()
            style.pointSize = 7.0 if row == chosen else 5.0
            middle = coin.SoCoordinate3()
            middle.point.set1Value(0, 0.0, 0.0, 0.0)
            for child in (dot, style, middle, coin.SoPointSet()):
                one.addChild(child)
            root.addChild(one)
        self.scene.addChild(root)
        self.node = root


class _Grab(QtCore.QObject):
    """The mouse in the view while a page with positions is open."""

    def __init__(self, spots, widget):
        super().__init__(widget)
        self.spots = spots

    def eventFilter(self, widget, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        try:
            return self.spots is not None and self.spots.mouse(widget, event)
        except Exception as error:
            _fw_log("asmholepage:mouse", error)
            return False


class Spots:
    """The positions of a page. panel has asm, points, normals (lists, changed in place here), list and error; sizes()
    gives the diameters to draw, placing() when the view is ours, may_go(normal, row) why a hole can't go that way or "".
    holes: the component's name where a Hole Series goes on from a hole that is there; such a place can't be moved.
    turned: see _Rings.draw."""

    def __init__(self, panel, sizes, placing=lambda: True, may_go=lambda normal, row: "", holes=(), turned=None):
        self.panel, self.sizes, self.placing, self.may_go, self.turned = panel, sizes, placing, may_go, turned
        self.names = [""] * len(panel.points)
        self.holes = list(holes) or [""] * len(panel.points)
        self.held = self.pressed = None
        self.moved = self.busy = False
        box = self.box = QtWidgets.QWidget()
        box.setObjectName("FW_AsmHoleXYZ")
        form = QtWidgets.QFormLayout(box)
        form.setContentsMargins(0, 0, 0, 0)
        self.fields = []
        for i, axis in enumerate("XYZ"):
            field = holespec._length(box, "FW_AsmHole" + axis)
            field.setRange(-1e6, 1e6)
            field.setToolTip("%s of the chosen hole, in the assembly" % axis)
            field.valueChanged.connect(lambda value, i=i: self._typed(i, value))
            form.addRow(axis + ":", field)
            self.fields.append(field)
        self.round_note = QtWidgets.QLabel("On a round face: drag its ring to move the hole.", box)
        self.round_note.setWordWrap(True)
        form.addRow(self.round_note)
        self.rings = _Rings(panel.asm)
        pmboxes.bind(panel.list, self.remove, self.clear)
        panel.list.setToolTip("The holes: click one to change its place or to delete it")
        panel.list.currentRowChanged.connect(lambda _row: self._chosen())
        self.grab = self.port = None
        try:
            self.port = self.rings.view.graphicsView().viewport()
            self.grab = _Grab(self, self.port)
            self.port.installEventFilter(self.grab)
        except Exception as error:
            _fw_log("asmholepage:viewport", error)
        vo = panel.asm.ViewObject
        self.movement = getattr(vo, "EnableMovement", None)
        if self.movement:
            vo.EnableMovement = False       # a click that slips must not carry the component away
        self.show()

    def close(self):
        self.rings.clear()
        if self.grab is not None:
            self.grab.spots = None
            try:
                self.port.removeEventFilter(self.grab)
                self.grab.deleteLater()
            except RuntimeError as error:       # (the window is gone, the filter with it)
                _fw_log("asmholepage:closed", error)
            self.grab = self.port = None
        if self.movement:
            try:
                self.panel.asm.ViewObject.EnableMovement = True
            except (ReferenceError, RuntimeError, AttributeError) as error:
                _fw_log("asmholepage:movement", error)
            self.movement = None

    # ---- the list
    def text(self, row):
        from . import pmlength
        doc = self.panel.asm.Document
        at = ", ".join(pmlength.doc_length_text(x, doc=doc, with_unit=False) for x in self.panel.points[row])
        return ("(%s)  %s" % (at, self.names[row])) if self.names[row] else "(%s)" % at

    def show(self, row=None):
        """The list, the fields and the rings anew; row: the hole to choose."""
        box = self.panel.list
        keep = box.currentRow() if row is None else row
        self.busy = True
        try:
            box.clear()
            for i in range(len(self.panel.points)):
                box.addItem(self.text(i))
                box.item(i).setToolTip(box.item(i).text())
            box.setCurrentRow(min(keep, box.count() - 1))
        finally:
            self.busy = False
        self._chosen()

    def add(self, point, normal, name="", hole=""):
        self.panel.points.append(V(point))
        self.panel.normals.append(V(normal))
        self.names.append(name)
        self.holes.append(hole)
        self.show(len(self.panel.points) - 1)

    def move(self, row, point, normal, name=None):
        self.panel.points[row], self.panel.normals[row] = V(point), V(normal)
        if name is not None:
            self.names[row] = name
        self.show(row)

    def remove(self, row):
        if 0 <= row < len(self.panel.points):
            for rows in (self.panel.points, self.panel.normals, self.names, self.holes):
                rows.pop(row)
            self.show(max(row - 1, 0))

    def clear(self):
        for rows in (self.panel.points, self.panel.normals, self.names, self.holes):
            del rows[:]
        self.show()

    # ---- the chosen hole
    def _chosen(self):
        if self.busy:
            return
        row = self.panel.list.currentRow()
        there = 0 <= row < len(self.panel.points) and not self.holes[row]
        self.box.setVisible(there)
        if there:
            normal, point = self.panel.normals[row], self.panel.points[row]
            flat = is_flat_there(self.panel.asm, point, normal)
            across = max(range(3), key=lambda i: abs(normal[i]))        # the face gives this one
            form = self.box.layout()
            for i, field in enumerate(self.fields):
                on = flat and i != across
                field.setVisible(on)
                form.labelForField(field).setVisible(on)
                field.blockSignals(True)
                field.setValue(point[i])
                field.blockSignals(False)
            self.round_note.setVisible(not flat)
        self.draw()

    def _typed(self, axis, value):
        row = self.panel.list.currentRow()
        if self.busy or not 0 <= row < len(self.panel.points):
            return
        old, normal = self.panel.points[row], self.panel.normals[row]
        point = V(old)
        point[axis] = value
        across = max(range(3), key=lambda i: abs(normal[i]))
        point[across] = old[across] - sum((point[i] - old[i]) * normal[i] for i in range(3) if i != across) / normal[across]
        self.move(row, point, normal)

    def draw(self):
        try:
            sizes = self.sizes() or [5.0]
        except Exception as error:
            _fw_log("asmholepage:sizes", error)
            sizes = [5.0]
        try:
            self.rings.draw(self.panel.points, self.panel.normals, sizes, self.panel.list.currentRow(), self.turned)
        except Exception as error:
            _fw_log("asmholepage:draw", error)

    # ---- dragging a ring
    def _pixel(self, widget, event):
        dpr = widget.devicePixelRatioF()
        pos = event.position()
        return pos.x() * dpr, (widget.height() - pos.y()) * dpr

    def _at(self, x, y, reach):
        best = None
        for row, point in enumerate(self.panel.points):
            px, py = viewpixel.on_screen(self.rings.view, point)
            away = math.hypot(px - x, py - y)
            if away <= reach and (best is None or away < best[0]):
                best = (away, row)
        return None if best is None else best[1]

    def under(self, x, y):
        """(point, normal, name) of the face under the pixel, or None."""
        info = self.rings.view.getObjectInfo((int(x), int(y)))
        root = (info or {}).get("ParentObject")
        if root is None:
            return None
        ref = ac.reference(self.panel.asm, root, info.get("SubName") or "")
        if ref is None or not_cut(self.panel.asm, ref[0]):
            return None
        shape = ac.element(*ref)
        place = place_on(shape, V(info["x"], info["y"], info["z"]))
        return None if place is None else place + (named(ref),)

    def mouse(self, widget, event):
        kind = event.type()
        if self.held is None:
            if kind not in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick) or \
                    event.button() != QtCore.Qt.LeftButton or event.modifiers() != QtCore.Qt.NoModifier or \
                    not self.placing():
                return False
            x, y = self._pixel(widget, event)
            row = self._at(x, y, REACH * widget.devicePixelRatioF())
            if row is None:
                return False
            self.held, self.pressed, self.moved = row, (x, y), False
            self.panel.list.setCurrentRow(row)
            return True
        if kind == QtCore.QEvent.MouseMove:
            x, y = self._pixel(widget, event)
            if not self.moved and math.hypot(x - self.pressed[0], y - self.pressed[1]) < 3 * widget.devicePixelRatioF():
                return True
            self.moved = True
            place = None if self.holes[self.held] else self.under(x, y)
            if place is not None and not self.may_go(place[1], self.held):
                self.move(self.held, *place)
            return True
        if kind == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
            self.held = None
            return True
        return False


def named(ref):
    return "%s@%s" % (ref[1].split(".")[-1], ref[0].Label)


class _Clicks:
    """Every click on the model by itself: two quick ones are two holes."""

    def __init__(self, page):
        self.page = page

    def addSelection(self, doc, obj, sub, pnt):
        page = self.page
        point = V(*pnt) if pnt else None
        page.asm.Document.Name      # its document closed: this raises here and selguard drops the observer
        QtCore.QTimer.singleShot(0, lambda: selguard.quiet(
            lambda: page.done or page.take(page.asm.Document.getObject(obj), sub, point)))


class _Turn(QtCore.QObject):
    """Tab turns the slots, as on a part's Positions page."""

    def __init__(self, page):
        super().__init__()
        self.page = page

    def eventFilter(self, obj, event):
        page = self.page
        if not isinstance(event, QtCore.QEvent) or page.done or page.tabs.currentIndex() != 1 or not page._is_slot() or \
                not holeposition.turns_slot(obj, event):
            return False
        page.turn_slot()
        return True


# ----------------------------------------------------------------------------- the page
class AsmHolePage(holespec.HoleSpecPanel):
    def __init__(self, asm, feat=None):
        self.asm, self.feat, self.doc = asm, feat, asm.Document
        self.first = None           # a face clicked on the Type tab: OK makes one hole there
        self.spots = None
        self.points, self.normals = [], []
        self.scope_parts = []
        spec = af.json_spec(feat) if feat is not None else None
        if feat is not None:
            self.points = [V(p) for p in feat.Points]
            ways = [V(*n) for n in spec.pop("normals", None) or []]
            self.normals = ways if len(ways) == len(self.points) else [V(feat.Normal) for _p in self.points]
            for n in self.normals:
                n.normalize()
        super().__init__(None)
        if feat is not None:
            spec.pop(asmholekinds.MARK, None)
            self.spec = dict(holespec.DEFAULT, **dict(spec, reverse=bool(feat.Reversed)))
            self.was = dict(self.spec)
            self._load()
            self._note_face()
        else:
            self.spec["slot_angle"] = 0.0
            self.spec.pop("slot_angles", None)      # (of the hole made or changed last)
        self._target = None
        Gui.Selection.removeObserver(self.observer)
        self.observer = _Clicks(self)
        Gui.Selection.addObserver(self.observer, 0)
        self.spots = Spots(self, lambda: self._sizes(), lambda: self.tabs.currentIndex() == 1,
                           turned=lambda normal: asmholekinds.turned(self._marked(), normal, normal))
        self.xyz_place.addWidget(self.spots.box)
        self.turner = _Turn(self)
        QtWidgets.QApplication.instance().installEventFilter(self.turner)

    # ---- the Type tab
    def _scope_group(self, page):
        """SolidWorks' Feature Scope of an assembly's hole: Auto-select, or the components it cuts."""
        from . import asmpm
        self.scope = QtWidgets.QWidget(page)
        self.scope.setObjectName(holespec.PANEL + "FeatureScope")
        lay = QtWidgets.QVBoxLayout(self.scope)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(holespec._bold(self.scope, "Feature Scope"))
        self.auto = QtWidgets.QCheckBox("Auto-select", self.scope)
        self.auto.setObjectName("FW_AsmWizardAuto")
        self.auto.setToolTip("The hole cuts every component it goes through")
        self.auto.setChecked(self.feat is None or self.feat.AutoSelect)
        lay.addWidget(self.auto)
        self.scope_box = QtWidgets.QListWidget(self.scope)
        self.scope_box.setObjectName("FW_AsmWizardScope")
        self.scope_box.setFixedHeight(asmpm._rows(self.scope_box, 3))
        self.scope_box.setToolTip("Click the components to cut in the graphics area")
        lay.addWidget(self.scope_box)
        pmboxes.bind(self.scope_box, self._scope_remove, self._scope_clear)
        if not self.auto.isChecked():
            self.scope_parts = [c for c in ac.components(self.asm) + asmsubcut.parts(self.asm) if c.Name in self.feat.Scope]
        self.auto.toggled.connect(lambda _on: self._scope_shown())
        self._scope_shown()

    def _scope_shown(self):
        self.scope_box.clear()
        for comp in self.scope_parts:
            self.scope_box.addItem(comp.Label)
        self.scope_box.setVisible(not self.auto.isChecked())
        pmboxes.mark(self.scope_box, not self.auto.isChecked(), need=not self.auto.isChecked() and not self.scope_parts)

    def _scope_remove(self, row):
        if 0 <= row < len(self.scope_parts):
            self.scope_parts.pop(row)
            self._scope_shown()

    def _scope_clear(self):
        self.scope_parts = []
        self._scope_shown()

    def _note_face(self):
        if self.feat is not None:
            self.face_note.setText("Editing %s." % self.feat.Label)
        elif self.first is not None:
            self.face_note.setText("The hole goes on %s." % self.first[2])
        else:
            self.face_note.setText("")

    def _marked(self):
        """The choices with the mark of a hole that is made as in a part."""
        return dict(self.spec, **{asmholekinds.MARK: True})

    def _sizes(self):
        """What the hole shows on its face: diameters, or (length, width) for a slot."""
        spec = self._marked()
        dims = asmholekinds.own_dims(spec)
        if dims is None:
            sizes = holeposition._diameters(spec)
            return [asmholekinds.thread_diameter(spec)] if asmholekinds.thread_removed(spec) else sizes
        wide = [dims["diameter"]] + ([dims["cut_diameter"]] if dims["cut"] else [])
        return [(dims["slot"] + w - dims["diameter"], w) for w in wide] if "slot" in dims else wide

    def _load(self):
        super()._load()
        if self.spots is not None:
            self.spots.draw()

    def _queue_preview(self):
        if self.spots is not None:
            self.spots.draw()

    # ---- the Positions tab
    def _positions_page(self):
        page = super()._positions_page()
        self.list = QtWidgets.QListWidget(page)
        self.list.setObjectName("FW_AsmWizardPoints")
        self.list.setFixedHeight(self.list.fontMetrics().lineSpacing() * 5 + 8)
        self.positions_note.setText(
            "Click a face of a component for each hole. On a round face the hole goes square to it; a click on a round "
            "edge puts the hole in its middle.\n\nDrag a ring to move its hole, or choose it in the list and type where "
            "it goes. Click on the 'Type' tab to define the hole's type and size.")
        lay = page.layout()
        at = lay.indexOf(self.error)
        lay.insertWidget(at, self.list)
        holder = QtWidgets.QWidget(page)
        self.xyz_place = QtWidgets.QVBoxLayout(holder)
        self.xyz_place.setContentsMargins(0, 0, 0, 0)
        lay.insertWidget(at + 1, holder)
        self.angle_row = QtWidgets.QWidget(page)
        row = QtWidgets.QFormLayout(self.angle_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.slot_angle = QtWidgets.QDoubleSpinBox(self.angle_row)
        self.slot_angle.setObjectName("FW_AsmSlotAngle")
        self.slot_angle.setRange(0.0, 359.99)
        self.slot_angle.setWrapping(True)
        self.slot_angle.setSuffix(" °")
        self.slot_angle.setKeyboardTracking(False)
        self.slot_angle.setToolTip("Turns the slots on their faces. Tab in the graphics area turns them 90° clockwise")
        self.slot_angle.valueChanged.connect(self._angle_typed)
        row.addRow("Slot angle:", self.slot_angle)
        lay.insertWidget(at + 2, self.angle_row)
        return page

    def _angle_typed(self, value):
        self.spec["slot_angle"] = value
        self.spec.pop("slot_angles", None)
        self.spots.draw()

    def turn_slot(self):
        self.slot_angle.setValue((holeposition.slot_angle(self.spec) - 90.0) % 360.0)

    def _tab(self, index):
        if index == 1 and self._refused():
            return
        first = self.first if index == 1 else None
        if first is not None:
            self.first = None
            self._note_face()
        # A wrapping note on the Type page would keep that page's full height reserved behind the short Positions page.
        self.face_note.setVisible(index == 0 and bool(self.face_note.text()))
        super()._tab(index)
        self.angle_row.setVisible(self._is_slot())
        self.slot_angle.blockSignals(True)
        self.slot_angle.setValue(holeposition.slot_angle(self.spec))
        self.slot_angle.blockSignals(False)
        if first is not None:
            self.spots.add(*first)
        pmboxes.mark(self.list, True)

    # ---- clicks on the model
    def take(self, root, sub, point):
        if root is None or not sub:
            return
        ref = ac.reference(self.asm, root, sub)
        shape = ac.element(*ref) if ref else None
        if ref is None:
            return
        if self.tabs.currentIndex() == 0:
            need = holeends.needs(self.spec.get("end"))
            if need and not self.spec.get("end_target"):
                self._take_end(ref, shape, point, need)
                return
            if not self.auto.isChecked():
                comp = ref[0]
                Gui.Selection.clearSelection()
                why = not_cut(self.asm, comp)
                if why:
                    self._creation_error(why)
                    return
                self.cut_error.hide()
                self.scope_parts = [c for c in self.scope_parts if c is not comp] + \
                    ([] if comp in self.scope_parts else [comp])
                self._scope_shown()
                return
        try:
            place = place_on(shape, point) or place_in_ring(self.asm, ref[0], shape)
        except Exception as error:
            _fw_log("asmholepage:place", error)
            place = None
        why = not_cut(self.asm, ref[0])
        if self.tabs.currentIndex() == 0:
            if why and not self.points:
                self._creation_error(why)
            elif place is not None and not self.points:
                self.first = place + (named(ref),)
                self.cut_error.hide()
                self._note_face()
            return
        Gui.Selection.clearSelection()
        if why or place is None:
            self._creation_error(why or "Click a face, or a round edge of a flat face.")
            return
        self.error.hide()
        self.spots.add(*place, named(ref))

    def _take_end(self, ref, shape, point, need):
        """The vertex or face that the hole goes up to: a point of it, kept in the component's own frame."""
        if shape is None or shape.ShapeType != need:
            self._creation_error("Click the %s the hole goes up to." % ("vertex" if need == "Vertex" else "face"))
        else:
            comp = ref[0]
            at = shape.Point if need == "Vertex" else place_on(shape, point)[0]
            local = comp.Placement.inverse().multVec(at)
            self.spec["end_target"] = "%s:%s" % (comp.Label, ref[1].split(".")[-1])
            self.spec["end_ref"] = "%s|%.6f,%.6f,%.6f" % (comp.Name, local.x, local.y, local.z)
            self.cut_error.hide()
            self._load()
        Gui.Selection.clearSelection()

    def picked(self):
        pass        # (every click comes to take)

    def _target_ready(self):
        need = holeends.needs(self.spec.get("end"))
        if not need or (self.spec.get("end_target") and self.spec.get("end_ref")):
            return True
        self._to_type("Click the %s the hole goes up to." % ("vertex" if need == "Vertex" else "face"))
        return False

    def _assembly_lacks(self):
        return ""           # (asmfeature.wizard_holes makes all that a part has)

    def _is_slot(self):
        return self.spec.get("kind") in asmholekinds.SLOTS

    def _refused(self):
        """What the Type tab asks for is not complete: that tab stays, with the reason on it."""
        return not self._target_ready()

    def _to_type(self, message):
        self.tabs.blockSignals(True)
        self.tabs.setCurrentIndex(0)
        self.tabs.blockSignals(False)
        if self.pages.currentIndex() != 0:
            super()._tab(0)
        self._creation_error(message)

    # ---- OK and Cancel
    def _values(self):
        """What the feature gets, or None with the reason on the page."""
        if self._refused():
            return None
        points, normals = list(self.points), list(self.normals)
        if self.first is not None and not points:
            points, normals = [self.first[0]], [self.first[1]]
        if not points:
            self.tabs.setCurrentIndex(1)
            self._creation_error("Click a face for the hole.")
            return None
        auto = self.auto.isChecked()
        parts = [c for c in self.scope_parts if c in ac.components(self.asm) + asmsubcut.parts(self.asm)]
        if not auto and not parts:
            self._to_type("Click the components to cut, or use Auto-select.")
            return None
        spec = self._marked()
        spec.pop("normals", None)
        end = spec.get("end")
        kept = ("end", "end_ref", "end_offset", "end_reverse")
        if self.feat is None or any(self.was.get(key) != spec.get(key) for key in kept):
            spec["end_tip"] = end in SIZED_ENDS      # up to 0.5.5 such a hole ended flat: it stays so until its end changes
        spec["depth_typed"] = True      # as deep as typed (asmfeature._measure_hole)
        if any(n.cross(normals[0]).Length > 1e-6 or n.dot(normals[0]) < 0 for n in normals):
            spec["normals"] = [[round(x, 9) for x in n] for n in normals]
        reverse = bool(spec.get("reverse"))
        try:
            # (before the hole is there: its sizes are measured in another document)
            for _hole in af.wizard_holes(self.asm, spec, points, normals, reverse,
                                         None if auto else {c.Name for c in parts}):
                pass
        except Exception as error:
            self._to_type(str(error))
            return None
        return {"Spec": json.dumps(spec, sort_keys=True), "Points": points, "Normal": normals[0], "Reversed": reverse,
                "EndCondition": "Through All" if end == "Through All" else "Blind",
                "AutoSelect": auto, "Scope": [] if auto else parts}

    def accept(self):
        if self.done:
            return True
        if self is not holespec.active() or self._take_typed() is False:
            return False
        values = self._values()
        if values is None:
            return False
        holespec.remember(dict(self.spec))
        self.done = True
        self._cleanup()
        doc, asm, feat = self.doc, self.asm, self.feat
        if feat is None:
            doc.openTransaction(af.KINDS["Wizard"])
            self.feat = af.keeping_mates(asm, lambda: af.make_feature(asm, "Wizard", values))
        else:
            doc.openTransaction("Edit " + feat.Label)

            def again():
                af.set_values(feat, values)
                holespec._rename(feat, self.was, self.spec)
                af.update(feat, True)
                feat.touch()
                doc.recompute()
            af.keeping_mates(asm, again)
        doc.commitTransaction()
        Gui.Selection.clearSelection()
        Gui.Control.closeDialog()
        af._refresh()
        return True

    def reject(self):
        if not self.done:
            self.done = True
            self._cleanup()
            Gui.Control.closeDialog()
        return True

    def _cleanup(self):
        if self.spots is not None:
            self.spots.close()
            QtWidgets.QApplication.instance().removeEventFilter(self.turner)
            self.turner.deleteLater()
        super()._cleanup()


class SeriesPage(af.HoleSeriesPanel):
    """The Hole Series' page with Spots on its first tab. Use existing hole keeps the component whose hole it is (Spec's
    "existing"): the series goes on behind it, and that component stays as it is."""

    NEW = ("Click a flat face for each hole, or a round edge to put it in its middle.\n\nDrag a ring to move its hole, or "
           "choose it in the list and type where it goes.")
    OLD = ("Click the round face or an edge of a hole. The series goes on from it through the components behind it; the "
           "one with the hole stays as it is.")

    def __init__(self, asm, spec=None, first=None, feat=None):
        self.spots, self.closed = None, False
        super().__init__(asm, spec, None, feat)
        page = self.list.parentWidget()
        self.note = next(w for w in page.findChildren(QtWidgets.QLabel) if w.text().startswith("Click flat faces"))
        holes = [hole for _p, _n, hole in af.series_spots(feat)] if feat is not None else []
        for key in ("existing", "subs"):
            self.first_box._spec.pop(key, None)
        self.spots = Spots(self, self._sizes, lambda: self.tabs.currentIndex() == 0, self._other_way, holes)
        page.layout().insertWidget(page.layout().indexOf(self.list) + 1, self.spots.box)
        self.start_note = QtWidgets.QLabel("The holes that are there stay as they are. These sizes give those of the parts "
                                           "behind them.")
        self.start_note.setObjectName("FW_SeriesStartNote")
        self.start_note.setWordWrap(True)
        self.first_box.layout().insertWidget(0, self.start_note)
        bar = self.tabs.tabBar()
        for i, name in enumerate(self.TABS):        # each word on a line of its own: the five names fit the pane
            self.tabs.setTabText(i, name.replace(" ", "\n"))
        bar.setStyleSheet("QTabBar::tab { padding: 3px 4px; min-width: 0px; height: %dpx; }"
                          % (2 * bar.fontMetrics().lineSpacing()))
        self.tabs.setElideMode(QtCore.Qt.ElideNone)
        self.tabs.setSizePolicy(QtWidgets.QSizePolicy.Ignored, self.tabs.sizePolicy().verticalPolicy())
        self.tabs.setProperty(asmlook.DONE, True)       # (it would shorten the names again)
        if holes and all(holes):
            self.old_hole.setChecked(True)
        self._mode()
        for box in (self.first_box.kind, self.first_box.standard, self.first_box.type, self.first_box.size,
                    self.first_box.fit):
            box.currentTextChanged.connect(lambda _text: QtCore.QTimer.singleShot(0, self._redraw))
        if first is not None:
            self._pick(*first)

    def _redraw(self):
        if not self.closed:
            self.spots.draw()

    def _sizes(self):
        return holeposition._diameters(self.first_box.spec())

    def _mode(self, *_a):
        super()._mode()
        if self.spots is not None:
            self.note.setText(self.OLD if self.existing else self.NEW)
            self.start_note.setVisible(any(self.spots.holes))

    def _other_way(self, normal, row=None):
        """Why a hole can't go that way: all the holes of one series go the same way."""
        others = [n for i, n in enumerate(self.normals) if i != row]
        if not others or (normal.cross(others[0]).Length < 1e-6 and normal.dot(others[0]) > 0):
            return ""
        return "All the holes of one Hole Series go the same way. Click a face that looks the same way as the first."

    # ---- clicks on the model
    def _pick(self, root, sub, point):
        if self.closed or root is None or not sub or self.tabs.currentIndex() != 0:
            return
        ref = ac.reference(self.asm, root, sub)
        shape = ac.element(*ref) if ref else None
        if shape is None:
            return
        Gui.Selection.clearSelection()
        if self.existing:
            return self._go_on(asmsubcut.seen(ref[0], [ref[1]])[0], shape)
        why = not_cut(self.asm, ref[0])
        if why:
            return self._fail(why)
        flat = shape.ShapeType == "Face" and shape.Surface.TypeId == "Part::GeomPlane"
        place = place_on(shape, point) if flat else place_in_ring(self.asm, ref[0], shape)
        if place is None:
            return self._fail("Click a flat face, or a round edge of one.")
        why = self._other_way(place[1])
        if why:
            return self._fail(why)
        self.error.hide()
        self.spots.add(*place, named(ref))

    def _go_on(self, comp, shape):
        """Use existing hole: the series starts at the hole that was clicked and leaves its component alone."""
        found = _bore(comp, shape)
        if found is None:
            return self._fail("Use existing hole: click the round face or an edge of a hole.")
        face, name = found
        axis, centre = V(face.Surface.Axis).normalize(), V(face.Surface.Center)
        if max((axis.x, axis.y, axis.z), key=abs) < 0:
            axis = axis * -1
        ends, blind = [], False
        for normal in (axis, axis * -1):
            if self._other_way(normal):
                continue
            start = centre + normal * max((v.Point - centre).dot(normal) for v in face.Vertexes)
            behind = self._behind(comp, start, normal)
            if behind == "itself":
                blind = True
            elif behind:
                ends.append((start, normal))
        if not ends:
            return self._fail(
                "The hole does not go through %s. Use one that does, or choose Create new hole." % comp.Label if blind else
                self._other_way(axis) and self._other_way(axis * -1) or "There is no other component behind this hole.")
        start, normal = ends[0]
        if ends[1:]:            # parts on both sides: on from the side it was drilled from
            entry = self._drilled_from(comp, name)
            if entry is not None and (entry - centre).dot(ends[1][1]) > (entry - centre).dot(normal) + 1e-6:
                start, normal = ends[1]
        if not self.points:
            self._sizes_of(comp, name, 2.0 * face.Surface.Radius)
        self.error.hide()
        self.spots.add(start, normal, "hole@%s" % comp.Label, comp.Name)
        self._mode()

    def _behind(self, comp, start, normal):
        """What lies on the hole's axis from its start on: "itself" (its own component closes it), "other" or ""."""
        import Part
        span = 2.0 * af._span(self.asm) + 1.0
        own = _shown(comp)
        if Part.LineSegment(start, start - normal * span).toShape().common(own).Edges:
            return "itself"
        others = [c for c in af._links(self.asm) if c != comp and not af._fastener(c)]
        return "other" if af._through(self.feat, others, start - normal * 2e-3, normal, span) else ""

    def _drilled_from(self, comp, name):
        from . import toolbox
        try:
            return toolbox._entry(comp, name)
        except Exception as error:
            _fw_log("asmholepage:entry", error)
            return None

    def _sizes_of(self, comp, name, diameter):
        """The Hole Start tab gets the choices of the hole that was clicked: the other parts' sizes come from them."""
        from . import toolbox
        try:
            spec = toolbox.wizard_spec(toolbox.hole_hosts(comp, name)) or {}
            if spec.get("kind") in ("Counterbore", "Countersink", "Hole"):
                spec = {key: value for key, value in spec.items()
                        if key not in ("existing", "subs", "normals") and not key.startswith(("end", "depth"))}
            else:
                standard = spec.get("standard")
                if not standard or "Screw Clearances" not in holespec.types("Hole", standard):
                    standard = "ISO"
                size = toolbox.hole_spec(comp, name)[0]
                spec = dict(holespec.DEFAULT, kind="Hole", type="Screw Clearances", standard=standard)
                if size not in holespec.sizes(spec):
                    size = toolbox.size_for_diameter(diameter, std=toolbox.STANDARD)
                spec["size"] = size
                spec["fit"] = min(holespec.FIT_NAMES, key=lambda fit: abs(
                    holespec.hole_sizes(dict(spec, fit=fit))[0] - diameter))
            self.first_box.set_spec(spec)
        except Exception as error:
            _fw_log("asmholepage:sizes of", error)

    # ---- OK and Cancel
    def values(self):
        self.normal = self.normals[0]
        values = super().values()
        spec = dict(json.loads(values["Spec"]), depth_typed=True)       # its head as typed (asmfeature._measure_hole)
        if any(self.spots.holes):
            spec["existing"] = self.spots.holes
        values["Spec"] = json.dumps(spec, sort_keys=True)
        return values

    def accept(self):
        if self.points:
            spec, last = self.first_box.spec(), self.last_box.spec()
            try:        # (before the feature is there: its sizes are measured in another document)
                af.hole_dims(dict(spec, end="Through All"))
                if last["kind"] == "Straight Tap":
                    last = dict(spec, kind="Straight Tap", type="Tapped hole") if last["auto"] else dict(spec, **last)
                    af.hole_dims(dict(last, end="Through All"))
            except Exception as error:
                self.tabs.setCurrentIndex(0)
                return self._fail(str(error))
        return super().accept()

    def _close(self):
        if not self.closed:
            self.closed = True
            self.spots.close()
        super()._close()


def _bore(comp, shape):
    """(round face, its name) of the hole that a click on its wall, on one of its edges or on the floor of its head means,
    or None."""
    shown = _shown(comp)
    if shape.ShapeType == "Face" and shape.Surface.TypeId == "Part::GeomPlane":
        rims = [e for e in shape.Edges if e.Curve.TypeId == "Part::GeomCircle"]
        if len(rims) != len(shape.Edges) or any((e.Curve.Center - rims[0].Curve.Center).Length > 1e-6 for e in rims):
            return None
        shape = min(rims, key=lambda e: e.Curve.Radius)
    for i, face in enumerate(shown.Faces):
        if face.Surface.TypeId != "Part::GeomCylinder":
            continue
        if shape.ShapeType == "Edge":
            if not any(_same_circle(e.Curve, shape.Curve) for e in face.Edges):
                continue
        elif shape.ShapeType != "Face" or shape.Surface.TypeId != "Part::GeomCylinder" or \
                abs(shape.Surface.Radius - face.Surface.Radius) > 1e-6 or \
                (shape.CenterOfMass - face.CenterOfMass).Length > 1e-6:
            continue
        u0, u1, v0, v1 = face.ParameterRange
        if u1 - u0 < math.pi - 1e-6:        # a rounded corner
            continue
        u, v = (u0 + u1) / 2.0, (v0 + v1) / 2.0
        point, axis = face.valueAt(u, v), V(face.Surface.Axis)
        to_axis = V(face.Surface.Center) - point
        to_axis = to_axis - axis * to_axis.dot(axis)
        if face.normalAt(u, v).dot(to_axis) > 0:        # its material is outside: a hole, not a shaft
            return face, "Face%d" % (i + 1)
    return None


def _same_circle(a, b):
    return a.TypeId == b.TypeId == "Part::GeomCircle" and abs(a.Radius - b.Radius) < 1e-6 and \
        (a.Center - b.Center).Length < 1e-6 and a.Axis.cross(b.Axis).Length < 1e-6


def show(asm, first=None, feat=None):
    """The page for a new hole (first: a pick made before, (object, sub, point)) or for Edit Feature of feat."""
    if Gui.Control.activeDialog():
        Gui.Control.closeDialog()
    page = AsmHolePage(asm, feat)
    af.OPEN[:] = [page]
    Gui.Control.showDialog(page)
    holespec._no_header(page.form)
    if first is not None:
        page.take(*first)
    return page
