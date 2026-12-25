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
Rebuilding a drawing again while its views' lines are still being worked out crashes too (plain FreeCAD 26.3: 6 of 6
runs, three rebuilds in a row on a view of a part with 234 holes), so the same wait runs before a drawing rebuilds.
Limits: the wait is for the whole global pool, so an unrelated long task in it can hold a close for up to WAIT_MS;
and if a worker ever waited for the main thread, the wait would run out at WAIT_MS and the old crash risk returns.
A section or detail view of a section view needs that one's cut, which a worker makes. A rebuild starts both at once,
and when the cut is there TechDraw starts the second one again: a detail view then skips that and keeps showing the
part as it was, and a section view paints its hatch half old and half new, which crashes (plain FreeCAD 26.3 too). So
sections that others are made from are drawn first, one after the other, before a drawing rebuilds (sections_first).
Switch: Mod/FreeWorks/SolidWorksFiles TechDrawCloseWait (default on; off = as before)."""

import FreeCAD as App

WAIT_MS = 10000
REBUILD_WAIT_MS = 60000         # a big assembly's lines take longer than a close may
SLOW_S = 0.5
CHAIN = 4                       # the most workers a view starts one after the other, and one look more
_MADE_FROM_VIEW = ("TechDraw::DrawViewSection", "TechDraw::DrawComplexSection", "TechDraw::DrawViewDetail")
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


def _busy():
    from PySide import QtCore
    return QtCore.QThreadPool.globalInstance().activeThreadCount() > 0


def finish(ms=REBUILD_WAIT_MS, starting=False):
    """Wait until TechDraw's workers are done and their results are in the views; True when nothing is left.
    A worker's result waits in the event queue, and taking it starts the next one (the cut, then lines, then faces).
    A view rebuilt between the two is painted half old and half new, which crashes a section's hatch.
    Only those results are taken from the queue: no clicks, no timers. It ends after CHAIN looks in a row that found no
    worker once the results were taken: a view that shows nothing is worked out faster than one look.
    False at once in the middle of a rebuild: a result taken there marks its view as changed, and FreeCAD then rebuilds
    all views a second time while their workers run. starting: the rebuild has not touched a view yet."""
    import time
    if not starting and any(d.Recomputing for d in App.listDocuments().values()):
        return False
    from PySide import QtCore
    pool, event = QtCore.QThreadPool.globalInstance(), int(QtCore.QEvent.Type.FutureCallOut.value)
    t0 = time.monotonic()
    left, quiet = ms, 0
    while left > 0 and quiet < CHAIN:
        pool.waitForDone(int(left))
        QtCore.QCoreApplication.sendPostedEvents(None, event)
        quiet = quiet + 1 if pool.activeThreadCount() == 0 else 0
        left = ms - (time.monotonic() - t0) * 1000
    took = time.monotonic() - t0
    if took > SLOW_S:
        App.Console.PrintLog("FreeCAD: waited %.1f s for drawing work to finish\n" % took)
    return quiet == CHAIN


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


def sections_first(doc):
    """doc is about to rebuild: draws the section views that other views are made from, with all they are made of, where
    these are out of date. The rebuild then draws the rest."""
    bases = {v.BaseView for v in doc.Objects if v.TypeId in _MADE_FROM_VIEW and v.BaseView is not None
             and v.BaseView.isDerivedFrom("TechDraw::DrawViewSection")}
    if not bases:
        return
    needed = bases.union(*(b.OutListRecursive for b in bases))
    done = []
    for o in reversed(doc.TopologicalSortedObjects):    # what others are made of first
        if o in needed and ("Touched" in o.State or o.MustExecute or any(d in o.OutList for d in done)):
            if o.recompute():
                done.append(o)
            if o in bases:
                finish(starting=True)
    for o in done:
        for v in o.InList:
            if v not in done:
                v.touch()
        o.purgeTouched()                        # (taking the worker's result marked it as changed)


class _Observer:
    def slotDeletedDocument(self, doc):          # called before FreeCAD deletes the document's objects
        try:
            if _on() and _has_views(doc) and not wait_idle():
                App.Console.PrintLog("FreeCAD: drawing work still running when %s closed\n" % doc.Name)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: drawing close wait: %s\n" % error)

    def slotBeforeRecomputeDocument(self, doc):
        try:
            if _on() and _has_views(doc):
                finish(starting=True)
                sections_first(doc)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: drawing rebuild wait: %s\n" % error)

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
