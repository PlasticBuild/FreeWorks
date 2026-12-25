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
import bisect
import dis
import os
import sys
import time
import weakref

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
        self._due = 0.0
        self._own = True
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
                QtCore.QTimer.singleShot(250, held(fn) if self._own else fn)
                return
            if not self._own:
                fn()
            elif not after_rebuild(fn, due=self._due):
                own_work(fn)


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
HELD_REBUILD = [0]      # calls that came due inside a rebuild and waited for its end


_BUSY = ("Recomputing", "Restoring", "Importing")
_bar = [None]           # FreeCAD's progress bar, in the status bar


def _progress():
    """True while FreeCAD's progress bar counts. A STEP import and one long fuse set no flag on a document.
    The bar's value alone does not tell: it is -1 when nothing runs, and stays -1 through a short job whose first step is
    past the bar's end (a small cut as its page opens). FreeCAD turns the event loop at that step too. For the whole job
    it shows the wait cursor, and the bar's own timer, 2 s, runs until the bar is shown."""
    try:
        bar = _bar[0]
        if bar is None or not _valid(bar):
            import FreeCADGui
            _bar[0] = bar = next((w for w in FreeCADGui.getMainWindow().statusBar().children()
                                  if w.metaObject().className() == "Gui::ProgressBar"), None)
        if bar is None:
            return False
        if not bar.isHidden():
            return True
        # direct children only: calmbar's own timer hangs further down and runs up to a second after a job
        cursor, clock = _wait_cursor(), any(t.isActive() for t in bar.findChildren(
            QtCore.QTimer, "", QtCore.Qt.FindChildOption.FindDirectChildrenOnly))
        if bar.value() >= 0:
            if cursor or clock or _asking():
                _left[1] = 0.0          # (the second without a sign starts again)
                return True
            return not _left_behind(bar)
        # (that timer runs on after a short job, and other work shows a wait cursor: only both together mean a job)
        return cursor and clock
    except Exception:
        return _wait_cursor()


LEFT = 1.0              # seconds
_left = [0.0, 0.0]      # when the bar was first and last seen counting without any other sign of a job


def _asking():
    """True while a message box is open. After Esc in a job FreeCAD puts the wait cursor away and asks "Abort the operation?".
    The job (a mesh export) still waits behind that question, and a shape operation started there fails: "User aborted"."""
    from PySide import QtWidgets
    return isinstance(QtWidgets.QApplication.activeModalWidget(), QtWidgets.QMessageBox)


def _left_behind(bar):
    """True when a job that is over left its number in the bar. After a rebuild that failed the hidden bar can stay at 0
    (FreeCAD 26.3, seen in 3 of 80 runs). Nothing takes that number out before the next job, so every waiting call waited
    for good: picks were not followed, and after Undo the part stayed in error. A real job shows the bar, its timer, the wait cursor or a flag on a document or feature. When none of them is
    seen for a second, while this is asked again and again (_look_again), the bar is set back as FreeCAD does it."""
    now = time.monotonic()
    if now - _left[1] > 0.5:
        _left[0] = now
    _left[1] = now
    if now - _left[0] < LEFT or _in_shape_job() or _one_feature():
        return False
    bar.reset()
    return True


def _wait_cursor():
    try:
        from PySide import QtGui
        cursor = QtGui.QGuiApplication.overrideCursor()
        return cursor is not None and cursor.shape() == QtCore.Qt.WaitCursor
    except Exception:
        return False


def rebuilding():
    """True while FreeCAD rebuilds, opens or copies into a document, or its progress bar counts. FreeCAD 26.3 turns the
    event loop inside that work, each time its progress moves on, and holds its progress lock while it does. A shape
    operation that uses several threads (section, generalFuse, BOPTools, defeaturing) started there waits for that
    lock: FreeCAD stands still for good. A rebuild started there is refused, and lost."""
    try:
        import FreeCAD
        if FreeCAD.isRestoring():
            # a file is being opened. The document's own flag goes out before FreeCAD is done: it still draws the part
            # then, and turns the event loop with the progress bar put away.
            return True
        for d in FreeCAD.listDocuments().values():
            for flag in _BUSY:
                if getattr(d, flag, False):
                    return True
        return _progress() or _in_shape_job() or _one_feature()
    except Exception:
        return False


# the shape operations that show progress and use several threads
_JOBS = frozenset(("cut", "common", "fuse", "multiFuse", "section", "generalFuse", "slice", "slices", "defeaturing",
                   "makeOffset2D", "makeFace", "Face", "makeFilledFace"))
_job_code = {}          # code object: whether it names one of them
_job_at = {}            # (code object, place in it): the operation called there, or ""


def _in_shape_job():
    """True when this call came round inside a shape operation that Python code started (a page's preview:
    part.cut(copies)). FreeCAD turns the event loop once more after such a job has put its progress bar and the wait
    cursor away, so _progress() sees nothing, but the job still holds the progress lock."""
    frame, inner = sys._getframe(1), None
    while frame is not None:
        code = frame.f_code
        named = _job_code.get(code)
        if named is None:
            named = _job_code[code] = not _JOBS.isdisjoint(code.co_names)
        if named:
            job = _called(code, frame.f_lasti)
            if job in _JOBS and (inner is None or inner.co_name != job):    # (not a Python function of that name)
                return True
        frame, inner = frame.f_back, code
    return False


def _called(code, at):
    """The name of the method that code is calling at the instruction at: "cut" in shape.cut(tool)."""
    name = _job_at.get((code, at))
    if name is None:
        name = ""
        before, call = [], None
        for row in dis.get_instructions(code):
            if row.offset > at:
                break
            if call is not None:
                before.append(call)
            call = row
        place = call.positions if call is not None and call.opname.startswith("CALL") else None
        if place is not None and place.lineno is not None:
            for row in before:
                p = row.positions
                if row.opname in ("LOAD_ATTR", "LOAD_METHOD") and p is not None and \
                        (p.lineno, p.col_offset) == (place.lineno, place.col_offset) and \
                        (p.end_lineno, p.end_col_offset) < (place.end_lineno, place.end_col_offset):
                    name = row.argval       # the last one: the method, after what it is a method of
        _job_at[(code, at)] = name
    return name


def _one_feature():
    """True while a feature rebuilds alone: its page does that as it opens and at every value (recomputeFeature in
    FreeCAD). No document is marked then, and the progress bar can still be hidden and at -1; the feature is. The part
    that is worked on is always looked at, the others while they are few features together (this is asked very often)."""
    import FreeCAD
    active = FreeCAD.ActiveDocument
    others, left = [], 500
    for d in FreeCAD.listDocuments().values():
        found = d.findObjects("Part::Feature")
        if (active is None or d.Name != active.Name) and not d.HasPendingTransaction:
            others.append(found)
        elif any("Recompute" in o.State for o in found):
            return True
    for found in sorted(others, key=len):
        left -= len(found)
        if left < 0:
            return False
        if any("Recompute" in o.State for o in found):
            return True
    return False


_after = []             # (due time, number, call, owner), sorted: what came due inside a rebuild
_count = [0]
_after_timer = [None]


_PACKAGES = ("swstyle", "smcore")
_HOOKS = tuple((__package__ or "swstyle") + "." + m for m in ("safetimer", "safeguards"))


def _folder(path):
    return os.path.normcase(os.path.abspath(path)).replace("\\", "/")


_ROOT = _folder(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + "/"


def _own_call():
    """True when FreeWorks' own code asked for this call. Only those wait for the end of a rebuild: QTimer.singleShot is
    replaced for everyone, and another add-on or a macro may wait inside its own rebuild for the very call that is held
    (loop = QEventLoop(); QTimer.singleShot(200, loop.quit); loop.exec()). Holding that one stood FreeCAD still for good;
    plain FreeCAD runs it."""
    f = sys._getframe(1)
    while f is not None and f.f_globals.get("__name__") in _HOOKS:
        f = f.f_back
    if f is None:
        return False
    if (f.f_globals.get("__name__") or "").split(".")[0] in _PACKAGES:
        return True
    try:
        return _folder(f.f_code.co_filename).startswith(_ROOT)      # InitGui.py and the other packages here
    except Exception:
        return False


OWN_WORK = [0]


def own_work(fn):
    """Calls fn as work FreeWorks finishes by itself. OWN_WORK counts these while they run: what they change is no
    edit of the user (closeprompt)."""
    OWN_WORK[0] += 1
    try:
        fn()
    finally:
        OWN_WORK[0] -= 1


def held(fn, ms=0):
    """fn, to be called ms from now; when that is inside a rebuild it waits for the end of it (after_rebuild)."""
    due = time.monotonic() + ms / 1000.0

    def run():
        if not after_rebuild(fn, due=due):
            own_work(fn)
    return run


def calm(fn):
    """fn for a timer of our own: timer.timeout.connect(calm(self.place)). Inside a rebuild it waits for the end of it,
    and runs once then, however often the timer came round. For all that can start a cut, common, fuse, section or
    generalFuse: FreeCAD 27.1 stands still for good when one starts inside a rebuild (26.3: the last two). As with a
    method given to connect(), the timer does not keep the object alive."""
    method = weakref.WeakMethod(fn) if getattr(fn, "__self__", None) is not None and hasattr(fn, "__func__") else None
    if method is not None:
        fn = None
    waiting = [False]

    def now():
        waiting[0] = False
        run()

    def run():
        call = fn if method is None else method()
        if call is None or waiting[0]:
            return
        if after_rebuild(now, getattr(call, "__self__", None)):
            waiting[0] = True
        else:
            call()
    return run


def after_rebuild(fn, owner=None, due=None):
    """True when fn has to wait for the end of a rebuild and was put on the list for it; False: the caller runs it.
    There is one list for every delayed call (here, safeguards, startq), so calls run in the order they came due (due:
    time.monotonic(), now by default): the waiting ones go first, also when a later call comes round before the list's
    own clock. owner (or the object fn is a method of): the call is dropped when that object is gone by then."""
    if owner is None:
        owner = getattr(fn, "__self__", None)
    if not _main_thread() or _quit_ok(fn) or isinstance(owner, QtCore.QEventLoop):
        return False            # (a loop's quit() ends a wait, perhaps the rebuild's own: never held)
    if not rebuilding():
        run_waiting()
        return False
    _count[0] += 1
    bisect.insort(_after, (time.monotonic() if due is None else due, _count[0], fn,
                           owner if isinstance(owner, QtCore.QObject) else None))
    HELD_REBUILD[0] += 1
    _look_again()
    return True


def _look_again():
    t = _after_timer[0]
    if t is None or not _valid(t):
        t = _after_timer[0] = QtCore.QTimer()
        t.setSingleShot(True)
        t.setTimerType(QtCore.Qt.PreciseTimer)
        t.timeout.connect(run_waiting)
    if not t.isActive():
        t.start(20)


def run_waiting():
    """Runs the calls that waited for a rebuild, in order. Each is taken off the list first: one that opens a dialog
    does not hold back the next ones, and one that starts a rebuild leaves the rest for the end of that one."""
    while _after:
        if rebuilding():
            _look_again()
            return
        _due, _n, fn, owner = _after.pop(0)
        if _quitting() or (owner is not None and not _valid(owner)):
            continue
        if _closing_window():
            HELD[0] += 1                        # as in _fire: runs if the close is called off
            QtCore.QTimer.singleShot(250, held(fn))
            continue
        try:
            own_work(fn)
        except Exception:
            import sys
            sys.excepthook(*sys.exc_info())     # as PySide does for a timer's slot; the next calls still run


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
    del _after[:]
    for t in list(_busy):
        try:
            if _quit_ok(t._fn):
                continue        # quitguard r2: teardown's exit backstop (os._exit if the close hangs) stays armed
            t.stop()
            t._fn = None
            _busy.discard(t)
        except RuntimeError:
            _busy.discard(t)


def _shot(ms, fn, timer_type=None, own=True):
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
        t._due = time.monotonic() + int(ms) / 1000.0
        t._own = own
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
            if _shot(args[0], args[1], own=_own_call()):
                return None
        elif not kwargs and len(args) == 3 and isinstance(args[1], QtCore.Qt.TimerType) and _plain(args[2]) \
                and int(args[0]) > 0:
            if _shot(args[0], args[2], args[1], _own_call()):
                return None
        elif not kwargs and len(args) == 2 and _plain(args[1]) and int(args[0]) == 0 \
                and not isinstance(getattr(args[1], "__self__", None), QtCore.QObject) and _own_call():
            args = (0, held(args[1]))           # a QObject's own method: safeguards gives it its context and the hold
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
            "refused_at_quit": REFUSED[0], "held_in_rebuild": HELD_REBUILD[0],
            "waiting": len(_after)}
