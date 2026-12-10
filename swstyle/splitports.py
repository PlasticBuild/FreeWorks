# SPDX-License-Identifier: LGPL-2.1-or-later
"""sidebyside-050 r4: Window > Viewport splits the active document window inside itself, as in SolidWorks.

SolidWorks: Two View - Horizontal / Two View - Vertical / Four View divide the graphics area of the
window you are in. The window keeps one title bar, one FeatureManager pane and one Model tab row; each
viewport has its own camera, and a click in a viewport makes it the one that view commands act on.

FreeWorks before (windowmenu.viewport): extra document windows, tiled beside the first one.

Here: the extra views are still FreeCAD's own 3D views of the document (Std_ViewCreate, so selection,
highlighting, Link Views and edit mode work as in any view), but each one is taken out of its MDI
sub-window and put beside the first view's graphics area in a splitter inside the first window
(Gui::MDIView is a QMainWindow; its central widget, the view's QStackedWidget, goes into the splitter).
The empty sub-windows are closed. A click in a viewport makes its view FreeCAD's active view
(MainWindow.setActiveWindow), so View Orientation, Zoom to Fit, a sketch opened there etc. act on it.

Single View, or closing the window, closes the extra views first (they are never the document's last
view, so no save question comes from them) and puts the first view's graphics area back.

FreeCAD's own Gui.createViewer(2/4) split view is not used: it is made without a document
(SplitView3DInventor(views, nullptr, ...)), so it shows nothing of the part and is not a view of it.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/SWInWindowViewports (bool).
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

Qt = QtCore.Qt

PARAM = "SWInWindowViewports"
FALLBACK = object()                 # windowmenu.viewport goes on with the separate windows
SPLITTER = "FW_ViewportSplitter"

_state = {"sub": None, "host": None, "central": None, "splitter": None, "views": [], "base_view": None}


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _alive(w):
    try:
        from .widgets import alive
        return alive(w)
    except Exception:
        return w is not None


def _as_main_window(w):
    try:
        from .winpanes import _as_main_window as cast
        return cast(w)
    except Exception:
        return w if isinstance(w, QtWidgets.QMainWindow) else None


def is_split(sub=None):
    s = _state["sub"]
    if s is None or not _alive(s) or not _alive(_state["splitter"]):
        return False
    return sub is None or sub is s


def viewers():
    """The Python views of the viewports, first one first (for Link Views)."""
    if not is_split():
        return []
    out = [_state["base_view"]] if _state["base_view"] is not None else []
    return out + [v for _w, v in _state["views"]]


# ---------------------------------------------------------------------------- a click picks the viewport

class _Picker(QtCore.QObject):
    """A press in a viewport makes its view FreeCAD's active view."""

    def eventFilter(self, obj, event):
        try:
            if event.type() == QtCore.QEvent.MouseButtonPress and is_split():
                view = _view_of(obj)
                if view is not None:
                    mw = Gui.getMainWindow()
                    if hasattr(mw, "setActiveWindow") and hasattr(mw, "getActiveWindow"):
                        if mw.getActiveWindow() != view:
                            mw.setActiveWindow(view)
        except Exception as _fw_err:
            _fw_log("splitports.py:pick", _fw_err)
        return False


_picker = []


def _view_of(widget):
    tops = [(_state["central"], _state["base_view"])] + list(_state["views"])
    w = widget
    while w is not None:
        for top, view in tops:
            if top is not None and w is top:
                return view
        try:
            w = w.parentWidget()
        except Exception:
            return None
    return None


def _watch(top):
    if not _picker:
        _picker.append(_Picker(QtWidgets.QApplication.instance()))
    for w in [top] + list(top.findChildren(QtWidgets.QWidget)):
        try:
            w.installEventFilter(_picker[0])
        except Exception as _fw_err:
            _fw_log("splitports.py:watch", _fw_err)


def _unwatch(top):
    if not _picker or top is None or not _alive(top):
        return
    for w in [top] + list(top.findChildren(QtWidgets.QWidget)):
        try:
            w.removeEventFilter(_picker[0])
        except Exception:
            pass


class _CloseGuard(QtCore.QObject):
    """The split window closing: the extra views close first, so the first view is the document's last
    view again and FreeCAD asks about saving as usual (and the extra views are never deleted unasked)."""

    def eventFilter(self, obj, event):
        try:
            if event.type() == QtCore.QEvent.Close and is_split() and obj is _state["sub"]:
                unsplit()
        except Exception as _fw_err:
            _fw_log("splitports.py:close", _fw_err)
        return False


_guard = []


# ---------------------------------------------------------------------------- split / unsplit

def _take_view(area):
    """A new 3D view of the active document, out of its sub-window (which is closed), and its Python view."""
    from . import windowmenu
    sub, view = windowmenu._new_view(area)
    if sub is None or view is None:
        return None, None
    w = sub.widget()
    if w is None:
        return None, None
    sub.setWidget(None)             # Qt: the widget loses its parent, nothing is deleted
    sub.close()                     # the empty sub-window goes (WA_DeleteOnClose)
    return w, view


def viewport(kind):
    """windowmenu.viewport asks this first. Returns FALLBACK when it does not handle the request."""
    if not enabled():
        if is_split():
            unsplit()
        return FALLBACK
    from . import windowmenu
    area = windowmenu.mdi()
    if kind == "single":
        if not is_split():
            return FALLBACK         # windows of the old Two/Four View: the old Single View closes them
        unsplit()
        windowmenu.LINK.stop()
        windowmenu._VIEWPORT[:] = []
        return None
    if Gui.ActiveDocument is None or area is None:
        return None
    unsplit()                       # Two then Four: start again from the one viewport
    for sub in windowmenu._extra_windows(area):
        sub.close()                 # and from the one window
    base = area.activeSubWindow()
    host = _as_main_window(base.widget()) if base is not None else None
    if host is None or host.centralWidget() is None:
        return FALLBACK
    gdoc = Gui.ActiveDocument
    base_view = None
    try:
        mw = Gui.getMainWindow()
        if hasattr(mw, "getActiveWindow"):
            base_view = mw.getActiveWindow()     # FreeCAD's active view: the first window's own view
    except Exception as _fw_err:
        _fw_log("splitports.py:base", _fw_err)
    if base_view is None:
        base_view = gdoc.ActiveView
    count = 3 if kind == "four" else 1
    taken = []
    for _ in range(count):
        w, view = _take_view(area)
        if w is None:
            break
        taken.append((w, view))
    if not taken:
        return FALLBACK
    try:
        area.setActiveSubWindow(base)
    except Exception as _fw_err:
        _fw_log("splitports.py:activate", _fw_err)
    central = host.takeCentralWidget()
    if kind == "four":
        splitter = QtWidgets.QSplitter(Qt.Vertical)
        top = QtWidgets.QSplitter(Qt.Horizontal, splitter)
        bottom = QtWidgets.QSplitter(Qt.Horizontal, splitter)
        top.addWidget(central)
        cells = [top, bottom, bottom]
        for (w, _view), into in zip(taken, cells):
            into.addWidget(w)
        inner = (top, bottom)
    else:
        splitter = QtWidgets.QSplitter(Qt.Vertical if kind == "two-h" else Qt.Horizontal)
        splitter.addWidget(central)
        for w, _view in taken:
            splitter.addWidget(w)
        inner = ()
    splitter.setObjectName(SPLITTER)
    splitter.setChildrenCollapsible(False)
    host.setCentralWidget(splitter)
    central.show()
    for w, _view in taken:
        w.show()
    big = 10000
    for s in (splitter,) + tuple(inner):
        s.setSizes([big] * s.count())
    _state.update({"sub": base, "host": host, "central": central, "splitter": splitter,
                   "views": taken, "base_view": base_view})
    if not _guard:
        _guard.append(_CloseGuard(QtWidgets.QApplication.instance()))
    base.installEventFilter(_guard[0])
    _watch(central)
    for w, _view in taken:
        _watch(w)
    try:
        mw = Gui.getMainWindow()
        if hasattr(mw, "setActiveWindow"):
            mw.setActiveWindow(base_view)
    except Exception as _fw_err:
        _fw_log("splitports.py:first", _fw_err)
    views = [base_view] + [v for _w, v in taken]
    windowmenu.LINK.stop()
    windowmenu._VIEWPORT[:] = views
    if kind == "four":
        turns = windowmenu.FOUR
        try:
            from . import optionsextras3
            turns = optionsextras3.four_turns()
        except Exception as _fw_err:
            _fw_log("splitports.py:turns", _fw_err)
        for view, turn in zip(views, turns):
            try:
                getattr(view, turn)()
            except Exception as _fw_err:
                _fw_log("splitports.py:turn", _fw_err)
    for view in views:
        try:
            windowmenu._fit_later(view)
        except Exception as _fw_err:
            _fw_log("splitports.py:fit", _fw_err)
    return base_view


def unsplit():
    """One viewport again: the extra views close, the first view's graphics area goes back in place."""
    sub, host, central, splitter = _state["sub"], _state["host"], _state["central"], _state["splitter"]
    views = list(_state["views"])
    base_view = _state["base_view"]
    _state.update({"sub": None, "host": None, "central": None, "splitter": None, "views": [],
                   "base_view": None})
    if sub is not None and _guard and _alive(sub):
        try:
            sub.removeEventFilter(_guard[0])
        except Exception:
            pass
    _unwatch(central)
    for w, _view in views:
        _unwatch(w)
        if not _alive(w):
            continue
        try:
            w.close()               # MDIView.closeEvent: not the last view, so it just detaches
        except Exception as _fw_err:
            _fw_log("splitports.py:close-view", _fw_err)
    try:
        from . import windowmenu
        windowmenu.LINK.stop()
        windowmenu._VIEWPORT[:] = []
    except Exception as _fw_err:
        _fw_log("splitports.py:link", _fw_err)
    if host is None or not _alive(host) or central is None or not _alive(central):
        return
    try:
        if _alive(splitter) and host.centralWidget() is not None:
            host.takeCentralWidget()
        host.setCentralWidget(central)       # takes it out of the splitter
        central.show()
        if _alive(splitter):
            splitter.deleteLater()           # the closed extra views go with it
    except Exception as _fw_err:
        _fw_log("splitports.py:restore", _fw_err)
    try:
        mw = Gui.getMainWindow()
        if hasattr(mw, "setActiveWindow") and base_view is not None:
            mw.setActiveWindow(base_view)
    except Exception as _fw_err:
        _fw_log("splitports.py:active-again", _fw_err)
