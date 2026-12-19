# SPDX-License-Identifier: LGPL-2.1-or-later
"""Idle rest for FreeWorks' polling timers.

About 70 FreeWorks timers keep the look in step with what FreeCAD is doing (the tab row, the status bar, the Selection Filter
pointer, the prompts, the sketch helpers). They only have something to do when something changed: the user did something, or a
document changed. So once nothing has happened for DEEP_AFTER seconds they all stop, and they start again the moment anything
happens: a mouse move, click, wheel turn, key, touch or tablet event, a window activated, shown, resized or maximized, a
selection change, or a document created, activated, changed, recomputed, undone or closed (a macro or the Python console changing the
model counts). Each restarts at its own rate, so it catches up within its own interval, as when it first started.

Which timers: every repeating timer under 10 s started by one of the add-on's pollers (POLLERS: the module and function that
start it; found by running the add-on idle), plus the ones a module hands over with slow_when_idle(timer). Not touched: one-shot
timers, longer ones (auto-recovery, update checks, scheduled tasks), and anything started elsewhere (a motion study playing, a
slicer or download running, a view spin: those keep running while the user watches).
extapps/58 (2026-11-19), replacing the 1/4-rate slow-down of extapps/46 (kept as the fallback when IdleRest is off).
Switches (Mod/FreeWorks): IdleThrottle (default on; off = timers always at full rate), IdleRest (default on; off = the 46
behaviour: 1/4 rate after 15 s, at most 2 s). A timer stopped by its own code while resting stays stopped."""
import sys
import time
import weakref

import FreeCAD as App
from PySide import QtCore

PARAM = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
IDLE_AFTER = 15.0           # IdleRest off: seconds without anything happening before the polling slows
FACTOR = 4                  # IdleRest off: the slowed interval: base * FACTOR, at most CAP_MS (never faster than the base)
CAP_MS = 2000
DEEP_AFTER = 10.0           # seconds without anything happening before the pollers stop
CALM_AFTER = 2.0            # extapps/70: seconds without anything happening before the pollers run at 1/FACTOR rate
DEEP_MAX_MS = 10000         # repeating timers at least this slow are left alone (they cost nothing)
POLLERS = frozenset([
    ("swstyle.activewin", "install"),
    ("swstyle.altface", "install"),
    ("swstyle.asmctrlcopy", "install"),
    ("swstyle.asmmotion", "__init__"),
    ("swstyle.asmstudytabs", "install"),
    ("swstyle.chrome", "__init__"),
    ("swstyle.cosmeticthread", "start"),
    ("swstyle.dimcommands", "start"),
    ("swstyle.dimensionpm", "__init__"),
    ("swstyle.dismissedicon", "__init__"),
    ("swstyle.docstyle", "install"),
    ("swstyle.drawhud", "register"),
    ("swstyle.drawlineformat", "install"),
    ("swstyle.drawpmparts", "register"),
    ("swstyle.drawsheet", "install"),
    ("swstyle.firststart", "install"),
    ("swstyle.flyouttree", "__init__"),
    ("swstyle.fmtree", "__init__"),
    ("swstyle.freezeview", "__init__"),
    ("swstyle.fwsketch.bigsketch", "__init__"),
    ("swstyle.fwsketch.pointshow", "__init__"),
    ("swstyle.fwsketch.splinehandles", "start"),
    ("swstyle.fwsketch.splineshow", "__init__"),
    ("swstyle.fwsketch.virtualsharps", "__init__"),
    ("swstyle.instant3d", "start"),
    ("swstyle.leftpane", "__init__"),
    ("swstyle.linebar", "__init__"),
    ("swstyle.linestyles", "install"),
    ("swstyle.modelorigin", "__init__"),
    ("swstyle.multibody", "__init__"),
    ("swstyle.nativepms", "install"),
    ("swstyle.optionsextras2", "install"),
    ("swstyle.optionsextras3", "_sync_camera_timer"),
    ("swstyle.pathlength", "__init__"),
    ("swstyle.pmprompts", "install"),
    ("swstyle.quicktips", "__init__"),
    ("swstyle.rapidsketch", "__init__"),
    ("swstyle.relationspm", "__init__"),
    ("swstyle.rollbackbar", "__init__"),
    ("swstyle.saveas", "install_smart_save"),
    ("swstyle.selfilter", "__init__"),
    ("swstyle.shell", "enable"),
    ("swstyle.silhouette", "__init__"),
    ("swstyle.simplifiedui", "install"),
    ("swstyle.sketchcenterlines", "install"),
    ("swstyle.sketchorigin", "__init__"),
    ("swstyle.sketchtriad", "start"),
    ("swstyle.sketchview", "__init__"),
    ("swstyle.sketchxpert", "__init__"),
    ("swstyle.splinetools", "__init__"),
    ("swstyle.swmenus", "install"),
    ("swstyle.tabstrip", "apply"),
    ("swstyle.treelook", "install"),
    ("swstyle.treerefs", "install"),
    ("swstyle.undowording", "install"),
    ("swstyle.viewanim", "install"),
    ("swstyle.viewmenu", "install"),
    ("swstyle.viewspeeds", "install"),
    ("swstyle.windowmenu", "install"),
])
# idlecpu r1 (12-18): pollers found still running with a part open and nothing happening (cloud profile, 1103s +
# 053q r2 + 053o + 053s): each only follows something that changes after activity (a dialog, a sketch tool, the
# window, the selection, a recompute, the draw style, the theme). Matched on the starting function's qualified name
# (co_qualname), so one class's __init__ is not every __init__ in its module. Switch IdleRestMore (default on; read
# once at start-up; off = these keep polling while idle, as before).
POLLERS_MORE = frozenset([
    ("swstyle.pmlength", "install"),
    ("swstyle.pmnogrey", "install"),
    ("swstyle.docbuttons", "DocButtons.__init__"),
    ("swstyle.docbuttons", "PaneHandle.__init__"),
    ("swstyle.scenebg", "SceneBackground.__init__"),
    ("swstyle.simfit", "install"),
    ("swstyle.sketchconflict", "install"),
    ("swstyle.nativepms", "_PanelGoneGuard.__init__"),
    ("swstyle.asmpartdrag", "install"),
    ("swstyle.realview", "install"),
    ("swstyle.smextrude", "register"),
    ("swstyle.displaystates", "ConfigPane.__init__"),
    ("swstyle.flatselect", "FlatSelection.__init__"),
    # FreeCAD 1.1.4 only (26.3 leaves these stopped or never makes them): the status-bar readout fix (100 ms; FreeCAD
    # rewrites that line on pointer moves only) and a hidden Tasks pane's PropertyManager header, drag handles and
    # preview eye ticks (300 / 150 / 250 ms) with no dialog open
    ("swstyle.statustips", "_move_readout"),
    ("swstyle.propertymanager", "Header.__init__"),
    ("swstyle.pmhandles", "HandleSet.__init__"),
    ("swstyle.pmpreview", "Preview.__init__"),
])
# The PropertyManager ones rest (and calm) only while no task dialog is open: an open PropertyManager keeps its
# 300 ms header tick, so a page its own code changes is dressed again within a tick, as before.
PM_SITES = frozenset([
    ("swstyle.propertymanager", "Header.__init__"),
    ("swstyle.pmhandles", "HandleSet.__init__"),
    ("swstyle.pmpreview", "Preview.__init__"),
])


def _pm_kept(key):
    """A PropertyManager poller while a task dialog is open: left at full rate."""
    if _sites.get(key) not in PM_SITES:
        return False
    try:
        import FreeCADGui as Gui
        return bool(Gui.Control.activeDialog())
    except Exception:
        return True
_more = [None]              # IdleRestMore, read at the first poller start

# idlecpu r2 (12-18): a bare pointer move (no button held, no key, no click, no window/selection/document change) only
# needs the pollers that follow the pointer. Measured on Linux 1.1.4 with a part open and the mouse moved every 11-45 s:
# each move woke ~75 pollers for 10 s, 3.9% of a core against stock's 2.3%. Now, while nothing else has happened for
# DEEP_AFTER seconds:
#  - the pollers in MOVE_SKIP are not started by a bare move at all (they follow commands, documents, sketches or the
#    camera, none of which a bare move changes); the first other activity starts them as before;
#  - the others rest again MOVE_DEEP_AFTER seconds after the last bare move instead of DEEP_AFTER.
# Anything else (click, key, wheel, drag, window, selection, document) is a full wake with the old 10 s, as before.
# Switch IdleWakeShort (default on; read once at start-up; off = every move is a full 10 s wake, as r1).
MOVE_DEEP_AFTER = 3.0
MOVE_SKIP = frozenset([
    ("swstyle.shell", "enable"),          # Shell.refresh: CommandManager button states, tabs, status bar
    ("swstyle.shell", "__init__"),        # Shell._watch: dialog / sketch / pane title tracking
    ("swstyle.linestyles", "install"),    # sketch line styles drawn in the 3D view
    ("swstyle.viewanim", "install"),      # a view turning on its own (started by a click, key, wheel or drag release)
    ("swstyle.rollbackbar", "__init__"),  # rollback bar position in the tree
    ("swstyle.tabstrip", "apply"),        # CommandManager tab row
    ("swstyle.silhouette", "__init__"),   # silhouette edges after a camera or model change
    ("swstyle.treerefs", "install"),      # tree reference markers
])
_short = [None]             # IdleWakeShort

# idlecpu r3 (12-18): classified every poller ticks rests (82 on a part, dump in the package). Only these follow the
# pointer itself, so only these are started by a bare move: the Selection Filter's pointer shape over the 3D view,
# the status-bar coordinates FreeCAD rewrites on pointer moves, and Instant3D's arrows drawn at the pointer.
# Everything else follows a click, key, wheel, drag, window, selection, document, dialog or camera change, which wake
# them all as before. While a sketch is in edit or a task dialog (PropertyManager) is open, a bare move is a full wake
# (hover feedback in sketch tools and PM handles). Switch IdleMoveWakeFew (default on; read once; off = r2:
# MOVE_SKIP only). Needs IdleWakeShort on.
MOVE_WAKE = frozenset([
    ("swstyle.selfilter", "__init__"),
    ("swstyle.statustips", "_move_readout"),
    ("swstyle.instant3d", "start"),
])
_few = [None]               # IdleMoveWakeFew
_editing = {"t": 0.0, "v": False}


def _few_on():
    if _few[0] is None:
        _few[0] = _param("IdleMoveWakeFew")
    return _few[0]


class _AllBut(object):
    """wake(skip=...) for r3: skip every site but MOVE_WAKE."""
    def __contains__(self, site):
        return site not in MOVE_WAKE

    def __bool__(self):
        return True
_ALL_BUT_WAKE = _AllBut()


def _busy_edit():
    """A sketch in edit or a task dialog open (checked at most every 0.5 s: mouse moves come fast)."""
    now = time.monotonic()
    if now - _editing["t"] < 0.5:
        return _editing["v"]
    v = False
    try:
        import FreeCADGui as Gui
        if Gui.Control.activeDialog():
            v = True
        else:
            gdoc = Gui.ActiveDocument
            vp = gdoc.getInEdit() if gdoc is not None else None
            v = vp is not None
    except Exception:
        v = True
    _editing["t"], _editing["v"] = now, v
    return v


def _short_on():
    if _short[0] is None:
        _short[0] = _param("IdleWakeShort")
    return _short[0]
_reg = []                   # [timer, base ms, slowed ms or None]  (slow_when_idle)
_adopted = {}               # id(timer) -> weakref to a poller timer
_stopped = {}               # id(timer) -> weakref: the timers resting stopped (and only those)
# pollers that only keep the window's chrome current: held while a mouse button is down in a 3D view (extapps/61)
DRAG_HOLD = frozenset([("swstyle.rollbackbar", "__init__"), ("swstyle.tabstrip", "apply"), ("swstyle.shell", "enable"),
                       ("swstyle.shell", "__init__")])
_sites = {}                 # id(timer) -> (module, function) that started it, for the POLLERS ones
_held = {}                  # id(timer) -> weakref: the timers a drag stopped (and only those)
_s = {"last": time.monotonic(), "last_real": time.monotonic(), "partial": False, "slow": False, "deep": False, "timer": None, "ready": False, "hooked": False,
      "rests": 0, "wakes": 0}
_orig = {"start": None, "stop": None}


def _valid(timer):
    try:
        from .safeguards import valid
        return valid(timer)
    except Exception:
        return True


def _param(name):
    try:
        return App.ParamGet(PARAM).GetBool(name, True)
    except Exception:
        return True


def enabled():
    return _param("IdleThrottle")


def rest_enabled():
    return _param("IdleRest")


# ------------------------------------------------------------------ which timers
def _adopt(timer):
    try:
        if timer.isSingleShot() or timer.interval() >= DEEP_MAX_MS:
            return False
        _adopted[id(timer)] = weakref.ref(timer)
        return True
    except Exception:
        return False


def _start_hook(self, *args):
    _orig["start"](self, *args)
    try:
        key = id(self)
        if key in _stopped:
            del _stopped[key]           # its own code started it again: it runs, as it asked
        _held.pop(key, None)
        if key not in _sites:
            f = sys._getframe(1)
            site = (f.f_globals.get("__name__"), f.f_code.co_name)
            if site in POLLERS or site in DRAG_HOLD:
                _sites[key] = site
                if key not in _adopted:
                    _adopt(self)
            elif _more_on():
                qual = (site[0], getattr(f.f_code, "co_qualname", site[1]))
                if qual in POLLERS_MORE:
                    _sites[key] = qual
                    if key not in _adopted:
                        _adopt(self)
    except Exception:
        pass


def _more_on():
    if _more[0] is None:
        _more[0] = _param("IdleRestMore")
    return _more[0]


def _stop_hook(self, *args):
    _orig["stop"](self, *args)
    try:
        _stopped.pop(id(self), None)    # its own code stopped it: do not start it again on waking
        _held.pop(id(self), None)
    except Exception:
        pass


def install_hook():
    """Called first thing at start-up, before any poller starts. Idempotent."""
    if _s["hooked"]:
        return
    _s["hooked"] = True
    _orig["start"], _orig["stop"] = QtCore.QTimer.start, QtCore.QTimer.stop
    QtCore.QTimer.start = _start_hook
    QtCore.QTimer.stop = _stop_hook
    _ensure()


def slow_when_idle(timer):
    """Registers a repeating QTimer (call it after the interval is set); returns the timer."""
    _reg.append([timer, timer.interval(), None])
    _adopt(timer)
    _ensure()
    return timer


# ------------------------------------------------------------------ resting and waking
def _live(ref):
    timer = ref()
    if timer is None or not _valid(timer):
        return None
    return timer


_calmed = {}                # extapps/70: id(timer) -> (weakref, its own interval, the slowed interval)


def calm_enabled():
    return _param("IdleCalm")


def calm():
    """extapps/70: every running poller at a quarter of its rate, at most every CAP_MS (never faster than its own):
    2 s after the last thing that happened (an opened file kept ~70 pollers at full rate until the 10 s rest:
    about 2 s of CPU after each open)."""
    _s["calm"] = True
    pm_open = None
    for key, ref in list(_adopted.items()):
        if key in _calmed:
            continue
        if key in _sites and _sites[key] in PM_SITES:
            if pm_open is None:
                pm_open = _pm_kept(key)
            if pm_open:
                continue
        timer = _live(ref)
        if timer is None:
            continue
        try:
            base = timer.interval()
            target = min(base * FACTOR, max(base, CAP_MS))
            if target > base and timer.isActive():
                timer.setInterval(target)
                _calmed[key] = (ref, base, target)
        except RuntimeError:
            _adopted.pop(key, None)


def uncalm():
    """Back to full rate (something happened). A timer whose code changed its interval meanwhile keeps that."""
    _s["calm"] = False
    for key, (ref, base, slowed) in list(_calmed.items()):
        timer = _live(ref)
        try:
            if timer is not None and timer.interval() == slowed:
                active = timer.isActive()
                timer.setInterval(base)
                if not active:
                    (_orig["stop"] or QtCore.QTimer.stop)(timer)    # setInterval leaves a stopped timer stopped
        except RuntimeError:
            pass
    _calmed.clear()


def rest():
    """Stops every poller that is running (nothing is happening)."""
    _s["deep"] = True
    _s["partial"] = False
    _s["rests"] += 1
    _watch_changes(True)
    stop = _orig["stop"] or QtCore.QTimer.stop
    pm_open = None
    for key, ref in list(_adopted.items()):
        timer = _live(ref)
        if timer is None:
            _adopted.pop(key, None)
            continue
        if key in _sites and _sites[key] in PM_SITES:
            if pm_open is None:
                pm_open = _pm_kept(key)
            if pm_open:
                continue
        try:
            if timer.isActive():
                stop(timer)
                _stopped[key] = ref
        except RuntimeError:
            _adopted.pop(key, None)


def _pm_resume():
    """Resting, and a task dialog opened without any input (a macro): its PropertyManager pollers run again."""
    keys = [k for k in _stopped if _sites.get(k) in PM_SITES]
    if not keys or not _pm_kept(keys[0]):
        return
    start = _orig["start"] or QtCore.QTimer.start
    for key in keys:
        timer = _live(_stopped.pop(key))
        try:
            if timer is not None and not timer.isActive():
                start(timer)
        except RuntimeError:
            pass


def _follows_pointer(ref):
    """r2 review F1: the frameless window's edge-cursor poll (shell.FrameHelper, started in its enable(), the same site
    as Shell.refresh) follows the pointer: a bare move starts it."""
    try:
        t = _live(ref)
        p = t.parent() if t is not None else None
        return p is not None and type(p).__name__ == "FrameHelper"
    except Exception:
        return False


def wake(skip=None):
    """Starts again every poller rest() stopped, at its own interval. idlecpu r2: skip = sites left resting (a bare
    pointer move); they stay in _stopped, and the next full wake starts them."""
    _s["deep"] = False
    _s["wakes"] += 1
    _watch_changes(False)
    start = _orig["start"] or QtCore.QTimer.start
    for key, ref in list(_stopped.items()):
        if skip is not None and _sites.get(key) in skip and not _follows_pointer(ref):
            continue
        timer = _live(ref)
        try:
            if timer is not None and not timer.isActive():
                start(timer)
        except RuntimeError:
            pass
        _stopped.pop(key, None)
    _s["partial"] = bool(skip) and bool(_stopped)


def _in_3d_view(obj):
    """A widget inside a 3D view (its viewport or a child of it)."""
    try:
        w = obj
        for _i in range(6):
            if w is None:
                return False
            if "View3DInventor" in w.metaObject().className():
                return True
            w = w.parent()
    except Exception:
        return False
    return False


def drag_start():
    """A mouse button went down in a 3D view: the chrome pollers wait until it comes up."""
    _s["drag"] = True
    stop = _orig["stop"] or QtCore.QTimer.stop
    for key, site in list(_sites.items()):
        if site not in DRAG_HOLD:
            continue
        ref = _adopted.get(key)
        timer = _live(ref) if ref is not None else None
        if timer is None:
            _sites.pop(key, None)
            continue
        try:
            if timer.isActive():
                stop(timer)
                _held[key] = ref
        except RuntimeError:
            _sites.pop(key, None)


def drag_end():
    _s["drag"] = False
    start = _orig["start"] or QtCore.QTimer.start
    for key, ref in list(_held.items()):
        timer = _live(ref)
        try:
            if timer is not None and not timer.isActive() and not _s["deep"]:
                start(timer)
            elif timer is not None and _s["deep"]:
                _stopped[key] = ref     # resting meanwhile: waking starts it
        except RuntimeError:
            pass
    _held.clear()


def dragging():
    return bool(_s.get("drag"))


_PRESS = QtCore.QEvent.MouseButtonPress
_RELEASE = QtCore.QEvent.MouseButtonRelease
_MOVES = tuple(getattr(QtCore.QEvent, n) for n in ("MouseMove", "TabletMove", "HoverMove") if hasattr(QtCore.QEvent, n))


def _bare_move(event):
    """idlecpu r2: a pointer move with no mouse button held."""
    try:
        if event is None or event.type() not in _MOVES:
            return False
        from PySide import QtWidgets
        return QtWidgets.QApplication.mouseButtons() == QtCore.Qt.NoButton
    except Exception:
        return False


def _activity(_obj=None, _event=None):
    now = time.monotonic()
    _s["last"] = now
    bare = _short_on() and _bare_move(_event)
    if bare and _few_on() and _busy_edit():
        bare = False        # idlecpu r3: sketching or a PropertyManager open: a move is work
    if not bare:
        _s["last_real"] = now
    if _event is not None:
        try:
            t = _event.type()
            if t == _PRESS:
                if not _s.get("drag") and _in_3d_view(_obj):
                    drag_start()
            elif t == _RELEASE and _s.get("drag"):
                drag_end()
        except Exception:
            pass
    if _s["deep"]:
        wake((_ALL_BUT_WAKE if _few_on() else MOVE_SKIP) if bare and rest_enabled() else None)
    elif _s["partial"] and not bare:
        wake()              # idlecpu r2: the pollers a bare move left resting
    if _s.get("calm"):
        uncalm()            # extapps/70
    if _s["slow"]:
        speed_up()
    return False


# idlecpu r4 (12-19, Linux 26.3): a pointer that stops over a button or the 3D view brings up a tooltip (QTipLabel)
# or FreeCAD's notification label; their Show/Resize was taken as a window opening = a full wake of every poller for
# the whole pause (4-7% of a core against stock's 2-3% at such stops). Pop-ups that only follow the pointer are not
# activity. Switch IdlePopupsQuiet (default on; read once; off = r3).
_popq = [None]
_POPUP_CLASSES = ("QTipLabel", "Gui::NotificationLabel")


def _popups_quiet():
    if _popq[0] is None:
        _popq[0] = _param("IdlePopupsQuiet")
    return _popq[0]


def _pointer_popup(obj):
    try:
        if obj.metaObject().className() in _POPUP_CLASSES:
            return True
        return (obj.windowType() == QtCore.Qt.ToolTip)
    except Exception:
        return False


def _window_activity(obj, event):
    """Shown, resized, maximized, activated: only for windows (a tiled or maximized main window, a dialog opening)."""
    try:
        if obj.isWidgetType() and obj.isWindow():
            if _popups_quiet() and _pointer_popup(obj):
                return False
            _activity()
    except Exception:
        pass
    return False


def slow_down():
    _s["slow"] = True
    for entry in list(_reg):
        timer, base, slowed = entry
        if not _valid(timer):
            _reg.remove(entry)
            continue
        try:
            current = timer.interval()
            if slowed is not None and current != slowed:
                entry[1] = base = current           # its code changed the interval: that is the base now
            elif slowed is None and current != base:
                entry[1] = base = current
            target = min(base * FACTOR, max(base, CAP_MS))
            if target > base and slowed is None:
                timer.setInterval(target)
                entry[2] = target
        except RuntimeError:
            _reg.remove(entry)


def speed_up():
    _s["slow"] = False
    for entry in list(_reg):
        timer, base, slowed = entry
        if slowed is None:
            continue
        entry[2] = None
        try:
            if _valid(timer):
                if timer.interval() == slowed:
                    timer.setInterval(base)
                else:
                    entry[1] = timer.interval()      # changed meanwhile: keep that
            else:
                _reg.remove(entry)
        except RuntimeError:
            _reg.remove(entry)


def _tick():
    if _s.get("drag"):
        try:
            up = __import__("PySide.QtWidgets", fromlist=["x"]).QApplication.mouseButtons() == QtCore.Qt.NoButton
        except Exception:
            up = True
        if up:
            drag_end()                  # the release went elsewhere
    if not enabled():
        if _s["deep"] or _s["partial"]:
            wake()
        if _s.get("calm"):
            uncalm()
        if _s["slow"]:
            speed_up()
        return
    if _s["deep"]:
        _pm_resume()
    quiet = time.monotonic() - _s["last"]
    if rest_enabled():
        if _s["slow"]:
            speed_up()
        if quiet > CALM_AFTER and not _s["deep"] and not _s.get("drag") and calm_enabled():
            calm()          # extapps/70: also takes in pollers started since the last calm
        elif _s.get("calm") and not calm_enabled():
            uncalm()
        quiet_real = time.monotonic() - _s["last_real"]
        short = _short_on() and quiet_real > DEEP_AFTER and quiet > MOVE_DEEP_AFTER
        if not _s["deep"] and (quiet > DEEP_AFTER or short):
            try:
                held = QtCore.QCoreApplication.instance() is not None and \
                    __import__("PySide.QtWidgets", fromlist=["x"]).QApplication.mouseButtons() != QtCore.Qt.NoButton
            except Exception:
                held = False
            if not held:
                rest()
        return
    if _s["deep"] or _s["partial"]:
        wake()
    if not _s["slow"] and quiet > IDLE_AFTER:
        slow_down()


class _Docs:
    """A document made, opened, activated, changed, recomputed or closed is activity (macros and scripts)."""
    def slotCreatedDocument(self, doc):
        _activity()

    def slotActivateDocument(self, doc):
        _activity()

    def slotRecomputedDocument(self, doc):
        _activity()

    def slotDeletedDocument(self, doc):
        _activity()

    def slotCreatedObject(self, obj):
        _activity()

    def slotDeletedObject(self, obj):
        _activity()

    def slotUndoDocument(self, doc):
        _activity()

    def slotRedoDocument(self, doc):
        _activity()


class _Changes:
    """Only while resting: the first property change (a macro, the Python console, a script) wakes the pollers. Not kept
    the rest of the time, so a model opening or recomputing does not pay a call per change for it."""
    def slotChangedObject(self, obj, prop):
        _activity()


def _watch_changes(on):
    try:
        if on and _s.get("changes") is None:
            _s["changes"] = _Changes()
            App.addDocumentObserver(_s["changes"])
        elif not on and _s.get("changes") is not None:
            obs, _s["changes"] = _s["changes"], None
            # not from inside the notification that woke us: FreeCAD is still calling the observer
            QtCore.QTimer.singleShot(0, lambda: App.removeDocumentObserver(obs))
    except Exception as error:
        App.Console.PrintLog("FreeCAD ticks: %s\n" % error)


class _Selection:
    def addSelection(self, *args):
        _activity()

    def removeSelection(self, *args):
        _activity()

    def setSelection(self, *args):
        _activity()

    def clearSelection(self, *args):
        _activity()


def _ensure():
    if _s["ready"]:
        return
    _s["ready"] = True
    try:
        from . import events
        E = QtCore.QEvent
        types = [E.MouseMove, E.MouseButtonPress, E.MouseButtonRelease, E.MouseButtonDblClick, E.Wheel, E.KeyPress, E.KeyRelease,
                 E.TouchBegin, E.ShortcutOverride]
        for name in ("TabletMove", "TabletPress", "NativeGesture", "Gesture"):
            if hasattr(E, name):
                types.append(getattr(E, name))
        events.register("ticks", types, _activity)
        win = [E.Show, E.Resize, E.WindowStateChange, E.WindowActivate, E.ActivationChange]
        if hasattr(E, "ApplicationStateChange"):
            win.append(E.ApplicationStateChange)
        events.register("ticks.windows", win, _window_activity)
    except Exception as error:
        App.Console.PrintLog("FreeCAD ticks: %s\n" % error)
    try:
        _s["docs"] = _Docs()
        App.addDocumentObserver(_s["docs"])
    except Exception as error:
        App.Console.PrintLog("FreeCAD ticks: %s\n" % error)
    try:
        if App.GuiUp:
            import FreeCADGui as Gui
            _s["sel"] = _Selection()
            Gui.Selection.addObserver(_s["sel"])
    except Exception as error:
        App.Console.PrintLog("FreeCAD ticks: %s\n" % error)
    t = QtCore.QTimer()
    t.setInterval(1000)
    t.timeout.connect(_tick)
    (_orig["start"] or QtCore.QTimer.start)(t)
    _s["timer"] = t
