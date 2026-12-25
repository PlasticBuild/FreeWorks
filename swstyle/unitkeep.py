# SPDX-License-Identifier: LGPL-2.1-or-later
"""The document in front keeps its own unit system.

FreeCAD 26.3 gives the active document the unit system of any other open document that reports a change of its own
properties (its comment, its custom properties, a rename) or of how a property is shown (setEditorMode). Saving a part
changes the comment of an open assembly that uses it, so saving an inch part next to a millimeter assembly turned the
part to millimeters: 1 typed for a length meant 1 mm, and the next save kept it.

FreeCAD makes that change while it reports the other document's, right after the observers were told of it. So the
report says which change comes next, and that one change is put back at once. A change someone asks for comes from
another statement, and is left alone."""
import sys

import FreeCAD as App
from PySide import QtCore

UNITS = "UnitSystem"


def _fw_log(site, err):
    App.Console.PrintLog("FreeWorks: %s: %r\n" % (site, err))


def _at():
    """The Python statement FreeCAD was running when it called the slot that asks: its frame and instruction, None
    when FreeCAD was not called from Python."""
    caller = sys._getframe(1).f_back
    return None if caller is None else (id(caller), caller.f_lasti)


class _Watch:
    def __init__(self):
        self.due = None         # (document in front, its units, the other document's units, the statement)
        self.shown = None       # the document whose units FreeCAD must show again
        self.timer = QtCore.QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.settle)

    def _reported(self, doc, at):
        front = App.ActiveDocument
        self.due = None
        if front is not None and doc is not front and doc.UnitSystem != front.UnitSystem:
            self.due = (front, front.UnitSystem, doc.UnitSystem, at)
            self.timer.start(0)

    def slotChangedDocument(self, doc, prop):
        try:
            due = self.due
            if prop != UNITS or due is None or doc is not due[0]:
                self._reported(doc, _at())
                return
            self.due = None
            if doc.UnitSystem == due[2] and _at() == due[3]:
                doc.UnitSystem = due[1]
                self.shown = doc
                self.timer.start(0)
        except Exception as error:
            self.due = None
            _fw_log("unitkeep.py:document", error)

    def slotChangePropertyEditor(self, owner, prop):
        try:
            if not isinstance(owner, App.Document):
                owner = (owner if isinstance(owner, App.DocumentObject) else owner.Object).Document
            self._reported(owner, _at())
        except Exception as error:
            self.due = None
            _fw_log("unitkeep.py:property", error)

    def settle(self):
        """FreeCAD goes on to show the other document's units: show those of the document in front again."""
        self.due = None
        doc, self.shown = self.shown, None
        try:
            if doc is not None and App.ActiveDocument is doc:
                own = doc.getEnumerationsOfProperty(UNITS).index(doc.UnitSystem)
                if App.Units.getSchema() != own:
                    App.Units.setSchema(own)
        except Exception as error:
            _fw_log("unitkeep.py:settle", error)


_WATCH = []


def install():
    from . import fcprobe
    if not _WATCH and int(App.Version()[0]) > 1 and not fcprobe.cured("unitkeep"):      # FreeCAD 1.x is not watched
        _WATCH.append(_Watch())
        App.addDocumentObserver(_WATCH[0])
