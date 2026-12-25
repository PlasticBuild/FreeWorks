# SPDX-License-Identifier: LGPL-2.1-or-later
"""Redo after an Undo that brought objects back.

FreeCAD 26.3 closes by itself, with whatever was not saved, after: Delete, Undo, Undo of the step that made the deleted
objects, any new step, Undo, Redo. Undo in a window keeps a list of the objects it brings back, for the next Redo in
that window to look at, and only that Redo empties it. The new step throws the objects away for good, and the Redo then
reads what is no longer there. FreeCAD without any add-on does it too.

So once an Undo has brought objects back in a file, its Redo runs in the document and not in the window. What the 3D
view shows is the same. A step never reaches into another file here: in 26.3 each file has steps of its own."""
import FreeCAD as App

# the windows whose Undo and Redo are the document's; a macro or a text document in front has steps of its own
VIEWS = ("View3DInventorPy", "MDIViewPagePy", "SheetViewPy")
_brought = set()    # documents an Undo in their window brought an object back in
_undoing = [None]   # the document while an Undo in its window runs
_watching = []


class _Watch:
    def slotCreatedObject(self, obj):
        if _undoing[0] is not None and obj.Document.Name == _undoing[0]:
            _brought.add(_undoing[0])

    def slotDeletedDocument(self, doc):
        _brought.discard(doc.Name)


def step(name, original):
    """original(), FreeCAD's own Std_Undo or Std_Redo in the window in front."""
    import FreeCADGui as Gui
    from . import fcprobe
    if fcprobe.cured("redo"):
        return original()
    if not _watching:
        _watching.append(_Watch())
        App.addDocumentObserver(_watching[0])
    window = Gui.activeDocument()
    doc = window.Document if window is not None else None
    if doc is None:
        return original()
    if name == "Std_Undo":
        _undoing[0] = doc.Name
        try:
            return original()
        finally:
            _undoing[0] = None
    front = Gui.getMainWindow().getActiveWindow()       # (activeView() stays the model's with a macro in front)
    view = type(front).__name__
    if doc.Name not in _brought or not doc.RedoCount or view not in VIEWS or not Gui.Command.get(name).isActive():
        return original()
    doc.redo()
    if view == "MDIViewPagePy":
        doc.recompute()                 # a drawing's window rebuilds after it
