# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings open on their sheet, on the one that was in front when the drawing was saved, as in SolidWorks.

FreeCAD opens a window for every sheet that is shown (Visibility) and leaves the last of them in front. Closing a sheet's
window hides the sheet, so a drawing that was saved after that opened with an empty 3D view and a grey sheet in the tree.
A drawing with several sheets opened on its first one.

On Save the name of the sheet in front is noted in the document's Meta (only with several sheets). When a drawing has
opened, that sheet comes to the front, or its first sheet when none is shown. Neither marks the drawing as changed.

When Undo or Redo takes away the sheet in front (Add Sheet, Paste Sheet, Delete Sheet), the drawing's sheet used before it
comes to the front. FreeCAD takes the window used before, often the part's: the next Ctrl+Z then undid a step in the part.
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
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

KEY = "FreeWorksSheet"          # in the document's Meta: the Name of the sheet in front when it was saved
WORKBENCH = "TechDrawWorkbench"
HELPERS = ("Part::Feature", "Part::FeaturePython")      # what the add-on's own shapes in a drawing are, all of them hidden
BREAK = "Break"                 # the Name of the hidden sketch with the lines of a Break View starts so


def _helper(o):
    return not o.Visibility and (o.TypeId in HELPERS or o.TypeId == "Sketcher::SketchObject" and o.Name.startswith(BREAK))


def only_drawing(doc):
    """doc is a drawing and nothing else: no part or assembly of its own beside the sheets. The hidden shapes the add-on
    keeps for its views (a cut model, a configuration, a profile, break lines) don't count."""
    sheets = False
    for o in doc.Objects:
        if o.isDerivedFrom("TechDraw::DrawPage"):
            sheets = True
        elif o.TypeId == "Assembly::AssemblyObject" or o.isDerivedFrom("Part::Feature") and not _helper(o):
            return False
    return sheets


def _area():
    return Gui.getMainWindow().findChild(QtWidgets.QMdiArea)


def in_front(doc):
    """doc's sheet that is in front, or was before other windows came, else None."""
    from . import windowmenu
    for sub in reversed(_area().subWindowList(QtWidgets.QMdiArea.ActivationHistoryOrder)):
        page = windowmenu._sheet_page(sub)
        if page is not None and page.Document is doc:
            return page
    return None


def _note(doc):
    """The sheet in front goes into doc's Meta."""
    from . import drawsheet
    names = [p.Name for p in drawsheet.pages(doc)]
    meta = dict(doc.Meta or {})
    was = meta.get(KEY)
    front = in_front(doc) if len(names) > 1 else None
    name = front.Name if front is not None else was if len(names) > 1 and was in names else None
    if name == was:
        return
    if name is None:
        del meta[KEY]
    else:
        meta[KEY] = name
    doc.Meta = meta


def show(doc):
    """The drawing doc comes up on its sheet; what is in front stays there when that is another document."""
    from . import drawsheet
    from .cleanfiles import _keep_modified, _modified
    sheets = drawsheet.pages(doc)
    page = next((p for p in sheets if p.Name == (doc.Meta or {}).get(KEY)), None)
    if page is None:
        if any(p.ViewObject.Visibility for p in sheets):
            return                                      # one sheet, or saved before 0.5.5: as FreeCAD opens it
        page = sheets[0]
    if page.ViewObject.Visibility and in_front(doc) is page:
        return
    was = _modified(doc)
    area = _area()
    before = area.activeSubWindow() if App.ActiveDocument is not doc else None
    drawsheet.show_page(page)
    if before is not None:
        area.setActiveSubWindow(before)
    _keep_modified(doc, was)


def stay(doc):
    """doc's sheet window has closed but the drawing stays open: its sheet comes back, not an empty 3D view."""
    if only_drawing(doc) and not Gui.getDocument(doc.Name).mdiViewsOfType("TechDrawGui::MDIViewPage"):
        show(doc)


def _opened(doc):
    gui = Gui.getDocument(doc.Name)
    if gui is not None and only_drawing(doc) and any(
            gui.mdiViewsOfType(kind) for kind in ("Gui::View3DInventor", "TechDrawGui::MDIViewPage")):
        show(doc)                                       # not one that was opened without a window
        if App.ActiveDocument is doc and in_front(doc) is not None and Gui.activeWorkbench().name() != WORKBENCH:
            Gui.activateWorkbench(WORKBENCH)            # FreeCAD started with the file ends in the part's workbench


def _sheet_gone(name):
    """The sheet in front of the drawing called name was taken away by Undo or Redo."""
    from . import drawsheet
    doc = App.listDocuments().get(name)
    if doc is None:
        return
    page = in_front(doc) or next(iter(drawsheet.pages(doc)), None)
    if page is not None and (App.ActiveDocument is not doc or _front() is not page):
        drawsheet.show_page(page)


def _front():
    from . import windowmenu
    sub = _area().activeSubWindow()
    return windowmenu._sheet_page(sub) if sub is not None else None


class _Quiet(QtCore.QObject):
    """The window of a sheet that is gone stays a moment longer, with its views' pictures but not the views: the mouse leaving
    a picture there would ask its view for the caption, and FreeCAD ends."""
    MOUSE = (QtCore.QEvent.Enter, QtCore.QEvent.Leave, QtCore.QEvent.HoverEnter, QtCore.QEvent.HoverMove, QtCore.QEvent.HoverLeave,
             QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease,
             QtCore.QEvent.MouseButtonDblClick, QtCore.QEvent.ContextMenu, QtCore.QEvent.ToolTip)

    def eventFilter(self, _viewport, event):
        return event.type() in self.MOUSE


def _quiet(page):
    from PySide import QtWidgets
    from . import windowmenu
    for sub in _area().subWindowList():
        if windowmenu._sheet_page(sub) is page:
            for view in sub.findChildren(QtWidgets.QGraphicsView):
                view.setInteractive(False)          # (scrolling tells the last place of the mouse once more)
                view.viewport().installEventFilter(_Quiet(view.viewport()))


class _Observer:
    def slotDeletedObject(self, obj):
        try:
            if App.GuiUp and obj.isDerivedFrom("TechDraw::DrawPage"):
                _quiet(obj)
        except Exception as _fw_err:
            _fw_log("sheetopen.py:quiet", _fw_err)
        try:
            if App.GuiUp and obj.isDerivedFrom("TechDraw::DrawPage") and obj.Document.Transacting and _front() is obj:
                QtCore.QTimer.singleShot(0, lambda name=obj.Document.Name: _sheet_gone(name))
        except Exception as _fw_err:
            _fw_log("sheetopen.py:sheet gone", _fw_err)

    def slotStartSaveDocument(self, doc, _path):
        try:
            if App.GuiUp:
                _note(doc)
        except Exception as _fw_err:
            _fw_log("sheetopen.py:save", _fw_err)


_INSTALLED = []


def install():
    if _INSTALLED:
        return
    from . import restorehook
    _INSTALLED.append(_Observer())
    App.addDocumentObserver(_INSTALLED[0])
    restorehook.on_restored(_opened)
