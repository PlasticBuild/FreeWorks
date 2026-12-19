# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' "exit sketch without saving": the red X under Exit Sketch in the confirmation corner.

When a sketch opens for editing, Watcher saves its content: geometry, relations and external
references, exactly as FreeCAD stores them. discard() closes the sketch and puts that content
back in one step that Undo can take back, so the changes are never lost by accident. A sketch
that was empty when it opened (a new sketch) is deleted instead, as SolidWorks drops it.
FreeCAD has no such command: its sketch only closes keeping every change.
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
from PySide import QtCore, QtWidgets

# ExternalGeometry first: the relations may point at external geometry
PROPERTIES = ("ExternalGeometry", "ExternalGeo", "Geometry", "Constraints")


def is_sketch(obj):
    try:
        return obj is not None and obj.isDerivedFrom("Sketcher::SketchObject")
    except Exception as _fw_err:
        _fw_log("sketchexit.py:35", _fw_err)
        return False


def signature(sketch):
    """What the user can change in a sketch, to compare. FreeCAD's saved form carries a time
    stamp, and ExternalGeo is rebuilt from the external references when the sketch opens."""
    return ([g.Content for g in sketch.Geometry], [c.Content for c in sketch.Constraints],
            [(o.Name, tuple(subs)) for o, subs in sketch.ExternalGeometry])


def sketch_in_edit():
    gdoc = Gui.ActiveDocument
    vp = gdoc.getInEdit() if gdoc is not None else None
    obj = getattr(vp, "Object", None)
    return obj if is_sketch(obj) else None


def _frame_first_sketch(sketch):
    """Give an empty first part a usable working area if only a few mm show."""
    try:
        if (sketch_in_edit() is not sketch or sketch.GeometryCount
                or sketch.ExternalGeometry or sketch.Constraints):
            return
        body = sketch.getParentGeoFeatureGroup()
        if body is None or body.TypeId != "PartDesign::Body" or not body.Shape.isNull():
            return
        if any(o is not sketch and hasattr(o, "Shape") and not o.Shape.isNull()
               for o in sketch.Document.Objects if o.isDerivedFrom("Part::Feature")
               and o.TypeId not in ("App::Plane", "App::Line", "App::Point")):
            return
        cam = Gui.ActiveDocument.ActiveView.getCameraNode()
        if hasattr(cam, "height") and 0 < cam.height.getValue() < 10:
            cam.height.setValue(220.0)
    except Exception as error:
        _fw_log("sketchexit.py:initial view", error)


class Snapshot:
    """A sketch's content when its editing began."""

    def __init__(self, sketch):
        self.doc = sketch.Document
        self._doc_name = self.doc.Name
        self._original = sketch
        self.name = sketch.Name
        self.properties = [p for p in PROPERTIES if p in sketch.PropertiesList]
        self.saved = {p: sketch.dumpPropertyContent(p) for p in self.properties}
        self.signature = signature(sketch)
        self.empty = not sketch.Geometry and not sketch.Constraints and not sketch.ExternalGeometry

    def sketch(self):
        try:
            # A queued rebuild can outlive both the document and its name.
            if App.listDocuments().get(self._doc_name) is not self.doc:
                return None
            obj = self.doc.getObject(self.name)
            return obj if obj is self._original else None
        except Exception as _fw_err:  # the document was closed
            _fw_log("sketchexit.py:68", _fw_err)
            return None

    def changed(self):
        obj = self.sketch()
        if obj is None:
            return False
        return signature(obj) != self.signature

    def restore(self):
        obj = self.sketch()
        # No relation may point at geometry that is not back yet
        obj.Constraints = []
        for p in self.properties:
            obj.restorePropertyContent(p, self.saved[p])


REBUILD = "Sketch recompute"


def _drop_idle_rebuild(snap, count):
    """fix296: FreeCAD records the part's rebuild as an undo step ("Sketch recompute") whenever a sketch
    closes, also when nothing in it changed. SolidWorks adds nothing to undo then: that step is undone
    at once (it changed nothing). Only when it is the one step added since the sketch opened."""
    doc = snap.doc
    try:
        obj = snap.sketch()
        if obj is None or sketch_in_edit() is not None or snap.changed():
            return
        names = list(doc.UndoNames)
        if doc.UndoCount != count + 1 or not names or names[0] != REBUILD:
            return
        from .fwsketch import undoclose
        busy = undoclose._busy[0]
        undoclose._busy[0] = True         # its Undo follow-up would take the step under this one too
        try:
            doc.undo()
            if list(doc.RedoNames)[:1] == [REBUILD]:
                # the undone step waits on Redo ("Redo Sketch recompute"): a change taken back at once clears
                # Redo, as the step itself did in stock FreeCAD; nothing is added to Undo
                doc.openTransaction(REBUILD)
                try:
                    keep = obj.Label2
                    obj.Label2 = keep + " "
                    obj.Label2 = keep
                finally:
                    doc.abortTransaction()      # also when the sketch is gone or refuses the write
        finally:
            undoclose._busy[0] = busy
    except Exception as _fw_err:
        _fw_log("sketchexit.py: idle rebuild step", _fw_err)


class Watcher:
    """A FreeCAD GUI document observer: saves a sketch's content as its editing starts."""

    def __init__(self):
        self.snapshot = None

    def slotInEdit(self, vp):
        obj = getattr(vp, "Object", None)
        if not is_sketch(obj):
            return
        try:
            self.undo_count = obj.Document.UndoCount      # fix296
        except Exception:
            self.undo_count = None
        try:
            self.snapshot = Snapshot(obj)
            if self.snapshot.empty:
                QtCore.QTimer.singleShot(0, lambda: _frame_first_sketch(obj))
        except Exception as error:
            self.snapshot = None
            App.Console.PrintWarning("FreeCAD: could not save %s for Discard: %s\n" % (obj.Name, error))

    def slotResetEdit(self, vp):
        snap, count = self.snapshot, getattr(self, "undo_count", None)
        self.snapshot = None
        if snap is not None and count is not None:
            QtCore.QTimer.singleShot(0, lambda: _drop_idle_rebuild(snap, count))

    def ready(self):
        """The snapshot of the sketch being edited, or None (opened before the style was on)."""
        snap = self.snapshot
        obj = sketch_in_edit()
        if snap is None or obj is None or snap.sketch() is not obj:
            return None
        return snap


def ask(parent, label):
    """SolidWorks asks before it throws sketch changes away."""
    box = QtWidgets.QMessageBox(parent)
    box.setObjectName("SWDiscardSketch")
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setWindowTitle("Exit Sketch")
    box.setText("Discard the changes to %s and exit the sketch?" % label)
    box.setInformativeText("Undo brings them back.")
    discard = box.addButton("Discard Changes", QtWidgets.QMessageBox.DestructiveRole)
    keep = box.addButton("Keep Editing", QtWidgets.QMessageBox.RejectRole)
    box.setDefaultButton(keep)
    box.setEscapeButton(keep)
    box.exec()
    return box.clickedButton() is discard


CREATED_BY = ("Sketch on Face", "Create a new sketch")      # fwsketch.sketchfirst's steps, as FreeCAD names them


def _delete(doc, name):
    obj = doc.getObject(name)
    if obj is None:
        return
    # fix292: an empty sketch whose own creation is the last undo step goes by undoing that step, so
    # nothing is left to undo (SolidWorks: Esc out of a new sketch; Ctrl+Z brought the empty sketch back)
    try:
        names = list(doc.UndoNames)
    except Exception:
        names = []
    if names and names[0] in CREATED_BY:
        try:
            doc.undo()
            if doc.getObject(name) is None:
                return
            doc.redo()               # that step was not this sketch's: put it back and delete as before
        except Exception as _fw_err:
            _fw_log("sketchexit.py: undo the new sketch", _fw_err)
        obj = doc.getObject(name)
        if obj is None:
            return
    doc.openTransaction("Discard sketch")
    try:
        for parent in obj.InList:
            if parent.TypeId == "PartDesign::Body":
                parent.removeObject(obj)
        doc.removeObject(name)
        doc.commitTransaction()
    except Exception as error:
        doc.abortTransaction()
        App.Console.PrintWarning("FreeCAD: could not delete sketch %s: %s\n" % (name, error))


NATIVE_CANCEL = "NativeSketchCancel"       # Mod/FreeWorks: off until checked on 26.3


def native_cancel_on():
    """The red X uses FreeCAD's own Cancel Editing (26.3+, switch on)."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(NATIVE_CANCEL, False):
            return False
        return "Sketcher_CancelSketch" in Gui.listCommands()
    except Exception:
        return False


def discard(watcher, parent=None, confirm=True):
    """Exits the sketch being edited without keeping its changes. Returns True when it closed."""
    snap = watcher.ready() if watcher is not None else None
    if snap is None:
        return False
    obj = snap.sketch()
    changed = snap.changed()
    if changed and confirm and not ask(parent or Gui.getMainWindow(), obj.Label):
        return False
    doc, name = snap.doc, snap.name
    try:
        from . import holewizard     # the features thread's Hole Wizard places a Hole when its sketch closes
        holewizard.forget(name)
    except Exception as _fw_err:
        _fw_log("sketchexit.py:156", _fw_err)
    if native_cancel_on():
        # FreeCAD 26.3: Cancel Editing puts the whole sketch back as it was at Edit (attachment, placement and
        # relation equations too, not only the entities and relations) in one undo step
        Gui.runCommand("Sketcher_CancelSketch", 0)
        if sketch_in_edit() is not None:
            return False
        if snap.empty:
            _delete(doc, name)
        return True
    Gui.runCommand("Sketcher_LeaveSketch", 0)
    if sketch_in_edit() is not None:
        return False                 # the sketch refused to close: leave everything as it is
    if snap.empty:
        _delete(doc, name)
    elif changed:
        doc.openTransaction("Discard sketch changes")
        try:
            snap.restore()
            doc.commitTransaction()
        except Exception as error:
            doc.abortTransaction()
            App.Console.PrintError("FreeCAD: could not discard the changes to %s: %s\n" % (name, error))
        doc.recompute()
    return True
