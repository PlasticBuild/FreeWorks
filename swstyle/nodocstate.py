# -*- coding: utf-8 -*-
"""The window with no document open, as SolidWorks shows it.

SolidWorks 2024 with nothing open shows no CommandManager tabs or buttons, no Manager Pane, no
Model / 3D Views tabs and no units in the status bar. The quick access row keeps only what works
without a document (Home, New, Open, Options); Save, Print, Undo, Redo, Select, Rebuild and File
Properties do nothing until a document opens. FreeCAD showed all of these greyed, and greyed counts
as dead here. They are hidden while nothing is open, and come back as they were when a document opens.

The document observer queues a refresh on create/close. The existing shell poll also
handles late controls and items shown again by other tools.
"""
import FreeCAD as App
from PySide import QtCore, QtWidgets

# the quick access buttons that work with nothing open; the rest wait for a document
QAT_LIVE = ("Home", "New", "Open", "Options")
STATUS_HIDE = ("FWMouseNavigation", "SWUnits", "SWStatusTags", "SWQuickTipsButton")


class Updates(QtCore.QTimer):
    """Combine document events and update the UI outside the observer callback."""

    def __init__(self, shell, owner):
        super().__init__(owner)
        self.shell = shell
        self.setSingleShot(True)
        self.timeout.connect(self._apply)

    def changed(self):
        if self.shell is not None and not self.isActive():
            self.start(0)

    def _apply(self):
        shell = self.shell
        if not getattr(shell, "enabled", False) or not _alive(shell.window):
            return
        try:
            doc = App.ActiveDocument
            if App.isRestoring() or (doc is not None and (doc.Restoring or doc.Recomputing)):
                return  # shell.refresh will catch up after the file is ready
            state = getattr(shell, "_no_document_state", None)
            if doc is None or not state or state["empty"] or state["top"] is not getattr(shell, "topbar", None):
                if any(d.Restoring or d.Recomputing for d in App.listDocuments().values()):
                    return
                sync(shell)
            # The previous part can have a different unit system. Do not
            # wait another status tick to label the newly active document.
            units = getattr(shell, "status_units", None)
            if doc is not None and _alive(units):
                units.refresh()
        except Exception as error:
            App.Console.PrintLog("FreeCAD document controls: %s\n" % error)

    def remove(self):
        self.stop()
        self.shell = None


def _alive(w):
    try:
        import shiboken6
        return w is not None and shiboken6.isValid(w)
    except Exception:
        return w is not None


def empty():
    """True while no document is open."""
    try:
        return not App.listDocuments()
    except Exception:
        return False


def _targets(shell):
    out = []
    top = getattr(shell, "topbar", None)
    if top is not None and _alive(top):
        out += [top.tabs, top.stack, top.chevron, top.collapse_button]
    out.append(getattr(shell, "left_dock", None))
    out.append(getattr(shell, "bottom_tb", None))
    bar = shell.window.statusBar() if shell.window is not None else None
    if bar is not None:
        # removeWidget keeps the old QObject parent until deleteLater.
        # Only the controls still in the bar should be hidden or restored.
        layout = bar.layout()
        layouts = [layout] + layout.findChildren(QtWidgets.QLayout) if layout is not None else []
        try:        # statusslots: the right-end items sit in their own container's row
            from . import statusslots
            if statusslots.layout() is not None:
                layouts.append(statusslots.layout())
        except Exception:
            pass
        for name in STATUS_HIDE:
            for w in bar.findChildren(QtWidgets.QWidget, name):
                if any(row.indexOf(w) >= 0 for row in layouts):
                    out.append(w)
    return [w for w in out if w is not None and _alive(w)]


def _qat_flag(shell, on):
    top = getattr(shell, "topbar", None)
    qat = getattr(top, "qat", None) if top is not None else None
    if qat is None or not _alive(qat):
        return
    changed = False
    for b in qat.left:
        hide = on and b.binding.cmd.key not in QAT_LIVE
        if bool(getattr(b, "fw_no_document", False)) != hide:
            b.fw_no_document = hide
            changed = True
    if changed:
        qat.relayout()


def sync(shell):
    now = empty()
    top = getattr(shell, "topbar", None)
    state = getattr(shell, "_no_document_state", None)
    if state is None:
        state = shell._no_document_state = {"empty": None, "saved": [], "top": None}
    same = now == state["empty"] and top is state["top"]
    if now:
        # Tags and Quick Tips can be added after the first empty-window
        # pass. Remember each widget's own visibility before hiding it.
        saved = []
        for w in _targets(shell):
            hidden = next((was for old, was in state["saved"] if old is w), w.isHidden())
            saved.append((w, hidden))
            if not w.isHidden():
                w.hide()
        state["saved"] = saved
    if same:
        return
    state["empty"], state["top"] = now, top
    if not now:
        current = _targets(shell)
        for w, hidden in state["saved"]:
            if any(w is item for item in current):
                w.setHidden(hidden)
        state["saved"] = []
    if top is not None and _alive(top):
        top.setProperty("swNoDocument", now)
        try:
            top._apply_height()
            if not now:
                top._layout_pages()
        except Exception as error:
            App.Console.PrintLog("FreeCAD nodocstate: %s\n" % error)
    _qat_flag(shell, now)
    try:
        from . import tabstrip
        tabstrip.place()
    except Exception as error:
        App.Console.PrintLog("FreeCAD nodocstate: %s\n" % error)
