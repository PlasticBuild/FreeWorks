# SPDX-License-Identifier: LGPL-2.1-or-later
"""What a sketch tool's page works on, shown in the view while the page is open, as SolidWorks shows it: the lines in
its selection boxes stay light blue, and what the page makes is yellow until OK.

The pages take a pick and clear FreeCAD's selection again, so without this the view does not tell what is picked. A page
says what to show with two attributes: LOOK_PICKED (True, or "until" when the picked lines are only marked before the
page has moved them) and LOOK_NEW (True: what the page adds is a preview). A page that changes nothing before OK can give
the preview itself: look_lines() returns lists of points in the sketch. The marks are drawn over the sketch, are never
picked, and go with the page.

FwPageLook (Mod/Sketcher/General), on by default.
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
from PySide import QtCore

NODE = "SWPageLook"
SKETCHER = "User parameter:BaseApp/Preferences/Mod/Sketcher/"
NEW_COLOUR = (1.0, 1.0, 0.0)        # the yellow of the drawing tools' previews (fwsketch/scene.py)
WATCHED = 80                        # up to this many marked curves are followed while something else moves them


def enabled():
    return App.ParamGet(SKETCHER + "General").GetBool("FwPageLook", True)


def _picked_colour():
    """The colour of a picked sketch line (fwsketch/selcolour.py)."""
    from .fwsketch import selcolour
    c = selcolour.picked()
    return tuple(((c >> s) & 255) / 255.0 for s in (24, 16, 8))


def geometry_ids(sketch):
    """FreeCAD's own number of every line and curve; it stays the same when others are deleted."""
    try:
        return [sketch.getGeometryId(i) for i in range(sketch.GeometryCount)]
    except Exception as err:
        _fw_log("pagelook.py:ids", err)
        return None


def _now_at(page):
    """{geometry index when the page's work began: index now, None when it is gone}, and what is new."""
    count = page.sketch.GeometryCount
    before = getattr(page, "_look_ids", None)
    if not getattr(page, "_open", False) or before is None:
        return None, []
    # the ones that were there keep their order and stay ahead of the new ones
    after = geometry_ids(page.sketch) or []
    place, k = {}, 0
    for i, number in enumerate(before):
        if k < len(after) and after[k] == number:
            place[i] = k
            k += 1
        else:
            place[i] = None
    return place, list(range(k, count))


def marks(page):
    """(picked, new): geometry indices to mark now; -1 and -2 are the axes, below that external geometry."""
    place, new = _now_at(page)
    look = getattr(page, "LOOK_PICKED", False)
    if look == "until" and place is not None:
        look = False
    picked = []
    if look:
        axis = getattr(page, "axis", None)
        for g in list(getattr(page, "entities", ())) + ([axis] if isinstance(axis, int) else []):
            if g >= 0 and place is not None:
                g = place.get(g)
            if g is not None and g < page.sketch.GeometryCount and g not in picked:
                picked.append(g)
    return picked, (new if getattr(page, "LOOK_NEW", False) else [])


def _curve(sketch, g):
    """(points, is it a point, is it construction) in the sketch, or None."""
    from . import relationspm
    out = relationspm._outline(sketch, ("g", g))
    if not out:
        return None
    try:
        dashed = g >= 0 and sketch.getConstruction(g)
    except Exception:
        dashed = False
    return out[1], out[0] == "point", dashed


def _window(sketch):
    """(the document in whose window the sketch is open, what takes the sketch's coordinates to it, what takes its own
    document's to it). A sketch of a part edited in its assembly is open in the assembly's window, where the part stands."""
    from . import relationspm
    own = Gui.getDocument(sketch.Document.Name)
    if own.getInEdit() is None:
        for name in App.listDocuments():
            try:
                gdoc = Gui.getDocument(name)
            except Exception:
                continue            # opened without a window
            if getattr(gdoc.getInEdit(), "Object", None) == sketch:
                place = App.Placement(gdoc.EditingTransform)
                return gdoc, place, place.multiply(sketch.getGlobalPlacement().inverse())
    return own, relationspm._drawn_at(sketch), App.Placement()


def _width(name, default):
    return max(1, App.ParamGet(SKETCHER + "View").GetInt(name, default))


class Look:
    """The marks of one page."""

    def __init__(self, page):
        self.page = page
        self.graph = self.node = self.drawn = None
        self.waiting = False

    def soon(self):
        """After the page's work of this moment (it takes its last preview back before it makes the next)."""
        if not self.waiting:
            self.waiting = True
            QtCore.QTimer.singleShot(0, self._now)

    def _now(self):
        self.waiting = False
        self.refresh()

    def watch(self):
        """Something else can move the sketch while the page is open (a drag, Undo, a turned window)."""
        try:
            few = sum(map(len, marks(self.page))) <= WATCHED
        except Exception:
            few = False
        if few and not self.waiting:
            self.refresh()

    def refresh(self):
        page = self.page
        try:
            from . import sketchtoolpm
            if page is None or not sketchtoolpm.alive(page) or sketchtoolpm.current() is not page or not enabled():
                self.clear()
                return
            if sketchtoolpm.elsewhere(page):
                return
            self._draw(page)
        except Exception as err:
            self.clear()
            _fw_log("pagelook.py:refresh", err)

    def _draw(self, page):
        from .fwsketch import modelpick
        sketch = page.sketch
        picked, new = marks(page)
        window, place, out = _window(sketch)
        at = lambda points: tuple((round(q.x, 6), round(q.y, 6), round(q.z, 6)) for q in map(place.multVec, points))
        ends = [(g, q) for g, q in getattr(page, "points_picked", ()) if picked or not getattr(page, "_open", False)]
        groups = []
        for colour, geos in ((_picked_colour(), picked), (NEW_COLOUR, new)):
            curves = [c for c in (_curve(sketch, g) for g in geos) if c]
            groups.append([colour, [at(c[0]) for c in curves if not c[1] and not c[2]],
                           [at(c[0]) for c in curves if not c[1] and c[2]], [at(c[0]) for c in curves if c[1]]])
        groups[0][3] += [at([sketch.getPoint(g, q)]) for g, q in ends if g < sketch.GeometryCount]
        if hasattr(page, "look_lines"):
            groups[1][1] += [at(points) for points in page.look_lines() if points]
        if getattr(page, "LOOK_PICKED", False):
            for obj, sub in getattr(page, "model_picks", ()):
                points, _vertex = modelpick.element_points(obj, sub)
                if points:
                    if not out.isIdentity() and obj.Document == sketch.Document:
                        points = [tuple(out.multVec(App.Vector(*p))) for p in points]
                    groups[0][1].append(tuple(points))
        if not any(any(g[1:]) for g in groups):
            self.clear()
            return
        graph = window.ActiveView.getSceneGraph()
        if self.node is not None and self.graph is graph and groups == self.drawn and graph.findChild(self.node) >= 0:
            return
        root = self._build(groups)
        self.clear()
        graph.addChild(root)
        self.graph, self.node, self.drawn = graph, root, groups

    @staticmethod
    def _build(groups):
        from pivy import coin
        try:
            ratio = Gui.getMainWindow().devicePixelRatioF()
        except Exception:
            ratio = 1.0
        root = coin.SoAnnotation()
        root.setName(NODE)
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        root.addChild(pick)
        root.addChild(light)
        size = App.ParamGet("User parameter:BaseApp/Preferences/View").GetInt("MarkerSize", 9)
        for colour, solid, dashed, points in groups:
            part = coin.SoSeparator()
            ink = coin.SoBaseColor()
            ink.rgb = colour
            part.addChild(ink)
            for curves, width, pattern in ((solid, _width("EdgeWidth", 2), 0xFFFF),
                                           (dashed, _width("ConstructionWidth", 1),
                                            _width("ConstructionPattern", 0b1111110011111100))):
                if not curves:
                    continue
                style = coin.SoDrawStyle()
                style.lineWidth = (width + 1) * ratio
                style.linePattern = pattern
                style.linePatternScaleFactor = 2        # as FreeCAD draws them, so its gaps stay open
                spots = [p for c in curves for p in c]
                coords = coin.SoCoordinate3()
                coords.point.setValues(0, len(spots), spots)
                lines = coin.SoLineSet()
                lines.numVertices.setValues(0, len(curves), [len(c) for c in curves])
                for node in (style, coords, lines):
                    part.addChild(node)
            if points:
                spots = [p for c in points for p in c]
                coords = coin.SoCoordinate3()
                coords.point.setValues(0, len(spots), spots)
                marker = coin.SoMarkerSet()
                marker.markerIndex = Gui.getMarkerIndex("CIRCLE_FILLED", size)
                part.addChild(coords)
                part.addChild(marker)
            root.addChild(part)
        return root

    def clear(self):
        node, graph, self.node, self.graph, self.drawn = self.node, self.graph, None, None, None
        if node is not None and graph is not None:
            try:
                if graph.findChild(node) >= 0:
                    from . import scenedetach
                    scenedetach.detach_later(graph, node)
            except Exception as err:
                _fw_log("pagelook.py:clear", err)
