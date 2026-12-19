# SPDX-License-Identifier: LGPL-2.1-or-later
"""speed-053u: a new feature's own rebuilds run without the event loop inside them.

FreeCAD runs the event loop inside every rebuild while Preferences > Document "CanAbortRecompute" is on (so Esc
can stop a long rebuild). Making an Extrude or Cut rebuilds the part twice before its PropertyManager shows, and
inside those rebuilds every FreeWorks timer, repaint and poll of the window ran too: on the cloud bench the
Extrude page came up ~0.3 s later than in stock FreeCAD (1.19 s vs 0.88 s; Cut 1.10 vs 0.75), and with the event
loop held for those two rebuilds it comes up as fast as stock (0.86 s).

quiet(name) holds it only while an Extrude, Cut, Revolve or Groove command runs (the click until its page is up),
on a body of at most 400 faces (r2), and only when the user's setting is on; the setting is put back the moment the command returns, also on an error, so
rebuilds from the page (Recompute on change, OK) and any other rebuild can still be stopped with Esc. The
setting is changed in memory only: FreeCAD writes user.cfg at exit, after it is back.
Mod/FreeWorks QuickFeatureRebuild (default on, read live) turns it off.
"""
import contextlib

import FreeCAD as App

SETTING = "QuickFeatureRebuild"
_DOC = "User parameter:BaseApp/Preferences/Document"
_KEY = "CanAbortRecompute"
_depth = [0]


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SETTING, True)
    except Exception:
        return True


COMMANDS = ("PartDesign_Pad", "PartDesign_Pocket", "PartDesign_Revolution", "PartDesign_Groove")
MAX_FACES = 400     # r2: the body the feature is added to; above this the first rebuild can be long


def applies(name):
    """r2 (review N1): only the sketch-profile features whose page the bench measured (Extrude, Cut, Revolve,
    Groove), and only on a body of at most MAX_FACES faces. Their two first rebuilds are short on such a body; a
    Fillet, Chamfer or Hole made with edges already picked, or any feature on a heavy body, can rebuild for seconds,
    and without the event loop Windows would mark the window "Not responding" where stock FreeCAD does not."""
    if name not in COMMANDS:
        return False
    return _faces() <= MAX_FACES


def _faces():
    """Faces of the active body's current result (its Tip), 0 when there is none; a big number when unreadable."""
    try:
        import FreeCADGui as Gui
        view = Gui.ActiveDocument.ActiveView if Gui.ActiveDocument is not None else None
        body = view.getActiveObject("pdbody") if view is not None and hasattr(view, "getActiveObject") else None
        if body is None:
            return 0
        tip = getattr(body, "Tip", None)
        shape = getattr(tip, "Shape", None) if tip is not None else None
        if shape is None or shape.isNull():
            return 0
        return shape.countElement("Face")
    except Exception:
        return 10 ** 9


@contextlib.contextmanager
def quiet(name):
    held = False
    group = None
    if _depth[0] == 0 and applies(name) and enabled():
        try:
            group = App.ParamGet(_DOC)
            if group.GetBool(_KEY, True):
                group.SetBool(_KEY, False)
                held = True
        except Exception:
            held = False
    _depth[0] += 1
    try:
        yield held
    finally:
        _depth[0] -= 1
        if held:
            try:
                group.SetBool(_KEY, True)
            except Exception as error:
                App.Console.PrintLog("FreeCAD quickrebuild: %s\n" % error)
