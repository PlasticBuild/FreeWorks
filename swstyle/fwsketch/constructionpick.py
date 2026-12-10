# SPDX-License-Identifier: LGPL-2.1-or-later
"""Construction Geometry with nothing picked (Sketcher/General FwConstructionNeedsPick, off by default).

In an open sketch, FreeCAD's Construction Geometry (Sketcher_ToggleConstruction) with nothing picked switches a
hidden creation mode that FreeWorks' own sketch tools (Line, Circle, Arc, ...) do not use, so the click showed
nothing at all. With the option on, that click says what to do first (status bar and a tip at the pointer: pick
the sketch entities, then click it), as FreeWorks does for every command that is not ready, and FreeCAD's mode is
left alone. With entities picked it toggles them as before. The toolbar button, the menus, the shortcut and
Gui.runCommand all come here (the command's actions and Gui.runCommand are hooked, as confirmdelete does)."""

import FreeCAD as App
import FreeCADGui as Gui

COMMAND = "Sketcher_ToggleConstruction"
KEY = "FwConstructionNeedsPick"
GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
TEXT = "Construction Geometry: pick the sketch entities to change first, then click it"
_passing = [False]
_state = {"told": 0, "hooked": 0}


def _log(site, err):
    try:
        App.Console.PrintLog("FreeCAD constructionpick %s: %s\n" % (site, err))
    except Exception:
        pass


def on():
    try:
        return App.ParamGet(GENERAL).GetBool(KEY, False)
    except Exception:
        return False


def _picked_in_sketch():
    """True: something of the sketch in edit is picked; False: nothing is; None: no sketch is open."""
    try:
        gdoc = Gui.ActiveDocument
        vp = gdoc.getInEdit() if gdoc else None
        sk = getattr(vp, "Object", None)
        if sk is None or not sk.isDerivedFrom("Sketcher::SketchObject"):
            return None
        for e in Gui.Selection.getSelectionEx(sk.Document.Name):
            if e.Object is sk and e.SubElementNames:
                return True
        return False
    except Exception as err:
        _log("picked", err)
        return None


def tell():
    """Say what to do first: the status bar, and a tip where the pointer is."""
    _state["told"] += 1
    try:
        Gui.getMainWindow().statusBar().showMessage(TEXT, 6000)
    except Exception as err:
        _log("status", err)
    try:
        from PySide import QtGui, QtWidgets
        QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), TEXT)
    except Exception as err:
        _log("tip", err)


def _held():
    """True when the click was answered here (option on, sketch open, nothing picked)."""
    return on() and _picked_in_sketch() is False


def _trigger(checked=False):
    if _held():
        tell()
        return
    _passing[0] = True
    try:
        Gui.runCommand(COMMAND, 0)
    finally:
        _passing[0] = False


def _hook_actions():
    try:
        cmd = Gui.Command.get(COMMAND)
        actions = cmd.getAction() if cmd is not None else []
    except Exception:
        actions = []
    for action in actions or []:
        if action is None or action.property("swstyle_construction_pick"):
            continue
        try:
            action.triggered.disconnect()
        except Exception as err:
            _log("disconnect", err)
            continue
        action.setProperty("swstyle_construction_pick", True)
        action.triggered.connect(_trigger)
        _state["hooked"] += 1


def install():
    if not hasattr(Gui.runCommand, "swstyle_construction_original"):
        original = Gui.runCommand

        def run_command(name, *args, **kw):
            if name == COMMAND and not _passing[0] and _held():
                tell()
                return None
            return original(name, *args, **kw)
        run_command.swstyle_construction_original = original
        Gui.runCommand = run_command
    _hook_actions()
    if not _state.get("watching"):
        try:
            Gui.getMainWindow().workbenchActivated.connect(lambda *_a: _hook_actions())
            _state["watching"] = True
        except Exception as err:
            _log("watch", err)
