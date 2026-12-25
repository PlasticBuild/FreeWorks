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

Below, for FreeCAD 27.1 and later: the event loop also stays out while an open feature shows a preview (install).
"""
import contextlib
import time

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


# ---- FreeCAD 27.1: an open cut must not stop FreeCAD for good ------------------------------------------
# FreeCAD draws the preview of the feature that is edited from its event loop. For a cut that is a shape operation (what is
# taken away). FreeCAD 27.1 turns the event loop between two features of a rebuild while it holds its progress lock, and such an
# operation, started there, waits for that lock for good. It happens without this add-on too: a Pocket is open, its depth changes
# and something else rebuilds before it. Our pages put FreeCAD's preview away, but only a moment after they open (pmpreview), and
# the page of a helical cut keeps it. So the event loop stays out of a rebuild while that preview is on. Esc does not stop those
# rebuilds; all others it does, as before. The user's own setting is back as soon as the rebuild is over.

LOCKED_SINCE = (27, 1)      # 26.3 finishes the same work
OPENING = 5.0               # seconds in which a page may still put the preview away, with one more waiting to be drawn
LOCK_CASE = "previewlock"   # fcprobe tries it on every FreeCAD we have not tested; when it is gone, this stays off


class _Hold:
    def __init__(self):
        self.names = set()      # documents that rebuild with the event loop out
        self.closed = False     # a page was closed just now: the preview it asked for last can still be waiting
        self.opened = 0.0       # when a page was opened last

    def slotBeforeRecomputeDocument(self, doc):
        try:
            if not self.names:
                if not (self.closed or _previewing(self.opened)) or not App.ParamGet(_DOC).GetBool(_KEY, True):
                    return
                App.ParamGet(_DOC).SetBool(_KEY, False)
            self.names.add(doc.Name)
        except Exception as error:
            App.Console.PrintLog("FreeCAD quickrebuild: %s\n" % error)

    def slotRecomputedDocument(self, doc):
        self._over(doc)

    def slotDeletedDocument(self, doc):
        self._over(doc)

    def _over(self, doc):
        if doc.Name in self.names:
            self.names.discard(doc.Name)
            if not self.names:
                App.ParamGet(_DOC).SetBool(_KEY, True)


class _Pages:
    def __init__(self, hold):
        self.hold = hold

    def slotInEdit(self, view):
        self.hold.opened = time.monotonic()

    def slotResetEdit(self, view):
        from PySide import QtCore
        self.hold.closed = True
        QtCore.QTimer.singleShot(0, self._passed)       # the event loop has come round: nothing waits any more

    def _passed(self):
        self.hold.closed = False


def _previewing(opened):
    """True while a feature is edited that FreeCAD draws a preview of, in any document, or did until a moment ago."""
    import FreeCADGui as Gui
    for name in App.listDocuments():
        try:
            view = Gui.getDocument(name).getInEdit()
            if view is not None and (view.isPreviewEnabled() or time.monotonic() - opened < OPENING):
                return True
        except Exception:       # a document without a window, or something without a preview (a sketch, an assembly)
            continue
    return False


_hold = []


def install():
    """At the start of FreeCAD, before rebuildstatus: its message says whether Esc works."""
    if _hold or tuple(int(x) for x in App.Version()[:2]) < LOCKED_SINCE:
        return
    from . import fcprobe
    if fcprobe.cured(LOCK_CASE):
        return
    import FreeCADGui as Gui
    hold = _Hold()
    _hold[:] = [hold, _Pages(hold)]
    App.addDocumentObserver(hold)
    Gui.addDocumentObserver(_hold[1])
