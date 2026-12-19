# SPDX-License-Identifier: LGPL-2.1-or-later
"""shibfix-1217: QTimer.singleShot(ms, callable) without PySide's self-deleting timer.

PySide6's QTimer.singleShot(ms, callable), for ms > 0, makes a Python QTimer, gives it to Qt and has it
deleteLater() itself after the call. About 1 FreeCAD start in 50 on 26.3 (cloud and PC) crashed with such a timer
being deleted: Qt's DeferredDelete -> QTimer wrapper destructor -> Shiboken releaseWrapper (SEGV), from the main
event loop, 0.5-5 s into start-up. FreeWorks makes ~80 of them per start (1300+ singleShot calls). Stock FreeCAD,
200 starts: none.

Here the callable form goes through a pool of timers that Python owns and Qt never deletes: a timer fires, runs the
call and goes back to the pool. Same timing and same order as Qt's (each call has its own QTimer; timer type as Qt's
own default: precise below 2 s, coarse from 2 s, unless the caller gives one). Every other form (receiver + slot,
0 ms, a Qt signal as the target, any call from a thread other than the main one) is passed to PySide unchanged.
r2 (review REVIEW-SHIBFIX.md): S1 signals to PySide, S2 pool timers deleted at quit are skipped (fallback to
PySide), S3 main thread only; timer type as Qt's default. Switch: Mod/FreeWorks SafeSingleShot (default on; read once
at start-up)."""
from PySide import QtCore

_orig = None
_idle = []          # timers ready for the next call
_busy = set()       # timers waiting to fire (kept so Python owns them)
MAX_IDLE = 64


class _ShotTimer(QtCore.QTimer):
    def __init__(self):
        super().__init__()
        self.setSingleShot(True)
        self._fn = None
        self.timeout.connect(self._fire)

    def _fire(self):
        fn, self._fn = self._fn, None
        _busy.discard(self)
        if len(_idle) < MAX_IDLE:
            _idle.append(self)
        else:
            _spare.append(self)     # not dropped inside its own timeout: freed at the next shot
        if fn is not None:
            if _quitting() and not _quit_ok(fn):
                DROPPED[0] += 1             # quitguard: FreeCAD is quitting; a delayed call no longer runs
                return
            if _closing_window() and not _quit_ok(fn):
                HELD[0] += 1                # qg r6: the main window is closing: held, runs if the close is called off
                QtCore.QTimer.singleShot(250, fn)
                return
            fn()


_spare = []


DROPPED = [0]
REFUSED = [0]      # quitguard r2: shots asked for after quit started (never started)


def _quitting():
    """quitguard-1217: teardown's flag, set at aboutToQuit. QCoreApplication.closingDown() is still False while
    FreeCAD closes its window, which is when a late start-up call (simplifiedui.install -> the status bar) crashed
    (PC scshib2 p046: access violation in notify, then Python's fatal thread-state error)."""
    try:
        import sys
        teardown = sys.modules.get((__package__ or "swstyle") + ".teardown")
        return teardown is not None and teardown.closing()
    except Exception:
        return False


HELD = [0]


def _closing_window():
    try:
        import sys
        teardown = sys.modules.get((__package__ or "swstyle") + ".teardown")
        return teardown is not None and hasattr(teardown, "quit_starting") and teardown.quit_starting()
    except Exception:
        return False


def _quit_ok(fn):
    """Calls teardown itself scheduled still run while quitting (exit_cleanly's os._exit backstop if the close hangs)."""
    return (getattr(fn, "__module__", "") or "").endswith(".teardown")


try:
    import shiboken6 as _shiboken
except ImportError:
    try:
        import shiboken2 as _shiboken
    except ImportError:
        _shiboken = None


def _valid(t):
    try:
        return _shiboken is None or _shiboken.isValid(t)
    except Exception:
        return False


def _main_thread():
    app = QtCore.QCoreApplication.instance()
    return app is not None and QtCore.QThread.currentThread() == app.thread()


def _at_quit():
    """taskbox-fix-1217 (gate PC p046: a 3 s shot ran inside the close and Python died): at aboutToQuit every waiting
    pool timer stops and drops its call (new shots are refused from then on: _quitting()). quitguard r2 (review
    REVIEW-TASKBOX T1/T2): teardown calls this from its first aboutToQuit slot, right after it sets its flag, the one
    flag every check reads; teardown's own exit backstop stays armed."""
    for t in list(_busy):
        try:
            if _quit_ok(t._fn):
                continue        # quitguard r2: teardown's exit backstop (os._exit if the close hangs) stays armed
            t.stop()
            t._fn = None
            _busy.discard(t)
        except RuntimeError:
            _busy.discard(t)


def _shot(ms, fn, timer_type=None):
    """True when the call went to the pool (or was dropped at quit); False: the caller passes it to PySide."""
    if _quitting() and not _quit_ok(fn):
        DROPPED[0] += 1
        return True
    if not _main_thread():                    # S3: the pool holds main-thread timers only
        return False
    del _spare[:]               # timers past the pool size, released outside their own signal
    t = None
    while _idle:
        c = _idle.pop()
        if _valid(c):                         # S2: teardown/shiboken.delete may have deleted idle timers
            t = c
            break
    try:
        if t is None:
            t = _ShotTimer()
        t._fn = fn
        if timer_type is None:                # Qt's own default for singleShot(ms, functor)
            timer_type = QtCore.Qt.CoarseTimer if int(ms) >= 2000 else QtCore.Qt.PreciseTimer
        if t.timerType() != timer_type:
            t.setTimerType(timer_type)
        _busy.add(t)
        t.start(int(ms))
        return True
    except RuntimeError:
        _busy.discard(t)
        return False


def _plain(fn):
    """A Python callable we may call ourselves: not a QObject, not a Qt signal (S1: PySide emits those)."""
    return callable(fn) and not isinstance(fn, (QtCore.QObject, QtCore.SignalInstance))


def single_shot(*args, **kwargs):
    if _quitting():
        # quitguard r2 G2/G6: once FreeCAD is quitting no delayed Python call is started, in any form (0 ms
        # included: PySide's own timers would run it against a main window being deleted if anything turned the
        # event loop during the teardown). Only teardown's own exit backstop still goes through.
        try:
            if not _quit_ok(args[-1] if args else None):
                REFUSED[0] += 1
                return None
        except Exception:
            pass
    try:
        if not kwargs and len(args) == 2 and _plain(args[1]) and int(args[0]) > 0:
            if _shot(args[0], args[1]):
                return None
        elif not kwargs and len(args) == 3 and isinstance(args[1], QtCore.Qt.TimerType) and _plain(args[2]) \
                and int(args[0]) > 0:
            if _shot(args[0], args[2], args[1]):
                return None
    except (TypeError, ValueError):
        pass
    return _orig(*args, **kwargs)


def install():
    global _orig
    if _orig is not None:
        return
    try:
        import FreeCAD
        if not FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SafeSingleShot", True):
            return
    except Exception:
        pass
    _orig = QtCore.QTimer.singleShot
    QtCore.QTimer.singleShot = staticmethod(single_shot)


def stats():
    return {"idle": len(_idle), "busy": len(_busy), "installed": _orig is not None, "dropped_at_quit": DROPPED[0],
            "refused_at_quit": REFUSED[0]}
