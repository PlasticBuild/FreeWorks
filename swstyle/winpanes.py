# SPDX-License-Identifier: LGPL-2.1-or-later
"""sidebyside-050: a manager pane in each document window while windows are tiled, as in SolidWorks.

SolidWorks, Window > Tile Vertically / Horizontally: every document window carries its own
FeatureManager / PropertyManager pane at its left edge. Each window keeps what its pane showed when
the user left it (a part's tree, or the PropertyManager of the command still open in it), the heads-up
view toolbar and the confirmation corner show only in the active window, and the CommandManager,
title bar and status bar follow the active window.

FreeCAD has one pane (FreeWorks' Manager Pane dock) and one open task dialog at a time, so:
  * the live pane (shell.left_dock) moves into the active document window (each Gui::MDIView is a
    QMainWindow, so the dock goes into that window's own left dock area);
  * every other tiled window shows a still picture of its pane as it was when the user left it, at the
    same width, so the graphics area does not jump when the live pane comes back;
  * the Model | Motion Study tab row goes along to the active window's foot; the other windows show
    a picture of theirs;
  * a dialog (PropertyManager) belongs to the window it was opened in: the pane in another window shows
    that window's FeatureManager tree, and the PropertyManager comes back when its window is active.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/PerWindowManagerPane (bool).
Untiled (maximized, tabbed, one window) or off: the pane goes back to the main window's left edge.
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
from PySide import QtCore, QtGui, QtWidgets

Qt = QtCore.Qt

PARAM = "PerWindowManagerPane"
STILL = "FW_WindowPaneStill"        # objectName of a window's still picture dock
EXTRA = "swViewportExtra"           # windowmenu.EXTRA: Two/Four View windows of one document
MAX_SHARE = 0.45                    # a pane never takes more than this share of its window's width

_state = {"host": None, "owner": None, "dialog": False, "pending": False, "busy": False}


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def set_enabled(on):
    App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").SetBool(PARAM, bool(on))
    QtCore.QTimer.singleShot(0, sync)


def _alive(w):
    try:
        from .widgets import alive
        return alive(w)
    except Exception:
        try:
            w.objectName()
            return True
        except Exception:
            return False


def _shell():
    try:
        from . import shell as sh
        return sh.shell()
    except Exception:
        return None


def _area():
    try:
        return Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
    except Exception:
        return None


def _as_main_window(w):
    """The document window's Gui::MDIView as a QMainWindow (PySide may wrap it as a plain QWidget)."""
    if w is None:
        return None
    if isinstance(w, QtWidgets.QMainWindow):
        return w
    try:
        if not w.inherits("QMainWindow"):
            return None
    except Exception:
        return None
    for name in ("shiboken6", "shiboken2", "shiboken"):
        try:
            sb = __import__(name)
            return sb.wrapInstance(int(sb.getCppPointer(w)[0]), QtWidgets.QMainWindow)
        except Exception:
            continue
    return None


def _host_of(sub):
    try:
        return _as_main_window(sub.widget())
    except Exception:
        return None


def _doc_windows(area):
    """Visible, not minimized document windows that may carry a pane (Two/Four View extras excluded)."""
    out = []
    try:
        for sub in area.subWindowList():
            if not isinstance(sub, QtWidgets.QMdiSubWindow) or not sub.isVisible() or sub.isMinimized():
                continue
            if sub.property(EXTRA):
                continue
            if _host_of(sub) is None:
                continue
            if _document_of(sub) is None:   # a start page or a browser has no pane
                continue
            out.append(sub)
    except Exception as _fw_err:
        _fw_log("winpanes.py:windows", _fw_err)
    return out


def active_mode(area=None):
    """True while each tiled window carries its own pane."""
    if not enabled():
        return False
    area = area or _area()
    if area is None:
        return False
    try:
        from . import activewin
        if not activewin.tiled(area):
            return False
    except Exception:
        return False
    return len(_doc_windows(area)) > 1


def _document_of(sub):
    try:
        from . import windowmenu
        return windowmenu.document_of(sub)
    except Exception:
        return None


def _name(doc):
    try:
        return doc.Name if doc is not None else None
    except Exception:
        return None


def _doc_in_edit():
    """The App document whose object is in edit, or None."""
    try:
        for name in App.listDocuments():
            gdoc = Gui.getDocument(name)
            if gdoc is not None and gdoc.getInEdit() is not None:
                return gdoc.Document
    except Exception as _fw_err:
        _fw_log("winpanes.py:inedit", _fw_err)
    return None


def _note_dialog(area):
    """The window a dialog belongs to: the window of the document in edit, else the window that was
    active when the dialog opened."""
    try:
        open_now = bool(Gui.Control.activeDialog())
    except Exception:
        open_now = False
    if not open_now:
        _state["dialog"] = False
        _state["owner"] = None
        return
    if not _state["dialog"]:
        _state["dialog"] = True
        _state["owner"] = area.activeSubWindow() if area is not None else None
    doc = _doc_in_edit()
    owner = _state["owner"]
    if doc is not None and (owner is None or not _alive(owner) or _name(_document_of(owner)) != doc.Name):
        for sub in _doc_windows(area) if area is not None else []:
            if _name(_document_of(sub)) == doc.Name:
                _state["owner"] = sub
                break


def dialog_elsewhere():
    """shell.tasks_wanted() asks this: True while a PropertyManager is open in a tiled window other than
    the active one, so the active window's pane shows its own FeatureManager tree."""
    try:
        area = _area()
        if not active_mode(area):
            return False
        _note_dialog(area)
        owner = _state["owner"]
        if owner is None or not _alive(owner):
            return False
        active = area.activeSubWindow()
        if active is None or _same(active, owner):
            return False
        # r5: while the live pane is still in the dialog's window (the move waits for the mouse button),
        # it keeps the PropertyManager, so the picture taken when it moves shows the PropertyManager
        host = _state["host"]
        if host is not None and _alive(host) and _same(_host_of(owner), host):
            return False
        return True
    except Exception as _fw_err:
        _fw_log("winpanes.py:elsewhere", _fw_err)
        return False


# ---------------------------------------------------------------------------- the still picture

class _Still(QtWidgets.QLabel):
    """A window's pane as it was when the user left the window. A click makes that window active
    (the label takes the focus, and QMdiArea activates the window that holds the focus)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setAutoFillBackground(True)
        self.setMinimumSize(1, 1)
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Ignored)

    def mousePressEvent(self, event):
        try:
            sub = self.window_sub()
            area = _area()
            if sub is not None and area is not None:
                area.setActiveSubWindow(sub)
        except Exception as _fw_err:
            _fw_log("winpanes.py:still-click", _fw_err)
        super().mousePressEvent(event)

    def window_sub(self):
        w = self.parentWidget()
        while w is not None and not isinstance(w, QtWidgets.QMdiSubWindow):
            w = w.parentWidget()
        return w


def _still_dock(host, make=True):
    for d in host.findChildren(QtWidgets.QDockWidget, STILL):
        return d
    if not make:
        return None
    dock = QtWidgets.QDockWidget(host)
    dock.setObjectName(STILL)
    dock.setTitleBarWidget(QtWidgets.QWidget(dock))
    dock.setFeatures(QtWidgets.QDockWidget.NoDockWidgetFeatures)
    try:
        dock.toggleViewAction().setVisible(False)
    except Exception:
        pass
    dock.setWidget(_Still(dock))
    host.addDockWidget(Qt.LeftDockWidgetArea, dock)
    dock.hide()
    return dock


def _same(a, b):
    """Two wrappers of one Qt object (PySide can hand back a new wrapper of another class)."""
    if a is b:
        return True
    if a is None or b is None:
        return False
    for name in ("shiboken6", "shiboken2", "shiboken"):
        try:
            sb = __import__(name)
        except ImportError:
            continue
        try:
            return sb.getCppPointer(a)[0] == sb.getCppPointer(b)[0]
        except Exception:
            return False
    return False


def _width_for(host, want):
    try:
        cap = int(host.width() * MAX_SHARE)
        return max(80, min(want, cap)) if cap > 80 else want
    except Exception:
        return want


def _show_still(host, pixmap, width, doc=None):
    dock = _still_dock(host)
    label = dock.widget()
    if doc is not None:
        label.setProperty("fw_doc", doc)
    try:
        label.setPalette(Gui.getMainWindow().palette())
    except Exception:
        pass
    label.setPixmap(pixmap)
    dock.show()
    try:
        host.resizeDocks([dock], [width], Qt.Horizontal)
    except Exception as _fw_err:
        _fw_log("winpanes.py:still-width", _fw_err)


def _document_of_host(area, host):
    for sub in _doc_windows(area):
        if _same(_host_of(sub), host):
            return _document_of(sub)
    return None


def _tree_shows(dock, doc):
    """True when the pane's FeatureManager tree has been built for doc."""
    try:
        for view in dock.findChildren(QtWidgets.QTreeView):
            fm = getattr(view, "fm", None)
            if fm is not None and view.isVisible():
                shown = getattr(fm, "doc", None)
                return shown is not None and shown.Name == doc.Name
    except Exception:
        pass
    return False


def _pane_picture_of(area, sub, dock):
    """A picture of the pane as it shows the document of window sub (its tree)."""
    try:
        area.setActiveSubWindow(sub)
        # the tree follows the active document on its own timer: wait (one second at most) until it shows it
        doc = _document_of(sub)
        end = QtCore.QDeadlineTimer(1000)
        while True:
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 30)
            if _tree_shows(dock, doc) or end.hasExpired():
                break
    except Exception as _fw_err:
        _fw_log("winpanes.py:picture-of", _fw_err)
    return dock.grab()


def _hide_still(host):
    dock = _still_dock(host, make=False)
    if dock is not None:
        dock.hide()


def _drop_stills(area):
    try:
        for sub in area.subWindowList():
            host = _host_of(sub) if isinstance(sub, QtWidgets.QMdiSubWindow) else None
            dock = _still_dock(host, make=False) if host is not None else None
            if dock is not None:
                host.removeDockWidget(dock)
                dock.deleteLater()
            if host is not None:
                _hide_flyout_still(host, drop=True)
    except Exception as _fw_err:
        _fw_log("winpanes.py:drop", _fw_err)


# r5: SolidWorks keeps the flyout FeatureManager header ("Part1 (Default) <<Default...") at the top left of
# the graphics area of a window whose PropertyManager is open, also while another window is active. FreeWorks'
# flyout (flyouttree.FlyoutTree) follows the active view, so the window being left gets a picture of its header.
FLYOUT_STILL = "FW_WindowFlyoutStill"


def _flyout():
    try:
        w = Gui.getMainWindow().findChild(QtWidgets.QWidget, "SWFlyoutTree")
        return w if w is not None and _alive(w) else None
    except Exception:
        return None


def _flyout_header_pixmap():
    """The flyout's header row (arrow + part name) as shown now, or None when the flyout is not up."""
    fly = _flyout()
    if fly is None or not fly.isVisible():
        return None
    try:
        h = max(fly.header.height(), fly.arrow.height())
        w = fly.arrow.width() + fly.header.width() + 2
        return fly.grab(QtCore.QRect(0, 0, min(w, fly.width()), min(h, fly.height())))
    except Exception as _fw_err:
        _fw_log("winpanes.py:flyout-grab", _fw_err)
        return None


def _show_flyout_still(host, pixmap):
    area = host.centralWidget()
    if area is None or pixmap is None:
        return
    label = None
    for w in area.findChildren(QtWidgets.QLabel, FLYOUT_STILL):
        label = w
        break
    if label is None:
        label = _Still(area)
        label.setObjectName(FLYOUT_STILL)
        label.setAutoFillBackground(False)
        label.setAttribute(Qt.WA_TranslucentBackground, True)
        label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
    label.setPixmap(pixmap)
    dpr = max(1.0, pixmap.devicePixelRatio())
    label.resize(int(pixmap.width() / dpr), int(pixmap.height() / dpr))
    try:
        from . import flyouttree
        x, y = flyouttree.MARGIN, flyouttree.MARGIN + flyouttree._strip()
    except Exception:
        x, y = 8, 8
    label.move(x, y)
    label.raise_()
    label.show()


def _hide_flyout_still(host, drop=False):
    try:
        area = host.centralWidget()
        if area is None:
            return
        for w in area.findChildren(QtWidgets.QLabel, FLYOUT_STILL):
            w.hide()
            if drop:
                w.deleteLater()
    except Exception as _fw_err:
        _fw_log("winpanes.py:flyout-hide", _fw_err)


# ---------------------------------------------------------------------------- moving the live pane

class _CloseGuard(QtCore.QObject):
    """A document window that closes takes its children with it: the live pane goes home first.
    (FreeCAD closes a document's windows through QMdiSubWindow.close(), also for File > Close and
    App.closeDocument(), so the Close event always comes before the window is deleted.)"""

    def eventFilter(self, obj, event):
        try:
            if event.type() == QtCore.QEvent.Close:
                host = _state["host"]
                if host is not None and _alive(host) and _same(_host_of(obj), host):
                    home()
                    QtCore.QTimer.singleShot(300, sync)     # a cancelled close: the pane comes back
        except Exception as _fw_err:
            _fw_log("winpanes.py:close", _fw_err)
        return False


_guard = []


def _watch_close(subs):
    if not _guard:
        _guard.append(_CloseGuard(QtWidgets.QApplication.instance()))
    for sub in subs:
        try:
            if not sub.property("fwPaneCloseGuard"):
                sub.installEventFilter(_guard[0])
                sub.setProperty("fwPaneCloseGuard", True)
        except Exception as _fw_err:
            _fw_log("winpanes.py:guard", _fw_err)


def _move_live(dock, host, width):
    """Put the live pane dock in host (a document window, or the main window)."""
    old = dock.parentWidget()
    if old is not None and not _same(old, host):
        om = _as_main_window(old)
        if om is not None:
            try:
                om.removeDockWidget(dock)
            except Exception as _fw_err:
                _fw_log("winpanes.py:remove", _fw_err)
    host.addDockWidget(Qt.LeftDockWidgetArea, dock)
    dock.show()
    try:
        host.resizeDocks([dock], [width], Qt.Horizontal)
    except Exception as _fw_err:
        _fw_log("winpanes.py:width", _fw_err)


def _main_width():
    try:
        from . import leftpane
        from .widgets import scaled
        return scaled(leftpane.start_width())
    except Exception:
        return 300


# ---------------------------------------------------------------------------- the Model | Motion Study tab row

TABS_STILL = "FW_WindowTabsStill"   # objectName of a window's still picture of its tab row


def _tabs_bar(sh):
    tb = getattr(sh, "bottom_tb", None) if sh is not None else None
    return tb if tb is not None and _alive(tb) else None


def _tabs_still(host, make=True):
    for tb in host.findChildren(QtWidgets.QToolBar, TABS_STILL):
        return tb
    if not make:
        return None
    tb = QtWidgets.QToolBar(host)
    tb.setObjectName(TABS_STILL)
    tb.setMovable(False)
    tb.setFloatable(False)
    try:
        tb.toggleViewAction().setVisible(False)
    except Exception:
        pass
    tb.setContentsMargins(0, 0, 0, 0)
    label = _Still(tb)
    label.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
    tb.addWidget(label)
    tb._fw_label = label
    host.addToolBar(Qt.BottomToolBarArea, tb)
    tb.hide()
    return tb


def _show_tabs_still(host, pixmap):
    tb = _tabs_still(host)
    label = getattr(tb, "_fw_label", None)
    if label is None:
        return
    try:
        label.setPalette(Gui.getMainWindow().palette())
    except Exception:
        pass
    label.setPixmap(pixmap)
    label.setFixedHeight(max(1, pixmap.height() / max(1.0, pixmap.devicePixelRatio())))
    tb.show()


def _move_tabs(tb, host):
    """SolidWorks: each window has its own Model | Motion Study tabs at its foot."""
    old = tb.parentWidget()
    if old is not None and not _same(old, host):
        om = _as_main_window(old)
        if om is not None:
            try:
                if _same(om, Gui.getMainWindow()):
                    _state["tabs_break"] = bool(om.toolBarBreak(tb))
                om.removeToolBar(tb)
            except Exception as _fw_err:
                _fw_log("winpanes.py:tabs-remove", _fw_err)
    if _same(host, Gui.getMainWindow()) and _state.get("tabs_break"):
        host.addToolBarBreak(Qt.BottomToolBarArea)
    host.addToolBar(Qt.BottomToolBarArea, tb)
    tb.show()


def _drop_tabs_stills(area):
    try:
        for sub in area.subWindowList():
            host = _host_of(sub) if isinstance(sub, QtWidgets.QMdiSubWindow) else None
            tb = _tabs_still(host, make=False) if host is not None else None
            if tb is not None:
                host.removeToolBar(tb)
                tb.deleteLater()
    except Exception as _fw_err:
        _fw_log("winpanes.py:tabs-drop", _fw_err)


def home():
    """The pane back at the main window's left edge; the still pictures go."""
    sh = _shell()
    area = _area()
    if area is not None:
        _drop_stills(area)
        _drop_tabs_stills(area)
    _state["host"] = None
    mw = Gui.getMainWindow()
    tb = _tabs_bar(sh)
    if tb is not None and not _same(tb.parentWidget(), mw):
        _state["busy"] = True
        try:
            _move_tabs(tb, mw)
        except Exception as _fw_err:
            _fw_log("winpanes.py:tabs-home", _fw_err)
        finally:
            _state["busy"] = False
    dock = getattr(sh, "left_dock", None) if sh is not None else None
    if dock is None or not _alive(dock):
        return
    if _same(dock.parentWidget(), mw):
        return
    _state["busy"] = True
    try:
        _move_live(dock, mw, _main_width())
    finally:
        _state["busy"] = False


def sync(*_args):
    """Runs on every window activation and on activewin's layout tick."""
    if _state["busy"]:
        return
    area = _area()
    sh = _shell()
    dock = getattr(sh, "left_dock", None) if sh is not None else None
    if area is None or dock is None or not _alive(dock):
        return
    if not active_mode(area):
        if _state["host"] is not None or not _same(dock.parentWidget(), Gui.getMainWindow()):
            home()
        return
    # A click that activated a window: move after the button is let go, so the click lands where the
    # user aimed (the still picture has the live pane's width, so the graphics area does not move).
    if QtWidgets.QApplication.mouseButtons() != Qt.NoButton:
        if not _state["pending"]:
            _state["pending"] = True
            QtCore.QTimer.singleShot(60, _retry)
        return
    _note_dialog(area)
    _watch_close(_doc_windows(area))
    active = area.activeSubWindow()
    if active is None or active.property(EXTRA) or not any(_same(active, s) for s in _doc_windows(area)):
        return
    host = _host_of(active)
    prev = _state["host"]
    if prev is not None and _alive(prev) and _same(prev, host) and _same(dock.parentWidget(), host):
        return
    _state["busy"] = True
    try:
        width = dock.width() if dock.isVisible() and dock.width() > 20 else _main_width()
        # the window being left keeps a picture of its pane
        if prev is not None and _alive(prev) and not _same(prev, host) and dock.isVisible():
            try:
                pix = dock.grab()
                _show_still(prev, pix, dock.width(), _name(_document_of_host(area, prev)))
            except Exception as _fw_err:
                _fw_log("winpanes.py:grab", _fw_err)
            try:
                if sh.left_pane is not None and sh.left_pane.current_name() == "Tasks":
                    _show_flyout_still(prev, _flyout_header_pixmap())
                else:
                    _hide_flyout_still(prev)
            except Exception as _fw_err:
                _fw_log("winpanes.py:flyout", _fw_err)
        # first time in tiled mode: every other window gets a picture of the pane as it is now
        # (each picture shows that window's own document: the window is made active for a moment)
        if prev is None:
            try:
                for sub in _doc_windows(area):
                    if not _same(sub, active):
                        other = _host_of(sub)
                        pix = _pane_picture_of(area, sub, dock)
                        _show_still(other, pix, _width_for(other, width), _name(_document_of(sub)))
            except Exception as _fw_err:
                _fw_log("winpanes.py:first", _fw_err)
            finally:
                try:
                    if not _same(area.activeSubWindow(), active):
                        area.setActiveSubWindow(active)
                        QtWidgets.QApplication.processEvents()
                except Exception as _fw_err:
                    _fw_log("winpanes.py:first-back", _fw_err)
        still = _still_dock(host, make=False)
        if still is not None and still.isVisible() and still.width() > 20:
            width = still.width()
        _hide_still(host)
        _hide_flyout_still(host)
        _move_live(dock, host, _width_for(host, width))
        tb = _tabs_bar(sh)
        if tb is not None:
            try:
                if prev is not None and _alive(prev) and not _same(prev, host) and tb.isVisible():
                    _show_tabs_still(prev, tb.grab())
                elif prev is None and tb.isVisible():
                    pix = tb.grab()
                    for sub in _doc_windows(area):
                        if not _same(sub, active):
                            _show_tabs_still(_host_of(sub), pix)
                still_tabs = _tabs_still(host, make=False)
                if still_tabs is not None:
                    still_tabs.hide()
                _move_tabs(tb, host)
            except Exception as _fw_err:
                _fw_log("winpanes.py:tabs", _fw_err)
        _state["host"] = host
    finally:
        _state["busy"] = False
    # the pane shows this window's page: its PropertyManager if one is open in it, else its tree
    try:
        if sh.left_pane is not None:
            sh._track_dialog()
            if not dialog_elsewhere() and sh.tasks_wanted() and not sh.show_tool_page():
                sh.left_pane.select_name("Tasks")
    except Exception as _fw_err:
        _fw_log("winpanes.py:page", _fw_err)


def _retry():
    _state["pending"] = False
    if QtWidgets.QApplication.mouseButtons() != Qt.NoButton:
        _state["pending"] = True
        QtCore.QTimer.singleShot(60, _retry)
        return
    sync()
