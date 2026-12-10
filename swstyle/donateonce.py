# SPDX-License-Identifier: LGPL-2.1-or-later
"""A one-time thank-you note asking for a donation.

Shown once, a few seconds after the first start with this add-on, then never again
(BaseApp/Preferences/Mod/FreeWorks/DonateNoteShown).
"""

import FreeCAD

PREF_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
PREF_KEY = "DonateNoteShown"
DONATE_URL = "https://ko-fi.com/plasticbuild"
DELAY_MS = 8000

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


def show_note():
    """Mark the note as shown first, so it never repeats even if the dialog fails."""
    if already_shown():
        return False
    mark_shown()
    try:
        from PySide import QtCore, QtGui
        import FreeCADGui
        box = QtGui.QMessageBox(FreeCADGui.getMainWindow())
        box.setWindowTitle("Support this add-on")
        box.setTextFormat(QtCore.Qt.RichText)
        box.setText(TEXT)
        donate = box.addButton("Donate", QtGui.QMessageBox.AcceptRole)
        box.addButton("Close", QtGui.QMessageBox.RejectRole)
        box.exec_()
        if box.clickedButton() is donate:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(DONATE_URL))
    except Exception as err:
        FreeCAD.Console.PrintLog("FreeCAD: donation note not shown: %s\n" % err)
    return True


def install():
    if not FreeCAD.GuiUp or already_shown():
        return
    from PySide import QtCore
    QtCore.QTimer.singleShot(DELAY_MS, show_note)
