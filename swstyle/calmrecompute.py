# SPDX-License-Identifier: LGPL-2.1-or-later
"""padclose-1217: one check for "is it safe to rebuild a document now?", and a way to wait until it is.

Document observers (slotCreatedObject, slotDeletedObject, ...) often queue a short timer that adds an object
and rebuilds. That timer can fire while a task panel (PropertyManager) is closing, inside an open undo step,
during a rebuild, or while FreeCAD quits. On FreeCAD 26.3 a rebuild there crashed in 36 of 200 stress starts
(material.py's new-Body timer while the Pad panel closed). Calls made through here run only when none of that
is going on, and are dropped during quit.

    busy(doc=None)  -> "" when calm, else a short reason ("closing", "panel", "edit", "step", "rebuild")
    when_calm(fn, doc_name=None, ms=200, tries=25)
                    -> run fn() once it is calm; try again every ms; give up quietly after tries
                       (tries=None: keep waiting, for work that must happen once the user closes a panel).
                       Dropped at once if the add-on is quitting or the named document was closed.
Never runs fn synchronously: the first try is a timer, so it is safe to call from inside an observer.
"""
import sys

import FreeCAD as App

_FW_SEEN = set()
COUNTS = {"ran": 0, "waited": 0, "dropped": 0, "gave_up": 0}


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _closing():
    teardown = sys.modules.get(__package__ + ".teardown") if __package__ else None
    try:
        if teardown is not None and teardown.closing():
            return True
    except Exception as err:
        _fw_log("calmrecompute.py:closing", err)
    try:
        from PySide import QtCore
        return bool(QtCore.QCoreApplication.closingDown())
    except Exception:
        return False


def rebuilding():
    """True while FreeCAD rebuilds a document: see safetimer.rebuilding(). For a repeating timer that works on shapes:
    skip this turn (single shots wait by themselves)."""
    from . import safetimer
    return safetimer.rebuilding()


def busy(doc=None):
    """Why a rebuild now is unsafe, or "" when it is calm. doc: the document about to change (optional)."""
    if _closing():
        return "closing"
    try:
        if App.getActiveTransaction() is not None:
            return "step"
    except Exception as err:
        _fw_log("calmrecompute.py:transaction", err)
    try:
        docs = [doc] if doc is not None else list(App.listDocuments().values())
        for d in docs:
            if getattr(d, "Recomputing", False):
                return "rebuild"
            if getattr(d, "HasPendingTransaction", False):
                return "step"
    except Exception as err:
        _fw_log("calmrecompute.py:docs", err)
    if not App.GuiUp:
        return ""
    try:
        import FreeCADGui as Gui
        if Gui.Control.activeDialog():
            return "panel"
        for name in list(App.listDocuments()):
            gdoc = Gui.getDocument(name)
            if gdoc is not None and gdoc.getInEdit() is not None:
                return "edit"
    except Exception as err:
        _fw_log("calmrecompute.py:gui", err)
    return ""


def _later(ms, fn):
    try:
        startq = sys.modules.get(__package__ + ".startq") if __package__ else None
        if startq is None and __package__:
            from . import startq
        startq.later(max(1, int(ms)), fn)
        return
    except Exception as err:
        _fw_log("calmrecompute.py:later", err)
    from PySide import QtCore
    QtCore.QTimer.singleShot(max(1, int(ms)), fn)


def _doc_open(name):
    try:
        return name is None or name in App.listDocuments()
    except Exception:
        return False


def when_calm(fn, doc_name=None, ms=200, tries=25, first_ms=0):
    """Run fn() (no arguments) once busy() is "" for the named document; see the module text."""
    state = {"left": tries}

    def attempt():
        if _closing() or not _doc_open(doc_name):
            COUNTS["dropped"] += 1
            return
        try:
            doc = App.getDocument(doc_name) if doc_name else None
        except Exception:
            COUNTS["dropped"] += 1
            return
        if busy(doc):
            if state["left"] is not None:
                state["left"] -= 1
                if state["left"] <= 0:
                    COUNTS["gave_up"] += 1
                    return
            COUNTS["waited"] += 1
            _later(ms, attempt)
            return
        COUNTS["ran"] += 1
        try:
            fn()
        except Exception as err:
            _fw_log("calmrecompute.py:%s" % getattr(fn, "__name__", "call"), err)

    _later(first_ms, attempt)
