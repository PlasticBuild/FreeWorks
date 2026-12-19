# SPDX-License-Identifier: LGPL-2.1-or-later
"""sheetnewwin r1: Window > New Window on a drawing sheet, as SOLIDWORKS 2024 (read sheetwindow, 12-18).

SOLIDWORKS opens a second window of the drawing: the same title ("Draw1 - Sheet1 *", no ":1"/":2"), the same
heads-up view toolbar, its own zoom (mouse wheel zooms only that window), Ctrl+F4 closes only that window with no
save prompt, the Window list and Browse Open Documents show it as a window of its own.

FreeCAD shows a sheet in one TechDraw window (MDIViewPage). The second window here is a plain QGraphicsView on that
window's scene, in a QMainWindow of ours added to the MDI area: picking, dragging views and the sheet's own menus
work on the scene's items as in the first window; wheel zoom at the pointer, middle-button pan. The sheet tabs and
the heads-up toolbar come from drawsheet / chrome as for a sheet window. A tab picked in the second window shows that
sheet in it.

Closing: Ctrl+F4 (or the window's close button) closes only the second window. The drawing closes as the stack
closes it (the first sheet window: closeprompt; Close / Ctrl+W: the document); its second windows close with it.
Nothing here asks a sheet window for its page (getPage() on a removed sheet's window crashes, dpage r1): the page
is kept by document and page name.

Switch: User parameter:BaseApp/Preferences/Mod/FreeWorks/SheetNewWindowSW (bool, default True). Off = the earlier
"A drawing sheet opens in one window here" row.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

PARAM = "SheetNewWindowSW"
KEY = "fwSecondSheet"           # on our QMainWindow: "<document name>/<page name>"
NAME = "FwSheetWindow"
_OPEN = []                      # (sub, window): Python keeps them while Qt shows them
_CLOSING = []                   # closed ones, held until Qt has destroyed them (never let Python free them first)


def on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return True


BROWSE = "BrowseByWindowSW"


def browse_by_window():
    """Browse Open Documents (Ctrl+Tab): one picture per document window, as SOLIDWORKS (read sheetwindow 7)."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(BROWSE, True)
    except Exception:
        return True


def _alive(o):
    try:
        o.objectName()
        return True
    except (RuntimeError, AttributeError):
        return False


def _area():
    mw = Gui.getMainWindow()
    return mw.findChild(QtWidgets.QMdiArea) if mw is not None else None


def is_second(sub_or_widget):
    try:
        w = sub_or_widget.widget() if isinstance(sub_or_widget, QtWidgets.QMdiSubWindow) else sub_or_widget
        return w is not None and bool(w.property(KEY))
    except (RuntimeError, AttributeError):
        return False


def page_of(sub_or_widget):
    """The page a second window shows, else None (also for a FreeCAD sheet window)."""
    try:
        w = sub_or_widget.widget() if isinstance(sub_or_widget, QtWidgets.QMdiSubWindow) else sub_or_widget
        key = str(w.property(KEY) or "") if w is not None else ""
    except (RuntimeError, AttributeError):
        return None
    if not key:
        return None
    dname, _s, pname = key.partition("/")
    try:
        doc = App.getDocument(dname) if dname in App.listDocuments() else None
        page = doc.getObject(pname) if doc is not None else None
        return page if page is not None and page.TypeId == "TechDraw::DrawPage" else None
    except Exception:
        return None


def second_windows(doc=None):
    out = []
    for sub, win in list(_OPEN):
        if not (_alive(sub) and _alive(win)):
            continue
        if doc is None or str(win.property(KEY) or "").partition("/")[0] == doc.Name:
            out.append(sub)
    return out


def _sheet_view(widget):
    try:
        for v in widget.findChildren(QtWidgets.QGraphicsView):
            if v.metaObject().className() == "TechDrawGui::QGVPage" or v.objectName() == NAME + "View":
                return v
    except RuntimeError:
        return None
    return None


class SheetView(QtWidgets.QGraphicsView):
    """The second window's view of the sheet: wheel zoom at the pointer, middle-button pan."""

    def __init__(self, scene, like, parent=None):
        super().__init__(scene, parent)
        self.setObjectName(NAME + "View")
        self._pan = None
        try:
            self.setRenderHints(like.renderHints())
            self.setBackgroundBrush(like.backgroundBrush())
            self.setTransform(like.transform())
            self.setHorizontalScrollBarPolicy(like.horizontalScrollBarPolicy())
            self.setVerticalScrollBarPolicy(like.verticalScrollBarPolicy())
            self.setViewportUpdateMode(like.viewportUpdateMode())
            centre = like.mapToScene(like.viewport().rect().center())
        except Exception as _fw_err:
            _fw_log("sheetnewwin.py:like", _fw_err)
            centre = None
        self.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QtWidgets.QGraphicsView.AnchorViewCenter)
        self.setMouseTracking(True)
        if centre is not None:
            QtCore.QTimer.singleShot(0, lambda c=centre: _alive(self) and self.centerOn(c))

    def wheelEvent(self, event):
        steps = event.angleDelta().y() / 120.0
        if not steps:
            return
        f = 1.2 ** steps
        scale = self.transform().m11() * f
        if 0.01 < scale < 200.0:
            self.scale(f, f)
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MiddleButton:
            self._pan = event.position().toPoint() if hasattr(event, "position") else event.pos()
            self.viewport().setCursor(QtCore.Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pan is not None:
            at = event.position().toPoint() if hasattr(event, "position") else event.pos()
            d = at - self._pan
            self._pan = at
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - d.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - d.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.MiddleButton and self._pan is not None:
            self._pan = None
            self.viewport().unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class SheetWindow(QtWidgets.QMainWindow):
    """Our second window of a sheet (a QMainWindow, so the sheet tabs toolbar sits under it as under FreeCAD's)."""

    def __init__(self, page, scene, like):
        super().__init__()
        self.setObjectName(NAME)
        self.setProperty(KEY, "%s/%s" % (page.Document.Name, page.Name))
        self.view = SheetView(scene, like, self)
        self.setCentralWidget(self.view)
        self.setWindowTitle(page.Label)
        close = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+F4"), self)
        close.setContext(QtCore.Qt.WidgetWithChildrenShortcut)
        close.activated.connect(self.close_window)
        self.tick = QtCore.QTimer(self)
        self.tick.setInterval(500)
        self.tick.timeout.connect(self.check)
        self.tick.start()

    def sub(self):
        for s, w in _OPEN:
            if w is self:
                return s
        return None

    def close_window(self):
        s = self.sub()
        if s is not None and _alive(s):
            s.close()

    def show_page(self, page, scene):
        """Show another sheet of the drawing in this window (a sheet tab picked here)."""
        self.setProperty(KEY, "%s/%s" % (page.Document.Name, page.Name))
        self.view.setScene(scene)
        self.setWindowTitle(page.Label)
        _retab(self, page)
        self.check()

    def check(self):
        """Close when the drawing, the sheet or its scene has gone; keep the title as the sheet window's."""
        try:
            page = page_of(self)
            scene = self.view.scene()
            if page is None or scene is None or Gui.getDocument(page.Document.Name) is None:
                self.close_window()
                return
            s = self.sub()
            want = page.Label + "[*]"
            if s is not None and _alive(s):
                if s.windowTitle() != want:
                    s.setWindowTitle(want)
                modified = bool(Gui.getDocument(page.Document.Name).Modified)
                if s.isWindowModified() != modified:
                    s.setWindowModified(modified)
        except Exception as _fw_err:
            _fw_log("sheetnewwin.py:check", _fw_err)


def _retab(win, page):
    """The sheet tabs made for win follow the sheet it now shows."""
    try:
        from . import drawsheet
        for bar in Gui.getMainWindow().findChildren(QtWidgets.QWidget, drawsheet.TAB_BAR):
            owner = getattr(bar, "win", None)
            mine = (owner is not None and _alive(owner) and owner is win) or win.isAncestorOf(bar)
            if mine:
                bar.page_name = page.Name
                bar.refresh()
    except Exception as _fw_err:
        _fw_log("sheetnewwin.py:retab", _fw_err)


def _closed(sub, win):
    """Our sub-window closed: out of the area, its view off the scene, deleted by Qt; Python holds the wrappers
    until Qt reports them destroyed."""
    try:
        _OPEN[:] = [(s, w) for s, w in _OPEN if s is not sub]
        _CLOSING.append((sub, win))
        win.tick.stop()
        win.view.setScene(None)
        area = _area()
        if area is not None:
            area.removeSubWindow(sub)
        sub.destroyed.connect(lambda *_a, s=sub: _CLOSING.__setitem__(slice(None), [x for x in _CLOSING if x[0] is not s]))
        sub.deleteLater()
    except Exception as _fw_err:
        _fw_log("sheetnewwin.py:closed", _fw_err)


class _Sub(QtWidgets.QMdiSubWindow):
    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted():
            win = self.widget()
            QtCore.QTimer.singleShot(0, lambda s=self, w=win: _alive(s) and _closed(s, w))


def new_window(sub=None):
    """Window > New Window with a drawing sheet in front: a second window of that sheet. Returns its sub-window."""
    area = _area()
    if area is None:
        return None
    sub = sub or area.activeSubWindow()
    if sub is None:
        return None
    from . import windowmenu, tdscene
    if tdscene.dead_sheet_open():
        return None
    page = windowmenu._sheet_page(sub)
    like = _sheet_view(sub.widget()) if sub.widget() is not None else None
    scene = like.scene() if like is not None else None
    if page is None or scene is None:
        return None
    win = SheetWindow(page, scene, like)
    new = _Sub()
    new.setWidget(win)
    new.setAttribute(QtCore.Qt.WA_DeleteOnClose, False)
    try:
        new.setWindowIcon(sub.windowIcon())
    except Exception as _fw_err:
        _fw_log("sheetnewwin.py:icon", _fw_err)
    area.addSubWindow(new)
    _OPEN.append((new, win))
    win.check()
    if sub.isMaximized():
        new.showMaximized()
    else:
        new.resize(sub.size())
        new.show()
    area.setActiveSubWindow(new)
    QtCore.QTimer.singleShot(0, _after_open)
    return new


def _after_open():
    try:
        from . import drawsheet
        drawsheet.sheet_tabs_refresh()
    except Exception as _fw_err:
        _fw_log("sheetnewwin.py:tabs", _fw_err)


def activated(sub):
    """Our window in front: its drawing is the active document (FreeCAD only follows its own views)."""
    try:
        page = page_of(sub) if sub is not None else None
        if page is not None and getattr(App.ActiveDocument, "Name", None) != page.Document.Name:
            Gui.setActiveDocument(page.Document.Name)
            area = _area()      # FreeCAD brings that document's own window up: ours stays in front
            if area is not None and area.activeSubWindow() is not sub and _alive(sub):
                area.setActiveSubWindow(sub)
    except Exception as _fw_err:
        _fw_log("sheetnewwin.py:activated", _fw_err)


def show_in_second(page):
    """drawsheet.show_page: a sheet tab picked in a second window shows that sheet in it. True when handled."""
    if not on():
        return False
    area = _area()
    sub = area.activeSubWindow() if area is not None else None
    if sub is None or not is_second(sub):
        return False
    here = page_of(sub)
    if here is None or here.Document.Name != page.Document.Name:
        return False
    if here.Name == page.Name:
        return True
    from . import tdscene
    scene = tdscene.scene_for_page(page)
    if scene is None:
        try:
            page.ViewObject.doubleClicked()      # opens the sheet's own window first, as the first window does
        except Exception as _fw_err:
            _fw_log("sheetnewwin.py:open", _fw_err)
        import time
        until = time.monotonic() + 1.5          # FreeCAD 26.3 shows the new sheet window a few events later
        while scene is None and time.monotonic() < until:
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ExcludeUserInputEvents, 50)
            scene = tdscene.scene_for_page(page)
        if _alive(sub):
            area.setActiveSubWindow(sub)
    if scene is None:
        return False
    sub.widget().show_page(page, scene)
    return True


_WATCH = [False]


def install(area=None):
    area = area or _area()
    if area is None or _WATCH[0]:
        return
    _WATCH[0] = True
    area.subWindowActivated.connect(lambda s: is_second(s) and activated(s))
