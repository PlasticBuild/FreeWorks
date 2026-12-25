# SPDX-License-Identifier: LGPL-2.1-or-later
"""Python's garbage collector runs on the main thread only.

Python collects reference cycles on whichever thread happens to allocate at that moment. While FreeWorks' update check,
a slicer job or a printer connection works on a thread of its own, a collection there also frees the window's objects
(Qt widgets, icons, shapes) that the main thread may be drawing right then: FreeCAD closes with a segmentation fault,
most often in the first seconds after start-up, when the update check runs. On the 26.3 bench an ordinary worker
thread beside a flange rebuild did that 8 times out of 8, and never with the collector held.

While any Python thread besides the main one lives, automatic collection is held, and a timer on the main thread does
the young passes instead when Python would have done them. The full pass stays with gcquiet's idle refresh. When the
last thread has ended, Python's own collector goes on as before.
Switch Mod/FreeWorks GcMainThread (default on); read when a thread starts."""
import gc
import threading

import FreeCAD as App
from PySide import QtCore

PARAM = "GcMainThread"
CHECK_MS = 500
_s = {"start": None, "timer": None, "held": False, "passes": 0}


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return False


def _others():
    main = threading.main_thread()
    return any(t is not main and t.is_alive() for t in threading.enumerate())


def _hold():
    gc.disable()
    _s["held"] = True
    timer = _s["timer"]
    if timer is not None and not timer.isActive():
        timer.start()


def _release():
    if _s["held"]:
        _s["held"] = False
        gc.enable()


def _tick():
    """On the main thread: the pass Python would have done, or its own collector back once the threads have ended."""
    if not _others():
        _s["timer"].stop()
        _release()
        return
    young, middle, old = gc.get_count()
    limits = gc.get_threshold()
    if young > limits[0]:
        _s["passes"] += 1
        gc.collect(1 if middle > limits[1] else 0)
        if old > limits[2]:
            from . import gcquiet
            gcquiet._s["dirty"] = True      # a full pass is due: at the next quiet moment


def _start(self):
    """threading.Thread.start: the collector is held before the new thread runs."""
    # a thread started by another thread: that one already holds it (a Qt timer can only be started on the main one)
    if threading.current_thread() is threading.main_thread() and _s["timer"] is not None and enabled():
        _hold()
    return _s["start"](self)


def _quit():
    if _s["timer"] is not None:
        _s["timer"].stop()


def install():
    if _s["start"] is not None:
        return
    timer = QtCore.QTimer()
    timer.setInterval(CHECK_MS)
    timer.timeout.connect(_tick)
    _s["timer"] = timer
    _s["start"] = threading.Thread.start
    threading.Thread.start = _start
    try:
        QtCore.QCoreApplication.instance().aboutToQuit.connect(_quit)
    except Exception as err:
        App.Console.PrintLog("FreeCAD: collector on the main thread, quit hook: %s\n" % err)
