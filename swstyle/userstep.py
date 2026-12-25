# SPDX-License-Identifier: LGPL-2.1-or-later
"""What follows from a user's change, in the user's own Undo step.

FreeCAD tells observers of a change while it is being made, often one property at a time (a drag sets X, then Y). Work done
later from a timer is outside the user's step: one Undo then takes back the change and leaves what followed from it.
A Follow keeps what changed until the step is about to close, and does the work then, still in the step. A change that
is in no step (a script's) is followed from a timer; what Undo and Redo change needs no following, and Cancel drops it.
"""

import FreeCAD as App
from PySide import QtCore

_ALL = []
_OBSERVER = []


class Follow:
    """work(document, {key: value}) is called once for the changes queued with add()."""

    def __init__(self, work):
        self.work = work
        self.waiting = {}               # {document name: {key: value}}
        self.busy = False
        _ALL.append(self)
        if not _OBSERVER:
            _OBSERVER.append(_Steps())
            App.addDocumentObserver(_OBSERVER[0])

    def add(self, doc, key, value=None):
        """value: kept with the key; a set is joined to the one already there."""
        if self.busy or doc.Transacting or doc.Restoring:
            return
        items = self.waiting.setdefault(doc.Name, {})
        if isinstance(value, set) and key in items:
            value = items[key] | value
        items[key] = value
        if not doc.HasPendingTransaction:
            QtCore.QTimer.singleShot(0, self.run)

    def waits(self, doc, key):
        return key in self.waiting.get(doc.Name, ())

    def run(self, in_step=False):
        for name in list(self.waiting):
            doc = App.listDocuments().get(name)
            if doc is not None and bool(doc.HasPendingTransaction) != in_step:
                continue
            items = self.waiting.pop(name)
            if doc is None:
                continue
            self.busy = True
            try:
                self.work(doc, items)
            except Exception as error:
                App.Console.PrintLog("FreeCAD userstep: %s\n" % error)
            finally:
                self.busy = False


class _Steps:
    def slotBeforeCloseTransaction(self, abort):
        for f in _ALL:
            if not abort:
                f.run(in_step=True)

    def slotAbortTransaction(self, doc):
        for f in _ALL:
            f.waiting.pop(doc.Name, None)


# --------------------------------------------------------------------------- properties that belong together
def keep_together(o, props):
    """The step under way gets all of props as they are now: some of them are written later, outside a step, and Undo
    must not give back only the others."""
    for p in props:
        if p in o.PropertiesList:
            value = getattr(o, p)
            if isinstance(value, str) and o.getTypeIdOfProperty(p) == "App::PropertyString":
                setattr(o, p, value + " ")          # FreeCAD skips a text that is the same
            setattr(o, p, value)
