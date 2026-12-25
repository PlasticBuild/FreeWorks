# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Show Feature Dimensions (Annotations folder, or Document Properties > Detailing >
Display filter > Feature dimensions): every feature's dimensions shown in the 3D view at once.

Shown here: the dimensions each feature has when it is selected (featuredimshow), with their lines and
arrows. They follow every rebuild while the setting is on. A double-click on one opens Modify.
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

import math

import FreeCAD as App
import FreeCADGui as Gui

NODE = "FWFeatureDims"
ROW = "Feature dimensions"
DATUMS = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle")
BLUE = (0.0, 0.25, 0.85)


def on(doc):
    try:
        from . import treevirtual
        return treevirtual.value(doc, ROW)
    except Exception:
        return False


def _geo_point(sk, geo, pos):
    try:
        if pos in (1, 2, 3):
            return sk.getPoint(geo, pos)
        g = sk.Geometry[geo]
        if g.TypeId == "Part::GeomPoint":
            return App.Vector(g.X, g.Y, 0)
        if hasattr(g, "StartPoint") and hasattr(g, "EndPoint") and not hasattr(g, "Radius"):
            return (g.StartPoint + g.EndPoint) * 0.5
        if hasattr(g, "Center") and hasattr(g, "Radius"):
            a = getattr(g, "FirstParameter", 0.0)
            b = getattr(g, "LastParameter", 2 * math.pi)
            m = (a + b) / 2 if b - a < 2 * math.pi - 1e-6 else math.pi / 4
            return g.Center + App.Vector(math.cos(m), math.sin(m), 0) * g.Radius
    except Exception as _fw_err:
        _fw_log("featuredims.py:54", _fw_err)
    return None


def _short(text):
    """SolidWorks shows a dimension without its length unit and trailing zeros: 10.00 mm -> 10."""
    t = text.strip()
    if t.endswith(" mm"):
        t = t[:-3]
        if "." in t:
            t = t.rstrip("0").rstrip(".")
    return t


def _off(sk, p, gap=4.0):
    """A little out from the sketch's middle, off the edge it measures (as a dimension line stands off)."""
    try:
        bb = sk.Shape.BoundBox
        c = sk.getGlobalPlacement().inverse().multVec(bb.Center)
        d = App.Vector(p.x - c.x, p.y - c.y, 0)
        if d.Length > 1e-6:
            d.normalize()
            return p + d * gap
    except Exception as _fw_err:
        _fw_log("featuredims.py:78", _fw_err)
    return p


def _styled_value(doc, value, kind, fallback, prefix=""):
    """Document Properties > Dimensions style (docstyle.dim_text), else FreeCAD's text shortened."""
    try:
        from . import docstyle
        return docstyle.dim_text(doc, value, kind, prefix)
    except Exception:
        return prefix + _short(fallback)


def _styled(doc, sk, i, c):
    prefix = "R" if c.Type == "Radius" else ("⌀" if c.Type == "Diameter" else "")
    value = math.degrees(c.Value) if c.Type == "Angle" else c.Value
    try:
        fallback = sk.getDatum(i).UserString
    except Exception:
        fallback = "%g" % c.Value
    return _styled_value(doc, value, c.Type, fallback, prefix)


def _named(obj, path, text):
    """System Options > General > Show dimension names: the name above the value (two lines)."""
    try:
        from .featuredimshow import names_on
        if names_on():
            from . import equations
            name = equations.sw_name(obj, path)
            if name:
                return name + "\n" + text
    except Exception as _fw_err:
        _fw_log("featuredims.py:111", _fw_err)
    return text


def labels(doc):
    """[(text, global point)] for the part's feature dimensions."""
    return [(t, p) for t, p, _r in labels_in_planes(doc)]


def flat_to_screen():
    """System Options > Display > Display dimensions flat to screen (SolidWorks: off, the text lies
    in the dimension's plane)."""
    try:
        from . import optionspages
        return bool(optionspages.stored("Fixed", "Display dimensions flat to screen", False))
    except Exception:
        return True


def labels_in_planes(doc):
    """[(text, global point, rotation of the plane the dimension lies in)]."""
    out = []
    if doc is None:
        return out
    used = set()
    for o in doc.Objects:
        if o.isDerivedFrom("PartDesign::Feature"):
            prof = getattr(o, "Profile", None)
            if prof:
                used.add(prof[0].Name if isinstance(prof, (tuple, list)) else prof.Name)
    for sk in doc.Objects:
        if not sk.isDerivedFrom("Sketcher::SketchObject") or sk.Name not in used:
            continue
        pl = sk.getGlobalPlacement()
        for i, c in enumerate(sk.Constraints):
            if c.Type not in DATUMS or not getattr(c, "Driving", True) or c.InVirtualSpace:
                continue
            if c.First < 0 and not (c.Type in ("DistanceX", "DistanceY") and c.Second >= 0):
                continue                # (from the origin to a point shows too, whichever of them is named first)
            if c.Type in ("Distance", "DistanceX", "DistanceY") and c.Second >= 0 and c.Second != c.First:
                a, b = _geo_point(sk, c.First, c.FirstPos), _geo_point(sk, c.Second, c.SecondPos)
                p = (a + b) * 0.5 if a is not None and b is not None else a or b
            elif c.Type in ("Distance", "DistanceX", "DistanceY") and c.FirstPos and c.Second >= 0:
                p = _geo_point(sk, c.First, c.FirstPos)
            else:
                p = _geo_point(sk, c.First, 0)
            if p is None:
                continue
            p = _off(sk, p)
            text = _named(sk, "Constraints[%d]" % i, _styled(doc, sk, i, c))
            out.append((text, pl.multVec(p), pl.Rotation))
    for o in doc.Objects:
        if o.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket") or not getattr(o, "Profile", None):
            continue
        sk = o.Profile[0]
        try:
            shape = sk.Shape
            centre = shape.BoundBox.Center
            n = sk.getGlobalPlacement().Rotation.multVec(App.Vector(0, 0, 1))
            if o.TypeId == "PartDesign::Pocket" or getattr(o, "Reversed", False):
                n = n * -1
            depth = o.Length.Value
            # the depth lies in a plane through the extrusion direction (the sketch plane turned up)
            rot = sk.getGlobalPlacement().Rotation.multiply(App.Rotation(App.Vector(1, 0, 0), 90))
            out.append((_named(o, "Length", _styled_value(doc, o.Length.Value, "Distance", o.Length.UserString)),
                        centre + n * (depth / 2.0), rot))
        except Exception:
            continue
    return out


def _view(gdoc):
    """The model's window, also when a drawing sheet of the same file is in front. None: it is closed."""
    for view in (gdoc.ActiveView, *gdoc.mdiViewsOfType("Gui::View3DInventor")):
        if hasattr(view, "getSceneGraph"):
            return view
    return None


def _root(gdoc):
    try:
        return _view(gdoc).getSceneGraph()
    except Exception:
        return None


def _remove(gdoc):
    root = _root(gdoc)
    if root is None:
        return
    for i in reversed(range(root.getNumChildren())):
        if root.getChild(i).getName() == NODE:
            root.removeChild(i)


def _features(doc):
    """The features that stand in the model now: not suppressed, not rolled back, of a body that is shown."""
    out = []
    for body in doc.findObjects("PartDesign::Body"):
        if body.ViewObject is None or not body.ViewObject.Visibility:
            continue
        group = body.Group
        end = group.index(body.Tip) + 1 if body.Tip in group else len(group)
        out += [o for o in group[:end] if o.isDerivedFrom("PartDesign::Feature") and not getattr(o, "Suppressed", False)]
    return out


class _All:
    """The dimensions of all features of a document, each drawn as when that feature alone is selected: with its
    extension lines and arrows, the text one size on the screen. Drawn again after a turn or a zoom."""

    def __init__(self, doc):
        self.name = doc.Name
        self.dims = []
        self.node = self.view = self.timer = None
        self.sensors = []

    def draw(self):
        from pivy import coin
        from . import featuredimshow
        self.clear()
        doc = App.listDocuments().get(self.name)
        gdoc = Gui.getDocument(self.name) if doc is not None else None
        root = _root(gdoc)
        if root is None:
            return
        self.view = _view(gdoc)
        editing = gdoc.getInEdit()
        if editing is not None and editing.Object.isDerivedFrom("Sketcher::SketchObject"):
            return                  # an open sketch has its own dimensions, and is worked on alone
        self.node = coin.SoSeparator()
        self.node.setName(NODE)
        seen = set()
        for feature in _features(doc):
            one = featuredimshow._Shown()
            one.among, one.seen, one.window = self.node, seen, self.view
            try:
                self.dims += one.show(feature)
            except Exception as _fw_err:
                _fw_log("featuredims.py:draw", _fw_err)
        root.addChild(self.node)

    def follow(self):
        """Watches the camera."""
        from pivy import coin
        from PySide import QtCore
        from . import safetimer
        self.timer = QtCore.QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(safetimer.calm(self._turned))
        camera = self.view.getCameraNode()
        for field in (camera.orientation, camera.height if hasattr(camera, "height") else camera.position):
            sensor = coin.SoFieldSensor(lambda *_: self.timer.start(140), None)
            sensor.setPriority(0)
            sensor.attach(field)
            self.sensors.append(sensor)

    def _turned(self):
        if self.node is not None and _ALL.get(self.name) is self:
            self.draw()

    def clear(self):
        if self.node is not None:
            try:
                root = self.view.getSceneGraph()
                if root.findChild(self.node) >= 0:
                    root.removeChild(self.node)
            except Exception as _fw_err:        # its view is closed
                _fw_log("featuredims.py:clear", _fw_err)
        self.node, self.dims = None, []

    def close(self):
        for sensor in self.sensors:
            sensor.detach()
        self.sensors = []
        if self.timer is not None:
            self.timer.stop()
        self.clear()


_ALL = {}       # document's name: _All


def shown_dims(doc):
    """What stands in the view of doc, to be clicked."""
    return list(_ALL[doc.Name].dims) if doc.Name in _ALL else []


def refresh(doc=None):
    """Draw (or take away) the feature dimensions of the document as its setting says."""
    docs = [doc] if doc is not None else list(App.listDocuments().values())
    shown = 0
    for d in docs:
        if d.Name in _ALL:
            _ALL.pop(d.Name).close()
        try:
            gdoc = Gui.getDocument(d.Name)
        except Exception:
            continue
        _remove(gdoc)
        if not on(d) or _root(gdoc) is None:
            continue
        every = _ALL[d.Name] = _All(d)
        every.draw()
        every.follow()
        shown += len(every.dims)
    return shown


class _Watch:
    def slotDeletedDocument(self, doc):
        if doc.Name in _ALL:
            _ALL.pop(doc.Name).close()

    def slotRecomputedDocument(self, doc):
        if on(doc):
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda name=doc.Name: _later(name))

    def slotFinishRestoreDocument(self, doc):
        from PySide import QtCore
        QtCore.QTimer.singleShot(600, lambda name=doc.Name: _later(name))


class _Edit:
    """A sketch is opened or left."""

    def slotInEdit(self, vobj):
        from PySide import QtCore
        doc = getattr(getattr(vobj, "Object", None), "Document", None)     # (an assembly's view has no Object)
        name = getattr(doc, "Name", None)
        if name in _ALL:
            QtCore.QTimer.singleShot(0, lambda: _later(name))

    slotResetEdit = slotInEdit


def _later(name):
    try:
        if name in App.listDocuments():
            refresh(App.getDocument(name))
    except Exception as error:
        App.Console.PrintLog("FreeCAD: feature dimensions: %s\n" % error)


_watch = []


def install():
    if not _watch:
        _watch.extend((_Watch(), _Edit()))
        App.addDocumentObserver(_watch[0])
        Gui.addDocumentObserver(_watch[1])
        # FreeCAD 1.1 sends no restore signals to Python: restorehook reports opened files instead
        from . import restorehook
        restorehook.on_restored(_watch[0].slotFinishRestoreDocument)
