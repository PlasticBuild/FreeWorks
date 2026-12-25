# SPDX-License-Identifier: LGPL-2.1-or-later
"""The line, point or dimension under the pointer in an open sketch, in a 3D view that is taller than wide.

FreeCAD's sketch editor looks for it on screen with the same function that gives wrong pixels in a tall view
(viewpixel.py): away from the middle of the view it finds another line, or none. It takes a click from what the last
hover found, so only the hover and the press have to look right. While FreeCAD handles one of them, the camera is given the
same picture in the terms that function reads right: the full height of the view, mapped as it is. The picture does not
change, nothing is drawn with it and nobody is told of it; the camera has its own values back before the event is over.

Only while a sketch is open in a tall view: in a wide one no handler is there. FreeCAD's own drawing tools read the
pointer's place in the same step and are left as they are, and so is a drag.

Off: Mod/Sketcher/General FwTallViewPicks = false."""
import math

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from .. import events, viewpixel
from . import toolbase
from ..safeguards import valid

_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
_SWITCH = "FwTallViewPicks"
_E = QtCore.QEvent
_NEAR = 2               # pixels: the pointer still is where the last hover looked
_now = []               # the _Tall at work, one for each tall view with an open sketch
_held = {}              # document name: the view (and its viewport) its open sketch is in
_watch = None


def _log(site, error):
    App.Console.PrintLog("FreeCAD tallpick %s: %s\n" % (site, error))


class _Suited:
    """with _Suited(view): the camera's picture of a tall view, put so that FreeCAD's pixels come out right."""

    def __init__(self, view):
        self.view = view
        self.camera = None

    def __enter__(self):
        w, h = self.view.getSize()
        if w >= h or w < 2:
            return self
        camera = self.view.getCameraNode()
        self.was = _size(camera).getValue(), camera.aspectRatio.getValue(), camera.viewportMapping.getValue()
        self.full, self.tall, self.place = None, float(h) / w, _place(camera)
        self.camera, self.quiet = camera, camera.enableNotify(False)        # nobody is told, nothing is drawn
        viewpixel.suited(True)
        try:
            _size(camera).setValue(_times(camera, self.was[0], self.tall))
            self.full = _size(camera).getValue()
            camera.aspectRatio.setValue(1.0 / self.tall)
            camera.viewportMapping.setValue(camera.LEAVE_ALONE)
        except Exception:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_error):
        camera, self.camera = self.camera, None
        if camera is None:
            return False
        viewpixel.suited(False)
        changed = False
        try:
            now = _size(camera).getValue()
            changed = _place(camera) != self.place or self.full not in (None, now)
            # a zoom by somebody who heard of the hover stays, in the camera's own terms
            _size(camera).setValue(self.was[0] if self.full in (None, now) else _times(camera, now, 1.0 / self.tall))
        finally:
            self._settings(camera)
            camera.enableNotify(self.quiet)
        other = self.view.getCameraNode()
        if other != camera:                 # parallel to perspective or back meanwhile: FreeCAD copies the settings
            _size(other).setValue(_times(other, _size(other).getValue(), 1.0 / self.tall))
            self._settings(other)
        elif changed:
            camera.touch()
        return False

    def _settings(self, camera):
        camera.aspectRatio.setValue(self.was[1])
        camera.viewportMapping.setValue(self.was[2])


def _size(camera):
    return camera.height if hasattr(camera, "height") else camera.heightAngle


def _times(camera, size, k):
    return size * k if hasattr(camera, "height") else 2.0 * math.atan(math.tan(size / 2.0) * k)


def _place(camera):
    return camera.position.getValue().getValue(), camera.orientation.getValue().getValue(), camera.focalDistance.getValue()


class _Tall(QtCore.QObject):
    """The handler of one tall view in which a sketch is open."""

    TYPES = (_E.MouseMove, _E.MouseButtonPress, _E.MouseButtonDblClick, _E.MouseButtonRelease, _E.Wheel, _E.Leave, _E.KeyPress)

    def __init__(self, view, viewport):
        super().__init__(viewport)
        self.view, self.viewport, self.quarter = view, viewport, view.graphicsView()
        self.at = None              # where the last hover looked, in the view
        self.waiting = None         # the newest of the moves that came faster than they can be handled
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(0)
        self.timer.timeout.connect(self.flush)

    def handle(self, obj, event):
        """Runs when nobody else wants the event. True: FreeCAD has had it."""
        # a mouse event of the viewport goes on to the view itself, where FreeCAD takes it: everybody who watches the
        # viewport (the pages that take a free click, for one) has had it by then, with the camera as it was
        if obj is not self.quarter:
            return False
        kind = event.type()
        if kind == _E.MouseMove and event.buttons() == QtCore.Qt.NoButton and not self._own_tool():
            # as FreeCAD does it: the first move at once, of those that follow only the newest, once Qt has a moment
            if self.timer.isActive():
                self.waiting = event.clone()
            else:
                self.timer.start()
                self._hover(event)
            event.accept()
            return True
        self.flush()
        if kind not in (_E.MouseButtonPress, _E.MouseButtonDblClick) or not valid(self.quarter) \
                or event.button() not in (QtCore.Qt.LeftButton, QtCore.Qt.RightButton) or self._own_tool():
            return not valid(self.quarter)          # a drag, the view being turned: nothing is looked for
        # a press: FreeCAD takes what the last hover found here
        at = event.position()
        if self.at is None or (at - self.at).manhattanLength() > _NEAR:
            self._hover(QtGui.QMouseEvent(_E.MouseMove, at, event.globalPosition(), QtCore.Qt.NoButton, QtCore.Qt.NoButton,
                                          event.modifiers()))
        if self._something():
            return False            # it counts; and this may open a dialog, which must not find the camera changed
        with _Suited(self.view):
            events.pass_on(self.quarter, event)
        event.accept()              # it has gone all the way: Qt must not hand it to the view's parents again
        return True

    def flush(self):
        self.timer.stop()
        event, self.waiting = self.waiting, None
        if event is not None and valid(self.quarter):
            self._hover(event)

    def _hover(self, event):
        self.at = QtCore.QPointF(event.position())
        with _Suited(self.view):
            events.pass_on(self.quarter, event)
            # FreeCAD puts a move off that follows another one closely; an event of this kind makes it handle the move now
            QtCore.QCoreApplication.sendEvent(self.quarter, QtCore.QEvent(_E.User))

    def _own_tool(self):
        """One of FreeCAD's own sketch tools is drawing (its picture cursor is on the view, and it is none of ours): it
        reads the pointer's place in the same step."""
        return self.viewport.cursor().shape() == QtCore.Qt.BitmapCursor and toolbase.active() is None

    @staticmethod
    def _something():
        try:
            return any(Gui.Selection.getPreselection().SubElementNames)
        except Exception:
            return False


def _open_views():
    """(view, viewport) of every 3D view in which a sketch is being edited: each document can have one open, and
    Gui.editDocument() names only one of them."""
    found = []
    names = App.listDocuments()
    for name in set(_held).difference(names):
        del _held[name]
    for name in names:
        try:
            gdoc = Gui.getDocument(name)
        except Exception:
            continue                # opened without a window
        view = gdoc.ActiveView
        if hasattr(view, "getCameraNode"):
            obj = getattr(gdoc.getInEdit(), "Object", None)
            if obj is not None and obj.isDerivedFrom("Sketcher::SketchObject"):
                _held[name] = view, view.graphicsView().viewport()
            else:
                _held.pop(name, None)
        # else a sheet or a drawing of this document was used last: FreeCAD names no open sketch then, but it still is
        if name in _held and valid(_held[name][1]):
            found.append(_held[name])
    return found


def _handle(obj, event):
    """events.set_last: to the handler of the view the event is for."""
    for tall in tuple(_now):
        if obj is tall.quarter:
            return tall.handle(obj, event)
    return False


def look(*_args):
    """Puts a handler in for every open sketch in a tall view, and takes it out otherwise."""
    found = []
    try:
        if App.ParamGet(_GROUP).GetBool(_SWITCH, True):
            found = _open_views()
    except Exception as error:
        _log("view", error)
    if found:
        events.register("tallpick", (_E.Resize,), _resized)
    else:
        events.unregister("tallpick")
    tall = [one for one in found if viewpixel.errs(one[0], *one[0].getSize())]
    for old in tuple(_now):
        if not valid(old) or not any(old.viewport is port for _view, port in tall):
            _now.remove(old)
            if valid(old):
                old.timer.stop()
                old.deleteLater()
    for view, port in tall:
        if not any(old.viewport is port for old in _now):
            _now.append(_Tall(view, port))
    events.set_last(_handle if _now else None, _Tall.TYPES)


def _resized(_obj, _event):
    _later()
    return False


_timer = None


def _later(*_args):
    global _timer
    if not valid(_timer):
        _timer = QtCore.QTimer(QtWidgets.QApplication.instance())
        _timer.setSingleShot(True)
        _timer.setInterval(0)
        _timer.timeout.connect(look)
    if not _timer.isActive():
        _timer.start()


class _Edits:
    def slotInEdit(self, _vp):
        _later()

    def slotResetEdit(self, vp):
        _held.pop(getattr(getattr(getattr(vp, "Object", None), "Document", None), "Name", None), None)
        _later()

    def slotActivateDocument(self, _doc):
        _later()


def start():
    global _watch
    if _watch is None:
        _watch = _Edits()
        Gui.addDocumentObserver(_watch)
        area = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
        if area is not None:        # back from a sheet or a drawing to the 3D view of the same document: nobody else tells
            area.subWindowActivated.connect(_later)
        _later()
