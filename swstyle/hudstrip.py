# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' heads-up Display Style and View Settings flyouts: a strip of icon buttons down from the
button, each named in its tooltip, the one in use pressed (the style the view is drawn in; the View
Settings that are on). They were text lists, and View Settings had no pictures at all.

View Settings has its name beside each button (SolidWorks 2024 live read, 11-20: icon and text rows);
Display Style stays icons only. A click on a button or its name runs it and closes the strip, as
SolidWorks does; Esc or a click outside closes it too. The heads-up Display Style button keeps showing the style in use (widgets.STYLE_BUTTONS).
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


from PySide import QtCore, QtWidgets

BUTTON = 26
MARGIN = 3
STRIPS = ("DisplayStyle", "ViewSettings")


class _Name(QtWidgets.QLabel):
    """A row's name: a click on it is a click on its button."""

    def __init__(self, button, parent):
        from .i18n import command_label
        super().__init__(command_label(button.binding.cmd), parent)
        self.button = button
        self.setObjectName("SWHudStripName_" + button.binding.cmd.key)
        self.setContentsMargins(4, 0, 8, 0)

    def mouseReleaseEvent(self, event):
        if self.rect().contains(event.pos()):
            self.button.binding.run()
            QtCore.QTimer.singleShot(0, self.button.parent().menu.close)


class Strip(QtWidgets.QWidget):
    def __init__(self, shell, keys, menu, named=False):
        super().__init__(menu)
        from .widgets import CommandButton
        self.setObjectName("SWHudStrip")
        self.menu = menu
        self.buttons = {}
        box = QtWidgets.QVBoxLayout(self)
        box.setContentsMargins(MARGIN, MARGIN, MARGIN, MARGIN)
        box.setSpacing(2)
        for key in keys:
            try:
                b = CommandButton(shell, key, None, "qat", self)
            except Exception as _fw_err:
                _fw_log("hudstrip.py:button", _fw_err)
                continue
            b.setObjectName("SWHudStrip_" + key)
            b.setFixedSize(BUTTON, BUTTON)
            b.binding.resolve()
            b.binding.update_state()
            from .i18n import command_label
            b.setToolTip(command_label(b.binding.cmd))
            b.installEventFilter(self)
            if named:
                row = QtWidgets.QHBoxLayout()
                row.setSpacing(0)
                row.addWidget(b)
                row.addWidget(_Name(b, self), 1)
                box.addLayout(row)
            else:
                box.addWidget(b)
            self.buttons[key] = b

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.MouseButtonRelease and watched.rect().contains(event.pos()):
            QtCore.QTimer.singleShot(0, self.menu.close)     # after the button has run
        return False


def fill_flyout(shell, menu, keys):
    # View Settings' strip (its keys hold Perspective) has names; Display Style's is icons only
    strip = Strip(shell, keys, menu, named="Perspective" in keys)
    act = QtWidgets.QWidgetAction(menu)
    act.setDefaultWidget(strip)
    menu.addAction(act)
    width = strip.sizeHint().width() + 2
    # as narrow as the strip, like SolidWorks' (FlyoutMenu sizes itself for text rows on show)
    menu._fit = lambda: (menu.setMinimumWidth(width), menu.setMaximumWidth(width))
    menu.setProperty("swHudStrip", True)
    menu.strip = strip
    return menu
