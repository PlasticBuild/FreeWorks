# SPDX-License-Identifier: LGPL-2.1-or-later
# FreeCAD runs this file with exec(), so all logic lives in the swstyle package.
try:        # updater053: a freshly updated copy counts its GUI starts until one comes up (fwupdate_boot)
    import fwupdate_boot as _fw_boot
    _fw_boot.gui_starting()
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: update start mark: %s\n" % _fw_err)

import swstyle.startup

swstyle.startup.init()

try:
    _fw_boot.gui_started()
    _fw_boot.mark_running(True)         # r3: an update is not put in place under this window by another FreeCAD
    from PySide import QtWidgets as _fw_qtw
    _fw_qtw.QApplication.instance().aboutToQuit.connect(lambda _b=_fw_boot: _b.mark_running(False))   # r9: bound now; InitGui's globals are gone by quit time
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: update start mark: %s\n" % _fw_err)

try:
    import swstyle.selfupdate
    swstyle.selfupdate.install()
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: update check not started: %s\n" % _fw_err)

try:
    import swstyle.donateonce
    swstyle.donateonce.install()
except Exception as _fw_err:
    import FreeCAD as _fw_app
    _fw_app.Console.PrintLog("FreeCAD: donation note not started: %s\n" % _fw_err)
