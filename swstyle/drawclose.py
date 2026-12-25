# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: a sheet closed safely.

FreeCAD's TechDraw can crash when a drawing closes while the mouse rests on a dimension: the sheet's scene still
holds the dimension as hovered, and once the document is gone a hover leave (Qt replays the last mouse move from a
timer) asks the deleted document for its view provider (QGIDatumLabel::hoverLeaveEvent -> QGIView::isVisible ->
Gui::Document::getViewProvider). Before a sheet's window or its document goes, the scene is told the mouse has
left (while the document is still there), mouse input to the scene is stopped and the preselection is cleared.
It crashes every time when a view, a dimension or an edge is still selected on the sheet (Ctrl+W; FreeCAD 26.3 without
add-ons too): the scene takes its items down one by one and says "selection changed" for each selected one, and the view
that is just going answers (QGIViewPart::showCenterMarks -> QGIView::isExporting). So the selection ends first as well.
The same rule holds for any timer slot: never touch a Qt object or a document after it may have gone (check, and
end the timer when its window closes)."""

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
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

_DONE = []


def _sheet_views(widget):
    out = []
    try:
        for w in widget.findChildren(QtWidgets.QGraphicsView):
            if "QGVPage" in w.metaObject().className():
                out.append(w)
        if isinstance(widget, QtWidgets.QGraphicsView) and "QGVPage" in widget.metaObject().className():
            out.append(widget)
    except Exception as _fw_err:
        _fw_log("drawclose.py:39", _fw_err)
    return out


def _going(vw):
    """The sheet of this window is being deleted: more windows show a sheet of its name than there are such sheets. (A
    picked view on no sheet at all, in this file or another one, says nothing about it.)"""
    from . import tdscene
    name = vw.scene().objectName()
    live = [o for d in App.listDocuments().values() for o in d.Objects
            if o.Name == name and o.TypeId == "TechDraw::DrawPage" and not getattr(o, "Removing", False)]
    return sum(1 for v in tdscene.sheet_views() if v.scene() is not None and v.scene().objectName() == name) > len(live)


def _deselect(vw):
    """Nothing on this sheet stays selected. Not while a sheet is being deleted: a view that has just lost its sheet
    cannot draw itself without its frame (FreeCAD crashes in getScaleString), and that sheet's scene is kept for Undo."""
    from . import drawings as D
    for picked in Gui.Selection.getSelectionEx("*", 0):
        if picked.Object.isDerivedFrom("TechDraw::DrawView"):
            page = D.page_of(picked.Object)
            if (page is None or getattr(page, "Removing", False)) and _going(vw):
                return
    scene = vw.scene()
    if scene is not None:
        scene.clearSelection()


def calm_view(vw):
    """The scene's hover and selection end now, and no more mouse input reaches it; input comes back by itself if the
    window is still there afterwards (a close that was cancelled, another document's sheet of the same name)."""
    try:
        QtWidgets.QApplication.sendEvent(vw.viewport(), QtCore.QEvent(QtCore.QEvent.Leave))
        vw.setInteractive(False)
        _deselect(vw)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: sheet close: %s\n" % error)
        return
    QtCore.QTimer.singleShot(300, lambda w=vw: _wake(w))


def _wake(vw):
    try:
        import shiboken6 as shiboken
    except Exception:
        try:
            import shiboken2 as shiboken
        except Exception:
            return
    try:
        if shiboken.isValid(vw):
            vw.setInteractive(True)
    except Exception as _fw_err:
        _fw_log("drawclose.py:67", _fw_err)


def calm_document(doc):
    """Every sheet window of doc calmed (before the document closes). Returns how many."""
    if doc is None:
        return 0
    try:
        Gui.Selection.clearPreselection()
    except Exception as _fw_err:
        _fw_log("drawclose.py:77", _fw_err)
    names = {o.Name for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawPage")}
    if not names:
        return 0
    mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
    n = 0
    for sub in (mdi.subWindowList() if mdi is not None else []):
        try:
            w = sub.widget()
            if w is None or "MDIViewPage" not in w.metaObject().className() or w.objectName() not in names:
                continue
        except Exception as _fw_err:
            _fw_log("drawclose.py:90", _fw_err)
            continue
        for vw in _sheet_views(sub):
            calm_view(vw)
            n += 1
    return n


def SHOWN_GONE(D, doc):
    """A drawing PM of doc (or of a drawing of doc's model) that something else already closed, its step open."""
    try:
        held = getattr(D, "SHOWN", None)
        p = held[0] if held else None
        pdoc = getattr(p, "doc", None) if p is not None else None
        return pdoc is not None and not Gui.Control.activeDialog() and \
            (pdoc.Name == doc.Name or doc in pdoc.getDependentDocuments())
    except Exception:
        return False


def end_pm_of(doc):
    """SolidWorks ends a document's PropertyManager when the document closes: a drawing PM open on doc (or on a
    drawing of doc's model) is ended first (OK when it placed something, else Cancel), so no document closes inside
    an open Undo step.
    Returns True when one was ended."""
    if doc is None:
        return False
    ended = False
    try:
        from . import drawings as D
    except Exception as _fw_err:
        _fw_log("drawclose.py:end pm import", _fw_err)
        return False
    for held in (getattr(D, "SHOWN", None), getattr(D, "VIEW_PM", None)):
        if not held:
            continue
        panel = held[0]
        try:
            pdoc = getattr(panel, "doc", None)
            mine = pdoc is not None and (pdoc.Name == doc.Name or doc in pdoc.getDependentDocuments())
        except Exception:            # the panel's document is already gone
            mine = False
        if not mine or not Gui.Control.activeDialog():
            continue
        held[:] = []
        try:
            if getattr(panel, "made", None):
                panel.accept()
            else:
                panel.reject()
            ended = True
        except Exception as _fw_err:
            _fw_log("drawclose.py:end pm", _fw_err)
        try:
            if Gui.Control.activeDialog():
                Gui.Control.closeDialog()
        except Exception as _fw_err:
            _fw_log("drawclose.py:end pm close", _fw_err)
    if ended:
        try:
            if getattr(doc, "HasPendingTransaction", False):
                doc.abortTransaction()
        except Exception as _fw_err:
            _fw_log("drawclose.py:end pm abort", _fw_err)
    if ended or (SHOWN_GONE(D, doc)):
        try:
            D.close_command_step(True)     # FreeCAD's step for the drawing tool whose PM was ended
        except Exception as _fw_err:
            _fw_log("drawclose.py:end pm step", _fw_err)
    return ended


def _on_close(obj, event):
    """A window closing: its sheet views calmed first."""
    try:
        if event.type() != QtCore.QEvent.Close or not isinstance(obj, QtWidgets.QWidget):
            return False
        if isinstance(obj, QtWidgets.QMdiSubWindow) or "MDIView" in obj.metaObject().className():
            views = _sheet_views(obj)
            if views:
                try:
                    Gui.Selection.clearPreselection()
                except Exception as _fw_err:
                    _fw_log("drawclose.py:107", _fw_err)
            for vw in views:
                calm_view(vw)
    except Exception as _fw_err:
        _fw_log("drawclose.py:111", _fw_err)
    return False


class _Observer:
    def slotDeletedDocument(self, doc):
        try:
            calm_document(doc)
        except Exception as _fw_err:
            _fw_log("drawclose.py:120", _fw_err)


class _GuiObserver:
    """Close All and closing FreeCAD do not come through App.closeDocument, and they take the sheet's window away before
    _Observer hears of it, when the document can no longer be asked for a view provider. This comes before both."""

    def slotDeletedDocument(self, gdoc):
        try:
            calm_document(gdoc.Document)
        except Exception as _fw_err:
            _fw_log("drawclose.py:gui", _fw_err)


def install():
    if _DONE:
        return
    _DONE.extend((_Observer(), _GuiObserver()))
    App.addDocumentObserver(_DONE[0])
    Gui.addDocumentObserver(_DONE[1])
    try:
        from . import events
        events.register("drawclose.close", (QtCore.QEvent.Close,), _on_close)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: sheet close guard: %s\n" % error)
    orig = getattr(App, "closeDocument", None)
    if orig is not None and not getattr(orig, "_fw_calm", False):
        def closeDocument(name, *args, **kw):
            # A timer can run inside a native recompute. Neither a task panel
            # nor the document can be destroyed until that call unwinds.
            doc = App.listDocuments().get(name)
            if getattr(doc, "Recomputing", False):
                raise RuntimeError("Cannot close a document while it is rebuilding. Retry after the rebuild.")
            try:
                end_pm_of(doc)
            except Exception as _fw_err:
                _fw_log("drawclose.py:end pm", _fw_err)
            try:
                if App.listDocuments().get(name) is not doc:
                    return
                calm_document(doc)
            except Exception as _fw_err:
                _fw_log("drawclose.py:139", _fw_err)
            if App.listDocuments().get(name) is doc:
                return orig(name, *args, **kw)
        closeDocument._fw_calm = True
        closeDocument.__doc__ = getattr(orig, "__doc__", None)
        try:
            App.closeDocument = closeDocument
        except Exception as error:
            App.Console.PrintLog("FreeCAD: sheet close guard (closeDocument): %s\n" % error)
