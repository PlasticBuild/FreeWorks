# SPDX-License-Identifier: LGPL-2.1-or-later
"""A one-time thank-you note asking for a donation.

Shown once on the idle start screen, outside documents and other dialogs
(BaseApp/Preferences/Mod/FreeWorks/DonateNoteShown).
"""

import FreeCAD

PREF_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
PREF_KEY = "DonateNoteShown"
DONATE_URL = "https://ko-fi.com/plasticbuild"
DELAY_MS = 8000
POLL_MS = 2000
AFTER_WELCOME_MS = 4000
_pending = False
_note = []

TEXT = (
    "<p><b>Thank you for trying this add-on!</b></p>"
    "<p>I build it on my own time and with my own money. If it helps you, "
    "any donation, however small, is really appreciated and keeps the work going.</p>"
    "<p>This message is shown only once.</p>"
)


def _startq():
    """startq-1217: the add-on's one queue for delayed calls (one timer, not one per call)."""
    from . import startq
    return startq


def _params():
    return FreeCAD.ParamGet(PREF_GROUP)


def already_shown():
    return _params().GetBool(PREF_KEY, False)


def mark_shown():
    _params().SetBool(PREF_KEY, True)


def _welcome_open():
    """Welcome is modeless, so activeModalWidget alone cannot detect it."""
    import sys
    welcome = sys.modules.get(__package__ + ".welcome")
    boxes = getattr(welcome, "_open", ())
    if not boxes:
        return False
    try:
        return boxes[0] is not None and boxes[0].isVisible()
    except (RuntimeError, ReferenceError):
        return False


def show_note():
    """Show a modeless note and release it on every close path."""
    if already_shown():
        return False
    mark_shown()
    try:
        from PySide import QtCore, QtGui, QtWidgets
        import FreeCADGui
        box = QtWidgets.QMessageBox(FreeCADGui.getMainWindow())
        box.setObjectName("FWDonateNote")
        box.setWindowTitle("Support this add-on")
        box.setTextFormat(QtCore.Qt.RichText)
        box.setText(TEXT)
        donate = box.addButton("Donate", QtWidgets.QMessageBox.AcceptRole)
        close = box.addButton("Close", QtWidgets.QMessageBox.RejectRole)
        box.setDefaultButton(close)
        box.setEscapeButton(close)
        box.setWindowModality(QtCore.Qt.NonModal)
        box.setModal(False)
        box.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
        box.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)

        def clicked(button):
            if button is donate:
                QtGui.QDesktopServices.openUrl(QtCore.QUrl(DONATE_URL))

        box.buttonClicked.connect(clicked)
        box.finished.connect(lambda *_: _note.clear())
        _note[:] = [box]
        box.show()
    except Exception as err:
        _note.clear()
        FreeCAD.Console.PrintLog("FreeCAD: donation note not shown: %s\n" % err)
    return True


def _idle(main, app):
    """Keep the first-run prompt out of editing, other dialogs and background windows."""
    from PySide import QtWidgets
    if (not main or app.activeWindow() is not main or not main.isVisible() or main.isMinimized()
            or app.activeModalWidget() or app.activePopupWidget() or FreeCAD.listDocuments()):
        return False
    widget = app.focusWidget()
    while widget is not None:
        if isinstance(widget, (QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox,
                               QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit, QtWidgets.QComboBox)):
            return False
        widget = widget.parentWidget()
    return not (app.mouseButtons() or app.keyboardModifiers())


def _try_note(after_busy=False):
    global _pending
    _pending = False
    from PySide import QtCore, QtWidgets
    if QtCore.QCoreApplication.closingDown() or already_shown():
        return
    import FreeCADGui
    main = FreeCADGui.getMainWindow()
    if not main:
        return
    if _welcome_open() or not _idle(main, QtWidgets.QApplication):
        _schedule(POLL_MS, True)
    elif after_busy:
        _schedule(AFTER_WELCOME_MS, False)
    else:
        show_note()


def _schedule(delay, after_busy):
    global _pending
    if _pending or not FreeCAD.GuiUp or already_shown():
        return
    from PySide import QtCore
    _pending = True
    _startq().later(delay, lambda: _try_note(after_busy))


def install():
    _schedule(DELAY_MS, False)
