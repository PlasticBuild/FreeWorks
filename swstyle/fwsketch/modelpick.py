"""Part edges and corners can be picked inside a sketch, as in SolidWorks (relations package 33):
the edge or corner under the pointer lights up, and a click adds it to the selection (a second
click takes it off), so Add Relations offers Collinear with a part edge, Coincident with a corner,
Pierce, ... (relationspm.py then puts the relation on an automatic reference, references.py).

Stock FreeCAD lets nothing but the sketch be picked while a sketch is edited. An application event
filter on the 3D view does it while no FreeWorks tool runs and FreeCAD has nothing of the sketch
under the pointer: Coin's pick (View3DInventor.getObjectsInfo) finds the part element, an overlay
(SoAnnotation, unpickable) draws it in the preselection colour, and the press and release of a
click on it are kept from FreeCAD (which would clear the selection on a click in empty space).
Parameter Mod/Sketcher/General PickModelInSketch (default true) turns it off.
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

from . import frames, overpart, trace

try:
    from PySide import QtCore, QtWidgets
except ImportError:  # pragma: no cover
    from PySide6 import QtCore, QtWidgets

GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"


_GROUP = []     # the parameter group, kept: ParamGet on every mouse move was most of this filter's cost


def wanted():
    if not _GROUP:
        _GROUP.append(App.ParamGet(GENERAL))
    return _GROUP[0].GetBool("PickModelInSketch", True)


def page_takes_model_clicks():
    """The open PropertyManager takes model clicks itself (Intersection Curve: a click on a face or
    body goes into its list, as in SolidWorks), so a click is not turned into a selection here."""
    try:
        from .. import sketchtoolpm
        page = sketchtoolpm.current()
        return page is not None and sketchtoolpm.alive(page) and bool(getattr(page, "TAKES_MODEL_CLICKS", False))
    except Exception as _fw_err:
        _fw_log("fwsketch/modelpick.py:page_takes_model_clicks", _fw_err)
        return False


def page_for_clicks():
    """The open sketch page that wants the part's edges and faces (Offset Entities, Convert Entities, Mirror
    Entities: they have picked_model). This filter runs ahead of the page's own picker, so it hands the page the
    element that is lit; the page got nothing before, or missed the first click. Switch SketchPickToPage."""
    try:
        from .. import sketchtoolpm
        page = sketchtoolpm.current()
        if page is None or not sketchtoolpm.alive(page) or getattr(page, "TAKES_MODEL_CLICKS", False) \
                or not callable(getattr(page, "picked_model", None)):
            return None
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SketchPickToPage", True):
            return None
        return page
    except Exception as _fw_err:
        _fw_log("fwsketch/modelpick.py:page_for_clicks", _fw_err)
        return None


def lit():
    """(object name, element) of the part lit under the pointer in the open sketch, else None."""
    return _watcher.hover if _watcher is not None and not _watcher._closing else None


def _colour():
    packed = App.ParamGet("User parameter:BaseApp/Preferences/View").GetUnsigned("HighlightColor", 0xE1E114FF)
    return ((packed >> 24) & 255) / 255.0, ((packed >> 16) & 255) / 255.0, ((packed >> 8) & 255) / 255.0


def sketch_preselected(sketch):
    """FreeCAD has an item of the edited sketch under the pointer (Coin's pick does not report
    the sketch's edit-mode geometry, so its preselection tells)."""
    from .toolbase import preselected_subs
    return bool(preselected_subs(sketch))


def hidden_axis_preselected(sketch):
    """It is one of the sketch's axes, and they are not drawn (sketchorigin.py): where a part's edge or corner
    crosses it, that is what the person sees and clicks. Anywhere else the axis can be picked."""
    from .. import sketchorigin
    from .toolbase import preselected_subs
    return preselected_subs(sketch)[:1] in (["H_Axis"], ["V_Axis"]) and sketchorigin.enabled()


def _is_seam(edge, face):
    try:
        return bool(edge.isSeam(face))
    except Exception:
        return False


def seam_vertex(obj, sub):
    """fix308: for the vertex a closed edge (a circle, a full ellipse) carries at its seam, that edge's
    name ("EdgeN"), else None. SolidWorks' circular edges have no vertex there: a pick on it is the edge."""
    if not sub.startswith("Vertex"):
        return None
    try:
        import Part
        shape = obj.Shape
        v = shape.Vertexes[int(sub[6:]) - 1]
        edges = shape.ancestorsOfType(v, Part.Edge)
        closed = [e for e in edges if e.isClosed()]
        if not closed:
            return None
        for e in edges:
            if e.isClosed():
                continue
            # a cylinder's or cone's seam line meets the circle there: no edge in SolidWorks either
            if not any(_is_seam(e, f) for f in shape.ancestorsOfType(e, Part.Face)):
                return None
        for i, e in enumerate(shape.Edges):
            if e.isSame(closed[0]):
                return "Edge%d" % (i + 1)
    except Exception:
        return None
    return None


def hit_object(doc, hit):
    """The object of doc under the pointer, else None. While a part is edited in an assembly the other parts lie in
    documents of their own and use the same names (Pad, Fillet): their edge must not become this part's."""
    where = hit.get("Document")
    if where and where != doc.Name:
        return None
    return doc.getObject(hit.get("Object") or "")


def element_under(view, sketch, pos=None, *, edges_only=False):
    """Find visible model geometry, leaving the edited sketch to FreeCAD's own pick.

    By default, also consider silhouettes and faces. Dimension tools require an edge or vertex.
    """
    if sketch_preselected(sketch):
        if not hidden_axis_preselected(sketch):
            return None
        edges_only = True
    try:
        trace.note("modelpick getObjectsInfo")
        hits = view.getObjectsInfo(view.getCursorPos() if pos is None else pos) or []
    except Exception:
        return None
    doc = sketch.Document
    for hit in hits:
        name, sub = hit.get("Object"), hit.get("Component") or ""
        obj = hit_object(doc, hit)
        if obj is not None and name == sketch.Name:
            return None
        if not name or not sub.startswith(("Edge", "Vertex")):
            continue
        if obj is None or not hasattr(obj, "Shape"):
            continue
        return obj, seam_vertex(obj, sub) or sub   # another sketch's edge counts too (Midpoint, Pierce on it)
    if edges_only:
        return None
    face_hit = None
    for hit in hits:
        if (hit.get("Component") or "").startswith("Face"):
            face_hit = hit
            break         # on a face: its outline may be right there
    else:
        if hits:
            return None
    try:
        from . import silhouette
        found = silhouette.nearest(view, sketch, pos)
    except Exception:
        found = None
    if found is not None:
        src, face, side, _edge = found
        return src, "%s%d:%d" % (SILHOUETTE, face, side)
    if face_hit is not None:
        # fix308: SolidWorks picks the part face itself in an open sketch (Convert Entities, Offset
        # Entities take it)
        obj = hit_object(doc, face_hit)
        if obj is not None and hasattr(obj, "Shape") and getattr(obj, "Visibility", True):
            return obj, face_hit.get("Component")
    return None


SILHOUETTE = "Silhouette:"     # element_under's sub for an outline no edge of the part has


def _silhouette_edge(obj, sub):
    face, side = (int(x) for x in sub[len(SILHOUETTE):].split(":"))
    from . import silhouette
    f = obj.Shape.Faces[face]
    gdoc = Gui.ActiveDocument
    vp = gdoc.getInEdit() if gdoc else None
    sketch = getattr(vp, "Object", None)
    normal = frames.direction_in(obj, sketch.getGlobalPlacement().Rotation.multVec(App.Vector(0, 0, 1)))
    return frames.in_document(obj, silhouette.outline(f, type(f.Surface).__name__, side, normal))


def element_points(obj, sub):
    """(points in the document, is it a vertex) to light the element of obj with."""
    if sub.startswith(SILHOUETTE):
        try:
            shape = _silhouette_edge(obj, sub)
            pts = shape.discretize(Deflection=0.05)
            return [(p.x, p.y, p.z) for p in pts], False
        except Exception:
            return [], False
    try:
        shape = obj.getSubObject(sub)
    except Exception:
        shape = None
    if shape is None:
        try:
            shape = obj.Shape.getElement(sub)
        except Exception:
            return [], False
    shape = frames.in_document(obj, shape)
    if sub.startswith("Vertex"):
        p = shape.Point
        return [(p.x, p.y, p.z)], True
    if sub.startswith("Face"):
        try:
            pts = shape.OuterWire.discretize(Deflection=0.05)       # fix308: the face lit by its outline
            return [(p.x, p.y, p.z) for p in pts], False
        except Exception:
            return [], False
    try:
        pts = shape.discretize(Deflection=0.05) if shape.Length > 0 else []
    except Exception:
        pts = [v.Point for v in shape.Vertexes]
    return [(p.x, p.y, p.z) for p in pts], False


class Highlight:
    """The lit element: a thick line or a marker drawn over everything, never picked."""

    def __init__(self, view):
        from pivy import coin
        self.coin = coin
        self.view = view
        self.root = coin.SoAnnotation()
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        self.colour = coin.SoBaseColor()
        self.colour.rgb = _colour()
        style = coin.SoDrawStyle()
        style.lineWidth = 3
        style.pointSize = 7
        self.coords = coin.SoCoordinate3()
        self.lines = coin.SoLineSet()
        self.markers = coin.SoMarkerSet()
        self.markers.markerIndex = coin.SoMarkerSet.CIRCLE_FILLED_7_7
        for node in (pick, self.colour, style, self.coords, self.lines, self.markers):
            self.root.addChild(node)
        self.lines.numVertices.setValue(0)
        self.markers.numPoints = 0
        overpart.add(view, self.root)

    def show(self, points, vertex):
        self.coords.point.setValues(0, len(points), points)
        self.coords.point.setNum(len(points))
        if vertex:
            self.lines.numVertices.setValue(0)
            self.markers.numPoints = len(points)
        else:
            self.lines.numVertices.setValue(len(points))
            self.markers.numPoints = 0

    def clear(self):
        self.show([], False)

    def remove(self):
        try:
            self.view.getSceneGraph().removeChild(self.root)
        except Exception as _fw_err:
            _fw_log("fwsketch/modelpick.py:180", _fw_err)


class ModelPickWatcher(QtCore.QObject):
    def __init__(self):
        super().__init__()
        self.hover = None              # (object name, sub) lit now
        self.highlight = None
        self.view = None
        self.pressed = None            # the element a swallowed press was on
        self.press = None              # that press: (widget, place in it, place on the screen, modifier keys)
        self._handing_over = False     # that press is on its way to FreeCAD after all
        self.picked = []               # (object name, sub, added) per click, for tests
        self._hover_pending = False
        self._closing = False          # the main window is closing: hands off FreeCAD's objects
        self._app = QtWidgets.QApplication.instance()
        from . import appevents
        appevents.listen(self, (QtCore.QEvent.Close, QtCore.QEvent.Leave, QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.MouseMove))   # one application filter (fix65)
        try:
            self._app.aboutToQuit.connect(self.stop)
        except Exception as _fw_err:
            _fw_log("fwsketch/modelpick.py:199", _fw_err)

    def stop(self):
        try:
            from . import appevents
            appevents.stop(self)
        except RuntimeError as _fw_err:
            _fw_log("fwsketch/modelpick.py:206", _fw_err)
        self._clear()

    def _clear(self):
        self.hover = None
        if self.highlight is not None:
            self.highlight.remove()
            self.highlight = None
            self.view = None

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide on Windows can hand a filter a stale wrapper (a QWidgetItem) instead
        try:
            return self._filter(obj, event)
        except Exception:
            import traceback
            App.Console.PrintError("FreeCAD part picking: %s" % traceback.format_exc())
            return False

    def _context(self):
        """(view, sketch) while a sketch is edited and no FreeWorks tool runs."""
        if not wanted():
            return None
        from . import tool
        if tool.active() is not None:
            return None
        gdoc = Gui.ActiveDocument
        vp = gdoc.getInEdit() if gdoc else None
        obj = getattr(vp, "Object", None) if vp is not None else None   # an assembly's has none
        if obj is None or not obj.isDerivedFrom("Sketcher::SketchObject"):
            return None
        return gdoc.ActiveView, obj

    @staticmethod
    def _on_view(view, obj):
        try:
            return obj is view.graphicsView().viewport()
        except (AttributeError, RuntimeError):
            return False

    def _filter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # a stale wrapper (a QWidgetItem) when a page re-lays its rows
        t = event.type()
        if t == QtCore.QEvent.Close and obj is Gui.getMainWindow():
            # while FreeCAD closes its documents and views, asking them for the edited sketch is a
            # suspect for the Windows access violation at quit (relations stock-08); back on if
            # the close is cancelled
            self._closing = True
            self._clear()
            QtCore.QTimer.singleShot(1000, self._still_open)
            return False
        if self._closing:
            return False
        if t not in (QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonPress,
                     QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.Leave):
            return False
        if t == QtCore.QEvent.Leave and self.hover is None:
            return False                   # nothing lit to put out
        if self._handing_over:
            return False
        if t == QtCore.QEvent.MouseMove and self.pressed is not None and obj is self.press[0] \
                and event.buttons() & QtCore.Qt.LeftButton:
            if (self._global(event) - self.press[2].toPoint()).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
                self._hand_over()          # not a click: a box selection that starts over the part
            return False
        if t == QtCore.QEvent.MouseButtonRelease and self.pressed is not None \
                and event.button() == QtCore.Qt.LeftButton:
            target, self.pressed = self.pressed, None
            QtCore.QTimer.singleShot(0, lambda: self._toggle(*target))
            return True
        ctx = self._context()
        if ctx is None:
            if self.hover is not None and t == QtCore.QEvent.MouseMove:
                self._clear()
            return False
        view, sketch = ctx
        if not self._on_view(view, obj):
            return False   # the same move reaches the view's parents too
        if t == QtCore.QEvent.Leave:
            self._show(view, None)
            return False
        if t == QtCore.QEvent.MouseMove:
            if event.buttons() != QtCore.Qt.NoButton:
                return False
            # Coin's pick runs a moment later, outside the view's own event handling (picking
            # inside it is a suspect for the Windows access violation), once per burst of moves
            if not self._hover_pending:
                self._hover_pending = True
                QtCore.QTimer.singleShot(0, self._hover_now)
            return False
        if t == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
            # the element lit under the pointer, unless the sketch has the pointer now
            if self.hover is None or page_takes_model_clicks() or \
                    sketch_preselected(sketch) and not hidden_axis_preselected(sketch):
                return False
            self.pressed = (sketch.Document.Name,) + tuple(self.hover)
            self.press = (obj, QtCore.QPointF(event.position() if hasattr(event, "position") else event.pos()),
                          QtCore.QPointF(self._global(event)), event.modifiers())
            return True
        return False

    @staticmethod
    def _global(event):
        return event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()

    def _hand_over(self):
        """FreeCAD gets the press that was kept from it, where it was made. First a move to that place: the
        pointer may have met a line since, and FreeCAD would drag the line."""
        from PySide import QtGui
        self.pressed = None
        widget, at, global_at, modifiers = self.press
        self._handing_over = True
        try:
            for kind, button in ((QtCore.QEvent.MouseMove, QtCore.Qt.NoButton),
                                 (QtCore.QEvent.MouseButtonPress, QtCore.Qt.LeftButton)):
                QtWidgets.QApplication.sendEvent(widget, QtGui.QMouseEvent(kind, at, global_at, button, button, modifiers))
        finally:
            self._handing_over = False
        if self.view is not None:
            self._show(self.view, None)

    def _still_open(self):
        try:
            self._closing = not Gui.getMainWindow().isVisible()
        except RuntimeError as _fw_err:
            _fw_log("fwsketch/modelpick.py:303", _fw_err)

    def _hover_now(self):
        self._hover_pending = False
        if self._closing:
            return
        ctx = self._context()
        if ctx is None:
            return
        view, sketch = ctx
        found = element_under(view, sketch)
        self._show(view, (found[0].Name, found[1]) if found else None)

    def _show(self, view, element):
        trace.note("modelpick show %s" % (element,))
        if element == self.hover and (element is None or self.highlight is not None):
            return
        self.hover = element
        if self.highlight is None or self.view is not view:
            if self.highlight is not None:
                self.highlight.remove()
            self.highlight = Highlight(view)
            self.view = view
        if element is None:
            self.highlight.clear()
            return
        obj = App.ActiveDocument.getObject(element[0]) if App.ActiveDocument else None
        points, vertex = element_points(obj, element[1]) if obj is not None else ([], False)
        self.highlight.show(points, vertex)

    def _toggle(self, doc, name, sub):
        page = page_for_clicks()
        if sub.startswith(SILHOUETTE):
            # SolidWorks' Silhouette Edge: a hidden outline object stands in for it (silhouette.py)
            from . import silhouette
            gdoc = Gui.ActiveDocument
            vp = gdoc.getInEdit() if gdoc else None
            sketch = getattr(vp, "Object", None)
            src = App.getDocument(doc).getObject(name)
            if sketch is None or src is None:
                return
            face, side = (int(x) for x in sub[len(SILHOUETTE):].split(":"))
            if page is not None and hasattr(page, "undo_work"):
                page.undo_work()    # its preview is a history entry it takes back on every pick: the outline
                                    # object must not be made inside that entry, or it goes with it
            name, sub = silhouette.make(sketch, src, face, side).Name, "Edge1"
        if page is not None:
            obj = App.getDocument(doc).getObject(name)
            if obj is not None:
                page.picked_model(obj, sub)
                self.picked.append((name, sub, True))
                return
        selected = any(s.ObjectName == name and sub in s.SubElementNames
                       for s in Gui.Selection.getSelectionEx(doc))
        if selected:
            Gui.Selection.removeSelection(doc, name, sub)
        else:
            Gui.Selection.addSelection(doc, name, sub)
        self.picked.append((name, sub, not selected))


_watcher = None


def start():
    global _watcher
    if _watcher is None:
        _watcher = ModelPickWatcher()
    return _watcher


def stop():
    global _watcher
    if _watcher is not None:
        _watcher.stop()
        _watcher = None


def watcher():
    return _watcher
