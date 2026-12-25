# SPDX-License-Identifier: LGPL-2.1-or-later
"""The progress bar in the status bar, drawn at most four times a second.

FreeCAD shows, moves and hides this bar for every feature and every boolean of a rebuild, and each time the whole
window was put together again on the screen. A rebuild could spend a third to half of its time on that. Now the bar
is drawn at once when a rebuild starts, and after that at most every 250 ms. Nothing else about it changes: FreeCAD
still looks at the keyboard at the same moments, so Esc stops a rebuild as before.

Switch: Mod/FreeWorks CalmProgressBar (default on); FW_CALM_BAR=0/1 wins. Read once, when FreeCAD starts.
"""
import os
import time

import FreeCAD as App
from PySide import QtCore, QtWidgets

EVERY = 0.25    # seconds
_calm = []


def _wanted():
    flag = os.environ.get("FW_CALM_BAR")
    if flag in ("0", "1"):
        return flag == "1"
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("CalmProgressBar", True)


def _reading_a_part():
    """While the tree of a .SLDPRT is being built, rebuild_api keeps the bar still (window-open)."""
    from . import rollbackhold
    return bool(getattr(rollbackhold, "building", None))


class _Calm(QtCore.QObject):
    def __init__(self, bar):
        super().__init__(bar)
        self.bar = bar
        self.drawn = 0.0
        self.away = 0               # ticks in a row without the bar
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(int(1000 * EVERY))
        self.timer.timeout.connect(self.tick)
        bar.installEventFilter(self)

    def eventFilter(self, _bar, event):
        kind = event.type()
        if kind == QtCore.QEvent.Type.Paint:
            self.drawn = time.monotonic()
            self.bar.setUpdatesEnabled(False)       # this one is still drawn
        elif kind == QtCore.QEvent.Type.Show:
            self.bar.setUpdatesEnabled(time.monotonic() - self.drawn >= EVERY and not _reading_a_part())
            self.away = 0
            if not self.timer.isActive():
                self.timer.start()
        return False

    def tick(self):
        """A long step: the bar stays there, and only the timer lets it draw again."""
        if self.bar.isVisible():
            self.away = 0
            self.bar.setUpdatesEnabled(not _reading_a_part())
        else:
            self.away += 1
            if self.away > 3 and not _reading_a_part():
                self.timer.stop()
                self.bar.setUpdatesEnabled(True)

    def remove(self):
        self.timer.stop()
        self.bar.removeEventFilter(self)
        self.bar.setUpdatesEnabled(True)


def install():
    """Once, when the main window is there."""
    if _calm or not _wanted():
        return
    import FreeCADGui as Gui
    for bar in Gui.getMainWindow().statusBar().findChildren(QtWidgets.QProgressBar):
        _calm.append(_Calm(bar))


def remove():
    """FreeCAD's own way of drawing, for a comparison in the same window."""
    while _calm:
        _calm.pop().remove()
