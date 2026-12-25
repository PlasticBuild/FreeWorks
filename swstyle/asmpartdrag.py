# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' SmartMates from a part window: with the part's window and the assembly's window side
by side (Window > Tile), pick a face, edge or vertex in the part's window and drag it into the
assembly's window. The part goes in as a component and the entity dropped on gets the SmartMate
(Coincident for flat faces, Concentric for round ones, peg-in-hole for two round edges...), as an
Alt-drag in the assembly makes it. Undo takes back the mate ("SmartMates"), then the insert
("Insert Component").

The drag starts only on an entity that is already picked (a plain drag elsewhere still rotates or
box-selects as before). A drop on empty space inserts the component there with no mate.

Off by default until the PC check passes: Preferences parameter "SmartMatesFromPartWindow"
(FreeWorks params) = True. install() (asmui calls it when it loads) watches the 3D views.
"""

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

PARAM = "SmartMatesFromPartWindow"
MIME = "application/x-freeworks-partentity"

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
        from . import paths
        return paths.params().GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- the core
def source_element(target, picked):
    """The name ("Face3") of target's own element that is the picked one (a shape from the part's
    window), else None: the same sub-shape, else the one of its kind at the same place and size."""
    if picked is None or picked.isNull() or target is None:
        return None
    if target.TypeId == "App::Part":        # several bodies: the one the element is on, then its name there
        for name in target.getSubObjects():
            inner = target.getSubObject(name, retType=1)
            found = source_element(inner, picked) if inner is not None else None
            if found:
                return name + found
        return None
    shape = target.Shape
    kind = picked.ShapeType
    items = {"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}.get(kind)
    if not items:
        return None
    for i, s in enumerate(items, 1):
        try:
            if s.isSame(picked):
                return "%s%d" % (kind, i)
        except Exception:
            continue

    if kind == "Vertex":
        near = min(range(len(items)), key=lambda k: (items[k].Point - picked.Point).Length)
        tol = 1e-6 * max(1.0, shape.BoundBox.DiagonalLength)
        return "Vertex%d" % (near + 1) if (items[near].Point - picked.Point).Length <= tol else None
    # the feature's face may have merged with another in the body (a fused bottom): the body's
    # element that shares the most of it
    best, best_m = None, 0.0
    for i, s in enumerate(items, 1):
        try:
            if not s.BoundBox.intersect(picked.BoundBox):
                continue
            c = s.common(picked)
            m = c.Area if kind == "Face" else c.Length
        except Exception:
            continue
        if m > best_m:
            best, best_m = i, m
    size = picked.Area if kind == "Face" else picked.Length
    return "%s%d" % (kind, best) if best is not None and best_m > 0.5 * size else None


def picked_shape(doc_name, obj_name, sub):
    """The picked element's shape in its own document's coordinates."""
    try:
        obj = App.getDocument(doc_name).getObject(obj_name)
        return obj.getSubObject(sub) if obj is not None and sub else None
    except Exception:
        return None


def drop_insert(asm, doc_name, obj_name, sub, target_ref=None, point=None):
    """Insert the part of doc_name into asm (at point) and SmartMate its picked element (obj_name,
    sub) with target_ref (component, element) when there is one. Returns (component, mate or None)."""
    from . import asmcore as ac
    src = App.getDocument(doc_name)
    part = ac.part_object(src)
    if part is None:
        return None, None
    elem = source_element(part, picked_shape(doc_name, obj_name, sub))
    doc = asm.Document
    doc.openTransaction("Insert Component")
    joint = None
    try:
        place = App.Placement(point, App.Rotation()) if point is not None else None
        link = ac.insert(asm, part, place)
        doc.recompute()
        if elem and target_ref is not None and target_ref[0] is not link:
            from . import asmpm
            joint = asmpm.smart_mate(asm, (link, elem), target_ref)
    finally:
        doc.commitTransaction()
    return link, joint


# --------------------------------------------------------------------------- the part's window
def _view_of(widget):
    """The FreeCAD 3D view and document that own a GL widget."""
    mdi = widget
    while mdi is not None and not isinstance(mdi, QtWidgets.QMdiSubWindow):
        mdi = mdi.parentWidget()
    for d in App.listDocuments().values():
        try:
            g = Gui.getDocument(d.Name)
            for v in g.mdiViewsOfType("Gui::View3DInventor"):
                if v.graphicsView().viewport() is widget or v.graphicsView() is widget:
                    return v, d, mdi
        except Exception:
            continue
    return None, None, mdi


def _pick_at(view, widget, pos):
    dpr = widget.devicePixelRatioF()
    info = view.getObjectInfo((int(pos.x() * dpr), int((widget.height() - pos.y()) * dpr)))
    if not info:
        return None
    return info.get("Document"), info.get("Object"), info.get("Component") or ""


def _is_assembly(doc):
    try:
        from . import asmcore as ac
        return doc is not None and ac.assembly_of(doc) is not None
    except Exception:
        return False


class _Watch(QtCore.QObject):
    def __init__(self):
        super().__init__()
        self.press = None

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        try:
            return self._event(obj, event)
        except Exception as _fw_err:
            _fw_log("asmpartdrag:event", _fw_err)
            return False

    def _event(self, obj, event):
        t = event.type()
        if not enabled():
            return False
        if t in (QtCore.QEvent.DragEnter, QtCore.QEvent.DragMove) and event.mimeData().hasFormat(MIME):
            view, doc, _mdi = _view_of(obj)
            if _is_assembly(doc):
                event.acceptProposedAction()
                return True
            return False
        if t == QtCore.QEvent.Drop and event.mimeData().hasFormat(MIME):
            view, doc, mdi = _view_of(obj)
            if not _is_assembly(doc):
                return False
            raw = bytes(event.mimeData().data(MIME)).decode().split("\n")
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            event.acceptProposedAction()
            QtCore.QTimer.singleShot(0, lambda: drop(obj, doc, mdi, raw, pos))
            return True
        if t == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
            self.press = None
            view, doc, _mdi = _view_of(obj)
            if view is None or _is_assembly(doc):
                return False
            pick = _pick_at(view, obj, event.pos())
            if pick and pick[2] and Gui.Selection.isSelected(App.getDocument(pick[0]).getObject(pick[1]), pick[2]):
                self.press = (obj, QtCore.QPoint(event.pos()), pick)
            return False
        if t == QtCore.QEvent.MouseMove and self.press is not None and self.press[0] is obj:
            if (event.pos() - self.press[1]).manhattanLength() < QtWidgets.QApplication.startDragDistance():
                return False
            _w, _p, pick = self.press
            self.press = None
            data = QtCore.QMimeData()
            data.setData(MIME, QtCore.QByteArray("\n".join(pick).encode()))
            drag = QtGui.QDrag(obj)
            drag.setMimeData(data)
            drag.exec_(QtCore.Qt.CopyAction)
            return True
        if t == QtCore.QEvent.MouseButtonRelease:
            self.press = None
        return False


def drop(widget, doc, mdi, raw, pos):
    """The drop in the assembly's window: that window comes forward, the component goes in."""
    from . import asmcore as ac
    if len(raw) != 3:
        return None
    asm = ac.assembly_of(doc)
    if asm is None:
        return None
    try:
        if mdi is not None and mdi.mdiArea() is not None:
            mdi.mdiArea().setActiveSubWindow(mdi)
        App.setActiveDocument(doc.Name)
        Gui.ActiveDocument = Gui.getDocument(doc.Name)
    except Exception as _fw_err:
        _fw_log("asmpartdrag:activate", _fw_err)
    try:
        from . import designlib
        if not designlib._saved(doc):
            return None
    except Exception as _fw_err:
        _fw_log("asmpartdrag:saved", _fw_err)
    target, point = None, None
    try:
        from . import asmui
        refs = asmui._refs_at(asm, widget, pos)
        target = refs[0] if refs else None
        from . import designlib
        _pick, point = designlib.drop_target(widget, pos)
    except Exception as _fw_err:
        _fw_log("asmpartdrag:target", _fw_err)
    link, joint = drop_insert(asm, raw[0], raw[1], raw[2], target, point)
    try:
        from . import asmui
        asmui.refresh()
    except Exception:
        pass
    return link, joint


_WATCH = None
_TIMER = None


def watch_views():
    global _WATCH
    if _WATCH is None:
        _WATCH = _Watch()
    for w in Gui.getMainWindow().findChildren(QtWidgets.QWidget):
        if w.inherits("QOpenGLWidget") and not w.property("fwPartDrag"):
            w.setAcceptDrops(True)
            w.installEventFilter(_WATCH)
            w.setProperty("fwPartDrag", True)


def install(AU=None):
    """Watch the 3D views (new windows too) while the switch is on."""
    global _TIMER
    if _TIMER is not None or not App.GuiUp:
        return

    def tick():
        if enabled():
            try:
                watch_views()
            except Exception as _fw_err:
                _fw_log("asmpartdrag:watch", _fw_err)
    _TIMER = QtCore.QTimer()
    _TIMER.setInterval(2000)
    _TIMER.timeout.connect(tick)
    _TIMER.start()
