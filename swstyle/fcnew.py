# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD is newer than the newest one this FreeWorks was tested with: said once for each FreeCAD version, in a window that
holds nothing up, and always in Help > About.

It goes quiet for a version as soon as that version stands in fcupdate.TESTED. What is known not to be safe on a version
stands in fcupdate.KNOWN until it is cured; the window names it, with what fcupdate and fcprobe found out themselves."""
import html
import os
import re

import FreeCAD as App

from . import fcupdate

TOLD = "NewerFreeCADTold"       # the FreeCAD versions it was shown for
WAIT = 12000                    # ms after the start: the window is up and the last files are open
MOST = 20
_open = []


def _numbers(version):
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def tested():
    """The newest FreeCAD version we tested."""
    return max(fcupdate.TESTED, key=_numbers)


def newer():
    """True when the FreeCAD in use is newer than every one we tested."""
    return _numbers(fcupdate.freecad_version()) > _numbers(tested())


def known():
    """What is known not to be safe on the FreeCAD in use: the entries for 27.1.2, for 27.1 and for 27."""
    parts = fcupdate.freecad_version().split(".")
    return [text for n in range(len(parts), 0, -1) for text in fcupdate.KNOWN.get(".".join(parts[:n]), ())]


def lines():
    """The points of the window. [] when the FreeCAD in use is not newer than those we tested."""
    if not newer():
        return []
    out = ["Not safe yet: %s" % text for text in known()]
    out.append("Save often. FreeCAD could close or stop answering where the two don't fit together yet.")
    out.append("Keep a copy of your files before you save them in this FreeCAD. An older FreeCAD may open them only for reading.")
    return out + [text for text in fcupdate.report() if not text.startswith(fcupdate.WAS_TESTED)]


def _params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def _told():
    return _params().GetString(TOLD, "").split()


def text():
    return "<p><b>FreeCAD %s is newer than the newest one FreeWorks was tested with (%s).</b></p>" \
           "<p>You can work with it. Until FreeWorks has been tested with it:</p><ul>%s</ul>" \
           "<p>Look for a newer FreeWorks from time to time. This is shown once. Help &gt; About always has it.</p>" % (
               fcupdate.freecad_version(), tested(), "".join("<li>%s</li>" % html.escape(line) for line in lines()))


def show():
    """The window. FreeCAD goes on behind it."""
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
    version = fcupdate.freecad_version()
    if version in _told() or not newer():
        return None
    box = QtWidgets.QMessageBox(Gui.getMainWindow())
    box.setObjectName("FreeWorksNewerFreeCAD")
    box.setWindowTitle("FreeWorks")
    box.setIcon(QtWidgets.QMessageBox.Information)
    box.setTextFormat(QtCore.Qt.RichText)
    box.setText(text())
    look = box.addButton("Check for Updates", QtWidgets.QMessageBox.ActionRole)
    box.setDefaultButton(box.addButton(QtWidgets.QMessageBox.Ok))
    box.setEscapeButton(QtWidgets.QMessageBox.Ok)
    box.setWindowModality(QtCore.Qt.NonModal)
    box.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)        # what is typed goes on where it was
    box.buttonClicked.connect(lambda button: _updates() if button is look else None)
    box.finished.connect(lambda _result: _open.clear())
    _open[:] = [box]
    box.show()
    _params().SetString(TOLD, " ".join((_told() + [version])[-MOST:]))
    return box


def _updates():
    from . import selfupdate
    selfupdate.show_dialog()


def install():
    """At the start of FreeCAD. Nothing on a FreeCAD we tested, or on one it was said for."""
    if not App.GuiUp or os.environ.get("FW_PROBE") or not newer() or fcupdate.freecad_version() in _told():
        return
    from . import selfupdate, startq
    startq.later(int(os.environ.get("FW_PROBE_WAIT", WAIT)), lambda: selfupdate._when_ready(show))
