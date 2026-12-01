# SPDX-License-Identifier: LGPL-2.1-or-later
"""While the model is turned, panned or zoomed the add-on steps aside.

Every Qt event of the application went through a dozen of the add-on's Python event filters, and about fifty
timers polled the documents and the window, all on the main thread: on a plain cube the view stalled now and
then (up to 340 ms while turning it, FreeCAD alone: 44 ms) and zoomed at half FreeCAD's frame rate. Nothing
else is done while the view moves, so from the first drag with the middle or right button, or the first wheel
step, until the buttons are up and the wheel has been still for WHEEL_IDLE_MS:
  - the add-on's event filters (safeguards.FILTERS) come out of Qt, except the view's navigation (ViewKeys)
    and the one dispatcher, which runs only the handlers in KEEP_HANDLERS (level of detail, this module);
  - the add-on's repeating timers (safeguards.TIMERS) stop.
Then everything is put back as it was, the filters in their order. A watchdog ends it when no button is held
(a release that went to a menu or another window). Preference Mod/FreeWorks/ManipulateLight (on by default).
"""

import time

import FreeCAD as App
from PySide import QtCore, QtWidgets

from . import events, paths, safeguards

KEEP_FILTERS = ("ViewKeys", "_Dispatcher")
KEEP_HANDLERS = frozenset(("manipulate", "lodproxy", "dynlod", "docgen-wheel"))
WHEEL_IDLE_MS = 250
WATCH_MS = 100
NAV_BUTTONS = QtCore.Qt.MiddleButton | QtCore.Qt.RightButton

_state = {"on": False, "filters": [], "timers": [], "wheel": 0.0, "watch": None, "pressed": False}
stats = {"suspends": 0, "filters": 0, "timers": 0, "ms": 0.0}


def _log(site, err):
    App.Console.PrintLog("FreeCAD manipulate %s: %s\n" % (site, err))


def wanted():
    return paths.params().GetBool("ManipulateLight", True)


def active():
    return _state["on"]


def suspend():
    if _state["on"] or not wanted():
        return
    t0 = time.perf_counter()
    _state["on"] = True
    events.ONLY[0] = KEEP_HANDLERS
    safeguards.prune()
    removed = []
    for target, f in list(safeguards.FILTERS):
        if type(f).__name__ in KEEP_FILTERS:
            continue
        try:
            safeguards.raw_remove(target, f)
            removed.append((target, f))
        except Exception as error:
            _log("remove", error)
    _state["filters"] = removed
    stopped = []
    watch = _state["watch"]
    for timer in list(safeguards.TIMERS.values()):
        try:
            if timer is not watch and timer.isActive() and not timer.isSingleShot():
                timer.stop()
                stopped.append(timer)
        except Exception as error:
            _log("timer", error)
    _state["timers"] = stopped
    if watch is None:
        watch = _state["watch"] = QtCore.QTimer(QtWidgets.QApplication.instance())
        watch.setInterval(WATCH_MS)
        watch.timeout.connect(_watch)
    safeguards.raw_timer_start(watch)
    stats["suspends"] += 1
    stats["filters"], stats["timers"] = len(removed), len(stopped)
    stats["ms"] = (time.perf_counter() - t0) * 1000.0


def resume():
    if not _state["on"]:
        return
    _state["on"] = False
    events.ONLY[0] = None
    if _state["watch"] is not None:
        _state["watch"].stop()
    removed, _state["filters"] = _state["filters"], []
    timers, _state["timers"] = _state["timers"], []
    # put the filters back in their order: on each target touched, the kept ones come out too and every filter goes
    # back in the order it was first installed (Qt calls the last installed first)
    targets = []
    for target, _f in removed:
        if not any(t is target for t in targets):
            targets.append(target)
    gone = {(id(t), id(f)) for t, f in removed}
    for target in targets:
        if not safeguards.valid(target):
            continue
        on_target = [f for t, f in safeguards.FILTERS if t is target]
        for f in on_target:
            if (id(target), id(f)) not in gone:
                try:
                    safeguards.raw_remove(target, f)
                except Exception as error:
                    _log("reorder", error)
        for f in on_target:
            if safeguards.valid(f):
                try:
                    safeguards.raw_install(target, f)
                except Exception as error:
                    _log("install", error)
    for timer in timers:
        try:
            if safeguards.valid(timer) and not timer.isActive():
                safeguards.raw_timer_start(timer)
        except Exception as error:
            _log("restart", error)


def _watch():
    if not _state["on"]:
        return
    if QtWidgets.QApplication.mouseButtons() & NAV_BUTTONS:
        return
    if (time.monotonic() - _state["wheel"]) * 1000.0 < WHEEL_IDLE_MS:
        return
    _state["pressed"] = False
    resume()


def _event(obj, event):
    try:
        if not obj.inherits("QOpenGLWidget"):
            return False
        QE = QtCore.QEvent
        t = event.type()
        if t == QE.MouseButtonPress:
            _state["pressed"] = bool(event.buttons() & NAV_BUTTONS)
        elif t == QE.MouseMove:
            # a drag, not a click (a right click opens the context menu with the add-on in place)
            if _state["pressed"] and event.buttons() & NAV_BUTTONS and not _state["on"]:
                suspend()
        elif t == QE.MouseButtonRelease:
            if not event.buttons() & NAV_BUTTONS:
                _state["pressed"] = False
        elif t in (QE.Wheel, QE.NativeGesture):
            _state["wheel"] = time.monotonic()
            suspend()
    except Exception as error:
        _log("event", error)
    return False


def install():
    events.register("manipulate", (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseMove,
                                   QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.Wheel,
                                   QtCore.QEvent.NativeGesture), _event)
