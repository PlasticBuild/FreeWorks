# SPDX-License-Identifier: LGPL-2.1-or-later
"""macOS: one title row, as Safari or Xcode have.

With the system frame kept (paths.frameless() is off on macOS) the window had the Mac's title bar and,
under it, the add-on's own title row (logo, Quick Access, document name, search): two rows for one job.
Here the window keeps its native frame (traffic lights, rounded corners, shadow, full screen, Stage
Manager) while its content runs up under a transparent title bar; the title row makes room for the
traffic lights and is the place the window is dragged from.

Qt 6.9 has a window flag for this (Qt::ExpandedClientAreaHint); FreeCAD 1.1 ships Qt 6.8, so the
NSWindow is set through the Objective-C runtime (ctypes, no extra package). Preference:
Mod/FreeWorks/UnifiedTitleBar (bool, on by default on macOS).
"""

import ctypes
import ctypes.util
import sys
from ctypes import c_bool, c_long, c_ulong, c_void_p

import FreeCAD as App
from PySide import QtCore, QtWidgets

from . import paths

FULL_SIZE_CONTENT = 1 << 15         # NSWindowStyleMaskFullSizeContentView
TITLE_HIDDEN = 1                    # NSWindowTitleHidden
LIGHTS_WIDTH = 76                   # px the traffic lights take at the left of the title row

_state = {"objc": None, "filter": None, "shell": None}


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def wanted():
    return sys.platform == "darwin" and not paths.frameless() and paths.params().GetBool("UnifiedTitleBar", True)


def glass_wanted():
    """Translucent panes over a blur of what lies behind the window (Mod/FreeWorks/Glass, off by default: experimental)."""
    return wanted() and paths.params().GetBool("Glass", False)


def prepare(mw):
    """Before the window first shows: a translucent window can only be asked for then; and the window opens
    in the middle of its screen, as a Mac app's first window does."""
    if mw is None or mw.isVisible():
        return
    if glass_wanted():
        mw.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        try:
            # Qt gives a window its alpha channel only if the platform window does not exist yet (QTBUG-85714),
            # and FreeCAD has made it by now: made again, with alpha, while it is still hidden
            handle = mw.windowHandle()
            if handle is not None and handle.requestedFormat().alphaBufferSize() <= 0:
                fmt = handle.requestedFormat()
                fmt.setAlphaBufferSize(8)
                handle.setFormat(fmt)
                handle.destroy()
                handle.create()
        except Exception as error:
            _fw_log("macwindow.py:alpha", error)
    if sys.platform == "darwin" and paths.params().GetBool("CenterAtLaunch", True):
        centre(mw)
        _state["centre_once"] = True


def centre(mw):
    """The window in the middle of the screen it is on (the main one at first), its size kept when it fits,
    else nine tenths of the screen."""
    if mw.isMaximized() or mw.isFullScreen():
        return
    screen = mw.screen() or QtWidgets.QApplication.primaryScreen()
    if screen is None:
        return
    room = screen.availableGeometry()
    w = min(mw.width(), int(room.width() * 0.9)) if mw.width() > 200 else int(room.width() * 0.8)
    h = min(mw.height(), int(room.height() * 0.9)) if mw.height() > 200 else int(room.height() * 0.8)
    mw.resize(w, h)
    frame = mw.frameGeometry()
    frame.moveCenter(room.center())
    mw.move(frame.topLeft())


class _Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("w", ctypes.c_double), ("h", ctypes.c_double)]


def _class(name):
    lib = _objc()
    lib.objc_getClass.restype = c_void_p
    lib.objc_getClass.argtypes = [ctypes.c_char_p]
    return c_void_p(lib.objc_getClass(name.encode()))


def _glass(window, view):
    """A blur of what lies behind the window (an NSVisualEffectView, as the Finder's sidebar has) under the Qt
    content, which paints its panes translucent. A translucent window gets no such view from AppKit: one is
    made, the size of the frame, below the content; the window stops painting an opaque background."""
    lib = _objc()
    _send(window, "setOpaque:", False, restype=None, argtypes=[c_bool])
    _send(window, "setBackgroundColor:", _send(_class("NSColor"), "clearColor"), restype=None, argtypes=[c_void_p])
    frame = _send(view, "superview")
    subviews = _send(frame, "subviews")
    effect = _state.get("effect")
    for i in range(_send(subviews, "count", restype=c_ulong)):
        sub = _send(subviews, "objectAtIndex:", i, argtypes=[c_ulong])
        if lib.object_getClassName(sub).decode(errors="replace") == "NSVisualEffectView" and \
                (effect is None or sub != effect.value):
            _send(sub, "setHidden:", True, restype=None, argtypes=[c_bool])    # AppKit's own does not blur here
    if effect is None:
        bounds = _send(frame, "bounds", restype=_Rect)
        effect = _send(_send(_class("NSVisualEffectView"), "alloc"), "initWithFrame:", bounds, argtypes=[_Rect])
        _send(effect, "setAutoresizingMask:", 18, restype=None, argtypes=[c_ulong])       # width and height
        _send(frame, "addSubview:positioned:relativeTo:", effect, -1, view, restype=None,   # NSWindowBelow
              argtypes=[c_void_p, c_long, c_void_p])
        effect = c_void_p(effect)
        _state["effect"] = effect
    _send(effect, "setBlendingMode:", 0, restype=None, argtypes=[c_long])        # behind the window
    _send(effect, "setMaterial:", MATERIAL_SIDEBAR, restype=None, argtypes=[c_long])
    _send(effect, "setState:", 1, restype=None, argtypes=[c_long])               # active, also unfocused
    shell = _state["shell"]
    if shell is not None and shell.window not in _GLASS_WINDOWS:
        _GLASS_WINDOWS.append(shell.window)
    _install_clear()


def _clear_first(obj, event):
    """Qt on macOS does not clear a translucent window's dirty region before painting it, so every widget that
    fills its own translucent background painted over its last picture and the panes grew darker with each
    repaint (and showed what was there before). Such a widget's region goes back to transparent first: the
    window, scroll-area viewports, and widgets with a filled or styled background. One tint is left per pane."""
    try:
        if not isinstance(obj, QtWidgets.QWidget) or obj.inherits("QOpenGLWidget"):
            return False
        top = obj.window()
        if top not in _GLASS_WINDOWS:
            return False
        if obj is not top:
            parent = obj.parentWidget()
            viewport = isinstance(parent, QtWidgets.QAbstractScrollArea) and parent.viewport() is obj
            if not (viewport or obj.autoFillBackground() or obj.testAttribute(QtCore.Qt.WA_StyledBackground)
                    or obj.testAttribute(QtCore.Qt.WA_OpaquePaintEvent)):
                return False
        from PySide import QtGui
        painter = QtGui.QPainter(obj)
        painter.setCompositionMode(QtGui.QPainter.CompositionMode_Clear)
        for rect in event.region():
            painter.fillRect(rect, QtCore.Qt.transparent)
        painter.end()
    except Exception as error:
        _fw_log("macwindow.py:clear", error)
    return False


_GLASS_WINDOWS = []     # the translucent top-level widgets whose children are cleared before they paint


def _install_clear():
    from . import events
    events.register("macwindow-glass-clear", (QtCore.QEvent.Paint,), _clear_first)


MATERIAL_SIDEBAR = 7        # NSVisualEffectMaterialSidebar


def _objc():
    if _state["objc"] is None:
        lib = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        lib.sel_registerName.restype = c_void_p
        lib.sel_registerName.argtypes = [ctypes.c_char_p]
        lib.object_getClassName.restype = ctypes.c_char_p
        lib.object_getClassName.argtypes = [c_void_p]
        _state["objc"] = lib
    return _state["objc"]


def _send(obj, sel, *args, restype=c_void_p, argtypes=()):
    """[obj sel args]: objc_msgSend cast to the exact signature (arm64 needs it)."""
    lib = _objc()
    fn = ctypes.cast(lib.objc_msgSend, ctypes.CFUNCTYPE(restype, c_void_p, c_void_p, *argtypes))
    return fn(obj, lib.sel_registerName(sel.encode()), *args)


def _ns_window(mw):
    view = c_void_p(int(mw.winId()))
    return _send(view, "window")


def _hide_title_background(window):
    """The title bar's own background (a blurred 'scroll pocket' on macOS 26 and later) and its separator line
    would cover the title row: hidden, the traffic lights kept."""
    lib = _objc()
    button = _send(window, "standardWindowButton:", 0, argtypes=[c_ulong])
    if not button:
        return
    container = _send(_send(button, "superview"), "superview")
    subviews = _send(container, "subviews")
    for i in range(_send(subviews, "count", restype=c_ulong)):
        view = _send(subviews, "objectAtIndex:", i, argtypes=[c_ulong])
        name = lib.object_getClassName(view).decode(errors="replace")
        if "BackgroundView" in name or "DecorationView" in name:
            # AppKit shows them again now and then (activation, layout): their alpha it leaves alone
            _send(view, "setAlphaValue:", 0.0, restype=None, argtypes=[ctypes.c_double])
            _send(view, "setHidden:", True, restype=None, argtypes=[c_bool])


def apply(mw=None):
    """Content under a transparent title bar; safe to call again (after full screen, a style change)."""
    shell = _state["shell"]
    mw = mw or (shell.window if shell is not None else None)
    if mw is None or not wanted():
        return False
    try:
        window = _ns_window(mw)
        if not window:
            return False
        mask = _send(window, "styleMask", restype=c_ulong)
        if not mask & FULL_SIZE_CONTENT:
            _send(window, "setStyleMask:", mask | FULL_SIZE_CONTENT, restype=None, argtypes=[c_ulong])
        _send(window, "setTitlebarAppearsTransparent:", True, restype=None, argtypes=[c_bool])
        _send(window, "setTitleVisibility:", TITLE_HIDDEN, restype=None, argtypes=[c_long])
        _unified_toolbar(window)
        _hide_title_background(window)
        if glass_wanted() and mw.testAttribute(QtCore.Qt.WA_TranslucentBackground):
            _glass(window, c_void_p(int(mw.winId())))
    except Exception as error:
        _fw_log("macwindow.py:apply", error)
        return False
    # Qt keeps a top-level widget's contents out of the title bar (the safe area): ours belong there
    mw.setAttribute(QtCore.Qt.WA_ContentsMarginsRespectsSafeArea, False)
    mw.setContentsMargins(0, 0, 0, 0)
    _make_room(mw)
    return True


TOOLBAR_STYLE = 4       # NSWindowToolbarStyleUnifiedCompact: the title bar of a Mac app with a compact toolbar
LIGHTS_GAP = 14         # px from the zoom button to the logo


def dialog_title_bar(box):
    """A dialog's content under a transparent title bar, as the main window's (the traffic lights kept, the
    title text hidden). Returns the title bar's height in px, 0 when nothing was done."""
    if not wanted():
        return 0
    try:
        window = _ns_window(box)
        if not window:
            return 0
        mask = _send(window, "styleMask", restype=c_ulong)
        if not mask & FULL_SIZE_CONTENT:
            _send(window, "setStyleMask:", mask | FULL_SIZE_CONTENT, restype=None, argtypes=[c_ulong])
        _send(window, "setTitlebarAppearsTransparent:", True, restype=None, argtypes=[c_bool])
        _send(window, "setTitleVisibility:", TITLE_HIDDEN, restype=None, argtypes=[c_long])
        _unified_toolbar(window)
        _hide_title_background(window)
        box.setAttribute(QtCore.Qt.WA_ContentsMarginsRespectsSafeArea, False)
        return _title_height(window)
    except Exception as error:
        _fw_log("macwindow.py:dialog", error)
        return 0


def _unified_toolbar(window):
    """An empty NSToolbar in the unified compact style: AppKit then sets the title bar's height and the traffic
    lights' place with the margins a Mac app has (without one they sit a few pixels from the corner)."""
    if _send(window, "toolbar"):
        return
    name = _send(_class("NSString"), "stringWithUTF8String:", b"FreeWorksTitleRow", argtypes=[ctypes.c_char_p])
    toolbar = _send(_send(_class("NSToolbar"), "alloc"), "initWithIdentifier:", name, argtypes=[c_void_p])
    _send(window, "setToolbar:", toolbar, restype=None, argtypes=[c_void_p])
    _send(window, "setToolbarStyle:", TOOLBAR_STYLE, restype=None, argtypes=[c_long])
    _send(window, "setTitlebarSeparatorStyle:", 1, restype=None, argtypes=[c_long])     # none: no line under it


def _lights_end(window):
    """px from the window's left edge to the right of the zoom button (the last traffic light)."""
    button = _send(window, "standardWindowButton:", 2, argtypes=[c_ulong])
    if not button:
        return LIGHTS_WIDTH
    bounds = _send(button, "bounds", restype=_Rect)
    rect = _send(button, "convertRect:toView:", bounds, None, restype=_Rect, argtypes=[_Rect, c_void_p])
    return int(round(rect.x + rect.w)) + LIGHTS_GAP


def _title_height(window):
    frame = _send(window, "frame", restype=_Rect)
    layout = _send(window, "contentLayoutRect", restype=_Rect)
    return int(round(frame.h - layout.h))


def _make_room(mw):
    """The title row's logo moves right of the traffic lights (none in full screen), and the row sits in the
    middle of the title bar's height, as the lights do."""
    shell = _state["shell"]
    try:
        row = shell.topbar.qat
    except Exception:
        return
    offset = 0
    if not mw.isFullScreen():
        try:
            offset = _lights_end(_ns_window(mw))
        except Exception as error:
            _fw_log("macwindow.py:lights", error)
            offset = LIGHTS_WIDTH
    if getattr(row, "lights", 0) != offset:
        row.lights = offset
        row.relayout()
    try:
        bar = row.parentWidget()
        while bar is not None and not isinstance(bar, QtWidgets.QToolBar):
            bar = bar.parentWidget()
        if bar is not None and not mw.isFullScreen():
            # no margin of the toolbar's own above the row (it showed as a lighter band over it); the row is
            # moved down to the title bar's middle instead
            top = max(0, (_title_height(_ns_window(mw)) - row.height()) // 2)
            layout = bar.layout()
            if layout is not None:
                layout.setContentsMargins(0, top, 0, 0)
    except Exception as error:
        _fw_log("macwindow.py:row", error)


def _rehide():
    shell = _state["shell"]
    if shell is None or not wanted():
        return
    try:
        _hide_title_background(_ns_window(shell.window))
    except Exception as error:
        _fw_log("macwindow.py:rehide", error)


class _Watch(QtCore.QObject):
    """Full screen and back, or a style change, can give the window Qt's own style mask again; AppKit shows the
    title bar's background again when the window becomes active or is laid out (after the first show)."""

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        t = event.type()
        if t in (QtCore.QEvent.Show, QtCore.QEvent.WindowStateChange, QtCore.QEvent.StyleChange):
            QtCore.QTimer.singleShot(0, apply)
            if t == QtCore.QEvent.Show and _state.pop("centre_once", False):
                # FreeCAD puts back the last session's place while it shows the window: centred again, once
                QtCore.QTimer.singleShot(0, lambda w=obj: centre(w))
        elif t in (QtCore.QEvent.ActivationChange, QtCore.QEvent.WindowActivate, QtCore.QEvent.WindowDeactivate,
                   QtCore.QEvent.Resize):
            QtCore.QTimer.singleShot(0, _rehide)
        return False


# --------------------------------------------------------------------------- the glass side pane
# A translucent main window does not work in FreeCAD (the window is composed without alpha once it holds the
# 3D view). A window of its own does: the side pane floats over the left of the document area as a frameless
# child window with a blur of what is under it (the 3D view runs on beneath), rounded, with a shadow, as the
# sidebars of recent Mac apps do. Preference: Mod/FreeWorks/GlassSidebar (off by default).
SIDEBAR_MARGIN = 0          # flush with the window's left edge, as a docked pane
SIDEBAR_RADIUS = 0.0
SIDEBAR_RIGHT_RADIUS = 12.0
SIDEBAR_MIN, SIDEBAR_MAX = 180, 700
GRIP = 6                    # px at the pane's right edge that resize it


def glass_sidebar_wanted():
    return wanted() and paths.params().GetBool("GlassSidebar", False)


class _Grip(QtWidgets.QWidget):
    """The pane's right edge: dragged, it sets the pane's width (the only way the pane is resized)."""

    def __init__(self, sidebar):
        super().__init__(sidebar.dock)
        self.sidebar = sidebar
        self.setCursor(QtCore.Qt.SizeHorCursor)
        self._from = None

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self._from = (event.globalPosition().x(), self.sidebar.width)

    def mouseMoveEvent(self, event):
        if self._from is not None:
            width = int(self._from[1] + event.globalPosition().x() - self._from[0])
            self.sidebar.set_width(width)

    def mouseReleaseEvent(self, event):
        if self._from is not None:
            self._from = None
            paths.params().SetInt("GlassSidebarWidth", int(self.sidebar.width))


class _Sidebar(QtCore.QObject):
    def __init__(self, shell):
        super().__init__(shell.window)
        self.shell = shell
        self.mw = shell.window
        self.dock = shell.left_dock
        kept = paths.params().GetInt("GlassSidebarWidth", 0)
        # wide enough for the tree's names at first (the docked pane's width, 300 px at least)
        self.width = min(SIDEBAR_MAX, max(SIDEBAR_MIN, kept or max(300, self.dock.width())))
        self.effect = None
        dock = self.dock
        dock.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        dock.setFloating(True)
        dock.setWindowFlag(QtCore.Qt.FramelessWindowHint, True)
        dock.setAttribute(QtCore.Qt.WA_MacAlwaysShowToolWindow, True)   # not hidden when another app is in front
        self.closed_by_app = False      # the add-on hid the pane itself (its own Hide command): left hidden
        self._ours = False              # a hide of ours (the main window is not shown) is not that
        dock.installEventFilter(self)
        dock.hide()         # shown with the main window, not before it (the start-up cover keeps that one unseen)
        self._watch = QtCore.QTimer(self)
        self._watch.setInterval(500)
        self._watch.timeout.connect(self._keep_shown)
        self._watch.start()
        self._wait = QtCore.QTimer(self)
        self._wait.setInterval(250)
        self._wait.timeout.connect(self._shown_yet)
        self._wait.start()
        _GLASS_WINDOWS.append(dock)
        _install_clear()
        self.grip = _Grip(self)
        self.grip.show()
        self.mw.installEventFilter(self)
        central = self.mw.centralWidget()
        if central is not None:
            central.installEventFilter(self)
        self.place()
        QtCore.QTimer.singleShot(0, self._native)
        QtCore.QTimer.singleShot(300, self.place)
        QtCore.QTimer.singleShot(1500, self.place)      # after the tab row has taken its place

    def place(self):
        central = self.mw.centralWidget()
        if central is None or not self._main_shown():
            self._ours = True
            try:
                self.dock.hide()
            finally:
                self._ours = False
            return
        origin = central.mapToGlobal(QtCore.QPoint(0, 0))
        m = SIDEBAR_MARGIN
        top = origin.y() + m
        bottom = origin.y() + central.height() - m
        try:
            # the CommandManager's tab row lies over the top of the document area: the pane starts under it
            bar = self.shell.topbar
            if getattr(bar, "tabs_on_view", False) and bar.tabs.isVisible():
                top = max(top, bar.tabs.mapToGlobal(QtCore.QPoint(0, bar.tabs.height())).y())
        except Exception as error:
            _fw_log("macwindow.py:sidebar-tabs", error)
        height = max(100, bottom - top)
        # a fixed size: Qt's own resizing of a floating pane (from every edge) is off; the grip sets the width
        self.dock.setFixedSize(self.width, height)
        self.dock.move(origin.x() + m, top)
        self._ours = True
        try:
            self.dock.setVisible(self._main_shown() and not self.closed_by_app)
        finally:
            self._ours = False
        self.grip.setGeometry(self.width - GRIP, 0, GRIP, height)
        self.grip.raise_()
        self._attach()
        for hud in self.mw.findChildren(QtWidgets.QWidget, "SWHeadsUp"):
            if hasattr(hud, "place"):       # centred over the part of the view the pane leaves free
                hud.place()

    def _keep_shown(self):
        """The system (another app in front, a Space change, full screen) or a re-layout can leave the pane
        hidden while the main window shows: put back, unless the add-on hid it on purpose."""
        if self._main_shown() and not self.closed_by_app and not self.dock.isVisible():
            if not self.dock.isFloating():
                self.dock.setFloating(True)
            self.place()
            QtCore.QTimer.singleShot(0, self._native)

    def _main_shown(self):
        mw = self.mw
        return mw.isVisible() and not mw.isMinimized() and mw.windowOpacity() >= 0.99

    def _shown_yet(self):
        if self._main_shown():
            self._wait.stop()
            self.place()
            QtCore.QTimer.singleShot(0, self._native)
            QtCore.QTimer.singleShot(1500, self.place)

    def set_width(self, width):
        width = min(SIDEBAR_MAX, max(SIDEBAR_MIN, int(width)))
        if width != self.width:
            self.width = width
            self.place()

    def _native(self):
        try:
            view = c_void_p(int(self.dock.winId()))
            window = _send(view, "window")
            if not window:
                return
            _send(window, "setOpaque:", False, restype=None, argtypes=[c_bool])
            _send(window, "setBackgroundColor:", _send(_class("NSColor"), "clearColor"), restype=None,
                  argtypes=[c_void_p])
            _send(window, "setHasShadow:", False, restype=None, argtypes=[c_bool])
            _send(window, "setMovable:", False, restype=None, argtypes=[c_bool])       # docked: not dragged about
            _send(window, "setHidesOnDeactivate:", False, restype=None, argtypes=[c_bool])
            if self.effect is None:
                frame = _send(view, "superview")
                effect = _send(_send(_class("NSVisualEffectView"), "alloc"), "initWithFrame:",
                               _send(frame, "bounds", restype=_Rect), argtypes=[_Rect])
                _send(effect, "setAutoresizingMask:", 18, restype=None, argtypes=[c_ulong])
                _send(effect, "setBlendingMode:", 0, restype=None, argtypes=[c_long])
                _send(effect, "setMaterial:", MATERIAL_SIDEBAR, restype=None, argtypes=[c_long])
                _send(effect, "setState:", 1, restype=None, argtypes=[c_long])
                _send(effect, "setWantsLayer:", True, restype=None, argtypes=[c_bool])
                layer = _send(effect, "layer")
                _send(layer, "setCornerRadius:", SIDEBAR_RIGHT_RADIUS, restype=None, argtypes=[ctypes.c_double])
                # the right corners only (max-x, both ends): the left edge is flush with the window
                _send(layer, "setMaskedCorners:", 2 | 8, restype=None, argtypes=[c_ulong])
                _send(layer, "setMasksToBounds:", True, restype=None, argtypes=[c_bool])
                _send(frame, "addSubview:positioned:relativeTo:", effect, -1, view, restype=None,
                      argtypes=[c_void_p, c_long, c_void_p])
                self.effect = c_void_p(effect)
            self._attach()
        except Exception as error:
            _fw_log("macwindow.py:sidebar", error)

    def _attach(self):
        """The pane as a child window of the main one: AppKit then moves it with the main window, in the same
        frame, and keeps it above it. A hide takes that tie away (a child window ordered out is no longer one),
        so this is called again after every show. True when the pane is tied."""
        try:
            if not self.dock.isVisible():
                return False
            window = _send(c_void_p(int(self.dock.winId())), "window")
            parent = _ns_window(self.mw)
            if not window or not parent:
                return False
            if _send(window, "parentWindow") != parent:
                _send(parent, "addChildWindow:ordered:", window, 1, restype=None, argtypes=[c_void_p, c_long])
            return True
        except Exception as error:
            _fw_log("macwindow.py:sidebar-attach", error)
            return False

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        t = event.type()
        if obj is self.dock:
            if t == QtCore.QEvent.Hide and not self._ours and not event.spontaneous() and self._main_shown():
                self.closed_by_app = True       # hidden by the add-on's own command
            elif t == QtCore.QEvent.Show and not self._ours:
                self.closed_by_app = False
            if t == QtCore.QEvent.Show:
                QtCore.QTimer.singleShot(0, self._attach)       # shown again: tied to the main window again
            return False
        if t == QtCore.QEvent.Move and obj is self.mw and self._attach():
            # AppKit moves a child window with its parent: placing it here too, from Qt's own (later) idea of where
            # the window is, made the pane trail the window while it was dragged
            return False
        if t in (QtCore.QEvent.Move, QtCore.QEvent.Resize, QtCore.QEvent.WindowStateChange, QtCore.QEvent.Show):
            QtCore.QTimer.singleShot(0, self.place)
        return False


def sidebar_qss():
    """The side pane's own backgrounds give way to one faint tint over the blur."""
    if not glass_sidebar_wanted():
        return ""
    return ("\nQDockWidget#SWLeftDock { background: transparent; border: none; }"
            "\nQDockWidget#SWLeftDock > QWidget { background: rgba(28, 28, 30, 105); border-radius: 0px;"
            " border-top-right-radius: %dpx; border-bottom-right-radius: %dpx; }"
            "\n#SWLeftStack, #SWLeftStack QDockWidget, #SWLeftStack QDockWidget > QWidget { background: transparent; }"
            "\n#SWLeftDock QAbstractScrollArea, #SWLeftDock QAbstractScrollArea > QWidget#qt_scrollarea_viewport,"
            " #SWLeftDock QSplitter, #SWLeftDock QSplitter > QWidget { background: transparent; }\n"
            % (int(SIDEBAR_RIGHT_RADIUS), int(SIDEBAR_RIGHT_RADIUS)))


STATUS_LEFT = 14        # px from the window's edge to the status text (its bottom corners are round)


class _StatusText(QtWidgets.QLabel):
    """Qt draws a status bar's message 6 px from its left edge, under the window's round corner on macOS, and
    has no setting for it. The bar's own text is made invisible and this label shows the same message with a
    margin, as wide as the room left of the bar's widgets."""

    def __init__(self, bar):
        super().__init__(bar)
        self.bar = bar
        self.setObjectName("SWStatusMessage")
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        from PySide import QtGui
        from . import style
        # the label covers Qt's own text (a style rule did not hide it under the add-on's style sheet)
        pane = style.tokens()["pane"]
        self.setStyleSheet("QLabel#SWStatusMessage { color: %s; background: %s; padding-left: %dpx; }"
                           % (style.tokens()["text"], pane if len(pane) == 7 else "#262626", STATUS_LEFT))
        bar.messageChanged.connect(self._show)
        bar.installEventFilter(self)
        self._show(bar.currentMessage())

    def _show(self, text):
        self.setText(text or "")
        self._place()

    def _place(self):
        right = self.bar.width()
        for child in self.bar.children():
            if isinstance(child, QtWidgets.QWidget) and child is not self and child.isVisible() \
                    and child.width() > 0 and child.x() > STATUS_LEFT:
                right = min(right, child.x())
        self.setGeometry(0, 1, max(0, right - 6), self.bar.height() - 1)
        self.setVisible(bool(self.text()))
        self.raise_()

    def eventFilter(self, obj, event):
        if isinstance(event, QtCore.QEvent) and event.type() in (QtCore.QEvent.Resize, QtCore.QEvent.LayoutRequest):
            self._place()
        return False


def _status_message(bar):
    if _state.get("status") is None:
        _state["status"] = _StatusText(bar)
        bar.layout().setContentsMargins(0, 0, 10, 0)     # the last widget clear of the right corner


def install(shell):
    """Called by the shell once its title row exists (macOS, system frame kept)."""
    if not wanted() or _state["filter"] is not None:
        return False
    _state["shell"] = shell
    if _state.pop("centre_once", False) and shell.window.isVisible():
        # the window showed before the shell was ready, and FreeCAD put back the last session's place then
        QtCore.QTimer.singleShot(0, lambda w=shell.window: centre(w))
    try:
        # The document area's scroll bars could show and hide in turn for ever (each pass resizing the 3D view's
        # framebuffer): the window hung with a menu of the Mac's menu bar open. Documents fill the area, so
        # the bars are never needed.
        mdi = shell.window.findChild(QtWidgets.QMdiArea)
        if mdi is not None:
            mdi.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
            mdi.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
    except Exception as error:
        _fw_log("macwindow.py:mdi-bars", error)
    try:
        if glass_sidebar_wanted() and _state.get("sidebar") is None:
            _state["sidebar"] = _Sidebar(shell)
    except Exception as error:
        _fw_log("macwindow.py:glass-sidebar", error)
    try:
        _status_message(shell.window.statusBar())
    except Exception as error:
        _fw_log("macwindow.py:status-message", error)
    watch = _Watch(shell.window)
    shell.window.installEventFilter(watch)
    _state["filter"] = watch
    try:
        shell.frame.enable_caption()        # drag the window by the title row's blank space
    except Exception as error:
        _fw_log("macwindow.py:caption", error)
    return apply(shell.window)
