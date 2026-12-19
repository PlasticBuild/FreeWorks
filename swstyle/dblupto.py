"""Extrude / Cut-Extrude page: a double-click on a model face sets the end condition to Up To Surface
and uses that face, as SOLIDWORKS does.

Direction 1 takes it (SOLIDWORKS read 101), unless Direction 2 is on and its face box is waiting for
a pick. With Up To Surface / Offset From Surface already set, a double-click on the face already in the
box takes it out (read 101 d); on another face, Offset From Surface keeps its offset.
The pick goes through the page's own handlers, so the result is the same as picking
"Up To Surface" in the list and then clicking the face (undo, Cancel and OK included).

Switch: Mod/FreeWorks ExtrudeDoubleClickUpToSurface (default on).
"""
import weakref

from PySide import QtCore

_NAME = "extrudedblupto"
_live = None          # weak reference to the open page's ExtrudeFields
_gen = [0]            # which arm() is current: an older page's destroyed signal must not disarm a newer page


def enabled():
    try:
        from . import paths
        return paths.params().GetBool("ExtrudeDoubleClickUpToSurface", True)
    except Exception:
        return True


def _fw_log(where, err):
    try:
        import FreeCAD as App
        App.Console.PrintLog("FreeWorks %s: %s\n" % (where, err))
    except Exception:
        pass


def arm(fields):
    """Called by pmfields.ExtrudeFields once its page is built."""
    global _live
    if not enabled():
        return
    _live = weakref.ref(fields)
    _gen[0] += 1
    mine = _gen[0]
    try:
        from . import events
        events.register(_NAME, (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick,
                                QtCore.QEvent.MouseButtonRelease), _event, first=True)
    except Exception as err:
        _fw_log("dblupto.arm", err)
    try:
        fields.destroyed.connect(lambda *_a, g=mine: _disarm(g))
    except Exception as err:
        _fw_log("dblupto.destroyed", err)


def _disarm(gen=None):
    global _live
    if gen is not None and gen != _gen[0]:
        return                      # a newer page is armed; leave its handler alone
    _live = None
    _eat_release[0] = 0
    try:
        from . import events
        events.unregister(_NAME)
    except Exception as err:
        _fw_log("dblupto.disarm", err)


def _fields():
    fields = _live() if _live is not None else None
    if fields is None:
        return None
    try:
        from .pmfields import _alive
        if not _alive(fields.end) or fields.obj is None:
            return None
        import FreeCADGui as Gui
        edit = Gui.ActiveDocument.getInEdit() if Gui.ActiveDocument is not None else None
        if edit is None or edit.Object is not fields.obj:
            return None
    except Exception:
        return None
    return fields


def _face_at(widget, event):
    import FreeCADGui as Gui
    try:
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
    except Exception:
        pos = event.pos()
    ratio = widget.devicePixelRatioF()
    view = Gui.ActiveDocument.ActiveView
    info = view.getObjectInfo((int(pos.x() * ratio), int((widget.height() - pos.y()) * ratio)))
    if not info:
        return None
    sub = info.get("SubName") or info.get("Component") or ""
    element = sub.split(".")[-1]
    if not element.startswith("Face"):
        return None
    return info.get("Document"), info.get("Object"), sub


_press_face = [None]   # the box's face when the double-click's first press came (that click may change it)
_eat_release = [0]    # time (ms) until which the double-click's own release is eaten; 0 = none


def _direction2(fields):
    """SOLIDWORKS read (101)(c): the double-click goes to Direction 1, even when Direction 2's list was
    just opened. Direction 2 takes it only when its own face box is waiting for a pick."""
    side2 = getattr(fields, "side2", None)
    if side2 is None:
        return None
    try:
        if side2._on() and getattr(side2, "face_active", False) and not getattr(fields, "face_active", False):
            return side2
    except Exception as err:
        _fw_log("dblupto.side2", err)
    return None


def _same_face(ref, holder, element):
    """ref = the box's face as it was at the double-click's first press."""
    try:
        return bool(ref) and ref[0] is holder and list(ref[1]) == [element]
    except Exception:
        return False


def apply(fields, doc_name, name, sub):
    """Up To Surface + this face, on the direction that takes it. Returns 1 or 2, or None."""
    from .pmfields import _face_ref
    if _face_ref(fields.obj, name, sub) is None:
        return None
    side2 = _direction2(fields)
    if side2 is not None:
        index = side2.end.findText("Up To Surface")
        if index < 0:
            return None
        side2.end.setCurrentIndex(index)
        side2._picked(index)
        side2._face_picked(name, sub)
        return 2
    current = fields.current()
    if current in ("Up To Surface", "Offset From Surface"):
        holder, element, _plane = _face_ref(fields.obj, name, sub)
        if _same_face(_press_face[0], holder, element):
            fields._clear_face()            # read (101)(d): the face already in the box comes out (a toggle)
            return 1
        if current == "Offset From Surface":
            fields._face_picked(doc_name, name, sub)    # read (101)(d): the end condition and offset stay
            return 1
    index = fields.end.findText("Up To Surface")
    if index < 0:
        return None
    fields.end.setCurrentIndex(index)
    fields._end_picked(index)
    fields._face_picked(doc_name, name, sub)
    return 1


def _now():
    return QtCore.QDateTime.currentMSecsSinceEpoch()


def _clear_selection():
    try:
        import FreeCADGui as Gui
        Gui.Selection.clearSelection()
    except Exception as err:
        _fw_log("dblupto.clear", err)


def _event(obj, event):
    if event.type() == QtCore.QEvent.MouseButtonPress:
        if event.button() == QtCore.Qt.LeftButton:
            fields = _fields()
            if fields is not None:
                try:
                    ref = getattr(fields.obj, "UpToFace", None)
                    _press_face[0] = (ref[0], list(ref[1])) if ref else None
                except Exception:
                    _press_face[0] = None
        return False
    if event.type() == QtCore.QEvent.MouseButtonRelease:
        if _eat_release[0] and event.button() == QtCore.Qt.LeftButton:
            due, _eat_release[0] = _eat_release[0], 0        # one release only, wherever it lands
            if _now() > due:
                return False
            try:
                from .instant3d import _viewport
                return obj is _viewport()       # the double-click's release: no click-select on the face
            except Exception:
                return False
        return False
    if event.button() != QtCore.Qt.LeftButton:
        return False
    if event.modifiers() & (QtCore.Qt.ControlModifier | QtCore.Qt.ShiftModifier | QtCore.Qt.AltModifier):
        return False
    fields = _fields()
    if fields is None:
        if _live is not None and _live() is None:
            _disarm()
        return False
    try:
        from .instant3d import _viewport
        widget = _viewport()
        if widget is None or obj is not widget:
            return False
        hit = _face_at(widget, event)
        if hit is None:
            return False
        doc_name, name, sub = hit
        if doc_name != fields.obj.Document.Name or name == fields.obj.Name:
            return False
        done = apply(fields, doc_name, name, sub) is not None
        if done:
            _eat_release[0] = _now() + 1000
            QtCore.QTimer.singleShot(0, _clear_selection)      # the double-click's own press picked the face
        return done
    except Exception as err:
        _fw_log("dblupto.event", err)
        return False
