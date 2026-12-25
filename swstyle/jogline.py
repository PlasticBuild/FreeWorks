# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Jog Line (Tools > Sketch Tools > Jog Line): a rectangular jog put into a line.

Click a line where the jog goes; the page sets its width and depth (Flip side puts it on the
other side). The line is cut at the jog's two ends and the piece between them is replaced by
the jog's three sides. The line's relations and dimensions stay with the right piece: its end's
go to the far piece, and a length along it (Distance, DistanceX/Y) now runs from the start of
the near piece to the end of the far one, as FreeCAD's Split does (which crashes FreeCAD 1.1 on
a line with both an Angle and a length, so it isn't used), and relations keep the shape: the ends collinear, the sides square to
the line and the top parallel to it. Every change shows at once; the check keeps it, one
"Jog Line" Undo step.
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
from . import geomkeep

V = App.Vector
UNDEF = -2000


def drag_on():
    """SOLIDWORKS makes a jog by clicking the line where the jog starts, moving the pointer (the jog's width
    along the line, its depth to either side, previewed as it moves) and clicking again; the page's Width,
    Depth and Flip side follow the pointer and can still be typed after. Off by default:
    Sketcher/General FwJogLineDrag; off, the first click centres a jog of the page's width and depth."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool("FwJogLineDrag", False)
    except Exception:
        return False


def from_pointer(line, start, pointer):
    """(centre distance along the line, width, signed depth) of a jog from the line's point start (distance
    along) to the pointer (sketch x, y); None while the pointer is too close."""
    a, b = line.StartPoint, line.EndPoint
    length = (b - a).Length
    d = (b - a) * (1.0 / length)
    n = V(-d.y, d.x, 0)
    p = V(pointer[0], pointer[1], 0) - a
    t = max(0.0, min(length, p.dot(d)))
    width = abs(t - start)
    depth = p.dot(n)
    if width < 1e-6 or abs(depth) < 1e-6:
        return None
    return (start + t) / 2.0, width, depth


def _like(old, new):
    new.Name = old.Name
    try:
        new.Driving = old.Driving
    except Exception as _fw_err:
        _fw_log("jogline.py:37", _fw_err)
    return new


def _without_equal(constraints, geo):
    """The constraints without the Equal of line geo: on the piece that is left, it would hold that at the whole line's
    length and push the rest of the sketch away. The lines it was equal to stay equal to one another."""
    import Sketcher
    equal = [c for c in constraints if c.Type == "Equal" and geo in (c.First, c.Second)]
    if not equal:
        return constraints
    others = [c.Second if c.First == geo else c.First for c in equal]
    return ([c for c in constraints if not any(c is e for e in equal)]
            + [Sketcher.Constraint("Equal", others[0], other) for other in others[1:]])


def cut(sketch, geo, p1, p2):
    """Line geo (A to B) becomes A to p1 and a new line p2 to B; the far end's relations move to
    the new line and lengths along the line span both. Returns the new line."""
    import Part
    import Sketcher
    C = Sketcher.Constraint
    line = sketch.Geometry[geo]
    a, b = line.StartPoint, line.EndPoint
    construction = bool(sketch.getConstruction(geo))
    formulas = {path.lstrip("."): text for path, text in sketch.ExpressionEngine}
    old = list(sketch.Constraints)
    path = lambda k, c: "Constraints.%s" % c.Name if c.Name else "Constraints[%d]" % k
    equations = {id(c): formulas[path(k, c)] for k, c in enumerate(old) if path(k, c) in formulas}
    old = _without_equal(old, geo)
    geos = geomkeep.read(sketch)
    geos[geo] = geomkeep.like(geos[geo], Part.LineSegment(a, p1))
    # an open sketch solves at each step: with the whole line's relations still on, the short piece pulled the rest along
    sketch.Constraints = [c for c in old if geo not in (c.First, c.Second, c.Third)]
    sketch.Geometry = geos
    last = sketch.addGeometry(Part.LineSegment(p2, b), construction)
    out = []
    for c in old:
        if c.Type in ("Distance", "DistanceX", "DistanceY") and c.First == geo and c.FirstPos == 0 \
                and c.Second == UNDEF:
            out.append(_like(c, C(c.Type, geo, 1, last, 2, c.Value)))
            continue
        for key in ("First", "Second", "Third"):
            if getattr(c, key) == geo and getattr(c, key + "Pos") == 2:
                setattr(c, key, last)
        out.append(c)
    sketch.Constraints = out
    kept = {name.lstrip(".") for name, _text in sketch.ExpressionEngine}
    for k, (c, now) in enumerate(zip(old, out)):        # one for one
        if id(c) in equations and path(k, now) not in kept:
            try:
                sketch.setExpression("Constraints[%d]" % k, equations[id(c)])
            except Exception as _fw_err:
                _fw_log("jogline.py:equation", _fw_err)
    return last


def jog(sketch, geo, at, width, depth):
    """Puts a jog into line geo, centred at distance at from its start, width long, depth deep
    (to the line's left; negative to its right). Returns the three new sides."""
    import Part
    import Sketcher
    C = Sketcher.Constraint
    line = sketch.Geometry[geo]
    if line.TypeId != "Part::GeomLineSegment":
        raise ValueError("Pick a line")
    a, b = line.StartPoint, line.EndPoint
    length = (b - a).Length
    if width <= 0 or abs(depth) < 1e-9:
        raise ValueError("The jog needs a width and a depth")
    if at - width / 2 <= 1e-6 or at + width / 2 >= length - 1e-6:
        raise ValueError("The jog does not fit on the line there")
    d = (b - a) * (1.0 / length)
    n = V(-d.y, d.x, 0) * depth
    p1, p2 = a + d * (at - width / 2), a + d * (at + width / 2)
    q1, q2 = p1 + n, p2 + n
    construction = bool(sketch.getConstruction(geo))
    first = geo
    last = cut(sketch, geo, p1, p2)
    up = sketch.addGeometry(Part.LineSegment(p1, q1), construction)
    top = sketch.addGeometry(Part.LineSegment(q1, q2), construction)
    down = sketch.addGeometry(Part.LineSegment(q2, p2), construction)
    sketch.addConstraint([C("Coincident", first, 2, up, 1), C("Coincident", up, 2, top, 1),
                          C("Coincident", top, 2, down, 1), C("Coincident", down, 2, last, 1),
                          C("Perpendicular", up, first), C("Parallel", down, up), C("Parallel", top, first)])
    # the two ends stay on one line, unless the line's own relations hold that already
    sketch.solve()
    before = len(sketch.RedundantConstraints) + len(sketch.ConflictingConstraints)
    k = sketch.addConstraint(C("Tangent", first, last))
    sketch.solve()
    if len(sketch.RedundantConstraints) + len(sketch.ConflictingConstraints) > before:
        sketch.delConstraint(k)
        sketch.solve()
    return up, top, down


def _page_class():
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
    from . import relationspm, sketchtoolpm

    class Observer:
        def __init__(self, page):
            self.page = page

        def addSelection(self, doc, obj, sub, pnt):
            page = self.page
            if page is None or obj != page.sketch.Name or not sub:
                return
            point = page.sketch.getGlobalPlacement().inverse().multVec(V(*pnt))
            name = sub.rsplit(".", 1)[-1]
            if name.startswith("Constraint"):
                name = sketchtoolpm.under_label(page.sketch, name) or name      # the line under a dimension's thin line
            QtCore.QTimer.singleShot(0, lambda s=name, p=point: page.picked(s, p))

    class Drag(QtCore.QObject):
        """FwJogLineDrag: the pointer's moves in the 3D view size the jog; the next click there places it."""

        def __init__(self, page):
            super().__init__()
            self.page = page
            self._pending = None
            self._pressed = False
            QtWidgets.QApplication.instance().installEventFilter(self)

        def stop(self):
            try:
                QtWidgets.QApplication.instance().removeEventFilter(self)
            except Exception as _fw_err:
                _fw_log("jogline.py: drag stop", _fw_err)
            self.page = None

        def _view(self, obj):
            try:
                view = Gui.ActiveDocument.ActiveView
                return view if obj is view.graphicsView().viewport() else None
            except Exception:
                return None

        def eventFilter(self, obj, event):
            if not isinstance(event, QtCore.QEvent):
                return False
            page = self.page
            t = event.type()
            if t == QtCore.QEvent.MouseButtonRelease and self._pressed:
                self._pressed = False
                return True     # the release of the click that placed the jog
            if page is None or page.start is None:
                return False
            if t not in (QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease):
                return False
            view = self._view(obj)
            if view is None:
                return False
            pos = event.position() if hasattr(event, "position") else event.pos()
            ratio = obj.devicePixelRatioF()
            x, y = int(pos.x() * ratio), int((obj.height() - pos.y()) * ratio)
            if t == QtCore.QEvent.MouseMove:
                self._pending = (view, x, y)
                QtCore.QTimer.singleShot(0, self._follow)       # once per burst of moves
                return False
            if event.button() != QtCore.Qt.LeftButton:
                return False
            if t == QtCore.QEvent.MouseButtonPress:
                # the jog stays as the last move showed it (sizing it again inside the press, Coin's own
                # event handling, lost the preview)
                page.placed()
                self._pressed = True
                return True     # the click places the jog; it picks nothing
            return False

        def _follow(self):
            pending, self._pending = self._pending, None
            page = self.page
            if pending is None or page is None or page.start is None:
                return
            view, x, y = pending
            try:
                p = page.sketch.getGlobalPlacement().inverse().multVec(view.getPoint(x, y))
            except Exception as _fw_err:
                _fw_log("jogline.py: pointer", _fw_err)
                return
            page.pointer(p.x, p.y)

    class JogPage(sketchtoolpm.ToolPage):
        TITLE = "Jog Line"
        ICON = "SKETCH_JOG_LINE"
        PIXMAP = "Sketcher_CreatePolyline"
        TRANSACTION = "Jog Line"

        def build(self):
            self.count = self.sketch.GeometryCount
            self.line = None
            self.at = 0.0
            g = self.group("Jog")
            self.box = QtWidgets.QListWidget(g.body)
            self.box.setObjectName("SWJogLine")
            self.box.setFixedHeight(26)
            self.box.addItem("Click the line where the jog goes")
            g.content.addWidget(self.box)
            form = QtWidgets.QFormLayout()
            self.width = self._number(g, "SWJogWidth", 10.0)
            self.depth = self._number(g, "SWJogDepth", 5.0)
            form.addRow("Width:", self.width)
            form.addRow("Depth:", self.depth)
            g.content.addLayout(form)
            self.flip = QtWidgets.QCheckBox("Flip side", g.body)
            self.flip.setObjectName("SWJogFlip")
            self.flip.toggled.connect(self.changed)
            g.content.addWidget(self.flip)
            self.observer = Observer(self)
            Gui.Selection.addObserver(self.observer)
            Gui.Selection.clearSelection()
            self.start = None       # FwJogLineDrag: the jog's start along the line while the pointer sizes it
            self.drag = None
            if drag_on():
                self.box.item(0).setText("Click the line where the jog starts")
                self.drag = Drag(self)

        def _number(self, g, name, value):
            box = QtWidgets.QDoubleSpinBox(g.body)
            box.setObjectName(name)
            box.setRange(0.001, 1e6)
            box.setDecimals(3)
            box.setSuffix(" mm")
            box.setValue(value)
            box.setKeyboardTracking(False)
            box.valueChanged.connect(self.changed)
            return box

        def picked(self, sub, point):
            if self.start is not None:
                return          # the jog is being sized: the second click is the Drag's
            try:
                Gui.Selection.clearSelection()
            except Exception as _fw_err:
                _fw_log("jogline.py:177", _fw_err)
            if self.line is not None:
                return          # the preview's pieces: the jog is placed
            if not sub.startswith("Edge"):
                self.show_note("Pick a line.", True)
                return
            geo = int(sub[4:]) - 1
            if geo >= self.count or self.sketch.Geometry[geo].TypeId != "Part::GeomLineSegment":
                self.show_note("Pick a line.", True)
                return
            line = self.sketch.Geometry[geo]
            d = line.EndPoint - line.StartPoint
            self.at = max(0.0, min(d.Length, (point - line.StartPoint).dot(d) / d.Length))
            self.line = geo
            if self.drag is not None:
                self.start = self.at            # the pointer sizes it now; the next click keeps it
                self.box.clear()
                self.box.addItem(relationspm._entity_names(self.sketch.Geometry)[geo])
                self.show_note("Move the pointer to size the jog, then click.")
                return
            self.box.clear()
            self.box.addItem(relationspm._entity_names(self.sketch.Geometry)[geo])
            if self.width.value() >= d.Length / 2:
                self.width.blockSignals(True)
                self.width.setValue(round(d.Length / 4, 3))
                self.width.blockSignals(False)
            self.changed()

        def changed(self, *args):
            self.undo_work()
            if self.line is None:
                return
            self.begin()
            depth = self.depth.value() * (-1 if self.flip.isChecked() else 1)
            try:
                jog(self.sketch, self.line, self.at, self.width.value(), depth)
            except Exception as error:
                self.undo_work()
                self.show_note(str(error), True)
                return
            sketchtoolpm._refresh(self.sketch)
            self.show_note("")

        def pointer(self, x, y):
            """The pointer at sketch point (x, y) while the jog is being sized (FwJogLineDrag)."""
            if self.start is None or self.line is None:
                return
            self.undo_work()
            got = from_pointer(self.sketch.Geometry[self.line], self.start, (x, y))
            if got is None:
                sketchtoolpm._refresh(self.sketch)
                return
            centre, width, depth = got
            for box, value in ((self.width, width), (self.depth, abs(depth))):
                box.blockSignals(True)
                box.setValue(value)
                box.blockSignals(False)
            self.flip.blockSignals(True)
            self.flip.setChecked(depth < 0)
            self.flip.blockSignals(False)
            self.at = centre
            self.changed()

        def placed(self):
            """The second click: the jog stays as sized; Width / Depth / Flip side still change it."""
            self.start = None
            self.show_note("")

        def closing(self):
            if self.drag is not None:
                self.drag.stop()
                self.drag = None
            try:
                Gui.Selection.removeObserver(self.observer)
            except Exception as _fw_err:
                _fw_log("jogline.py:217", _fw_err)
            self.observer.page = None

    return JogPage


class _Command:
    def GetResources(self):
        return {"Pixmap": "Sketcher_CreatePolyline", "MenuText": "Jog Line",
                "ToolTip": "Puts a rectangular jog into a line", "CmdType": "ForEdit"}

    def IsActive(self):
        from . import contextbar
        return contextbar.sketch_in_edit() is not None

    def Activated(self):
        from . import contextbar, sketchtoolpm
        sketch = contextbar.sketch_in_edit()
        if sketch is not None:
            sketchtoolpm.open_page(_page_class()(sketch))


def register():
    import FreeCADGui as Gui
    try:
        if "SWStyle_JogLine" not in Gui.listCommands():
            Gui.addCommand("SWStyle_JogLine", _Command())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Jog Line command not added (%s)\n" % error)
