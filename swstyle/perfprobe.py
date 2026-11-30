# SPDX-License-Identifier: LGPL-2.1-or-later
"""Local diagnostic, not for upstream: measures what slows the 3D view down.

Create the file <FreeWorks base>/profile-now (e.g. `touch`): within a second a 12 s capture starts.
During it the main thread is profiled with cProfile (every Python call FreeCAD makes, including the
add-on's event filters), the event loop's stalls are timed with a 5 ms timer, and the events the
application sees are counted by type. The report lands in <FreeWorks base>/profile-<time>.txt."""

import cProfile
import io
import math
import os
import pstats
import time

import FreeCAD as App
from PySide import QtCore, QtGui, QtWidgets

from . import paths

BASE = os.path.dirname(os.path.dirname(str(paths.ADDON_DIR)))     # .../FreeWorks (Mod/FreeWorks is inside)
FLAG = os.path.join(BASE, "profile-now")
SECONDS = 12.0
TICK_MS = 5

_state = {}


class _Counter(QtCore.QObject):
    def __init__(self):
        super().__init__()
        self.counts = {}

    def eventFilter(self, obj, event):
        try:
            t = int(event.type())
        except Exception:
            return False
        self.counts[t] = self.counts.get(t, 0) + 1
        return False


BENCH_FLAG = os.path.join(BASE, "bench-now")


def _poll():
    if os.path.exists(BENCH_FLAG) and "prof" not in _state and not _bench:
        try:
            os.remove(BENCH_FLAG)
        except OSError:
            return
        bench()
        return
    if "prof" in _state or not os.path.exists(FLAG):
        return
    try:
        os.remove(FLAG)
    except OSError:
        return
    _start()


def _start():
    app = QtWidgets.QApplication.instance()
    counter = _Counter()
    app.installEventFilter(counter)
    gaps = []
    last = [time.perf_counter()]
    tick = QtCore.QTimer()
    tick.setTimerType(QtCore.Qt.PreciseTimer)
    tick.setInterval(TICK_MS)

    def on_tick():
        now = time.perf_counter()
        gaps.append((now - last[0]) * 1000.0)
        last[0] = now
    tick.timeout.connect(on_tick)
    prof = cProfile.Profile()
    _state.update(prof=prof, counter=counter, tick=tick, gaps=gaps, t0=time.perf_counter())
    App.Console.PrintMessage("FreeWorks perfprobe: capture started (%.0f s)\n" % SECONDS)
    tick.start()
    prof.enable()
    QtCore.QTimer.singleShot(int(SECONDS * 1000), _stop)


def _stop():
    prof = _state["prof"]
    prof.disable()
    _state["tick"].stop()
    app = QtWidgets.QApplication.instance()
    app.removeEventFilter(_state["counter"])
    wall = time.perf_counter() - _state["t0"]
    gaps = sorted(_state["gaps"])
    out = io.StringIO()
    out.write("FreeWorks perfprobe  %s  wall %.1f s\n\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), wall))
    if gaps:
        n = len(gaps)
        over = [g for g in gaps if g > 33]
        out.write("event loop, %d ms timer: %d ticks (ideal %d)\n" % (TICK_MS, n, int(wall * 1000 / TICK_MS)))
        out.write("  median %.1f ms  p90 %.1f  p99 %.1f  max %.1f\n" % (
            gaps[n // 2], gaps[int(n * .9)], gaps[min(n - 1, int(n * .99))], gaps[-1]))
        out.write("  stalls >33 ms: %d (%.0f ms total)   >100 ms: %d\n\n" % (
            len(over), sum(over), sum(1 for g in gaps if g > 100)))
    names = {}
    for k in dir(QtCore.QEvent.Type):
        try:
            names[int(getattr(QtCore.QEvent.Type, k))] = k
        except Exception:
            pass
    counts = sorted(_state["counter"].counts.items(), key=lambda kv: -kv[1])[:15]
    out.write("events by type (per second):\n")
    for t, c in counts:
        out.write("  %-28s %7.0f\n" % (names.get(t, str(t)), c / wall))
    st = pstats.Stats(prof, stream=out)
    total = sum(v[2] for v in st.stats.values())     # tottime of every function = Python time on this thread
    out.write("\nPython time on the main thread: %.2f s of %.1f s (%.0f%%)\n" % (total, wall, 100 * total / wall))
    out.write("\n--- by own time ---\n")
    st.sort_stats("tottime").print_stats(35)
    out.write("\n--- by cumulative time ---\n")
    st.sort_stats("cumulative").print_stats(45)
    path = os.path.join(BASE, "profile-%s.txt" % time.strftime("%H%M%S"))
    with open(path, "w") as f:
        f.write(out.getvalue())
    App.Console.PrintMessage("FreeWorks perfprobe: report in %s\n" % path)
    _state.clear()


# --------------------------------------------------------------------------- the 3D bench
# A drag is sent to the 3D view (press, a circle of moves at 125 Hz, release) through the same path a
# real mouse takes (QApplication.sendEvent: application filters, then the view's own); the frames the
# view's OpenGL widget actually swaps are timed. Each case changes one thing and puts it back.

_bench = []
VIEW = "User parameter:BaseApp/Preferences/View"
ADDON = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
CASE_SECONDS = 5.0


def _gl_widget():
    from . import shell as _sh
    sh = getattr(_sh, "_shell", None)
    view = sh.view_widget() if sh is not None else None
    if view is None:
        return None, None
    for w in [view] + view.findChildren(QtWidgets.QWidget):
        if w.inherits("QOpenGLWidget"):
            return view, w
    return view, None


def _overlay_widgets():
    from . import shell as _sh
    sh = getattr(_sh, "_shell", None)
    ov = getattr(sh, "overlay", None)
    return [w for w in (getattr(ov, n, None) for n in ("hud", "hud_sheet", "tasks", "corner", "confirm"))
            if w is not None and w.isVisible()]


def _cases():
    vp = App.ParamGet(VIEW)
    ap = App.ParamGet(ADDON)
    hidden = []

    def vbo_off():
        _bench_note["vbo"] = vp.GetBool("UseVBO", False)
        vp.SetBool("UseVBO", False)

    def vbo_back():
        vp.SetBool("UseVBO", _bench_note.get("vbo", True))

    def overlay_off():
        hidden[:] = _overlay_widgets()
        for w in hidden:
            w.hide()

    def overlay_back():
        for w in hidden:
            w.show()

    def native_on():
        _bench_note["mid"] = ap.GetBool("MiddleButton", True)
        ap.SetBool("MiddleButton", False)

    def native_back():
        ap.SetBool("MiddleButton", _bench_note.get("mid", True))

    def nothing():
        pass
    R, M = QtCore.Qt.RightButton, QtCore.Qt.MiddleButton
    return [("idle: no mouse, nothing moving", None, nothing, nothing),
            ("idle with overlays on the view hidden", None, overlay_off, overlay_back),
            ("baseline, right drag (FreeWorks turn)", R, nothing, nothing),
            ("baseline, middle drag (FreeWorks turn)", M, nothing, nothing),
            ("middle drag, FreeCAD native turn", M, native_on, native_back),
            ("right drag, UseVBO off", R, vbo_off, vbo_back),
            ("right drag, overlays on the view hidden", R, overlay_off, overlay_back),
            ("native turn + VBO off + overlays hidden", M,
             lambda: (native_on(), vbo_off(), overlay_off()), lambda: (overlay_back(), vbo_back(), native_back())),
            ("baseline again, right drag", R, nothing, nothing)]


_bench_note = {}


def bench():
    view, gl = _gl_widget()
    if gl is None:
        App.Console.PrintWarning("FreeWorks bench: no 3D view\n")
        return
    lines = ["FreeWorks 3D bench  %s  view %dx%d px (dpr %.1f)" % (
        time.strftime("%Y-%m-%d %H:%M:%S"), gl.width(), gl.height(), gl.devicePixelRatioF()),
        "nav %s  UseVBO %s  AntiAliasing %s" % (
            _nav(), App.ParamGet(VIEW).GetBool("UseVBO", False), App.ParamGet(VIEW).GetInt("AntiAliasing", 0)), ""]
    _bench.append(True)
    queue = list(_cases())
    App.Console.PrintMessage("FreeWorks bench: %d cases, do not touch the mouse\n" % len(queue))
    _run_next(view, gl, queue, lines)


def _nav():
    try:
        import FreeCADGui as Gui
        return Gui.ActiveDocument.ActiveView.getNavigationType()
    except Exception as error:
        return "? %s" % error


def _run_next(view, gl, queue, lines):
    if not queue:
        path = os.path.join(BASE, "bench-%s.txt" % time.strftime("%H%M%S"))
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        App.Console.PrintMessage("FreeWorks bench: report in %s\n" % path)
        _bench.clear()
        return
    label, button, setup, undo = queue.pop(0)
    try:
        setup()
    except Exception as error:
        lines.append("%s: setup failed: %s" % (label, error))
    frames, ticks = [], []
    last = [time.perf_counter()]

    def swapped():
        frames.append(time.perf_counter())
    ok = QtCore.QObject.connect(gl, QtCore.SIGNAL("frameSwapped()"), swapped)
    tick = QtCore.QTimer()
    tick.setTimerType(QtCore.Qt.PreciseTimer)
    tick.setInterval(TICK_MS)

    def on_tick():
        now = time.perf_counter()
        ticks.append((now - last[0]) * 1000.0)
        last[0] = now
    tick.timeout.connect(on_tick)
    target = gl
    c = QtCore.QPointF(gl.width() / 2.0, gl.height() / 2.0)
    r = min(gl.width(), gl.height()) * 0.2
    state = {"i": 0, "t0": None}
    move = QtCore.QTimer()
    move.setTimerType(QtCore.Qt.PreciseTimer)
    move.setInterval(8)

    def ev(kind, pos, btn, btns):
        if button is None:
            return
        e = QtGui.QMouseEvent(kind, pos, QtCore.QPointF(target.mapToGlobal(pos.toPoint())), btn, btns,
                              QtCore.Qt.NoModifier)
        QtWidgets.QApplication.sendEvent(target, e)

    def step():
        if state["t0"] is None:
            state["t0"] = time.perf_counter()
            del frames[:]
            del ticks[:]
            last[0] = state["t0"]
            ev(QtCore.QEvent.MouseButtonPress, QtCore.QPointF(c.x() + r, c.y()), button, button)
            return
        t = time.perf_counter() - state["t0"]
        a = t * 2.0 * math.pi / 2.5            # a circle every 2.5 s
        p = QtCore.QPointF(c.x() + r * math.cos(a), c.y() + r * math.sin(a))
        if t >= CASE_SECONDS:
            move.stop()
            tick.stop()
            ev(QtCore.QEvent.MouseButtonRelease, p, button, QtCore.Qt.NoButton)
            QtCore.QObject.disconnect(gl, QtCore.SIGNAL("frameSwapped()"), swapped)
            lines.append(_summary(label, frames, ticks, t))
            try:
                undo()
            except Exception as error:
                lines.append("   undo failed: %s" % error)
            QtCore.QTimer.singleShot(1200, lambda: _run_next(view, gl, queue, lines))
            return
        ev(QtCore.QEvent.MouseMove, p, QtCore.Qt.NoButton, button)
    move.timeout.connect(step)
    _bench_note["keep"] = (move, tick, swapped)
    tick.start()
    move.start()


def _summary(label, frames, ticks, wall):
    g0 = sorted(ticks) or [0.0]
    busy = 100.0 * max(0.0, 1.0 - (len(g0) * TICK_MS / 1000.0) / wall)
    if len(frames) < 2:
        return "%-44s %d frames swapped | loop busy %3.0f%% | tick ms p50 %.1f p99 %.1f max %.1f" % (
            label, len(frames), busy, g0[len(g0) // 2], g0[min(len(g0) - 1, int(len(g0) * .99))], g0[-1])
    d = sorted((b - a) * 1000.0 for a, b in zip(frames, frames[1:]))
    n = len(d)
    g = sorted(ticks) or [0.0]
    m = len(g)
    return ("%-44s %5.1f fps | frame ms p50 %5.1f p90 %5.1f p99 %5.1f max %6.1f | >33ms %3d | "
            "loop busy %3.0f%%" % (label, (len(frames) - 1) / (frames[-1] - frames[0]), d[n // 2], d[int(n * .9)],
                                   d[min(n - 1, int(n * .99))], d[-1], sum(1 for x in d if x > 33),
                                   100.0 * max(0.0, 1.0 - (m * TICK_MS / 1000.0) / wall)))


def install():
    timer = QtCore.QTimer(QtWidgets.QApplication.instance())
    timer.setInterval(1000)
    timer.timeout.connect(_poll)
    timer.start()
    _state_keep.append(timer)


_state_keep = []
