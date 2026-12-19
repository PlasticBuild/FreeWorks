# SPDX-License-Identifier: LGPL-2.1-or-later
"""Pad-close audit (12-18): delayed calls that work ON an open task panel (fill in a centerline, swap a pattern
editor, refit a spline, update an up-to-body face) and so may run while that panel is open or its edit step is
pending, but never while FreeCAD quits, rebuilds or undoes. Uses calmrecompute.busy (speed thread, padclose r1).

    later(fn, doc, obj=None, allow=("panel", "edit", "step"), ms=100, tries=40, wait_s=600)
    calm(fn, doc, obj=None, ms=200, tries=150)   -> calmrecompute.when_calm (fully calm), gives up after tries x ms
                                                    (30 s by default; callers that must run pass tries=3000, 10 min)

Both take the document OBJECT (and the target object, if it still exists) and run fn only if that very document
is still open and the object is still in it: a document closed and made again under the same name ("Unnamed"),
or an object deleted and made again under the same name, is not the one the call was queued for. Never runs fn
synchronously. Dropped at once when quitting or when the document was closed.

later(): a wait for a rebuild or an undo/redo does not use up a try (r3, second review F1). Both always end, and FreeCAD
pumps timers many times inside one long rebuild, so a call queued from a slotRecomputedObject used to give up before
the rebuild finished and was lost with no message. Those waits are bounded by wait_s seconds of wall clock instead
(10 min, while the document stays open). Only waits for other reasons count against tries."""
import time
import sys

import FreeCAD as App

from . import calmrecompute as _calm

COUNTS = {"ran": 0, "waited": 0, "dropped": 0, "gave_up": 0}


def _timer(ms, fn):
    try:
        startq = sys.modules.get(__package__ + ".startq")
        if startq is None:
            from . import startq
        startq.later(max(1, int(ms)), fn)
        return
    except Exception:
        pass
    from PySide import QtCore
    QtCore.QTimer.singleShot(max(1, int(ms)), fn)


def _undoing(doc):
    try:
        docs = [doc] if doc is not None else list(App.listDocuments().values())
        return any(getattr(d, "Transacting", False) for d in docs)
    except Exception:
        return False


def same(doc, obj=None):
    """doc is still the open document of that name (not closed, not a new one with its name); obj still in it."""
    try:
        if App.listDocuments().get(doc.Name) is not doc:
            return False
        return obj is None or doc.getObject(obj.Name) is obj
    except Exception:       # ReferenceError: the document or object was deleted
        return False


def _guarded(fn, doc, obj):
    def run():
        if not same(doc, obj):
            COUNTS["dropped"] += 1
            return
        fn()
    run.__name__ = getattr(fn, "__name__", "call")
    return run


def calm(fn, doc, obj=None, ms=200, tries=150):
    try:
        name = doc.Name
    except Exception:
        return
    _calm.when_calm(_guarded(fn, doc, obj), doc_name=name, ms=ms, tries=tries)


def later(fn, doc, obj=None, allow=("panel", "edit", "step"), ms=100, tries=40, wait_s=600):
    state = {"left": tries, "until": time.monotonic() + wait_s}

    def attempt():
        if not same(doc, obj):
            COUNTS["dropped"] += 1
            return
        why = _calm.busy(doc)
        if why == "closing":
            COUNTS["dropped"] += 1
            return
        undoing = _undoing(doc)
        if (why and why not in allow) or undoing:
            step = ms
            if why == "rebuild" or undoing:         # always ends: bounded by time, not by how often FreeCAD pumps
                if time.monotonic() >= state["until"]:
                    COUNTS["gave_up"] += 1
                    return
                step = max(ms, 20)                  # no 1 ms re-arm at every pump of a long rebuild
            else:
                state["left"] -= 1
                if state["left"] <= 0:
                    COUNTS["gave_up"] += 1
                    return
            COUNTS["waited"] += 1
            _timer(step, attempt)
            return
        COUNTS["ran"] += 1
        try:
            fn()
        except Exception as err:
            App.Console.PrintLog("FreeCAD calmpanel: %s\n" % err)

    _timer(ms, attempt)
