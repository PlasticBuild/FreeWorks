# SPDX-License-Identifier: LGPL-2.1-or-later
"""A dragged point takes its shape along step by step.

While a point is dragged FreeCAD works every place of the pointer out from the shape as it was when the drag began. It has a
way to go on from the last place instead (Preferences > Sketcher > "Improve solving while dragging"), but only after the
pointer has gone 20 times as far as its first step, and that first step is measured from a place left over from before: in
practice never. So a slot or a line with a tangent arc grew to many times its size, or jumped away, after a few millimetres.

Here that first step is made very small, once for each open sketch: the point is told to stay where it is, then FreeCAD gets one
move for which the pointer stands next to the point (the camera is shifted for that long, unseen; nothing is drawn). From
then on FreeCAD goes on from the last place at every move. A fast move of the mouse is handed on in short steps, as many
as there is time for.

A whole line or arc is dragged FreeCAD's way. Now and then FreeCAD finds no shape for a place of the pointer then, and showed the
sketch as it was before the drag for that long; or it refused the drop, and the drag was lost. Here the last shape stays until
there is one again, and a refused drop is made once more in short steps (redrop).

Off: Mod/Sketcher/General FwDragSteps = false, or FreeCAD's own setting."""
import time

import FreeCAD as App
from PySide import QtCore, QtGui, QtWidgets

from .. import events
from . import draglimit

_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher"
_E = QtCore.QEvent
NEXT_TO = 0.01          # pixels between the point and the pointer for the small first step
STEP = 2.0              # pixels: the longest step a move is handed on in
TIME = 0.03             # seconds for the steps of one move
_ready = {}             # the sketch's full name: the sketch, when its first step is small
_dragging = [None]      # the sketch in which FreeCAD drags now: what it writes then changes nothing about that


def on():
    grp = App.ParamGet(_GROUP)
    return grp.GetBool("RecalculateInitialSolutionWhileDragging", True) \
        and App.ParamGet(_GROUP + "/General").GetBool("FwDragSteps", True)


def forget(sketch):
    """A move made by code starts the count again."""
    _ready.pop(sketch.FullName, None)


class _Moves:
    def slotChangedObject(self, obj, prop):
        if prop != "Geometry" or not _ready:
            return
        if obj is not _dragging[0]:
            _ready.pop(obj.FullName, None)


_watch = None


class Steps:
    """One drag (dragwatch.DragSession): the steps of a point, and the sides that must not turn round (draglimit)."""

    def __init__(self, session):
        self.s = session
        self.at = None              # the pointer (in the view) at the last move that was handed on
        self.each = 0.0             # seconds one move takes
        self.small = session.pos is None or not on()        # the first step is small (a whole curve's drag has no use for it)
        self.split = not self.small
        self.moved = False
        self.limit = draglimit.Limit(session)
        self.rest = None            # the last move, while the shape is still on its way to it
        self.good = None            # a whole curve's drag: the last place of the pointer that FreeCAD found a shape for,
        self.stuck = None           # the same, while it finds none for the pointer's place
        self.drop = None            # and the place of a drop that has to move something
        self.node = self.ends = None
        if session.pos is None and on():
            node = draglimit.points(session.view)
            ends = draglimit.vertices(session.sketch, [session.geo]).get(session.geo, {})
            if node is not None and 1 in ends and 2 in ends:
                self.node, self.ends = node, (ends[1], ends[2])
                self.began = self.last = self._places()

    def _places(self):
        return [self.node.point[i].getValue()[:2] for i in self.ends]

    def before(self, event):
        """Called with every move of the drag before FreeCAD has it. True: FreeCAD has had it, in another way."""
        s, at = self.s, QtCore.QPointF(event.position())
        last, self.at = self.at, at
        if not self.moved and s.start == event.globalPosition().toPoint():
            return False
        self.moved = True           # (FreeCAD's drag begins before the pointer has gone as far as s.dragged asks for)
        _dragging[0] = s.sketch
        limit, self.rest = self.limit, None
        if not self.small:
            self._small_step(event)
            if not limit.active:
                return False
        if limit.active:
            if limit.at is None:
                # (from the press on: the first move of a fast hand is a long one too)
                limit.begin(QtCore.QPointF(s.quarter.mapFromGlobal(s.start)))
                if limit.near(at):
                    self._send(event, limit.at)     # FreeCAD's drag begins with this one,
                    self._send(event, limit.at)     # and with this one the point jumps to the pointer
                    limit.begin(limit.at)
            limit.catch_up()
            if limit.go(at, lambda place: self._send(event, place)):
                if limit.late:
                    self.rest = QtGui.QMouseEvent(_E.MouseMove, at, event.globalPosition(), QtCore.Qt.NoButton, event.buttons(), event.modifiers())
                    QtCore.QTimer.singleShot(0, self._catch_up)
                return True
        if last is not None and self.split:
            way = at - last
            far = (way.x() ** 2 + way.y() ** 2) ** 0.5
            n = int(far / STEP)
            if self.each:
                n = min(n, int(TIME / self.each))
            for k in range(1, n):
                t = time.perf_counter()
                self._send(event, last + way * (k / n))
                self.each = max(self.each * 0.7, time.perf_counter() - t)
        if self.node is not None and self._keep(event, at):
            return True
        if limit.active:
            limit.passed(at)
        return self.node is not None

    def _keep(self, event, at):
        """Hands a whole curve's move on. True when FreeCAD has no shape for that place: the drag stands at the last good one.
        (FreeCAD shows the sketch as it was before the drag then, or leaves the last shape.)"""
        self._send(event, at)
        now, was = self._places(), self.last
        way = event.globalPosition().toPoint() - self.s.start
        if self.good is None or way.manhattanLength() < 2 or now not in (self.began, was):
            self.last, self.stuck = now, None
            self.good = at if now != self.began else None       # (None: the drag begins, or the pointer is back where it began)
            return False
        if now != was:
            self._send(event, self.good)
        self.stuck = self.good
        if self.limit.active:
            self.limit.back(self.good)
        return True

    def redrop(self):
        """FreeCAD refused the drop of a whole curve that was seen to move: the same way again, in short steps, each from the shape
        of the one before. True when the curve moved."""
        s = self.s
        if self.drop is None:
            return False
        start = QtCore.QPointF(s.quarter.mapFromGlobal(s.start))
        a, b = (s.plane_point(*s.event_pixel(s.quarter.mapToGlobal(p.toPoint()))) for p in (start, self.drop))
        if a is None or b is None:
            return False
        way, far = App.Vector(b[0] - a[0], b[1] - a[1], 0), (self.drop - start)
        n = max(1, int((far.x() ** 2 + far.y() ** 2) ** 0.5 / draglimit.LONGEST) + 1)
        sketch, doc, moved = s.sketch, s.sketch.Document, False
        doc.openTransaction(QtCore.QCoreApplication.translate("Command", "Drag Curve"))
        try:
            for _ in range(n):
                sketch.moveGeometries([(s.geo, 0)], way / n, True)
                moved = True
        except ValueError:
            pass                    # (as far as it goes)
        finally:
            forget(sketch)
            if moved:
                doc.commitTransaction()
            else:
                doc.abortTransaction()
        return moved

    def _catch_up(self, time_left=draglimit.TIME):
        """The rest of the way to where the pointer stands, when no newer move has come."""
        move = self.rest
        if move is None or _dragging[0] is not self.s.sketch:
            return
        self.limit.go(move.position(), lambda place: self._send(move, place), time_left)
        if self.limit.late:
            QtCore.QTimer.singleShot(0, self._catch_up)
        else:
            self.rest = None

    def arrive(self):
        """The button goes up: the shape goes all of the way first."""
        until = time.perf_counter() + 1.0
        while self.rest is not None and time.perf_counter() < until:
            self._catch_up(until - time.perf_counter())
        self.rest = None
        if self.node is not None and self._places() != self.began:
            self.drop = self.held() or self.at

    def held(self):
        """Where the drag stands (in the view) when a side holds it back from the pointer, else None."""
        if self.stuck is not None:
            return self.stuck
        return self.limit.held if self.limit.active else None

    def release(self, event):
        """The button let go while a side holds the drag back: FreeCAD drops where the drag stands."""
        at = self.held()
        away = at - event.position()
        let_go = QtGui.QMouseEvent(_E.MouseButtonRelease, at, event.globalPosition() + away, event.button(), event.buttons(), event.modifiers())
        events.pass_on(self.s.quarter, let_go)

    def _small_step(self, event):
        s = self.s
        name = s.sketch.FullName
        if _ready.get(name) is s.sketch:
            self.small = True
            return
        if not getattr(self, "told", False):
            self.told = True
            self.point = s.sketch.getPoint(s.geo, s.pos)
            s.sketch.moveGeometry(s.geo, s.pos, self.point, False)
        x, y = s.event_pixel(event.globalPosition().toPoint())
        here = s.plane_point(x, y)
        if here is None:
            return
        off = App.Vector(self.point.x + NEXT_TO * s.pixel_size(x, y) - here[0], self.point.y - here[1], 0)
        origin = s.matrix.multVec(App.Vector())
        off = s.matrix.multVec(off) - origin
        camera = s.view.getCameraNode()
        old = camera.position.getValue().getValue()
        quiet = camera.enableNotify(False)
        try:
            camera.position.setValue(old[0] + off.x, old[1] + off.y, old[2] + off.z)
            self._send(event, event.position())     # FreeCAD's drag begins with one of these,
            self._send(event, event.position())     # and this one is its first step
        finally:
            camera.position.setValue(*old)
            camera.enableNotify(quiet)
        _ready[name] = s.sketch
        self.small = True

    def _send(self, event, at):
        s = self.s
        away = at - event.position()
        move = QtGui.QMouseEvent(_E.MouseMove, at, event.globalPosition() + away, QtCore.Qt.NoButton, event.buttons(), event.modifiers())
        events.pass_on(s.quarter, move)
        # (FreeCAD puts a move off that follows another one closely; this makes it handle the move now)
        QtCore.QCoreApplication.sendEvent(s.quarter, _E(_E.User))


def over():
    _dragging[0] = None


def start():
    global _watch
    if _watch is None:
        _watch = _Moves()
        App.addDocumentObserver(_watch)
