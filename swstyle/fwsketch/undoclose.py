"""Undo and Redo after a sketch is closed, the SolidWorks way (fix229).

Stock FreeCAD 1.1 rebuilds the part in an Undo step of its own when a sketch closes ("Sketch
recompute"). The first Undo after closing took only that rebuild: the part went back while the
sketch kept the change, and a second Undo was needed for the change itself (Reviewer, 11-20).
An Undo of a sketch step outside the sketch also left the part unbuilt. In SolidWorks one Undo
takes the change back and the part follows.

Here:
- The rebuild step travels with the step under it. An Undo that took "Sketch recompute" goes on
  to undo the step below as well. A Redo that leaves "Sketch recompute" next on the Redo list
  redoes that too. FreeCAD's own steps are not changed, so the Undo and Redo lists stay valid.
- An Undo or Redo outside sketch edit that changed a sketch rebuilds what depends on it. This
  rebuild has no Undo step, so the Redo list is kept.
This uses an App document observer only (slotUndoDocument, slotRedoDocument and
slotRecomputedDocument)."""

import FreeCAD as App
from PySide import QtCore

STOCK = "Sketch recompute"
_watch = [None]
_busy = [False]
_known = {}         # document name -> {sketch name: state} at the last rebuild or step
_count = {}         # document name -> how many Undos and Redos it has seen


def _names():
    names = {STOCK}
    try:
        names.add(QtCore.QCoreApplication.translate("Command", STOCK))
    except Exception:
        pass
    return names


def _is_rebuild(name):
    return name in _names()


def _sketch_states(doc):
    """{sketch name: its geometry and dimensions}, to tell which sketch a step changed."""
    out = {}
    for o in doc.Objects:
        try:
            if o.TypeId != "Sketcher::SketchObject":
                continue
            out[o.Name] = (tuple(repr(g) for g in o.Geometry), tuple((c.Type, c.Value) for c in o.Constraints))
        except Exception:
            continue
    return out


def _in_edit(doc):
    try:
        import FreeCADGui as Gui
        gdoc = Gui.getDocument(doc.Name)
        return gdoc is not None and gdoc.getInEdit() is not None
    except Exception:
        return False


def _steps(doc):
    return _count.get(doc.Name, 0), list(doc.UndoNames), list(doc.RedoNames)


def _follow(doc_name, undo, doc, steps):
    # Recheck the original instance on every retry. A replacement with
    # the same internal name must never inherit this Undo or Redo.
    if _busy[0] or App.listDocuments().get(doc_name) is not doc:
        return
    # A grouped Redo can dispatch this timer from inside a boolean cut.
    # Wait until the active rebuild finishes before checking sketch changes.
    if getattr(doc, "Recomputing", False):
        QtCore.QTimer.singleShot(80, lambda: _follow(doc_name, undo, doc, steps))
        return
    _busy[0] = True
    try:
        if _steps(doc) != steps:
            pass        # another Undo or Redo came first (a slow part): its own turn follows, this one is over
        elif undo:
            # the rebuild step was just undone: the change under it goes with it
            if doc.RedoNames and _is_rebuild(doc.RedoNames[0]) and doc.UndoNames:
                doc.undo()
        else:
            # the change was just redone: the rebuild that followed it comes back too
            if doc.RedoNames and _is_rebuild(doc.RedoNames[0]):
                doc.redo()
        if not _in_edit(doc):
            known = _known.get(doc.Name)
            now = _sketch_states(doc)
            if known is not None:
                objs = [doc.getObject(n) for n, state in now.items() if known.get(n) != state]
                objs = [o for o in objs if o is not None]
                if objs:
                    for o in objs:
                        o.touch()
                    doc.recompute()
            _known[doc.Name] = now
    except Exception as error:
        App.Console.PrintLog("FreeCAD: undo after closing a sketch: %s\n" % error)
    finally:
        _busy[0] = False
    try:
        import FreeCADGui as Gui
        Gui.updateGui()
    except Exception:
        pass


class _Watch:
    def slotUndoDocument(self, doc):
        self._later(doc, True)

    def slotRedoDocument(self, doc):
        self._later(doc, False)

    def slotRecomputedDocument(self, doc):
        if _busy[0]:
            return
        try:
            _known[doc.Name] = _sketch_states(doc)
        except Exception:
            pass

    def slotDeletedDocument(self, doc):
        try:
            _known.pop(doc.Name, None)
            _count.pop(doc.Name, None)
        except Exception:
            pass

    @staticmethod
    def _later(doc, undo):
        try:
            name = doc.Name
            _count[name] = _count.get(name, 0) + 1
            steps = _steps(doc)
        except Exception:
            return
        if _busy[0]:
            return
        # after FreeCAD has finished its own step
        QtCore.QTimer.singleShot(0, lambda: _follow(name, undo, doc, steps))


def start():
    if _watch[0] is None:
        try:
            w = _Watch()
            App.addDocumentObserver(w)
            _watch[0] = w
        except Exception as error:
            App.Console.PrintLog("FreeCAD: no undo watch for closing a sketch: %s\n" % error)
            _watch[0] = False
