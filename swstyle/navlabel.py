# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mouse navigation beside document units, using the host's navigation choices."""

import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import style

Qt = QtCore.Qt
_STYLE_ACTION = "Indicator_NavigationSolidWorks"
_BRAND = re.compile("SolidWorks", re.IGNORECASE)
_OURS = "Default"


def _real_event(wrong):
    """The event Qt passed, when PySide handed over the stale wrapper of a Qt-owned layout item that
    Qt deleted without telling it (same address). None when it is anything else."""
    try:
        try:
            import shiboken6 as shiboken
        except ImportError:
            import shiboken2 as shiboken
        if not isinstance(wrong, QtWidgets.QLayoutItem) or isinstance(wrong, (QtCore.QObject, QtWidgets.QLayout)) \
                or not shiboken.isValid(wrong):
            return None
        # Qt passes event() only an event, so the item that wrapper stood for is gone. Dropping it also stops
        # Python from deleting that address again if the wrapper thought it owned the item.
        address = shiboken.getCppPointer(wrong)[0]
        shiboken.invalidate(wrong)
        return shiboken.wrapInstance(address, QtCore.QEvent)
    except Exception as error:
        _fw_log("navlabel.py:event", error)
        return None


def _drop_wrapper(obj):
    """Forget the wrapper made for this one call, so it cannot outlive the event Qt deletes."""
    try:
        try:
            import shiboken6 as shiboken
        except ImportError:
            import shiboken2 as shiboken
        shiboken.invalidate(obj)
    except Exception as error:
        _fw_log("navlabel.py:event", error)


def _startq():
    """startq-1217: the add-on's one queue for delayed calls (one timer, not one per call)."""
    from . import startq
    return startq


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _wording(item):
    count = 0
    for field in ("text", "toolTip", "statusTip", "whatsThis", "accessibleName", "accessibleDescription"):
        read = getattr(item, field, None)
        write = getattr(item, "set" + field[0].upper() + field[1:], None)
        if read and write:
            value = read()
            if value and _BRAND.search(value):
                write(_BRAND.sub(_OURS, value))
                count += 1
    return count


def relabel():
    """Keep native action data intact. Refresh each replacement menu independently."""
    try:
        mw = Gui.getMainWindow()
        if mw is None or QtCore.QCoreApplication.closingDown():
            return 0
        count = 0
        for source in mw.findChildren(QtWidgets.QWidget, "NavigationIndicator"):
            menu = source.menu() if hasattr(source, "menu") else None
            if menu is not None:
                for action in menu.actions():
                    if action.objectName() == _STYLE_ACTION:
                        count += _wording(action)
                if not menu.property("fwMouseLabels"):
                    menu.aboutToShow.connect(relabel)
                    menu.setProperty("fwMouseLabels", True)
            count += _wording(source)
        return count
    except Exception as error:
        _fw_log("navlabel.py:relabel", error)
        return 0


def install():
    try:
        for ms in (1500, 6000):
            _startq().later(ms, relabel)
    except Exception as error:
        _fw_log("navlabel.py:install", error)


def _context():
    prefs = App.ParamGet(style.VIEW)
    shared = prefs.GetBool("SameStyleForAllViews", True)
    view = getattr(Gui.ActiveDocument, "ActiveView", None)
    if shared:
        return True, None, prefs.GetString("NavigationStyle", "")
    if view is not None and hasattr(view, "getNavigationType") and hasattr(view, "setNavigationType"):
        return False, view, view.getNavigationType()
    return False, None, ""


def _choices():
    from .welcome import NAVIGATION
    return NAVIGATION


def _remember(value):
    """Only explicit global choices enter FreeWorks' existing user overrides."""
    if not value or App.ParamGet(style.VIEW).GetString("NavigationStyle", "") != value:
        return
    style.set_user_setting(style.VIEW, "String", "NavigationStyle", value, write=False)
    welcome = Gui.getMainWindow().findChild(QtWidgets.QComboBox, "SWWelcomeNavigation")
    if welcome is not None:
        index = welcome.findData(value)
        if index >= 0 and index != welcome.currentIndex():
            welcome.setCurrentIndex(index)  # Welcome applies only on user activation.


class MouseButton(QtWidgets.QToolButton):
    """One icon slot regardless of style name, language or active view."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FWMouseNavigation")
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAccessibleName("Mouse navigation")
        self.setToolTip("Mouse navigation")
        self._native = None
        self._actions = []
        self._fallback = None
        self._popup = None
        self._icons = []
        self._released = False
        self.clicked.connect(self._open)
        self._mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
        if self._mdi is not None:
            self._mdi.subWindowActivated.connect(self._tip, Qt.QueuedConnection)
        self.retheme()

    def retheme(self):
        size = style.ui_scale()
        self.setFixedSize(round(29 * size), round(20 * size))
        self.update()

    def paintEvent(self, event):
        # Logical coordinates keep the wheel, seam and outline crisp at high DPI.
        p = QtGui.QPainter(self)
        try:
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.scale(self.width() / 29.0, self.height() / 20.0)
            t = style.T
            if self._popup is not None or self.isDown():
                p.fillRect(QtCore.QRectF(0, 0, 29, 20), t.down)
            elif self.underMouse():
                p.fillRect(QtCore.QRectF(0, 0, 29, 20), t.hover)
            p.setBrush(Qt.NoBrush)
            p.setPen(QtGui.QPen(t.text, 1.35))
            p.drawRoundedRect(QtCore.QRectF(4.75, 2.4, 11.5, 15.2), 5.5, 5.5)
            p.drawLine(QtCore.QLineF(5.1, 9.1, 15.9, 9.1))
            p.drawLine(QtCore.QLineF(10.5, 2.9, 10.5, 4.3))
            p.setPen(Qt.NoPen)
            p.setBrush(t.accent)
            p.drawRoundedRect(QtCore.QRectF(9.35, 4.45, 2.3, 3.6), 1.1, 1.1)
            p.setBrush(t.arrow)
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(19.5, 11.5),
                                          QtCore.QPointF(25.5, 11.5), QtCore.QPointF(22.5, 8)]))
        finally:
            p.end()

    def event(self, event):
        fresh = None
        if not isinstance(event, QtCore.QEvent):
            # navlabel-1217: PySide can hand event() the dead wrapper of a Qt-owned layout item that used
            # to live at this event's address. Drop that wrapper and wrap the address as the event it is.
            event = fresh = _real_event(event)
            if event is None:
                return False
        try:
            if event.type() in (QtCore.QEvent.Show, QtCore.QEvent.Enter, QtCore.QEvent.ToolTip):
                self._tip()
            return super().event(event)
        finally:
            if fresh is not None:
                _drop_wrapper(fresh)

    @QtCore.Slot()
    def _tip(self):
        if getattr(self, "_released", True) or QtCore.QCoreApplication.closingDown():
            return
        try:
            shared, view, value = _context()
            label = next((name for name, cls in _choices() if cls == value), "Custom")
            scope = "All views" if shared else "This view"
            text = "Mouse navigation · %s\n%s" % (label, scope)
            if not shared and view is None:
                text = "Mouse navigation\nActivate a 3D view to change navigation."
            if text != self.toolTip():
                self.setToolTip(text)
                self.setAccessibleDescription(text)
        except Exception as error:
            _fw_log("navlabel.py:tip", error)

    def _disconnect(self):
        for action in self._actions:
            try:
                action.triggered.disconnect(self._chosen)
            except (TypeError, RuntimeError):
                pass
        self._actions = []
        self._native = None

    def _menu(self, shared, view, value):
        # FreeCAD 26.3 registers its Tux indicator even while our shell hides it.
        # Use that exact menu, including native orbit choices and checked actions.
        source = Gui.getMainWindow().findChild(QtWidgets.QPushButton, "NavigationIndicator")
        menu = source.menu() if source is not None else None
        if menu is not None and value and value != "Undefined":
            actions = [a for a in menu.actions() if a.objectName().startswith("Indicator_Navigation")
                       and str(a.data()).startswith("Gui::")]
            if actions:
                relabel()
                if menu is not self._native or actions != self._actions:
                    self._disconnect()
                    self._native = menu
                    for action in actions:
                        action.triggered.connect(self._chosen)
                        self._actions.append(action)
                # Tux chooses colors using FreeCAD's stylesheet filename, which is
                # empty under our themes. Restore its own icons when the popup closes.
                tint = "light" if style.dark() else "dark"
                for action in actions:
                    key = action.objectName()[len("Indicator_"):]
                    resource = ":/icons/%s_%s.svg" % (key, tint)
                    if QtCore.QFile.exists(resource):
                        self._icons.append((action, action.icon()))
                        action.setIcon(QtGui.QIcon(resource))
                return menu
        self._disconnect()
        # Some distributions ship without Tux. Use the same list as Welcome.
        if self._fallback is None:
            self._fallback = QtWidgets.QMenu(self)
            self._fallback.setObjectName("FWNavigationChoices")
            for label, cls in _choices():
                action = self._fallback.addAction(label)
                action.setCheckable(True)
                action.setData(cls)
            self._fallback.triggered.connect(self._choose_fallback)
        self._fallback_context = (shared, view)
        for action in self._fallback.actions():
            action.setChecked(action.data() == value)
        return self._fallback

    @QtCore.Slot(bool)
    def _chosen(self, checked):
        try:
            action = self.sender()
            if self._released or not checked or action not in self._actions:
                return
            shared, _, value = _context()
            if shared and action.data() == value:
                _remember(value)
            self._tip()
        except Exception as error:
            _fw_log("navlabel.py:remember", error)

    def _choose_fallback(self, action):
        try:
            shared, view, _ = _context()
            was_shared, original = self._fallback_context
            if self._released or shared != was_shared or view is not original:
                return
            if shared:
                App.ParamGet(style.VIEW).SetString("NavigationStyle", action.data())
                _remember(action.data())
            elif view is not None:
                view.setNavigationType(action.data())
            self._tip()
        except Exception as error:
            self._message(error)

    def _message(self, error):
        _fw_log("navlabel.py:menu", error)
        Gui.getMainWindow().statusBar().showMessage("Mouse navigation is unavailable in this view.", 3500)

    def _open(self):
        if self._released or self._popup is not None:
            return
        try:
            shared, view, value = _context()
            if not shared and view is None:
                Gui.getMainWindow().statusBar().showMessage("Activate a 3D view to change mouse navigation.", 3500)
                return
            self._tip()
            menu = self._menu(shared, view, value)
            self._popup = menu
            menu.aboutToHide.connect(self._closed)
            menu.destroyed.connect(self._menu_gone)
            hint = menu.sizeHint()
            origin = self.mapToGlobal(QtCore.QPoint(0, 0))
            x, y = origin.x(), origin.y() - hint.height()
            screen = QtGui.QGuiApplication.screenAt(origin)
            if screen is not None:
                rect = screen.availableGeometry()
                x = max(rect.left(), min(x, rect.right() + 1 - hint.width()))
                y = max(rect.top(), y)
            menu.popup(QtCore.QPoint(x, y))
            self.update()
        except Exception as error:
            self._closed()
            self._message(error)

    def _menu_gone(self, *_):
        self._popup = None
        self._icons = []
        if not self._released and not QtCore.QCoreApplication.closingDown():
            self.update()

    def _closed(self):
        menu, self._popup = self._popup, None
        if menu is not None:
            try:
                menu.aboutToHide.disconnect(self._closed)
                menu.destroyed.disconnect(self._menu_gone)
            except (RuntimeError, TypeError):
                pass
        for action, icon in self._icons:
            try:
                action.setIcon(icon)
            except RuntimeError:
                pass
        self._icons = []
        self.update()

    def release_menu(self):
        self._released = True
        if self._mdi is not None:
            try:
                self._mdi.subWindowActivated.disconnect(self._tip)
            except (RuntimeError, TypeError):
                pass
            self._mdi = None
        if self._popup is not None:
            try:
                self._popup.hide()
            except RuntimeError:
                pass
        self._closed()
        self._disconnect()
