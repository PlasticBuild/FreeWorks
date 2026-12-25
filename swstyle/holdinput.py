# SPDX-License-Identifier: LGPL-2.1-or-later
"""What the user types or clicks while the part rebuilds waits until the rebuild is done, as in SolidWorks.

FreeCAD 26.3 turns the event loop inside a rebuild (so Esc can stop it). A page took such input at once: a second
value typed while the preview was still building changed the feature half-way through, its second rebuild was refused
because one was running, and the feature stayed "up to date" with a wrong shape (three ribs of 10, 10 and 1.5 mm).
Other input FreeCAD swallowed: a click on the green check left the page open, and a drag arrow let go in that moment
stuck to the pointer.

Here the keys and clicks are kept, in order, and given to FreeCAD again once the rebuild is over. Kept are only those
that arrive inside a rebuild and are meant for a window that takes input then: with a dialog or a menu open nothing is
held. Esc is never held, and throws away what was kept. A click whose target is gone by then is dropped; one whose
target has moved goes to where it is now. The filter is on only while a rebuild runs, so it costs nothing in between.

If something keeps saying that a rebuild runs while FreeCAD is idle, the input is let through after LIMIT looks (about
30 s) and nothing is held again in this session. Switch HoldInputInRebuild, on by default (read at every rebuild).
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

import time

import FreeCAD as App
from PySide import QtCore, QtGui, QtWidgets

try:
    from shiboken6 import isValid as _alive
except ImportError:
    def _alive(_obj):
        return True

E = QtCore.QEvent
MOUSE = (E.MouseButtonPress, E.MouseButtonRelease, E.MouseButtonDblClick, E.MouseMove)
KEYS = (E.KeyPress, E.KeyRelease)
HELD = frozenset(MOUSE + KEYS + (E.Wheel, E.ContextMenu, E.ShortcutOverride))
MODIFIERS = (QtCore.Qt.Key_Shift, QtCore.Qt.Key_Control, QtCore.Qt.Key_Alt, QtCore.Qt.Key_Meta, QtCore.Qt.Key_AltGr)
COUNTS = {"held": 0, "given": 0, "dropped": 0}
LIMIT = [1500]                  # looks, one every 20 ms, without a pause between them


def _main():
    import FreeCADGui
    return FreeCADGui.getMainWindow()


def _rebuilding():
    from . import safetimer
    return safetimer.rebuilding()


def _dialog():
    return QtWidgets.QApplication.activeModalWidget() or QtWidgets.QApplication.activePopupWidget()


class _Kept:
    """One event, with the window it went to and the widget under the pointer."""

    def __init__(self, window, event):
        self.window = window
        self.event = event.clone()
        self.type = event.type()
        self.target = self.at = None
        if self.type in MOUSE:
            self.pos = event.globalPosition()
            self.target = QtWidgets.QApplication.widgetAt(self.pos.toPoint())
            if self.target is not None:
                self.at = self.target.mapToGlobal(QtCore.QPoint(0, 0))


class _Hold(QtCore.QObject):
    def __init__(self):
        super().__init__()
        self.kept = []
        self.on = False
        self.passing = False                    # the next event at a window is one that is given back
        self.skip = False                       # the click being given back is dropped up to its release
        self.sending = False                    # what was given back last is still at work
        self.waits = 0                          # looks since then
        self.looks = 0                          # how often in a row a rebuild was still said to run
        self.last = 0.0
        self.given_up = False
        self.timer = QtCore.QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.give)

    def start(self):
        """Something is about to rebuild. The timer looks whether it did, and is over, and takes the filter off."""
        if self.given_up:
            return
        self.on = True
        self.first()
        if not self.timer.isActive():
            self.timer.start(0)

    def first(self):
        """The newest filter is asked first. FreeCAD puts its own on for each step of a rebuild, and that one swallows
        keys and clicks: so this one goes in front again and again while a rebuild runs."""
        app = QtWidgets.QApplication.instance()
        if app is not None and self.on:
            from . import safeguards
            if safeguards.is_newest(self):
                safeguards.to_front(app, self)      # (thousands of times in one rebuild: nothing to write down again)
            else:
                app.installEventFilter(self)

    def stop(self):
        app = QtWidgets.QApplication.instance()
        if app is not None and self.on:
            app.removeEventFilter(self)
        self.on = False

    def eventFilter(self, watched, event):
        try:
            if event.type() not in HELD:
                self.first()
                return False
            if not watched.isWindowType():
                return False
            if self.passing:
                self.passing = False
                return False
            if _dialog():
                return False
            if self.given_up or (not self.kept and not _rebuilding()):
                return False
            return self.keep(watched, event)
        except Exception as _fw_err:
            _fw_log("holdinput.py:filter", _fw_err)
            return False

    def keep(self, window, event):
        kind = event.type()
        self.first()
        if kind in KEYS or kind == E.ShortcutOverride:
            if event.key() == QtCore.Qt.Key_Escape:
                COUNTS["dropped"] += len(self.kept)
                del self.kept[:]
                return False
            if kind == E.ShortcutOverride:
                event.accept()                  # no command now: the key itself follows, and is kept
                return True
        if kind == E.MouseMove and self.kept and self.kept[-1].type == kind:
            self.kept.pop()
        self.kept.append(_Kept(window, event))
        COUNTS["held"] += 1
        if not self.timer.isActive():
            self.timer.start(20)
        return True

    def give(self):
        """Gives back one event, then lets FreeCAD work before the next one."""
        try:
            from . import safetimer
            if (_rebuilding() or safetimer._after) and not self.stuck():
                self.timer.start(20)
                return
            self.looks = 0
            if self.sending:                    # the last one is still at work
                if _dialog():                   # with a dialog or a menu it has opened: the rest was not meant for that,
                    COUNTS["dropped"] += len(self.kept)     # and would come out of place after it
                    del self.kept[:]
                    return
                self.waits += 1
                if self.waits < 25:             # (after half a second it is a command that waits for input itself)
                    self.timer.start(20)
                    return
            if self.kept:
                item, before = self.kept.pop(0), self.sending
                if self.kept:
                    self.timer.start(20)        # (a dialog that this one opens keeps the call until it is closed)
                self.sending = True
                if not before:
                    self.waits = 0
                try:
                    self.send(item)
                finally:
                    self.sending = before
        except Exception as _fw_err:
            _fw_log("holdinput.py:give", _fw_err)
        if self.kept:
            self.timer.start(0)
        else:
            self.stop()

    def stuck(self):
        """A real rebuild lets this timer in now and then. One look after the other for half a minute: nothing runs."""
        now = time.monotonic()
        self.looks = self.looks + 1 if now - self.last < 0.1 else 0
        self.last = now
        if self.looks > LIMIT[0]:
            self.given_up = True
            App.Console.PrintLog("FreeCAD: input is no longer held during a rebuild (one seems to run without end)\n")
        return self.given_up

    def send(self, item):
        window, event = item.window, item.event
        if item.type in KEYS:
            window = QtGui.QGuiApplication.focusWindow() or window      # a box the last click has opened takes the keys
        elif _dialog():
            event = None                        # the dialog or menu the last click has opened is in front now
        elif item.type in MOUSE:
            event = self.aimed(item)
        if event is None or not _alive(window):
            COUNTS["dropped"] += 1
            return
        COUNTS["given"] += 1
        if item.type != E.KeyPress or not self.shortcut(window, event):
            self.pass_on(window, event)

    def pass_on(self, window, event):
        self.passing = True
        try:
            QtCore.QCoreApplication.sendEvent(window, event)
        finally:
            self.passing = False

    def aimed(self, item):
        """The event at the place its target has now; None when the target is gone."""
        if item.type in (E.MouseButtonPress, E.MouseButtonDblClick):
            self.skip = item.target is not None and not (_alive(item.target) and item.target.isVisible())
        skip = self.skip
        if item.type == E.MouseButtonRelease:
            self.skip = False
        if skip:
            return None
        if item.target is None or not _alive(item.target) or not item.target.isVisible():
            return item.event
        moved = QtCore.QPointF(item.target.mapToGlobal(QtCore.QPoint(0, 0)) - item.at)
        if moved.isNull():
            return item.event
        e = item.event
        return QtGui.QMouseEvent(e.type(), e.position() + moved, e.scenePosition() + moved, e.globalPosition() + moved,
                                 e.button(), e.buttons(), e.modifiers())

    def shortcut(self, window, e):
        """A kept key that is a command (Ctrl+S): runs it, True. Qt looks for commands only as a key arrives from the
        keyboard. A field that wants the key for itself (Ctrl+A in a value) says so first, as Qt lets it."""
        if e.key() in MODIFIERS:
            return False
        ask = QtGui.QKeyEvent(E.ShortcutOverride, e.key(), e.modifiers(), e.text(), e.isAutoRepeat(), e.count())
        ask.ignore()
        self.pass_on(window, ask)
        if ask.isAccepted():
            return False
        keys = QtGui.QKeySequence(e.keyCombination())
        main = _main()
        focus = QtWidgets.QApplication.focusWidget()

        def reaches(context, owners):
            # a command of one widget (the 3D view) counts only when the focus is there, as Qt has it
            C = QtCore.Qt.ShortcutContext
            if context not in (C.WidgetShortcut, C.WidgetWithChildrenShortcut):
                return True
            return any(w is focus or (context == C.WidgetWithChildrenShortcut and focus is not None
                                      and isinstance(w, QtWidgets.QWidget) and w.isAncestorOf(focus)) for w in owners)
        found = {a for a in main.findChildren(QtGui.QAction)
                 if a.isEnabled() and keys in a.shortcuts() and reaches(a.shortcutContext(), a.associatedObjects())}
        shorts = [s for s in main.findChildren(QtGui.QShortcut)
                  if s.isEnabled() and s.key() == keys and reaches(s.context(), [s.parent()])]
        if len(found) + len(shorts) != 1:
            return False
        for action in found:
            action.trigger()
        for short in shorts:
            short.activated.emit()
        return True


def _wanted():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("HoldInputInRebuild", True)


class _Watch:
    def slotBeforeRecomputeDocument(self, _doc):
        if _wanted():
            _hold.start()

    def slotChangedObject(self, _obj, _prop):
        """FreeCAD's own pages rebuild their feature alone, at once after a value is set, and send no signal before."""
        if not _hold.on:
            import FreeCADGui
            if FreeCADGui.Control.activeDialog() and _wanted():
                _hold.start()

    def slotRecomputedObject(self, _obj):
        _hold.first()


_hold = None
_watch = None


def install():
    global _hold, _watch
    if _watch is None:
        _hold = _Hold()
        _watch = _Watch()
        App.addDocumentObserver(_watch)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(_hold.stop)
