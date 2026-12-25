# SPDX-License-Identifier: LGPL-2.1-or-later
"""What a weldment's Extruded Cut (wecut) cuts with, and where it starts: From, Direction of Extrusion, Thin Feature
and Selected Contours. The profile itself is worked out by contours, as for the Extruded Cut of a part.

The profile is kept in the document's coordinates, because the members are. A face or an edge picked on a member is
kept by the member and the place on it, like the end of the cut (wecutends)."""
import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets

from . import contours, smlive, wecutends, weplace

V = App.Vector
TOL = 1e-6
FROM = {"Surface/Face/Plane": "Face", "Vertex": "Vertex"}
CLOSED = "Select a sketch with a closed profile."
OPEN = "The sketch is open. Turn on Thin Feature, or select a sketch with a closed profile."


def add_props(obj, group):
    """The properties (cuts saved before them get them when edited)."""
    if "Picks" in obj.PropertiesList:
        return
    add = obj.addProperty
    add("App::PropertyString", "From", group, "Where the cut starts: Sketch Plane, Surface/Face/Plane, Vertex or Offset")
    add("App::PropertyDistance", "FromOffset", group, "Offset: how far from the sketch plane the cut starts")
    add("App::PropertyLinkSub", "FromRef", group, "The face, plane or vertex the cut starts at")
    add("App::PropertyString", "FromMember", group, "The same on a structural member (JSON)")
    add("App::PropertyLinkSub", "DirectionRef", group, "Direction of Extrusion: the line, edge, axis or face")
    add("App::PropertyString", "DirectionMember", group, "The same on a structural member (JSON)")
    add("App::PropertyBool", "Thin", "Thin Feature", "A thin wall along the profile instead of its area")
    add("App::PropertyString", "ThinType", "Thin Feature", "One-Direction, Mid-Plane or Two-Direction")
    add("App::PropertyLength", "ThinT1", "Thin Feature", "Direction 1 Thickness")
    add("App::PropertyLength", "ThinT2", "Thin Feature", "Direction 2 Thickness")
    add("App::PropertyBool", "ThinReverse", "Thin Feature", "The wall goes to the other side")
    add("App::PropertyBool", "AutoFillet", "Thin Feature", "A round at each corner of an open profile's wall")
    add("App::PropertyLength", "FilletRadius", "Thin Feature", "The rounds' inside radius")
    add("App::PropertyStringList", "Picks", "Selected Contours", "The picked contours and regions")
    for name in ("FromMember", "DirectionMember", "Picks"):
        obj.setEditorMode(name, 2)
    obj.From = contours.FROM_MODES[0]
    obj.FromOffset = 10.0
    obj.ThinType = contours.THIN_TYPES[0]
    obj.ThinT1 = obj.ThinT2 = obj.FilletRadius = 1.0


def open_only(sketch):
    """The sketch has lines and none of them closes."""
    wires = contours._local(sketch).Wires
    return bool(wires) and not any(w.isClosed() for w in wires)


class _Wanted:
    """What contours.profile_shape reads: the wall and the picks. Start and flip are done here and in wecut."""
    From, FlipSide, CapEnds, AxisRef = "", False, False, ""

    def __init__(self, wc):
        for name in ("Thin", "ThinType", "ThinT1", "ThinT2", "ThinReverse", "AutoFillet", "FilletRadius"):
            setattr(self, name, getattr(wc, name))


def _start(wc, sketch, flat, at):
    """The profile where the cut starts, and at moved there."""
    mode = getattr(wc, "From", "") or "Sketch Plane"
    n = at.Rotation.multVec(V(0, 0, 1))
    if mode == "Sketch Plane":
        return flat, at
    if mode == "Offset":
        off = float(wc.FromOffset)
    else:
        ref = wecutends.reference(wc, "From", "Start" + FROM[mode])
        if mode == "Vertex":
            off = (ref.Point - at.Base).dot(n)
        else:
            if not ref.Faces:
                raise RuntimeError(wecutends.WANTED["StartFace"])
            face = ref.Faces[0]
            if face.Surface.TypeId != "Part::GeomPlane":
                return _laid(sketch, flat, face, at), at
            axis = face.Surface.Axis
            if abs(abs(axis.dot(n)) - 1) > 1e-6:
                return _laid(sketch, flat, _endless(face, at.Base), at), at
            off = (face.Surface.Position - at.Base).dot(n)
    place = App.Placement(at)
    place.Base = at.Base + n * off
    return flat.translated(n * off), place


def _endless(face, near):
    plane = face.Surface.copy()
    plane.Position = plane.projectPoint(near)
    r = 4.0 * (plane.Position - near).Length + 1.0e4
    return plane.toShape(-r, r, -r, r)


def _laid(sketch, flat, face, at):
    """The profile on a sloped or a round face: each point starts where the face is above it. contours works in the
    sketch's own coordinates, with the face where the sketch stands."""
    back = at.inverse()
    local = weplace.placed(flat, back)
    face = weplace.placed(face, sketch.getGlobalPlacement().multiply(back))
    return weplace.placed(contours._onto(sketch, local, face), at)


def profile(wc):
    """(the face or faces the cut starts from, where it starts, the sketch's normal), in the document."""
    sketch = wc.Profile
    if sketch is None or sketch.Shape.isNull():
        raise RuntimeError(CLOSED)
    place = weplace.source_place(sketch)
    at = place.multiply(sketch.Placement)
    if "Picks" not in wc.PropertiesList or not (wc.Picks or wc.Thin):
        wires = [w for w in weplace.placed(sketch.Shape, place).Wires if w.isClosed()]
        if not wires:
            raise RuntimeError(OPEN if sketch.Shape.Wires else CLOSED)
        flat = Part.makeFace(wires, "Part::FaceMakerBullseye")
    else:
        flat = contours.profile_shape(sketch, list(wc.Picks), _Wanted(wc))
        if flat.isNull() or not flat.Faces:
            raise RuntimeError("The selected contours are gone. Select them again." if wc.Picks else CLOSED)
        flat = weplace.placed(flat, place)
    flat, start = _start(wc, sketch, flat, at)
    return flat, start


def direction(wc, at):
    """The way the cut goes, before Reverse Direction: as long as it takes to rise by 1 mm from the sketch."""
    n = at.Rotation.multVec(V(0, 0, 1))
    if "Picks" not in wc.PropertiesList or not wecutends.has_reference(wc, "Direction"):
        return n
    way = _way(wc)
    rise = way.dot(n)
    if abs(rise) < 1e-6:
        raise RuntimeError("The direction runs along the sketch. Select another one, or remove it.")
    return way * (1.0 / rise)


def _way(wc):
    link = wc.DirectionRef
    if link and link[0] is not None and not any(link[1] or []) and is_axis(link[0]):
        along = V(1, 0, 0) if link[0].isDerivedFrom("App::Line") else V(0, 0, 1)       # an origin axis runs along its x
        return weplace.source_place(link[0]).multiply(link[0].Placement).Rotation.multVec(along)
    shape = wecutends.reference(wc, "Direction", "Edge")
    if shape.ShapeType == "Edge" and shape.Curve.TypeId == "Part::GeomLine":
        return shape.tangentAt(shape.FirstParameter)
    if shape.Faces and hasattr(shape.Faces[0].Surface, "Axis"):
        return V(shape.Faces[0].Surface.Axis).normalize()
    raise RuntimeError(wecutends.WANTED["Edge"])


def is_axis(obj):
    return any(obj.isDerivedFrom(t) for t in ("App::Line", "PartDesign::Line", "Part::DatumLine"))


# ---------------------------------------------------------------- the page
def _spin(box, name, value, low=0.001):
    w = QtWidgets.QDoubleSpinBox(box)
    w.setRange(low, 1e6)
    w.setDecimals(10)       # the value keeps its own digits (3.175 mm); the page shows the part's decimals (pmlength)
    w.setSuffix(" mm")
    w.setValue(float(value))
    w.setObjectName(name)
    return w


class _Clicks(wecutends.ListKeys):
    """A selection box that becomes the active one by a click only. The first box of the page gets the keyboard by
    itself, and would then take the picks meant for another one."""

    def __init__(self, box, focus, delete):
        super().__init__(box, lambda: None, delete)
        self.clicked = focus
        box.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.MouseButtonPress:
            self.clicked()
        return super().eventFilter(watched, event)


class _Box:
    """A box that takes one pick for the cut (kept as wecutends.KEPT[s])."""

    def __init__(self, panel, box, s, name, tip):
        self.panel, self.obj, self.s = panel, panel.obj, s
        self.ref = QtWidgets.QListWidget(box)
        self.ref.setObjectName(name)
        self.ref.setMaximumHeight(28)
        self.ref.setToolTip(tip + ". Pick it in the view; Delete removes it.")
        self.keys = _Clicks(self.ref, self._focus, self._delete)
        self.fill()

    def fill(self):
        self.ref.clear()
        text = wecutends.reference_text(self.obj, self.s)
        if text:
            self.ref.addItem(text)

    def _focus(self):
        self.panel.active = self

    def _delete(self):
        wecutends.clear_reference(self.obj, self.s)
        self.fill()
        self.panel._changed()

    def _keep(self, picked, sub):
        wecutends.set_reference(self.obj, self.s, picked, sub)
        self.fill()
        self.panel.active = None
        return True


class From(_Box):
    """The From group: where the cut starts."""

    def __init__(self, panel, parent):
        self.group = QtWidgets.QGroupBox("From", parent)
        super().__init__(panel, self.group, "From", "SWWECutFromReference", "Surface/Face/Plane or Vertex")
        form = QtWidgets.QFormLayout(self.group)
        self.mode = QtWidgets.QComboBox(self.group)
        self.mode.setObjectName("SWWECutFrom")
        self.mode.setToolTip("Start Condition")
        self.mode.addItems(contours.FROM_MODES)
        self.mode.setCurrentText(self.obj.From)
        self.offset = _spin(self.group, "SWWECutFromOffset", abs(float(self.obj.FromOffset)), 0.0)
        self.reverse = QtWidgets.QCheckBox("Reverse Direction", self.group)
        self.reverse.setObjectName("SWWECutFromReverse")
        self.reverse.setChecked(float(self.obj.FromOffset) < 0)
        for row in ((self.mode,), (self.ref,), ("Offset:", self.offset), (self.reverse,)):
            form.addRow(*row)

    def connect(self):
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.offset.valueChanged.connect(self.panel._changed)
        self.reverse.toggled.connect(self.panel._changed)

    def wants(self):
        return FROM.get(self.mode.currentText())

    def _mode_changed(self, *args):
        if not self.panel.busy and self.wants():
            wecutends.clear_reference(self.obj, self.s)
            self.fill()
        self.panel.active = self if self.wants() else None
        self.panel._changed()

    def show(self):
        offset = self.mode.currentText() == "Offset"
        smlive.row(self.ref, self.wants() is not None)
        smlive.row(self.offset, offset)
        smlive.row(self.reverse, offset)

    def write(self):
        self.obj.From = self.mode.currentText()
        self.obj.FromOffset = -self.offset.value() if self.reverse.isChecked() else self.offset.value()

    def take(self, picked, sub):
        want = self.wants()
        if want is None or not (sub.startswith(want) or want == "Face" and not sub and wecutends._is_plane(picked)):
            return False
        return self._keep(picked, sub)


class Direction(_Box):
    """Direction of Extrusion, a row of Direction 1: empty for square to the sketch."""

    def __init__(self, panel, box):
        super().__init__(panel, box, "Direction", "SWWECutDirection",
                         "Direction of Extrusion: a line, an edge, an axis or a face; empty: square to the sketch")

    def wants(self):
        return "Edge" if self.panel.active is self else None

    def take(self, picked, sub):
        if self.panel.active is not self:
            return False
        if sub.startswith("Edge"):
            edge = picked.Shape.getElement(sub)
            if edge.Degenerated or edge.Curve.TypeId != "Part::GeomLine":
                return True         # a curve has no one direction: the box waits on
        elif sub.startswith("Face"):
            if picked.Shape.getElement(sub).Surface.TypeId not in ("Part::GeomPlane", "Part::GeomCylinder", "Part::GeomCone"):
                return True
        elif sub or not (wecutends._is_plane(picked) or is_axis(picked)):
            return True
        return self._keep(picked, sub)


class Thin:
    """The Thin Feature group."""

    def __init__(self, panel, parent):
        obj = self.obj = panel.obj
        self.panel = panel
        self.group = box = QtWidgets.QGroupBox("Thin Feature", parent)
        box.setObjectName("SWWECutThin")
        box.setCheckable(True)
        box.setChecked(obj.Thin)
        form = QtWidgets.QFormLayout(box)
        self.kind = QtWidgets.QComboBox(box)
        self.kind.setObjectName("SWWECutThinType")
        self.kind.setToolTip("Type")
        self.kind.addItems(contours.THIN_TYPES)
        self.kind.setCurrentText(obj.ThinType)
        self.reverse = self._check("Reverse Direction", "SWWECutThinReverse", obj.ThinReverse)
        self.t1 = _spin(box, "SWWECutThinT1", obj.ThinT1)
        self.t2 = _spin(box, "SWWECutThinT2", obj.ThinT2)
        self.t1.setToolTip("Direction 1 Thickness")
        self.t2.setToolTip("Direction 2 Thickness")
        self.fillet = self._check("Auto-fillet corners", "SWWECutThinFillet", obj.AutoFillet)
        self.radius = _spin(box, "SWWECutThinRadius", obj.FilletRadius)
        for row in ((self.kind,), (self.reverse,), ("T1:", self.t1), ("T2:", self.t2), (self.fillet,),
                    ("Fillet Radius:", self.radius)):
            form.addRow(*row)

    def _check(self, text, name, on):
        w = QtWidgets.QCheckBox(text, self.group)
        w.setObjectName(name)
        w.setChecked(bool(on))
        return w

    def connect(self):
        self.group.toggled.connect(self.panel._changed)
        self.kind.currentIndexChanged.connect(self.panel._changed)
        for w in (self.reverse, self.fillet):
            w.toggled.connect(self.panel._changed)
        for w in (self.t1, self.t2, self.radius):
            w.valueChanged.connect(self.panel._changed)

    def _open(self):
        """The wall has open ends: only then are there corners for Auto-fillet corners."""
        obj = self.obj
        if obj.Picks:
            return bool(contours.open_picked(obj.Profile, obj.Picks))
        return any(not w.isClosed() for w in contours._local(obj.Profile).Wires)

    def show(self):
        on, kind = self.group.isChecked(), self.kind.currentText()
        rounds = on and self._open()
        for w, want in ((self.kind, on), (self.reverse, on and kind != "Mid-Plane"), (self.t1, on),
                        (self.t2, on and kind == "Two-Direction"), (self.fillet, rounds),
                        (self.radius, rounds and self.fillet.isChecked())):
            smlive.row(w, want)

    def write(self):
        obj = self.obj
        obj.Thin, obj.ThinType = self.group.isChecked(), self.kind.currentText()
        obj.ThinT1, obj.ThinT2, obj.ThinReverse = self.t1.value(), self.t2.value(), self.reverse.isChecked()
        obj.AutoFillet, obj.FilletRadius = self.fillet.isChecked(), self.radius.value()


class _Feature:
    """The cut as contours.Contours looks at a feature when it is made."""

    def __init__(self, wc):
        self.cut = wc
        self.Document, self.Name, self.Profile, self.Shape = wc.Document, wc.Name, (wc.Profile, []), Part.Shape()

    def __getattr__(self, name):
        return getattr(self.__dict__["cut"], name)

    def isValid(self):
        return True


class Picks(contours.Contours):
    """The Selected Contours group. It takes the clicks in the view while its box is the active one."""

    def __init__(self, panel, parent):
        self.panel, self.obj = panel, panel.obj
        super().__init__(parent, _Feature(panel.obj))
        self.group = QtWidgets.QGroupBox(contours.TITLE, parent)
        QtWidgets.QVBoxLayout(self.group).addWidget(self.box)
        self.box.layout().setContentsMargins(0, 0, 0, 0)
        self.header.hide()
        self.picks = list(self.obj.Picks)
        self.fill()
        self.keys = _Clicks(self.list, self._focus, self.delete_current)
        self.header.setChecked(bool(self.picks) or self.header.isChecked())
        if self.header.isChecked():
            panel.active = self
            self.draw()

    def wants(self):
        return "Contour" if self.panel.active is self else None

    def take(self, picked, sub):
        return self.panel.active is self        # the click watch has it

    def _focus(self):
        self.panel.active = self
        self.header.setChecked(True)

    def opened(self, on):
        super().opened(on)
        self.list.setVisible(True)      # the box is always there to click in, the hint while it takes picks

    def _busy(self):
        return self.panel.active is not self

    def _thin_on(self):
        return bool(self.obj.Thin)

    def apply(self):
        self.obj.Picks = self.picks
        self.fill()
        self.draw()
        self.panel._changed()

    def _take(self, pick):
        self.toggle(pick)
        Gui.Selection.clearSelection()

    def done(self):
        """The page is closed: the sketch is hidden or shown as it was. A cancelled new cut leaves its sketch shown."""
        self._unlisten()
        self._clear_overlay()
        sketch = self.sketch()
        if sketch is None:
            return
        if self.feature() is None:
            sketch.ViewObject.Visibility = True
        elif self.sketch_was is not None:
            sketch.ViewObject.Visibility = self.sketch_was

    def _settle(self):
        pass
