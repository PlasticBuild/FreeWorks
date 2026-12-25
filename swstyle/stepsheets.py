# SPDX-License-Identifier: LGPL-2.1-or-later
"""A table (spreadsheet) that is made and deleted again within one step.

FreeCAD 26.3 closes by itself, with whatever was not saved, at the Undo or Cancel of such a step: the table is thrown away
at once, and the cells that go with it are then written into the step as changes of an object that is no longer there.
FreeCAD without any add-on does it too. A part's copy in another configuration has such a table in it.

Emptied while it still is in the file, the table leaves nothing behind for the step to look at. Tables from an earlier step
keep their cells: Undo brings those back whole."""
import FreeCAD as App

_made = {}          # document's name: the IDs of the tables made in its open step
_installed = [False]


class _Watch:
    def slotOpenTransaction(self, doc, _name):
        _made.pop(doc.Name, None)

    def slotCommitTransaction(self, doc):
        _made.pop(doc.Name, None)

    slotAbortTransaction = slotDeletedDocument = slotCommitTransaction

    def slotCreatedObject(self, obj):
        doc = obj.Document
        if obj.TypeId == "Spreadsheet::Sheet" and doc.HasPendingTransaction and not doc.Transacting:   # (not by Undo or Redo)
            _made.setdefault(doc.Name, set()).add(obj.ID)

    def slotDeletedObject(self, obj):
        made = _made.get(obj.Document.Name)
        if made and obj.ID in made:
            made.discard(obj.ID)
            obj.clearAll()


def install():
    if not _installed[0]:
        _installed[0] = True
        App.addDocumentObserver(_Watch())
