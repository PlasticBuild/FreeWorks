# SPDX-License-Identifier: LGPL-2.1-or-later
"""A new sketch or feature that never opened for editing is opened again, and the Report view says what was seen.

Seen once after a long session (on-screen test E31): Extruded Boss made Sketch1 and did not open it, the next feature was
built with no page, and Hole Wizard > Positions left an empty sketch. FreeCAD says nothing when setEdit fails. The cause is
not known, so this is a way out and a record for the next time, not a cure. arm() goes right before a command that makes a
sketch or a feature and opens it; a moment later, what was made and never went into edit is opened once more.
Switch: Mod/FreeWorks EditRescue (default on)."""
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

TYPES = ("Sketcher::SketchObject", "PartDesign::Pad", "PartDesign::Pocket", "PartDesign::Revolution",
         "PartDesign::Groove")
WAIT = 1500             # ms: longer than the view takes to turn to a sketch
_opened = set()         # (document, object) that went into edit
_watch = []


class _Watch:
    def slotInEdit(self, vp):
        try:
            _opened.add((vp.Object.Document.Name, vp.Object.Name))
        except Exception:
            pass

    def slotDeletedDocument(self, doc):
        name = getattr(getattr(doc, "Document", doc), "Name", None)
        for key in [k for k in _opened if k[0] == name]:
            _opened.discard(key)


def _enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("EditRescue", True)


def arm():
    """Call just before the command."""
    doc = App.ActiveDocument
    if Gui is None or doc is None or not _enabled():
        return
    if not _watch:
        _watch.append(_Watch())
        Gui.addDocumentObserver(_watch[0])
    name, before = doc.Name, {o.Name for o in doc.Objects}
    for key in [k for k in _opened if k[0] == name and k[1] not in before]:
        _opened.discard(key)        # a name of an undone object comes back
    QtCore.QTimer.singleShot(0, lambda: _look(name, before))


def _look(doc_name, before):
    """The command is over: only what it made itself counts, not what an Undo, a macro or another file brings later."""
    doc = App.listDocuments().get(doc_name)
    made = [o for o in doc.Objects if o.Name not in before and o.TypeId in TYPES] if doc is not None else ()
    if len(made) == 1:
        QtCore.QTimer.singleShot(WAIT, lambda: _check(doc_name, made[0].Name, made[0]))


def _missed(doc_name, name, made):
    """(document, the new sketch or feature that nothing opened), or None."""
    doc = App.listDocuments().get(doc_name)
    if doc is None or doc is not App.ActiveDocument:
        return None
    gdoc = Gui.ActiveDocument
    if gdoc is None or gdoc.Document is not doc or gdoc.getInEdit() is not None or Gui.Control.activeDialog() \
            or QtWidgets.QApplication.activeModalWidget() is not None or QtCore.QCoreApplication.closingDown():
        return None
    if doc.getObject(name) is not made or (doc_name, name) in _opened:      # another file can have the same names
        return None
    if made.TypeId == TYPES[0] and made.GeometryCount:
        return None
    return doc, made


def _check(doc_name, name, made):
    try:
        doc = App.listDocuments().get(doc_name)
        if doc is not None and doc.Recomputing:         # called from inside a long rebuild: the command is not over
            QtCore.QTimer.singleShot(WAIT, lambda: _check(doc_name, name, made))
            return
        found = _missed(doc_name, name, made)
        if found is None:
            return
        doc, obj = found
        gdoc = Gui.getDocument(doc_name)
        seen = "view %s, workbench %s, open step %s" % (
            type(gdoc.ActiveView).__name__, Gui.activeWorkbench().name(), doc.HasPendingTransaction)
        gdoc.resetEdit()                # lets go of an edit FreeCAD still counts but does not show
        opened = gdoc.setEdit(obj.Name, 0)
        App.Console.PrintWarning("FreeCAD: %s was made but did not open for editing (%s); opened again: %s. Please "
                                 "report this with what you did before it.\n" % (obj.Label, seen, bool(opened)))
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: a new sketch or feature could not be opened again: %s\n" % error)
