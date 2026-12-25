# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Axis PropertyManager (Insert > Reference Geometry > Axis).

One Selections list and SolidWorks' five ways to define an axis; the way is
picked from the selections, as SolidWorks does, or by its button. The axis
shows at once; the check keeps it (one Undo), the cross or Esc takes it back.
The axis is FreeCAD's datum line (PartDesign::Line) in the active body:

    One Line/Edge/Axis          -> FreeCAD's two-point line on the edge
    Two Planes                  -> the planes' intersection line
    Two Points/Vertices         -> the two-point line
    Cylindrical/Conical Face    -> the axis of a circular edge of the face
    Point and Face/Plane        -> the face normal through the point

Every axis follows the model.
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
from PySide import QtCore, QtWidgets

from . import datumkeep, refplane

TITLE = "Axis"

# SolidWorks' buttons: key -> (label, the kinds it takes, FreeCAD mode)
ICONS = {          # pack families beside each type, as SolidWorks shows an icon by every option
    "Line": "SKETCH_LINE", "Planes": "VIEW_PRIMARY_PLANES", "Points": "QS_POINT",
    "Cylinder": "FREESHAPE_CYLINDER", "PointFace": "REFGEO_POINT"}
def _type_icon(key):
    try:
        from . import icons
        icon = icons.family(ICONS.get(key, ""))
        return icon if icons.paints(icon) else None
    except Exception:
        return None


TYPES = (
    ("Line", "One Line/Edge/Axis"),
    ("Planes", "Two Planes"),
    ("Points", "Two Points/Vertices"),
    ("Cylinder", "Cylindrical/Conical Face"),
    ("PointFace", "Point and Face/Plane"),
)


class AxisError(Exception):
    pass


def guess(kinds):
    """The way SolidWorks picks for these selections, else None."""
    k = sorted(kinds)
    if k == ["line"]:
        return "Line"
    if k == ["plane", "plane"]:
        return "Planes"
    if k == ["point", "point"]:
        return "Points"
    if k == ["cylinder"]:
        return "Cylinder"
    if k in (["plane", "point"], ["cylinder", "point"]):
        return "PointFace"
    return None


def _own_axis(obj, sub):
    """The axis of a round face as a placement: on it beside the middle of the face, its Z along it. None for a
    face that has none."""
    face = refplane.shape_of(obj, sub).Faces[0]
    surface = face.Surface
    if type(surface).__name__ not in ("Cylinder", "Cone", "Toroid"):
        return None
    way, centre = App.Vector(surface.Axis), App.Vector(surface.Center)
    return App.Placement(centre + way * (face.CenterOfMass - centre).dot(way), App.Rotation(refplane.Z, way))


def _round_edge(obj, sub):
    """An edge of a round face for FreeCAD's axis of curvature: a circle about the face's own axis, else AxisError
    (a cylinder cut off at a slant ends in ellipses, which stand askew)."""
    own = _own_axis(obj, sub)
    whole, name, before = refplane.counted_in(obj, sub)
    face = whole.getElement(name) if name else None
    if face is not None and type(getattr(face, "Surface", None)).__name__ == "Sphere":
        raise AxisError("Select one cylindrical or conical face.")
    edges = [e for e in face.Edges if not e.Degenerated and type(e.Curve).__name__ == "Circle" and
             (own is None or _about(e.Curve, own))] if face is not None else []
    for i, e in enumerate(whole.Edges):
        if any(e.isSame(x) for x in edges):
            return "%sEdge%d" % (before, i + 1)
    raise AxisError("The face has no round edge to take its axis from.")


def _about(circle, own):
    way = own.Rotation.multVec(refplane.Z)
    return way.cross(circle.Axis).Length < 1e-7 and way.cross(circle.Center - own.Base).Length < 1e-6


def _round_face(obj, sub):
    """The round face an axis of an older version was made on, from the edge it is attached to."""
    whole, name, before = refplane.counted_in(obj, sub)
    edge = whole.getElement(name)
    for i, face in enumerate(whole.Faces, 1):
        if type(face.Surface).__name__ in ("Cylinder", "Cone", "Toroid") and any(e.isSame(edge) for e in face.Edges):
            return obj, "%sFace%d" % (before, i)
    return obj, sub


def edit_picks(line):
    """The axis's picks for its own page."""
    kept = datumkeep.picks(line)
    if kept:
        return [pick for pick in kept if pick is not None]
    picks = [(obj, sub) for obj, subs in line.AttachmentSupport or [] for sub in subs or ("",)]
    if line.MapMode == "AxisOfCurvature" and picks:
        return [_round_face(*picks[0])]
    return picks[:2]


def settle(line):
    """An axis that has no round edge to be attached to follows its face; True when it moved."""
    if line.MapMode != "Deactivated" or datumkeep.data(line).get("way") != "Cylinder":
        return False
    own = _own_axis(*datumkeep.picks(line)[0])
    if own is None:
        raise AxisError("The face it was made on has no axis any more. Edit it and select a round face.")
    if own.isSame(line.Placement, 1e-7):
        return False
    line.Placement = own
    return True


def recipe(picks, way=None):
    """(support, FreeCAD mode, placement for a mode of Deactivated) for the picks [(obj, sub, kind)], else
    AxisError with what is missing."""
    if not picks:
        raise AxisError("Select references to define the axis.")
    kinds = [p[2] for p in picks]
    way = way or guess(kinds)
    want = {
        "Line": (["line"], "Select one line, edge or axis."),
        "Planes": (["plane", "plane"], "Select two planes or flat faces."),
        "Points": (["point", "point"], "Select two points or vertices."),
        "Cylinder": (["cylinder"], "Select one cylindrical or conical face."),
    }
    if way in want:
        need, message = want[way]
        if sorted(kinds) != need:
            raise AxisError(message)
        if way == "Line":
            return [picks[0][:2]], "TwoPointLine", None
        if way == "Planes":
            a, b = (refplane._plane_of(*p[:2]) for p in picks)
            if abs(abs(a[1].dot(b[1])) - 1.0) < 1e-9:
                raise AxisError("The two planes are parallel and do not meet.")
            return [p[:2] for p in picks], "IntersectionLine", None
        if way == "Points":
            a, b = (refplane._point_of(*p[:2]) for p in picks)
            if (a - b).Length < 1e-7:
                raise AxisError("The two points are the same point.")
            return [p[:2] for p in picks], "TwoPointLine", None
        obj, sub = picks[0][:2]
        try:
            return [(obj, _round_edge(obj, sub))], "AxisOfCurvature", None
        except AxisError:
            own = _own_axis(obj, sub)
            if own is None:
                raise
            return [], "Deactivated", own
    if way == "PointFace":
        if sorted(kinds) not in (["plane", "point"], ["cylinder", "point"]):
            raise AxisError("Select one point and one face or plane.")
        point = next(p for p in picks if p[2] == "point")
        face = next(p for p in picks if p[2] != "point")
        return [face[:2], point[:2]], "FaceNormal", None
    raise AxisError("These selections do not define an axis. Select an edge, two planes, two points, "
                    "a cylindrical face, or a point and a face.")


def place(line, support, mode, at=None):
    try:
        line.MapMode = "Deactivated"        # a new support may not suit the last mode
        line.AttachmentSupport = support or None
        line.MapMode = mode
        if at is not None:
            line.Placement = at
    except Exception as error:
        raise AxisError(str(error))
    line.Document.recompute()
    if "Invalid" in line.State:
        raise AxisError(line.getStatusString())


class _Escape(QtCore.QObject):
    """Esc in the graphics area is the cross, as in SolidWorks."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        t = event.type()
        if t in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride) and event.key() == QtCore.Qt.Key_Escape \
                and not (event.modifiers() & (QtCore.Qt.ShiftModifier | QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier)):
            if t == QtCore.QEvent.KeyPress and current() is self.panel:
                QtCore.QTimer.singleShot(0, self.panel.reject)
            return True
        return False


_current = None


def current():
    """The open Axis PropertyManager, or None."""
    return _current


class AxisPanel:
    """The task dialog, dressed as SolidWorks' Axis PropertyManager."""

    def __init__(self, doc, body, picks=(), editing=None):
        global _current
        _current = self
        self.doc, self.body = doc, body
        self.editing = editing  # the axis this page edits, None for a new one
        self.picks = []         # [(obj, sub, kind)]
        self.way = None         # a button pressed by hand, else the guess
        self.line = None
        self.opened = False
        self.ok = False
        box = QtWidgets.QWidget()
        box.setWindowTitle("Selections")
        box.setProperty("swstyle_pm_title", TITLE)
        box.setProperty("swstyle_pm_icon", "REFGEO_AXIS")
        lay = QtWidgets.QVBoxLayout(box)
        self.list = QtWidgets.QListWidget(box)
        self.list.setObjectName("SWAxisSelections")
        self.list.setFixedHeight(64)
        lay.addWidget(self.list)
        try:
            # SolidWorks: Delete, and the right-click Delete and Clear Selections, take picks out of the box
            from . import pmboxes
            pmboxes.bind(self.list, self.remove_pick, self.clear_picks)
        except Exception as _fw_err:
            _fw_log("refaxis.py:bind", _fw_err)
        self.buttons = {}
        group = QtWidgets.QButtonGroup(box)
        for key, label in TYPES:
            b = QtWidgets.QToolButton(box)
            b.setObjectName("SWAxis%s" % key)
            b.setText(label)
            b.setCheckable(True)
            b.setAutoRaise(True)
            icon = _type_icon(key)
            if icon is not None:
                b.setIcon(icon)
                b.setIconSize(QtCore.QSize(20, 20))
                b.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
            else:
                b.setToolButtonStyle(QtCore.Qt.ToolButtonTextOnly)
            b.clicked.connect(lambda _c=False, k=key: self.set_way(k))
            group.addButton(b)
            lay.addWidget(b)
            self.buttons[key] = b
        self.message = QtWidgets.QLabel("", box)
        self.message.setObjectName("SWAxisMessage")
        self.message.setWordWrap(True)
        lay.addWidget(self.message)
        self.form = box
        for obj, sub in picks if editing is None else edit_picks(editing):
            self._add(obj, sub)
        if editing is not None:
            self.way = datumkeep.data(editing).get("way")
        self.update()
        Gui.Selection.clearSelection()
        refplane.listen(self)
        self._views = []
        self._esc = _Escape(self)
        try:
            # stock FreeCAD 1.1: findChildren(QOpenGLWidget) finds nothing from Python
            for w in [v for v in Gui.getMainWindow().findChildren(QtWidgets.QWidget) if v.inherits("QOpenGLWidget")]:
                w.installEventFilter(self._esc)
                self._views.append(w)
        except Exception as _fw_err:
            _fw_log("refaxis.py:228", _fw_err)

    # --- picks
    def addSelection(self, doc, name, sub, pnt):
        from . import asmincontext
        found = asmincontext.own_pick(self.doc, doc, name, sub)
        if found is None:
            return
        obj, sub = found
        if obj is None:
            return
        obj, sub = refplane.resolve(obj, sub, self.body)
        if obj is self.line:
            return
        QtCore.QTimer.singleShot(0, lambda: self._picked(obj, sub))

    def _picked(self, obj, sub):
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("refaxis.py:246", _fw_err)
        self._add(obj, sub)
        self.update()

    def _add(self, obj, sub):
        obj, sub = refplane.resolve(obj, sub or "", self.body)
        obj, sub = refplane.datum_ref(obj, sub, self.body, self)
        if obj is None:
            return
        kind = refplane.kind_of(obj, sub)
        if kind not in ("line", "plane", "point", "cylinder"):
            return
        for i, p in enumerate(self.picks):
            if p[0] == obj and p[1] == sub:
                del self.picks[i]           # a second pick takes it out, as in SolidWorks
                return
        self.picks.append((obj, sub, kind))
        if len(self.picks) > 2:
            del self.picks[0]
        self.way = None

    def remove_pick(self, row):
        if 0 <= row < len(self.picks):
            del self.picks[row]
            self.way = None
            self.update()

    def clear_picks(self):
        if self.picks:
            self.picks = []
            self.way = None
            self.update()

    def set_way(self, key):
        self.way = key
        self.update()

    # --- the axis
    def begin(self):
        """The page's undo step, opened with the first thing the page makes."""
        if not self.opened:
            self.doc.openTransaction(TITLE)
            self.opened = True

    def state(self):
        """What the user can change on the page."""
        return [(obj.Name, sub) for obj, sub, _kind in self.picks], self.kind()

    def kind(self):
        return self.way or guess([p[2] for p in self.picks])

    def result(self):
        return self.line

    def adopt(self, line):
        """The page's result is this axis (the edited one)."""
        self.line = line

    def _line(self, on):
        if on and self.line is None:
            self.begin()
            from . import refgeom2
            self.line = refgeom2.new_datum(self.doc, self.body, "PartDesign::Line", "Axis")
        elif not on and self.line is not None:
            from . import refgeom2
            refgeom2.drop(self.doc, self.body, self.line)
            self.line = None

    def update(self):
        way = self.kind()
        try:
            support, mode, at = recipe(self.picks, way)
            self._line(True)
            place(self.line, support, mode, at)
            self.message.setText("")
            self.message.setStyleSheet("")
            self.message.setVisible(False)
            self.ok = True
        except AxisError as error:
            self._line(False)
            self.doc.recompute()
            text = str(error) if self.picks else ""
            self.message.setText(text)
            # no empty pink box under the type buttons when nothing is picked yet (SolidWorks shows none)
            self.message.setStyleSheet(refplane._error_css() if text else "")
            self.message.setVisible(bool(text))
            self.ok = False
        self.list.clear()
        try:
            from . import refplanelook          # SolidWorks' names: Edge<1>, Face<1>, Line1@Sketch1
            texts = refplanelook.sw_labels([(obj, sub) for obj, sub, kind in self.picks])
        except Exception as _fw_err:
            _fw_log("refaxis.py:sw_labels", _fw_err)
            texts = [refplane.name_of(obj, sub) for obj, sub, kind in self.picks]
        for text in texts:
            self.list.addItem(text)
        refplane._mark(self.list, True, need=not self.picks)   # SolidWorks: the box takes the picks
        for key, b in self.buttons.items():
            b.setChecked(key == way)

    # --- check and cross
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        global _current
        _current = None
        for w in self._views:
            try:
                w.removeEventFilter(self._esc)
            except Exception as _fw_err:
                _fw_log("refaxis.py:318", _fw_err)
        self._views = []
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("refaxis.py:323", _fw_err)
        Gui.Control.closeDialog()

    def accept(self):
        if not self.ok:
            return False
        datumkeep.remember(self.line, [p[:2] for p in self.picks], way=self.kind())
        refplane.tidy(self.doc, self.body)
        self.doc.recompute()
        self.doc.commitTransaction()
        self._close()
        return True

    def reject(self):
        if self.opened:
            from . import asmincontext
            asmincontext.cancel(self.doc)
        self.doc.recompute()
        self._close()
        return True


class AxisCommand:
    def GetResources(self):
        return {"Pixmap": "PartDesign_Line", "MenuText": TITLE,
                "ToolTip": "Adds a reference axis: an edge, two planes, two points, a cylindrical face, or a point and a face"}

    def IsActive(self):
        return App.ActiveDocument is not None and not Gui.Control.activeDialog()

    def Activated(self):
        from . import asmincontext
        doc = asmincontext.begin(App.ActiveDocument)
        body = refplane.body_of(doc)
        # no body: the axis goes in the document (Part::DatumLine), as SolidWorks adds one to any part
        picks = refplane._picks_before(doc, body)[:2]
        QtCore.QTimer.singleShot(0, lambda: Gui.Control.showDialog(AxisPanel(doc, body, picks)))


COMMAND = "SWStyle_RefAxis"


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, AxisCommand())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (COMMAND, error))
