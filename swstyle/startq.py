# SPDX-License-Identifier: LGPL-2.1-or-later
"""startq-1217: one ordered queue for the add-on's delayed calls.

QTimer.singleShot(ms, callable) with ms > 0 makes a new Python QTimer per call that deletes itself after firing
(PySide). A FreeWorks start made ~80 of them, and such a self-deleting timer is what the 26.3 start-up crashes
showed (shibfix r1 runs that form on a pool of timers). The start-up deferrals here go through ONE timer instead,
which Python owns and nothing deletes:

    startq.later(1500, fn)      # as QtCore.QTimer.singleShot(1500, fn)

- Order: by due time, then by call order (as Qt's timers). Each call runs no earlier than its delay.
- All calls due run in one go; the timer is armed again before each, so a call that opens a dialog with its own
  event loop does not hold back the calls due after it (they run inside that loop, as their own timers would).
- A bound method of a QObject is dropped if that object is deleted first (what safeguards.py gives the
  singleShot(ms, obj.method) form: Qt's context-object rule). Nothing runs once Qt is closing down.
- An exception in a call goes to sys.excepthook (the Report view), as PySide does for a timer's slot; the next calls
  still run.
- 0 ms, another thread, or a queue that cannot be used: plain QTimer.singleShot, as before.
Switch: Mod/FreeWorks StartQueue (bool, default True, read once)."""
import heapq
import itertools
import sys
import time

from PySide import QtCore

try:
    import shiboken6 as _shiboken
except ImportError:                                 # pragma: no cover
    try:
        import shiboken2 as _shiboken
    except ImportError:
        _shiboken = None

_heap = []                  # (due, seq, fn, owner)
_seq = itertools.count()
_timer = [None]
_on = [None]
COUNTS = {"queued": 0, "ran": 0, "dropped": 0, "passed": 0, "timers": 0}


def _valid(obj):
    if obj is None or _shiboken is None:
        return obj is not None
    try:
        return _shiboken.isValid(obj)
    except Exception:
        return True


def _enabled():
    if _on[0] is None:
        try:
            import FreeCAD
            _on[0] = FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("StartQueue", True)
        except Exception:
            _on[0] = True
    return _on[0]


def _main_thread():
    app = QtCore.QCoreApplication.instance()
    return app is not None and QtCore.QThread.currentThread() is app.thread()


def _get_timer():
    t = _timer[0]
    if t is not None and _valid(t):
        return t
    t = QtCore.QTimer()
    t.setSingleShot(True)
    t.setTimerType(QtCore.Qt.PreciseTimer)
    t.setObjectName("FreeWorksStartQueue")
    t.timeout.connect(_fire)
    _timer[0] = t
    COUNTS["timers"] += 1
    return t


def _arm():
    t = _get_timer()
    if not _heap:
        t.stop()
        return
    wait = int(max(0.0, (_heap[0][0] - time.monotonic()) * 1000.0) + 0.999)
    t.start(wait)



def _quitting():
    """quitguard r2 G5: teardown's flag, set at aboutToQuit (drawsheet's subWindowActivated lambdas queue here as the
    main window goes; a new call would re-arm the timer release_python_hooks stopped)."""
    teardown = sys.modules.get(__package__ + ".teardown") if __package__ else None
    try:
        return teardown is not None and teardown.closing()
    except Exception:
        return False

def later(ms, fn):
    """QtCore.QTimer.singleShot(ms, fn), through the one queue."""
    try:
        if int(ms) > 0 and callable(fn) and not isinstance(fn, QtCore.QObject) \
                and not isinstance(fn, getattr(QtCore, "SignalInstance", ())) and _enabled() and _main_thread():
            if QtCore.QCoreApplication.closingDown() or _quitting():
                return None     # quitguard r2 G5: teardown's flag (closingDown() is still False during FreeCAD's quit)
            owner = getattr(fn, "__self__", None)
            if not isinstance(owner, QtCore.QObject):
                owner = None
            elif not _valid(owner):
                return None
            heapq.heappush(_heap, (time.monotonic() + int(ms) / 1000.0, next(_seq), fn, owner))
            COUNTS["queued"] += 1
            if _heap[0][2] is fn or not _get_timer().isActive():
                _arm()
            return None
    except Exception:
        pass
    COUNTS["passed"] += 1
    return QtCore.QTimer.singleShot(ms, fn)


def _fire():
    """Runs every call that is due, in order. The timer is armed again before each call: a call that opens a dialog
    with its own event loop does not hold back the calls due after it (they run inside that loop, as their own
    timers would, and this loop finds them gone)."""
    now = time.monotonic()          # once (review Q1): a call that queues itself again waits for the next pass
    while _heap and _heap[0][0] <= now:
        due, _s, fn, owner = heapq.heappop(_heap)
        _arm()
        _call(fn, owner, due)
    _arm()


def _call(fn, owner, due=None, waited=False):
    if QtCore.QCoreApplication.closingDown() or (owner is not None and not _valid(owner)):
        COUNTS["dropped"] += 1
        return
    teardown = sys.modules.get(__package__ + ".teardown") if __package__ else None
    try:
        if teardown is not None and teardown.closing():
            COUNTS["dropped"] += 1
            return
        if teardown is not None and teardown.quit_starting():
            heapq.heappush(_heap, (time.monotonic() + 0.25, next(_seq), fn, owner))     # qg r6: held, runs if the
            COUNTS["held"] = COUNTS.get("held", 0) + 1                                  # close is called off
            return
        from . import safetimer
        if not waited and safetimer.after_rebuild(lambda: _call(fn, owner, due, True), owner, due):
            # inside a rebuild: runs after it
            COUNTS["held_in_rebuild"] = COUNTS.get("held_in_rebuild", 0) + 1
            return
    except Exception:
        pass
    COUNTS["ran"] += 1
    try:
        fn()
    except Exception:
        try:
            sys.excepthook(*sys.exc_info())
        except Exception:
            pass


def cancel_all():
    """qg r6: called from teardown's first aboutToQuit slot. Every call still waiting is dropped and the timer stopped,
    so no start-up work (simplifiedui._place, Welcome fills) runs while FreeCAD shuts down. Returns how many."""
    n = len(_heap)
    del _heap[:]
    COUNTS["dropped"] += n
    t = _timer[0]
    if t is not None:
        try:
            if _valid(t):
                t.stop()
        except Exception:
            pass
    return n


def pending():
    return len(_heap)
