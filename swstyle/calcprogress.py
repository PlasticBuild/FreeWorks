# SPDX-License-Identifier: LGPL-2.1-or-later
"""Progress with Cancel for a calculation that can take long (Thickness Analysis, Undercut Analysis).

The calculation stays in the main thread, because FreeCAD's shapes must not be used from a second one. It
calls tick() between its small steps: nothing shows while it is quick; after a second a window tells how far
it is, and Cancel (or Esc) there stops it at the next step. While the window is up it takes all clicks and
keys, so the part cannot be edited or closed under the calculation."""
import time

from PySide import QtCore, QtWidgets

import FreeCADGui as Gui

from . import teardown

WAIT = 1.0          # seconds before the window shows
BEAT = 0.05         # seconds between two looks at the window
_running = []


class Cancelled(BaseException):
    """The user pressed Cancel, or the page is gone. Not an Exception, so that no "except Exception" in a
    measurement takes it for a step that failed and goes on with the next one."""


def running():
    """A calculation is under way: a page must not start another one from an event in between."""
    return bool(_running)


def stopped(window, hint=""):
    """After Cancel: an empty table in the tool's window (evaluate.ReportWindow) and how to go on."""
    if teardown.alive(window.summary):
        window.set_rows([])
        window.summary.setText("The calculation was canceled. Click Calculate to start it again." + hint)


class Progress:
    """with Progress("Thickness Analysis", "Measuring face %d of %d", 70, widget) as p: p.tick() ... p.done()
    widget: a part of the page the result goes to; once that is gone the calculation stops too."""

    def __init__(self, title, text, total, widget=None):
        self.title, self.text, self.total, self.at = title, text, max(1, int(total)), 0
        self.widget = widget
        self.box = None
        self.start = self.last = time.monotonic()

    def __enter__(self):
        _running.append(self)
        return self

    def __exit__(self, *_error):
        _running.remove(self)
        box, self.box = self.box, None
        if box is not None and teardown.alive(box):
            box.hide()
            box.deleteLater()
        return False

    def done(self):
        """One more of the total is finished."""
        self.at += 1

    def tick(self):
        """Between two steps: shows how far it is and raises Cancelled once Cancel was pressed."""
        now = time.monotonic()
        if now - self.last < BEAT or (self.box is None and now - self.start < WAIT):
            return
        if self.box is None:
            self._show()
        self.box.setLabelText(self.text % (min(self.at + 1, self.total), self.total))
        self.box.setValue(min(self.at, self.total))     # a modal box looks at the clicks and keys in here
        QtWidgets.QApplication.processEvents()
        if teardown.closing() or not teardown.alive(self.box) or self.box.wasCanceled():
            raise Cancelled()
        if self.widget is not None and not teardown.alive(self.widget):
            raise Cancelled()
        self.last = time.monotonic()

    def _show(self):
        box = self.box = QtWidgets.QProgressDialog(self.text % (1, self.total), "Cancel", 0, self.total, Gui.getMainWindow())
        box.setObjectName("SWCalcProgress")
        box.setWindowTitle(self.title)
        box.setWindowModality(QtCore.Qt.WindowModal)
        box.setAutoClose(False)
        box.setAutoReset(False)
        box.setMinimumDuration(0)
        box.setMinimumWidth(360)
        box.show()
