# SPDX-License-Identifier: LGPL-2.1-or-later
"""speed-gc: Python's full garbage-collection pass happens while the user waits less often and for less time.

Python looks for reference cycles now and then; its full pass walks every Python object FreeCAD and the add-on hold
(~200,000 after start-up, more as parts are opened). On the cloud bench a full pass took 190-250 ms and came every
2-3 minutes of work, at whatever moment Python was busy: a pointer move, a PropertyManager opening, a menu tick.

Here the full pass is done while the user is idle, then everything that survives is set aside (gc.freeze): the
passes that come while the user works then only look at objects made since. When those passes get slow again (new
parts opened), or something gave the set-aside objects back (the sketch snapper does that when its tool ends), the
next quiet moment does it again; also after a part is closed. Code that scans Python's heap calls thaw() first (frozen
objects are invisible to gc.get_objects/get_referrers). Nothing is kept alive by this: each refresh first gives everything back and
collects it all (gc.unfreeze + gc.collect), so garbage among the set-aside objects is freed at the next refresh.

Quiet = no mouse, key or document activity for QUIET_S seconds (ticks.py's activity clock), no mouse button held, no
menu or dialog popup open, no file opening or rebuild running, no sketch tool holding the snapper's own freeze.
Switch Mod/FreeWorks GcQuietFreeze (default on): off = Python's own collection, as before (gives everything back)."""
import gc
import sys
import time

import FreeCAD as App
from PySide import QtCore

PARAM = "GcQuietFreeze"
QUIET_S = 3.0               # seconds without activity before a refresh may run
CHECK_MS = 2000             # how often the quiet test runs (a few attribute reads)
FIRST_AFTER_S = 15.0        # the first refresh waits this long after start-up (the add-on finishes loading)
SLOW_MS = 25.0              # a full pass slower than this while working asks for a refresh
MIN_GAP_S = 30.0            # at most one refresh this often
_s = {"timer": None, "dirty": True, "last": 0.0, "frozen": 0, "start": None, "on": False, "refreshes": 0,
      "slow": 0, "ms": [], "busy": False}


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return False


def _on_gc(phase, info):
    """Python's own collector: note a slow full pass (one float compare per pass; no allocation on 'start')."""
    if _s["busy"]:
        return                      # our own pass in refresh()
    if phase == "start":
        if info.get("generation") == 2:
            _s["start"] = time.perf_counter()
        return
    st = _s["start"]
    if st is not None and info.get("generation") == 2:
        _s["start"] = None
        if (time.perf_counter() - st) * 1000.0 > SLOW_MS:
            _s["dirty"] = True
            _s["slow"] += 1


def _quiet():
    try:
        ticks = sys.modules.get(__name__.rpartition(".")[0] + ".ticks")
        last = ticks._s["last"] if ticks is not None else None
        if last is None or time.monotonic() - last < QUIET_S:
            return False
        from PySide import QtWidgets
        app = QtWidgets.QApplication
        if app.mouseButtons() != QtCore.Qt.NoButton or app.activePopupWidget() is not None \
                or app.activeModalWidget() is not None:
            return False
        try:
            from . import recovery
            if recovery.busy():
                return False
        except Exception:
            pass
        snap = sys.modules.get(__name__.rpartition(".")[0] + ".fwsketch.snap")
        if snap is not None and getattr(snap, "_GC_HELD", [0])[0] > 0:
            return False            # a sketch tool holds its own freeze; it gives everything back when it ends
        return True
    except Exception:
        return False


def refresh():
    """Collects everything (also what an earlier refresh set aside), then sets the survivors aside."""
    t = time.perf_counter()
    _s["busy"] = True
    try:
        gc.unfreeze()
        gc.collect()
        gc.freeze()
    finally:
        _s["busy"] = False
    _s["frozen"] = gc.get_freeze_count()
    _s["dirty"] = False
    _s["last"] = time.monotonic()
    _s["refreshes"] += 1
    ms = (time.perf_counter() - t) * 1000.0
    _s["ms"] = (_s["ms"] + [round(ms, 1)])[-20:]
    App.Console.PrintLog("FreeCAD: memory tidy while idle: %.0f ms, %d objects set aside\n" % (ms, _s["frozen"]))
    return ms


def thaw():
    """Gives every set-aside object back (gc.unfreeze) before code that scans Python's heap: gc.get_objects() and
    gc.get_referrers() do not see frozen objects (review G1-G3: the quit clean-up in widgets.release_python_hooks
    and teardown.delete_orphans, rcpanes._simple_owner, featuremenu._panel_of). The next quiet moment sets them
    aside again. Also undoes the sketch snapper's freeze; the snapper's own release then finds nothing to undo."""
    gc.unfreeze()
    _s["frozen"] = 0
    _s["dirty"] = True


class _DocWatch:
    """A part closed: its Python-side cycles are garbage now; tidy at the next quiet moment (review)."""

    def slotDeletedDocument(self, doc):
        _s["dirty"] = True


def _quit():
    """Event loop ended: no more tidies, everything back to Python's collector before the quit clean-up scans."""
    try:
        if _s["timer"] is not None:
            _s["timer"].stop()
        thaw()
    except Exception:
        pass
    try:
        gc.callbacks.remove(_on_gc)     # quitguard r2 G7: not called on every collection during Python's finalisation
    except ValueError:
        pass


CHEAP_TICK = "GCQuietCheapTick"
FULL_EVERY = 15             # ticks (30 s): the full count still runs this often, for an unfreeze nobody announced


def _given_back():
    """True when the set-aside objects were given back. gc.get_freeze_count() walks every frozen object (O(n): 10-18 ms
    with FreeCAD's 1.5-2.5 million objects, every 2 s = ~9 ms CPU per second while idle). speed-053s (switch
    GCQuietCheapTick): the only code that unfreezes besides this module is the sketch snapper, whose hold count is
    read instead (held, then back to 0 = it unfroze); the full count runs every FULL_EVERY ticks as a backstop."""
    try:
        if not paths_params().GetBool(CHEAP_TICK, True):
            return gc.get_freeze_count() < _s["frozen"] // 2
    except Exception:
        return gc.get_freeze_count() < _s["frozen"] // 2
    snap = sys.modules.get(__name__.rpartition(".")[0] + ".fwsketch.snap")
    held = getattr(snap, "_GC_HELD", [0])[0] if snap is not None else 0
    was = _s.get("snap_held", 0)
    _s["snap_held"] = held
    if was > 0 and held == 0:
        return True
    _s["ticks"] = _s.get("ticks", 0) + 1
    if _s["ticks"] % FULL_EVERY == 0:
        return gc.get_freeze_count() < _s["frozen"] // 2
    return False


def paths_params():
    from . import paths
    return paths.params()


def _tick():
    try:
        if not enabled():
            if _s["on"]:
                off()
            return
        if not _s["on"]:
            _on()
        if not _s["dirty"] and _given_back():
            _s["dirty"] = True          # given back (the sketch snapper unfreezes when its tool ends)
        if _s["dirty"] and time.monotonic() - _s["last"] > MIN_GAP_S and _quiet():
            refresh()
    except Exception as err:
        App.Console.PrintLog("FreeCAD: memory tidy: %s\n" % err)


def _on():
    _s["on"] = True
    _s["dirty"] = True
    if _on_gc not in gc.callbacks:
        gc.callbacks.append(_on_gc)


def off():
    """Switch turned off: everything back to Python's own collector."""
    _s["on"] = False
    try:
        gc.callbacks.remove(_on_gc)
    except ValueError:
        pass
    snap = sys.modules.get(__name__.rpartition(".")[0] + ".fwsketch.snap")
    if snap is None or getattr(snap, "_GC_HELD", [0])[0] == 0:
        gc.unfreeze()
    _s["frozen"] = 0


def install():
    if _s["timer"] is not None:
        return
    timer = QtCore.QTimer()
    timer.setInterval(CHECK_MS)
    timer.timeout.connect(_tick)
    _s["timer"] = timer
    _s["last"] = time.monotonic() - MIN_GAP_S + FIRST_AFTER_S     # first refresh FIRST_AFTER_S after start-up
    timer.start()
    try:
        _s["doc_watch"] = _DocWatch()
        App.addDocumentObserver(_s["doc_watch"])
    except Exception as err:
        App.Console.PrintLog("FreeCAD: memory tidy doc watch: %s\n" % err)
    try:
        from PySide import QtWidgets
        QtWidgets.QApplication.instance().aboutToQuit.connect(_quit)
    except Exception as err:
        App.Console.PrintLog("FreeCAD: memory tidy quit hook: %s\n" % err)


def stats():
    """For checks: refreshes done, their times (ms), slow full passes seen, objects set aside now."""
    return {"refreshes": _s["refreshes"], "ms": list(_s["ms"]), "slow": _s["slow"], "frozen": gc.get_freeze_count(),
            "on": _s["on"]}
