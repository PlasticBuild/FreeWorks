# SPDX-License-Identifier: LGPL-2.1-or-later
"""A counter that moves whenever what the view draws could have changed.

The floor reflection and the floor shadow poll the document twice a second. Each poll walked every
object (bounding boxes, scene searches, shape hashes): with 200 parts that was about a quarter of a
core while nothing happened. They now ask generation() first and do the walk only when it moved
(or every FULL_MS anyway, so a change no observer reports is still picked up).

The counter moves on any object created, deleted or recomputed, on a change to a property that
places or shows a shape, on undo, redo, document open/close/switch and edit start/end.
"""
import time

import FreeCAD as App

FULL_MS = 4000
# properties that move, reshape or show/hide what is drawn (document and view provider side)
WATCHED = frozenset(("Shape", "Placement", "Visibility", "Group", "Tip", "BaseFeature", "LinkedObject",
                     "ElementList", "PlacementList", "ScaleList", "VisibilityList", "Scale",
                     "DisplayMode", "ShapeAppearance", "ShapeColor", "DiffuseColor", "Transparency",
                     "ShowInTree", "Selectable", "SelectionStyle", "OnTopWhenSelected"))
_s = {"gen": 0, "installed": False, "app": None, "gui": None}


def bump(*_args):
    _s["gen"] += 1


def forget_places(doc):
    """Part.getShape(assembly, path) works the places of the components out again. It keeps what it gave for a path
    until the assembly's Shape, Group or _GroupTouched changes, and a component that moves changes none of them."""
    asms = doc.findObjects("Assembly::AssemblyObject")
    if not asms:
        return False
    gdoc = None
    if App.GuiUp:
        import FreeCADGui as Gui
        gdoc = Gui.getDocument(doc.Name)
    saved = gdoc is not None and not gdoc.Modified
    for asm in asms:
        clean = "Touched" not in asm.State
        asm.touch("_GroupTouched")
        if clean:
            asm.purgeTouched()
    if saved and gdoc.Modified:
        gdoc.Modified = False
    return True


STILL_MS = 120
_MOVED = set()
MOVED = []          # called after components moved, once their new places can be read


def _moved(obj):
    """Something got a new place. A mate's preview and the solver move components without a rebuild: the blue of a
    picked face, the hover outline and what is measured stayed where the part had been. The places are worked out
    again once the parts stand still, not at each step of a drag."""
    if getattr(obj.Document, "Restoring", False):
        return      # a file being read has nothing kept yet, and touching it now would leave it marked as changed
    _s["moved"] = time.monotonic()
    name = obj.Document.Name
    if name in _MOVED or not App.GuiUp:
        return
    if not _MOVED:
        _wait_still()
    _MOVED.add(name)


def _wait_still():
    from PySide import QtCore
    QtCore.QTimer.singleShot(STILL_MS, _forget_moved)


def _forget_moved():
    from . import safetimer
    if time.monotonic() - _s["moved"] < STILL_MS / 1100.0 or safetimer.rebuilding():
        _wait_still()
        return
    names = list(_MOVED)
    _MOVED.clear()
    for name in names:
        doc = App.listDocuments().get(name)
        if doc is not None:
            try:
                if forget_places(doc):
                    bump()      # what was drawn with the old places is drawn again
                    for tell in list(MOVED):
                        tell()
            except Exception as error:
                App.Console.PrintLog("FreeCAD: scene stamp (places): %s\n" % error)


class _AppWatch:
    def slotChangedObject(self, obj, prop):
        if prop not in WATCHED:
            return
        bump()
        if prop == "Placement":
            _moved(obj)

    slotCreatedObject = slotDeletedObject = slotRecomputedDocument = bump
    slotUndoDocument = slotRedoDocument = bump
    def slotAbortTransaction(self, doc):
        """A command was cancelled: components it had moved are back. Part.getShape keeps the shapes it gave for an
        assembly's picks until the assembly's group changes, and gave them where the cancelled command had put them:
        a click lit the part up in the wrong place, and Measure read it there."""
        bump()
        forget_places(doc)

    slotCreatedDocument = slotDeletedDocument = slotActivateDocument = slotFinishRestoreDocument = bump


def _view_changed(vp, prop):
    if prop in WATCHED:
        bump()


class _GuiWatch:
    slotInEdit = slotResetEdit = slotActivatedObject = slotDeletedObject = slotCreatedObject = bump
    slotActivateDocument = bump


def install():
    if _s["installed"]:
        return
    _s["installed"] = True
    try:
        _s["app"] = _AppWatch()
        App.addDocumentObserver(_s["app"])
    except Exception as error:
        App.Console.PrintLog("FreeCAD: scene stamp (document): %s\n" % error)
        _s["app"] = None
    try:
        import FreeCADGui as Gui
        _s["gui"] = _GuiWatch()
        Gui.addDocumentObserver(_s["gui"])
        from . import viewwatch
        viewwatch.listen(_view_changed)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: scene stamp (view): %s\n" % error)
        _s["gui"] = None


def generation():
    """The counter, or None when the observers could not be added (then callers walk every time)."""
    install()
    if _s["app"] is None:
        return None
    return _s["gen"]


class Gate:
    """Tells a poller whether to do its full walk: when key (the counter plus what else it reads) moved,
    the first time, or when FULL_MS passed since the last full walk."""

    def __init__(self):
        self.key, self.at = object(), 0.0

    def due(self, extra=()):
        import time
        gen = generation()
        now = time.monotonic()
        key = (gen,) + tuple(extra)
        if gen is None or key != self.key or now - self.at >= FULL_MS / 1000.0:
            self.key, self.at = key, now
            return True
        return False

    def reset(self):
        self.key = object()
