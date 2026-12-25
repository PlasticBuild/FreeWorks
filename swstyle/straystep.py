# SPDX-License-Identifier: LGPL-2.1-or-later
"""Closes the undo step that FreeCAD opens by itself and leaves open.

FreeCAD 26.3: when an object is removed while no tool has a step open, and an earlier step knows that object, FreeCAD
makes a step of its own for it, "Delete", and does not close it. commitTransaction(), abortTransaction() and the next
openTransaction() do not close it either: all that was done from then on went into it. Cancel of a PropertyManager gave
nothing back, and one Undo took back all the work since.

Such a step is closed here once the work that made it is done. To remove an object of the add-on's own between two
steps still leaves a "Delete" in the Undo list: hide it instead while there are steps (multibody._drop).
"""
import FreeCAD as App

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _stray(doc):
    """doc has a step open that no tool or page opened. Steps belong to one document each: FreeCAD's own "Delete" here can
    end while a tool in another document has one open. Any other name may be that tool's work here: it ends with the tool."""
    if not doc.HasPendingTransaction or doc.getBookedTransactionID():
        return False
    tool = App.getActiveTransaction()
    return tool is None or (tool[0] != "Delete" and list(doc.UndoNames[:1]) == ["Delete"])


def close():
    """Closes the steps that no tool opened."""
    if not hasattr(App.Document, "getBookedTransactionID"):
        return                                  # before 26.3 openTransaction() closed it
    for doc in list(App.listDocuments().values()):
        try:
            if _stray(doc):
                doc.openTransaction("Delete")   # beginning and ending an empty step is what closes the open one
                App.closeActiveTransaction(False, doc.getBookedTransactionID())
        except Exception as err:
            _fw_log("straystep.py:close", err)


class _Watch:
    def __init__(self):
        self.left = False       # a step was left open and is not closed yet

    def _soon(self):
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, self._run)

    def _run(self):
        close()
        self.left = any(d.HasPendingTransaction and not d.getBookedTransactionID() for d in App.listDocuments().values())

    def slotOpenTransaction(self, doc, _name):
        if hasattr(doc, "getBookedTransactionID") and not doc.getBookedTransactionID():
            self.left = True
            self._soon()

    def _ended(self, _doc):
        if self.left:
            self._soon()
    slotCommitTransaction = slotAbortTransaction = _ended


_watch = None


def install():
    """Idempotent."""
    global _watch
    if _watch is None:
        _watch = _Watch()
        App.addDocumentObserver(_watch)
