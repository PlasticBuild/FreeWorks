# SPDX-License-Identifier: LGPL-2.1-or-later
"""sketchextrude-050: Extruded Boss/Base on the context toolbar of a right-click inside a sketch (SolidWorks 2017+).

SolidWorks 2017 "has added a new Context Toolbar button when you are in the sketching environment": a right-click in
a sketch shows Extrude on the context toolbar at the top of the shortcut menu, so "you can simply right-click and
start an Extrude" without going to the CommandManager (Javelin/SOLIDWORKS blog, 2017).

FreeWorks before: inside a sketch the right-click row offered relations for the picked geometry only, and a
right-click on empty space showed FreeCAD's menu with no row at all.

Here, with the switch on, while a sketch is edited:
- a right-click on empty space shows a row with Extruded Boss/Base;
- a right-click on sketch geometry shows Extruded Boss/Base after the relation buttons;
- the button leaves the sketch the way Exit Sketch does (its changes kept), picks the sketch and starts Extruded
  Boss/Base on it, as SolidWorks does when Extrude is clicked in a sketch.
Only the right-click row: the bar that comes up on a plain pick is unchanged (the source names the right-click).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/SketchContextExtrude (bool). No restart.
Hook: contextbar.ContextBar.menu_shown asks entries() for the row.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

PARAM = "SketchContextExtrude"
KEY = "BossExtrude"
TRIES = 50                      # x 20 ms: how long to wait for the sketch to close


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def entries(shell, sketch):
    """The row's extra buttons for a right-click in the sketch being edited (a list, maybe empty)."""
    if not enabled() or sketch is None:
        return []
    try:
        from . import contextbar
        binding = shell.binding(KEY)
        icon = binding.icon()
        label = binding.cmd.label
        tip = contextbar._tip(label, "Exit %s and extrude it" % sketch.Label)
        return [contextbar.Entry(KEY, label, icon, tip, lambda shell=shell, sketch=sketch: extrude(shell, sketch))]
    except Exception as _fw_err:
        _fw_log("sketchextrude.py:entries", _fw_err)
        return []


def _in_edit(sketch):
    try:
        gdoc = Gui.getDocument(sketch.Document.Name)
        vp = gdoc.getInEdit() if gdoc is not None else None
        return vp is not None and getattr(vp, "Object", None) is sketch
    except Exception:
        return False


def extrude(shell, sketch):
    """Leave the sketch (as Exit Sketch), pick it and start Extruded Boss/Base on it."""
    try:
        from . import contextbar
        contextbar.run_key(shell, "ExitSketch")
    except Exception as _fw_err:
        _fw_log("sketchextrude.py:exit", _fw_err)
    _start_when_closed(shell, sketch, 0)


def _start_when_closed(shell, sketch, tries):
    if _in_edit(sketch):
        if tries < TRIES:
            QtCore.QTimer.singleShot(20, lambda: _start_when_closed(shell, sketch, tries + 1))
        else:
            _fw_log("sketchextrude.py:still-open", sketch.Name)
        return
    try:
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(sketch.Document.Name, sketch.Name)
        from . import contextbar
        contextbar.run_key(shell, KEY)
    except Exception as _fw_err:
        _fw_log("sketchextrude.py:start", _fw_err)
