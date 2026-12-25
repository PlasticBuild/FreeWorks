# SPDX-License-Identifier: LGPL-2.1-or-later
"""While a feature's page is open, its body is the active one.

FreeCAD's pages take a plane only from the view's active body. A part that was just opened has none, so Edit Feature
on an Extrude, Cut or Revolve let every plane click for Up To Surface go by without a word; with another body active
the planes of that one were taken and the feature's own refused. SolidWorks has no active body. What was active
before comes back as the page closes, so a new feature starts from the same body as without the edit.
"""
import FreeCAD as App
import FreeCADGui as Gui

from . import editobj

KEY = "pdbody"
_kept = {}          # document -> (the feature on the page, how the body that was active before is reached, or None)
_watch = []


def _fw_log(site, err):
    App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))


def _view(doc_name):
    view = Gui.getDocument(doc_name).ActiveView
    return view if hasattr(view, "setActiveObject") else None


def _body_of(obj):
    return next((p for p in obj.InList if p.TypeId == "PartDesign::Body" and obj in p.Group), None)


class _Edit:
    def slotInEdit(self, vp):
        try:
            obj = editobj.of(vp)
            if obj is None or not obj.isDerivedFrom("PartDesign::Feature"):
                return
            body, view = _body_of(obj), _view(obj.Document.Name)
            if body is None or view is None:
                return
            if view.getActiveObject(KEY) == body:
                return
            _before, top, path = view.getActiveObject(KEY, False)   # a component's body is reached through the assembly
            view.setActiveObject(KEY, body)
            _kept[obj.Document.Name] = (obj.Name, (top.Document.Name, top.Name, path) if top is not None else None)
        except Exception as err:
            _fw_log("activebody.py:open", err)

    def slotResetEdit(self, vp):
        try:
            obj = editobj.of(vp)
            if obj is None or _kept.get(obj.Document.Name, ("",))[0] != obj.Name:
                return
            before = _kept.pop(obj.Document.Name)[1]
            view, body = _view(obj.Document.Name), _body_of(obj)
            if view is None or view.getActiveObject(KEY) != body:
                return              # changed meanwhile, by the user or another tool: that counts
            top = None
            if before and before[0] in App.listDocuments():
                top = App.getDocument(before[0]).getObject(before[1])
            if top is not None and before[2]:
                view.setActiveObject(KEY, top, before[2])
            else:
                view.setActiveObject(KEY, top)
        except Exception as err:
            _fw_log("activebody.py:close", err)

    def slotDeletedDocument(self, gdoc):
        try:
            _kept.pop(gdoc.Document.Name, None)
        except Exception as err:
            _fw_log("activebody.py:deleted", err)


def install():
    if not _watch:
        _watch.append(_Edit())
        Gui.addDocumentObserver(_watch[0])
