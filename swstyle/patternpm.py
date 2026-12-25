# SPDX-License-Identifier: LGPL-2.1-or-later
""


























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
from PySide import QtCore, QtGui, QtWidgets

from . import configedits, mirrorpm, patterns, pmboxes, pmvalues, refplane, simplefeature as sf, solidbody, varydims


def _error_css():
    ""
    try:
        from . import propertymanager
        return propertymanager.error_css()
    except Exception:
        return "color: #c00000;"

NOT_YET = "Not in FreeCAD yet"
UP_TO_KINDS = ("ThroughAll", "UpToFace", "UpToLast", "UpToFirst")
PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Patterns"

# icon column (2024 shots of Linear Pattern and Mirror: about 30 px in)
INDENT = 30


def _indented(lay):
    """A column inside lay, in line with the selection boxes."""
    col = QtWidgets.QVBoxLayout()
    col.setContentsMargins(INDENT, 0, 0, 0)
    lay.addLayout(col)
    return col


def _params():
    return App.ParamGet(PARAMS)


# --------------------------------------------------------------------------- FreeCAD 26.3: its own Instances to Skip
NATIVE_SKIP = "NativePatternSkip"


def native_skip_on():
    """FreeCAD 26.3+: Instances to Skip stays on FreeCAD's own Linear / Polar Pattern (its
    SuppressedPositions / SuppressedIndices) instead of turning it into FreeWorks' own pattern.
    Mod/FreeWorks NativePatternSkip, off until the PC check shows the same solids."""
    try:
        if tuple(int(x) for x in App.Version()[:2]) < (26, 3):
            return False
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(NATIVE_SKIP, False)
    except Exception:
        return False


def write_native_skip(p, skip, circular):
    """SolidWorks' 1-based instances (the seed is (1, 1)) as FreeCAD 26.3's 0-based ones (0: the seed)."""
    if circular:
        if "SuppressedIndices" in p.PropertiesList:
            want = sorted(k - 1 for k, j in skip if k > 1 and j == 1)
            if list(p.SuppressedIndices) != want:
                p.SuppressedIndices = want
        return
    if "SuppressedPositions" in p.PropertiesList:
        want = sorted((i - 1, j - 1) for i, j in skip if i > 0 and j > 0 and (i, j) != (1, 1))
        if sorted(tuple(x) for x in p.SuppressedPositions) != want:
            p.SuppressedPositions = want
    elif "SuppressedIndices" in p.PropertiesList:
        stride = max(int(getattr(p, "Occurrences2", 1) or 1), 1)
        want = sorted((i - 1) * stride + (j - 1) for i, j in skip if i > 0 and j > 0 and (i, j) != (1, 1))
        if list(p.SuppressedIndices) != want:
            p.SuppressedIndices = want


def read_native_skip(p, circular):
    """FreeCAD 26.3's skipped instances as SolidWorks' 1-based (i, j)."""
    if circular:
        return {(int(k) + 1, 1) for k in getattr(p, "SuppressedIndices", []) if int(k) > 0}
    if "SuppressedPositions" in p.PropertiesList:
        return {(int(a) + 1, int(b) + 1) for a, b in p.SuppressedPositions if (int(a), int(b)) != (0, 0)}
    stride = max(int(getattr(p, "Occurrences2", 1) or 1), 1)
    return {(int(k) // stride + 1, int(k) % stride + 1) for k in getattr(p, "SuppressedIndices", []) if int(k) > 0}


# --------------------------------------------------------------------------- directions
def own_edge(body, obj, sub):
    """An edge as (the feature that made it, its edge there), so a direction picked on the
    pattern's own result names the feature before it; None when the pattern itself made it."""
    import Part
    try:
        from . import contextbar
        owner = contextbar.owner_feature(obj, sub)
    except Exception:
        owner = obj
    if owner is None or owner is obj or owner not in mirrorpm.features_of(body):
        return (obj, sub)
    edge = obj.Shape.getElement(sub)
    a, b = edge.FirstParameter, edge.LastParameter
    points = [edge.valueAt(a + (b - a) * f) for f in (0.3, 0.5, 0.7)]
    for i, e in enumerate(owner.Shape.Edges):
        try:
            if type(e.Curve) is type(edge.Curve) and all(e.distToShape(Part.Vertex(p))[0] < 1e-6 for p in points):
                return (owner, "Edge%d" % (i + 1))
        except Exception:
            continue
    return (obj, sub)


def _usable(body, ref, pattern):
    """A reference made by the pattern itself (or later) would loop: refuse it."""
    if ref is None or pattern is None:
        return ref
    obj = ref[0]
    if obj is pattern:
        return None
    feats = mirrorpm.features_of(body)
    if obj in feats and pattern in feats and feats.index(obj) > feats.index(pattern):
        return None
    return ref


def _dim_axis(dim):
    """The axis of the seed's sketch that a shown dimension runs along, (sketch, "H_Axis" ...): a sketch dimension along
    one of the two, or the depth of a boss or cut. None: another way, or not a length."""
    import Part
    if dim.index is None:
        f = dim.obj
        sk = getattr(f, "Profile", None)
        sk = sk[0] if isinstance(sk, tuple) else sk
        if dim.prop not in ("Length", "Length2") or f.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket") \
                or not getattr(sk, "TypeId", "").startswith("Sketcher::") or f.UseCustomVector \
                or getattr(f, "ReferenceAxis", None):
            return None
        return sk, "N_Axis"
    sk = dim.obj
    c = sk.Constraints[dim.index]
    if c.Type in ("DistanceX", "DistanceY"):
        return sk, "H_Axis" if c.Type == "DistanceX" else "V_Axis"
    if c.Type != "Distance":
        return None

    def line(k):
        g = sk.Geometry[k] if k >= 0 else sk.ExternalGeo[-k - 1]
        return g.EndPoint - g.StartPoint if isinstance(g, Part.LineSegment) else None
    if c.FirstPos and c.SecondPos:
        way = sk.getPoint(c.Second, c.SecondPos) - sk.getPoint(c.First, c.FirstPos)
    elif c.Second == -2000 and not c.FirstPos:
        way = line(c.First)                         # the length of a line
    else:                                           # square to the line that it leads to
        along = [v for v in (line(k) for k, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos)) if not pos) if v]
        way = App.Vector(-along[0].y, along[0].x, 0) if along else None
    if way is None or way.Length < 1e-7:
        return None
    way.normalize()
    return (sk, "H_Axis") if abs(way.y) < 1e-6 else (sk, "V_Axis") if abs(way.x) < 1e-6 else None


def _dim_way(dim):
    try:
        return _dim_axis(dim)
    except Exception as error:
        _fw_log("patternpm.py:dimension way", error)
        return None


def _in_frame(body, obj, sub):
    """A pick on another body with its own placement as a reference in this body's coordinates
    (refplane.datum_ref: a hidden binder), so the pattern runs along the edge where it is."""
    dr = getattr(refplane, "datum_ref", None)
    return dr(obj, sub, body) if dr is not None and sub else (obj, sub)


def _round_pick(obj, sub):
    """A circular edge, or a cylindrical or conical face: its axis is the direction."""
    if not sub:
        return False
    try:
        element = refplane.shape_of(obj, sub)
        if element.ShapeType == "Face":
            return type(element.Surface).__name__ in ("Cylinder", "Cone")
        return element.ShapeType == "Edge" and type(element.Curve).__name__ == "Circle"
    except Exception:
        return False


def _own_round(body, obj, sub):
    """A cylindrical or conical face as (the feature that made it, its face there). mirrorpm.own_face looks
    for the face's centre, which lies on the axis and not on a round face."""
    import Part
    feature = mirrorpm.feature_of_face(body, obj, sub)
    if feature is None or feature is obj:
        return obj, sub
    face = obj.Shape.getElement(sub)
    points = [e.valueAt((e.FirstParameter + e.LastParameter) / 2) for e in face.Edges if not e.Degenerated]
    for i, f in enumerate(feature.Shape.Faces):
        try:
            if type(f.Surface) is type(face.Surface) and abs(abs(f.Surface.Axis.dot(face.Surface.Axis)) - 1) < 1e-9 \
                    and all(f.distToShape(Part.Vertex(p))[0] < 1e-6 for p in points):
                return feature, "Face%d" % (i + 1)
        except Exception:
            continue
    return obj, sub


def linear_direction(body, obj, sub, round_too=False):
    """A direction for a linear pattern from a pick, else None: a straight edge or axis, or a
    flat face or plane (its normal). round_too: also a circular edge or a round face (its axis)."""
    obj, sub = _in_frame(body, obj, sub)
    kind = refplane.kind_of(obj, sub)
    if kind == "line":
        return own_edge(body, obj, sub) if sub else (obj, sub)
    if kind == "plane":
        if sub:
            return mirrorpm.own_face(body, obj, sub)
        return (obj, sub)
    if round_too and _round_pick(obj, sub):
        return own_edge(body, obj, sub) if kind == "curve" else _own_round(body, obj, sub)
    return None


def circular_axis(body, obj, sub):
    """An axis for a circular pattern: a straight edge or axis, a round edge, or a round face
    (FreeCAD takes the axis from an edge, so one of the face's round edges)."""
    obj, sub = _in_frame(body, obj, sub)
    kind = refplane.kind_of(obj, sub)
    if kind == "line":
        return own_edge(body, obj, sub) if sub else (obj, sub)
    if kind == "curve" and sub:
        edge = obj.Shape.getElement(sub)
        if type(edge.Curve).__name__ == "Circle":
            return _origin_axis(body, edge.Curve.Location, edge.Curve.Axis) or own_edge(body, obj, sub)
        return None
    if kind == "cylinder" and sub:
        try:
            surf = obj.Shape.getElement(sub).Surface
            origin = _origin_axis(body, surf.Center, surf.Axis)
        except Exception:
            origin = None
        if origin is not None:
            return origin
        from . import refaxis
        try:
            return own_edge(body, obj, refaxis._round_edge(obj, sub))
        except Exception:
            return None
    return None


def _origin_axis(body, point, direction):
    """The body's X, Y or Z axis when the round face or edge picked is on it (a hub on Z). The pattern
    then holds on to the axis, not to an edge of a later feature whose name can be lost (Loft1:Edge5)."""
    try:
        for axis in body.Origin.OriginFeatures:
            if axis.Role not in ("X_Axis", "Y_Axis", "Z_Axis"):
                continue
            d = axis.Placement.Rotation.multVec(App.Vector(1, 0, 0))
            o = axis.Placement.Base
            if abs(abs(d.normalize().dot(App.Vector(direction).normalize())) - 1.0) > 1e-7:
                continue
            off = App.Vector(point) - o
            if (off - d * off.dot(d)).Length < 1e-6:
                return (axis, "")
    except Exception as _fw_err:
        _fw_log("patternpm.py:_origin_axis", _fw_err)
    return None


def _construction_label(binder, sub):
    """Name a reference after the originating sketch instead of the binder."""
    if not getattr(binder, "FwDatumRef", "") or getattr(binder, "MakeFace", True):
        return None
    from . import sketchcenterlines, relationspm
    source = binder.Document.getObject(binder.FwDatumRef)
    if not sketchcenterlines.is_companion(source):
        return None
    sketch = source.Sketch
    if sub.startswith("Edge"):
        geo = source.GeoIds[int(sub[4:]) - 1]
        name = relationspm._entity_names(sketch.Geometry)[geo]
        if name:
            return "%s@%s" % (name, sketch.Label)
    elif sub.startswith("Vertex"):
        # The companion omits regular geometry. Use the sketch's own point
        # numbering, keeping coincident endpoints on separate lines distinct.
        vertex = source.Shape.getElement(sub)
        for geo, edge in zip(source.GeoIds, source.Shape.Edges):
            if not edge.isClosed():
                for pos, end in enumerate(edge.Vertexes, 1):
                    if end.isSame(vertex):
                        for v in range(3 * sketch.GeometryCount):
                            if tuple(sketch.getGeoVertexIndex(v)) == (geo, pos):
                                return "Point%d@%s" % (v + 1, sketch.Label)
                        return None
    return None


def _name(ref):
    obj, sub = ref
    if obj.TypeId == "PartDesign::SubShapeBinder":
        try:
            label = _construction_label(obj, sub)
            if label:
                return label
        except Exception as error:
            _fw_log("patternpm.py:construction label", error)
    return "%s@%s" % (sub, obj.Label) if sub else obj.Label


def _construction_endpoint(obj, sub, point):
    """A click at the end of a displayed centerline can arrive as an edge."""
    if point is None or not sub.startswith("Edge") or obj.TypeId != "Part::FeaturePython":
        return sub
    try:
        from . import sketchcenterlines
        if not sketchcenterlines.is_companion(obj):
            return sub
        shape = obj.Shape
        edge = shape.getElement(sub)
        ends = edge.Vertexes
        if len(ends) != 2:
            return sub
        view = Gui.activeDocument().activeView()
        x, y = viewpixel.on_screen(view, App.Vector(*point))
        frame = refplane._frame_of(obj)
        radius = 6.0 * Gui.getMainWindow().devicePixelRatioF()
        near = []
        for end in ends:
            u, v = viewpixel.on_screen(view, frame.multVec(end.Point))
            distance = (u - x) ** 2 + (v - y) ** 2
            if distance <= radius ** 2:
                near.append((distance, end))
        if near:
            closest = min(near, key=lambda item: item[0])[1]
            for index, vertex in enumerate(shape.Vertexes, 1):
                if vertex.isSame(closest):
                    return "Vertex%d" % index
    except Exception as error:
        _fw_log("patternpm.py:construction endpoint", error)
    return sub


def _guide_lines(name, frame, paths, rgb, width=1.):
    """Draw unpickable guide paths in world coordinates in a preview separator."""
    from pivy import coin
    node = coin.SoSeparator()
    node.setName(name)
    depth = coin.SoDepthBuffer()
    depth.function.setValue(coin.SoDepthBuffer.ALWAYS)
    depth.write = False
    color = coin.SoBaseColor()
    color.rgb.setValue(*rgb)
    style = coin.SoDrawStyle()
    style.lineWidth = width * Gui.getMainWindow().devicePixelRatioF()
    coords = coin.SoCoordinate3()
    points = [tuple(frame.multVec(v)) for path in paths for v in path]
    coords.point.setValues(0, len(points), points)
    lines = coin.SoLineSet()
    lines.numVertices.setValues(0, len(paths), [len(path) for path in paths])
    for child in (depth, color, style, coords, lines):
        node.addChild(child)
    return node


def _turn_paths(center, arm, axis):
    import math
    across = axis.cross(arm)
    loop = [center + arm * math.cos(i * math.pi / 48.) + across * math.sin(i * math.pi / 48.)
            for i in range(97)]
    head = center + arm
    tail = head - across * .24
    return [loop, [tail + arm * .11, head, tail - arm * .11],
            [center - arm * .06, center + arm * .06], [center - across * .06, center + across * .06]]


def circular_highlight(obj, names):
    """Mark the seed, copy rims and sense of rotation without changing the face selection."""
    if len(names) > 64:
        return None
    overlay = mirrorpm.source_highlight(obj, names)
    if overlay is None:
        return None
    try:
        from . import planes
        native = obj.TypeId == "PartDesign::PolarPattern"
        link = obj.Axis if native else obj.Axis[0]
        subs = link[1]
        sub = subs if isinstance(subs, str) else (subs[0] if subs else "")
        point, axis = patterns.axis_of(link[0], sub)
        reverse = obj.Reversed if native else obj.Reverse1
        if reverse:
            axis = -axis
        profile = obj.BaseFeature.Profile
        sketch = profile[0] if isinstance(profile, tuple) else profile
        circles = [g for i, g in enumerate(sketch.Geometry)
                   if not sketch.getConstruction(i) and g.TypeId == "Part::GeomCircle"]
        if len(circles) != 1:
            return overlay
        seed = sketch.Placement.multVec(circles[0].Center)
        center = point + axis * (seed - point).dot(axis)
        arm = (seed - center) * .35
        if arm.Length < 1.e-6:
            return overlay
        from . import asmincontext
        frame = asmincontext.body_frame(obj.getParentGeoFeatureGroup())
        color = (.34, .6, 1.) if planes._dark() else (.02, .08, .62)
        paths = _turn_paths(center, arm, axis)
        overlay.guides.addChild(_guide_lines("FWCircularTurn", frame, paths, color))
    except Exception as error:
        _fw_log("patternpm.py:turn marker", error)
    return overlay


def _picked_name(body, obj, sub):
    ""

    if not sub.startswith("Face"):
        return None
    try:
        return _name((_own_round if _round_pick(obj, sub) else mirrorpm.own_face)(body, obj, sub))
    except Exception:
        return _name((obj, sub))


# --------------------------------------------------------------------------- the pages
_current = None


def current():
    return _current


def _body_of(obj):
    for parent in getattr(obj, "InList", []):
        if parent.TypeId == "PartDesign::Body":
            return parent
    return None



def _typing(spin):
    """The field holds typed text its value has not taken yet: a refresh must not wipe it
    (pkg106 real-use pass)."""
    try:
        edit = spin.lineEdit()
        return spin.hasFocus() and edit is not None and edit.isModified()
    except Exception:
        return False

class _Focus(QtCore.QObject):
    def __init__(self, panel, key):
        super().__init__()
        self.panel, self.key = panel, key

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() in (QtCore.QEvent.FocusIn, QtCore.QEvent.MouseButtonPress):
            self.panel.active = self.key
            self.panel._show()
        return False


class _Escape(QtCore.QObject):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        t = event.type()
        if current() is self.panel and t in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease):
            try:
                if event.button() == QtCore.Qt.LeftButton:
                    if t == QtCore.QEvent.MouseButtonRelease:
                        taken = getattr(self, "_dimension_press", False)
                        self._dimension_press = False
                        if taken:
                            return True
                    else:
                        self._dimension_press = self.panel._guide_press(watched, event)
                        if self._dimension_press:
                            return True
            except Exception as error:
                _fw_log("patternpm.py:guide click", error)
        if t in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride) and event.key() == QtCore.Qt.Key_Escape \
                and not (event.modifiers() & (QtCore.Qt.ShiftModifier | QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier)):
            if t == QtCore.QEvent.KeyPress and current() is self.panel:
                from . import pmkeys
                QtCore.QTimer.singleShot(0, lambda: pmkeys.when_idle(self.panel.reject))
            return True
        return False


class SkipDots(QtCore.QObject):
    ""



    RADIUS = 9          # px around a dot that a click takes
    PINK = (0.9, 0.1, 0.9)

    def __init__(self, sites, toggle, menu=None):
        super().__init__()
        self.sites, self.toggle = sites, toggle
        self.menu = menu        # menu(key, global point) -> True when it showed a menu (Modify Instance)
        self.root = self.view = None
        self.widgets, self.shown, self._eat = [], [], False
        coin = getattr(mirrorpm, "coin", None)
        if coin is None:
            return
        attached = None
        try:
            self.view = Gui.ActiveDocument.ActiveView
            self.root = coin.SoAnnotation()
            style = coin.SoPickStyle()
            style.style = coin.SoPickStyle.UNPICKABLE
            self.root.addChild(style)
            self.marks = coin.SoSeparator()
            self.root.addChild(self.marks)
            attached = self.view.getSceneGraph()
            attached.addChild(self.root)
            w = self.view.graphicsView().viewport()
            w.installEventFilter(self)
            self.widgets.append(w)
        except Exception as _fw_err:
            _fw_log("patternpm.py:SkipDots", _fw_err)
            # the view could not take the clicks: the node already in the scene goes too (review b9)
            for w in self.widgets:
                try:
                    w.removeEventFilter(self)
                except Exception as _fw_err2:
                    _fw_log("patternpm.py:SkipDots.undo-filter", _fw_err2)
            self.widgets = []
            if attached is not None and self.root is not None:
                try:
                    attached.removeChild(self.root)
                except Exception as _fw_err2:
                    _fw_log("patternpm.py:SkipDots.undo-node", _fw_err2)
            self.root = None

    def show(self, on):
        if self.root is None:
            return
        from pivy import coin
        self.marks.removeAllChildren()
        self.shown = []
        if not on:
            return
        try:
            self.shown = [(k, p, bool(gone)) for k, p, gone in self.sites()]
        except Exception as _fw_err:
            _fw_log("patternpm.py:SkipDots.sites", _fw_err)
            return
        for gone, marker in ((False, "CIRCLE_FILLED_9_9"), (True, "CIRCLE_LINE_9_9")):
            points = [p for _k, p, g in self.shown if g == gone]
            if not points:
                continue
            group = coin.SoSeparator()
            colour = coin.SoBaseColor()
            colour.rgb = self.PINK
            group.addChild(colour)
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(points), [(p.x, p.y, p.z) for p in points])
            group.addChild(coords)
            marks = coin.SoMarkerSet()
            marks.markerIndex = getattr(coin.SoMarkerSet, marker)
            group.addChild(marks)
            self.marks.addChild(group)

    def at(self, widget, x, y):
        """The key of the dot under a viewport point (logical pixels, Qt's y), or None."""
        import math
        try:
            dpr = widget.devicePixelRatioF()
            best = None
            for key, p, _gone in self.shown:
                vx, vy = viewpixel.on_screen(self.view, p)
                d = math.hypot(vx / dpr - x, widget.height() - vy / dpr - y)
                if d <= self.RADIUS and (best is None or d < best[0]):
                    best = (d, key)
            return best and best[1]
        except Exception as _fw_err:
            _fw_log("patternpm.py:SkipDots.at", _fw_err)
            return None

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        t = event.type()
        if t == QtCore.QEvent.MouseButtonPress and self.shown and event.button() == QtCore.Qt.LeftButton \
                and not (event.modifiers() & (QtCore.Qt.ShiftModifier | QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier)):
            pos = event.position() if hasattr(event, "position") else event.pos()
            key = self.at(watched, pos.x(), pos.y())
            if key is not None:
                self._eat = True
                QtCore.QTimer.singleShot(0, lambda: self.toggle(key))
                return True
        elif t == QtCore.QEvent.MouseButtonPress and self.shown and event.button() == QtCore.Qt.RightButton \
                and self.menu is not None:
            pos = event.position() if hasattr(event, "position") else event.pos()
            key = self.at(watched, pos.x(), pos.y())
            if key is not None and self.menu(key, None, True):
                self._eat = True
                where = watched.mapToGlobal(QtCore.QPoint(int(pos.x()), int(pos.y())))
                QtCore.QTimer.singleShot(0, lambda: self.menu(key, where, False))
                return True
        elif t in (QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.MouseButtonDblClick) and self._eat:
            if t == QtCore.QEvent.MouseButtonRelease:
                self._eat = False
            return True         # the press went to a dot: no pick, no box select
        return False

    def remove(self):
        for w in self.widgets:
            try:
                w.removeEventFilter(self)
            except Exception as _fw_err:
                _fw_log("patternpm.py:SkipDots.remove", _fw_err)
        self.widgets, self.shown = [], []
        if self.root is not None:
            try:
                from . import scenedetach; scenedetach.detach_later(self.view.getSceneGraph(), self.root)   # issue #17: not mid-traversal
            except Exception as _fw_err:
                _fw_log("patternpm.py:SkipDots.remove2", _fw_err)
            self.root = None


def _greyed(text, parent):
    w = QtWidgets.QCheckBox(text, parent)
    w.setEnabled(False)
    w.setToolTip(NOT_YET)
    return w


class _DirectionBox(QtWidgets.QWidget):
    """Direction 1 / 2 (or the Pattern Axis): the pick, Reverse, the spacing or angle and the count."""

    def __init__(self, panel, key, title, circular=False, optional=False):
        super().__init__()
        self.panel, self.key = panel, key
        n = key[-1]
        self.circular = circular
        self.setWindowTitle(title)
        lay = QtWidgets.QVBoxLayout(self)
        if optional:
            self.use = QtWidgets.QCheckBox("Use " + title, self)
            self.use.setObjectName("SWPattern%sOn" % key.title())
            self.use.toggled.connect(lambda on: panel.set_use(key, on))
            lay.addWidget(self.use)
        else:
            self.use = None
            self.compat = None
            if key == "dir2":

                # Linear Direction 2 has none (a picked direction is the second direction)
                compat = QtWidgets.QCheckBox("Use " + title, self)
                compat.setObjectName("SWPatternDir2On")
                compat.toggled.connect(lambda on: panel.set_use(key, on))
                compat.hide()
                self.compat = compat
        self.symmetric = None
        if key == "dir2":
            self.symmetric = QtWidgets.QCheckBox("Symmetric", self)
            self.symmetric.setObjectName("SWPatternSymmetric")
            self.symmetric.setToolTip("The same instances the other way round the axis" if circular else
                                      "The Direction 1 instances the other way from the seed too")
            self.symmetric.toggled.connect(lambda on: panel.set_value(key, "symmetric", on))
            lay.addWidget(self.symmetric)
        row = QtWidgets.QHBoxLayout()
        self.reverse = QtWidgets.QToolButton(self)
        self.reverse.setObjectName("SWPatternReverse" + n)
        self.reverse.setIcon(pmvalues.reverse_icon())
        self.reverse.setIconSize(QtCore.QSize(16, 16))
        self.reverse.setToolTip("Reverse Direction")
        self.reverse.setCheckable(True)
        self.reverse.toggled.connect(lambda on: panel.set_value(key, "reverse", on))
        row.addWidget(self.reverse)
        self.list = QtWidgets.QListWidget(self)
        self.list.setObjectName("SWPatternDirection" + n)
        self.list.setFixedHeight(26)
        self.list.installEventFilter(self)
        pmboxes.bind(self.list, lambda row, p=panel, k=key: p.remove_item(k, row), lambda p=panel, k=key: p.clear_items(k))
        row.addWidget(self.list)
        if circular and key == "dir2":
            # the second circular direction shares the axis: no pick of its own
            self.reverse.hide()
            self.list.hide()
        lay.addLayout(row)
        self.equal = None
        self.up_to = None
        if circular:
            self.instance_spacing = QtWidgets.QRadioButton("Instance spacing", self)
            self.instance_spacing.setObjectName("SWPatternInstanceSpacing" + n)
            self.equal = QtWidgets.QRadioButton("Equal spacing", self)
            self.equal.setObjectName("SWPatternEqualSpacing" + n)
            self.equal.toggled.connect(lambda on: panel.angle_mode(key, on))
            col = _indented(lay)
            col.addWidget(self.instance_spacing)
            col.addWidget(self.equal)
        else:
            self.spacing_mode = QtWidgets.QRadioButton("Spacing and instances", self)
            self.spacing_mode.setObjectName("SWPatternSpacingAndInstances" + n)
            self.spacing_mode.setChecked(True)
            self.up_to = QtWidgets.QRadioButton("Up to reference", self)
            self.up_to.setObjectName("SWPatternUpToReference" + n)
            self.up_to.setToolTip("The instances reach a picked vertex, edge or face: the spacing follows")
            self.up_to.toggled.connect(lambda on: panel.set_value(key, "upto", on))
            col = _indented(lay)
            col.addWidget(self.spacing_mode)
            col.addWidget(self.up_to)
            ref_row = QtWidgets.QHBoxLayout()
            ref_row.addWidget(QtWidgets.QLabel("Reference:", self))
            self.ref_list = QtWidgets.QListWidget(self)
            self.ref_list.setObjectName("SWPatternUpTo" + n)
            self.ref_list.setFixedHeight(26)
            self.ref_list.setToolTip("Pick the vertex, edge or face the last instance reaches")
            self.ref_list.installEventFilter(self)
            pmboxes.bind(self.ref_list, lambda row, p=panel, k="upto" + n: p.remove_item(k, row), lambda p=panel, k="upto" + n: p.clear_items(k))
            ref_row.addWidget(self.ref_list)
            self.ref_widget = QtWidgets.QWidget(self)
            ref_lay = QtWidgets.QVBoxLayout(self.ref_widget)
            ref_lay.setContentsMargins(0, 0, 0, 0)
            ref_lay.addLayout(ref_row)

            # reference, which point of the seed is measured, and what the reach sets
            off_row = QtWidgets.QHBoxLayout()
            off_row.addWidget(QtWidgets.QLabel("Offset distance:", self))
            from .pmspin import TrimSpin
            self.offset = TrimSpin(self)
            self.offset.setObjectName("SWPatternOffset" + n)
            self.offset.setDecimals(3)
            self.offset.setRange(0.0, 1e6)
            self.offset.setSuffix(" mm")
            self.offset.setKeyboardTracking(False)
            self.offset.setToolTip("How far before the reference the last instance stops")
            self.offset.valueChanged.connect(lambda v: panel.set_value(key, "offset", v))
            off_row.addWidget(self.offset)
            ref_lay.addLayout(off_row)
            self.reverse_offset = QtWidgets.QCheckBox("Reverse offset", self)
            self.reverse_offset.setObjectName("SWPatternReverseOffset" + n)
            self.reverse_offset.setToolTip("The last instance stops past the reference by the offset")
            self.reverse_offset.toggled.connect(lambda on: panel.set_value(key, "reverse_offset", on))
            ref_lay.addWidget(self.reverse_offset)
            self.ref_centroid = QtWidgets.QRadioButton("Centroid", self)
            self.ref_centroid.setObjectName("SWPatternRefCentroid" + n)
            self.ref_centroid.setToolTip("The reach is measured from the seed's centroid")
            self.ref_selected = QtWidgets.QRadioButton("Selected reference", self)
            self.ref_selected.setObjectName("SWPatternRefSelected" + n)
            self.ref_selected.setToolTip("The reach is measured from a vertex or edge of the seed")
            self.ref_selected.toggled.connect(lambda on: panel.set_value(key, "ref_from", on))
            self.ref_group = QtWidgets.QButtonGroup(self)
            self.ref_group.addButton(self.ref_centroid)
            self.ref_group.addButton(self.ref_selected)
            self.ref_centroid.setChecked(True)
            ref_lay.addWidget(QtWidgets.QLabel("Seed reference:", self))
            ref_lay.addWidget(self.ref_centroid)
            ref_lay.addWidget(self.ref_selected)
            seed_row = QtWidgets.QHBoxLayout()
            self.seed_list = QtWidgets.QListWidget(self)
            self.seed_list.setObjectName("SWPatternSeedReference" + n)
            self.seed_list.setFixedHeight(26)
            self.seed_list.setToolTip("Pick the vertex or edge of the seed the reach is measured from")
            self.seed_list.installEventFilter(self)
            pmboxes.bind(self.seed_list, lambda row, p=panel, k="seedref" + n: p.remove_item(k, row), lambda p=panel, k="seedref" + n: p.clear_items(k))
            seed_row.addWidget(self.seed_list)
            self.seed_widget = QtWidgets.QWidget(self)
            self.seed_widget.setLayout(seed_row)
            seed_row.setContentsMargins(0, 0, 0, 0)
            self.seed_widget.hide()
            ref_lay.addWidget(self.seed_widget)
            self.set_spacing = QtWidgets.QRadioButton("Set spacing", self)
            self.set_spacing.setObjectName("SWPatternSetSpacing" + n)
            self.set_spacing.setToolTip("The spacing is typed: the number of instances follows from the reach")
            self.set_count = QtWidgets.QRadioButton("Set number of instances", self)
            self.set_count.setObjectName("SWPatternSetInstances" + n)
            self.set_count.setToolTip("The number of instances is typed: the spacing follows from the reach")
            self.set_count.toggled.connect(lambda on: panel.set_value(key, "set_by", "count" if on else "spacing"))
            self.set_group = QtWidgets.QButtonGroup(self)
            self.set_group.addButton(self.set_spacing)
            self.set_group.addButton(self.set_count)
            self.set_spacing.setChecked(True)
            ref_lay.addWidget(self.set_spacing)
            ref_lay.addWidget(self.set_count)
            self.ref_widget.hide()
            lay.addWidget(self.ref_widget)
        form = QtWidgets.QFormLayout()
        from .pmspin import TrimSpin
        self.value = TrimSpin(self)
        self.value.setObjectName("SWPatternSpacing" + n)
        self.value.setDecimals(3)
        self.value.setKeyboardTracking(False)
        if circular:
            self.value.setRange(0.001, 360.0)
            self.value.setSuffix("°")
        else:
            self.value.setRange(0.001, 1e6)
            self.value.setSuffix(" mm")
        self.value.valueChanged.connect(lambda v: panel.set_value(key, "value", v))
        form.addRow("Angle:" if circular else "Spacing:", self.value)
        self.count = QtWidgets.QSpinBox(self)
        self.count.setObjectName("SWPatternInstances" + n)
        self.count.setRange(1, 10000)
        self.count.setKeyboardTracking(False)
        self.count.valueChanged.connect(lambda v: panel.set_value(key, "count", v))
        form.addRow("Number of instances:", self.count)
        lay.addLayout(form)
        self.seed = None
        if key == "dir2" and not circular:
            self.seed = QtWidgets.QCheckBox("Pattern seed only", self)
            self.seed.setObjectName("SWPatternSeedOnly")
            self.seed.setToolTip("Direction 2 copies the seed only, not the whole Direction 1 row")
            self.seed.toggled.connect(lambda on: panel.set_value(key, "seed", on))
            _indented(lay).addWidget(self.seed)

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() in (QtCore.QEvent.FocusIn, QtCore.QEvent.MouseButtonPress):
            n = self.key[-1]
            if watched is getattr(self, "ref_list", None):
                self.panel.active = "upto" + n
            elif watched is getattr(self, "seed_list", None):
                self.panel.active = "seedref" + n
            else:
                self.panel.active = self.key
            self.panel._show()
        return False

    def fill(self, d, active):
        self.list.clear()
        if d["ref"] is not None:
            self.list.addItem(d.get("shown") or _name(d["ref"]))
        # Direction 1 is wanted: pink while empty, OK and Enter wait for it and the keyboard
        # stays with the 3D view (pkg106 real-use pass; Direction 2 is optional)
        pmboxes.mark(self.list, active, need=active and d["ref"] is None and self.key == "dir1")
        widgets = [self.reverse, self.value, self.count] + ([self.equal] if self.equal else []) + \
            ([self.use] if self.use else []) + ([self.seed] if self.seed else []) + \
            ([self.up_to, self.spacing_mode, self.offset, self.reverse_offset, self.ref_centroid, self.ref_selected,
              self.set_spacing, self.set_count] if self.up_to else []) + ([self.symmetric] if self.symmetric else [])
        for w in widgets:
            w.blockSignals(True)
        self.reverse.setChecked(d["reverse"])
        if not _typing(self.value):
            self.value.setValue(d["value"])      # not over a value being typed (pkg106)
        if not _typing(self.count):
            self.count.setValue(d["count"])
        if self.equal is not None:
            self.equal.setChecked(d["equal"])
            self.instance_spacing.setChecked(not d["equal"])
        if self.use is not None:
            self.use.setChecked(d["use"])
        if self.seed is not None:
            self.seed.setChecked(d.get("seed", False))
        if self.symmetric is not None:
            self.symmetric.setChecked(d.get("symmetric", False))
            self.value.setEnabled(not d.get("symmetric", False))
        if self.up_to is not None:
            self.up_to.setChecked(d.get("upto", False))
            self.spacing_mode.setChecked(not d.get("upto", False))
            self.ref_widget.setVisible(d.get("upto", False))
            self.ref_list.clear()
            if d.get("upto_ref") is not None:
                self.ref_list.addItem(_name(d["upto_ref"]))
            pmboxes.mark(self.ref_list, self.panel.active == "upto" + self.key[-1],
                         need=bool(d.get("upto")) and d.get("upto_ref") is None)
            if not _typing(self.offset):
                self.offset.setValue(float(d.get("offset", 0.0)))
            self.reverse_offset.setChecked(bool(d.get("reverse_offset")))
            self.ref_selected.setChecked(bool(d.get("ref_from")))
            self.ref_centroid.setChecked(not d.get("ref_from"))
            self.seed_widget.setVisible(bool(d.get("ref_from")))
            self.seed_list.clear()
            if d.get("seed_ref") is not None:
                self.seed_list.addItem(_name(d["seed_ref"]))
            pmboxes.mark(self.seed_list, self.panel.active == "seedref" + self.key[-1],
                         need=bool(d.get("upto")) and bool(d.get("ref_from")) and d.get("seed_ref") is None)
            by_count = d.get("set_by", "spacing") == "count"
            self.set_count.setChecked(by_count)
            self.set_spacing.setChecked(not by_count)

            self.value.setReadOnly(bool(d.get("upto")) and by_count)
            self.count.setReadOnly(bool(d.get("upto")) and not by_count)
        for w in widgets:
            w.blockSignals(False)
        if getattr(self, "compat", None) is not None:
            self.compat.blockSignals(True)
            self.compat.setChecked(bool(d["use"]))
            self.compat.blockSignals(False)
        on = d["use"] if self.use is not None else True
        sym = self.symmetric is not None and bool(d.get("symmetric"))
        for w in (self.reverse, self.list, self.value, self.count):
            w.setEnabled(on and not sym)
        if self.up_to is not None:
            for w in (self.spacing_mode, self.up_to):
                w.setEnabled(not sym)
        if self.seed is not None:
            self.seed.setEnabled(not sym)
        if self.symmetric is not None:
            self.symmetric.setEnabled(on)


class _CalloutLine(QtWidgets.QWidget):
    """A short leader. Nothing in its rectangle intercepts a pick."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.setAttribute(QtCore.Qt.WA_NoSystemBackground)
        self.ends = None

    def join(self, anchor, box):
        tip = QtCore.QPoint(min(box.right(), max(box.left(), anchor.x())),
                            min(box.bottom(), max(box.top(), anchor.y())))
        if (tip - anchor).manhattanLength() < 4 or not self.parentWidget().rect().contains(anchor):
            self.hide()
            return
        if self.ends != (anchor, tip):
            self.ends = anchor, tip
            self.setGeometry(QtCore.QRect(anchor, tip).normalized().adjusted(-2, -2, 2, 2))
            self.update()
        self.show()

    def paintEvent(self, event):
        if self.ends:
            from PySide import QtGui
            pen = QtGui.QPainter(self)
            try:
                pen.setRenderHint(QtGui.QPainter.Antialiasing)
                pen.setPen(QtGui.QColor("#61666b"))
                pen.drawLine(self.ends[0] - self.pos(), self.ends[1] - self.pos())
            finally:
                pen.end()


def _clear_pattern_controls(x, y, width, height, viewport, obstacles):
    """Choose the closest clear position without moving a manually dragged callout."""
    max_x, max_y = viewport[0] - width - 2, viewport[1] - height - 2

    def clear(a, b):
        return all(a + width <= left or a >= right or b + height <= top or b >= bottom
                   for left, top, right, bottom in obstacles)

    if clear(x, y):
        return x, y
    xs, ys = {x, 2, max_x}, {y, 2, max_y}
    for left, top, right, bottom in obstacles:
        xs.update((left - width, right))
        ys.update((top - height, bottom))
    free = ((a, b) for a in xs if 2 <= a <= max_x for b in ys
            if 2 <= b <= max_y and clear(a, b))
    return min(free, key=lambda p: ((x-p[0])**2 + (y-p[1])**2, p[1], p[0]), default=(x, y))


class _DirectionCallout(QtWidgets.QFrame):
    """Viewport controls linked to a pattern direction and its page fields."""

    def __init__(self, panel, key, view):
        from .pmspin import TrimSpin
        parent = view.graphicsView().viewport()
        super().__init__(parent)
        self.panel, self.key, self.view = panel, key, view
        self.leader = _CalloutLine(parent)
        self.drag = self.anchor = self.reference = None
        self._manual = False
        self._layout_key = None
        self.offset = QtCore.QPoint(-208, 2) if panel.CIRCULAR else QtCore.QPoint(16, 11)
        self.setObjectName("SWPatternCallout" + key[-1])
        from . import propertymanager
        if not hasattr(panel, "_arrow_paths"):
            panel._arrow_paths = propertymanager._images()
        self.setProperty("fwPatternBox", True)
        self.setStyleSheet("""
            QFrame[fwPatternBox="true"] { background: #f6f6f6; border: 1px solid #777; }
            QLabel { color: #181818; background: #f6f6f6; padding: 0 3px; border: none; }
            QAbstractSpinBox { background: white; color: #141414; padding: 0 2px;
                               border: none; border-left: 1px solid #909090; }
            QAbstractSpinBox:read-only { background: #e7e7e7; color: #676767; }
            QLineEdit { color: #141414; background: transparent; border: none; }
            QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {
                background: transparent; border: none; width: 14px;
            }
            QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover { background: #daecfc; }
            QAbstractSpinBox::up-arrow { image: url(%(UP)s); width: 7px; height: 4px; }
            QAbstractSpinBox::down-arrow { image: url(%(DOWN)s); width: 7px; height: 4px; }
        """ % panel._arrow_paths)
        grid = QtWidgets.QGridLayout(self)
        grid.setContentsMargins(1, 1, 1, 1)
        grid.setSpacing(0)
        self.title = QtWidgets.QLabel("Direction " + key[-1], self)
        self.title.setAlignment(QtCore.Qt.AlignCenter)
        self.title.setFixedHeight(20)
        self.title.setCursor(QtCore.Qt.SizeAllCursor)
        self.title.setStyleSheet("border-bottom: 1px solid #909090;")
        self.title.installEventFilter(self)
        grid.addWidget(self.title, 0, 0, 1, 2)
        self.value = TrimSpin(self)
        self.count = QtWidgets.QSpinBox(self)
        for i, (text, field, dest) in enumerate((
                ("Spacing", self.value, panel.boxes[key].value),
                ("Instances", self.count, panel.boxes[key].count)), 1):
            label = QtWidgets.QLabel(text + ":", self)
            field.setObjectName("SWPatternCallout" + text + key[-1])
            if field is self.value:
                field.setDecimals(dest.decimals())
                from . import pmlength
                pmlength.copy_units(dest, field)
            field.setRange(dest.minimum(), dest.maximum())
            field.setSingleStep(dest.singleStep())
            field.setKeyboardTracking(False)
            field.setFixedSize(103, 23)
            field.installEventFilter(self)
            field.valueChanged.connect(dest.setValue)
            grid.addWidget(label, i, 0)
            grid.addWidget(field, i, 1)
        self.setFixedSize(self.sizeHint())
        self.timer = QtCore.QTimer(self)
        from . import safetimer
        self.timer.timeout.connect(safetimer.calm(self.place))
        panel.message.destroyed.connect(self.remove)
        self.hide()

    @staticmethod
    def _pointer(event):
        return event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        t = event.type()
        if obj is self.title:
            if t == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
                self.drag = self._pointer(event), self.pos()
                return True
            if t == QtCore.QEvent.MouseMove and self.drag is not None:
                self._manual = True
                self.offset = self.drag[1] + (self._pointer(event) - self.drag[0]) - self.origin
                self.place()
                return True
            if t == QtCore.QEvent.MouseButtonRelease and self.drag is not None:
                self.drag = None
                return True
        elif t == QtCore.QEvent.KeyPress:
            if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
                obj.interpretText()
                obj.selectAll()
                return True
            if event.key() == QtCore.Qt.Key_Escape and _typing(obj):
                obj.setValue(obj.value())
                obj.selectAll()
                return True
        return False

    def sync(self, d):
        box = self.panel.boxes[self.key]
        for field, src in ((self.value, box.value), (self.count, box.count)):
            writable = not src.isReadOnly()
            blocked = field.blockSignals(True)
            try:
                field.setReadOnly(not writable)
                if not writable or not _typing(field):
                    field.setValue(src.value())
            finally:
                field.blockSignals(blocked)
        ref = d["ref"]
        if self.reference != ref or self.anchor is None:
            try:
                self.anchor = self._anchor(d)
            except Exception:
                # A reference may be unavailable during rollback or rebuild.
                # Stop projecting it until the next successful sync.
                self.timer.stop()
                self.reference = self.anchor = None
                self.leader.hide()
                self.hide()
                raise
            self.reference = ref
        if not self.timer.isActive():
            self.timer.start(100)
        self.place()

    def _disc_rim(self, ref):
        # An origin axis survives a rebuild. Recover a display anchor only,
        # without making the feature depend on an edge number.
        import Part
        stock = self.panel.before
        if stock is None or not patterns._origin_line(*ref):
            return None
        point, axis = patterns.axis_of(*ref)
        shape = stock.Shape
        if shape.isNull() or shape.countElement("Edge") > 96:
            return None
        rims = []
        for edge in shape.Edges:
            if edge.Degenerated or not edge.isClosed():     # the pole of a ball-shaped corner has no curve
                continue
            c = edge.Curve
            if (isinstance(c, Part.Circle) and c.Axis.cross(axis).Length < 1.e-7
                    and (c.Location - point).cross(axis).Length < 1.e-6):
                rims.append((ref, c.Location, axis, c.Radius))
        return max(rims, key=lambda r: r[-1], default=None)

    def _anchor(self, d):
        panel = self.panel
        obj, sub = d["ref"]
        self.disc = None
        if panel.CIRCULAR:
            from . import asmincontext
            frame = asmincontext.body_frame(panel.body)
            ring = d.get("rim")
            if not ring or ring[0] != d["ref"]:
                ring = self._disc_rim(d["ref"])
            if ring:
                _, center, normal, radius = ring
                self.disc = frame.multVec(center), frame.Rotation.multVec(normal), radius
                return self.disc[0]
            if not sub:
                return frame.multVec(panel.seed_centre())
        shown = getattr(panel, "_guide_dims", None)
        if d.get("guide") == d["ref"] and shown is not None:
            from . import featuredimshow as fd
            for dim in shown.dims:
                if fd.dim_name(dim) == d.get("shown"):
                    return dim.point
        from . import asmincontext
        frame = asmincontext.body_frame(panel.body)
        if sub:
            try:
                shape = refplane.shape_of(obj, sub)
                return frame.multVec(shape.BoundBox.Center)
            except Exception as error:
                _fw_log("patternpm.py:callout anchor", error)
        return frame.multVec(panel.seed_centre())

    def _clear_tools(self, x, y, parent, first):
        # The toolbar and OK/Cancel belong to the MDI view, not the viewport.
        # Convert logical positions once, including any tab row or wrapped HUD.
        host = parent
        while host is not None and not isinstance(host, QtWidgets.QMdiSubWindow):
            host = host.parentWidget()
        if host is None or host.widget() is None:
            return x, y
        from .chrome import TaskPaneTabs
        obstacles = []
        for child in host.widget().children():
            if not isinstance(child, QtWidgets.QWidget) or not child.isVisible():
                continue
            if not (isinstance(child, TaskPaneTabs)
                    or child.objectName() in ("SWHeadsUp", "SWConfirmationCorner")):
                continue
            origin = parent.mapFromGlobal(child.mapToGlobal(QtCore.QPoint(0, 0)))
            obstacles.append((origin.x() - 4, origin.y() - 4, origin.x() + child.width() + 4,
                              origin.y() + child.height() + 4))
        if first and first is not self and not first.isHidden():
            rect = first.geometry()
            obstacles.append((rect.left() - 4, rect.top() - 4, rect.right() + 5, rect.bottom() + 5))
        return _clear_pattern_controls(x, y, self.width(), self.height(),
                                       (parent.width(), parent.height()), obstacles)

    def _clear_preview(self, x, y, first, parent, ratio):
        # Project at most four corners regardless of the instance count.
        points = tuple(viewpixel.on_screen(self.view, p) for p in self.panel._span)
        other = first.geometry() if self is not first and first and not first.isHidden() else QtCore.QRect()
        key = (x, y, parent.size(), ratio, points, other)
        if self._layout_key == key:
            return self._layout_pos
        w, h = self.width(), self.height()
        left = round(min(p[0] for p in points) / ratio) - 10
        right = round(max(p[0] for p in points) / ratio) + 10
        top = parent.height() - round(max(p[1] for p in points) / ratio) - 10
        bottom = parent.height() - round(min(p[1] for p in points) / ratio) + 10
        preview = QtCore.QRect(left, top, right-left+1, bottom-top+1)
        xs = [x, self.origin.x()-16-w, left-w-5, right+5]
        ys = [y, self.origin.y()-11-h, top-h-5, bottom+5]
        if not other.isEmpty():
            xs.extend((other.left()-w-5, other.right()+5))
            ys.extend((other.top()-h-5, other.bottom()+5))
        if not other.intersects(QtCore.QRect(x, y, w, h)) and not preview.intersects(QtCore.QRect(x, y, w, h)):
            self._layout_key, self._layout_pos = key, (x, y)
            return self._layout_pos
        best = None
        for a in xs:
            a = max(2, min(a, parent.width()-w-2))
            for b in ys:
                b = max(2, min(b, parent.height()-h-2))
                rect = QtCore.QRect(a, b, w, h)
                cut = rect.intersected(preview)
                # Prefer a short leader so increasing the count does not push
                # the field away from the mouse on each successive click.
                dx = max(a-self.origin.x(), self.origin.x()-a-w, 0)
                dy = max(b-self.origin.y(), self.origin.y()-b-h, 0)
                score = (rect.intersects(other), cut.width()*cut.height(), dx*dx+dy*dy)
                if best is None or score < best:
                    best = score
                    self._layout_pos = a, b
        self._layout_key = key
        return self._layout_pos

    def place(self):
        try:
            if self.panel is None or current() is not self.panel or self.panel._gone():
                self.remove()
                return
            parent = self.parentWidget()
            if self.disc:
                center, normal, radius = self.disc
                right = self.view.getCameraOrientation().multVec(App.Vector(1, 0, 0))
                lateral = right - normal * normal.dot(right)
                self.anchor = center - lateral.normalize() * radius if lateral.Length > 1.e-6 else center
            x, y = viewpixel.on_screen(self.view, self.anchor)
            ratio = parent.devicePixelRatioF()
            self.origin = QtCore.QPoint(round(x / ratio), parent.height() - round(y / ratio))
            at = self.origin + self.offset
            x = max(2, min(at.x(), parent.width() - self.width() - 2))
            y = max(2, min(at.y(), parent.height() - self.height() - 2))
            first = self.panel._callouts.get("dir1")
            if not self._manual and getattr(self.panel, "_span", ()):
                x, y = self._clear_preview(x, y, first, parent, ratio)
            elif (self.key == "dir2" and first and not first.isHidden() and self.drag is None
                    and first.geometry().intersects(QtCore.QRect(QtCore.QPoint(x, y), self.size()))):
                below = first.geometry().bottom() + 5
                y = below if below + self.height() < parent.height() else max(2, first.y() - self.height() - 5)
            if not self._manual:
                x, y = self._clear_tools(x, y, parent, first)
            if self.x() != x or self.y() != y:
                self.move(x, y)
                if self is first and not self.panel.CIRCULAR:
                    other = self.panel._callouts.get("dir2")
                    if other and other.panel is self.panel and other.anchor is not None and not other._manual:
                        other.place()  # do not wait for the second timer during a view turn
            self.leader.join(self.origin, self.geometry())
            if self.isHidden():
                self.show()
                self.raise_()
        except RuntimeError:
            self.remove()

    def remove(self, *args):
        if self.panel is None:
            return
        self.panel = None
        try:
            self.timer.stop()
            for field in (self.value, self.count):
                field.blockSignals(True)
            self.leader.hide()
            self.leader.deleteLater()
            self.hide()
            self.deleteLater()
        except RuntimeError:
            pass


class PatternPanel:
    """What both pages share: the picks, the pattern object, the check and the cross."""

    TYPE = None
    TITLE = None
    ICON = None

    def __init__(self, doc, body, picks=(), step=None):
        global _current
        _current = self
        configedits.install()              # spacing or count typed here goes into the shown configuration
        self.doc, self.body = doc, body
        self.features = []
        self.ref_seeds = None           # planes / axes / points patterned (refpattern), loaded on edit
        self.whole = False
        self.pattern = None
        self.before = None
        self.opened = step is not None  # the part's body was made for this page, in the page's step
        self._own_step = step
        self.solid = body.BaseFeature if step is not None else None
        self.ok = False
        self.active = "dir1"
        self.dirs = self.make_dirs()
        self.boxes = self.make_boxes()
        first = self.boxes["dir1"]
        first.setProperty("swstyle_pm_title", self.TITLE)
        first.setProperty("swstyle_pm_icon", self.ICON)
        self.message = QtWidgets.QLabel("", first)
        self.message.setObjectName("SWPatternMessage")
        self.message.destroyed.connect(self._page_destroyed)
        self.message.setWordWrap(True)
        first.layout().insertWidget(0, self.message)
        self.faces = []                 # (obj, sub) of Faces to Pattern; their features join self.features
        try:
            from . import facehover     # a click by the rim of a small hole stays on its wall
            facehover.faces_only(self, lambda me: current() is me and me.active == "faces")
        except Exception as _fw_err:
            _fw_log("patternpm.py:faces only", _fw_err)
        self.solids = []                # (obj, sub) of Bodies to Pattern: one solid of a multibody part each
        self.skip = set()               # Instances to Skip: 1-based (i, j), circular (k, 1)
        self.vary = False
        self.geometry = False
        self.propagate = True
        self.features_box = mirrorpm._PickBox(self, "features", "Features and Faces", "SWPatternFeatures", 56)
        self.features_box.layout().insertWidget(0, QtWidgets.QLabel("Features to Pattern:", self.features_box))
        self.features_box.layout().addWidget(QtWidgets.QLabel("Faces to Pattern:", self.features_box))
        self.faces_list = QtWidgets.QListWidget(self.features_box)
        self.faces_list.setObjectName("SWPatternFaces")
        self.faces_list.setFixedHeight(44)
        self.faces_list.setToolTip("Faces to Pattern: the faces' features are patterned")
        self._focus = []                # the filters must stay referenced or Python drops them
        for w in (self.faces_list, self.faces_list.viewport()):
            self._focus.append(_Focus(self, "faces"))
            w.installEventFilter(self._focus[-1])
        pmboxes.bind(self.faces_list, lambda row: self.remove_item("faces", row), lambda: self.clear_items("faces"))
        self.features_box.layout().addWidget(self.faces_list)
        self.bodies_box = mirrorpm._PickBox(self, "bodies", "Bodies", "SWPatternBodies", 26)
        skip = QtWidgets.QWidget()
        skip.setWindowTitle("Instances to Skip")
        skip_lay = QtWidgets.QVBoxLayout(skip)
        self.skip_list = QtWidgets.QListWidget(skip)
        self.skip_list.setObjectName("SWPatternSkip")
        self.skip_list.setFixedHeight(60)
        pmboxes.bind(self.skip_list, lambda row: self.remove_item("skip", row), lambda: self.clear_items("skip"))
        self.skip_list.setToolTip("Click an instance in the graphics area to skip it; click it again to bring it back")
        for w in (self.skip_list, self.skip_list.viewport()):      # a click on the empty list lands on
            self._focus.append(_Focus(self, "skip"))               # its viewport (C13-03)
            w.installEventFilter(self._focus[-1])
        skip_lay.addWidget(self.skip_list)
        self.skip_note = QtWidgets.QLabel("Click instances in the graphics area to skip them.", skip)
        self.skip_note.setWordWrap(True)
        skip_lay.addWidget(self.skip_note)
        options = QtWidgets.QWidget()
        options.setWindowTitle("Options")
        lay = QtWidgets.QVBoxLayout(options)
        m = lay.contentsMargins()
        lay.setContentsMargins(m.left() + INDENT, m.top(), m.right(), m.bottom())
        self.vary_box = QtWidgets.QCheckBox("Vary sketch", options)
        self.vary_box.setObjectName("SWPatternVarySketch")
        self.vary_box.setToolTip("Not with Geometry pattern")
        self.vary_box.toggled.connect(lambda on: self.set_option("vary", on))
        lay.addWidget(self.vary_box)
        self.geometry_box = QtWidgets.QCheckBox("Geometry pattern", options)
        self.geometry_box.setObjectName("SWPatternGeometryPattern")
        self.geometry_box.setToolTip("Copies the features' geometry; off, Up To Surface and Through All features "
                                     "are made again at each instance")
        self.geometry_box.toggled.connect(lambda on: self.set_option("geometry", on))
        lay.addWidget(self.geometry_box)
        self.propagate_box = QtWidgets.QCheckBox("Propagate visual properties", options)
        self.propagate_box.setObjectName("SWPatternPropagate")
        self.propagate_box.setChecked(True)
        self.propagate_box.setToolTip("The copies take the seed features' color")
        self.propagate_box.toggled.connect(lambda on: self.set_option("propagate", on))
        lay.addWidget(self.propagate_box)

        self.full_preview = QtWidgets.QRadioButton("Full preview", options)
        self.full_preview.setObjectName("SWPatternFullPreview")
        self.full_preview.setToolTip("Show the result")
        self.partial_preview = QtWidgets.QRadioButton("Partial preview", options)
        self.partial_preview.setObjectName("SWPatternPartialPreview")
        self.partial_preview.setToolTip("Show the copies see-through over the part as it is")
        self.partial_preview.setChecked(True)
        self.partial_preview.toggled.connect(lambda on: self._preview())
        lay.addWidget(self.full_preview)
        lay.addWidget(self.partial_preview)
        self.ghost = mirrorpm._Ghost()
        self.dots = SkipDots(self._dot_sites, self._skip_toggle, getattr(self, "_dot_menu", None))
        self.form = [self.boxes[k] for k in self.boxes] + [self.features_box, self.bodies_box, skip, options]
        self.scope_page = self._scope_page()       # Feature Scope, in a multibody part only (as Mirror, pkg310)
        if self.scope_page is not None:
            self.form.append(self.scope_page)
        for obj, sub in picks:
            self._add(obj, sub)
        if self.dirs["dir1"]["ref"] is None:
            self.active = "dir1"
        self.update()
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)
        self._views = []
        self._esc = _Escape(self)
        try:
            # stock FreeCAD 1.1: findChildren(QOpenGLWidget) finds nothing from Python
            for w in [v for v in Gui.getMainWindow().findChildren(QtWidgets.QWidget) if v.inherits("QOpenGLWidget")]:
                w.installEventFilter(self._esc)
                self._views.append(w)
        except Exception as _fw_err:
            _fw_log("patternpm.py:603", _fw_err)


    def _scope_page(self):
        try:
            solids = list(self.body.Tip.Shape.Solids) if self.body.Tip is not None else []
        except Exception:
            solids = []
        if len(solids) < 2:
            return None
        page = QtWidgets.QWidget()
        page.setWindowTitle("Feature Scope")
        page.setObjectName("SWPatternFeatureScope")
        lay = QtWidgets.QVBoxLayout(page)
        m = lay.contentsMargins()
        lay.setContentsMargins(m.left() + INDENT, m.top(), m.right(), m.bottom())
        self.scope_all = QtWidgets.QRadioButton("All bodies", page)
        self.scope_all.setObjectName("SWPatternScopeAll")
        self.scope_some = QtWidgets.QRadioButton("Selected bodies", page)
        self.scope_some.setObjectName("SWPatternScopeSelected")
        self.scope_auto = QtWidgets.QCheckBox("Auto-select", page)
        self.scope_auto.setObjectName("SWPatternScopeAuto")
        self.scope_auto.setChecked(True)
        self.scope_list = QtWidgets.QListWidget(page)
        self.scope_list.setObjectName("SWPatternScopeBodies")
        self.scope_list.setFixedHeight(80)
        self.scope_list.setToolTip("The bodies the patterned features change: tick them")
        for w in (self.scope_all, self.scope_some, self.scope_auto, self.scope_list):
            lay.addWidget(w)
        self.scope_all.setChecked(True)
        self._scope_fill(solids, [])
        self._scope_loaded = False
        self.scope_all.toggled.connect(lambda on: self.update())
        self.scope_auto.toggled.connect(lambda on: self.update())
        self.scope_list.itemChanged.connect(lambda item: self.update())
        return page

    def _scope_fill(self, solids, picked):
        self.scope_solids = list(solids)
        self.scope_list.blockSignals(True)
        self.scope_list.clear()
        for i, solid in enumerate(solids):
            item = QtWidgets.QListWidgetItem("Body %d (%.0f mm\u00b3)" % (i + 1, solid.Volume))
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked if any(solid.isSame(p) for p in picked) else QtCore.Qt.Unchecked)
            self.scope_list.addItem(item)
        self.scope_list.blockSignals(False)

    def _scope_shown(self):
        if getattr(self, "scope_page", None) is None:
            return
        self.scope_auto.setVisible(self.scope_some.isChecked())
        self.scope_list.setVisible(self.scope_some.isChecked() and not self.scope_auto.isChecked())

    def _apply_scope(self, p):
        if getattr(self, "scope_page", None) is None or p is None or self.whole:
            return
        try:
            from . import multibody
            if getattr(self, "edited", None) is p and not self._scope_loaded:
                self._scope_loaded = True
                everything, auto, picked = multibody.scope_of(p)
                for w in (self.scope_all, self.scope_some, self.scope_auto):
                    w.blockSignals(True)
                (self.scope_all if everything else self.scope_some).setChecked(True)
                self.scope_auto.setChecked(auto)
                for w in (self.scope_all, self.scope_some, self.scope_auto):
                    w.blockSignals(False)
                self._scope_fill(multibody._base_solids(p), picked)
                self._scope_shown()
            everything = self.scope_all.isChecked()
            if everything and multibody.helper_of(p) is None:
                return
            picked = [self.scope_solids[i] for i in range(self.scope_list.count())
                      if self.scope_list.item(i).checkState() == QtCore.Qt.Checked and i < len(self.scope_solids)]
            multibody.set_scope(p, everything, self.scope_auto.isChecked(), picked)
        except Exception as _fw_err:
            _fw_log("patternpm.py:scope", _fw_err)

    def _drop_scope(self):
        """The Feature Scope step goes with the pattern it belongs to."""
        try:
            from . import multibody
            helper = multibody.helper_of(self.pattern) if self.pattern is not None else None
            if helper is not None:
                if self.body.Tip is helper:
                    self.body.Tip = self.pattern
                self.body.removeObject(helper)
                self.doc.removeObject(helper.Name)
        except Exception as _fw_err:
            _fw_log("patternpm.py:drop scope", _fw_err)

    # --- what each page fills in
    def make_dirs(self):
        raise NotImplementedError

    def make_boxes(self):
        raise NotImplementedError

    def direction_of(self, obj, sub):
        raise NotImplementedError

    def set_pattern(self, p):
        raise NotImplementedError

    # --- picks
    def _gone(self):
        """True when the page was closed without OK or Cancel (Gui.Control.closeDialog from elsewhere):
        it lets go of the selection, so a later click in the tree or the model cannot change the
        pattern behind a closed page."""
        try:
            self.message.objectName()
            return False
        except RuntimeError:
            pass
        global _current
        if _current is self:
            _current = None

        def let_go():
            try:
                Gui.Selection.removeObserver(self)
            except Exception as _fw_err:
                _fw_log("patternpm.py:gone", _fw_err)
        QtCore.QTimer.singleShot(0, let_go)
        return True

    def addSelection(self, doc, name, sub, pnt):
        # A rebuild below the rollback bar freezes then thaws its dependents.
        # Queuing a pick here would start another rebuild of the same pattern.
        from . import freezebar
        if freezebar.selecting():
            return
        try:
            if current() is not self or doc != self.doc.Name:
                return
        except Exception:
            return
        if self._gone():
            return
        obj = self.doc.getObject(name)
        if obj is None:
            return
        obj, sub = refplane.resolve(obj, sub)
        if self.active in ("upto1", "upto2", "seedref1", "seedref2"):
            sub = _construction_endpoint(obj, sub, pnt)
        if self.active == "skip" and pnt is not None and (obj is self.pattern or obj is self.body or
                                                          _body_of(obj) is self.body):
            # a real click lands as Body + "LPattern.Face12" (ChatGPT C13-03): any instance of the
            # part under the pointer is the one to skip
            point = App.Vector(*pnt)
            QtCore.QTimer.singleShot(0, lambda: self._skip_at(point))
            return
        QtCore.QTimer.singleShot(0, lambda: self._picked(obj, sub))

    def _picked(self, obj, sub):
        if self._gone():
            return              # the page closed before the pick came through
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("patternpm.py:642", _fw_err)
        self._add(obj, sub)
        self.update()

    def _focus_value(self, key):
        ""

        box = self.boxes.get(key) if hasattr(self, "boxes") else None
        if box is None:
            return
        def go():
            try:
                if current() is not self or self._gone():
                    return
                w = box.value if not box.value.isReadOnly() else box.count
                if w.isVisible() and w.isEnabled():
                    w.setFocus(QtCore.Qt.OtherFocusReason)
                    w.selectAll()
            except Exception as _fw_err:
                _fw_log("patternpm.py:659", _fw_err)
        QtCore.QTimer.singleShot(0, go)

    def _skip_at(self, point):
        """The instance under a click in the graphics area: skipped, or back if it was."""
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("patternpm.py:667", _fw_err)
        from . import asmincontext
        index = self.instance_at(asmincontext.body_frame(self.body).inverse().multVec(point))
        if index is None or index == (1, 1):
            return
        self._skip_toggle(index)

    def _skip_toggle(self, index):
        """A click on an instance or on its skip dot: skipped, or back if it was."""
        if self._gone():
            return
        if index in self.skip:
            self.skip.discard(index)
        else:
            self.skip.add(index)
        self.update()

    def sites(self):
        """[(index, placement)] of every instance but the seed, skipped ones too (the skip dots)."""
        return []

    def _dot_sites(self):
        centre = self.seed_centre()
        from . import asmincontext
        frame = asmincontext.body_frame(self.body)
        return [(ij, frame.multVec(pl.multVec(centre)), ij in self.skip) for ij, pl in self.sites()]

    def set_option(self, what, on):
        setattr(self, what, on)
        self.update()

    def _part_shape(self):
        """The part before the pattern (the solids a Bodies pick is found on)."""
        p = self.pattern
        shape_of = p.BaseFeature if p is not None and getattr(p, "BaseFeature", None) is not None else self.body.Tip
        return shape_of.Shape if shape_of is not None else self.body.Shape

    def _solid_of(self, obj, sub):
        from .patternscope import body_of
        try:
            element = obj.Shape.getElement(sub)
            solids = self._part_shape().Solids
        except Exception:
            return None
        return body_of(solids, element)

    def _add_solid(self, obj, sub):
        ""



        if obj is self.pattern or _body_of(obj) is not self.body:
            return False
        i = self._solid_of(obj, sub)
        if i is None:
            return False
        if self.whole:                  # a pattern of an older file, "Whole shape": its one row goes
            self.whole = False
            return True
        same = [x for x in self.solids if self._solid_of(*x) == i]
        if same:
            self.solids.remove(same[0])
        else:
            self.solids.append((obj, sub))
        return True

    def _add_body(self):
        """The Body picked in the tree: every solid of the part, or none when the box holds some.

        Copies of a body stay bodies of their own, as in SOLIDWORKS, also in a part with one body. FreeCAD's
        "Whole shape" melts them into the part, so only a pattern saved that way still has it."""
        if self.whole or self.solids:
            self.whole, self.solids = False, []
            return
        p = self.pattern
        source = p.BaseFeature if p is not None and getattr(p, "BaseFeature", None) is not None else self.body.Tip
        if source is None:
            return
        faces = source.Shape.Faces
        for solid in source.Shape.Solids:
            first = solid.Faces[0]
            n = next((k for k, face in enumerate(faces) if face.isSame(first)), None)
            if n is not None:
                self.solids.append((source, "Face%d" % (n + 1)))

    def _source_names(self):
        """The names of the bodies the pattern starts from, in the order of _part_shape().Solids."""
        try:
            from . import multibody
            p = self.pattern
            source = p.BaseFeature if p is not None and getattr(p, "BaseFeature", None) is not None else self.body.Tip
            chain = multibody._chain(self.body)
            chain = chain[:chain.index(source) + 1]
            return [n.replace("\u200b", "") for n in multibody._history_names(chain, source.Shape.Solids)]
        except Exception as error:
            _fw_log("patternpm.py:body names", error)
            return []

    def _solid_names(self):
        if self.whole:
            return self._source_names() or [self.body.Label]
        names, out = self._source_names(), []
        for o, sub in self.solids:
            i = self._solid_of(o, sub)
            out.append(names[i] if i is not None and i < len(names) else "%s@%s" % (sub, o.Label))
        return out

    def _begin_pattern(self, title=None):
        if not self.opened:
            title = title or self.TITLE
            previous = App.getActiveTransaction()
            self.doc.openTransaction(title)
            self.opened = True
            step = App.getActiveTransaction()
            if step and step != previous and step[0] == title:
                self._own_step = step

    def _add(self, obj, sub):
        obj, sub = refplane.resolve(obj, sub or "")
        if self.pattern is not None and sub:
            found = mirrorpm.element_before(self.pattern, self.body, obj, sub)
            if found is None and (self.active in ("faces", "bodies", "upto1", "upto2", "seedref1", "seedref2")
                                  or not sub.startswith("Face")):
                mirrorpm.copy_only()
                return
            obj, sub = found or (obj, sub)
        if sub and obj.TypeId == "Part::FeaturePython":
            from . import sketchcenterlines
            if sketchcenterlines.is_companion(obj) and (
                    self.active in self.dirs or self.active in ("upto1", "upto2", "seedref1", "seedref2")
                    or (sub.startswith("Edge") and self.dirs["dir1"]["ref"] is None)):
                # Include the hidden reference in Cancel and Undo, and put
                # endpoint picks in the same body coordinates as the line.
                self._begin_pattern()
                obj, sub = _in_frame(self.body, obj, sub)
        if self.active == "bodies" and sub and obj.TypeId != "PartDesign::Body":
            self._add_solid(obj, sub)
            return
        if self.active in ("upto1", "upto2") and sub:
            d = self.dirs[self.active.replace("upto", "dir")]
            d["upto_ref"] = None if d.get("upto_ref") == (obj, sub) else (obj, sub)
            return
        if self.active in ("seedref1", "seedref2") and (sub.startswith("Vertex") or sub.startswith("Edge")):
            d = self.dirs[self.active.replace("seedref", "dir")]
            d["seed_ref"] = None if d.get("seed_ref") == (obj, sub) else (obj, sub)
            return
        if self.active == "faces" and sub.startswith("Face"):
            # (no feature made it: a face of an imported part)
            if self.pattern is not None and mirrorpm.feature_of_face(self.body, obj, sub) is self.pattern:
                return
            if (obj, sub) in self.faces:
                self.faces.remove((obj, sub))
            else:
                self.faces.append((obj, sub))
                self.whole = False
            self.features = [f for f in self.features if f not in [mirrorpm.feature_of_face(self.body, o, s) for o, s in self.faces]]
            return
        if obj.TypeId == "PartDesign::Body":
            if obj is self.body:
                self._add_body()
            return
        from . import refpattern
        if self.active == "features" and refpattern.is_datum(obj) and _body_of(obj) is self.body and \
                not (self.pattern is not None and obj in (getattr(self.pattern, refpattern.COPIES, None) or [])):

            seeds = self._ref_seeds()
            if obj in seeds:
                seeds.remove(obj)
            else:
                seeds.append(obj)
            return
        if self.active in self.dirs:
            ref = _usable(self.body, self.direction_of(obj, sub), self.pattern)
            if ref is not None:
                d = self.dirs[self.active]
                d.pop("rim", None)
                d["ref"] = None if d["ref"] == ref else ref
                d["shown"] = _picked_name(self.body, obj, sub) if d["ref"] is not None else None
                if d["ref"] is not None:
                    if self.CIRCULAR:
                        self._orient_pick(d, obj, sub)
                    d["use"] = True
                    if self.active == "dir2" and d["count"] < 2:
                        d["count"] = 2
                    self._focus_value(self.active)   # pkg108: the keyboard goes to the spacing / angle
                    self.active = "features"
                return
            if sub:
                # pkg108: a face or edge that is no direction (a flat face as a circular pattern's

                # through and put the face's feature into Features to Pattern
                try:
                    Gui.getMainWindow().statusBar().showMessage(
                        "Select an axis, a round edge or a round face for the pattern" if self.CIRCULAR
                        else "Select an edge, axis, face or dimension for the direction", 4000)
                except Exception as _fw_err:
                    _fw_log("patternpm.py:740", _fw_err)
                return
        if sub.startswith("Edge") or obj.TypeId in ("App::Line", "PartDesign::Line") or \
                (self.dirs["dir1"]["ref"] is None and sub):
            ref = _usable(self.body, self.direction_of(obj, sub), self.pattern)
            if ref is not None and self.dirs["dir1"]["ref"] is None:
                self.dirs["dir1"]["ref"] = ref
                if self.CIRCULAR:
                    self._orient_pick(self.dirs["dir1"], obj, sub)
                self.dirs["dir1"]["shown"] = _picked_name(self.body, obj, sub)
                self._focus_value("dir1")
                self.active = "features"
                return
            if sub.startswith("Edge") or not sub.startswith("Face"):
                return
        feature = mirrorpm.picked_feature(self.body, obj, sub, self.pattern)
        if feature is None:
            return
        if feature in self.features:
            self.features.remove(feature)
        else:
            self.features.append(feature)
            self.whole = False
        self.active = "features"

    def remove_item(self, key, row):
        ""
        if key in self.dirs:
            self.dirs[key]["ref"] = None
            self.dirs[key]["shown"] = None
            self.dirs[key].pop("rim", None)
            self.active = key
        elif key in ("upto1", "upto2"):
            self.dirs[key.replace("upto", "dir")]["upto_ref"] = None
        elif key in ("seedref1", "seedref2"):
            self.dirs[key.replace("seedref", "dir")]["seed_ref"] = None
        elif key == "features" and 0 <= row < len(self.features):
            self.features.pop(row)
        elif key == "features" and 0 <= row - len(self.features) < len(self._ref_seeds()):
            self._ref_seeds().pop(row - len(self.features))
        elif key == "faces" and 0 <= row < len(self.faces):
            self.faces.pop(row)
        elif key == "bodies":
            if self.whole:
                self.whole = False
            elif 0 <= row < len(self.solids):
                self.solids.pop(row)
        elif key == "skip":
            skips = sorted(self.skip)
            if 0 <= row < len(skips):
                self.skip.discard(skips[row])
        self.update()

    def clear_items(self, key):
        """Clear Selections in a box."""
        if key in self.dirs:
            self.dirs[key]["ref"] = None
            self.dirs[key]["shown"] = None
            self.dirs[key].pop("rim", None)
            self.active = key
        elif key in ("upto1", "upto2"):
            self.dirs[key.replace("upto", "dir")]["upto_ref"] = None
        elif key in ("seedref1", "seedref2"):
            self.dirs[key.replace("seedref", "dir")]["seed_ref"] = None
        elif key == "features":
            self.features = []
            self.ref_seeds = []
        elif key == "faces":
            self.faces = []
        elif key == "bodies":
            self.whole = False
            self.solids = []
        elif key == "skip":
            self.skip = set()
        self.update()

    # --- the box edits
    def set_value(self, key, what, value):
        self.dirs[key][what] = value
        if what == "upto" and value and self.dirs[key].get("upto_ref") is None:
            self.active = "upto" + key[-1]
        elif what == "ref_from" and value and self.dirs[key].get("seed_ref") is None:
            self.active = "seedref" + key[-1]
        elif what == "symmetric" and not value and not self.CIRCULAR and self.dirs[key]["ref"] is None:
            self.dirs[key]["use"] = False       # Direction 2 is empty again: Direction 1 alone
        self.update()

    def set_use(self, key, on):
        self.dirs[key]["use"] = on
        if on:
            self.active = key
        self.update()

    # --- the pattern
    def _all_features(self):
        """Every feature of the body, its patterns and mirrors too."""
        solid = mirrorpm.features_of(self.body)
        return [f for f in self.body.Group if f in solid or mirrorpm.is_pattern(f, self.body)]

    def seeds(self):
        """The features patterned: Features to Pattern plus the features of Faces to Pattern."""
        out = list(self.features)
        for obj, sub in self.faces:
            f = mirrorpm.feature_of_face(self.body, obj, sub)
            if f is not None and f not in out:
                out.append(f)
        return out

    def missing(self):
        if self.dirs["dir1"]["ref"] is None:
            return self.ASK_DIRECTION
        for key, d in self.dirs.items():
            if d["use"] and d.get("upto") and d.get("upto_ref") is None:
                return "Select the vertex, edge or face the %s instances reach." % key.replace("dir", "Direction ")
            if d["use"] and d.get("upto") and d.get("ref_from") and d.get("seed_ref") is None:
                return "Select the seed vertex or edge the %s reach is measured from." % key.replace("dir", "Direction ")
        if not self.seeds() and not self.whole and not self._ref_seeds() and not self.solids and not self.faces:
            return "Select the features or the body to pattern."
        if self.vary and self.geometry:
            return "A pattern with variant sketch option is not suitable for geometry pattern."
        return mirrorpm.open_faces(self.faces)

    def _ref_seeds(self):
        if self.ref_seeds is None:
            from . import refpattern
            p = getattr(self, "edited", None) or self.pattern
            self.ref_seeds = list(getattr(p, refpattern.SEEDS, None) or []) if p is not None else []
        return self.ref_seeds

    def needs_own(self):
        ""
        # Switching a marked feature to a stock pattern would discard its spacing convention.
        edited = getattr(self, "edited", None)
        if not self.CIRCULAR and edited is not None and getattr(edited, "FwVaryFirstGap", False) is True:
            return True
        if self.vary or getattr(self, "instances_vary", {}).get("on"):
            return True
        if self.skip and not (native_skip_on() or getattr(self, "_skips_native", False)):
            return True             # FreeCAD 26.3 skips on its own pattern (write_native_skip)
        if getattr(self, "stock_failed", False):
            return True             # FreeCAD's pattern failed on these seeds (a lofted blade: "Null shape")
        if not self.seeds() and not self.whole and self._ref_seeds():
            return True
        if any(d["use"] and d.get("upto") for d in self.dirs.values()):
            return True             # Up to reference with its offset and seed reference (features/103)
        if self.faces:
            return True             # Faces to Pattern: the faces closed off into the seed (patterns._face_seeds)
        if self.solids:
            return True
        if any(patterns.is_dressup(f) for f in patterns.with_own_ends(mirrorpm.originals(self.seeds()))):
            return True             # a fillet in the list: FreeCAD copies its whole part (the hub was lost)
        if any(patterns.stock_misses(f) for f in self.seeds()):
            return True             # nor a pattern, a mirror or a Selected Contours / From Offset seed
        if self.CIRCULAR and self.dirs["dir2"]["use"]:
            return True
        if not self.CIRCULAR and any(d["use"] and d["ref"] is not None and _round_pick(*d["ref"]) for d in self.dirs.values()):
            return True             # FreeCAD's pattern takes only a straight edge or a flat face as its direction
        if self.dirs.get("dir2", {}).get("use") and (self.dirs["dir2"].get("seed") or self.dirs["dir2"].get("symmetric")
                                                      or self.CIRCULAR):
            return True
        if not self.geometry and any(str(getattr(f, "Type", "")) in UP_TO_KINDS for f in self.seeds()):
            return True
        return False

    def _linked_rims(self):
        """Keep the native owner of imported rim references for the whole edit."""
        p = getattr(self, "edited", None)
        if self.CIRCULAR or p is None or p.TypeId != self.TYPE:
            return ()
        if not hasattr(self, "_rim_profiles"):
            self._rim_profiles = tuple(sk for sk in self.body.Group
                                       if sk.TypeId == "Sketcher::SketchObject"
                                       and getattr(sk, "FwRimPattern", None) == p)
        return self._rim_profiles

    def _owns_rim_edit(self):
        step = getattr(self, "_own_step", None)
        # FreeCAD creates the document undo record lazily on the first write.
        from . import asmincontext
        return bool(step and step == App.getActiveTransaction() and asmincontext.in_front(self.doc))

    def _rim_spacing(self, profiles):
        """Through-all seeds normally switch pattern type. That breaks linked rims."""
        from math import isfinite
        from swfiles import rim_link
        p = self.edited
        if self.pattern != p or not self._owns_rim_edit():
            raise RuntimeError("The pattern edit changed. Cancel and reopen the pattern.")
        d = self.dirs["dir1"]
        second = self.dirs["dir2"]
        axis, subs = p.Direction
        if (p.Mode != "Extent" or p.ExpressionEngine or p.Reversed or p.Direction2
                or p.SuppressedIndices or not d["use"] or d["reverse"] or d["upto"]
                or d["ref"] != (axis, "") or any(subs) or d["count"] != p.Occurrences
                or second["use"] or second.get("symmetric") or self.whole
                or self.features != patterns.without_options(p.Originals) or self.faces or self.solids
                or self.vary or self.skip or self.geometry or not self.propagate
                or getattr(self, "instances_vary", {}).get("on") or self._ref_seeds()
                or (self.scope_page is not None and self.scope_some.isChecked())):
            raise RuntimeError("This pattern has linked sketch references. Change only Direction 1 spacing.")
        spacing = float(d["value"])
        if not isfinite(spacing) or spacing <= 0:
            raise RuntimeError("Enter a positive spacing.")
        for sk in profiles:
            if sk.FwRimPattern != p or rim_link.reason(sk):
                raise RuntimeError("Spacing was not applied. Repair the pattern reference in %s first." % sk.Label)
            if spacing <= 2 * sk.Geometry[0].Radius:
                raise RuntimeError("Set the spacing larger than the hole diameter.")
        return spacing * (p.Occurrences - 1)

    def _update_rim_spacing(self, profiles):
        self.ok = False
        try:
            length = self._rim_spacing(profiles)
            p = self.edited
            old = p.Length.Value
            if abs(old - length) > 1e-8:
                try:
                    p.Length = length
                    self.doc.recompute()
                    if self._gone() or not self._owns_rim_edit():
                        return
                    self._rim_spacing(profiles)
                    if (abs(p.Length.Value - length) > 1e-8 or not self.body.isValid()
                            or not self.body.Tip.isValid() or self.body.Shape.isNull()):
                        raise RuntimeError("The edited pattern could not rebuild its dependent features.")
                except Exception:
                    if self._owns_rim_edit():
                        p.Length = old
                        self.doc.recompute()
                    raise
            self.ok = True
            text = ""
        except Exception as error:
            text = str(error) or "Cannot verify the linked pattern."
        if not self._gone():
            self.message.setTextFormat(QtCore.Qt.PlainText)
            self.message.setText(text)
            # The linked-edit warning appears on a light background in both themes.
            self.message.setStyleSheet("" if self.ok else "color: #8c1414; background-color: #fff3bf;")
            self._show()

    def wanted_type(self):
        edited = getattr(self, "edited", None)
        if edited is not None and edited.TypeId == self.OWN.type:
            return self.OWN.type        # FreeCAD closes the page of a feature swapped while it is in edit
        return self.OWN.type if self.needs_own() else self.TYPE

    def _make(self):
        wanted = self.wanted_type()
        if self.pattern is not None and self.pattern.TypeId != wanted:
            self._drop_scope()
            if getattr(self, "edited", None) is self.pattern:
                # editing an accepted pattern: the feature changes kind in place (C13-03/04)
                self.pattern = self.edited = patterns.replace_feature(self.body, self.pattern, wanted, self.OWN, self.NAME)
            else:
                self._drop()
        if self.pattern is None:
            self._begin_pattern()
            self.before = self.body.Tip
            self.pattern = self.body.newObject(wanted, self.NAME)
            if wanted == self.OWN.type:
                sf.Feature(self.pattern, self.OWN)
                if self.pattern.ViewObject is not None:
                    sf.View(self.pattern.ViewObject)
                from . import naming
                self.pattern.Label = naming.next_label(self.doc, self.NAME)
            if self.body.Tip is not self.pattern:
                self.body.Tip = self.pattern
            try:        # it has no shape before the rebuild, which draws the view meanwhile: the part stays (_preview)
                self.pattern.ViewObject.Visibility = self.before is None
                if self.before is not None:
                    self.before.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("patternpm.py:906", _fw_err)
        return self.pattern

    def _drop(self):
        if self.pattern is not None:
            self._drop_scope()
            name = self.pattern.Name
            self.body.removeObject(self.pattern)
            self.doc.removeObject(name)
            self.pattern = None
            if self.before is not None and self.before in self.body.Group:
                self.body.Tip = self.before
                try:
                    self.before.ViewObject.Visibility = True
                except Exception as _fw_err:
                    _fw_log("patternpm.py:920", _fw_err)

    def _native_skip_load(self):
        """Edit Feature on FreeCAD 26.3's own pattern: its skipped instances come back (once)."""
        e = getattr(self, "edited", None)
        if e is None or getattr(self, "_native_skip_loaded", False):
            return
        self._native_skip_loaded = True
        if e.TypeId == self.TYPE and not self.skip:
            self.skip = read_native_skip(e, self.CIRCULAR)
            self._skips_native = bool(self.skip)        # it stays FreeCAD's own pattern, with its own skipped instances

    def update(self):
        if self._gone():
            return
        # A previous partial result cannot be accepted while Full preview
        # is rebuilding, even if a nested event loop delivers a second click.
        if getattr(self, "_pending_cut", False):
            self.ok = False
        self._pending_cut = False
        try:
            self._native_skip_load()
        except Exception as _fw_err:
            _fw_log("patternpm.py:native skip load", _fw_err)
        profiles = self._linked_rims()
        if profiles:
            self._update_rim_spacing(profiles)
            return
        missing = self.missing()
        if missing:
            self._drop()
            self.doc.recompute()
            if self._gone():            # closed while it rebuilt (features-420)
                return
            mirrorpm.no_prompt(self.message, missing)
            try:
                Gui.getMainWindow().statusBar().showMessage(missing, 0)
            except Exception as _fw_err:
                _fw_log("patternpm.py:931", _fw_err)
            self.ok = False
        else:
            p = self._make()
            try:
                try:
                    self._dimension_refs(p)
                except Exception as error:
                    _fw_log("patternpm.py:dimension labels", error)
                self._up_to_spacing()
                if self.CIRCULAR:
                    self._validate_angles()
                seeds = self.seeds()
                if p.TypeId == self.OWN.type:
                    own = self.features if self.faces else seeds
                    patterns.take_features(p, [f for f in (self._all_features() if self.whole else mirrorpm.originals(own))
                                               if f is not p])
                    patterns.take_faces(p, self.faces)
                    self._keep_faces()
                    if "Bodies" in p.PropertiesList:
                        p.Bodies = [(o, [sub]) for o, sub in self.solids]
                    self.set_own(p)
                    configedits.keep(p)
                    self._read_reach(p)
                    if self._partial_grid(p):
                        self.message.clear()
                        self.message.setStyleSheet("")
                        self.ok = True
                        self._show()
                        return
                elif self.whole:
                    p.Originals = []
                    p.TransformMode = "Whole shape"
                else:
                    p.TransformMode = "Features"
                    p.Originals = mirrorpm.originals(seeds)
                if p.TypeId != self.OWN.type:
                    self.set_pattern(p)
                    configedits.keep(p)
                    patterns.keep_options(p, self.geometry, self.propagate)
                    if native_skip_on() or getattr(self, "_skips_native", False):
                        write_native_skip(p, self.skip, self.CIRCULAR)
                from . import refpattern
                if self._ref_seeds() or refpattern.SEEDS in p.PropertiesList:
                    refpattern.set_seeds(p, self._ref_seeds())
                self.doc.recompute()
                if refpattern.SEEDS in p.PropertiesList:
                    refpattern.sync(p)
                bad = "Invalid" in p.State or not p.isValid()
                text = p.getStatusString() if bad else ""
                if bad and p.TypeId != self.OWN.type and not getattr(self, "stock_failed", False):
                    self.stock_failed = True
                    return self.update()
                if not bad:
                    self._colour(p)
                    self._apply_scope(p)
            except Exception as error:
                bad, text = True, str(error)
            if self._gone():            # OK or Cancel came in while the preview rebuilt (features-420)
                return
            from . import lostpicks
            self.message.setText((text or "The pattern could not be made.") if bad else lostpicks.alone_note(p))
            self.message.setStyleSheet(_error_css() if bad else "")
            self.ok = not bad
        self._show()
        self._preview()

    def _dimension_refs(self, pattern):
        """Store only the pick type. Resolve current names from the live sketch
        when editing. Geometry always comes from the binder's selected edge.
        """
        if self.CIRCULAR:
            return
        prop = "FwDimensionDirections"
        saved = list(getattr(pattern, prop, []))
        if getattr(self, "edited", None) is pattern and not getattr(self, "_guides_loaded", False):
            self._guides_loaded = True
            from . import featuredimshow as fd, sketchcenterlines as sc
            for key in saved:
                key, _sep, which = key.partition(":")
                d = self.dirs.get(key)
                if not d or not d["ref"]:
                    continue
                if which:           # a dimension along an axis of the seed's sketch: "Pad:Length", "Sketch:3"
                    owner = self.doc.getObject(which.partition(":")[0])
                    for dim in (fd.sketch_dims(owner) if hasattr(owner, "Constraints") else
                                fd.own_dims(owner) if owner is not None else ()):
                        if self._dim_key(dim) == which and _dim_way(dim) == d["ref"]:
                            d["guide"], d["dim"] = d["ref"], which
                            d["shown"] = self._dim_label(dim)
                    continue
                binder, sub = d["ref"]
                name = getattr(binder, "FwDatumRef", "")
                source = self.doc.getObject(name) if name else None
                if not sc.is_companion(source) or not sub.startswith("Edge"):
                    continue
                geo = source.GeoIds[int(sub[4:]) - 1]
                for dim in fd.sketch_dims(source.Sketch):
                    if fd.guide_line(dim) == geo:
                        d["guide"] = d["ref"]
                        d["shown"] = fd.dim_name(dim) or "D%d@%s" % (dim.index + 1, dim.obj.Label)
                        break
        keys = [k + (":" + d["dim"] if d.get("dim") else "") for k, d in self.dirs.items()
                if d["ref"] and d.get("guide") == d["ref"] and d.get("shown")]
        if keys != saved:
            if prop not in pattern.PropertiesList:
                pattern.addProperty("App::PropertyStringList", prop, "Pattern", "Directions picked by dimension")
                pattern.setEditorMode(prop, 2)
            setattr(pattern, prop, keys)

    @staticmethod
    def _dim_key(dim):
        return "%s:%s" % (dim.obj.Name, dim.prop if dim.index is None else dim.index)

    @staticmethod
    def _dim_label(dim):
        from . import featuredimshow as fd
        return fd.dim_name(dim) or ("D%d@%s" % (dim.index + 1, dim.obj.Label) if dim.index is not None else
                                    "%s@%s" % (dim.prop, dim.obj.Label))

    def _direction_key(self):
        """The direction a clicked dimension gives: as a clicked edge does, Direction 1 while that is empty."""
        return "dir1" if self.active == "features" and self.dirs["dir1"]["ref"] is None else self.active

    def _direction_seed(self):
        """The feature whose dimensions stand in the view while a direction is asked for (SolidWorks: a dimension of the
        feature to pattern is a direction)."""
        from . import featuredimshow as fd
        d = self.dirs.get(self._direction_key())
        if d is None or d["ref"] is not None and d.get("guide") != d["ref"] or self.whole:
            return None
        for f in self.features:
            if f.isDerivedFrom("PartDesign::Feature") and any(_dim_way(dim) is not None for dim in fd.dims_of(f)):
                return f
        return None

    def _guide_overlay(self):
        """Keep the seed's dimensions in this panel after selection clears."""
        from . import featuredimshow as fd
        dims = getattr(self, "_guide_dims", None)
        asked = self._direction_seed() if fd.enabled() and fd._instant3d_on() else None
        if asked is not None:
            if dims is not None:
                if dims.feature == asked.Name:
                    return
                dims.hide()
            self._guide_dims = fd._Shown()
            self._guide_dims.own_run = False
            self._guide_dims.show(asked)
            return
        seed = self.features[0] if len(self.features) == 1 and not self.faces and not self.whole else None
        if seed is not None and (seed.TypeId != "PartDesign::Pocket" or getattr(self, "_no_guides", None) is seed
                                 or not fd.enabled() or not fd._instant3d_on()):
            seed = None
        if seed is not None and (dims is None or dims.feature != seed.Name or not dims.own_run) and (not any(
                sk.getConstruction(i) for sk in fd.profile_sketches(seed) for i in range(sk.GeometryCount)) or not any(
                fd.guide_line(dim) is not None for sk in fd.profile_sketches(seed) for dim in fd.sketch_dims(sk))):
            self._no_guides = seed
            seed = None
        if dims is not None:
            if seed is not None and dims.feature == seed.Name:
                dims.own_run = True
                return
            dims.hide()
            self._guide_dims = None
        if seed is None:
            return
        self._guide_dims = fd._Shown()
        self._guide_dims.own_run = True         # a line of its own is dimensioned: these stay for the whole page
        self._guide_dims.show(seed)

    def _guide_press(self, widget, event):
        dims = getattr(self, "_guide_dims", None)
        from . import asmincontext
        if dims is None or self._direction_key() not in self.dirs or not asmincontext.in_front(self.doc):
            return False
        from . import featuredimshow as fd
        if widget is not dims.view.graphicsView().viewport():
            return False
        x, y, ratio = fd._coin_pos(widget, event)
        dim = fd.dim_at(dims.view, x, y, ratio, dims.dims)
        if dim is None or fd.guide_line(dim) is None and _dim_way(dim) is None:
            return False
        key = self._direction_key()
        QtCore.QTimer.singleShot(0, lambda: self._pick_guide(key, dim))
        return True

    def _pick_guide(self, key, dim):
        """The dimension and the underlying line drive the same native edge."""
        if current() is not self or self._gone() or self._direction_key() != key:
            return
        try:
            from . import featuredimshow as fd, sketchcenterlines as sc
            dims = getattr(self, "_guide_dims", None)
            if dims is None or dim not in dims.dims:
                return
            geo = fd.guide_line(dim)
            if geo is None:
                self._pick_way(key, dim)
                return
            sk = dim.obj
            self._begin_pattern()
            self.active = key
            helper = sc.companion(sk)
            if helper is None:
                helper = sc.make(sk)
                helper.Visibility = bool(sk.Visibility)
            elif "Touched" in helper.State:
                helper.recompute()
            sub = "Edge%d" % (list(helper.GeoIds).index(geo) + 1)
            self._add(helper, sub)
            d = self.dirs[key]
            if d["ref"] is not None:
                d["guide"] = d["ref"]
                d.pop("dim", None)
                d["shown"] = self._dim_label(dim)
            self.update()
        except Exception as error:
            _fw_log("patternpm.py:guide selection", error)

    def _pick_way(self, key, dim):
        """A dimension along an axis of the seed's sketch: the pattern follows that axis."""
        ref = _usable(self.body, _dim_way(dim), self.pattern)
        if ref is None:
            return
        self._begin_pattern()
        d = self.dirs[key]
        d.pop("rim", None)
        if d["ref"] == ref and d.get("dim") == self._dim_key(dim):
            d["ref"] = d["shown"] = None                # clicked again: out
            d.pop("dim", None)
        else:
            d["ref"] = d["guide"] = ref
            d["dim"], d["shown"], d["use"] = self._dim_key(dim), self._dim_label(dim), True
            if key == "dir2" and d["count"] < 2:
                d["count"] = 2
            self._focus_value(key)
            self.active = "features"
        self.update()

    def _show(self):
        if self.CIRCULAR:
            try:
                self._rim_overlay()
            except Exception as error:
                _fw_log("patternpm.py:rim display", error)
        else:
            try:
                self._guide_overlay()
            except Exception as error:
                _fw_log("patternpm.py:guide display", error)
        self.message.setVisible(bool(self.message.text()))
        for key, box in self.boxes.items():
            box.fill(self.dirs[key], self.active == key)
        self.features_box.fill([f.Label for f in self.features] + [f.Label for f in self._ref_seeds()],
                               self.active == "features")
        self.faces_list.clear()
        for obj, sub in self.faces:
            self.faces_list.addItem(_name((obj, sub)))
        pmboxes.mark(self.faces_list, self.active == "faces")
        self.bodies_box.fill(self._solid_names(), self.active == "bodies")
        self.skip_list.clear()
        for ij in sorted(self.skip):
            self.skip_list.addItem(self.skip_name(ij))
        pmboxes.mark(self.skip_list, self.active == "skip")
        for box, value in ((self.vary_box, self.vary), (self.geometry_box, self.geometry), (self.propagate_box, self.propagate)):
            box.blockSignals(True)
            box.setChecked(value)
            box.blockSignals(False)
        self.vary_box.setVisible(self.vary or self._vary_ok())     # not greyed: shown where it can work
        self._scope_shown()
        try:
            self._sync_callouts()
        except Exception as error:
            _fw_log("patternpm.py:direction callout", error)
        dots = getattr(self, "dots", None)
        if dots is not None:
            dots.show(self.active == "skip" and self.ok)

    def _sync_callouts(self):
        self._span = ()
        if not self.CIRCULAR and self.active != "skip" and self.dirs["dir1"]["ref"]:
            try:
                self._span = self._linear_span()
            except Exception as error:
                _fw_log("patternpm.py:preview span", error)
        if not hasattr(self, "_callouts"):
            self._callouts = {}
        for key, d in self.dirs.items():
            c = self._callouts.get(key)
            if not d["use"] or d["ref"] is None or d.get("symmetric") or self.active == "skip":
                if c is not None:
                    self._callouts.pop(key).remove()
                continue
            if c is None or c.panel is None:
                view = Gui.getDocument(self.doc.Name).activeView()
                self._callouts[key] = c = _DirectionCallout(self, key, view)
            c.sync(d)

    def _vary_ok(self):
        ""
        seeds = self.seeds()
        return self.dirs["dir1"]["ref"] is not None and bool(seeds) and \
            all(getattr(f, "Profile", None) is not None for f in seeds)

    def _face_solids(self):
        """What the picked faces close off so far, as _keep_faces found it: the handles in the view ask for it every
        150 ms, also while FreeCAD joins or cuts. A second join inside the first one stands FreeCAD still for good."""
        picks, solids = getattr(self, "_faces_kept", ([], []))
        return solids if picks == self.faces else []

    def _keep_faces(self):
        solids = []
        try:
            if self.faces:
                solids = patterns.faces_solids([obj.Shape.getElement(sub) for obj, sub in self.faces],
                                               patterns.keeps_faces(self.pattern, self.faces), self.faces[0][0].Shape)
        except Exception:
            pass                # not all of them are picked yet
        self._faces_kept = (list(self.faces), solids)

    # --- what the own feature and the extras need
    def seed_centre(self):
        """The middle of what is copied, in Body coordinates. The handles ask for it every 150 ms: it is worked out again
        only when what is copied or the part has changed (seconds each time for a pattern of 27 holes)."""
        feats = mirrorpm.features_of(self.body) if self.whole else self.seeds()
        part = self.before if self.before is not None else self.body
        now = (self.whole, list(self.faces), len(self._face_solids()), part.Shape.hashCode(),
               str(self.body.Placement) if self.before is None else "",
               [(f.Name, f.Shape.hashCode()) for f in feats if f is not self.pattern])
        kept = getattr(self, "_centre_kept", None)
        if kept is None or kept[0] != now:
            kept = self._centre_kept = now, self._seed_centre()
        return App.Vector(kept[1])

    def _seed_centre(self):
        feats = mirrorpm.features_of(self.body) if self.whole else self.features if self.faces else self.seeds()
        shapes = [(solid, False) for solid in self._face_solids()]
        for f in feats:
            if f is not self.pattern:
                shapes.extend((shape, False) for shape, _cut in patterns.tools_of(f))
        # The seed and the pattern math are both in Body coordinates.
        # Body.Shape has already been moved by Body.Placement.
        stock = self.before.Shape if self.before is not None else self.body.Shape
        if self.before is None and not stock.isNull() and not self.body.Placement.isIdentity():
            # FreeCAD 26.3 returns a read-only shape here.
            stock = stock.copy()
            stock.Placement = self.body.Placement.inverse().multiply(stock.Placement)
        if not shapes:
            return stock.BoundBox.Center if not stock.isNull() else App.Vector()
        c = patterns._center(shapes)
        return patterns.seen_center([shape for shape, _cut in shapes], stock, c) if not stock.isNull() else c

    def _ref_point(self, ref):
        shape = refplane.shape_of(*ref)
        if shape.ShapeType == "Vertex":
            return shape.Point
        if shape.ShapeType == "Edge":
            return shape.valueAt(shape.FirstParameter + (shape.LastParameter - shape.FirstParameter) / 2)
        return shape.CenterOfMass

    def _read_reach(self, p):
        ""

        if self.CIRCULAR:
            return
        try:
            base = p.BaseFeature.Shape if getattr(p, "BaseFeature", None) is not None else None
            seeds = patterns._seeds(p, base)
        except Exception:
            return
        for k, key in ((1, "dir1"), (2, "dir2")):
            d = self.dirs[key]
            if not (d["use"] and d.get("upto") and d.get("upto_ref") is not None and d["ref"] is not None):
                continue
            _v, spacing, count = patterns._direction(p, k, seeds, base)
            # Keep the exact reach in the preview. The spin box rounds only for display.
            d["value"] = spacing if self._increment_first(k) and self.instances_vary["on"] else round(spacing, 3)
            d["count"] = int(count)

    def _up_to_spacing(self):
        """Up to reference: the spacing that puts the last instance at the reference."""
        if self.needs_own():
            return
        for key, d in self.dirs.items():
            if not (d["use"] and d.get("upto") and d.get("upto_ref") is not None and d["ref"] is not None):
                continue
            direction = patterns.direction_of(*d["ref"])
            if d["reverse"]:
                direction = direction * -1
            reach = (self._ref_point(d["upto_ref"]) - self.seed_centre()).dot(direction)
            if reach <= 0:
                raise RuntimeError("The reference is not in the %s direction." % key.replace("dir", "Direction "))
            if d["count"] > 1:
                d["value"] = round(reach / (d["count"] - 1), 3)

    def _colour(self, p):
        """Propagate visual properties: the copies take the seed features' colour."""
        try:
            seeds = [f for f in self.seeds() if f is not p]
            vobj = p.ViewObject
            if vobj is None:
                return
            if not self.propagate or not seeds:
                vobj.ShapeAppearance = [vobj.ShapeAppearance[0]]
                return
            seed_app = seeds[0].ViewObject.ShapeAppearance
            base_app = vobj.ShapeAppearance[0]
            colour = seed_app[0]
            if tuple(colour.DiffuseColor) == tuple(base_app.DiffuseColor):
                vobj.ShapeAppearance = [base_app]
                return
            boxes = []
            tools = [shape for f in seeds for shape, _cut in patterns.tools_of(f)]
            for placement in self.placements():
                for shape in tools:
                    shape = shape.copy()
                    shape.Placement = placement.multiply(shape.Placement)
                    box = shape.BoundBox
                    box.enlarge(1e-3)
                    boxes.append(box)
            apps = []
            for face in p.Shape.Faces:
                c = face.CenterOfMass
                apps.append(colour if any(b.isInside(c) for b in boxes) else base_app)
            vobj.ShapeAppearance = apps
        except Exception as _fw_err:
            _fw_log("patternpm.py:1085", _fw_err)

    # --- check and cross
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _partial_grid(self, p):
        """A large new round cut can show its tool rims without rebuilding
        a hidden result for each keystroke. Full preview and OK must still
        run the ordinary recompute and validity checks before using it.
        """
        b = self.before
        if (self.CIRCULAR or getattr(self, "_building_cut", False)
                or getattr(self, "edited", None) is not None
                or self.scope_page is not None or self._ref_seeds()
                or not self.partial_preview.isChecked()
                or b is None or p.BaseFeature is not b or self.body.Tip is not p
                or b.TypeId != "PartDesign::Pocket" or str(b.Type) != "Length"
                or self.features != [b] or self.faces or self.whole or self.solids
                or self.vary or self.instances_vary.get("on") or self.skip
                or self.active == "skip" or self.modified or self.dir2().get("seed")):
            return False
        count = self.dirs["dir1"]["count"]
        if p.UseDirection2:
            count *= self.dir2()["count"]
        # A 9 x 4 tray already spends a quarter second per edit building
        # an invisible solid. Keep the eager path for small patterns.
        if count < 32:
            return False
        # Use exact pitch, including the last instance of a fractional span.
        base = b.Shape
        grid = patterns._linear_grid(p, patterns._seeds(p, base), base)
        if not self._cut_preview(self.ghost, b, (move for _, _, move in grid)):
            return False
        p.ViewObject.Visibility = False
        b.ViewObject.Visibility = True
        self._pending_cut = True
        return True

    @staticmethod
    def _pocket_rims(base, circle):
        """Closed edges belonging to the actual seed wall in the body."""
        import Part
        axis = base.Placement.Rotation.multVec(circle.Axis)
        origin = base.Placement.multVec(circle.Location)
        for face in base.Shape.Faces:
            if not isinstance(face.Surface, Part.Cylinder):
                continue
            rims = []
            for edge in face.Edges:
                if not edge.isClosed():
                    continue
                curve = edge.Curve
                if (isinstance(curve, Part.Circle) and abs(curve.Radius - circle.Radius) < 1.e-6
                        and (curve.Location - origin).cross(axis).Length < 1.e-5
                        and curve.Axis.cross(axis).Length < 1.e-6):
                    rims.append(edge)
            if len(rims) == 2:
                return rims
        return []

    def _cut_preview(self, ghost, base, moves=None):
        """Draw copies of a circular pocket in the existing unpickable overlay.

        Result minus base has no faces for a cut. Repeat the two tool rims
        instead, including overlapping instances in a close-spaced pattern.
        Only rigid copies of a single round cutting tool qualify here.
        """
        if (base.TypeId != "PartDesign::Pocket" or self.features != [base]
                or self.faces or self.whole or self.solids or self.vary
                or getattr(self, "instances_vary", {}).get("on") or ghost.root is None):
            return False
        try:
            import Part
            from pivy import coin
            tool = base.AddSubShape
            if tool.isNull() or tool.countElement("Face") != 3:
                return False
            rims = [e for e in tool.Edges if e.isClosed() and isinstance(e.Curve, Part.Circle)]
            if (len(rims) != 2 or not any(isinstance(f.Surface, Part.Cylinder) for f in tool.Faces)):
                return False
            # One line set for all instances. The depth bias keeps coplanar
            # circles readable while the original solid occludes the far rim.
            placement = base.Placement
            if self.CIRCULAR:
                # A Through All tool extends far beyond the part. The wall
                # of the seed pocket has the actual entry and exit rims.
                rims = self._pocket_rims(base, rims[0].Curve)
                if not rims:
                    return False
                placement = App.Placement()  # already in body coordinates
            loops = [edge.discretize(Number=65) for edge in rims]
            frame = self.body.Placement
            parent = self.body.getParentGeoFeatureGroup()
            while parent is not None:
                frame = parent.Placement.multiply(frame)
                parent = parent.getParentGeoFeatureGroup()
            points, lengths = [], []
            for move in self.placements() if moves is None else moves:
                matrix = frame.multiply(move).multiply(placement).toMatrix()
                for loop in loops:
                    points.extend(tuple(matrix.multVec(v)) for v in loop)
                    lengths.append(len(loop))
            if not lengths:
                return False
            node = coin.SoSeparator()
            node.setName("FWPatternCutRims")
            color = coin.SoBaseColor()
            color.rgb.setValue(1.0, 0.91, 0.08)
            style = coin.SoDrawStyle()
            style.lineWidth = 1.5 * Gui.getMainWindow().devicePixelRatioF()
            depth = coin.SoDepthBuffer()
            depth.range.setValue(0.0, 0.9999)
            if self.CIRCULAR:
                depth.function.setValue(coin.SoDepthBuffer.ALWAYS)
                depth.write = False
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(points), points)
            lines = coin.SoLineSet()
            lines.numVertices.setValues(0, len(lengths), lengths)
            for child in (color, style, depth, coords, lines):
                node.addChild(child)
            ghost.show([])
            ghost.body.addChild(node)
            return True
        except Exception as error:
            _fw_log("patternpm.py:round cut preview", error)
            return False

    def _preview(self):
        """Partial preview: the part as it was, the copies drawn as a ghost; Full: the result (pkg123)."""
        g = getattr(self, "ghost", None)
        if g is None:
            return
        if getattr(self, "_pending_cut", False) and not self.partial_preview.isChecked():
            self.update()
            return
        p, b = self.pattern, self.before
        try:
            if (self.CIRCULAR and p is not None and self.ok and b is not None
                    and self._cut_preview(g, b)):
                p.ViewObject.Visibility = False
                b.ViewObject.Visibility = True
                return
            if p is None or not self.ok or not self.partial_preview.isChecked() or b is None:
                g.show([])
                if p is not None:
                    # An invalid reference can leave the preview empty or
                    # holding stale geometry. Keep the seed available to pick.
                    show_seed = not self.ok and b is not None
                    p.ViewObject.Visibility = not show_seed
                    if b is not None:
                        b.ViewObject.Visibility = show_seed
                return
            if self.CIRCULAR or not self._cut_preview(g, b):
                self._copies_preview(g, p, b)
            p.ViewObject.Visibility = False
            b.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("patternpm.py:1110", _fw_err)
        finally:
            from . import patternpreview
            patternpreview.on_page(p)

    def _copies_preview(self, g, p, b):
        """What the copies add, see-through, and the edges of what they take away. A cut adds nothing: only the
        round ones had a preview, any other cut pattern showed the part as it was."""
        seeds = self.seeds()
        cuts = [cut for f in seeds for _shape, cut in patterns.tools_of(f)]
        if self.faces:
            cuts = [cut for f in self.features for _shape, cut in patterns.tools_of(f)]
            cuts += [cut for _shape, cut in patterns._face_seeds(p, b.Shape)]
        shapes, paths = [], []
        from . import asmincontext
        frame = asmincontext.body_frame(self.body)
        moved = self._moved_bodies(b)
        if moved:
            g.show(moved, own=True)
            return
        if not cuts or not all(cuts) or self.solids or self.whole:
            extra = p.Shape.cut(b.Shape)
            if not extra.isNull():
                extra.Placement = frame.multiply(extra.Placement)
                shapes.append(extra)
        if any(cuts) or self.whole:
            for edge in b.Shape.cut(p.Shape).Edges:
                try:
                    straight = edge.Curve.TypeId == "Part::GeomLine"
                    paths.append([v.Point for v in edge.Vertexes] if straight and len(edge.Vertexes) == 2 else
                                 edge.discretize(Number=33))
                except Exception as error:
                    _fw_log("patternpm.py:preview edge", error)
        g.show(shapes)
        if paths and g.root is not None:
            g.body.addChild(_guide_lines("FWPatternCutEdges", frame, paths, (1.0, 0.91, 0.08), 1.5))

    def _moved_bodies(self, b):
        """The copies of a pattern that copies bodies only, where the view shows them: the bodies moved, without
        the two cuts of the whole part that find what features add (3 s each on a part of 270 faces).

        The bodies are copied once and moved in compounds, which share their triangles, so a body is meshed once
        and not again for every copy or every change of the page."""
        import Part
        if self.whole:
            picked = [0]
            solids = [b.Shape]
        elif self.solids and not (self.seeds() or self.faces or self._ref_seeds() or self.vary):
            solids = b.Shape.Solids
            picked = [self._solid_of(o, sub) for o, sub in self.solids]
            picked = [i for i in dict.fromkeys(picked) if i is not None and i < len(solids)]
        else:
            return []
        shape, kept, bodies = getattr(self, "_moved_kept", (None, None, []))
        if kept != picked or not b.Shape.isSame(shape):
            bodies = [solids[i].copy() for i in picked]
            self._moved_kept = (b.Shape, picked, bodies)
        from . import asmincontext
        frame, out = asmincontext.body_frame(self.body), []
        for key, move in self.sites():
            if key not in self.skip:
                for body in bodies:
                    copy = Part.makeCompound([body])
                    copy.Placement = frame.multiply(move)
                    out.append(copy)
        return out

    def _page_destroyed(self, *args):
        # Gui.Control.closeDialog can remove the page without OK or Cancel.
        # Let Qt finish destruction before changing a document or its views.
        if not getattr(self, "_finished", False):
            QtCore.QTimer.singleShot(0, self._abandoned)

    def _abandoned(self):
        if getattr(self, "_finished", False):
            return
        self._finished = True
        try:
            step = getattr(self, "_own_step", None)
            if (step and current() in (None, self) and self.doc in App.listDocuments().values()
                    and self.doc.HasPendingTransaction and step == App.getActiveTransaction()):
                self._rollback()
        except Exception as error:
            _fw_log("patternpm.py:abandoned pattern", error)
        finally:
            self._close(external=True)

    def _close(self, external=False):
        from . import quickpattern, teardown
        shown = [o for o in (self.pattern, self.before) if teardown.alive(o)]
        with quickpattern.meshing(self.doc if shown else None, *shown):     # the finished pattern is meshed when it is shown
            self._closing(external)

    def _closing(self, external):
        global _current
        self._finished = True
        if external:
            self.ok = self.opened = self._pending_cut = False
        if _current is self:
            _current = None
        for c in getattr(self, "_callouts", {}).values():
            c.remove()
        self._callouts = {}
        if getattr(self, "_guide_dims", None) is not None:
            self._guide_dims.hide()
            self._guide_dims = None
        try:
            self.ghost.remove()
        except Exception as _fw_err:
            _fw_log("patternpm.py:1118", _fw_err)
        from . import patternpreview
        patternpreview.on_page(None)
        try:
            self.dots.remove()
        except Exception as _fw_err:
            _fw_log("patternpm.py:dots", _fw_err)
        try:
            from . import teardown
            if not external and teardown.alive(self.pattern) and self.pattern.ViewObject is not None:
                self.pattern.ViewObject.Visibility = True
                if self.before is not None:
                    self.before.ViewObject.Visibility = False
                from . import multibody
                helper = multibody.helper_of(self.pattern)
                if helper is not None and self.body.Tip is helper:      # Feature Scope: its step shows the part
                    self.pattern.ViewObject.Visibility = False
                    helper.ViewObject.Visibility = True
                from swfiles.native_pattern_mirror import is_pattern_mirror
                tip = self.body.Tip
                if getattr(self, "_rim_profiles", ()) and tip is not None and tip != self.pattern:
                    self.pattern.ViewObject.Visibility = False
                    tip.ViewObject.Visibility = True
                if (getattr(self, "edited", None) == self.pattern and is_pattern_mirror(tip)
                        and tip.BaseFeature == self.pattern):
                    # End editing at the downstream Mirror. Leaving its source displayed
                    # hides the mirrored cuts and persists the wrong feature visibility.
                    self.pattern.ViewObject.Visibility = False
                    tip.ViewObject.Visibility = True
                if (getattr(self, "edited", None) == self.pattern and tip is not None
                        and tip != self.pattern and tip.isDerivedFrom("PartDesign::Feature")):
                    # Edit Feature on an earlier step: the page showed that step, OK goes back to the finished part.
                    self.pattern.ViewObject.Visibility = False
                    tip.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("patternpm.py:1125", _fw_err)
        for w in self._views:
            try:
                w.removeEventFilter(self._esc)
            except Exception as _fw_err:
                _fw_log("patternpm.py:1130", _fw_err)
        self._views = []
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("patternpm.py:1135", _fw_err)
        if not external:
            Gui.Control.closeDialog()

    def accept(self):
        if getattr(self, "_finished", False) or getattr(self, "_building_cut", False):
            return False
        for c in list(getattr(self, "_callouts", {}).values()):
            for field in (c.value, c.count):
                if _typing(field):
                    field.interpretText()
        if getattr(self, "_pending_cut", False):
            self._building_cut = True
            self.ok = False
            try:
                self.update()
            finally:
                self._building_cut = False
            if self._gone() or self._pending_cut:
                return False
        if not self.ok:
            missing = None if self._linked_rims() else self.missing()
            if missing:             # OK does nothing: say why on the page
                mirrorpm.say(self.message, missing)
            return False
        profiles = self._linked_rims()
        if profiles:
            self._update_rim_spacing(profiles)
            if not self.ok or not self._owns_rim_edit():
                return False
        self.remember()
        from . import lostpicks
        lostpicks.settle(self.pattern)
        self.doc.commitTransaction()
        self._close()
        return True

    def reject(self):
        if getattr(self, "_finished", False):
            return False
        self._rollback()
        self._close()
        return True

    def _rollback(self):
        if getattr(self, "_rim_profiles", ()) and not self._owns_rim_edit():
            return
        names = _names(self.pattern, getattr(self, "edited", None))
        if self.opened:
            from . import asmincontext
            asmincontext.cancel(self.doc)
        for name in names:          # made by the Linear/Circular Pattern spec command: Cancel leaves nothing
            sf.drop_made(self.doc, name)
        solidbody.show_again(self.solid)
        self.doc.recompute()
        try:
            self.body.Tip.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("patternpm.py:1153", _fw_err)

    def remember(self):
        pass


def _names(*objs):
    out = []
    for o in objs:
        try:
            if o is not None and o.Name not in out:
                out.append(o.Name)
        except Exception:           # already deleted
            pass
    return out


def _direction(value, count, use=True):
    return {"ref": None, "reverse": False, "value": value, "count": count, "equal": True, "use": use,
            "upto": False, "upto_ref": None, "seed": False, "symmetric": False,
            "offset": 0.0, "reverse_offset": False, "ref_from": False, "seed_ref": None, "set_by": "spacing"}


class _Keys(QtCore.QObject):
    """An event filter calling fn(obj, event)."""

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def eventFilter(self, obj, event):
        try:
            return bool(self.fn(obj, event))
        except Exception as _fw_err:
            _fw_log("patternpm.py:_Keys", _fw_err)
            return False


class _VaryTable(QtWidgets.QTableWidget):
    """Feature dimensions to vary along one direction: the dimension, its value on the seed, its increment.

    A selection box like the others: a click makes it the active one, and then a click on a dimension in the
    view goes into it. The list under it offers the same dimensions by name."""

    def __init__(self, panel, k, parent):
        super().__init__(0, 3, parent)
        self.panel, self.k, self.rows, self.choices = panel, k, [], []
        self.setObjectName("SWPatternVaryTable%d" % k)
        self.setHorizontalHeaderLabels(["Dimension", "Value", "Increment"])
        self.verticalHeader().hide()
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        head = self.horizontalHeader()
        head.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        head.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        head.setSectionResizeMode(2, QtWidgets.QHeaderView.Fixed)
        head.resizeSection(2, 84)
        self.setToolTip("Click here, then click a dimension of a feature to pattern. Delete takes the "
                        "highlighted one out.")
        self.title = QtWidgets.QLabel("Choose feature dimensions to vary in Direction %d:" % k, parent)
        self.title.setWordWrap(True)
        self.add = QtWidgets.QComboBox(parent)
        self.add.setObjectName("SWPatternVaryAdd%d" % k)
        self.add.setToolTip("Dimensions of the features to pattern")
        self.add.activated.connect(self._chosen)
        self.setFixedHeight(self._height())
        self.parts = [self.title, self, self.add]
        self._focus = _Focus(panel, "vary%d" % k)
        self._enter = _Keys(self._cell_keys)
        self.viewport().installEventFilter(self._focus)
        self.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def show_all(self, on):
        for part in self.parts:
            part.setVisible(on)

    def _height(self):
        rows = sum(self.rowHeight(n) for n in range(self.rowCount()))
        return min(max(self.horizontalHeader().sizeHint().height() + rows + 6, 52), 170)

    def _cell_keys(self, spin, event):
        """Enter ends the typing in a cell. The page's Enter, which is OK, works again after it."""
        if event.type() == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            spin.interpretText()
            self.setFocus(QtCore.Qt.OtherFocusReason)
            return True
        return False

    def fill(self, rows, have, doc):
        rows = [r for r in rows if str(self.k) in r]
        now = [varydims.describe(r, doc) for r in rows]
        if len(rows) != len(self.rows) or any(a is not b for a, b in zip(rows, self.rows)):
            self.rows = rows
            for spin in self.findChildren(QtWidgets.QDoubleSpinBox):
                spin.blockSignals(True)     # it lives on until Qt deletes it
                spin.setObjectName("")
            self.setRowCount(0)
            self.setRowCount(len(rows))
            for n, row in enumerate(rows):
                spin = QtWidgets.QDoubleSpinBox(self)
                spin.setObjectName("SWPatternVaryIncrement%d_%d" % (self.k, n + 1))
                spin.setRange(-1e4, 1e4)
                spin.setDecimals(2)
                spin.setKeyboardTracking(False)
                spin.setSuffix("\u00b0" if now[n] and now[n][2] == "deg" else " mm")
                spin.setValue(float(row[str(self.k)] or 0.0))
                spin.valueChanged.connect(lambda v, row=row: self.panel._vary_step(self.k, row, v))
                spin.setProperty("swstyle_pmkeys", True)        # pmkeys.DONE: Enter here is not OK
                spin.installEventFilter(self._enter)
                self.setCellWidget(n, 2, spin)
            self.setFixedHeight(self._height())
        for n, info in enumerate(now):
            name, value = (info[0], "%.2f%s" % (info[1], info[2])) if info else \
                ("Missing dimension", "")
            for column, text in enumerate((name, value)):
                item = self.item(n, column)
                if item is None:
                    item = QtWidgets.QTableWidgetItem()
                    self.setItem(n, column, item)
                if item.text() != text:
                    item.setText(text)
                    item.setToolTip(text if info else "The dimension was deleted. Take it out of the list.")
                if not info:
                    item.setForeground(QtGui.QColor("#c00000"))
        choices = [(row, name) for row, name, _v, _u in have if not any(varydims.same(row, r) for r in rows)]
        if [n for _r, n in choices] != [n for _r, n in self.choices]:
            self.add.clear()
            self.add.addItems(["Select a dimension"] + [name for _r, name in choices])
        self.choices = choices
        self.add.setVisible(bool(choices))
        self.title.setText("Choose feature dimensions to vary in Direction %d:" % self.k if have or rows else
                           "The features to pattern have no dimension that can vary.")
        self.setVisible(bool(have or rows))

    def _chosen(self, index):
        self.add.setCurrentIndex(0)
        if 0 < index <= len(self.choices):
            row = self.choices[index - 1][0]
            QtCore.QTimer.singleShot(0, lambda: None if self.panel._gone() else self.panel.vary_add(self.k, row))

    def type_in(self, row):
        """The keyboard goes to the row's increment."""
        for n, known in enumerate(self.rows):
            if known is row:
                self.selectRow(n)
                spin = self.cellWidget(n, 2)
                spin.setFocus(QtCore.Qt.OtherFocusReason)
                spin.selectAll()

    def remove_row(self):
        n = self.currentRow()
        if 0 <= n < len(self.rows):
            self.panel.vary_remove(self.k, self.rows[n])
            return True
        return False

    def keyPressEvent(self, event):
        if event.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace) and self.remove_row():
            return
        super().keyPressEvent(event)

    def _menu(self, where):
        if not self.rows:
            return
        n = self.rowAt(where.y())
        if n >= 0:
            self.selectRow(n)
        menu = QtWidgets.QMenu(self)
        menu.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        if n >= 0:
            menu.addAction("Delete", lambda: QtCore.QTimer.singleShot(0, self.remove_row))
        menu.addAction("Clear Selections", lambda: QtCore.QTimer.singleShot(0, lambda: self.panel.vary_clear(self.k)))
        menu.popup(self.viewport().mapToGlobal(where))


class _VaryMixin:
    ""

    VARY_SPACING_UNIT = " mm"

    def _vary_setup(self, doc, body, picks, step=None):
        self.instances_vary = {"on": False, "VarySpacing1": 0.0, "VaryDepth1": 0.0, "VaryScale1": 0.0,
                               "VarySpacing2": 0.0, "VaryDepth2": 0.0, "VaryScale2": 0.0}
        self.modified = {}      # Modify Instance: {(i, j): {"offset1", "offset2", "depth", "size"}} (linear)
        self.vary_rows = []     # the seed's dimensions with an increment of their own (varydims)
        super().__init__(doc, body, picks, step)
        self.form.append(self._vary_page())

    def _set_vary(self, p):
        iv = self.instances_vary
        p.VaryInstances = bool(iv["on"])
        for key in ("VarySpacing1", "VaryDepth1", "VaryScale1", "VarySpacing2", "VaryDepth2", "VaryScale2"):
            setattr(p, key, float(iv[key]))
        if "Modified" in p.PropertiesList:
            text = patterns.format_modified(self.modified)
            if p.Modified != text:
                p.Modified = text
        if "VaryDims" in p.PropertiesList:
            varydims.store(p, self._vary_used())

    # ------------------------------------------------- any dimension of the seed (features/pattern-vary)
    def _vary_used(self):
        """The rows whose feature is patterned. The rows of a feature taken out of Features to Pattern wait
        until it is back; the row of a deleted sketch stays, so the page can say so."""
        names = varydims.owners(self.seeds())
        return [r for r in self.vary_rows if r["o"] in names or self.doc.getObject(r["o"]) is None]

    def _vary_two(self):
        d2 = self.dirs["dir2"]
        return bool(d2.get("use") or d2.get("symmetric"))

    def vary_add(self, k, row):
        """Row's dimension goes into the table of Direction k, with an increment of 0 to type over."""
        known = next((r for r in self.vary_rows if varydims.same(r, row)), None)
        if known is None:
            known = dict(row)
            self.vary_rows.append(known)
        if str(k) in known:
            return
        known[str(k)] = 0.0
        self.update()
        self.vary_tables[k].type_in(known)

    def vary_remove(self, k, row):
        for known in [r for r in self.vary_rows if varydims.same(r, row)]:
            known.pop(str(k), None)
            if "1" not in known and "2" not in known:
                self.vary_rows.remove(known)
        self.update()

    def vary_clear(self, k):
        for row in self._vary_used():
            row.pop(str(k), None)
        self.vary_rows = [r for r in self.vary_rows if "1" in r or "2" in r]
        self.update()

    def _vary_step(self, k, row, value):
        row[str(k)] = float(value)
        self.update()

    def _fill_vary(self):
        """The fields of the directions in use, and the tables with what the features to pattern have now."""
        tables = getattr(self, "vary_tables", None)
        if not tables:
            return
        on, two = bool(self.instances_vary["on"]), self._vary_two()
        for key, (text, spin) in self.vary_fields.items():
            text.setVisible(on and (two or key.endswith("1")))
            spin.setVisible(on and (two or key.endswith("1")))
        if self.active in ("vary1", "vary2") and not (on and (two or self.active == "vary1")):
            self.active = "features"
        have = varydims.dimensions(self.seeds()) if on else []
        rows = self._vary_used() if on else []
        for k, table in tables.items():
            shown = on and (two or k == 1)
            table.show_all(shown)
            if shown:
                table.fill(rows, have, self.doc)
                pmboxes.mark(table, self.active == "vary%d" % k)
        self._vary_overlay()

    def _show(self):
        super()._show()
        try:
            self._fill_vary()
        except Exception as error:
            _fw_log("patternpm.py:vary table", error)

    def _vary_overlay(self, close=False):
        """The seeds' dimensions in the view while a table takes the clicks."""
        from . import featuredimshow as fd
        shown = getattr(self, "_vary_dims", [])
        seeds = []
        if not close and self.active in ("vary1", "vary2"):
            names = {row["o"] for row, _n, _v, _u in varydims.dimensions(self.seeds())}
            seeds = [f for f in self.seeds() if varydims.owners([f]) & names]
        if [f.Name for f in seeds] == [d.feature for d in shown]:
            return
        for dims in shown:
            dims.hide()
        self._vary_dims = []
        for feature in seeds:
            dims = fd._Shown()
            dims.show(feature)
            if dims.root is not None:
                self._vary_dims.append(dims)

    def _guide_press(self, widget, event):
        if self.active not in ("vary1", "vary2"):
            return super()._guide_press(widget, event)
        from . import featuredimshow as fd
        from . import asmincontext
        if not asmincontext.in_front(self.doc):
            return False
        for dims in getattr(self, "_vary_dims", []):
            if dims.view is None or widget is not dims.view.graphicsView().viewport():
                continue
            x, y, ratio = fd._coin_pos(widget, event)
            k = int(self.active[-1])
            rows = {}
            for dim in dims.dims:
                row = self._vary_row(dim)
                if row is not None:
                    rows[id(dim)] = row
            free = [d for d in dims.dims if id(d) in rows and not self._vary_listed(k, rows[id(d)])]
            # where two texts overlap, the one that is not in the table yet
            dim = fd.dim_at(dims.view, x, y, ratio, free) or fd.dim_at(dims.view, x, y, ratio, dims.dims)
            if dim is not None:
                row = rows.get(id(dim))
                QtCore.QTimer.singleShot(0, lambda: self._vary_picked(k, row))
                return True
        return False

    def _vary_listed(self, k, row):
        return any(varydims.same(r, row) and str(k) in r for r in self.vary_rows)

    def _vary_row(self, dim):
        for row, _name, _value, _unit in varydims.dimensions(self.seeds()):
            if row["o"] == dim.obj.Name and (row.get("p") == dim.prop if dim.prop else row.get("i") == dim.index):
                return row
        return None

    def _vary_picked(self, k, row):
        """A dimension clicked in the view: into the table of Direction k, or out of it when it is there."""
        if current() is not self or self._gone():
            return
        if row is None:
            Gui.getMainWindow().statusBar().showMessage("That dimension does not change the copies. Select another "
                                                        "one.", 5000)
        elif self._vary_listed(k, row):
            self.vary_remove(k, row)
        else:
            self.vary_add(k, row)

    def _add(self, obj, sub):
        if self.active in ("vary1", "vary2"):
            Gui.getMainWindow().statusBar().showMessage("Select a dimension of a feature to pattern.", 5000)
            return
        super()._add(obj, sub)

    def _close(self, external=False):
        try:
            self._vary_overlay(close=True)
        except Exception as error:
            _fw_log("patternpm.py:vary dimensions", error)
        super()._close(external)

    def _mod(self, ij):
        """Instance ij's Modify Instance values while Instances to Vary is on, else None."""
        if not self.instances_vary.get("on"):
            return None
        return self.modified.get(ij)

    def _dot_menu(self, ij, where, ask):
        """Right-click on an instance's marker with Instances to Vary on (SolidWorks): Modify Instance...,
        Reset Instance (when modified) and Skip Instance / Restore Instance. ask: only whether it applies."""
        if not self.instances_vary.get("on") or not patterns.modify_instance_on():
            return False
        if ask:
            return True
        if self._gone():
            return False
        menu = QtWidgets.QMenu()
        menu.setObjectName("SWPatternInstanceMenu")
        menu.addAction("Modify Instance...", lambda: self.modify_instance(ij))
        if self._is_modified(ij):
            menu.addAction("Reset Instance", lambda: self.set_modified(ij, None))
        menu.addAction("Restore Instance" if ij in self.skip else "Skip Instance", lambda: self._skip_toggle(ij))
        self._instance_menu = menu
        menu.popup(where or QtWidgets.QCursor.pos())
        return True

    def modify_instance(self, ij):
        """The Modify Instance box for instance ij: its own offsets along Direction 1 and 2, depth and
        size change, on top of the increments."""
        mod = dict(self.modified.get(ij) or {k: 0.0 for k in patterns.MOD_KEYS})
        box = QtWidgets.QDialog(Gui.getMainWindow())
        box.setObjectName("SWPatternModifyInstance")
        box.setWindowTitle("Modify Instance %s" % self.skip_name(ij))
        lay = QtWidgets.QFormLayout(box)
        spins = {}
        two = bool(self.dirs.get("dir2", {}).get("use")) and not self.CIRCULAR
        first = ("offset1", "Angle offset", " \u00b0") if self.CIRCULAR else ("offset1", "Direction 1 offset", " mm")
        for key, label, suffix in (first, ("offset2", "Direction 2 offset", " mm"),
                                   ("depth", "Depth change", " mm"), ("size", "Size change", " %")):
            if key == "offset2" and not two:
                continue
            spin = QtWidgets.QDoubleSpinBox(box)
            spin.setObjectName("SWPatternModify_" + key)
            spin.setRange(-99.0 if key == "size" else -1e4, 1e4)
            spin.setDecimals(2)
            spin.setSuffix(suffix)
            spin.setValue(float(mod.get(key, 0.0)))
            lay.addRow(label, spin)
            spins[key] = spin
        dims = []
        for n, row in enumerate(self._vary_used()):
            now = varydims.describe(row, self.doc)
            if now is None:
                continue
            spin = QtWidgets.QDoubleSpinBox(box)
            spin.setObjectName("SWPatternModifyDim%d" % n)
            spin.setRange(-1e4, 1e4)
            spin.setDecimals(2)
            spin.setSuffix(" \u00b0" if now[2] == "deg" else " mm")
            spin.setValue(varydims.extra(row, ij))
            lay.addRow("%s change" % now[0], spin)
            dims.append((row, spin))
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, box)
        buttons.accepted.connect(box.accept)
        buttons.rejected.connect(box.reject)
        lay.addRow(buttons)
        self._modify_box = box

        def done(result):
            if result == QtWidgets.QDialog.Accepted:
                for row, spin in dims:
                    self._modify_dim(row, ij, spin.value())
                self.set_modified(ij, {k: (spins[k].value() if k in spins else 0.0) for k in patterns.MOD_KEYS}, True)
        box.finished.connect(done)
        box.open()
        return box

    def _modify_dim(self, row, ij, value):
        """What instance ij adds to a varied dimension, on top of its increments."""
        mods = dict(row.get("m") or {})
        mods.pop("%d,%d" % tuple(ij), None)
        if abs(value) > 1e-12:
            mods["%d,%d" % tuple(ij)] = float(value)
        row.pop("m", None)
        if mods:
            row["m"] = mods

    def _is_modified(self, ij):
        return ij in self.modified or any(varydims.extra(r, ij) for r in self._vary_used())

    def _all_modified(self):
        """Every instance Modify Instance changed: by its offsets, or by a varied dimension."""
        out = set(self.modified)
        for row in self._vary_used():
            out.update(tuple(int(n) for n in key.split(",")) for key in (row.get("m") or {}))
        return sorted(out)

    def set_modified(self, ij, values, keep_dims=False):
        """Instance ij's Modify Instance values (None or all zero: back to the increments alone)."""
        if not keep_dims:
            for row in self.vary_rows:
                self._modify_dim(row, ij, 0.0)
        if values and any(abs(float(values.get(k, 0.0))) > 1e-12 for k in patterns.MOD_KEYS):
            self.modified[ij] = {k: float(values.get(k, 0.0)) for k in patterns.MOD_KEYS}
        else:
            self.modified.pop(ij, None)
        self._fill_modified()
        self.update()

    def _fill_modified(self):
        lst = getattr(self, "modified_list", None)
        if lst is None:
            return
        lst.clear()
        for ij in self._all_modified():
            m = self.modified.get(ij) or {k: 0.0 for k in patterns.MOD_KEYS}
            bits = []
            if m["offset1"]:
                bits.append(("angle %+g\u00b0" if self.CIRCULAR else "D1 %+g mm") % m["offset1"])
            if m["offset2"]:
                bits.append("D2 %+g mm" % m["offset2"])
            if m["depth"]:
                bits.append("depth %+g mm" % m["depth"])
            if m["size"]:
                bits.append("size %+g %%" % m["size"])
            for row in self._vary_used():
                if varydims.extra(row, ij):
                    now = varydims.describe(row, self.doc)
                    bits.append("%s %+g%s" % (now[0] if now else "Missing dimension", varydims.extra(row, ij),
                                              "\u00b0" if now and now[2] == "deg" else " mm"))
            item = QtWidgets.QListWidgetItem("%s  %s" % (self.skip_name(ij), ", ".join(bits)))
            item.setData(QtCore.Qt.UserRole, ij)
            lst.addItem(item)
        show = bool(lst.count()) and bool(self.instances_vary.get("on"))
        lst.setVisible(show)
        self.modified_label.setVisible(show)

    def _modified_keys(self, obj, event):
        """Delete on a row of Modified instances resets that instance."""
        if event.type() == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_Delete:
            item = self.modified_list.currentItem()
            if item is not None:
                self.set_modified(tuple(item.data(QtCore.Qt.UserRole)), None)
                return True
        return False

    def _increment_first(self, direction):
        if self.CIRCULAR:
            return False
        edited = getattr(self, "edited", None)
        return edited is None or getattr(edited, "FwVaryFirstGap", False) is True

    def _vary_spacing(self, spacing, k, direction):
        """How far instance k sits from the seed with the spacing increment (as patterns._spaced)."""
        iv = self.instances_vary
        inc = float(iv["VarySpacing%d" % direction]) if iv["on"] else 0.0
        return patterns._pitch_distance(spacing, k, inc, self._increment_first(direction))

    def _vary_page(self):
        page = QtWidgets.QWidget()
        page.setWindowTitle("Instances to Vary")
        lay = QtWidgets.QFormLayout(page)
        on = QtWidgets.QCheckBox("Instances to Vary", page)
        on.setObjectName("SWPatternInstancesToVary")
        lay.addRow(on)
        self.vary_fields, self.vary_tables = {}, {}
        unit = self.VARY_SPACING_UNIT
        for key, label, suffix in (("VarySpacing1", "Direction 1 spacing increment", unit),
                                   ("VaryDepth1", "Direction 1 depth increment", " mm"),
                                   ("VaryScale1", "Direction 1 size increment", " %"),
                                   ("VarySpacing2", "Direction 2 spacing increment", unit),
                                   ("VaryDepth2", "Direction 2 depth increment", " mm"),
                                   ("VaryScale2", "Direction 2 size increment", " %")):
            spin = QtWidgets.QDoubleSpinBox(page)
            spin.setObjectName("SWPattern" + key)
            spin.setRange(-99.0 if suffix == " %" else -1e4, 1e4)
            spin.setDecimals(2)
            spin.setSuffix(suffix)
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(lambda v, k=key: self._vary_value(k, v))
            text = QtWidgets.QLabel(label, page)
            lay.addRow(text, spin)
            self.vary_fields[key] = text, spin
            if key.startswith("VaryScale"):
                k = int(key[-1])
                self.vary_tables[k] = _VaryTable(self, k, page)
                for widget in self.vary_tables[k].parts:
                    lay.addRow(widget)
        on.toggled.connect(lambda flag: self._vary_value("on", flag))
        self.vary_on, self.vary_spins = on, {key: spin for key, (_t, spin) in self.vary_fields.items()}
        self.modified_label = self.modified_list = None
        if patterns.modify_instance_on():
            # SolidWorks' Modified instances list: right-click an instance's marker > Modify Instance...
            self.modified_label = QtWidgets.QLabel("Modified instances:", page)
            self.modified_list = QtWidgets.QListWidget(page)
            self.modified_list.setObjectName("SWPatternModifiedInstances")
            self.modified_list.setMaximumHeight(90)
            self.modified_list.setToolTip("Right-click an instance's marker > Modify Instance... to add one; "
                                          "Delete resets the picked one")
            self.modified_list.itemDoubleClicked.connect(
                lambda item: self.modify_instance(tuple(item.data(QtCore.Qt.UserRole))))
            self._mod_filter = _Keys(self._modified_keys)
            self.modified_list.installEventFilter(self._mod_filter)
            lay.addRow(self.modified_label)
            lay.addRow(self.modified_list)
            on.toggled.connect(lambda flag: self._fill_modified())
            self._fill_modified()
        return page

    def load_vary(self, f):
        """Edit Feature: the Instances to Vary values of f back on the page, without a rebuild."""
        values = {"on": bool(getattr(f, "VaryInstances", False))}
        for key in self.vary_spins:
            values[key] = float(getattr(f, key, 0.0))
        self.instances_vary.update(values)
        for key, spin in self.vary_spins.items():
            spin.blockSignals(True)
            spin.setValue(values[key])
            spin.blockSignals(False)
        self.vary_on.blockSignals(True)
        self.vary_on.setChecked(values["on"])
        self.vary_on.blockSignals(False)
        self.modified = patterns.parse_modified(getattr(f, "Modified", "") or "")
        self.vary_rows = varydims.rows_of(f)
        self._fill_vary()
        self._fill_modified()

    def _vary_value(self, key, value):
        self.instances_vary[key] = value
        self.update()


class LinearPanel(_VaryMixin, PatternPanel):
    TYPE = "PartDesign::LinearPattern"
    OWN = patterns.LINEAR
    CIRCULAR = False
    TITLE = "Linear Pattern"
    NAME = "LPattern"
    ICON = "FEATURES_LINEAR_PATTERN"
    ASK_DIRECTION = "Select an edge, axis or face for Direction 1."

    def _linear_span(self):
        # Bound the actual spacing along each axis without visiting the grid.
        # The callout timer only needs to project the resulting four corners.
        points = [self.seed_centre()]
        dirs = self.dirs["dir1"], self.dir2()
        for axis, d in enumerate(dirs, 1):
            if not d["use"] or not d["ref"] or d["count"] <= 1:
                continue
            last = d["count"] - 1
            distances = [0., self._vary_spacing(d["value"], last, axis)]
            if self.instances_vary.get("on"):
                inc = self.instances_vary["VarySpacing%d" % axis]
                if inc < 0:
                    # A decreasing gap can turn the array back on itself.
                    peak = round((-0.5 if self._increment_first(axis) else 0.5) - d["value"] / inc)
                    if 0 < peak < last:
                        distances.append(self._vary_spacing(d["value"], peak, axis))
                for (i, j), mod in self.modified.items():
                    if not (1 <= i <= dirs[0]["count"] and 1 <= j <= (dirs[1]["count"] if dirs[1]["use"] else 1)):
                        continue
                    k = (i if axis == 1 else j) - 1
                    distances.append(self._vary_spacing(d["value"], k, axis) + mod["offset%d" % axis])
            direction = patterns.direction_of(*d["ref"]) * (-1 if d["reverse"] else 1)
            points = [p + direction * distance for distance in (min(distances), max(distances)) for p in points]
        from . import asmincontext
        frame = asmincontext.body_frame(self.body)
        return tuple(frame.multVec(p) for p in points)

    def dir2(self):
        ""

        d1, d2 = self.dirs["dir1"], self.dirs["dir2"]
        if not d2.get("symmetric"):
            return d2
        return dict(d2, ref=d1["ref"], reverse=not d1["reverse"], value=d1["value"], count=d1["count"],
                    seed=True, use=d1["ref"] is not None, upto=False)

    def set_use(self, key, on):
        if key == "dir2" and not on:
            self.dirs["dir2"].update(ref=None, symmetric=False)     # as clearing the Direction 2 box
        super().set_use(key, on)

    def update(self):
        d2 = self.dirs["dir2"]
        # Direction 2's title tick (as Circular Pattern's): a picked direction or Symmetric ticks it
        if d2["ref"] is not None or bool(d2.get("symmetric")):
            d2["use"] = True
        if d2.get("symmetric"):
            d2["upto"] = False
        super().update()

    def set_own(self, p):
        d1, d2 = self.dirs["dir1"], self.dir2()
        # Persist the convention on new linear features only. Rebuilding
        # an unmarked document must never move existing patterned holes.
        if getattr(self, "edited", None) is None and "FwVaryFirstGap" not in p.PropertiesList:
            p.addProperty("App::PropertyBool", "FwVaryFirstGap", "FreeWorks")
            p.FwVaryFirstGap = True
            p.setEditorMode("FwVaryFirstGap", 2)
        p.Direction1 = [(d1["ref"][0], [d1["ref"][1]])]
        p.Reverse1 = d1["reverse"]
        p.Spacing1 = d1["value"]
        p.Count1 = d1["count"]
        p.UseDirection2 = bool(d2["use"] and d2["ref"] is not None)
        p.Direction2 = [(d2["ref"][0], [d2["ref"][1]])] if p.UseDirection2 else []
        p.Reverse2 = d2["reverse"]
        p.Spacing2 = d2["value"]
        p.Count2 = d2["count"]
        p.SeedOnly = bool(d2.get("seed"))
        for k, d in ((1, d1), (2, d2)):
            self._set_up_to(p, k, d)
        if patterns.parse_skip(p.Skip or "") != self.skip:     # the same instances keep their text
            p.Skip = patterns.format_skip(self.skip)
        p.VarySketch = self.vary
        p.GeometryPattern = self.geometry
        p.Propagate = self.propagate
        self._set_vary(p)

    def _set_up_to(self, p, k, d):
        """Direction k's Up to reference fields (features/103): the mode, the reference, the offset,
        the seed point measured from and whether the spacing or the count is typed."""
        upto = bool(d["use"] and d.get("upto") and d.get("upto_ref") is not None)
        setattr(p, "Mode%d" % k, patterns.UP_TO_REFERENCE if upto else patterns.SPACING_MODES[0])
        setattr(p, "Reference%d" % k, [(d["upto_ref"][0], [d["upto_ref"][1]])] if upto else [])
        setattr(p, "Offset%d" % k, float(d.get("offset", 0.0)))
        setattr(p, "ReverseOffset%d" % k, bool(d.get("reverse_offset")))
        setattr(p, "RefFrom%d" % k, "Selected reference" if d.get("ref_from") else "Centroid")
        seed = d.get("seed_ref") if d.get("ref_from") else None
        setattr(p, "SeedReference%d" % k, [(seed[0], [seed[1]])] if seed is not None else [])
        setattr(p, "SetBy%d" % k, "Set number of instances" if d.get("set_by") == "count" else "Set spacing")

    def __init__(self, doc, body, picks=(), step=None):
        self._vary_setup(doc, body, picks, step)

    def placements(self):
        return [place for _, place in self._grid_sites(self.skip)]

    def sites(self):
        return list(self._grid_sites(()))

    def _grid_sites(self, skip):
        d1, d2 = self.dirs["dir1"], self.dir2()
        if d1["ref"] is None:
            return
        v1 = patterns.direction_of(*d1["ref"]) * (-1 if d1["reverse"] else 1)
        v2, n2 = None, 1
        if d2["use"] and d2["ref"] is not None:
            v2 = patterns.direction_of(*d2["ref"]) * (-1 if d2["reverse"] else 1)
            n2 = d2["count"]
        # A seed-only array is two arms, not a full grid.
        for i in range(d1["count"]):
            first = v1 * self._vary_spacing(d1["value"], i, 1)
            for j in range(1 if i and d2.get("seed") else n2):
                key = (i + 1, j + 1)
                if key == (1, 1) or key in skip:
                    continue
                move = first + self._mod_move(key, v1, v2)
                if v2 is not None:
                    move = move + v2 * self._vary_spacing(d2["value"], j, 2)
                yield key, App.Placement(move, App.Rotation())

    def instance_at(self, point):
        d1, d2 = self.dirs["dir1"], self.dir2()
        if d1["ref"] is None:
            return None
        rel = point - self.seed_centre()
        v1 = patterns.direction_of(*d1["ref"]) * (-1 if d1["reverse"] else 1)
        v2 = None
        if d2["use"] and d2["ref"] is not None:
            v2 = patterns.direction_of(*d2["ref"]) * (-1 if d2["reverse"] else 1)

        def nearest(d, value, direction):
            if self.instances_vary.get("on"):
                return min(range(d["count"]), key=lambda k: abs(
                    self._vary_spacing(d["value"], k, direction) - value))
            k = round(value / d["value"]) if d["value"] > 0 else 0
            return min(max(k, 0), d["count"] - 1)

        x, y = rel.dot(v1), rel.dot(v2) if v2 is not None else 0
        arms = d2.get("seed") and v2 is not None
        if v2 is not None and not arms:
            # Solve for both distances in the (possibly oblique) basis.
            cosine = v1.dot(v2)
            det = 1 - cosine * cosine
            if det > 1e-12:
                x, y = (x - cosine*y) / det, (y - cosine*x) / det
        i = nearest(d1, x, 1)
        j = nearest(d2, y, 2) if v2 is not None else 0
        candidates = [(i, 0), (0, j)] if arms else [(i, j)]
        if self.instances_vary.get("on"):
            for a, b in self.modified:
                if (1 <= a <= d1["count"] and 1 <= b <= (d2["count"] if v2 is not None else 1)
                        and not (arms and a > 1 and b > 1)):
                    candidates.append((a - 1, b - 1))
        best, distance = (1, 1), rel.Length
        for i, j in candidates:
            key = (i + 1, j + 1)
            move = v1 * self._vary_spacing(d1["value"], i, 1) + self._mod_move(key, v1, v2)
            if v2 is not None:
                move = move + v2 * self._vary_spacing(d2["value"], j, 2)
            delta = (rel - move).Length
            if delta < distance:
                best, distance = key, delta
        return best

    def skip_name(self, ij):
        return "(%d, %d)" % ij

    def _mod_move(self, ij, v1, v2):
        mod = self._mod(ij)
        if not mod:
            return App.Vector()
        return v1 * mod["offset1"] + (v2 * mod["offset2"] if v2 is not None else App.Vector())

    def make_dirs(self):
        p = _params()
        return {"dir1": _direction(p.GetFloat("LinearSpacing", 10.0), p.GetInt("LinearInstances", 2)),
                "dir2": _direction(p.GetFloat("LinearSpacing", 10.0), 1, use=False)}

    def make_boxes(self):
        return {"dir1": _DirectionBox(self, "dir1", "Direction 1"),
                "dir2": _DirectionBox(self, "dir2", "Direction 2")}

        # hidden SWPatternDir2On check stays for macros, and a picked direction or Symmetric turns it on

    def direction_of(self, obj, sub):
        # A round face clicked for Features to Pattern is the seed, not a direction.
        return linear_direction(self.body, obj, sub, self.active in self.dirs)

    def missing(self):
        text = super().missing()
        d2 = self.dirs["dir2"]
        if text is None and d2["use"] and d2["ref"] is None and not d2.get("symmetric"):
            return "Select an edge, axis or face for Direction 2."
        return text

    def set_pattern(self, p):
        d1, d2 = self.dirs["dir1"], self.dirs["dir2"]
        p.Direction = (d1["ref"][0], [d1["ref"][1]])
        p.Reversed = d1["reverse"]
        p.Mode = "Spacing"
        p.Offset = d1["value"]
        p.Occurrences = d1["count"]
        if d2["use"] and d2["ref"] is not None:
            p.Direction2 = (d2["ref"][0], [d2["ref"][1]])
            p.Reversed2 = d2["reverse"]
            p.Mode2 = "Spacing"
            p.Offset2 = d2["value"]
            p.Occurrences2 = d2["count"]
            # FreeCAD 26.3 starts Direction 2 with a zero spacing override.
            # It stacks row two on the seed even with a positive Offset2.
            # -1 follows the pitch. Preserve explicit nonuniform spacings.
            gaps = getattr(p, "Spacings2", ())
            if (gaps and gaps[0] == 0 and d2["value"] > 0
                    and all(gap == -1 for gap in gaps[1:])):
                p.Spacings2 = [-1.0] * len(gaps)
        else:
            p.Direction2 = None
            p.Occurrences2 = 1
            # In its other mode FreeCAD makes the spacing from Length2, which is 100: the page showed 10.00mm
            # and the pattern kept 100, for the day Direction 2 is switched on.
            if str(getattr(p, "Mode2", "Spacing")) != "Spacing":
                p.Mode2 = "Spacing"
            if hasattr(p, "Offset2") and float(p.Offset2) != d2["value"]:
                p.Offset2 = d2["value"]

    def remember(self):
        p = _params()
        p.SetFloat("LinearSpacing", self.dirs["dir1"]["value"])
        p.SetInt("LinearInstances", self.dirs["dir1"]["count"])


class CircularPanel(_VaryMixin, PatternPanel):
    VARY_SPACING_UNIT = "\u00b0"
    TYPE = "PartDesign::PolarPattern"
    OWN = patterns.CIRCULAR
    CIRCULAR = True
    TITLE = "Circular Pattern"
    NAME = "CirPattern"
    ICON = "FEATURES_CIRCULAR_PATTERN"
    ASK_DIRECTION = "Select an axis, a round edge or a round face for the pattern axis."

    def make_dirs(self):
        p = _params()
        equal = p.GetBool("CircularEqual", False)
        angle = p.GetFloat("CircularAngle", 360.0 if equal else 15.0)
        d = _direction(angle, p.GetInt("CircularInstances", 2))
        d["equal"] = equal
        d2 = _direction(angle, 2, use=False)
        d2["equal"] = d["equal"]
        return {"dir1": d, "dir2": d2}

    def make_boxes(self):
        return {"dir1": _DirectionBox(self, "dir1", "Direction 1", circular=True),
                "dir2": _DirectionBox(self, "dir2", "Direction 2", circular=True, optional=True)}

    def missing(self):
        text = super().missing()
        return text

    def angle_mode(self, key, equal):
        """The total sweep and the angle per copy are different inputs."""
        d = self.dirs[key]
        if equal == d["equal"]:
            return
        if equal:
            if 0 < d["value"] < 360:
                d["pitch"] = d["value"]
            d["value"] = 360.0
        else:
            d["value"] = d.get("pitch", 360.0 / max(2, d["count"]))
        self.set_value(key, "equal", equal)

    # The shape depends on an origin line, never an unstable edge index.
    # Keep only numbers for the chosen circle, and verify it again on edit.
    _rim_memory = {}

    def _remember_rim(self, d):
        stamp = patterns._stamp(self.pattern)
        if not stamp:
            return
        cache = self._rim_memory
        cache.pop(stamp, None)
        ring = d.get("rim")
        if ring and ring[0] == d["ref"]:
            ref, center, axis, radius = ring
            if len(cache) >= 64:
                cache.pop(next(iter(cache)))
            cache[stamp] = (ref[0].Name, tuple(center), radius)

    def _restore_rim(self, d):
        import Part
        saved = self._rim_memory.get(patterns._stamp(self.edited))
        ref = d["ref"]
        if not saved or not ref or ref[1] or saved[0] != ref[0].Name or self.before is None:
            return
        shape = self.before.Shape
        if shape.isNull() or shape.countElement("Edge") > 96:
            return
        point, normal = patterns.axis_of(*ref)
        center = App.Vector(*saved[1])
        if (center - point).cross(normal).Length > 1.e-6:
            return
        for edge in shape.Edges:
            if edge.isClosed() and not edge.Degenerated:
                c = edge.Curve
                if (isinstance(c, Part.Circle) and c.Axis.cross(normal).Length < 1.e-7
                        and (c.Location - center).Length < 1.e-6 and abs(c.Radius - saved[2]) < 1.e-6):
                    d["rim"] = (ref, c.Location, c.Axis, c.Radius)
                    return

    def _rim_overlay(self):
        import Part
        d = self.dirs["dir1"]
        if getattr(self, "edited", None) is not None and not getattr(self, "_rim_checked", False):
            self._rim_checked = True
            self._restore_rim(d)
        ring = d.get("rim")
        if not ring or ring[0] != d["ref"]:
            if getattr(self, "_drawn_rim", None) is not None:
                self.ghost.guides.removeAllChildren()
                self._drawn_rim = None
            return
        d["shown"] = "Edge<1>"
        if self.ghost.root is None:
            return
        _, center, normal, radius = ring
        from . import asmincontext
        frame = asmincontext.body_frame(self.body)
        key = (tuple(center), tuple(normal), radius, tuple(frame.Base), frame.Rotation.Q)
        if key == getattr(self, "_drawn_rim", None):
            return
        paths = [Part.Circle(center, normal, radius).toShape().discretize(Number=193)]
        rim = _guide_lines("FWCircularRim", frame, paths, (.08, .5, 1.), 1.5)
        mark = _turn_paths(center, (paths[0][0] - center) * .015, normal)
        dot = _guide_lines("FWCircularCenter", frame, mark, (.75, .76, .78))
        guides = self.ghost.guides
        guides.removeAllChildren()
        guides.addChild(rim)
        guides.addChild(dot)
        self._drawn_rim = key

    def _orient_pick(self, direction, obj, sub):
        # A round edge at the origin may resolve to the opposite datum
        # axis. Keep the stable datum, but retain the picked sense.
        ref = direction["ref"]
        if not ref or ref[1] or not sub or _body_of(obj) is not self.body:
            return
        try:
            picked = obj.Shape.getElement(sub)
            surface = picked.Curve if sub.startswith("Edge") else picked.Surface
            axis = getattr(surface, "Axis", None)
            if axis is not None and hasattr(surface, "Radius"):
                if sub.startswith("Edge") and picked.isClosed():
                    direction["rim"] = (ref, surface.Location, axis, surface.Radius)
                direction["reverse"] = patterns.axis_of(*ref)[1].dot(axis) < 0
        except Exception as error:
            _fw_log("patternpm.py:axis orientation", error)

    def _validate_angles(self):
        if self.modified or self.instances_vary.get("on"):
            return
        for d in self.dirs.values():
            if (d["use"] and not d.get("symmetric") and not d["equal"]
                    and d["count"] > 1 and abs(d["value"] - 360.0) < 1.e-7):
                raise ValueError("A 360° step repeats the original. Use Equal spacing for a full circle.")

    def _step(self, d=None):
        d = self.dirs["dir1"] if d is None else d
        if d["equal"]:
            return d["value"] / d["count"] if abs(d["value"] - 360.0) < 1e-6 else (d["value"] / (d["count"] - 1) if d["count"] > 1 else 0.0)
        return d["value"]

    def set_own(self, p):
        d, d2 = self.dirs["dir1"], self.dirs["dir2"]
        p.Axis = [(d["ref"][0], [d["ref"][1]])]
        p.Reverse1 = d["reverse"]
        p.EqualSpacing = d["equal"]
        p.Angle = d["value"]
        p.Count1 = d["count"]
        p.UseDirection2 = bool(d2["use"])
        p.Symmetric = bool(d2.get("symmetric"))
        p.EqualSpacing2 = bool(d2["equal"])
        p.Angle2 = d2["value"]
        p.Count2 = d2["count"]
        if patterns.parse_skip(p.Skip or "") != self.skip:     # the same instances keep their text
            p.Skip = patterns.format_skip(self.skip)
        p.VarySketch = self.vary
        p.GeometryPattern = self.geometry
        p.Propagate = self.propagate
        self._set_vary(p)

    def __init__(self, doc, body, picks=(), step=None):
        self._vary_setup(doc, body, picks, step)

    def placements(self):
        d, d2 = self.dirs["dir1"], self.dirs["dir2"]
        if d["ref"] is None:
            return []
        point, axis = patterns.axis_of(*d["ref"])
        if d["reverse"]:
            axis = axis * -1
        step = self._step()
        out = []
        for k in range(1, d["count"]):
            if (k + 1, 1) not in self.skip:
                out.append(App.Placement(App.Vector(), App.Rotation(axis, self._vary_spacing(step, k, 1)
                                                                    + self._mod_turn((k + 1, 1))), point))
        if d2["use"]:
            n2 = d["count"] if d2.get("symmetric") else d2["count"]
            step2 = step if d2.get("symmetric") else self._step(d2)
            for k in range(1, n2):
                if (-k - 1, 1) not in self.skip:
                    out.append(App.Placement(App.Vector(), App.Rotation(axis, -self._vary_spacing(step2, k, 2)
                                                                        - self._mod_turn((-k - 1, 1))), point))
        return out

    def sites(self):
        d, d2 = self.dirs["dir1"], self.dirs["dir2"]
        if d["ref"] is None:
            return []
        point, axis = patterns.axis_of(*d["ref"])
        if d["reverse"]:
            axis = axis * -1
        step = self._step()
        out = [((k + 1, 1), App.Placement(App.Vector(), App.Rotation(axis, self._vary_spacing(step, k, 1)
                                                                     + self._mod_turn((k + 1, 1))), point))
               for k in range(1, d["count"])]
        if d2["use"]:
            n2 = d["count"] if d2.get("symmetric") else d2["count"]
            step2 = step if d2.get("symmetric") else self._step(d2)
            out += [((-k - 1, 1), App.Placement(App.Vector(), App.Rotation(axis, -self._vary_spacing(step2, k, 2)
                                                                          - self._mod_turn((-k - 1, 1))), point))
                    for k in range(1, n2)]
        return out

    def instance_at(self, point):
        import math
        d, d2 = self.dirs["dir1"], self.dirs["dir2"]
        if d["ref"] is None:
            return None
        origin, axis = patterns.axis_of(*d["ref"])
        if d["reverse"]:
            axis = axis * -1
        step = self._step()
        if step <= 0:
            return None
        seed = self.seed_centre() - origin
        seed = seed - axis * seed.dot(axis)
        rel = point - origin
        rel = rel - axis * rel.dot(axis)
        if seed.Length < 1e-9 or rel.Length < 1e-9:
            return None
        angle = math.degrees(math.atan2(axis.dot(seed.cross(rel)), seed.dot(rel)))
        # Compare with the actual instance angles, including skipped sites
        # so they can be restored. atan2 wraps at 180 degrees, and the
        # opposite direction may have an independent pitch and count.
        best, distance = (1, 1), abs(angle)
        for direction, settings in ((1, d), (2, d2)):
            if direction == 2 and not settings["use"]:
                continue
            if direction == 2 and settings.get("symmetric"):
                settings = d
            pitch = self._step(settings)
            sign = 1 if direction == 1 else -1
            last = settings["count"] - 1
            if last < 1:
                continue
            if not self.instances_vary.get("on") and pitch > 0 and last * pitch <= 360.0:
                nearest = round((sign * angle % 360.0) / pitch)
                candidates = (min(last, max(1, nearest)),)
            else:
                candidates = range(1, last + 1)
            for k in candidates:
                key = (sign * (k + 1), 1)
                turn = self._vary_spacing(pitch, k, direction) + self._mod_turn(key)
                delta = abs(math.remainder(angle - sign * turn, 360.0))
                if delta < distance - 1e-9:
                    best, distance = key, delta
        return best

    def skip_name(self, ij):
        k = ij[0]
        return "(%d)" % k if k > 0 else "(%d, Direction 2)" % (-k)

    def _mod_turn(self, ij):
        """Modify Instance: instance ij's extra angle (degrees, along its own direction)."""
        mod = self._mod(ij)
        return float(mod["offset1"]) if mod else 0.0

    def direction_of(self, obj, sub):
        return circular_axis(self.body, obj, sub)

    def set_pattern(self, p):
        d = self.dirs["dir1"]
        p.Axis = (d["ref"][0], [d["ref"][1]])
        p.Reversed = d["reverse"]
        if d["equal"]:
            p.Mode = "Extent"
            p.Angle = d["value"]
        else:
            p.Mode = "Spacing"
            p.Offset = d["value"]
        p.Occurrences = d["count"]

    def remember(self):
        p = _params()
        d = self.dirs["dir1"]
        self._remember_rim(d)
        p.SetFloat("CircularAngle", d["value"])
        p.SetInt("CircularInstances", d["count"])
        p.SetBool("CircularEqual", d["equal"])


# --------------------------------------------------------------------------- the commands
class _Command:
    PANEL = None
    NATIVE = None
    PIXMAP = None
    TEXT = None
    TIP = None

    def GetResources(self):
        return {"Pixmap": self.PIXMAP, "MenuText": self.TEXT, "ToolTip": self.TIP}

    def IsActive(self):
        return App.ActiveDocument is not None and not Gui.Control.activeDialog()

    def Activated(self):
        from . import asmincontext
        doc = asmincontext.begin(App.ActiveDocument)
        body = refplane.body_of(doc)
        if body is None:
            solid = solidbody.whole_part(doc)
            if solid is not None:
                QtCore.QTimer.singleShot(0, lambda: solidbody.open_page(doc, solid, self.PANEL, self.PANEL.TITLE))
                return
            if any(o.TypeId != "PartDesign::Body" and hasattr(o, "Shape") and o.Shape.Solids for o in doc.Objects):
                from . import wepattern
                wepattern.open_panel(doc, "linear" if self.NATIVE == "PartDesign_LinearPattern" else "circular",
                                     mirrorpm.preselected(doc))
                return
            Gui.runCommand(self.NATIVE, 0)
            return
        from . import featuredimshow
        picks = featuredimshow.cut_row_picks(mirrorpm.preselected(doc))
        panel = self.PANEL
        QtCore.QTimer.singleShot(0, lambda: Gui.Control.showDialog(panel(doc, body, picks)))


class LinearCommand(_Command):
    PANEL = LinearPanel
    NATIVE = "PartDesign_LinearPattern"
    PIXMAP = "PartDesign_LinearPattern"
    TEXT = "Linear Pattern"
    TIP = "Copies features along one or two directions, by spacing and number of instances"


class CircularCommand(_Command):
    PANEL = CircularPanel
    NATIVE = "PartDesign_PolarPattern"
    PIXMAP = "PartDesign_PolarPattern"
    TEXT = "Circular Pattern"
    TIP = "Copies features around an axis, by angle and number of instances"


COMMANDS = {"SWStyle_LinearPattern": LinearCommand, "SWStyle_CircularPattern": CircularCommand}


def register():
    for name, cls in COMMANDS.items():
        try:
            if name not in Gui.listCommands():
                Gui.addCommand(name, cls())
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (name, error))
