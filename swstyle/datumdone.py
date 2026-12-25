# SPDX-License-Identifier: LGPL-2.1-or-later
"""OK or Cancel on the page of a reference plane, axis, point or coordinate system ends its Edit Feature.

FreeCAD 26.3 closes the page but goes on counting the plane as being edited. The next Edit Feature then first ends that old
edit, and its own Undo step with it: Cancel kept the new size of an Extrude, and there was nothing to undo either.
So the edit is ended as soon as the page is gone.
"""
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

KINDS = "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point", "PartDesign::CoordinateSystem"
EVERY = 20         # ms

_watch = []
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _look(doc, name, seen):
    """Until the edit is over. seen: its page has been there."""
    try:
        if App.listDocuments().get(name) is not doc:
            return
        view = Gui.getDocument(name)
        edited = view.getInEdit()
        if edited is None or edited.Object.TypeId not in KINDS:
            return
        if Gui.activeDocument() != view:
            pass            # (activeDialog() is the page of the file in front)
        elif Gui.Control.activeDialog():
            seen = True
        elif seen and not doc.HasPendingTransaction:
            view.resetEdit()
            return
        QtCore.QTimer.singleShot(EVERY, lambda: _look(doc, name, seen))
    except Exception as err:
        _fw_log("datumdone", err)


class _Watch:
    def slotInEdit(self, view):
        try:
            if view.Object.TypeId in KINDS:
                doc = view.Object.Document
                QtCore.QTimer.singleShot(0, lambda: _look(doc, doc.Name, False))
        except Exception as err:
            _fw_log("datumdone begin", err)


def install():
    if not _watch:
        _watch.append(_Watch())
        Gui.addDocumentObserver(_watch[0])
