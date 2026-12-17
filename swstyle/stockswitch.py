# SPDX-License-Identifier: LGPL-2.1-or-later
"""Options > General > Switch to Stock FreeCAD (stockswitch-050).

Turns the interface add-on off from the next start the same way FreeCAD's Addon Manager does: an
ADDON_DISABLED file in the add-on's own folder, which FreeCAD's start-up skips. Nothing is deleted:
documents, FreeCAD's settings and the add-on's own settings all stay, so turning it on again (Addon
Manager > Enable, or removing that file) brings everything back as it was. The look's settings and
toolbars already go back to stock FreeCAD at every close (stockrestore._at_quit).
"""

import os
import re

from .i18n import tr

MARKER = "ADDON_DISABLED"
# the Addon Manager's own wording for the file (Addon.disable())
MARKER_TEXT = ("The existence of this file prevents FreeCAD from loading this Addon. "
               "To re-enable, delete this file.\n")
TITLE = "Switch to Stock FreeCAD"


def addon_root():
    """The add-on's folder (the one holding InitGui.py and package.xml)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def addon_name(root=None):
    """The name the Addon Manager lists the add-on under (package.xml's <name>); "" without package.xml
    (a tree loaded with -M, which the Addon Manager does not list)."""
    root = root or addon_root()
    try:
        with open(os.path.join(root, "package.xml"), encoding="utf-8") as f:
            m = re.search(r"<name>\s*([^<]+?)\s*</name>", f.read())
        if m:
            return m.group(1)
    except OSError:
        pass
    return ""


def marker_path(root=None):
    return os.path.join(root or addon_root(), MARKER)


def is_pending(root=None):
    """True when the add-on is already set to stay off from the next start."""
    return os.path.exists(marker_path(root))


def disable(root=None):
    """Writes the Addon Manager's ADDON_DISABLED file. Returns its path."""
    path = marker_path(root)
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(MARKER_TEXT)
    return path


def keep_on(root=None):
    """Takes the file away again (before the restart). Returns True when the add-on stays on."""
    path = marker_path(root)
    if os.path.isfile(path):
        os.remove(path)
    return not os.path.exists(path)


def how_to_turn_on(root=None):
    root = root or addon_root()
    name = addon_name(root)
    if not name:
        return tr("To turn it on again, delete the file %s in:\n%s\nthen restart FreeCAD.") % (MARKER, root)
    return tr("To turn it on again, open Tools > Addon manager in FreeCAD, select \"%s\" and click Enable, "
              "then restart FreeCAD.\nOr delete the file %s in:\n%s") % (name, MARKER, root)


# ------------------------------------------------------------------ Qt part
def _box(parent, text, info, buttons, default=0, icon=None):
    """Index of the button clicked (-1 for the window's close button)."""
    from PySide import QtCore, QtWidgets
    box = QtWidgets.QMessageBox(parent)
    box.setWindowTitle(tr(TITLE))
    box.setIcon(icon if icon is not None else QtWidgets.QMessageBox.Question)
    box.setText(text)
    box.setInformativeText(info)
    box.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
    made = [box.addButton(label, role) for label, role in buttons]
    box.setDefaultButton(made[default])
    box.exec_() if hasattr(box, "exec_") else box.exec()
    clicked = box.clickedButton()
    return made.index(clicked) if clicked in made else -1


def _warn(parent, text, error):
    from PySide import QtWidgets
    _box(parent, text, str(error), [(tr("OK"), QtWidgets.QMessageBox.AcceptRole)],
         icon=QtWidgets.QMessageBox.Warning)


def restart(options=None):
    """Closes the Options box (keeping its changes, as OK does), then closes FreeCAD (which asks to save
    changed documents) and starts it again with the same command line, as the Addon Manager does."""
    from PySide import QtCore, QtWidgets
    import FreeCADGui as Gui
    if options is not None and options is not Gui.getMainWindow():
        try:
            if options.objectName() == "SWAddIns":
                # Restart must never load other workbenches or apply unchecked edits.
                options.reject()
            else:
                options.accept()
        except Exception:
            try:
                options.close()
            except Exception:
                pass

    def go():
        app = QtWidgets.QApplication.instance()
        args = list(app.arguments())[1:]
        if Gui.getMainWindow().close():
            QtCore.QProcess.startDetached(app.applicationFilePath(), args)
        else:
            import FreeCAD as App
            App.Console.PrintMessage("FreeCAD: restart cancelled; stock FreeCAD opens at the next start.\n")

    QtCore.QTimer.singleShot(200, go)


def run(parent=None):
    """The Options button."""
    from PySide import QtWidgets
    accept, reject = QtWidgets.QMessageBox.AcceptRole, QtWidgets.QMessageBox.RejectRole
    root = addon_root()
    if is_pending(root):
        pick = _box(parent, tr("FreeCAD's interface add-on is already set to stay off from the next start."),
                    tr("Restart now to open stock FreeCAD, or keep the add-on on.") + "\n\n" + how_to_turn_on(root),
                    [(tr("Restart Now"), accept), (tr("Keep Add-on On"), reject), (tr("Close"), reject)], default=0)
        if pick == 0:
            restart(parent)
        elif pick == 1:
            try:
                keep_on(root)
            except OSError as error:
                _warn(parent, tr("The add-on could not be kept on."), error)
        return
    pick = _box(parent, tr("Switch to stock FreeCAD?"),
                tr("FreeCAD's interface add-on is turned off from the next start, as the Addon Manager does. "
                   "Your files and settings are kept.") + "\n\n" + how_to_turn_on(root),
                [(tr("Switch and Restart Now"), accept), (tr("Switch at Next Start"), accept), (tr("Cancel"), reject)],
                default=2)
    if pick not in (0, 1):
        return
    try:
        disable(root)
    except OSError as error:
        _warn(parent, tr("The add-on could not be turned off."), error)
        return
    if pick == 0:
        restart(parent)
    else:
        try:
            import FreeCADGui as Gui
            Gui.getMainWindow().statusBar().showMessage(tr("Stock FreeCAD opens the next time FreeCAD starts."),
                                                        15000)
        except Exception:
            pass
