# SPDX-License-Identifier: LGPL-2.1-or-later
"""The small window that shows how far the features of a part from another CAD program are, with a button to open the part
without them. Without it the FreeCAD window stood still for minutes, and nobody could tell whether anything was going on."""
import time

import FreeCAD as App

SHOW_AFTER = 3.0        # seconds: a part that opens sooner shows nothing
EVERY = 0.2             # seconds between two looks at the mouse and the keyboard
SLOW_AFTER = 90.0       # seconds: from here the window says how long it has been and what the button gives


def switched_on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ImportProgress", True)
    except Exception:
        return True


CURRENT = [None]        # the Wait of the part that is being opened
STOPPED = [False]       # the last part was asked for without its features


class Wait:
    """stopped: the person asked for the part without its features."""

    def __init__(self, name):
        self.name, self.total, self.stopped = name, 1, False
        self.began = self.looked = time.monotonic()
        self.window = self.watch = self.held = None
        self.now = ("", 0)

    def taken(self, now):
        """What the second line says: nothing for a quick part, then the time and what the button gives."""
        seconds = int(now - self.began)
        if seconds < SLOW_AFTER:
            return ""
        return ("%d min %02d s so far. This part is slow to build.\n"
                "You can open it without its features at any time (the button can take\n"
                "half a minute to act). It then has the saved shape as one plain body." % divmod(seconds, 60))

    def stage(self, text):
        """What comes before the features."""
        self.now = (text, 0)
        self.look(True)

    def step(self, label, number, total):
        """The feature with this name is next."""
        self.total = max(total, 1)
        self.now = ("Building the features: %s (%d of %d)" % (label, number, total), number - 1)
        self.look(True)
        if self.window is not None:
            self._hold()

    def look(self, force=False):
        """Draws the window and takes what was clicked. True once the person has asked to stop."""
        now = time.monotonic()
        if self.stopped or now - self.began < SHOW_AFTER or (not force and now - self.looked < EVERY):
            return self.stopped
        self.looked = now
        try:
            if self.window is None:
                self._show()
            self.text.setText(self.now[0])
            line = self.taken(now)
            self.note.setText(line)
            if self.note.isHidden() and line:
                self.note.setVisible(True)
                self.window.layout().activate()
                self.window.resize(self.window.width(), self.window.layout().sizeHint().height())
            self.bar.setRange(0, self.total)
            self.bar.setValue(self.now[1])
            from PySide import QtCore, QtWidgets
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ExcludeSocketNotifiers)
        except Exception as error:      # the main window was closed
            App.Console.PrintLog("FreeWorks import_wait: %s\n" % error)
            self.began = float("inf")
        self.looked = time.monotonic()
        return self.stopped

    def _show(self):
        from PySide import QtCore, QtWidgets
        import FreeCADGui as Gui
        window = QtWidgets.QDialog(Gui.getMainWindow(), QtCore.Qt.Dialog | QtCore.Qt.CustomizeWindowHint | QtCore.Qt.WindowTitleHint)
        window.setObjectName("FwImportWait")
        window.setWindowTitle("Opening %s" % self.name)
        window.setWindowModality(QtCore.Qt.ApplicationModal)
        self.text, self.bar = QtWidgets.QLabel(window), QtWidgets.QProgressBar(window)
        self.note = QtWidgets.QLabel(window)
        self.note.setVisible(False)
        self.bar.setTextVisible(False)
        button = QtWidgets.QPushButton("Open without features", window)
        button.setToolTip("Stop here and open the part as one plain body. It can take half a minute to act.")
        button.setAutoDefault(False)
        rows = QtWidgets.QVBoxLayout(window)
        rows.setContentsMargins(16, 14, 16, 14)
        rows.setSpacing(10)
        rows.addWidget(self.text)
        rows.addWidget(self.bar)
        rows.addWidget(self.note)
        rows.addWidget(button, 0, QtCore.Qt.AlignRight)
        window.setMinimumWidth(420)
        wait = self

        class Watch(QtCore.QObject):
            """FreeCAD throws away every click and key while it rebuilds or compares two shapes. This filter is asked before
            FreeCAD's own: the one put in last is, so a timer puts it in again and again."""

            def eventFilter(self, thing, event):
                kind = event.type()
                if thing is window and kind == QtCore.QEvent.Close:     # Alt+F4: FreeCAD must stay locked until the part is there
                    event.ignore()
                    wait.stop()
                    return True
                if kind in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride) and event.key() == QtCore.Qt.Key_Escape:
                    wait.stop()
                    return True
                # a real click comes to the window first, and FreeCAD would stop it there
                if kind in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease) and event.button() == QtCore.Qt.LeftButton \
                        and button.rect().contains(button.mapFromGlobal(event.globalPosition().toPoint())) \
                        and QtWidgets.QApplication.activeModalWidget() is window:
                    button.setDown(kind == QtCore.QEvent.MouseButtonPress)
                    if kind == QtCore.QEvent.MouseButtonRelease:
                        wait.stop()
                    return True
                return False

            def first(self):
                QtWidgets.QApplication.instance().installEventFilter(self)
        self.button, self.window, self.watch = button, window, Watch()
        self.watch.first()
        again = QtCore.QTimer(window)
        again.timeout.connect(self.watch.first)
        again.start(50)
        window.show()

    def _hold(self):
        """No event loop inside FreeCAD's own rebuilds, as in swstyle/quickrebuild.py: there every third click on the button
        got lost, because FreeCAD's progress bar takes the clicks while it runs. Put back in hide()."""
        if self.held is None:
            group = App.ParamGet("User parameter:BaseApp/Preferences/Document")
            if group.GetBool("CanAbortRecompute", True):
                group.SetBool("CanAbortRecompute", False)
                self.held = group

    def stop(self):
        self.stopped = True
        self.button.setEnabled(False)
        self.text.setText("Stopping...")

    def close(self):
        self.began = float("inf")       # what is still measured afterwards doesn't bring the window back
        self.hide()

    def hide(self):
        """Takes the window away until the next look."""
        if self.held is not None:
            self.held.SetBool("CanAbortRecompute", True)
            self.held = None
        if self.window is None:
            return
        try:
            from PySide import QtWidgets
            QtWidgets.QApplication.instance().removeEventFilter(self.watch)
            self.window.close()
            self.window.deleteLater()
        except Exception:
            pass
        self.window = self.watch = None


class opening:
    """with opening(name, on): a part is opened by itself in the window. Nothing in the console."""

    def __init__(self, name, on=True):
        self.wait = Wait(name) if on and App.GuiUp and CURRENT[0] is None and switched_on() else None

    def __enter__(self):
        STOPPED[0] = False
        if self.wait is not None:
            CURRENT[0] = self.wait
        return self.wait

    def __exit__(self, *_error):
        if self.wait is not None:
            CURRENT[0] = None
            STOPPED[0] = self.wait.stopped
            self.wait.close()


def aside():
    """Makes way for another window that asks for something."""
    if CURRENT[0] is not None:
        CURRENT[0].hide()


def asked():
    """True once the person has asked for the part without its features. For loops that wait for something else."""
    return CURRENT[0] is not None and CURRENT[0].look()


def done():
    """The part is there: before its notice comes up."""
    if CURRENT[0] is not None:
        CURRENT[0].close()


def stage(text):
    if CURRENT[0] is not None:
        CURRENT[0].stage(text)
