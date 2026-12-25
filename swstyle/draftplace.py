# SPDX-License-Identifier: LGPL-2.1-or-later
"""A Draft is right the first time it is built.

FreeCAD's Draft (26.3) brings the neutral plane and the direction of pull into its own coordinates with the Placement it
had before the rebuild, and only then takes over the Placement of the feature it stands on. So a new Draft on a part whose
first sketch is not on the Top Plane was built about a wrong plane (or failed), and so was every Draft right after the
sketch under it had moved. The next rebuild put it right, and the part changed its shape without a reason. Here the Draft
stands where its base stands before it is built.

FreeCAD also pulls along the plane's own axis, whichever way the face looks. When the part's first sketch goes to another
plane, that axis can turn round, and the walls then leaned the other way. A Draft made since this fix keeps the way its
walls lean (hidden property FwPullOut).

Switch DraftRightAtOnce (Mod/FreeWorks, on)."""

import FreeCAD as App

DRAFT = "PartDesign::Draft"
OUT = "FwPullOut"

_made = set()       # (document, feature) made in this session


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD draftplace %s: %s\n" % (site, err))
    except Exception:
        pass


def on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DraftRightAtOnce", True)
    except Exception:
        return True


def _under(draft):
    link = draft.Base
    return link[0] if link else None


def stand(draft):
    """The Draft gets the Placement of the feature it stands on. True when that turned it."""
    base = _under(draft)
    if base is None or not hasattr(base, "Placement") or draft.Placement == base.Placement:
        return False
    turned = not draft.Placement.Rotation.isSame(base.Placement.Rotation, 1e-9)
    draft.Placement = base.Placement
    return turned


def _pulls_out(draft):
    """True when the walls narrow the way the neutral face looks, None when that says nothing (a plane, an axis)."""
    from . import partingdraft
    turned = getattr(partingdraft, "turned", None)
    link = draft.NeutralPlane
    if turned is None or not link or draft.PullDirection:
        return None
    obj, subs = link
    if not subs or not subs[0].startswith("Face") or "?" in subs[0] or getattr(obj, "Shape", None) is None:
        return None
    return bool(draft.Reversed) == bool(turned(obj, subs[0]))


def note(draft):
    """Keeps the way the walls lean with the Draft."""
    marked = OUT in draft.PropertiesList
    if not marked and (draft.Document.Name, draft.Name) not in _made:
        return
    out = _pulls_out(draft)
    if out is None:
        if marked:
            draft.removeProperty(OUT)
        return
    if not marked:
        draft.addProperty("App::PropertyBool", OUT, "Draft", "The walls narrow the way the neutral face looks", 0, True, True)
    if not marked or getattr(draft, OUT) != out:
        setattr(draft, OUT, out)


def hold(draft):
    """The part under the Draft was built again on another plane: its walls lean the way they did."""
    if OUT not in draft.PropertiesList:
        return
    out = _pulls_out(draft)
    if out is not None and out != getattr(draft, OUT):
        draft.Reversed = not draft.Reversed


class _Observer(object):
    def slotCreatedObject(self, obj):
        if obj.TypeId == DRAFT and not getattr(obj.Document, "Restoring", False):
            _made.add((obj.Document.Name, obj.Name))

    def slotChangedObject(self, obj, prop):
        if prop not in ("Base", "NeutralPlane", "Reversed") or obj.TypeId != DRAFT:
            return
        doc = obj.Document
        if any(getattr(doc, state, False) for state in ("Restoring", "Transacting", "Recomputing")) or not on():
            return
        try:
            if prop == "Base":
                stand(obj)
            else:
                note(obj)
        except Exception as err:
            _fw_log("changed", err)

    def slotRecomputedObject(self, obj):
        try:
            if not obj.isDerivedFrom("PartDesign::Feature") or not on():
                return
            for other in obj.InList:
                if other.TypeId == DRAFT and _under(other) is obj:
                    if stand(other):
                        hold(other)
        except Exception as err:
            _fw_log("built", err)

    def slotDeletedObject(self, obj):
        _made.discard((obj.Document.Name, obj.Name))

    def slotDeletedDocument(self, doc):
        for key in [k for k in _made if k[0] == doc.Name]:
            _made.discard(key)


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Observer()
        App.addDocumentObserver(WATCH[0])
