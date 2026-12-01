# SPDX-License-Identifier: LGPL-2.1-or-later
"""Every new window opens in the middle of the screen.

Dialogs and tool windows opened where Qt or FreeCAD put them: at their parent's corner, at the place a
setting kept from an earlier session, at the screen's top left. Each window (a dialog or a top-level window,
not the main window, menus, tooltips, pop-ups, sheets or the floating side pane) is moved to the centre of
the screen the main window is on as it is shown. Shown again after a minimize (a spontaneous show) it stays
where the user left it."""

from PySide import QtCore, QtGui, QtWidgets

from . import events

Qt = QtCore.Qt
KINDS = (Qt.Window, Qt.Dialog)          # not Sheet, Popup, Tool, ToolTip, SplashScreen, Drawer
SKIP = "swNoCentre"                     # a window that places itself (setProperty(SKIP, True))

_SEEN = set()


def _log(site, err):
    if site not in _SEEN:
        _SEEN.add(site)
        __import__("FreeCAD").Console.PrintLog("FreeCAD centrewin %s: %s\n" % (site, err))


def _screen():
    try:
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
        screen = mw.screen() if mw is not None else None
    except Exception:
        screen = None
    return screen or QtGui.QGuiApplication.primaryScreen()


def _shown(obj, event):
    try:
        if event.spontaneous() or not isinstance(obj, QtWidgets.QWidget) or not obj.isWindow():
            return False
        if obj.windowType() not in KINDS or obj.property(SKIP):
            return False
        if isinstance(obj, (QtWidgets.QMainWindow, QtWidgets.QDockWidget, QtWidgets.QMenu)):
            return False
        if obj.testAttribute(Qt.WA_DontShowOnScreen) or obj.testAttribute(Qt.WA_ShowWithoutActivating) or \
                obj.windowFlags() & (Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus) or \
                obj.isMaximized() or obj.isFullScreen():
            return False        # overlays and notices that place themselves; a full-screen window
        room = _screen().availableGeometry()
        frame = obj.frameGeometry()
        if frame.width() > room.width() or frame.height() > room.height():
            return False
        frame.moveCenter(room.center())
        obj.move(frame.topLeft())
    except Exception as error:
        _log("show", error)
    return False


def install():
    events.register("centrewin", (QtCore.QEvent.Show,), _shown)
