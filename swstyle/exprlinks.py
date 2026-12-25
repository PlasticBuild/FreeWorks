# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks: an equation still works after its feature was deleted and brought back with Undo.

FreeCAD 26.3, with no add-ons: an object that Undo, Redo or Cancel brings back has its equations (ExpressionEngine), but
no longer counts as depending on what they name. Its next change is then not passed on: a sketch dimension with an
equation keeps its old value, a drawing's jagged crop outline stays where the crop was. Saving and opening the file, or
giving the equation again, puts it right, so the equations of every object brought back are given again here.

The same goes for a sketch dimension that got its name and its place in the configuration table in one step, once that
step is undone and done again: the sketch then stays as it is when another configuration is shown. FreeCAD does not tell
which sketches that is, so all that read a configuration table have their equations given again.

An equation in another open document that names the object is not part of the step either. Once that document is rebuilt,
the equation no longer follows, without a message, so those equations are given again too."""

import io
import zipfile
from xml.etree import ElementTree

import FreeCAD as App

_BACK = {}          # document name -> names of the objects that came back in the Undo, Redo or Cancel going on
_INSTALLED = []


def _comments(obj):
    """{path: comment} of the object's equations; the property itself does not tell them to Python."""
    data = bytes(obj.dumpPropertyContent("ExpressionEngine"))
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ElementTree.fromstring(z.read("Persistence.xml"))
    return {e.get("path"): e.get("comment") for e in root.iter("Expression") if e.get("comment")}


def relink(obj):
    """The object's equations given again. How many."""
    rows = list(getattr(obj, "ExpressionEngine", None) or [])
    if not rows:
        return 0
    notes = _comments(obj)
    for path, text in rows:
        if "\\>" in text:
            continue                    # FreeCAD reads a label with > in it back without the >: that would break the equation
        note = notes.get(path, "")
        # FreeCAD skips the equation it already has, so once with another comment. Not taken out first: one that FreeCAD
        # cannot read back from its own text would be lost
        obj.setExpression(path, text, note + " ")
        obj.setExpression(path, text, note)
    return len(rows)


def _try(obj):
    try:
        relink(obj)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s: its equations need a look: %s\n" % (obj.Label, error))


def _from_tables(doc):
    """The sketches with a dimension from a configuration table: a sheet with cells that follow another cell."""
    found = {}
    for sheet in doc.findObjects("Spreadsheet::Sheet"):
        if any(path.startswith(".cells.Bind") for path, _text in sheet.ExpressionEngine):
            found.update((o.Name, o) for o in sheet.InList if o.isDerivedFrom("Sketcher::SketchObject"))
    return [o for o in found.values() if any(path.startswith(".Constraints") for path, _text in o.ExpressionEngine)]


def _readers(doc):
    """The objects of the other open documents with an equation that names an object in another document ("Part1#Box.Length")."""
    return [obj for other in App.listDocuments().values() if other.Name != doc.Name for obj in other.Objects
            if any("#" in text for _path, text in getattr(obj, "ExpressionEngine", None) or ())]


class _Observer:
    def slotCreatedObject(self, obj):
        if obj.Document.Transacting:
            _BACK.setdefault(obj.Document.Name, []).append(obj.Name)

    def slotAbortTransaction(self, doc):
        back = [obj for obj in map(doc.getObject, _BACK.pop(doc.Name, ())) if obj is not None]
        for obj in back:
            _try(obj)
        if back:
            for obj in _readers(doc):
                _try(obj)

    def slotUndoDocument(self, doc):
        self.slotAbortTransaction(doc)
        for sketch in _from_tables(doc):
            waiting = "Touched" in sketch.State
            _try(sketch)
            if not waiting:
                sketch.purgeTouched()       # it is as the step left it: nothing to rebuild

    slotRedoDocument = slotUndoDocument

    def slotDeletedDocument(self, doc):
        _BACK.pop(doc.Name, None)


def install():
    if not _INSTALLED:
        _INSTALLED.append(_Observer())
        App.addDocumentObserver(_INSTALLED[0])
