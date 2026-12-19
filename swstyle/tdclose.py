# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: let TechDraw finish its background work before a document closes.

FreeCAD 26.3 finds a view's faces on a worker thread (DrawViewPart::extractFaces -> findFacesV26_3) after the
lines are drawn. Closing the document while that runs deletes the page under the worker, which then crashes in
DrawView::findParentPage (plain FreeCAD 26.3 with no add-ons: 3 of 3 runs crash when a drawing is closed right
after its model changed). FreeCAD does not wait for that worker when a view is deleted, so this waits for it:
when a document that holds TechDraw views is about to close, wait until Qt's global thread pool (which
QtConcurrent::run uses) is idle, at most WAIT_MS. Usually a few milliseconds; nothing happens for documents
without drawing views.
r2: deleting one drawing view while its worker runs crashes the same way (plain FreeCAD 26.3: 3 of 3 runs abort with
QUnhandledException), so the same wait also runs before a TechDraw view is deleted. A wait over SLOW_S is logged.
Limits: the wait is for the whole global pool, so an unrelated long task in it can hold a close for up to WAIT_MS;
and if a worker ever waited for the main thread, the wait would run out at WAIT_MS and the old crash risk returns.
Switch: Mod/FreeWorks/SolidWorksFiles TechDrawCloseWait (default on; off = as before)."""

import FreeCAD as App

WAIT_MS = 10000
SLOW_S = 0.5
_INSTALLED = []


def _on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "TechDrawCloseWait", True)
    except Exception:
        return True


def _has_views(doc):
    try:
        return any(o.TypeId.startswith("TechDraw::DrawView") for o in doc.Objects)
    except Exception:
        return False


def wait_idle(ms=WAIT_MS):
    """Wait until TechDraw's workers are done; True when the pool is idle."""
    try:
        from PySide import QtCore
    except ImportError:
        try:
            from PySide6 import QtCore
        except ImportError:
            return True
    pool = QtCore.QThreadPool.globalInstance()
    if pool.activeThreadCount() == 0:
        return True
    import time
    t0 = time.time()
    done = bool(pool.waitForDone(ms))
    took = time.time() - t0
    if took > SLOW_S:
        App.Console.PrintLog("FreeCAD: waited %.1f s for drawing work to finish\n" % took)
    return done


class _Observer:
    def slotDeletedDocument(self, doc):          # called before FreeCAD deletes the document's objects
        try:
            if _on() and _has_views(doc) and not wait_idle():
                App.Console.PrintLog("FreeCAD: drawing work still running when %s closed\n" % doc.Name)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: drawing close wait: %s\n" % error)

    def slotDeletedObject(self, obj):           # r2: one view deleted (called before FreeCAD deletes it)
        try:
            if obj.TypeId.startswith("TechDraw::DrawView") and _on():
                wait_idle()
        except Exception as error:
            App.Console.PrintLog("FreeCAD: drawing delete wait: %s\n" % error)


def install():
    if _INSTALLED:
        return
    _INSTALLED.append(_Observer())
    App.addDocumentObserver(_INSTALLED[0])
