# SPDX-License-Identifier: LGPL-2.1-or-later
"""deadpanels-1218 (post-release): free the task panel FreeCAD 26.3 leaves behind for every closed document.

FreeCAD 26.3's Tasks pane (Gui::TaskView::TaskView) is a QStackedWidget with one TaskPanel per document. When a
document is deleted, TaskView::slotDeletedDocument takes the panel out of the stack (removeWidget) and erases its
TaskInfo, but never deletes the panel (src/Gui/TaskView/TaskView.cpp, 26.3 tag). FreeCAD keeps no pointer to it
after that; it stays a hidden child of the view for the rest of the session (soak: +5 panels and ~50 widgets per
cycle, with everything inside them).

What this does, a moment after a document closes (App observer -> timer):
- looks only at the TaskView's direct children that are Gui::TaskView::TaskPanel and no longer in the stack
  (view.indexOf(panel) < 0): exactly the panels FreeCAD has let go of;
- first moves any FreeWorks PropertyManager header out of such a panel (the one header can still sit in a closed
  document's page and be the one a live page uses: the parked deadpanels prototype's probe4 failure). It goes to the
  page on show (propertymanager._place_header), or is parked hidden on the view;
- then deleteLater()s the panel.
Not on 1.1.4 (its TaskView is not a stack). Not while the main window is closing. Switch: Mod/FreeWorks
ReleaseDeadPanels (default on).
"""

import FreeCAD as App
from PySide import QtCore, QtWidgets

STATE = {"installed": False, "freed": 0, "rescued": 0, "last": None}
_KEEP = []
_PENDING = [False]


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeWorks %s: %r\n" % (site, err))
    except Exception:
        pass


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ReleaseDeadPanels", True)
    except Exception:
        return True


def _class(obj):
    try:
        return obj.metaObject().className()
    except Exception:
        return ""


def _views():
    try:
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
    except Exception:
        return []
    if mw is None:
        return []
    return [v for v in mw.findChildren(QtWidgets.QStackedWidget) if _class(v) == "Gui::TaskView::TaskView"]


def _closing():
    try:
        from . import teardown
        return bool(teardown.closing())
    except Exception:
        return False


def _rescue_headers(view, panel):
    try:
        from . import propertymanager as pm
        Header = pm.Header
    except Exception:
        return 0
    n = 0
    for header in panel.findChildren(Header):
        try:
            placed = False
            page = view.currentWidget()
            if page is not None and page is not panel and view.indexOf(page) >= 0:
                placed = bool(pm._place_header(view, header)) and header.parentWidget() is not None \
                    and header.parentWidget() is not panel and not panel.isAncestorOf(header)
            if not placed:
                header.hide()
                header.setParent(view)          # parked on the view: _header() finds it there first
                header.hide()
            n += 1
        except RuntimeError:
            continue
        except Exception as error:
            _fw_log("deadpanels:rescue", error)
    return n


def sweep():
    """Frees the panels FreeCAD has dropped from every Tasks stack. Returns the number freed."""
    _PENDING[0] = False
    if not enabled() or _closing():
        return 0
    freed = 0
    for view in _views():
        try:
            dead = [c for c in view.children()
                    if isinstance(c, QtWidgets.QWidget) and _class(c) == "Gui::TaskView::TaskPanel"
                    and view.indexOf(c) < 0]
        except RuntimeError:
            continue
        for panel in dead:
            try:
                if view.indexOf(panel) >= 0:
                    continue
                STATE["rescued"] += _rescue_headers(view, panel)
                panel.hide()
                panel.deleteLater()
                freed += 1
            except RuntimeError:
                continue
            except Exception as error:
                _fw_log("deadpanels:sweep", error)
    STATE["freed"] += freed
    STATE["last"] = freed
    return freed


def _later(ms=400):
    # FreeCADCmd also loads this observer, without a GUI or Qt event loop.
    if _PENDING[0] or not App.GuiUp or QtCore.QCoreApplication.instance() is None:
        return
    if QtCore.QCoreApplication.closingDown():
        return
    _PENDING[0] = True
    try:
        QtCore.QTimer.singleShot(ms, sweep)
    except Exception:
        _PENDING[0] = False
        raise


class _Observer:
    def slotDeletedDocument(self, doc):
        try:
            if enabled():
                _later()
        except Exception as error:
            _fw_log("deadpanels:observer", error)


def install():
    if STATE["installed"]:
        return STATE
    if not enabled():
        STATE["reason"] = "switch off"
        return STATE
    obs = _Observer()
    _KEEP.append(obs)
    App.addDocumentObserver(obs)
    STATE["installed"] = True
    return STATE
