# SPDX-License-Identifier: LGPL-2.1-or-later
"""A drawing's dimensions stay in the drawing's own units.

FreeCAD writes a dimension's text when it draws it, in the unit system in force, and that is the one of the document in
front. So an inch drawing beside a millimeter part showed 100.00 for 3.94 once the part had changed, and a DXF written
with the part in front did too. Here a dimension (or a table) drawn in another document's units is drawn again in its
own, and an export or a print is made in the drawing's."""
import contextlib

import FreeCAD as App

KINDS = ("TechDraw::DrawViewDimension", "TechDraw::DrawViewSpreadsheet")
_WAITING = set()


def _fw_log(site, err):
    App.Console.PrintLog("FreeWorks: %s: %r\n" % (site, err))


def schema_of(doc):
    from . import unitspage
    return unitspage.schema_of(doc)


def others_units(doc):
    """True when what is drawn now would be written in another document's units."""
    return App.Units.getSchema() != schema_of(doc)


@contextlib.contextmanager
def in_units_of(doc):
    """doc's unit system in force meanwhile, as if doc were in front."""
    if doc is None or not others_units(doc):
        yield
        return
    front, was = App.ActiveDocument, App.Units.getSchema()
    App.Units.setSchema(schema_of(doc))
    try:
        yield
    finally:
        now = App.ActiveDocument        # an export brings the sheet's window to the front
        App.Units.setSchema(was if now is front else schema_of(now))


def shown(value, doc):
    """A value of a table as doc shows it."""
    with in_units_of(doc):
        return str(getattr(value, "UserString", value))


def redraw(doc):
    """The drawing's dimensions and tables drawn again in its own units: no Undo step, no rebuild of the views, and the
    file is not marked as changed for it."""
    from .cleanfiles import _keep_modified, _modified
    was = _modified(doc)
    with in_units_of(doc):
        for kind in KINDS:
            for o in doc.findObjects(kind):
                o.recompute()
    _keep_modified(doc, was)


def _redraw_later(name):
    _WAITING.discard(name)
    doc = App.listDocuments().get(name)
    try:
        if doc is not None:
            redraw(doc)
    except Exception as error:
        _fw_log("drawunits.py:redraw", error)


class _Observer:
    def slotRecomputedObject(self, obj):
        if any(obj.isDerivedFrom(kind) for kind in KINDS):
            doc = obj.Document
            if doc.Name not in _WAITING and others_units(doc):
                self.later(doc)

    def slotChangedObject(self, obj, prop):
        if prop in ("X", "Y", "FormatSpec", "Arbitrary"):       # drawn again without a rebuild
            self.slotRecomputedObject(obj)

    def slotChangedDocument(self, doc, prop):
        if prop == "UnitSystem" and doc.findObjects("TechDraw::DrawPage"):
            if not (doc.Restoring or doc.Transacting):
                from . import drawlayout
                for page in doc.findObjects("TechDraw::DrawPage"):
                    drawlayout.refresh_fields(page)
            if doc.Name not in _WAITING:
                self.later(doc)

    def later(self, doc):
        from PySide import QtCore
        from . import drawready
        name = doc.Name
        _WAITING.add(name)
        QtCore.QTimer.singleShot(0, lambda: drawready.when_drawn(lambda: _redraw_later(name)))


_OBSERVER = []


def install():
    if not _OBSERVER and App.GuiUp and hasattr(App.Units, "setSchema"):
        _OBSERVER.append(_Observer())
        App.addDocumentObserver(_OBSERVER[0])
