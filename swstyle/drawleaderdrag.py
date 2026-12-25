# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: grab a note's (or datum feature's) leader end on the sheet and drag it: only the leader end moves,
and dropped on a model edge it attaches there.

In SolidWorks the end of an annotation's leader has its own handle: drag it and the text stays put while the
leader end goes with the pointer; let go on an edge or vertex and the leader is attached to it (a dangling one is
attached again this way). Here pressing anywhere on a note dragged the whole note, leader and all, and a dangling
note could only be attached again from Dangling Annotations.

On, a left press within GRAB_MM of the leader end of a note or a datum feature symbol (no task panel open, no
keys held) takes that end: the note is drawn again as the pointer moves (the text, its place, format and jogs
stay), and on release:
- over a model edge of a view: the end goes to the nearest point of the edge and is linked to it
  (drawedgefollow's SWEdgeLink, so it follows the model, and a dangling one is no longer dangling);
- anywhere else: the end stays where it was dropped and is no longer attached to an edge.
One undo step ("Move Leader") puts it back. A short click (under DRAG_PX) is left as a click: it selects as before.
A balloon's leader end is dropped on a component, whose item number it gets then (drawballoonfollow); elsewhere it goes back.
Surface finish, weld, geometric tolerance and datum target symbols are taken too when drawsymleader's switch is on
(their leader end is kept in their PM settings: see drawsymleader.py).

On by default. Switch: Preferences parameter "LeaderEndDrag" (Mod/FreeWorks/Drawings) = True,
read live. install() (drawannot calls it when it loads) registers a sheet mouse filter (events.register).
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "LeaderEndDrag"
KINDS = ("Note", "DatumFeature", "Balloon")
GRAB_MM = 1.5              # sheet mm: how near the leader end a press takes it
DRAG_PX = 4                # pixels: less than this is a click

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


def tip_of(s):
    if getattr(s, "SWAnnotation", "") == "Balloon":
        from . import drawannot
        return drawannot.balloon_tip(s)
    t = getattr(s, "SWTip", None)
    return (t.x, t.y) if t is not None and t.z >= 0 else None


def grab(page, p, reach=GRAB_MM):
    """The note or datum feature on page whose leader end is nearest sheet point p within reach, else None."""
    import math
    best = None
    for s in list(getattr(page, "Views", []) or []):
        if getattr(s, "SWAnnotation", "") not in KINDS:
            continue
        vo = getattr(s, "ViewObject", None)
        if vo is not None and not vo.Visibility:
            continue
        t = tip_of(s)
        if t is None:
            continue
        d = math.hypot(t[0] - p[0], t[1] - p[1])
        if d <= reach and (best is None or d < best[0]):
            best = (d, s)
    return best[1] if best else None


def redraw(DA, s):
    """s drawn again with its leader end where SWTip says."""
    kind = getattr(s, "SWAnnotation", "")
    if kind == "Note":
        return DA.redraw_note(s)
    if kind == "DatumFeature":
        style = (getattr(s, "SWDatumStyle", "") or "").split("|")
        frame, leader = (style[0], style[1]) if len(style) == 2 else DA.doc_datum_style(s.Document)
        s.SWDatumStyle = ""
        return DA.restyle_datum(s, frame, leader)
    return False


def set_tip(DA, s, p):
    if getattr(s, "SWAnnotation", "") == "Balloon":
        from . import drawballoonfollow
        return drawballoonfollow.draw_to(s, p)
    s.SWTip = App.Vector(p[0], p[1], 0)
    redraw(DA, s)


def drop(DA, s, p, view=None, edge=None):
    """The leader end dropped at sheet point p; on view's edge index edge when given: snapped to it and linked.
    Returns "attached", "free", or "back" for a balloon that wasn't dropped on a component."""
    from . import drawedgefollow as EF
    if getattr(s, "SWAnnotation", "") == "Balloon":
        from . import drawballoonfollow
        return "attached" if drawballoonfollow.drop(s, p) else "back"
    if view is not None and edge is not None:
        import Part
        from . import drawviews as DV, drawings as D
        e = view.getEdgeByIndex(int(edge))
        k = DV.view_scale(view) or 1.0
        x0, y0 = D.view_position(view)
        g = DV.to_geometry(view, p)
        near = e.distToShape(Part.Vertex(App.Vector(g[0], g[1], 0)))[1][0][0]
        set_tip(DA, s, (x0 + near.x * k, y0 + near.y * k))
        d = EF.describe(e, (near.x, near.y))
        d.update({"view": view.Name, "k": k})
        d.update(EF.line_of(view, "Edge%d" % int(edge)))
        if EF.LINK not in s.PropertiesList:
            s.addProperty("App::PropertyString", EF.LINK, "FreeCAD", "the model edge the symbol is attached to")
            try:
                s.setPropertyStatus(EF.LINK, "Hidden")
            except Exception as error:
                _fw_log("drawleaderdrag hide", error)
        setattr(s, EF.LINK, json.dumps(d))
        try:
            from . import drawedgedangle as ED
            ED.set_dangling(s, False)
            if getattr(s, "SWHiddenDangling", False):
                from . import drawmaint as DMT
                DMT._hide(s, False)
        except Exception as error:
            _fw_log("drawleaderdrag undangle", error)
        redraw(DA, s)
        return "attached"
    set_tip(DA, s, p)
    if EF.LINK in s.PropertiesList:
        setattr(s, EF.LINK, "")                      # dropped on nothing: no longer attached
    return "free"


class _Drag:
    def __init__(self, DA):
        self.DA = DA
        self.held = None       # (doc name, name, X, Y, press pos, tip before)
        self.moving = False

    def handle(self, obj, event):
        try:
            from PySide import QtCore, QtWidgets
            t = event.type()
            if self.held is None and t != QtCore.QEvent.MouseButtonPress:
                return False
            view = obj.parentWidget() if isinstance(obj, QtWidgets.QWidget) else None
            if view is None or "QGVPage" not in view.metaObject().className():
                return False
            from . import drawmenu
            if t == QtCore.QEvent.MouseButtonPress:
                self.held, self.moving = None, False
                if event.button() != QtCore.Qt.LeftButton or event.modifiers() != QtCore.Qt.NoModifier \
                        or not enabled():
                    return False
                import FreeCADGui as Gui
                if Gui.Control.activeDialog():
                    return False
                page = drawmenu._page()
                if page is None:
                    return False
                s = grab(page, drawmenu.page_point(view, event.pos()))
                if s is None:
                    return False
                self.held = (s.Document.Name, s.Name, float(s.X), float(s.Y), QtCore.QPoint(event.pos()), tip_of(s))
                return True                          # the end is taken: TechDraw does not drag the whole note
            s = self._obj()
            if s is None:
                self.held = None
                return False
            p = drawmenu.page_point(view, event.pos())
            if t == QtCore.QEvent.MouseMove:
                if not self.moving and (event.pos() - self.held[4]).manhattanLength() < DRAG_PX:
                    return True
                if not self.moving:
                    self.moving = True
                    s.Document.openTransaction("Move Leader")
                set_tip(self.DA, s, p)
                return True
            if t == QtCore.QEvent.MouseButtonRelease:
                held, moving = self.held, self.moving
                self.held, self.moving = None, False
                if not moving:
                    import FreeCADGui as Gui
                    Gui.Selection.clearSelection()
                    Gui.Selection.addSelection(s.Document.Name, s.Name)
                    return True
                try:
                    target = None
                    for kind, o, extra in drawmenu.hits(view, event.pos()):
                        if kind == "edge" and extra is not None:
                            target = (o, extra)
                            break
                    how = drop(self.DA, s, p, *(target or (None, None)))
                    s.X, s.Y = held[2], held[3]      # the text stays where it was
                    if how == "back":
                        s.Document.abortTransaction()
                finally:
                    s.Document.commitTransaction()
                s.Document.recompute()
                balloon = getattr(s, "SWAnnotation", "") == "Balloon"
                _status("Drop the balloon's leader on a part in its view." if how == "back" else
                        "Balloon attached to the part." if balloon else
                        "Leader attached to the edge." if how == "attached" else "Leader end moved.")
                return True
        except Exception as error:
            _fw_log("drawleaderdrag", error)
            self.held, self.moving = None, False
        return False

    def _obj(self):
        if self.held is None:
            return None
        doc = App.listDocuments().get(self.held[0])
        return doc.getObject(self.held[1]) if doc is not None else None


def _status(text):
    try:
        import FreeCADGui as Gui
        Gui.getMainWindow().statusBar().showMessage(text, 4000)
    except Exception as error:
        _fw_log("drawleaderdrag status", error)


_DRAG = []


def install(DA):
    if getattr(DA, "_fw_leader_drag", False):
        return
    DA._fw_leader_drag = True
    try:
        from PySide import QtCore
        from . import events
        _DRAG.append(_Drag(DA))
        events.register("drawleaderdrag", (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseMove,
                                           QtCore.QEvent.MouseButtonRelease), _DRAG[0].handle)
    except Exception as error:
        _fw_log("drawleaderdrag register", error)
    try:                       # surface finish, weld, tolerance and datum target leader ends too (drawsymleader)
        from . import drawsymleader
        import sys
        drawsymleader.install(DA, sys.modules[__name__])
    except Exception as error:
        _fw_log("drawleaderdrag symleader", error)
