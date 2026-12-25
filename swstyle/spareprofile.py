# SPDX-License-Identifier: LGPL-2.1-or-later
"""Deletes the profile object of an Extrude or Revolve (Selected Contours, From, Thin Feature, Flip side to cut) that
is no longer needed, without breaking the page it was switched off on.

FreeCAD's panel remembers the object its page opened with as the direction's reference. When that object is deleted
while the page is open, OK stops with "Object was deleted" in the Report view and the page stays open: Thin Feature,
From or Flip side to cut could be switched off in an edit, but not confirmed. So on an open page the object is only
taken out of the body and hidden, and it is deleted as the page closes, in the same undo step. FreeCAD's OK then
writes it as the reference once more: follow() puts the reference on the profile the feature has now."""
import FreeCAD as App
import FreeCADGui as Gui

from . import editobj

_FW_SEEN = set()
_waiting = []       # (document, object) names, deleted as the page closes
_watch = []


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _page_open(feature):
    if not App.GuiUp:
        return False
    try:
        return editobj.of(Gui.getDocument(feature.Document.Name).getInEdit()) is feature
    except Exception as err:
        _fw_log("spareprofile.py:page", err)
        return False


def remove(obj, feature):
    """Deletes obj, which was feature's profile; when feature's page is open, as that page closes."""
    doc = obj.Document
    body = obj.getParentGeoFeatureGroup()
    if body is not None:
        body.removeObject(obj)
    if not _page_open(feature):
        doc.removeObject(obj.Name)
        return
    try:
        obj.ViewObject.Visibility = False
        obj.ViewObject.ShowInTree = False
    except Exception as err:
        _fw_log("spareprofile.py:hide", err)
    _waiting.append((doc.Name, obj.Name))
    if not _watch:
        _watch.append(_Watch())
        Gui.addDocumentObserver(_watch[0])


def follow(feature):
    """feature's axis reference names an object that waits here: the same axis on its present profile instead."""
    axis = getattr(feature, "ReferenceAxis", None)
    if not axis or axis[0] is None or (feature.Document.Name, axis[0].Name) not in _waiting:
        return False
    from . import contours, flipside

    def move(old, new):
        if contours.is_helper(old) or contours.is_helper(new):
            contours._axis_to(feature, old, new)
        else:
            flipside._move_refs(feature, old, new)
    old, profile = axis[0], feature.Profile[0]
    sketch = old.Sketch if contours.is_helper(old) else old.getPropertyByName(flipside.PROP)
    move(old, sketch)
    if profile is not sketch:           # switched on again on the same page: a new object
        move(sketch, profile)
    return True


class _Watch:
    def slotResetEdit(self, vp):
        """After OK the undo step is still open here; after Cancel the undo is done and the object is in use again."""
        feature = editobj.of(vp)
        for item in list(_waiting):
            doc = App.listDocuments().get(item[0])
            if doc is not None and feature is not None and feature.Document is not doc:
                continue
            _waiting.remove(item)
            obj = doc.getObject(item[1]) if doc is not None else None
            if obj is None or obj.InList:
                continue
            try:
                doc.removeObject(obj.Name)
            except Exception as err:
                _fw_log("spareprofile.py:delete", err)
