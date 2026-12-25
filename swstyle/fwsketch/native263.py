# SPDX-License-Identifier: LGPL-2.1-or-later
"""native263-050: FreeCAD 26.3's own drag relations and FreeWorks' drag to connect.

FreeCAD 26.3 added relations to sketch drags (DrawSketchHandlerDragAutoConstraint): when a dragged
point rests for DragAutoConstraintDelay ms (Sketcher/General, default 400) on a point, a curve, the
origin or an axis, or leaves a line within 2 degrees of horizontal or vertical, the drop adds
Coincident, Point On Object, Symmetric (a line's midpoint), Horizontal or Vertical inside FreeCAD's
own "Drag Point" undo step. It is switched by the sketch's Autoconstraints, the same switch as
FreeWorks' Automatic relations, so it cannot be turned off on its own (the delay tops out at 5 s).

FreeWorks' drag to connect (dragwatch.py) already takes FreeCAD's drop step back and makes the move
again with its own relation when it shows a target (Merge / On edge glyph), which also removes
FreeCAD's relations. Where FreeWorks shows NO target (a drop in empty space, a line left nearly
level, Ctrl or Alt held), FreeCAD 26.3's relation stayed: a relation SOLIDWORKS does not add and
FreeWorks did not show.

This module, on FreeCAD 26.3 and later only:
  - Guard (on unless Sketcher/Snap FwDragNativeGuard = False): after such a drop, if FreeCAD's drop
    step added relations, it is taken back and the point is moved again to where the pointer was,
    with no relation, in one undo step of the same name. Same result as FreeCAD 1.1.4.
  - Native drag relations (Sketcher/Snap FwNativeDragRelations, OFF by default): FreeCAD's own drop
    relation is kept when it made one (Symmetric for a midpoint, Coincident, Point On Object; never its
    Horizontal / Vertical for a nearly level line, which SOLIDWORKS does not add), and
    FreeWorks' own relation is made only where FreeCAD made none (model edges, other sketches,
    quadrants, grid). DragAutoConstraintDelay is set to 0 while it is on (the drop acts at once, as
    SOLIDWORKS does) and put back when it is turned off. Note: FreeCAD also adds Horizontal or
    Vertical when a dragged line ends within 2 degrees of level; SOLIDWORKS does not. Off = guard.
On FreeCAD 1.1.x nothing is installed: drag to connect is unchanged.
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


import FreeCAD as App

SNAP = "User parameter:BaseApp/Preferences/Mod/Sketcher/Snap"
GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
GUARD = "FwDragNativeGuard"              # bool, default True (26.3+ only)
NATIVE = "FwNativeDragRelations"         # bool, default False (26.3+ only)
SAVED_DELAY = "FwNativeDragDelaySaved"   # int, the user's DragAutoConstraintDelay before NATIVE went on
DELAY = "DragAutoConstraintDelay"
DRAG_NAMES = ("Drag Point",)             # FreeCAD's step for one dragged point (26.3 commitDragMove)
TRIES, WAIT_MS = 20, 25

_installed = False
_originals = {}
stats = {"stripped": 0, "kept_native": 0, "fallback": 0, "level_dropped": 0}


def version():
    """(major, minor) of the running FreeCAD: (1, 1) for 1.1.4, (26, 3) for 26.3."""
    try:
        v = App.Version()
        return int(v[0]), int(v[1])
    except Exception:
        return (0, 0)


def has_native_drag():
    """FreeCAD's sketch drags add relations themselves (26.3 and later)."""
    return version() >= (26, 3)


def _p():
    return App.ParamGet(SNAP)


def guard_on():
    return _p().GetBool(GUARD, True)


def native_on():
    return _p().GetBool(NATIVE, False)


def _drag_names():
    names = set(DRAG_NAMES)
    try:
        from PySide import QtCore
        names |= {QtCore.QCoreApplication.translate("Command", n) for n in DRAG_NAMES}
    except Exception as _fw_err:
        _fw_log("fwsketch/native263.py: translate", _fw_err)
    return names


def apply_delay():
    """FwNativeDragRelations on: FreeCAD's drop relation acts at once (delay 0), the user's own delay
    is kept aside; off: the kept delay is put back. Returns the delay now set (None = untouched)."""
    if not has_native_drag():
        return None
    g = App.ParamGet(GENERAL)
    p = _p()
    if native_on():
        if SAVED_DELAY not in p.GetInts():
            p.SetInt(SAVED_DELAY, g.GetInt(DELAY, 400) if DELAY in g.GetInts() else -1)
        g.SetInt(DELAY, 0)
        return 0
    if SAVED_DELAY in p.GetInts():
        old = p.GetInt(SAVED_DELAY, -1)
        p.RemInt(SAVED_DELAY)
        if old < 0:
            g.RemInt(DELAY)
        else:
            g.SetInt(DELAY, old)
        return old
    return None


def native_step(s):
    """(added, names) when FreeCAD's own drop step for session s is on top of the undo list and it
    added relations to the sketch; else (0, names)."""
    sk = s.sketch
    try:
        names = list(sk.Document.UndoNames)
    except Exception:
        return 0, []
    if not names or names == getattr(s, "names_before", None) or names[0] not in _drag_names():
        return 0, names
    added = len(sk.Constraints) - getattr(s, "_fw263_count", len(sk.Constraints))
    return max(0, added), names


def strip(s):
    """Take FreeCAD's drop step (with the relations it added) back and move the point again to where
    the pointer was, with no relation, as one undo step of the same name. Returns relations removed."""
    added, names = native_step(s)
    if added <= 0:
        return 0
    sk = s.sketch
    doc = sk.Document
    from .dragwatch import put_at, settle
    raw = getattr(s, "raw", None)
    if raw is None and getattr(s, "log", None):
        raw = s.log[-1][1]
    if raw is None:
        raw = sk.getPoint(s.geo, s.pos)
        raw = (raw.x, raw.y)
    shape = sk.Geometry
    doc.undo()
    try:
        sk.solve()       # the solver is set up again after the Undo (as dragwatch fix260)
    except Exception as _fw_err:
        _fw_log("fwsketch/native263.py: solve after undo", _fw_err)
    doc.openTransaction(names[0])
    try:
        put_at(sk, shape, s.geo, s.pos, App.Vector(raw[0], raw[1], 0))
        doc.commitTransaction()
    except Exception:
        doc.abortTransaction()
        raise
    settle(sk)
    stats["stripped"] += added
    s.result = ([], "native relations removed: %d" % added)
    return added


LEVEL_TYPES = ("Horizontal", "Vertical")


def keep_native(s):
    """FwNativeDragRelations: FreeCAD's drop step for session s is on top. Keep its point relations
    (Coincident, Point On Object, Symmetric) but not the Horizontal / Vertical it adds when the dragged
    line ends within 2 degrees of level (SOLIDWORKS adds none on a drag; PC 12-05 C3: a midpoint drop
    left the line 0.3 degrees off vertical and got Symmetric + Vertical). When some were dropped, the
    step is made again as one undo step of the same name: the move and the kept relations only.
    Returns the number of relations kept (0 = none kept: FreeWorks' own relation, or the guard, acts)."""
    added, names = native_step(s)
    if added <= 0:
        return 0
    sk = s.sketch
    cons = list(sk.Constraints)
    new = cons[len(cons) - added:]
    keep = [c for c in new if c.Type not in LEVEL_TYPES]
    if not keep:
        return 0
    if len(keep) == len(new):
        return len(keep)
    from .dragwatch import put_at, settle
    doc = sk.Document
    end = sk.getPoint(s.geo, s.pos)
    shape = sk.Geometry
    doc.undo()
    try:
        sk.solve()
    except Exception as _fw_err:
        _fw_log("fwsketch/native263.py: solve after undo (keep)", _fw_err)
    doc.openTransaction(names[0])
    try:
        put_at(sk, shape, s.geo, s.pos, App.Vector(end.x, end.y, 0))
        for c in keep:
            sk.addConstraint(c)
        doc.commitTransaction()
    except Exception:
        doc.abortTransaction()
        raise
    settle(sk)
    stats["level_dropped"] = stats.get("level_dropped", 0) + len(new) - len(keep)
    return len(keep)


def _later(fn, s):
    """Run fn(s) once FreeCAD has handled the release (its drop step is in)."""
    from PySide import QtCore

    def tick():
        try:
            if not s.dropped() and s._fw263_tries < TRIES:
                s._fw263_tries += 1
                QtCore.QTimer.singleShot(WAIT_MS, tick)
                return
            fn(s)
        except Exception:
            import traceback
            App.Console.PrintError("FreeCAD drag relations (26.3): %s" % traceback.format_exc())
    s._fw263_tries = 0
    QtCore.QTimer.singleShot(0, tick)


def install():
    """Wrap dragwatch on FreeCAD 26.3+. Returns True when installed (False on 1.1.x)."""
    global _installed
    if _installed:
        return True
    if not has_native_drag():
        return False
    from . import dragwatch as DW
    Session, Watcher = DW.DragSession, DW.DragWatcher
    _originals.update(init=Session.__init__, finish=Session.finish, close=Session.close,
                      wfinish=Watcher._finish)

    def __init__(self, *a, **k):
        _originals["init"](self, *a, **k)
        try:
            self._fw263_count = len(self.sketch.Constraints)
        except Exception:
            self._fw263_count = None
        self._fw263_done = False

    def finish(self):
        self._fw263_done = True          # FreeWorks' own relation step replaces FreeCAD's drop step
        return _originals["finish"](self)

    def close(self):
        _originals["close"](self)
        try:
            if getattr(self, "_fw263_done", True) or self.pos is None or not getattr(self, "dragged", False) \
                    or getattr(self, "_fw263_count", None) is None:
                return
            self._fw263_done = True
            # native on: FreeCAD's relation was kept already when it made a point relation (wfinish);
            # what reaches here is a drop where it made none, or only Horizontal / Vertical: strip that too
            if not guard_on():
                return
            _later(strip, self)
        except Exception as _fw_err:
            _fw_log("fwsketch/native263.py: close", _fw_err)

    def wfinish(watcher, s):
        """FwNativeDragRelations: keep FreeCAD's drop relation when it made one, else FreeWorks' own."""
        if not native_on() or getattr(s, "_fw263_count", None) is None or s.pos is None:
            return _originals["wfinish"](watcher, s)
        if not s.dropped() and s.tries < TRIES:
            s.tries += 1
            from PySide import QtCore
            QtCore.QTimer.singleShot(WAIT_MS, lambda: wfinish(watcher, s))
            return None
        kept = keep_native(s)
        if kept > 0:
            stats["kept_native"] += 1
            s._fw263_done = True
            s.result = ([], "native relation kept: %d" % kept)
            try:
                s.close()
            finally:
                watcher.last = s
            return None
        stats["fallback"] += 1
        return _originals["wfinish"](watcher, s)

    Session.__init__, Session.finish, Session.close = __init__, finish, close
    Watcher._finish = wfinish
    apply_delay()
    _installed = True
    return True


def uninstall():
    """Put dragwatch back (tests)."""
    global _installed
    if not _installed:
        return
    from . import dragwatch as DW
    DW.DragSession.__init__ = _originals["init"]
    DW.DragSession.finish = _originals["finish"]
    DW.DragSession.close = _originals["close"]
    DW.DragWatcher._finish = _originals["wfinish"]
    _installed = False
