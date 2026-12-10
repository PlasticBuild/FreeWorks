# SPDX-License-Identifier: LGPL-2.1-or-later
"""A one-time thank-you note asking for a donation.

Shown once, a few seconds after the first start with this add-on and only after the Welcome dialog
(and any other modal dialog) has closed, then never again. It is not modal: the window stays usable
(BaseApp/Preferences/Mod/FreeWorks/DonateNoteShown).
"""

import FreeCAD

PREF_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
PREF_KEY = "DonateNoteShown"
DONATE_URL = "https://ko-fi.com/plasticbuild"
DELAY_MS = 8000         # after start-up (the Welcome opens at 2.5 s)
POLL_MS = 2000          # while the Welcome or a modal dialog is open
AFTER_WELCOME_MS = 4000 # after it closed

TEXT = (
    "<p><b>Thank you for trying this add-on!</b></p>"
    "<p>I build it on my own time and with my own money. If it helps you, "
    "any donation, however small, is really appreciated and keeps the work going.</p>"
    "<p>This message is shown only once.</p>"
)


def _params():
    return FreeCAD.ParamGet(PREF_GROUP)


def already_shown():
    return _params().GetBool(PREF_KEY, False)


def mark_shown():
    _params().SetBool(PREF_KEY, True)


def welcome_open():
    """True while the Welcome dialog is on screen (the note waits for it to close)."""
    try:
        from . import welcome
        from .widgets import alive
        box = welcome._open[0] if welcome._open else None
        return box is not None and alive(box) and box.isVisible()
    except Exception:
        return False


def busy():
    """True while the Welcome or any modal dialog (first-start settings, a file dialog) is open."""
    if welcome_open():
        return True
    try:
        from PySide import QtWidgets
        return QtWidgets.QApplication.activeModalWidget() is not None
    except Exception:
        return False


_note = []          # keeps the open note alive (it is not modal, nothing else holds it)


def show_note():
    """Shows the note, not modal, so the rest of the window stays usable. Marked as shown first, so it never
    repeats even if the dialog fails."""
    if already_shown():
        return False
    mark_shown()
    try:
        from PySide import QtCore, QtGui
        import FreeCADGui
        try:
            from PySide import QtWidgets
            MessageBox = QtWidgets.QMessageBox
        except ImportError:
            MessageBox = QtGui.QMessageBox
        box = MessageBox(FreeCADGui.getMainWindow())
        box.setObjectName("FWDonateNote")
        box.setWindowTitle("Support this add-on")
        box.setTextFormat(QtCore.Qt.RichText)
        box.setText(TEXT)
        donate = box.addButton("Donate", MessageBox.AcceptRole)
        box.addButton("Close", MessageBox.RejectRole)
        box.setWindowModality(QtCore.Qt.NonModal)
        box.setModal(False)
        box.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)

        def clicked(button):
            if button is donate:
                QtGui.QDesktopServices.openUrl(QtCore.QUrl(DONATE_URL))
            _note[:] = []
        box.buttonClicked.connect(clicked)
        _note[:] = [box]
        box.show()
    except Exception as err:
        FreeCAD.Console.PrintLog("FreeCAD: donation note not shown: %s\n" % err)
    return True


def _try_show(after_busy=False):
    """Shows the note once nothing else is open. While the Welcome or a modal dialog is open it checks again
    every POLL_MS, and once that closed it waits AFTER_WELCOME_MS more."""
    from PySide import QtCore
    if already_shown():
        return
    if busy():
        QtCore.QTimer.singleShot(POLL_MS, lambda: _try_show(True))
    elif after_busy:
        QtCore.QTimer.singleShot(AFTER_WELCOME_MS, lambda: _try_show(False))
    else:
        show_note()


def install():
    if not FreeCAD.GuiUp or already_shown():
        return
    from PySide import QtCore
    QtCore.QTimer.singleShot(DELAY_MS, lambda: _try_show(False))
