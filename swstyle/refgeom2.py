# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Coordinate System, Point, Helix/Spiral, Projected Curve and Bounding Box
PropertyManagers (Insert > Reference Geometry and Insert > Curve).

Each opens with what was picked first, shows its result at once and keeps it with the check (one
Undo); the cross or Esc takes it back. The datums are FreeCAD's (PartDesign::Point and
PartDesign::CoordinateSystem in the active body, the body-less ones in an assembly) attached to
the picks with FreeCAD's own attachment modes, so they follow the model:

Coordinate System
    Origin (a vertex, point or sketch point), X, Y and Z axis (an edge, axis or vertex), each with
    Reverse; Define position with numeric values (X, Y, Z) and Define rotation with numeric values
    (about X, Y, Z).
Point
    Arc Center, Center of Face, Intersection, Projection, On Point, and Along curve distance or
    multiple reference point (Distance, Percentage or Evenly Distribute, with the number of points).
Helix/Spiral
    Defined by Pitch and Revolution, Height and Revolution, Height and Pitch, or Spiral; Constant
    or Variable pitch (the region table: Pitch, Revolution, Diameter); Reverse direction, Start
    angle, Clockwise or Counterclockwise; Taper Helix (angle, Taper outward). On a sketch circle.
Projected Curve
    Sketch on faces (Reverse projection, Bi-directional) or Sketch on sketch.
Bounding Box
    Best Fit or Custom Plane; Rectangular or Cylindrical; Include hidden bodies; Include surfaces; Show preview.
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
import math

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import datumkeep
from . import helixcurve
from . import ownframe
from . import pickguard
from . import refplane, pmboxes

V = App.Vector
BLUE = "QListWidget { background: #cfe3ff; }"
WHITE = "QListWidget { background: white; }"
BODILESS = {"PartDesign::Point": "Part::DatumPoint", "PartDesign::CoordinateSystem": "Part::LocalCoordinateSystem",
            "PartDesign::Plane": "Part::DatumPlane", "PartDesign::Line": "Part::DatumLine"}


# --------------------------------------------------------------------------- picks
def _dpr():
    try:
        from PySide import QtWidgets as _Q
        return float(_Q.QApplication.instance().devicePixelRatio() or 1.0)
    except Exception:
        return 1.0


def sketch3d_of(obj):
    from .sketch3d import is_sketch3d
    return is_sketch3d(obj)


def element_kind(obj, sub):
    """'point', 'line', 'circle', 'curve', 'plane', 'face', 'sketch', 'sketch3d' or None."""
    try:
        if not sub:
            if obj.isDerivedFrom("Sketcher::SketchObject"):
                return "sketch"
            if sketch3d_of(obj):
                return "sketch3d"
            if obj.TypeId in ("PartDesign::Point", "Part::DatumPoint") or obj.isDerivedFrom("App::Point"):
                return "point"
            if obj.TypeId in ("PartDesign::Line", "Part::DatumLine") or obj.isDerivedFrom("App::Line"):
                return "line"
            if obj.TypeId in ("PartDesign::Plane", "Part::DatumPlane") or obj.isDerivedFrom("App::Plane"):
                return "plane"
            if obj.TypeId in ("PartDesign::CoordinateSystem", "App::LocalCoordinateSystem", "App::Origin"):
                return "csys"
        s = refplane.shape_of(obj, sub)
    except Exception:
        return None
    if s is None or s.isNull():
        return None
    if s.ShapeType == "Vertex":
        return "point"
    if s.ShapeType == "Edge":
        name = type(s.Curve).__name__
        if name in ("Line", "LineSegment"):
            return "line"
        if name in ("Circle", "ArcOfCircle", "Ellipse"):
            return "circle"
        return "curve"
    if s.ShapeType == "Face":
        return "plane" if type(s.Surface).__name__ == "Plane" else "face"
    return None


def label(obj, sub):
    return "%s@%s" % (sub, obj.Label) if sub else obj.Label


def holder(doc):
    """The active body (or the assembly's holder), else None: the datum goes in the document."""
    try:
        return refplane.body_of(doc)
    except Exception:
        return None


def new_datum(doc, body, kind, name):
    if body is not None:
        return body.newObject(kind, name)
    return doc.addObject(BODILESS.get(kind, kind), name)


def drop(doc, body, obj):
    if obj is None:
        return
    name = obj.Name
    for joint in obj.InList:            # FreeCAD 26.3 grounds every datum in an assembly by a joint of its own
        if getattr(joint, "ObjectToGround", None) == obj:
            doc.removeObject(joint.Name)
    if body is not None:
        try:
            body.removeObject(obj)
        except Exception as _fw_err:
            _fw_log("refgeom2.py:114", _fw_err)
    try:
        doc.removeObject(name)
    except Exception as _fw_err:
        _fw_log("refgeom2.py:118", _fw_err)


def attach(obj, support, mode, offset=None):
    obj.MapMode = "Deactivated"         # a new support may not suit the last mode
    obj.AttachmentSupport = support
    obj.MapMode = mode
    obj.AttachmentOffset = offset or App.Placement()
    obj.Document.recompute()
    if "Invalid" in obj.State:
        raise RuntimeError(obj.getStatusString())


def begin(obj, sources=()):
    """A curve that will take in its sketches (surfacefeatures.take). sources: what one of an older version took in."""
    from . import surfacefeatures
    surfacefeatures.begin(obj, [source for source in sources if source is not None])


def older(obj):
    """A curve made before begin() and not edited since: it keeps the shape it has, so that nothing built on it moves."""
    return "FwTaken" not in obj.PropertiesList


def absorb(obj, sources):
    """SolidWorks takes the sketches of a curve into it: they hide, and show again once they are no longer picked."""
    from . import surfacefeatures
    waits = "Touched" in obj.State
    surfacefeatures.take(obj, sources)
    if not waits:
        obj.purgeTouched()          # the list of what it hides changes no shape: a new curve asked for a rebuild after OK


def _is_sketch(obj):
    try:
        return obj.isDerivedFrom("Sketcher::SketchObject")
    except Exception:
        return False


def _curve_feature(obj):
    """A curve object (helix, projected/composite/XYZ curve): edges only, in one chain of several."""
    try:
        if obj.isDerivedFrom("Sketcher::SketchObject") or obj.isDerivedFrom("PartDesign::Body"):
            return False
        shape = obj.Shape
        if shape.isNull() or shape.Faces or len(shape.Edges) < 2:
            return False
        if not shape.Wires and getattr(obj, "SWCurve", False):
            import Part
            return len(Part.sortEdges(shape.Edges)) == 1        # a projected curve is its edges, side by side
        return len(shape.Wires) == 1 and len(shape.Wires[0].Edges) == len(shape.Edges)
    except Exception:
        return False


def one_curve(obj):
    """True for a helix, a projected curve or another curve object: one entity in SolidWorks, so a click on any of
    its edges takes the whole curve."""
    return bool(getattr(obj, "SWCurve", False)) and (_curve_feature(obj) or len(obj.Shape.Edges) == 1)


# promptink-fix01: what the Message box says before anything is picked or typed: black, as SolidWorks' prompts
PROMPTS = ("Select ", "Type ")


class PickBox(QtWidgets.QListWidget):
    """A SolidWorks selection box: blue while it takes the picks; a second pick takes one out."""

    def __init__(self, panel, name, kinds, many=False, height=26):
        super().__init__()
        self.panel, self.kinds, self.many = panel, kinds, many
        self.fits = None        # a test of its own for a pick, fits(obj, sub)
        self.setObjectName(name)
        self.setFixedHeight(height)
        self.items = []         # [(obj, sub)]
        self.setStyleSheet(WHITE)

    def mousePressEvent(self, event):
        self.panel.activate(self)
        super().mousePressEvent(event)

    def focusInEvent(self, event):
        self.panel.activate(self)
        super().focusInEvent(event)

    def take(self, obj, sub):
        kind = element_kind(obj, sub)
        if kind not in self.kinds and "sketch" in self.kinds and sub and _is_sketch(obj):
            # SolidWorks: a click on a sketch's line or point picks the sketch for a sketch box
            # (fix155: a preselected or clicked sketch entity left "Select a sketch to project.")
            kind, sub = "sketch", ""
        elif sub and "curve" in self.kinds and "sketch" in self.kinds and _curve_feature(obj):
            # SolidWorks: a helix, projected or composite curve is one entity: a click on any of its
            # edges takes the whole curve (fix155: Composite Curve took one turn of a helix)
            kind, sub = "curve", ""
        elif sub and "sketch3d" in self.kinds and kind not in self.kinds and sketch3d_of(obj):
            kind, sub = "sketch3d", ""
        if kind not in self.kinds or self.fits is not None and not self.fits(obj, sub):
            return False
        for i, (o, s) in enumerate(self.items):
            if o == obj and s == sub:
                del self.items[i]
                self.show_items()
                return True
        if self.many:
            self.items.append((obj, sub))
        else:
            self.items = [(obj, sub)]
        self.show_items()
        return True

    def show_items(self):
        self.clear()
        try:
            from . import refplanelook          # SolidWorks' names: Vertex<1>, Edge<1>, Point1@Sketch1
            texts = refplanelook.sw_labels(list(self.items))
        except Exception as _fw_err:
            _fw_log("refgeom2.py:sw_labels", _fw_err)
            texts = [label(o, s) for o, s in self.items]
        for text in texts:
            self.addItem(text)

    def first(self):
        return self.items[0] if self.items else None


class _Escape(QtCore.QObject):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        t = event.type()
        if t in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride) and event.key() == QtCore.Qt.Key_Escape \
                and not event.modifiers():
            if t == QtCore.QEvent.KeyPress and _OPEN and _OPEN[0] is self.panel:
                QtCore.QTimer.singleShot(0, self.panel.reject)
            return True
        return False


_OPEN = []


def current():
    return _OPEN[0] if _OPEN else None


class PM:
    """The task dialog base: a message box, pick boxes, one transaction, check and cross."""

    TITLE = ""
    ICON = ""
    body = None         # where a datum goes

    def __init__(self, doc):
        _OPEN[:] = [self]
        self.doc = doc
        self.boxes = []
        self.active = None
        self.made = []
        self.ok = False
        self.opened = False
        self.busy = False
        self.filling = True     # until start(): a page half filled in wrote its empty rows to the feature
        doc.openTransaction(self.TITLE)
        try:
            self.opened = True
            msg = QtWidgets.QWidget()
            msg.setWindowTitle("Message")
            msg.setProperty("swstyle_pm_title", self.TITLE)
            msg.setProperty("swstyle_pm_icon", self.ICON)
            lay = QtWidgets.QVBoxLayout(msg)
            self.message = QtWidgets.QLabel("", msg)
            self.message.setObjectName("SW%sMessage" % self.TITLE.replace(" ", "").replace("/", ""))
            self.message.setWordWrap(True)
            lay.addWidget(self.message)
            self.form = [msg]
            self._esc = _Escape(self)
            self._views = []
            try:
                for w in [v for v in Gui.getMainWindow().findChildren(QtWidgets.QWidget) if v.inherits("QOpenGLWidget")]:
                    w.installEventFilter(self._esc)
                    self._views.append(w)
            except Exception as _fw_err:
                _fw_log("refgeom2.py:261", _fw_err)
        except BaseException:
            try:
                doc.abortTransaction()
            except Exception:
                pass
            raise

    def group(self, title, name=None):
        box = QtWidgets.QWidget()
        box.setWindowTitle(title)
        if name:
            box.setObjectName(name)
        lay = QtWidgets.QVBoxLayout(box)
        self.form.append(box)
        return box, lay

    def pick_box(self, name, kinds, many=False, height=26):
        b = PickBox(self, name, kinds, many, height)
        self.boxes.append(b)
        return b

    def activate(self, box):
        self.active = box
        self._mark()

    def _mark(self):
        """pkg108: the boxes marked as every other PM's (pmboxes): the active one pink, the
        active empty one needed (so OK and the opening keyboard wait for the pick)."""
        for b in self.boxes:
            try:
                pmboxes.mark(b, b is self.active, need=b is self.active and not b.items and not self.ok)
            except Exception:
                b.setStyleSheet(BLUE if b is self.active else WHITE)

    def start(self, picks=()):
        if self.boxes and self.active is None:
            self.activate(self.boxes[0])
        for obj, sub in picks:
            self._take(obj, sub)
        self.filling = False
        self.update()
        Gui.Selection.clearSelection()
        if isinstance(self, (CoordinateSystemPM, PointPM)):
            refplane.listen(self)
        else:
            Gui.Selection.addObserver(self, 0)      # 0: the pick as the assembly sees it, not as the part's own file does

    def begin(self):
        """The page's undo step is open from the start."""

    # --- picks
    def _gone(self):
        """True when this page was closed from outside (Gui.Control.closeDialog(), as when another
        command starts): it stops listening, so it no longer clears the next page's picks."""
        try:
            alive = bool(_OPEN) and _OPEN[0] is self and bool(Gui.Control.activeDialog())
        except Exception:
            alive = False
        if alive:
            return False
        if _OPEN and _OPEN[0] is self:
            _OPEN[:] = []
        for w in self._views:
            try:
                w.removeEventFilter(self._esc)
            except Exception as _fw_err:
                _fw_log("refgeom2.py:315", _fw_err)
        self._views = []
        QtCore.QTimer.singleShot(0, self._unwatch)     # not from inside the observer's own call
        return True

    def _unwatch(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("refgeom2.py:324", _fw_err)

    def addSelection(self, doc, name, sub, pnt):
        if self._gone() or pickguard.stale(self, self.doc):
            return
        from . import asmincontext
        found = asmincontext.own_pick(self.doc, doc, name, sub)
        if found is None:
            return
        obj, sub = found
        if obj is None or obj in self.made:
            return
        obj, sub = refplane.resolve(obj, sub, self.body) if isinstance(self, (CoordinateSystemPM, PointPM)) \
            else refplane.resolve_placed(obj, sub)
        sub = self._vertex_near(obj, sub, pnt)
        QtCore.QTimer.singleShot(0, lambda: self._picked(obj, sub))

    def _vertex_near(self, obj, sub, pnt, pixels=6):
        """A click a few pixels from an edge's end, where the open boxes take only points: the vertex. SolidWorks'
        point boxes filter to points, so a click at a corner picks the corner; FreeCAD gives the edge there
        (features-424: Curve Through Reference Points dropped two of three corner clicks)."""
        try:
            if not (sub and sub.split(".")[-1].startswith("Edge") and pnt is not None):
                return sub
            shown = [b for b in self.boxes if not b.isHidden()]
            if not shown or any(set(b.kinds) - {"point"} for b in shown):
                return sub
            shape, name, before = refplane.counted_in(obj, sub)
            edge = shape.getElement(name)
            view = Gui.ActiveDocument.ActiveView
            at = viewpixel.on_screen(view, App.Vector(*pnt))
            from . import asmincontext
            body = obj.getParentGeoFeatureGroup() if hasattr(obj, "getParentGeoFeatureGroup") else None
            moved = asmincontext.body_frame(body) if body is not None and body.Document is not App.ActiveDocument else None
            best = None
            for v in edge.Vertexes:
                sx, sy = viewpixel.on_screen(view, v.Point if moved is None else moved.multVec(v.Point))
                d = ((sx - at[0]) ** 2 + (sy - at[1]) ** 2) ** 0.5
                if d <= pixels * _dpr() and (best is None or d < best[0]):
                    best = (d, v)
            if best is None:
                return sub
            for i, v in enumerate(shape.Vertexes, 1):
                if v.isSame(best[1]):
                    return "%sVertex%d" % (before, i)
        except Exception as _fw_err:
            _fw_log("refgeom2.py:_vertex_near", _fw_err)
        return sub

    def _picked(self, obj, sub):
        if self._gone():
            return
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("refgeom2.py:343", _fw_err)
        self._take(obj, sub)
        self.update()

    def _take(self, obj, sub):
        """The active box takes the pick, else the first shown box that takes it; a box that takes
        one pick hands on to the next empty box, as SolidWorks moves down the PropertyManager."""
        if isinstance(self, (CoordinateSystemPM, PointPM)):
            obj, sub = refplane.datum_ref(obj, sub, self.body, self)    # datums: picks in another frame
            if obj is None:
                return False
        shown = [b for b in self.boxes if not b.isHidden()]
        order = ([self.active] if self.active in shown else []) + [b for b in shown if b is not self.active]
        for b in order:
            if b.take(obj, sub):
                if not b.many and b.items:
                    nxt = next((x for x in shown if not x.items and x is not b), None)
                    if nxt is not None:
                        self.activate(nxt)
                return True
        return False

    # --- result
    def build(self):
        """Make or update the result; raise RuntimeError with what is missing."""
        raise NotImplementedError

    def changed(self, *_args):
        self.update()

    def update(self):
        if self.busy:
            return
        self.busy = True
        try:
            self.layout_rows()
            if self.filling:
                return
            self.build()
            self.message.setText(self.done_text())
            self.message.setStyleSheet("QLabel { color: #2e7d32; border: none; background: transparent; }")
            self.ok = True
        except Exception as error:
            self.message.setText(str(error))
            # promptblack-1121: a "Select ..." prompt is black in SolidWorks' yellow Message box; red is for errors
            # promptink-fix01: "Type two or more points ..." (Curve Through XYZ Points, nothing given yet) is a prompt too
            ink = "#000000" if str(error).startswith(PROMPTS) else "#c00000"
            self.message.setStyleSheet("QLabel { color: %s; border: none; background: transparent; }" % ink)
            self.ok = False
        finally:
            self.busy = False
        try:
            from . import refplanelook          # SolidWorks' green Message bar once fully defined
            done = self.ok and self.message.text() == "Fully defined"
            refplanelook.paint_label(self.message, done)
            refplanelook.paint_later(self.message, lambda: self.ok and self.message.text() == "Fully defined")
        except Exception as _fw_err:
            _fw_log("refgeom2.py:message", _fw_err)
        self._message_box()
        self._mark()

    def _message_box(self):
        """With nothing to say there is no Message box."""
        box = self.message.parentWidget()
        if box.parentWidget() is not None:
            from . import asmpm
            asmpm.group_visible(box, bool(self.message.text()))

    def shown(self):
        """The page is on the screen: its groups' title bars are there to be hidden."""
        self.layout_rows()
        self._message_box()

    def layout_rows(self):
        """Show or hide rows as the options change."""

    def done_text(self):
        return ""

    # --- check and cross
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        _OPEN[:] = []
        for w in self._views:
            try:
                w.removeEventFilter(self._esc)
            except Exception as _fw_err:
                _fw_log("refgeom2.py:403", _fw_err)
        self._views = []
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("refgeom2.py:408", _fw_err)
        Gui.Control.closeDialog()

    def accept(self):
        if not self.ok:
            return False
        self.finish()
        self.doc.commitTransaction()
        self._close()
        return True

    def finish(self):
        """Last touches before the check keeps the result."""

    def reject(self):
        if self.opened:
            from . import asmincontext
            asmincontext.cancel(self.doc)
        self.doc.recompute()
        self._close()
        return True


def _spin(value, low, high, suffix="", decimals=3, name=None):
    from .pmspin import TrimSpin
    s = TrimSpin()
    s.setDecimals(decimals)
    s.setRange(low, high)
    s.setValue(value)
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)
    if name:
        s.setObjectName(name)
    return s


def _unit_len(spin, lo, hi, doc=None, unit=True):
    """A length spin box in the part's unit (Document Properties > Units), as SolidWorks shows it; lo and hi in
    mm, evaluate.mm_of(spin) reads it back in mm. unit=False makes it a plain percentage (Point along a curve)."""
    from . import evaluate
    old = float(spin.property("swmm") or 1.0)
    sym, k = evaluate.doc_unit(doc) if unit else ("%", 1.0)
    suffix = " " + sym if unit else " %"
    if abs(old - k) < 1e-12 and spin.suffix() in (suffix, suffix.strip()):
        return spin
    spin.blockSignals(True)
    try:
        # from a percentage the number typed stays as it is, in the new unit
        v = (spin.value() * (k if spin.suffix() == " %" else old)) if unit else spin.value()
        spin.setProperty("swmm", k)
        spin.setDecimals(3 if k == 1.0 else 4)
        spin.setRange(lo / k, hi / k) if unit else spin.setRange(0.0, 1e6)
        spin.setSuffix(suffix)
        spin.setValue(v / k)
    finally:
        spin.blockSignals(False)
    return spin


def give(spin, value):
    """Shows a value kept on a feature (mm, degrees or a percentage). The box rounds it; read(spin) gives it back
    whole until another one is typed."""
    spin.setValue(value / float(spin.property("swmm") or 1.0))
    spin.setProperty("swGiven", [spin.value(), spin.suffix(), value])


def read(spin):
    from . import evaluate
    given = spin.property("swGiven")
    return given[2] if given and given[:2] == [spin.value(), spin.suffix()] else evaluate.mm_of(spin)


class _WrapLabel(QtWidgets.QLabel):
    """The text of a check box that wraps onto a second line at the standard pane width, as
    SolidWorks' PropertyManager does; a click on it ticks the box."""

    def __init__(self, text, box):
        super().__init__(text)
        self.box = box
        self.setWordWrap(True)
        self.setBuddy(box)

    def mousePressEvent(self, event):
        if self.box.isEnabled():
            self.box.toggle()


class _WrapCheck(QtWidgets.QCheckBox):
    """A check box whose text sits in a wrapping label beside it; text() still gives that text."""

    def __init__(self, text):
        super().__init__()
        self._text = text

    def text(self):
        return self._text


def _wrap_check(lay, text, name):
    box = _WrapCheck(text)
    box.setObjectName(name)
    box.setToolTip(text)
    box.setAccessibleName(text)
    lab = _WrapLabel(text, box)
    lab.setObjectName(name + "Text")
    row = QtWidgets.QHBoxLayout()
    row.addWidget(box, 0, QtCore.Qt.AlignTop)
    row.addWidget(lab, 1)
    lay.addLayout(row)
    return box


def _row(lay, text, widget):
    row = QtWidgets.QHBoxLayout()
    lab = QtWidgets.QLabel(text)
    row.addWidget(lab)
    row.addWidget(widget, 1)
    lay.addLayout(row)
    return lab


# =========================================================================== Coordinate System
AXES = ("X", "Y", "Z")
# FreeCAD's origin-and-two-axes modes for the pairs of axes picked
O_MODES = {("X", "Y"): "OXY", ("X", "Z"): "OXZ", ("Y", "Z"): "OYZ",
           ("Y", "X"): "OYX", ("Z", "X"): "OZX", ("Z", "Y"): "OZY"}
# Reverse an axis: turned half round another axis (the system stays right-handed)
REVERSE_ABOUT = {"X": V(0, 0, 1), "Y": V(0, 0, 1), "Z": V(1, 0, 0)}


def default_origin(doc, body=None):
    """SolidWorks: a coordinate system with no origin picked sits at the part's (or assembly's) origin; FreeCAD's
    origin point of the body, else of the active part or assembly, else of the document's one assembly or part."""
    holders = [body] if body is not None else []
    try:
        holders.append(Gui.ActiveDocument.ActiveView.getActiveObject("part"))
    except Exception as _fw_err:
        _fw_log("refgeom2.py:default_origin", _fw_err)
    holders += [o for o in doc.Objects if o.TypeId.startswith("Assembly::") or o.TypeId == "App::Part"]
    bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
    holders += bodies if len(bodies) == 1 else []
    for h in holders:
        for f in getattr(getattr(h, "Origin", None), "OriginFeatures", []) or []:
            if f.TypeId == "App::Point" and getattr(f, "Role", "") == "Origin":
                return (f, "")
    return None


def _axis_dir(origin, pick):
    """rgdeep: the direction an axis pick gives: an edge or axis its direction, a point the way from the origin
    (a pick or a place) to it, a plane or flat face its normal (SolidWorks takes all three)."""
    kind = element_kind(*pick)
    if kind == "plane":
        return refplane._plane_of(*pick)[1] if pick[1] else \
            pick[0].Placement.Rotation.multVec(V(0, 0, 1))
    if kind == "point":
        at = refplane._point_of(*pick) if pick[1] else V(pick[0].Placement.Base)
        if isinstance(origin, App.Vector):
            return at - origin
        o = refplane._point_of(*origin) if origin is not None and origin[1] else \
            (V(origin[0].Placement.Base) if origin is not None else V())
        return at - o
    if kind == "line":
        if pick[1]:
            return refplane._line_of(*pick)[1]
        return pick[0].Placement.Rotation.multVec(V(0, 0, 1))
    raise RuntimeError("Select an edge, a point or a plane for the axis.")


def plane_axes(axes):
    """The axes picked on a plane or flat face (FreeCAD's origin-and-axes modes take only edges and points)."""
    return [a for a in AXES if axes.get(a) and element_kind(*axes[a]) == "plane"]


def cs_rotation(origin, axes):
    """The coordinate system's rotation from the picked axes, as FreeCAD's O-modes make it: the first picked
    axis exact, the second made square to it."""
    picked = [a for a in AXES if axes.get(a)]
    dirs = {a: _axis_dir(origin, axes[a]) for a in picked}
    for a, d in dirs.items():
        if d.Length < 1e-9:
            raise RuntimeError("The %s axis pick gives no direction." % a)
    order = "".join(picked[:2]) + "".join(a for a in AXES if a not in picked[:2])
    if len(picked) == 1:
        order = {"X": "XYZ", "Y": "YXZ", "Z": "ZXY"}[picked[0]]
    x, y, z = (App.Vector(dirs.get(a, V())) for a in AXES)
    return App.Rotation(x, y, z, order)


def cs_recipe(origin, axes, reverse=(), position=None, rotation=None):
    """(support, mode, offset) for the coordinate system. axes: {"X": (obj, sub), ...}."""
    picked = [a for a in AXES if axes.get(a)]
    support = []
    if origin is not None:
        support.append(origin)
    if plane_axes(axes) and origin is not None:
        # rgdeep: a plane for an axis: FreeCAD's O-modes cannot take it (it failed: "all directions supplied are
        # zero"); the system sits on its origin (Translate) and is turned by the picks (follow_cs after rebuilds)
        rot = cs_rotation(origin, axes)
        for a in reverse:
            rot = rot.multiply(App.Rotation(REVERSE_ABOUT[a], 180))
        if rotation is not None and any(rotation):
            rot = rot.multiply(App.Rotation(*rotation[::-1]))
        return support, "Translate", App.Placement(V(*position) if position is not None else V(), rot)
    if len(picked) >= 2 and origin is not None:
        pair = tuple(picked[:2])
        mode = O_MODES[pair]
        support += [axes[pair[0]], axes[pair[1]]]
    elif len(picked) == 1 and origin is not None:
        # one axis: SolidWorks keeps the others as square to it as it can
        mode = {"X": "OXY", "Y": "OYX", "Z": "OZX"}[picked[0]]
        support.append(axes[picked[0]])
    elif origin is not None:
        mode = "Translate"
    elif picked:
        raise RuntimeError("Select a point for the origin.")
    else:
        mode = "Deactivated"
    rot = App.Rotation()
    for a in reverse:
        rot = rot.multiply(App.Rotation(REVERSE_ABOUT[a], 180))
    if rotation is not None:
        rot = App.Rotation(*rotation[::-1]).multiply(rot) if any(rotation) else rot
    offset = App.Placement(V(*position) if position is not None else V(), rot)
    return support, mode, offset


def cs_place(origin, axes, reverse=(), position=None, rotation=None):
    """(support, mode, offset) with the numeric values as SolidWorks takes them: a position from the part's origin
    in the place of the origin pick, a rotation from the part's axes in the place of the axis picks."""
    if rotation is not None:
        axes, reverse = {}, ()
    if position is None:
        return cs_recipe(origin, axes, reverse, None, rotation)
    rot = cs_rotation(V(*position), axes) if any(axes.values()) else App.Rotation()
    for a in reverse:
        rot = rot.multiply(App.Rotation(REVERSE_ABOUT[a], 180))
    if rotation is not None:
        rot = App.Rotation(*rotation[::-1])
    return [], "Deactivated", App.Placement(V(*position), rot)


def _angles(rotation):
    """A rotation as the page's three numbers, about X, then Y, then Z."""
    return tuple(rotation.toEuler()[::-1])


class CoordinateSystemPM(PM):
    TITLE = "Coordinate System"
    ICON = "REFGEO_CSYS"

    def __init__(self, doc, picks=(), editing=None):
        super().__init__(doc)
        self.body = holder(doc) if editing is None else refplane.home_of(editing)
        self.cs = None
        self.editing = editing      # the coordinate system this page edits, None for a new one
        self.added = False          # an older version added the numbers to the picks: one made so keeps both
        box, lay = self.group("Selections", "SWCSysSelections")
        lay.addWidget(QtWidgets.QLabel("Position"))
        self.origin = self.pick_box("SWCSysOrigin", ("point",))
        lay.addWidget(self.origin)
        self.numeric_pos = _wrap_check(lay, "Define position with numeric values", "SWCSysNumericPosition")
        self.pos = [_unit_len(_spin(0.0, -1e7, 1e7, " mm", name="SWCSysPos" + a), -1e7, 1e7, doc) for a in AXES]
        self.pos_labels = [_row(lay, a, s) for a, s in zip(AXES, self.pos)]
        lay.addWidget(QtWidgets.QLabel("Orientation"))
        self.axis_box, self.axis_label, self.reverse = {}, {}, {}
        for a in AXES:
            row = QtWidgets.QHBoxLayout()
            rev = QtWidgets.QCheckBox("Reverse %s Axis Direction" % a)
            rev.setObjectName("SWCSysReverse" + a)
            b = self.pick_box("SWCSysAxis" + a, ("line", "point", "plane"))
            self.axis_label[a] = QtWidgets.QLabel("%s axis" % a)
            row.addWidget(self.axis_label[a])
            row.addWidget(b, 1)
            lay.addLayout(row)
            lay.addWidget(rev)
            self.axis_box[a], self.reverse[a] = b, rev
            rev.toggled.connect(self.changed)
        self.numeric_rot = _wrap_check(lay, "Define rotation with numeric values", "SWCSysNumericRotation")
        self.rot = [_spin(0.0, -360, 360, "°", 2, name="SWCSysRot" + a) for a in AXES]
        self.rot_labels = [_row(lay, "Rotate about %s" % a, s) for a, s in zip(AXES, self.rot)]
        if editing is not None:
            self._load(editing)
        for w in self.pos + self.rot:
            w.valueChanged.connect(self.changed)
        self.numeric_pos.toggled.connect(self._position)
        self.numeric_rot.toggled.connect(self._rotation)
        self.start(picks)

    def _load(self, cs):
        origin, axes, reverse, position, rotation, self.added = cs_values(cs)
        if origin is not None and origin != default_origin(self.doc, self.body):
            self.origin.items = [origin]
            self.origin.show_items()
        for a, pick in axes.items():
            self.axis_box[a].items = [pick]
            self.axis_box[a].show_items()
        for a in reverse:
            self.reverse[a].setChecked(True)
        for box, spins, values in ((self.numeric_pos, self.pos, position), (self.numeric_rot, self.rot, rotation)):
            box.setChecked(values is not None)
            for spin, value in zip(spins, values or ()):
                give(spin, value)

    def _fill(self, spins, values):
        """Numbers that take over from picks start where the picks had put it."""
        self.busy = True
        try:
            for spin, value in zip(spins, values):
                give(spin, value)
        finally:
            self.busy = False
        self.update()

    def _position(self, on):
        if not self.numeric_pos.isChecked() and not self.numeric_rot.isChecked():
            self.added = False
        self._fill(self.pos, self.cs.Placement.Base if on and self.cs is not None and not self.added else ())

    def _rotation(self, on):
        if not self.numeric_pos.isChecked() and not self.numeric_rot.isChecked():
            self.added = False
        self._fill(self.rot, _angles(self.cs.Placement.Rotation) if on and self.cs is not None and not self.added else ())

    def layout_rows(self):
        # numeric values take the place of the picks, which go out of the way (no greyed control: our rule)
        self.origin.setVisible(self.added or not self.numeric_pos.isChecked())
        for a in AXES:
            for w in (self.axis_box[a], self.axis_label[a], self.reverse[a]):
                w.setVisible(self.added or not self.numeric_rot.isChecked())
        for w, l in zip(self.pos, self.pos_labels):
            w.setVisible(self.numeric_pos.isChecked())
            l.setVisible(self.numeric_pos.isChecked())
        for w, l in zip(self.rot, self.rot_labels):
            w.setVisible(self.numeric_rot.isChecked())
            l.setVisible(self.numeric_rot.isChecked())

    def values(self):
        """(axis picks, reversed axes, position, rotation) as the page has them."""
        pos = tuple(read(s) for s in self.pos) if self.numeric_pos.isChecked() else None
        rot = tuple(read(s) for s in self.rot) if self.numeric_rot.isChecked() else None
        if rot is not None and not self.added:
            return {}, [], pos, rot
        return {a: self.axis_box[a].first() for a in AXES}, [a for a in AXES if self.reverse[a].isChecked()], pos, rot

    def state(self):
        """What the user can change on the page."""
        return [box.items[:] for box in self.boxes], self.values()[1:], self.added

    def result(self):
        return self.cs

    def adopt(self, cs):
        """The page's result is this coordinate system (the edited one)."""
        self.cs, self.made = cs, [cs]

    def recipe(self):
        axes, rev, pos, rot = self.values()
        origin = self.origin.first()
        if origin is None and any(axes.values()):
            origin = default_origin(self.doc, self.body)       # SolidWorks: axes picked, no origin: the model's origin
        return (cs_recipe if self.added else cs_place)(origin, axes, rev, pos, rot)

    def build(self):
        support, mode, offset = self.recipe()
        if self.cs is None:
            self.cs = new_datum(self.doc, self.body, "PartDesign::CoordinateSystem", "CoordinateSystem")
            self.made = [self.cs]
        if mode == "Deactivated":
            self.cs.MapMode = "Deactivated"
            self.cs.AttachmentSupport = None
            self.cs.Placement = offset
            self.doc.recompute()
        else:
            _attach_cs(self.cs, support, mode, offset)

    def finish(self):
        axes, rev, pos, rot = self.values()
        keep_cs_axes(self.cs, axes, rev, rot, pos, self.added)
        refplane.tidy(self.doc, self.body)
        self.doc.recompute()

    def done_text(self):
        return "Fully defined" if self.origin.items or self.numeric_pos.isChecked() else \
            "The coordinate system is at the part's origin."


def make_coordinate_system(doc, origin=None, axes=None, reverse=(), position=None, rotation=None):
    """The Coordinate System without the PropertyManager (for macros and tests)."""
    body = holder(doc)
    if origin is None and any((axes or {}).values()):
        origin = default_origin(doc, body)
    support, mode, offset = cs_recipe(origin, axes or {}, reverse, position, rotation)
    doc.openTransaction("Coordinate System")
    try:
        cs = new_datum(doc, body, "PartDesign::CoordinateSystem", "CoordinateSystem")
        if mode == "Deactivated":
            cs.Placement = offset
            doc.recompute()
        else:
            _attach_cs(cs, support, mode, offset)
        keep_cs_axes(cs, axes or {}, reverse, rotation, position, True)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    return cs


CS_KEEP = datumkeep.GROUP


def keep_cs_axes(cs, axes, reverse=(), rotation=None, position=None, added=False):
    """rgdeep: the axis picks kept on the coordinate system (plain properties): Edit Feature puts each back in its
    own box (an edited Z-only system came back with its Z edge in the X box and was turned), and a system turned by
    a plane follows the plane at each rebuild (settle_cs). added: the numbers go on top of the picks (cs_recipe),
    not in their place (cs_place)."""
    import json
    try:
        for a in AXES:
            prop = "FwAxis" + a
            if prop not in cs.PropertiesList:
                cs.addProperty("App::PropertyLinkSubGlobal", prop, CS_KEEP, "The %s axis pick" % a)
                cs.setEditorMode(prop, 2)
            pick = axes.get(a)
            setattr(cs, prop, (pick[0], [pick[1]] if pick[1] else []) if pick else None)
        if "FwAxes" not in cs.PropertiesList:
            cs.addProperty("App::PropertyString", "FwAxes", CS_KEEP, "Reverse and rotation of the axis picks")
            cs.setEditorMode("FwAxes", 2)
        cs.FwAxes = json.dumps({"v": datumkeep.VERSION, "reverse": list(reverse or ()),
                                "rotation": list(rotation) if rotation else None,
                                "position": list(position) if position is not None else None, "added": added,
                                "axes": [a for a in AXES if axes.get(a)], "planes": bool(plane_axes(axes))})
        datumkeep.say(cs, "")
    except Exception as _fw_err:
        _fw_log("refgeom2.py:keep_cs_axes", _fw_err)


def kept_cs_axes(cs):
    """{axis: (obj, sub)} kept on the coordinate system, else None (made before rgdeep, or another way)."""
    if "FwAxisX" not in cs.PropertiesList:
        return None
    out = {}
    for a in AXES:
        link = getattr(cs, "FwAxis" + a, None)
        if link and link[0] is not None:
            out[a] = (link[0], link[1][0] if link[1] else "")
    return out


def cs_values(cs):
    """(origin pick, axis picks, reversed axes, position, rotation, added) a coordinate system was made from."""
    kept = datumkeep.data(cs)
    picks = [(obj, sub) for obj, subs in cs.AttachmentSupport or [] for sub in subs or ("",)]
    origin, mode, offset = picks[0] if picks else None, cs.MapMode, cs.AttachmentOffset
    if datumkeep.version(cs) >= datumkeep.VERSION:
        return origin, kept_cs_axes(cs), kept["reverse"], kept["position"], kept["rotation"], kept["added"]
    # an older one: the numbers are in its offset, on top of what the picks give
    axes = kept_cs_axes(cs)
    if axes is None:            # FreeCAD's mode names them (OZX: the second pick is the Z axis, the third the X axis)
        axes = dict(zip(mode[1:], picks[1:3])) if mode in O_MODES.values() else {}
    free = mode in ("Deactivated", "Translate")
    if "FwAxes" in cs.PropertiesList:
        rotation = kept.get("rotation")
    else:
        turn = cs.Placement.Rotation if free else offset.Rotation
        rotation = None if turn.isSame(App.Rotation(), 1e-9) else _angles(turn)
    at = cs.Placement.Base if mode == "Deactivated" else offset.Base
    position = tuple(at) if at.Length > 1e-9 else None
    reverse = kept.get("reverse") or []
    return origin, axes, reverse, position, rotation, \
        bool(position and origin or rotation and (reverse or any(axes.values())))


def settle_cs(cs):
    """A coordinate system FreeCAD does not turn itself (a plane or flat face gives an axis, or it has a typed
    position) follows its picks; True when it moved."""
    kept = datumkeep.data(cs)
    if not kept or cs.MapMode not in ("Translate", "Deactivated"):
        return False
    older = datumkeep.version(cs) < datumkeep.VERSION
    if older and not (kept.get("planes") and cs.MapMode == "Translate" and cs.AttachmentSupport):
        return False
    origin, axes, reverse, position, rotation, added = cs_values(cs)
    _s, mode, offset = (cs_recipe if older or added else cs_place)(origin, axes, reverse, position, rotation)
    if mode != cs.MapMode:
        return False
    place = offset if mode == "Deactivated" else App.Placement(cs.Placement.Base, offset.Rotation)
    if place.isSame(cs.Placement, 1e-9):
        return False
    cs.Placement = place
    return True


def _follow_along(pt):
    """A point an older version placed a distance along a curve stays that distance along it when the curve's length changes
    (FreeCAD keeps the point at its fraction of the curve; SolidWorks keeps the distance)."""
    d = float(getattr(pt, "FwAlongDistance", -1.0))
    if d < 0 or pt.MapMode != "OnEdge" or not pt.AttachmentSupport:
        return False
    obj, subs = pt.AttachmentSupport[0]
    edge = refplane.shape_of(obj, subs[0] if subs else "").Edges[0]
    if edge.Length <= 0:
        return False
    t = _edge_parameter(edge, min(1.0, d / edge.Length))
    if abs(t - pt.MapPathParameter) < 1e-9:
        return False
    pt.MapPathParameter = t
    return True


VERTEX_KEEP = "FwVertexEdges"


def keep_vertex_edges(datum):
    """rgvertex-01: the edges that meet at each model vertex a point or coordinate system sits on, kept by their
    FreeCAD element-map names. FreeCAD 1.1 can lose a pad's corner vertex when the pad's length changes
    ("?Vertex4": the coordinate system went Invalid and stayed behind); SolidWorks' follows the corner. follow_corners()
    finds the corner again where the kept edges that still exist meet."""
    import json
    try:
        keep = []
        for obj, subs in datum.AttachmentSupport or []:
            for sub in subs:
                if not sub.startswith("Vertex"):
                    continue
                shape = obj.Shape
                v = shape.getElement(sub)
                names = []
                for i, e in enumerate(shape.Edges, 1):
                    if any(x.isSame(v) for x in e.Vertexes):
                        m = shape.getElementMappedName("Edge%d" % i)
                        m = m[0] if isinstance(m, (tuple, list)) else m
                        if m:
                            names.append(m)
                keep.append([obj.Name, names])
        if not keep and VERTEX_KEEP not in datum.PropertiesList:
            return
        if VERTEX_KEEP not in datum.PropertiesList:
            datum.addProperty("App::PropertyString", VERTEX_KEEP, "FreeCAD references",
                              "Edges meeting at the vertex the datum sits on")
            datum.setEditorMode(VERTEX_KEEP, 2)
        text = json.dumps(keep)
        if getattr(datum, VERTEX_KEEP) != text:
            setattr(datum, VERTEX_KEEP, text)
    except Exception as _fw_err:
        _fw_log("refgeom2.py:keep_vertex_edges", _fw_err)


def _corner(obj, mapped):
    """The vertex of obj ("VertexN") where the kept edges that still exist meet, when two or more are left."""
    shape = obj.Shape
    emap = shape.ElementMap
    edges = []
    for m in mapped:
        n = emap.get(m)
        if n and n.startswith("Edge"):
            try:
                edges.append(shape.getElement(n))
            except Exception:
                continue
    if len(edges) < 2:
        return None
    hits = [i for i, v in enumerate(shape.Vertexes, 1) if all(any(x.isSame(v) for x in e.Vertexes) for e in edges)]
    return "Vertex%d" % hits[0] if len(hits) == 1 else None


def _follow_vertex(datum):
    """A datum whose model vertex FreeCAD lost ("?VertexN") goes back on the corner where its kept edges meet."""
    support = list(datum.AttachmentSupport or [])
    if not any(s.startswith("?Vertex") for _o, subs in support for s in subs):
        return False
    import json
    try:
        kept = json.loads(getattr(datum, VERTEX_KEEP, "") or "[]")
    except Exception:
        return False
    k, out, changed = 0, [], {}
    for obj, subs in support:
        new = []
        for s in subs:
            if s.lstrip("?").startswith("Vertex"):
                entry = kept[k] if k < len(kept) else None
                k += 1
                if s.startswith("?") and entry is not None and entry[0] == obj.Name:
                    hit = _corner(obj, entry[1])
                    if hit:
                        changed[obj.Name, s] = hit
                        s = hit
            new.append(s)
        out.append((obj, new))
    if not changed:
        return False
    mode = datum.MapMode
    datum.AttachmentSupport = [(o, ss) for o, ss in out]
    datum.MapMode = mode
    keep_vertex_edges(datum)
    for prop in datumkeep.lost(datum):          # the pick kept beside the attachment is the same corner
        pick = datumkeep.pick_of(datum, prop)
        if pick is not None and (pick[0].Name, pick[1]) in changed:
            datumkeep.put_pick(datum, prop, (pick[0], changed[pick[0].Name, pick[1]]), "")
    return True


def follow_corners(doc):
    """After a rebuild: the datums whose corner FreeCAD lost go back on it; True when one did."""
    changed = False
    for o in doc.Objects:
        try:
            if VERTEX_KEEP in o.PropertiesList and _follow_vertex(o):
                changed = True
        except Exception as error:
            App.Console.PrintLog("FreeCAD: %s not worked out again: %s\n" % (o.Label, error))
    return changed


def _attach_cs(cs, support, mode, offset):
    """FreeCAD's Translate mode takes only the origin from the vertex; the orientation is the
    object's own Placement, so Reverse and the numeric rotation go there (they did nothing before)."""
    if mode != "Translate":
        attach(cs, support, mode, offset)
        keep_vertex_edges(cs)
        return
    attach(cs, support, mode, App.Placement(offset.Base, App.Rotation()))
    keep_vertex_edges(cs)
    cs.Placement = App.Placement(cs.Placement.Base, offset.Rotation)
    cs.Document.recompute()


# =========================================================================== Point
POINT_TYPES = (
    ("ArcCenter", "Arc Center", ("circle",)),
    ("FaceCenter", "Center of Face", ("plane", "face")),
    ("Intersection", "Intersection", ("line", "circle", "curve", "plane", "face")),
    ("Projection", "Projection", ("point", "plane", "face", "line", "circle", "curve")),
    ("OnPoint", "On Point", ("point",)),
    ("AlongCurve", "Along curve distance or multiple reference point", ("line", "circle", "curve")),
)
ALONG = ("Distance", "Percentage", "Evenly Distribute")


def point_guess(kinds):
    k = sorted(kinds)
    if k == ["circle"]:
        return "ArcCenter"
    if len(k) == 1 and k[0] in ("plane", "face"):
        return "FaceCenter"
    if len(k) == 2 and "point" in k:
        return "Projection"
    if len(k) == 2:
        return "Intersection"
    if k == ["point"]:
        return "OnPoint"
    if len(k) == 1 and k[0] in ("line", "curve"):
        return "AlongCurve"
    return None


def _edge_parameter(edge, fraction):
    """FreeCAD's OnEdge parameter (0 to 1 over the curve) at a fraction of the edge's length."""
    length = edge.Length
    p = edge.getParameterByLength(max(0.0, min(length, fraction * length)))
    a, b = edge.FirstParameter, edge.LastParameter
    return (p - a) / (b - a) if b != a else 0.0


def along_fractions(edge_length, how, value, count):
    """The points along a curve: fractions of its length (0 to 1)."""
    if how == "Evenly Distribute":
        return [k / float(count + 1) for k in range(1, count + 1)]
    if how == "Percentage":
        out = [value / 100.0 * k for k in range(1, count + 1)]
    else:
        if edge_length <= 0:
            return []
        out = [value * k / edge_length for k in range(1, count + 1)]
    return [f for f in out if f <= 1.0 + 1e-9]


def _intersection(a, b):
    sa, sb = refplane.shape_of(*a), refplane.shape_of(*b)
    dist, pairs, _info = sa.distToShape(sb)
    if dist > 1e-6:
        raise RuntimeError("The selected entities do not meet.")
    return pairs[0][0]


def point_recipes(way, picks, how="Distance", value=10.0, count=1):
    """[(support, mode, extra)] one per point. extra: {"MapPathParameter": t, "along": fraction of the length}, or
    {"at": place} where the point goes whatever FreeCAD's mode makes of the picks."""
    kinds = [element_kind(*p) for p in picks]
    if way == "ArcCenter":
        if kinds != ["circle"]:
            raise RuntimeError("Select an arc or circle edge.")
        return [([picks[0]], "CenterOfCurvature", {})]
    if way == "FaceCenter":
        if len(picks) != 1 or kinds[0] not in ("plane", "face"):
            raise RuntimeError("Select a face.")
        return [([picks[0]], "CenterOfMass", {})]
    if way == "Intersection":
        if len(picks) != 2 or not any(k in ("line", "circle", "curve") for k in kinds):
            raise RuntimeError("Select two edges, or an edge and a face or plane.")
        p = _intersection(picks[0], picks[1])
        # where the picks meet at a vertex of the model the point sits on that vertex (it follows
        # the model); elsewhere it is kept where they meet
        for obj, sub in picks:
            try:
                whole, _name, before = refplane.counted_in(obj, sub)
                for i, v in enumerate(whole.Vertexes):
                    if v.Point.distanceToPoint(p) < 1e-6:
                        return [([(obj, "%sVertex%d" % (before, i + 1))], "Vertex", {"at": p})]
            except Exception as _fw_err:
                _fw_log("refgeom2.py:705", _fw_err)
        # rgdeep: elsewhere FreeCAD's nearest-point mode on the edge (or curve) towards the other pick puts it
        # where they meet and follows the model (kept fixed before, so it stayed behind when the model changed)
        order = sorted(picks, key=lambda q: 0 if element_kind(*q) in ("line", "circle", "curve") else 1)
        return [(order, "ProximityPoint1", {"at": p})]
    if way == "Projection":
        if len(picks) != 2 or "point" not in kinds:
            raise RuntimeError("Select a point and a face, plane or edge to project it onto.")
        point = picks[kinds.index("point")]
        onto = picks[1 - kinds.index("point")]
        if element_kind(*onto) == "plane":      # past the edge of a flat face too, as in SolidWorks
            base, normal = refplane._plane_of(*onto)[:2]
            p = refplane._point_of(*point)
            return [([point], "Vertex", {"at": p - normal * (p - base).dot(normal)})]
        return [([onto, point], "ProximityPoint1", {})]
    if way == "OnPoint":
        if kinds != ["point"] or len(picks) != 1:
            raise RuntimeError("Select a sketch point or vertex.")
        return [([picks[0]], "Vertex", {})]
    if way == "AlongCurve":
        if len(picks) != 1 or kinds[0] not in ("line", "circle", "curve"):
            raise RuntimeError("Select an edge or curve.")
        edge = refplane.shape_of(*picks[0]).Edges[0]
        fr = along_fractions(edge.Length, how, value, count)
        if not fr:
            raise RuntimeError("The percentage is over 100." if how == "Percentage" else
                               "The distance is longer than the curve.")
        return [([picks[0]], "OnEdge", {"MapPathParameter": _edge_parameter(edge, f), "along": f}) for f in fr]
    raise RuntimeError("Select references to define the point.")


def _put(pt, at):
    """Moves a point to a place, whatever it is attached to; True when it was elsewhere."""
    if pt.Placement.Base.distanceToPoint(at) < 1e-7:
        return False
    if pt.MapMode == "Deactivated":
        pt.Placement = App.Placement(at, App.Rotation())
    else:
        attached = pt.Placement.multiply(pt.AttachmentOffset.inverse())
        pt.AttachmentOffset = App.Placement(attached.inverse().multVec(at), App.Rotation())
    return True


def place_point(pt, support, mode, extra):
    at = extra.get("at")
    try:
        pt.MapMode = "Deactivated"
        pt.AttachmentSupport = support or None
        pt.AttachmentOffset = App.Placement()
        pt.MapMode = mode
        pt.MapPathParameter = extra.get("MapPathParameter", 0.0)
        keep_vertex_edges(pt)
        pt.Document.recompute()
        bad = "Invalid" in pt.State
    except Exception:
        bad = True
    if bad and at is not None:
        # FreeCAD's modes take only some pairs: the point is put in its place here and at each rebuild
        pt.MapMode = "Deactivated"
        pt.AttachmentSupport = None
        bad = False
    if bad:
        raise RuntimeError(pt.getStatusString() if hasattr(pt, "getStatusString") else "The point cannot be made.")
    if at is not None:
        _put(pt, V(at))
        pt.Document.recompute()


def keep_point(pt, way, picks, how, value, extra):
    """The picks and values a point was made from. One of a set along a curve is a point of its own, with its own
    distance or percentage."""
    if "along" in extra:
        length = refplane.shape_of(*picks[0]).Edges[0].Length
        how, value = ("Distance", extra["along"] * length) if how == "Distance" else ("Percentage", extra["along"] * 100)
    datumkeep.remember(pt, picks, way=way, how=how, value=value,
                       position=list(extra["at"]) if way == "Numeric" else None)
    if "FwAlongDistance" in pt.PropertiesList:      # what an older version kept instead
        pt.FwAlongDistance = -1.0


POINT_MODES = {"CenterOfCurvature": "ArcCenter", "CenterOfMass": "FaceCenter", "Vertex": "OnPoint",
               "OnEdge": "AlongCurve"}


def point_values(pt):
    """(way, picks, how, value, position) a point was made from; a pick that is gone is None."""
    kept = datumkeep.data(pt)
    if kept:
        return kept["way"], datumkeep.picks(pt), kept["how"], kept["value"], kept["position"]
    picks = [(obj, sub) for obj, subs in pt.AttachmentSupport or [] for sub in subs or ("",)]
    if not picks:
        return "Numeric", [], "Distance", 10.0, tuple(pt.Placement.Base)
    way = POINT_MODES.get(pt.MapMode) or point_guess([element_kind(*p) for p in picks])
    how, value = "Distance", float(getattr(pt, "FwAlongDistance", -1.0))
    if way == "AlongCurve" and value < 0:
        edge = refplane.shape_of(*picks[0]).Edges[0]
        a, b = edge.FirstParameter, edge.LastParameter
        how, value = "Percentage", 100 * edge.Curve.length(a, a + (b - a) * pt.MapPathParameter) / edge.Length
    return way, picks, how, value if value >= 0 else 10.0, None


def settle_point(pt):
    """A point follows its picks where FreeCAD's attachment alone does not; True when it moved."""
    if datumkeep.version(pt) < datumkeep.VERSION:
        return _follow_along(pt)
    way, picks, how, value, _position = point_values(pt)
    if way == "Numeric":
        return False
    _support, _mode, extra = point_recipes(way, picks, how, value)[0]
    if "at" in extra:
        return _put(pt, V(extra["at"]))
    t = extra.get("MapPathParameter")
    if t is None or abs(t - pt.MapPathParameter) < 1e-9:
        return False
    pt.MapPathParameter = t
    return True


class PointPM(PM):
    TITLE = "Point"
    ICON = "REFGEO_POINT"

    def __init__(self, doc, picks=(), editing=None):
        super().__init__(doc)
        self.body = holder(doc) if editing is None else refplane.home_of(editing)
        self.points = []
        self.recipes = []           # what each point is made from
        self.editing = editing      # the point this page edits, None for a new one
        self.way = None
        self.lost = None            # (type of point, number of picks) while the edited one misses a pick
        box, lay = self.group("Selections", "SWPointSelections")
        self.refs = self.pick_box("SWPointReferences", ("point", "line", "circle", "curve", "plane", "face"),
                                  many=True, height=56)
        lay.addWidget(self.refs)
        self.buttons = {}
        group = QtWidgets.QButtonGroup(box)
        for key, text, _kinds in POINT_TYPES:
            b = QtWidgets.QToolButton(box)
            b.setObjectName("SWPoint" + key)
            # the long one on two lines, as it wraps in SolidWorks' pane: on one line it made the
            # whole PropertyManager pane 54 px wider than every other page
            b.setText(text.replace(" or multiple", " or\nmultiple"))
            b.setToolTip(text)
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setToolButtonStyle(QtCore.Qt.ToolButtonTextOnly)
            b.clicked.connect(lambda _c=False, k=key: self.set_way(k))
            group.addButton(b)
            lay.addWidget(b)
            self.buttons[key] = b
        self.how = {}
        hl = QtWidgets.QHBoxLayout()
        hg = QtWidgets.QButtonGroup(box)
        for text in ALONG:
            r = QtWidgets.QRadioButton(text)
            r.setObjectName("SWPoint" + text.replace(" ", ""))
            hg.addButton(r)
            hl.addWidget(r)
            self.how[text] = r
            r.toggled.connect(self.changed)
        self.how["Distance"].setChecked(True)
        lay.addLayout(hl)
        self.value = _spin(10.0, 0.0, 1e6, " mm", name="SWPointDistance")
        self.value_label = _row(lay, "Distance", self.value)
        self.count = QtWidgets.QSpinBox()
        self.count.setObjectName("SWPointCount")
        self.count.setRange(1, 500)
        self.count_label = _row(lay, "Number of points", self.count)
        self.value.valueChanged.connect(self.changed)
        self.count.valueChanged.connect(self.changed)
        # SolidWorks 2026: a point placed by its X, Y, Z from the part's origin, with no geometry to pick
        self.numeric_pos = _wrap_check(lay, "Define position with numeric values", "SWPointNumericPosition")
        self.pos = [_unit_len(_spin(0.0, -1e7, 1e7, " mm", name="SWPointPos" + a), -1e7, 1e7, doc) for a in AXES]
        self.pos_labels = [_row(lay, a, w) for a, w in zip(AXES, self.pos)]
        if editing is not None:
            self._load(editing)
        for w in self.pos:
            w.valueChanged.connect(self.changed)
        self.numeric_pos.toggled.connect(self._position)
        self.start(picks)

    def _load(self, pt):
        way, picks, how, value, position = point_values(pt)
        self.refs.items = [p for p in picks if p is not None]
        self.refs.show_items()
        if way == "Numeric":
            self.numeric_pos.setChecked(True)
            for w, x in zip(self.pos, position):
                give(w, x)
            return
        self.way = way
        if None in picks:
            self.lost = way, len(picks)
        self.how[how].setChecked(True)
        self.layout_rows()          # the number box in the unit of the distance or percentage
        give(self.value, value)

    def _position(self, on):
        """Numbers that take over from the picks start where the picks had put it."""
        if on and self.points:
            self.busy = True
            try:
                for w, x in zip(self.pos, self.points[0].Placement.Base):
                    give(w, x)
            finally:
                self.busy = False
        self.update()

    def _take(self, obj, sub):
        ok = super()._take(obj, sub)
        # SolidWorks picks the way again from the selections; a pick for one that was lost leaves it as it was
        self.way = self.lost[0] if self.lost and len(self.refs.items) == self.lost[1] else None
        return ok

    def state(self):
        """What the user can change on the page."""
        if self.numeric_pos.isChecked():
            return [read(w) for w in self.pos]
        return self.refs.items[:], self.kind(), self.current_how(), read(self.value)

    def result(self):
        return self.points[0]

    def adopt(self, pt):
        """The page's result is this point (the edited one)."""
        self.points, self.made = [pt], [pt]

    def kind(self):
        return self.way or point_guess([element_kind(*p) for p in self.refs.items])

    def set_way(self, key):
        self.way = key
        self.update()

    def current_how(self):
        return next(t for t, r in self.how.items() if r.isChecked())

    def layout_rows(self):
        way = self.kind()
        for key, b in self.buttons.items():
            b.setChecked(key == way)
        numeric = self.numeric_pos.isChecked()
        along = way == "AlongCurve" and not numeric
        how = self.current_how()
        several = self.editing is None      # a set is made by a new point; each is a point of its own afterwards
        for r in self.how.values():
            r.setVisible(along and (several or r is not self.how["Evenly Distribute"]))
        self.value.setVisible(along and how != "Evenly Distribute")
        self.value_label.setVisible(along and how != "Evenly Distribute")
        self.value_label.setText("Percentage" if how == "Percentage" else "Distance")
        _unit_len(self.value, 0.0, 1e6, self.doc, unit=how != "Percentage")    # Distance in the part's unit
        self.count.setVisible(along and several)
        self.count_label.setVisible(along and several)
        for w, label in zip(self.pos, self.pos_labels):
            w.setVisible(numeric)
            label.setVisible(numeric)
        # numeric values place the point with nothing picked: the picks and types go out of the
        # way rather than greyed (no greyed control: our rule)
        self.refs.setVisible(not numeric)
        for b in self.buttons.values():
            b.setVisible(not numeric)

    def build(self):
        if self.numeric_pos.isChecked():
            self.recipes = [(None, "Deactivated", {"at": V(*(read(w) for w in self.pos))})]
        elif self.refs.items:
            self.recipes = point_recipes(self.kind(), self.refs.items, self.current_how(), read(self.value),
                                         self.count.value() if self.editing is None else 1)
        else:
            self._points(0)
            raise RuntimeError("Select references and a type of point.")
        self._points(len(self.recipes))
        for pt, (support, mode, extra) in zip(self.points, self.recipes):
            place_point(pt, support, mode, extra)

    def finish(self):
        numeric = self.numeric_pos.isChecked()
        for pt, (_support, _mode, extra) in zip(self.points, self.recipes):
            keep_point(pt, "Numeric" if numeric else self.kind(), [] if numeric else self.refs.items,
                       self.current_how(), read(self.value), extra)
        refplane.tidy(self.doc, self.body)
        self.doc.recompute()

    def _points(self, n):
        while len(self.points) < n:
            self.points.append(new_datum(self.doc, self.body, "PartDesign::Point", "Point"))
        while len(self.points) > n:
            drop(self.doc, self.body, self.points.pop())
        self.made = list(self.points)
        self.doc.recompute()

    def done_text(self):
        return "Fully defined"


def make_points(doc, way, picks, how="Distance", value=10.0, count=1):
    body = holder(doc)
    doc.openTransaction("Point")
    try:
        out = []
        for support, mode, extra in point_recipes(way, picks, how, value, count):
            pt = new_datum(doc, body, "PartDesign::Point", "Point")
            place_point(pt, support, mode, extra)
            keep_point(pt, way, picks, how, value, extra)
            out.append(pt)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    return out


# =========================================================================== Helix / Spiral
DEFINED_BY = ["Pitch and Revolution", "Height and Revolution", "Height and Pitch", "Spiral"]


def _circle_of(sketch, only=False, first=False):
    """(centre, radius) of the sketch's circle (else its first arc), in the sketch's own plane. only: a sketch
    with several circles is refused. first: the first circle or arc, whatever it is (an older helix)."""
    round_ = [(i, g) for i, g in enumerate(sketch.Geometry) if hasattr(g, "Radius") and hasattr(g, "Center")]
    drawn = [g for i, g in round_ if not first and not sketch.getConstruction(i)]
    circles = [g for g in drawn if type(g).__name__ == "Circle"]
    if only and len(circles) > 1:
        raise RuntimeError("The sketch must hold one circle.")
    for g in circles + drawn + [g for _i, g in round_]:
        return V(g.Center), g.Radius
    raise RuntimeError("The sketch must hold one circle.")


def helix_size(obj):
    """(revolutions, height, pitch) from the property the Defined By uses."""
    by = obj.DefinedBy
    if by == "Pitch and Revolution":
        return obj.Revolutions, obj.Pitch.Value * obj.Revolutions, obj.Pitch.Value
    if by == "Height and Revolution":
        return obj.Revolutions, obj.Height.Value, obj.Height.Value / max(obj.Revolutions, 1e-9)
    if by == "Height and Pitch":
        return obj.Height.Value / max(obj.Pitch.Value, 1e-9), obj.Height.Value, obj.Pitch.Value
    return obj.Revolutions, 0.0, obj.Pitch.Value


def exact_helix(radius, revs, pitch, start=0.0, clockwise=False, reverse=False, taper=0.0, outward=False,
                frame=None):
    """A constant-pitch helix as OpenCascade makes it (a line on the cylinder or cone, exact, as
    SolidWorks' helix is), in the same frame and turning the same way as helixcurve.Path; None when it
    cannot be made."""
    import Part
    if revs <= 0 or pitch <= 0 or radius <= 0:
        return None
    up = -1.0 if reverse else 1.0
    left = bool(clockwise)          # seen along the axis it turns the same way once mirrored down
    angle = taper * (1.0 if outward else -1.0)
    try:
        # One edge per turn (makeLongHelix, as stock Part Helix does): the same exact curve, but the
        # swept spring is meshed for display in turns, about twice as fast as one long face.
        wire = Part.makeLongHelix(pitch, pitch * revs, radius, angle, left) if revs > 1 else \
            Part.makeHelix(pitch, pitch * revs, radius, angle, left)
    except Exception:
        try:
            wire = Part.makeHelix(pitch, pitch * revs, radius, angle, left)
        except Exception:
            return None
    m = App.Matrix()
    if reverse:
        m.scale(1, 1, -1)                       # mirrored through its base plane: it goes down
    turn = App.Matrix()
    turn.rotateZ(math.radians(start))
    m = turn.multiply(m)
    if frame is not None:
        m = frame.toMatrix().multiply(m)
    # baked into the geometry in one go (a Part feature puts its own Placement on the shape)
    return wire.transformGeometry(m)


class Helix:
    """Insert > Curve > Helix/Spiral: a helix or spiral on a sketch circle, following the sketch."""

    FRAME_FROM = ("Sketch",)

    def __init__(self, obj):
        obj.Proxy = self
        add = obj.addProperty
        add("App::PropertyBool", "SWCurve", "Base", "A FreeCAD curve")
        obj.setEditorMode("SWCurve", 2)
        obj.SWCurve = True
        add("App::PropertyLinkGlobal", "Sketch", "Helix/Spiral", "The sketch with the circle")
        add("App::PropertyEnumeration", "DefinedBy", "Helix/Spiral", "Defined By")
        obj.DefinedBy = DEFINED_BY
        add("App::PropertyBool", "VariablePitch", "Helix/Spiral", "Variable pitch (the region table)")
        add("App::PropertyLength", "Pitch", "Helix/Spiral", "Pitch")
        add("App::PropertyFloat", "Revolutions", "Helix/Spiral", "Revolutions")
        add("App::PropertyLength", "Height", "Helix/Spiral", "Height")
        add("App::PropertyBool", "Reverse", "Helix/Spiral", "Reverse direction")
        add("App::PropertyAngle", "StartAngle", "Helix/Spiral", "Start angle")
        add("App::PropertyBool", "Clockwise", "Helix/Spiral", "Clockwise (else Counterclockwise)")
        add("App::PropertyBool", "TaperHelix", "Taper Helix", "Taper Helix")
        add("App::PropertyAngle", "TaperAngle", "Taper Helix", "Taper angle")
        add("App::PropertyBool", "TaperOutward", "Taper Helix", "Taper outward")
        add("App::PropertyFloatList", "RegionRevolutions", "Region parameters", "Rev of each row")
        add("App::PropertyFloatList", "RegionPitch", "Region parameters", "P of each row")
        add("App::PropertyFloatList", "RegionDiameter", "Region parameters", "Dia of each row")
        self.ensure(obj)
        obj.Pitch, obj.Revolutions, obj.Height = 5.0, 4.0, 20.0

    @staticmethod
    def ensure(obj):
        """What a helix of an older version does not have yet."""
        if "RegionHeight" not in obj.PropertiesList:
            obj.addProperty("App::PropertyFloatList", "RegionHeight", "Region parameters", "H of each row")
        if "RegionOwnDiameter" not in obj.PropertiesList:
            obj.addProperty("App::PropertyIntegerList", "RegionOwnDiameter", "Region parameters",
                            "1 for each row with a diameter of its own, 0 for one that keeps to the circle", 4)

    def dumps(self):
        return None

    def loads(self, state):
        return None

    @staticmethod
    def stretches(obj):
        """The curve's stretches (helixcurve.runs) from the feature's values."""
        _centre, radius = _circle_of(obj.Sketch, first=older(obj))
        revs, _height, pitch = helix_size(obj)
        spiral = (-pitch if obj.Reverse else pitch) if obj.DefinedBy == "Spiral" else 0.0
        return helixcurve.runs(radius, revs, pitch, obj.TaperAngle.Value if obj.TaperHelix else 0.0,
                               obj.TaperOutward, spiral, None if older(obj) else helixcurve.table_of(obj, 2.0 * radius))

    @staticmethod
    def even(obj):
        """True when the pitch and the radius stay the same all the way."""
        return obj.DefinedBy != "Spiral" and not (obj.TaperHelix and obj.TaperAngle.Value) and \
            not helixcurve.varies(obj)

    def mustExecute(self, obj):
        return ownframe.left_behind(obj)

    @ownframe.worked
    def execute(self, obj):
        import Part
        sk = obj.Sketch
        if sk is None:
            obj.Shape = Part.Shape()
            return
        centre, radius = _circle_of(sk, first=older(obj))
        revs, height, pitch = helix_size(obj)
        frame = ownframe.placement(sk).multiply(App.Placement(centre, App.Rotation()))
        path = helixcurve.Path(self.stretches(obj), obj.StartAngle.Value, obj.Clockwise, obj.Reverse, frame)
        if self.even(obj):
            # (OpenCascade's tapered helix measures its height along the cone and only widens:
            # a tapered one stays on the drawn points)
            wire = exact_helix(radius, revs, pitch, obj.StartAngle.Value, obj.Clockwise, obj.Reverse,
                               0.0, False, frame)
            ends = path.ends()
            # the exact one, when it starts and ends where the drawn points do
            if wire is not None and wire.Vertexes and \
                    min(v.Point.distanceToPoint(ends[0]) for v in wire.Vertexes) < 1e-6 * max(radius, 1.0) and \
                    min(v.Point.distanceToPoint(ends[1]) for v in wire.Vertexes) < 1e-4 * max(radius, 1.0):
                ownframe.put(obj, wire)
                return
        ownframe.put(obj, path.old_edge(obj) if older(obj) else path.edge())


def make_helix(sketch, **values):
    doc = sketch.Document
    obj = doc.addObject("Part::FeaturePython", "Helix")
    Helix(obj)
    if App.GuiUp:
        from .curves import _CurveView
        _CurveView(obj.ViewObject)
    from . import naming
    obj.Label = naming.next_label(doc, "Helix/Spiral")      # SolidWorks: Helix/Spiral1, Helix/Spiral2
    begin(obj)
    obj.Sketch = sketch
    for k, v in values.items():
        setattr(obj, k, v)
    doc.recompute()
    return obj


class HelixPM(PM):
    TITLE = "Helix/Spiral"
    ICON = "CURVES_HELIX"

    def __init__(self, doc, picks=(), obj=None):
        super().__init__(doc)
        self.obj = obj
        box, lay = self.group("Defined By", "SWHelixDefinedBy")
        self.sketch = self.pick_box("SWHelixSketch", ("sketch",))
        lay.addWidget(self.sketch)
        self.by = QtWidgets.QComboBox()
        self.by.setObjectName("SWHelixDefinedByCombo")
        self.by.addItems(DEFINED_BY)
        lay.addWidget(self.by)
        box, lay = self.group("Parameters", "SWHelixParameters")
        pl = QtWidgets.QHBoxLayout()
        self.constant = QtWidgets.QRadioButton("Constant pitch")
        self.constant.setObjectName("SWHelixConstant")
        self.variable = QtWidgets.QRadioButton("Variable pitch")
        self.variable.setObjectName("SWHelixVariable")
        self.constant.setChecked(True)
        self._pitch_group = QtWidgets.QButtonGroup(box)
        self._pitch_group.addButton(self.constant)
        self._pitch_group.addButton(self.variable)
        pl.addWidget(self.constant)
        pl.addWidget(self.variable)
        lay.addLayout(pl)
        self.table = helixcurve.RegionTable("SWHelixRegions")
        self.table_label = QtWidgets.QLabel("Region parameters:")
        lay.addWidget(self.table_label)
        lay.addWidget(self.table)
        self.height = _spin(20.0, 0.001, 1e6, " mm", name="SWHelixHeight")
        self.height_label = _row(lay, "Height", self.height)
        self.pitch = _spin(5.0, 0.001, 1e6, " mm", name="SWHelixPitch")
        self.pitch_label = _row(lay, "Pitch", self.pitch)
        from . import evaluate
        for w in (self.height, self.pitch):
            evaluate.unit_spin(w)           # Height and Pitch in the part's units (SolidWorks); kept in mm
        self.revs = _spin(4.0, 0.01, 1e5, "", 3, name="SWHelixRevolutions")
        self.revs_label = _row(lay, "Revolutions", self.revs)
        self.reverse = QtWidgets.QCheckBox("Reverse direction")
        self.reverse.setObjectName("SWHelixReverse")
        lay.addWidget(self.reverse)
        self.start_angle = _spin(0.0, -360, 360, "°", 2, name="SWHelixStartAngle")
        _row(lay, "Start angle", self.start_angle)
        rl = QtWidgets.QHBoxLayout()
        self.cw = QtWidgets.QRadioButton("Clockwise")
        self.cw.setObjectName("SWHelixClockwise")
        self.ccw = QtWidgets.QRadioButton("Counterclockwise")
        self.ccw.setObjectName("SWHelixCounterclockwise")
        self.ccw.setChecked(True)
        self._turn_group = QtWidgets.QButtonGroup(box)
        self._turn_group.addButton(self.cw)
        self._turn_group.addButton(self.ccw)
        rl.addWidget(self.cw)
        rl.addWidget(self.ccw)
        lay.addLayout(rl)
        tbox, tlay = self.group("Taper Helix", "SWHelixTaper")
        self.taper_box, self.tapers = tbox, True
        self.both = False           # an older version's helix with a variable pitch and a taper keeps the two
        self.taper = QtWidgets.QCheckBox("Taper Helix")
        self.taper.setObjectName("SWHelixTaperOn")
        tlay.addWidget(self.taper)
        self.taper_angle = _spin(5.0, 0.0, 89.0, "°", 2, name="SWHelixTaperAngle")
        self.taper_label = _row(tlay, "Taper angle", self.taper_angle)
        self.outward = QtWidgets.QCheckBox("Taper outward")
        self.outward.setObjectName("SWHelixTaperOutward")
        tlay.addWidget(self.outward)
        if obj is not None:
            self._load(obj)
        for w in (self.height, self.pitch, self.revs, self.start_angle, self.taper_angle):
            w.valueChanged.connect(self.changed)
        for w in (self.reverse, self.cw, self.variable, self.taper, self.outward):
            w.toggled.connect(self.changed)
        self.by.currentIndexChanged.connect(self.changed)
        self.table.edited.connect(self.changed)
        self.start(picks)

    def _load(self, obj):
        self.made = [obj]
        Helix.ensure(obj)
        begin(obj, [obj.Sketch])
        self.both = obj.VariablePitch and obj.TaperHelix
        if obj.Sketch is not None:
            self.sketch.items = [(obj.Sketch, "")]
            self.sketch.show_items()
        self.by.setCurrentText(obj.DefinedBy)
        if obj.VariablePitch and obj.DefinedBy == "Height and Revolution":
            self.by.setCurrentText("Pitch and Revolution")      # an older version's: its table held the same values
        from . import evaluate
        self.height.setValue(evaluate.in_doc(obj.Height.Value))
        self.pitch.setValue(evaluate.in_doc(obj.Pitch.Value))
        self.revs.setValue(obj.Revolutions)
        self.reverse.setChecked(obj.Reverse)
        self.start_angle.setValue(obj.StartAngle.Value)
        (self.cw if obj.Clockwise else self.ccw).setChecked(True)
        self.variable.setChecked(obj.VariablePitch)
        self.taper.setChecked(obj.TaperHelix)
        self.taper_angle.setValue(obj.TaperAngle.Value)
        self.outward.setChecked(obj.TaperOutward)
        try:
            circle = 2.0 * _circle_of(obj.Sketch)[1]
            try:
                rows = helixcurve.table_of(obj, circle)
            except helixcurve.TableError:       # shown as it was typed; OK says what is wrong with it
                rows = helixcurve.typed_table(obj, circle)
            if rows:
                own = list(obj.RegionOwnDiameter)
                if len(own) != len(rows):
                    own = [abs(row[3] - circle) > 1e-7 for row in rows]
                self.table.give(rows, [bool(x) for x in own])
        except Exception as _fw_err:
            _fw_log("refgeom2.py:regions", _fw_err)

    def _sketch(self):
        item = self.sketch.first()
        if item is None:
            return None
        obj, sub = item
        return obj if obj.isDerivedFrom("Sketcher::SketchObject") else None

    def _variable(self):
        """Variable pitch goes with Pitch and Revolution and with Height and Pitch (SolidWorks)."""
        return self.variable.isChecked() and self.by.currentText() in ("Pitch and Revolution", "Height and Pitch")

    def layout_rows(self):
        by = self.by.currentText()
        spiral = by == "Spiral"
        variable = self._variable()
        self.table.setVisible(variable)
        self.table_label.setVisible(variable)
        # SolidWorks shows the two values the Defined By takes
        show = {"Pitch and Revolution": ("pitch", "revs"), "Height and Revolution": ("height", "revs"),
                "Height and Pitch": ("height", "pitch"), "Spiral": ("pitch", "revs")}[by]
        for key, w, l in (("height", self.height, self.height_label), ("pitch", self.pitch, self.pitch_label),
                          ("revs", self.revs, self.revs_label)):
            on = key in show and not variable           # the table holds them, row by row
            w.setVisible(on)
            l.setVisible(on)
        for w in (self.constant, self.variable):
            w.setVisible(by in ("Pitch and Revolution", "Height and Pitch"))
        # a taper goes with a constant pitch; with a variable one the table's diameters give the shape
        self.tapers = not spiral and (not variable or self.both)
        if self.taper_box.parentWidget() is not None:
            from . import asmpm
            asmpm.group_visible(self.taper_box, self.tapers)
        for w in (self.taper_angle, self.taper_label, self.outward):
            w.setVisible(self.taper.isChecked())
        if variable and self._sketch() is not None:
            from . import evaluate
            circle = 2.0 * _circle_of(self._sketch())[1]
            if not self.table.rows:
                # a new table starts from the page's values and the circle's size
                pitch, height = evaluate.mm_of(self.pitch), evaluate.mm_of(self.height)
                revs = height / pitch if by == "Height and Pitch" else self.revs.value()
                self.table.give([[pitch, 0.0, 0.0, circle], [pitch, revs, height, circle]], [False, False])
            self.table.show_rows(by == "Height and Pitch", circle)

    def build(self):
        sk = self._sketch()
        if sk is None:
            raise RuntimeError("Select a sketch with one circle.")
        if self.obj is None or sk is not self.obj.Sketch:
            _circle_of(sk, only=True)
        variable = self._variable()
        if variable and self.table.error:
            raise RuntimeError(self.table.error)
        if self.obj is None:
            self.obj = make_helix(sk)
            self.made = [self.obj]
        o = self.obj
        o.Sketch = sk
        o.DefinedBy = self.by.currentText()
        from . import evaluate
        o.Height, o.Pitch, o.Revolutions = evaluate.mm_of(self.height), evaluate.mm_of(self.pitch), self.revs.value()
        o.Reverse = self.reverse.isChecked()
        o.StartAngle = self.start_angle.value()
        o.Clockwise = self.cw.isChecked()
        o.VariablePitch = variable
        if variable:
            rows = self.table.rows
            o.RegionPitch, o.RegionRevolutions = [r[0] for r in rows], [r[1] for r in rows]
            o.RegionHeight, o.RegionDiameter = [r[2] for r in rows], [r[3] for r in rows]
            o.RegionOwnDiameter = [int(own) for own in self.table.own]
        o.TaperHelix = self.taper.isChecked() and (self.tapers or not variable)
        o.TaperAngle = self.taper_angle.value()
        o.TaperOutward = self.outward.isChecked()
        if helixcurve.narrowest(Helix.stretches(o)) <= 1e-7:
            raise RuntimeError("The curve reaches its axis before its end. Use a smaller %s, or fewer revolutions."
                               % ("pitch" if o.DefinedBy == "Spiral" else "taper angle"))
        self.doc.recompute()
        if "Invalid" in o.State:
            raise RuntimeError("The helix cannot be made with these values.")

    def finish(self):
        absorb(self.obj, [self._sketch()])


# =========================================================================== Projected Curve
PROJECT_TYPES = ["Sketch on faces", "Sketch on sketch"]


def _sketch_dir(sk):
    return ownframe.placement(sk).Rotation.multVec(V(0, 0, 1))


PROJECTION_DIRECTION_OPTION = "FwProjectedCurveDirection"
NO_DIRECTION = "Pick a straight line or edge, a plane or a flat face for the projection direction."


def projection_direction_on():
    """Projected Curve > Sketch on faces > Projection direction (SolidWorks 2019 and later: a line, edge,
    plane or planar face sets the direction instead of the sketch normal). FreeWorks parameter
    FwProjectedCurveDirection."""
    try:
        from . import paths
        return paths.params().GetBool(PROJECTION_DIRECTION_OPTION, True)
    except Exception:
        return True


def direction_of(obj, sub):
    """The unit direction a pick gives: along a straight edge or axis, or normal to a plane or flat face."""
    try:
        s = ownframe.shape(obj)
        s = s.getElement(sub) if sub else s
    except Exception:
        s = None
    if s is None or s.isNull():
        return None
    try:
        if s.ShapeType == "Edge" and type(s.Curve).__name__ in ("Line", "LineSegment"):
            d = s.Vertexes[-1].Point - s.Vertexes[0].Point if len(s.Vertexes) > 1 else s.Curve.Direction
        elif s.ShapeType == "Face" and type(s.Surface).__name__ == "Plane":
            u0, u1, v0, v1 = s.ParameterRange
            d = s.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        else:
            return None
    except Exception:
        return None
    if d.Length < 1e-12:
        return None
    return d.normalize()


def project_on_faces(sketch, faces, reverse=False, both=False, direction=None, old=False):
    """The sketch's curves projected onto the faces along the sketch's normal, or along direction
    (Projection direction) when one is given. old: what is ahead was told by the sketch's plane, which is not right
    for a slanted direction."""
    d = V(direction) if direction is not None else _sketch_dir(sketch)
    if direction is not None and d.Length > 1e-12:
        d.normalize()
    if reverse:
        d = d * -1
    source = ownframe.shape(sketch)
    out = []
    for face in faces:
        reach = d * (source.BoundBox.united(face.BoundBox).DiagonalLength * 2 + 1)
        for edge in source.Edges:
            try:
                found = face.makeParallelProjection(edge, d).Edges
            except Exception:
                continue
            for e in found:
                if both or (_past(e, ownframe.placement(sketch).Base, d) if old else False):
                    out.append(e)
                elif not old:
                    parts = _parted(edge, e, face)
                    ahead = [part for part in parts if _ahead(edge, part, reach)]
                    out += [e] if len(ahead) == len(parts) else ahead
    return out


def _parted(edge, landed, face):
    """landed in its pieces before and after the points where the face runs through edge itself: one lies ahead, the
    next behind."""
    if face.distToShape(edge)[0] > 1e-6:
        return [landed]
    first, last = landed.FirstParameter, landed.LastParameter
    slack = (last - first) * 1e-6
    at = sorted(landed.Curve.parameter(v.Point) for v in face.section(edge).Vertexes)
    ends = [first] + [u for u in at if first + slack < u < last - slack] + [last]
    return [landed.Curve.toShape(u, v) for u, v in zip(ends, ends[1:]) if v - u > slack]


def _past(landed, at, d):
    return (landed.valueAt((landed.FirstParameter + landed.LastParameter) / 2) - at).dot(d) >= -1e-6


def _ahead(edge, landed, reach):
    """Whether what edge gave on a face lies along reach from it, not behind it."""
    import Part
    at = landed.valueAt((landed.FirstParameter + landed.LastParameter) / 2)
    ahead, behind = (Part.makeLine(at, at + way).distToShape(edge)[0] for way in (reach * -1, reach))
    return ahead <= behind + 1e-6


def project_sketch_on_sketch(a, b):
    """Where the two sketches' curves, each drawn out along its own normal, cross: the 3D curve."""
    size = max(ownframe.shape(a).BoundBox.DiagonalLength, ownframe.shape(b).BoundBox.DiagonalLength, 1.0) * 4
    sheets = []
    for sk in (a, b):
        d = _sketch_dir(sk)
        faces = []
        for e in ownframe.shape(sk).Edges:
            moved = e.copy()
            moved.translate(d * -size)
            faces.append(moved.extrude(d * (2 * size)))
        import Part
        sheets.append(Part.makeCompound(faces))
    return sheets[0].section(sheets[1]).Edges


NOT_ON_FACES = "The sketch does not fall on the faces. Try Reverse projection or Bi-directional."
NO_CROSSING = "The two sketches do not cross."


class ProjectedCurve:
    FRAME_FROM = ("Sketch",)

    def __init__(self, obj):
        obj.Proxy = self
        add = obj.addProperty
        add("App::PropertyBool", "SWCurve", "Base", "A FreeCAD curve")
        obj.setEditorMode("SWCurve", 2)
        obj.SWCurve = True
        add("App::PropertyEnumeration", "ProjectionType", "Projected Curve", "Sketch on faces or Sketch on sketch")
        obj.ProjectionType = PROJECT_TYPES
        add("App::PropertyLinkGlobal", "Sketch", "Projected Curve", "Sketch to project")
        add("App::PropertyLinkGlobal", "Sketch2", "Projected Curve", "The second sketch (Sketch on sketch)")
        add("App::PropertyLinkSubListGlobal", "Faces", "Projected Curve", "Projection faces")
        add("App::PropertyBool", "Reverse", "Projected Curve", "Reverse projection")
        add("App::PropertyBool", "BiDirectional", "Projected Curve", "Bi-directional")
        self.ensure(obj)

    @staticmethod
    def ensure(obj):
        if "Direction" not in obj.PropertiesList:
            obj.addProperty("App::PropertyLinkSubListGlobal", "Direction", "Projected Curve",
                            "Projection direction: a line, edge, plane or planar face (empty: the sketch normal)")
        if "FwDirected" not in obj.PropertiesList:      # FreeCAD empties Direction when what it names is deleted
            obj.addProperty("App::PropertyBool", "FwDirected", "Projected Curve", "A direction was picked", 4)

    def onDocumentRestored(self, obj):
        self.ensure(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None

    def mustExecute(self, obj):
        return ownframe.left_behind(obj)

    @ownframe.worked
    def execute(self, obj):
        import Part
        from .curves import _element
        edges, missed = [], None
        if obj.ProjectionType == "Sketch on sketch":
            if obj.Sketch is not None and obj.Sketch2 is not None:
                edges, missed = project_sketch_on_sketch(obj.Sketch, obj.Sketch2), NO_CROSSING
        elif obj.Sketch is not None:
            faces = [_element(ownframe.shape(src), s, (obj, "Faces", src)) for src, subs in obj.Faces for s in subs if s]
            missed = NOT_ON_FACES if faces else None
            direction = None
            for src, subs in (getattr(obj, "Direction", None) or []):
                for s in (subs or [""]):
                    direction = direction or direction_of(src, s)
            directed = obj.Direction or getattr(obj, "FwDirected", False)
            if direction is None and (directed and not older(obj) or sketch3d_of(obj.Sketch)):
                raise RuntimeError(NO_DIRECTION)
            edges = project_on_faces(obj.Sketch, faces, obj.Reverse, obj.BiDirectional, direction, older(obj))
        ownframe.put(obj, Part.Compound(edges) if edges else None)
        if missed and not edges:
            raise RuntimeError(missed)

    @staticmethod
    def sketches(obj):
        return [obj.Sketch, obj.Sketch2] if obj.ProjectionType == "Sketch on sketch" else [obj.Sketch]


def make_projected_curve(doc, kind, sketch, faces=(), sketch2=None, reverse=False, both=False):
    obj = doc.addObject("Part::FeaturePython", "ProjectedCurve")
    ProjectedCurve(obj)
    if App.GuiUp:
        from .curves import _CurveView
        _CurveView(obj.ViewObject)
    from . import naming
    obj.Label = naming.next_label(doc, "Curve")             # SolidWorks: Curve1, Curve2
    begin(obj)
    obj.ProjectionType = kind
    obj.Sketch, obj.Sketch2 = sketch, sketch2
    obj.Faces = [(o, [s]) for o, s in faces]
    obj.Reverse, obj.BiDirectional = reverse, both
    doc.recompute()
    return obj


class ProjectedCurvePM(PM):
    TITLE = "Projected Curve"
    ICON = "CURVES_PROJECTED"

    def __init__(self, doc, picks=(), obj=None):
        super().__init__(doc)
        self.obj = obj
        if obj is not None:
            self.made = [obj]
            begin(obj, ProjectedCurve.sketches(obj))
        box, lay = self.group("Selections", "SWProjectedSelections")
        tl = QtWidgets.QVBoxLayout()
        self.types = {}
        tg = QtWidgets.QButtonGroup(box)
        for t in PROJECT_TYPES:
            r = QtWidgets.QRadioButton(t)
            r.setObjectName("SWProjected" + t.title().replace(" ", ""))
            tg.addButton(r)
            tl.addWidget(r)
            self.types[t] = r
            r.toggled.connect(self.changed)
        lay.addLayout(tl)
        self.sketch = self.pick_box("SWProjectedSketch", ("sketch", "sketch3d"))
        self.sketch.fits = lambda o, sub: self.kind() == "Sketch on faces" or not sketch3d_of(o)
        self.sketch_label = QtWidgets.QLabel("Sketch to Project")
        lay.addWidget(self.sketch_label)
        lay.addWidget(self.sketch)
        self.faces_label = QtWidgets.QLabel("Projection Faces")
        lay.addWidget(self.faces_label)
        self.faces = self.pick_box("SWProjectedFaces", ("plane", "face"), many=True, height=56)
        self.faces.fits = lambda o, sub: bool(sub)          # a face of the model, not a reference plane
        lay.addWidget(self.faces)
        self.sketch2_label = QtWidgets.QLabel("Sketches to project")
        lay.addWidget(self.sketch2_label)
        self.sketch2 = self.pick_box("SWProjectedSketch2", ("sketch",))
        lay.addWidget(self.sketch2)
        self.reverse = QtWidgets.QCheckBox("Reverse projection")
        self.reverse.setObjectName("SWProjectedReverse")
        lay.addWidget(self.reverse)
        self.both = QtWidgets.QCheckBox("Bi-directional")
        self.both.setObjectName("SWProjectedBiDirectional")
        lay.addWidget(self.both)
        self.direction_label = QtWidgets.QLabel("Projection direction")
        lay.addWidget(self.direction_label)
        self.direction = self.pick_box("SWProjectedDirection", ("line", "plane"))
        self.direction.setToolTip("A line, edge, plane or planar face: the sketch is projected along it "
                                  "(empty: normal to the sketch)")
        lay.addWidget(self.direction)
        self.reverse.toggled.connect(self.changed)
        self.both.toggled.connect(self.changed)
        sketches = {o.Name for o, _sub in picks if _is_sketch(o)}     # a sketch clicked in the view gives its edge
        if obj is not None:
            # Edit Feature: the page as the curve was made
            self.types[obj.ProjectionType].setChecked(True)
            if obj.Sketch is not None:
                self.sketch.items = [(obj.Sketch, "")]
                self.sketch.show_items()
            if obj.Sketch2 is not None:
                self.sketch.items = self.sketch.items[:1] + [(obj.Sketch2, "")]    # one box holds both (SolidWorks)
                self.sketch.show_items()
            self.faces.items = [(o, s) for o, subs in obj.Faces for s in subs]
            self.faces.show_items()
            self.direction.items = [(o, s) for o, subs in (getattr(obj, "Direction", None) or [])
                                    for s in (subs or [""])][:1]
            self.direction.show_items()
            self.reverse.setChecked(bool(obj.Reverse))
            self.both.setChecked(bool(obj.BiDirectional))
        else:
            self.types["Sketch on sketch" if len(sketches) >= 2 else "Sketch on faces"].setChecked(True)
        self.start(picks)

    def kind(self):
        return next(t for t, r in self.types.items() if r.isChecked())

    def layout_rows(self):
        """SolidWorks: Sketch on faces has Sketch to Project and Projection Faces; Sketch on sketch has
        one box, Sketches to Project, that takes the two sketches."""
        on_faces = self.kind() == "Sketch on faces"
        for w in (self.faces_label, self.faces, self.reverse, self.both):
            w.setVisible(on_faces)
        show_dir = on_faces and (projection_direction_on() or bool(self.direction.items))
        self.direction_label.setVisible(show_dir)
        self.direction.setVisible(show_dir)
        self.sketch2_label.setVisible(False)
        self.sketch2.setVisible(False)
        if self.sketch2.items:          # an older page's second box: its sketch goes in the one box
            self.sketch.items = self.sketch.items[:1] + self.sketch2.items[:1]
            self.sketch2.items = []
        self.sketch.many = not on_faces
        if not on_faces:
            self.sketch.items = [item for item in self.sketch.items if not sketch3d_of(item[0])]
        if on_faces and len(self.sketch.items) > 1:
            self.sketch.items = self.sketch.items[:1]
        elif len(self.sketch.items) > 2:
            self.sketch.items = self.sketch.items[-2:]
        self.sketch.show_items()
        self.sketch.setFixedHeight(26 if on_faces else 44)
        self.sketch_label.setText("Sketch to Project" if on_faces else "Sketches to Project")

    def _second(self):
        return self.sketch.items[1] if len(self.sketch.items) > 1 else None

    def build(self):
        kind = self.kind()
        sk = self.sketch.first()
        if sk is None:
            raise RuntimeError("Select a sketch to project.")
        if kind == "Sketch on faces" and sketch3d_of(sk[0]) and self.direction.first() is None:
            raise RuntimeError("Select a line, an edge, a plane or a flat face for the projection direction: "
                               "a 3D sketch has none of its own.")
        if kind == "Sketch on faces" and not self.faces.items:
            raise RuntimeError("Select the faces to project the sketch onto.")
        if kind == "Sketch on sketch" and self._second() is None:
            raise RuntimeError("Select the second sketch.")
        if self.obj is None:
            self.obj = make_projected_curve(self.doc, kind, sk[0])
            self.made = [self.obj]
        o = self.obj
        o.ProjectionType = kind
        o.Sketch = sk[0]
        o.Sketch2 = self._second()[0] if kind == "Sketch on sketch" and self._second() else None
        o.Faces = [(ob, [s]) for ob, s in self.faces.items if s]
        o.Reverse, o.BiDirectional = self.reverse.isChecked(), self.both.isChecked()
        ProjectedCurve.ensure(o)
        dir_pick = self.direction.first() if kind == "Sketch on faces" and not self.direction.isHidden() else None
        if dir_pick is not None and direction_of(*dir_pick) is None:
            raise RuntimeError(NO_DIRECTION)
        o.Direction = [(dir_pick[0], [dir_pick[1]])] if dir_pick is not None else []
        o.FwDirected = dir_pick is not None
        self.doc.recompute()
        if "Invalid" in o.State:
            raise RuntimeError(o.getStatusString())
        if o.Shape.isNull() or not o.Shape.Edges:
            raise RuntimeError(NOT_ON_FACES if kind == "Sketch on faces" else NO_CROSSING)

    def finish(self):
        absorb(self.obj, ProjectedCurve.sketches(self.obj))


# =========================================================================== Bounding Box
class BoundingBoxPM(PM):
    TITLE = "Bounding Box"
    ICON = "REFGEO_BOUNDING_BOX"

    def __init__(self, doc, obj=None, picks=()):
        super().__init__(doc)
        from . import curves
        self.obj = obj
        if self.obj is None:
            self.obj = curves.new_bounding_box(doc)
        self.made = [self.obj]
        curves.ensure_box_props(self.obj)
        # SolidWorks' order: Type of Bounding Box, Reference Face/Plane, Options
        tbox, tlay = self.group("Type of Bounding Box", "SWBoxType")
        self.rect = QtWidgets.QRadioButton("Rectangular")
        self.rect.setObjectName("SWBoxRectangular")
        self.cyl = QtWidgets.QRadioButton("Cylindrical")
        self.cyl.setObjectName("SWBoxCylindrical")
        self.cyl.setToolTip("The smallest cylinder round the part (Custom Plane: standing on the plane)")
        tlay.addWidget(self.rect)
        tlay.addWidget(self.cyl)
        box, lay = self.group("Reference Face/Plane", "SWBoxReference")
        self.best = QtWidgets.QRadioButton("Best Fit")
        self.best.setObjectName("SWBoxBestFit")
        self.custom = QtWidgets.QRadioButton("Custom Plane")
        self.custom.setObjectName("SWBoxCustomPlane")
        lay.addWidget(self.best)
        lay.addWidget(self.custom)
        self.plane = self.pick_box("SWBoxPlane", ("plane",))
        lay.addWidget(self.plane)
        # SolidWorks 2026: the box's directions from a coordinate system's axes, and Fix directions
        self.by_csys = QtWidgets.QRadioButton("Coordinate System")
        self.by_csys.setObjectName("SWBoxCoordinateSystem")
        lay.addWidget(self.by_csys)
        self.csys = self.pick_box("SWBoxCoordinateSystemPick", ("csys",))
        lay.addWidget(self.csys)
        self.fix = QtWidgets.QCheckBox("Fix directions")
        self.fix.setObjectName("SWBoxFixDirections")
        self.fix.setToolTip("Length, Width and Thickness stay on the X, Y and Z axes when the sizes change")
        lay.addWidget(self.fix)
        obox, olay = self.group("Options", "SWBoxOptions")
        self.hidden = QtWidgets.QCheckBox("Include hidden bodies")
        self.hidden.setObjectName("SWBoxIncludeHidden")
        self.surfaces = QtWidgets.QCheckBox("Include surfaces")
        self.surfaces.setObjectName("SWBoxIncludeSurfaces")
        self.preview = QtWidgets.QCheckBox("Show Preview")
        self.preview.setObjectName("SWBoxShowPreview")
        for w in (self.hidden, self.surfaces, self.preview):
            olay.addWidget(w)
        o = self.obj
        {"Custom Plane": self.custom, "Coordinate System": self.by_csys}.get(o.Reference, self.best).setChecked(True)
        if getattr(o, "CoordSystem", None) is not None:
            self.csys.items = [(o.CoordSystem, "")]
            self.csys.show_items()
        self.fix.setChecked(bool(getattr(o, "FixDirections", False)))
        (self.cyl if getattr(o, "BoxType", "Rectangular") == "Cylindrical" else self.rect).setChecked(True)
        if o.Plane:
            self.plane.items = [(o.Plane[0], o.Plane[1][0] if o.Plane[1] else "")]
            self.plane.show_items()
        self.hidden.setChecked(o.IncludeHidden)
        self.surfaces.setChecked(o.IncludeSurfaces)
        self.preview.setChecked(True)
        for w in (self.best, self.custom, self.by_csys, self.fix, self.rect, self.cyl, self.hidden, self.surfaces, self.preview):
            w.toggled.connect(self.changed)
        self.start(picks)

    def layout_rows(self):
        self.plane.setVisible(self.custom.isChecked())
        self.csys.setVisible(self.by_csys.isChecked())

    def build(self):
        o = self.obj
        o.Reference = "Custom Plane" if self.custom.isChecked() else \
            "Coordinate System" if self.by_csys.isChecked() else "Best Fit"
        item = self.plane.first()
        o.Plane = (item[0], [item[1]] if item[1] else []) if item else None
        cs = self.csys.first()
        o.CoordSystem = cs[0] if cs else None
        o.FixDirections = self.fix.isChecked()
        if self.by_csys.isChecked() and cs is None:
            self.doc.recompute()
            raise RuntimeError("Select a coordinate system for the box's directions.")
        o.IncludeHidden = self.hidden.isChecked()
        o.IncludeSurfaces = self.surfaces.isChecked()
        o.BoxType = "Cylindrical" if self.cyl.isChecked() else "Rectangular"
        from . import curves
        curves.watch_bodies(o)
        self.doc.recompute()
        if App.GuiUp:
            try:
                o.ViewObject.Visibility = self.preview.isChecked()
            except Exception as _fw_err:
                _fw_log("refgeom2.py:1547", _fw_err)
        if self.custom.isChecked() and item is None:
            raise RuntimeError("Select a plane or flat face for the box to sit on.")
        if o.Shape.isNull():
            raise RuntimeError("There is no body to box.")

    def finish(self):
        if App.GuiUp:
            try:
                self.obj.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("refgeom2.py:1558", _fw_err)
        try:
            add_box_properties(self.doc)
        except Exception as _fw_err:
            _fw_log("refgeom2.py:box_props", _fw_err)

    def done_text(self):
        o = self.obj
        if getattr(o, "BoxType", "Rectangular") == "Cylindrical":
            return "Ø%.2f x %.2f mm" % (o.CylinderDiameter.Value, o.CylinderLength.Value)
        return "%.2f x %.2f x %.2f mm" % (o.BoxLength.Value, o.BoxWidth.Value, o.BoxHeight.Value)


def add_box_properties(doc):
    """SolidWorks: the Bounding Box adds Total Bounding Box Length, Width, Thickness and Volume to
    each configuration's own properties (File > Properties > Configuration Specific), linked to the
    box so they follow it. Rows already there are left as they are."""
    from . import customprops, fileprops
    for config in fileprops.configurations(doc):
        rows = list(fileprops.read_config(doc, config))
        have = {n.lower() for n, _k, _v in rows}
        new = [(name, "Text", '$PRP:"%s"' % name) for name in customprops.BOX_LINKS if name.lower() not in have]
        if new:
            fileprops.write_config(doc, config, rows + new)


# =========================================================================== commands
def _picks(doc, body=None, datum=False):
    try:
        if not datum:       # a curve takes all that was picked before its page opened, a datum up to three
            from . import asmincontext
            return [refplane.resolve_placed(entry.Object, sub) for entry in asmincontext.own_selection(doc)
                    for sub in entry.SubElementNames or ("",)]
        return refplane._picks_before(doc, body)
    except Exception:
        return []


def _show(make, datum=False):
    if App.ActiveDocument is None or Gui.Control.activeDialog():
        return None
    from . import asmincontext
    doc = asmincontext.begin(App.ActiveDocument)
    picks = _picks(doc, holder(doc) if datum else None, datum)
    return _open(make(doc, picks))


def _open(panel):
    Gui.Control.showDialog(panel)
    if hasattr(panel, "shown"):
        panel.shown()
    return panel


def coordinate_system():
    return _show(lambda d, p: CoordinateSystemPM(d, p), datum=True)


def point():
    return _show(lambda d, p: PointPM(d, p), datum=True)


HELIX_COMMAND = "SWStyle_HelixSpiral"
HELIX_MESSAGE = ("Select:\n"
                 "1) A plane or a planar face to sketch a circle on.\n"
                 "2) An existing sketch with one circle.")


def helix():
    """With nothing picked, or a plane or flat face, SolidWorks starts with the circle's sketch and goes on when it
    is closed."""
    doc = App.ActiveDocument
    if doc is None or Gui.Control.activeDialog():
        return None
    from . import sketchstart
    picks = _picks(doc)
    if not picks and sketchstart._body() is not None:
        Gui.Control.showDialog(sketchstart.PlanePicker(sketchstart._body(), title=HelixPM.TITLE, icon=HelixPM.ICON,
                                                       message=HELIX_MESSAGE, feature=HELIX_COMMAND))
        return None
    if len(picks) == 1 and element_kind(*picks[0]) == "plane":
        Gui.Selection.clearSelection()
        sketchstart._sketch_on(picks[0][0], picks[0][1], feature=HELIX_COMMAND)
        return None
    return _show(lambda d, p: HelixPM(d, p))


def projected_curve():
    return _show(lambda d, p: ProjectedCurvePM(d, p))


def bounding_box():
    from . import curves
    doc = App.ActiveDocument
    if doc is None or Gui.Control.activeDialog():
        return None
    old = curves.existing_bounding_box(doc)
    panel = BoundingBoxPM(doc, old, _picks(doc))
    Gui.Control.showDialog(panel)
    return panel


def edit(obj):
    """Edit Feature on a helix: its PropertyManager again."""
    if type(getattr(obj, "Proxy", None)).__name__ == "Helix" and not Gui.Control.activeDialog():
        return _open(HelixPM(obj.Document, (), obj))
    return None


COMMANDS = {
    "SWStyle_RefCoordinateSystem": ("Coordinate System", "Adds a reference coordinate system.",
                                    "PartDesign_CoordinateSystem", coordinate_system),
    "SWStyle_RefPoint": ("Point", "Adds a reference point.", "PartDesign_Point", point),
    HELIX_COMMAND: ("Helix/Spiral", "Makes a helix or spiral on a sketch circle.", "Part_Helix_Parametric", helix),
    "SWStyle_ProjectedCurve": ("Projected Curve", "Projects a sketch onto faces, or two sketches into one 3D curve.",
                               "Part_ProjectionOnSurface", projected_curve),
}


class _Cmd:
    def __init__(self, name):
        self.name = name

    def GetResources(self):
        menu, tip, pixmap, _fn = COMMANDS[self.name]
        return {"MenuText": menu, "ToolTip": tip, "Pixmap": pixmap}

    def Activated(self):
        QtCore.QTimer.singleShot(0, COMMANDS[self.name][3])

    def IsActive(self):
        return App.ActiveDocument is not None and not Gui.Control.activeDialog()


def install():
    try:
        for name in COMMANDS:
            if Gui.Command.get(name) is None:
                Gui.addCommand(name, _Cmd(name))
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: reference geometry commands not added: %s\n" % error)
        return
    try:
        # Edit Feature on a helix opens its PropertyManager again
        from . import curves
        curves.EDITORS["Helix"] = edit
        curves.EDITORS["BoundingBox"] = lambda o: (None if Gui.Control.activeDialog() else
                                                   Gui.Control.showDialog(BoundingBoxPM(o.Document, o)))
        from . import curvepms
        curvepms.install()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: helix editing: %s\n" % error)
