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

import contextlib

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


def _quiet_on():
    """Mod/FreeWorks IdleSketchNoRebuild (default on): closing an unchanged sketch rebuilds the part once, not twice."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("IdleSketchNoRebuild", True)
    except Exception:
        return True


def _marked(doc, sketch=None):
    """Names of the objects marked as needing a rebuild or in error (the sketch being edited left out)."""
    try:
        return {o.Name for o in doc.Objects if o is not sketch and ("Touched" in o.State or "Invalid" in o.State)}
    except Exception:
        return None


_PRINTS = {}        # speed053o: (name, BREP text size, its sha256) -> that shape's fingerprint row; last 16 kept
PRINTS_SEEN = {"kept": 0, "measured": 0}    # how the rows were found (the checks read it)


def _row(name, sh):
    """(name, box, face and edge counts, volume, each face's area and centre) of one shape."""
    b = sh.BoundBox
    # (review 053m S1) every face's area and centre too: a feature that moved inside the part
    # (same box, counts and volume) must not pass as "the same model back"
    faces = sorted((round(f.Area, 6),) + tuple(round(v, 6) for v in f.CenterOfMass) for f in sh.Faces)
    return (name, tuple(round(v, 6) for v in (b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax)),
            len(sh.Faces), len(sh.Edges), round(sh.Volume, 6), tuple(faces))


def _row_kept(name, sh):
    """speed053o: _row, measured once per exact shape. The key is the shape written out as BREP text (every
    number at full precision, with its topology and placement; ~2 ms on a 41-object part), so the same row comes
    back only for the same shape. Measuring (~25 ms there: Area and CenterOfMass of every face) ran twice on each
    sketch close, for the rebuilt part and for the part the Undo put back, which are the same two shapes each
    time an unchanged sketch closes."""
    import hashlib
    text = sh.exportBrepToString().encode("utf-8", "surrogateescape")
    key = (name, len(text), hashlib.sha256(text).hexdigest())
    row = _PRINTS.get(key)
    if row is not None:
        PRINTS_SEEN["kept"] += 1
        return row
    row = _row(name, sh)
    PRINTS_SEEN["measured"] += 1
    _PRINTS[key] = row
    while len(_PRINTS) > 16:
        _PRINTS.pop(next(iter(_PRINTS)))
    return row


def _solids(doc):
    """The fingerprint rows of every solid body's shape: the second check that an Undo gave back the same model."""
    kept = _quick_on()
    out = []
    for o in doc.Objects:
        try:
            if o.TypeId == "PartDesign::Body" or (o.TypeId.startswith("Part::") and not o.InList):
                sh = o.Shape
                if not sh.isNull():
                    out.append(_row_kept(o.Name, sh) if kept else _row(o.Name, sh))
        except Exception:
            out.append((getattr(o, "Name", "?"), None, None))
    return sorted(out)


def _quick_on():
    """Mod/FreeWorks SketchCloseQuickCheck (default on): speed053o fingerprint rows kept per exact shape."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SketchCloseQuickCheck", True)
    except Exception:
        return True


def _keep_on():
    """Mod/FreeWorks UnchangedSketchKeepsPart (default on): closing an unchanged sketch does not rebuild the part."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("UnchangedSketchKeepsPart", True)
    except Exception:
        return True


_opening = {}       # the sketch that opens next, as it was before: {"sketch":, "signature":}


def about_to_open(obj):
    """Called just before a sketch is opened. Opening alone marks a sketch as needing a rebuild, so only here can be
    told whether it was up to date. Without this call the part is rebuilt as the sketch closes, as in stock FreeCAD."""
    _opening.clear()
    try:
        if is_sketch(obj) and _keep_on() and not {"Touched", "Invalid"} & set(obj.State):
            _opening.update(sketch=obj, signature=signature(obj))
    except Exception as _fw_err:
        _fw_log("sketchexit.py:about_to_open", _fw_err)


def _was_up_to_date(obj, snapshot):
    """True when the sketch that has just opened was up to date before, and opening it moved nothing."""
    noted = dict(_opening)
    _opening.clear()
    return noted.get("sketch") is obj and noted["signature"] == snapshot.signature


class _OtherChanges:
    """fix296-halfundo + speed053m r2: an App document observer, on while a sketch is edited, that notes any property
    change of another object made outside a rebuild (a macro, the Python console, a FreeWorks timer, a property edit
    with no step of its own), in this document or another one (an outside reference). The close's "Sketch
    recompute" step then holds that change's results: undoing it would take them back while the change itself
    stays (a cell's content new, its value old), and skipping the rebuild after it would leave old geometry."""
    QUIET = ("Visibility", "Label2")    # shown/hidden around the edit; Label2 = fix296's own Redo clear; and FreeCAD's
    # own bookkeeping properties ("_GroupTouched" etc., names starting with "_")
    COMPARED = ("Geometry", "Constraints", "ExternalGeometry", "FullyConstrained", "Label")
    # not ExternalGeo: signature() leaves it out, and it says whether an outside edge is a line of the profile

    def __init__(self, sketch):
        self.doc, self.sketch, self.changed = sketch.Document, sketch, []
        self.own = set()        # what else of the sketch itself was changed: its plane, Make Internals, an equation

    def slotChangedObject(self, obj, prop):
        try:
            if prop in self.QUIET or prop.startswith("_"):
                return
            if obj is self.sketch:
                if prop not in self.COMPARED:
                    self.own.add(prop)
                return
            doc = getattr(obj, "Document", None)
            if doc is not None and getattr(doc, "Recomputing", False):
                return          # a rebuild's own output
            if "Recompute" in (getattr(obj, "State", None) or ()):
                return          # (review r2 F2) the object's own recompute output (obj.recompute() by a timer)
            if len(self.changed) < 8:
                self.changed.append("%s%s.%s" % ("" if doc is self.doc else "%s#" % getattr(doc, "Name", "?"), obj.Name, prop))
        except Exception as _fw_err:
            _fw_log("sketchexit.py:other_changes", _fw_err)


def _clear_redo(doc, obj):
    """A change of obj taken back at once: nothing waits on Redo any more, and nothing is added to Undo."""
    doc.openTransaction(REBUILD)
    try:
        keep = obj.Label2
        obj.Label2 = keep + " "
        obj.Label2 = keep
    finally:
        doc.abortTransaction()      # also when the object is gone or refuses the write


class _Held:
    """What else is in a step, told by taking it back: a value that was typed in the property view while the sketch was
    open and empty has no step of its own, it lies in the one the sketch was made in."""
    OWN = ("Visibility", "Selectable", "Label2", "Group", "Tip", "Shape")   # making a sketch changes these, or a rebuild
    MADE = ("Sketcher::SketchObject", "PartDesign::Body", "PartDesign::Plane", "App::Origin", "App::Plane", "App::Line",
            "App::Point", "App::DocumentObjectGroup")

    def __init__(self, doc):
        self.doc, self.found = doc, []

    def __enter__(self):
        App.addDocumentObserver(self)
        Gui.addDocumentObserver(self)       # colours and the like: the view's own properties
        return self

    def __exit__(self, *_error):
        App.removeDocumentObserver(self)
        Gui.removeDocumentObserver(self)

    def slotChangedObject(self, obj, prop):
        try:
            obj = getattr(obj, "Object", obj) if "ViewProvider" in obj.TypeId else obj
            if obj.Document is self.doc and prop not in self.OWN and not prop.startswith("_") and not obj.TypeId.startswith(self.MADE):
                self.found.append((obj.Name, obj.TypeId))
        except Exception as _fw_err:
            _fw_log("sketchexit.py:held", _fw_err)

    def _other(self, obj):
        try:
            obj = getattr(obj, "Object", obj) if "ViewProvider" in obj.TypeId else obj
            if obj.Document is self.doc and not obj.TypeId.startswith(self.MADE):
                self.found.append((obj.Name, obj.TypeId))
        except Exception as _fw_err:
            _fw_log("sketchexit.py:held", _fw_err)

    slotCreatedObject = slotDeletedObject = _other

    def others(self):
        """What is not the sketch's own: a sketch on an edge or face of another body brings a binder along."""
        return [name for name, kind in self.found
                if kind != "PartDesign::SubShapeBinder" or self.doc.getObject(name) is not None]


@contextlib.contextmanager
def _no_rebuild(doc):
    """Around an Undo that gives the same model back. It marks every feature as needing a rebuild, and the rebuild after
    an Undo (undowording.settle) made the whole part again. As in _drop_idle_rebuild those marks are taken off instead,
    when the solids are the same; else the part is rebuilt after it as before."""
    from . import undowording
    marked = _marked(doc) if _quiet_on() else None
    if marked is None:
        yield
        return
    before = _solids(doc)
    undowording.QUIET.add(doc.Name)
    try:
        yield
        if _solids(doc) == before:
            for o in doc.Objects:
                if o.Name not in marked and "Touched" in o.State and "Invalid" not in o.State:
                    o.purgeTouched()
        else:
            QtCore.QTimer.singleShot(0, lambda n=doc.Name: App.listDocuments().get(n) is doc and undowording.settle(doc))
    finally:
        undowording.QUIET.discard(doc.Name)


def undo_new(doc, name, steps, under=None):
    """A new sketch (or the body made for it) that is given up goes by undoing the step it was made in, when that is the
    last one (steps: what it can be called; under: the names of the steps below it). Nothing of it stays to undo or
    redo. True when it did."""
    names = list(doc.UndoNames)
    obj = doc.getObject(name)
    if obj is None or not names or names[0] not in steps or doc.HasPendingTransaction:
        return False
    if under is not None and names[1:] != under[:len(names) - 1]:       # a full list has dropped its oldest step
        return False
    shown = {o.Name: o.Visibility for o in doc.Objects}
    with own_undo(doc), _no_rebuild(doc):
        with _Held(doc) as held:
            doc.undo()
        if doc.getObject(name) is not None or held.others():
            doc.redo()              # that step was not this one's, or something of the user's is in it too
            return False
    if not doc.UndoCount:
        doc.clearUndos()            # nothing is left to undo: this empties Redo
    elif doc.Objects:
        _clear_redo(doc, doc.Objects[0])
    for o in doc.Objects:           # what was hidden or shown with the sketch open is in its step too: that stays
        if o.Visibility != shown.get(o.Name, o.Visibility):
            o.Visibility = shown[o.Name]
    return True


_own = []       # names of the documents in which a step is taken back here, not by the user


@contextlib.contextmanager
def own_undo(doc):
    """While one of the steps that only opening and closing a sketch made is taken back: that is not the user's Undo."""
    _own.append(doc.Name)
    try:
        yield
    finally:
        _own.pop()


def undoing(doc):
    return doc.Name in _own


def _drop_idle_rebuild(snap, under, entry=None, others=None):
    """fix296: FreeCAD records the part's rebuild as an undo step ("Sketch recompute") whenever a sketch
    closes, also when nothing in it changed. SolidWorks adds nothing to undo then: that step is undone
    at once (it changed nothing). Only when it is the one step added since the sketch opened."""
    doc = snap.doc
    try:
        obj = snap.sketch()
        if obj is None or sketch_in_edit() is not None or snap.changed():
            return
        if others:
            App.Console.PrintLog("FreeCAD: sketch close step kept (other changes during the edit: %s)\n" % ", ".join(others))
            return      # fix296-halfundo: the step holds other changes' results: keep it, as stock FreeCAD does
        names = list(doc.UndoNames)
        if names[:1] != [REBUILD] or names[1:] != under[:len(names) - 1]:       # a full list has dropped its oldest step
            return
        from .fwsketch import undoclose
        busy = undoclose._busy[0]
        undoclose._busy[0] = True         # its Undo follow-up would take the step under this one too
        marked = _marked(doc)
        # speed053m: the Undo puts back the shapes the rebuild had just made again (the sketch did not change), but
        # marks every feature as needing a rebuild, and the rebuild after Undo (undowording.settle) then rebuilt the
        # whole part a second time (~1.2 s on a 41-object part). Those marks are taken off instead, only when
        # everything marked as the sketch opened is still marked after FreeCAD's rebuild (a mark that rebuild
        # cleared was a model out of date: the old way then) and the solids come back the same.
        # r2 (review S1): only reached when nothing besides the sketch changed while it was open (_OtherChanges,
        # above: else the step is kept); the solids check stays as a second guard
        quiet = (others is not None and entry is not None and marked is not None and entry <= marked and _quiet_on())
        if quiet:
            before = _solids(doc)
            from . import undowording
            undowording.QUIET.add(doc.Name)
        try:
            with own_undo(doc):
                doc.undo()
            if list(doc.RedoNames)[:1] == [REBUILD]:
                # the undone step waits on Redo ("Redo Sketch recompute"): a change taken back at once clears
                # Redo, as the step itself did in stock FreeCAD; nothing is added to Undo
                _clear_redo(doc, obj)
            if quiet:
                if _solids(doc) == before:
                    for o in doc.Objects:
                        if o.Name not in marked and "Touched" in o.State and "Invalid" not in o.State:
                            o.purgeTouched()
                else:
                    name = doc.Name     # not the same model back: rebuild after the Undo as before
                    QtCore.QTimer.singleShot(0, lambda: App.listDocuments().get(name) is doc and undowording.settle(doc))
        finally:
            undoclose._busy[0] = busy
            if quiet:
                undowording.QUIET.discard(doc.Name)     # taken by that Undo; never left for a later one
    except Exception as _fw_err:
        _fw_log("sketchexit.py: idle rebuild step", _fw_err)


def _close_left_page(sketch):
    """FreeCAD closes the page of a sketch in the sketch's own file only. A sketch opened from an assembly has its page
    in the assembly's window: it stayed there after Exit Sketch, empty, and Undo answered for that page."""
    doc = App.ActiveDocument
    if sketch is None or doc is None or sketch.Document is doc:
        return
    try:
        if Gui.Control.activeDialog(Gui.getDocument(doc.Name)):
            Gui.Control.closeDialog()
    except Exception as _fw_err:
        _fw_log("sketchexit.py: the sketch's page", _fw_err)


class Watcher:
    """A FreeCAD GUI document observer: saves a sketch's content as its editing starts."""

    def __init__(self):
        self.snapshot = None
        self.up_to_date = False

    def before_rebuild(self, doc):
        """FreeCAD rebuilds the part as a sketch closes, also when nothing in it changed, only because opening it had
        marked it. This takes that mark off: the part stays as it is, and there is no step to undo. Only for a sketch
        that was up to date, in a part without errors, and when nothing else was changed while it was open."""
        snap, others = self.snapshot, getattr(self, "others", None)
        if snap is None or not self.up_to_date or others is None or snap.doc is not doc:
            return
        try:
            obj = snap.sketch()
            if obj is None or Gui.getDocument(doc.Name).getInEdit() is not None:
                return              # a rebuild while the sketch is open
            if (others.changed or others.own or self.entry_marked != set() or not _keep_on()
                    or "Invalid" in obj.State or snap.changed()):
                return
            obj.purgeTouched()
            self.under = None       # no step comes that would have to be taken off again
        except Exception as _fw_err:
            _fw_log("sketchexit.py:unchanged", _fw_err)

    def slotInEdit(self, vp):
        obj = getattr(vp, "Object", None)
        if not is_sketch(obj):
            return
        self.up_to_date = False
        try:
            self.under = list(obj.Document.UndoNames)      # fix296 (with the open step that makes a new sketch)
        except Exception:
            self.under = None
        self.entry_marked = _marked(obj.Document, obj)  # speed053m
        self._stop_others()
        try:
            self.others = _OtherChanges(obj)
            App.addDocumentObserver(self.others)
        except Exception as _fw_err:
            self.others = None
            _fw_log("sketchexit.py:other_changes_start", _fw_err)
        try:
            self.snapshot = Snapshot(obj)
            self.up_to_date = _was_up_to_date(obj, self.snapshot)
            if self.snapshot.empty:
                QtCore.QTimer.singleShot(0, lambda: _frame_first_sketch(obj))
        except Exception as error:
            self.snapshot = None
            App.Console.PrintWarning("FreeCAD: could not save %s for Discard: %s\n" % (obj.Name, error))

    def _stop_others(self):
        """The changes noted (None when no watch ran: then neither the step is dropped quietly nor the rebuild
        skipped)."""
        others = getattr(self, "others", None)
        self.others = None
        if others is not None:
            try:
                App.removeDocumentObserver(others)
            except Exception as _fw_err:
                _fw_log("sketchexit.py:other_changes_stop", _fw_err)
        return list(others.changed) if others is not None else None

    def slotResetEdit(self, vp):
        snap, under, entry = self.snapshot, getattr(self, "under", None), getattr(self, "entry_marked", None)
        self.snapshot = None
        changed = self._stop_others()
        _close_left_page(snap.sketch() if snap is not None else None)
        self.left = None
        if snap is not None and under is not None:
            self.left = snap, lambda: _drop_idle_rebuild(snap, under, entry, changed)
            QtCore.QTimer.singleShot(0, self.left[1])

    def ready(self):
        """The snapshot of the sketch being edited, or None (opened before the style was on)."""
        snap = self.snapshot
        obj = sketch_in_edit()
        if snap is None or obj is None or snap.sketch() is not obj:
            return None
        return snap


class BeforeRebuild:
    """Tells the watcher that a rebuild is about to start (that comes from the document, the rest from its window)."""

    def __init__(self, watcher):
        self.watcher = watcher

    def slotBeforeRecomputeDocument(self, doc):
        self.watcher.before_rebuild(doc)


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
    from . import sketchedge
    if sketchedge.given_up(obj, drawn=True):
        return                       # a sketch started from an edge goes with the plane that was made for it
    # fix292: an empty sketch whose own creation is the last undo step goes by undoing that step, so
    # nothing is left to undo (SolidWorks: Esc out of a new sketch; Ctrl+Z brought the empty sketch back)
    try:
        if undo_new(doc, name, CREATED_BY):
            return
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
        left = getattr(watcher, "left", None)
        if left is not None and left[0] is snap:
            left[1]()                # FreeCAD's rebuild step goes first, else it lies on top of the sketch's own
        from . import sketchstart
        sketchstart.left_blank(doc, name)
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
