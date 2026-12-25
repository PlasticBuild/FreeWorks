# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sheet metal features stay in the chain of features (0.5.5).

An Edge Flange, Hem, Sketched Bend... keeps the sheet it is built on in its own link, baseObject. FreeCAD puts the
feature before it in BaseFeature when a step is put in, moved or deleted there, as it does for a Fillet, but baseObject
stayed where it was: a cut put in before an Edge Flange was gone from the finished part without a message. Here
baseObject goes with BaseFeature while the two are the same feature. The guard (persistrefs) then finds the picked edges
on the new sheet, as it does for a Fillet. That is after the rebuild, though: the first build took another edge that had the
old number then, failed, and FreeWorks asked whether to repair a feature that was right a moment later. So an edge or
face that is where it was gets its new number before the feature is built (_numbers).

Switch (Mod/FreeWorks, default on): SheetMetalFollowsBase.
"""
import FreeCAD as App
import Part

_FW_SEEN = set()
_was = {}       # (document, feature) -> its BaseFeature was its baseObject: the latter follows
_moved = {}     # (document, feature) -> what it was on, until it is built: the picked edges or faces
_busy = []


def _fw_log(site, err):
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def followed():
    """The guard follows picked edges by their history (reliable-edits). Without it a picked edge's number would be taken
    for another edge on the new sheet."""
    from . import persistrefs
    return hasattr(persistrefs, "_by_history")


def on():
    return followed() and \
        App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SheetMetalFollowsBase", True)


def _ours(obj, prop):
    return prop == "BaseFeature" and obj.isDerivedFrom("PartDesign::FeaturePython") and \
        "baseObject" in obj.PropertiesList and not obj.Document.Transacting and not obj.Document.Restoring


def _place(shape, name, old):
    """The name of the element of shape that lies on old, the one that was picked; name when there is none."""
    kind = name.split(".")[-1].lstrip("?").rstrip("0123456789")
    best, most = name, 0.0
    try:
        if kind == "Edge":
            for i, e in enumerate(shape.Edges):
                if e.Length <= most or not e.BoundBox.intersect(old.BoundBox) and old.distToShape(e)[0] > 1e-6:
                    continue
                span = e.LastParameter - e.FirstParameter
                if all(old.distToShape(Part.Vertex(e.valueAt(e.FirstParameter + span * k / 4)))[0] < 1e-6 for k in range(5)):
                    best, most = "Edge%d" % (i + 1), e.Length
        elif kind == "Face":
            box = App.BoundBox(old.BoundBox)
            box.enlarge(1e-3)
            for i, f in enumerate(shape.Faces):
                if f.Area > most and f.Surface.TypeId == old.Surface.TypeId and box.intersect(f.BoundBox):
                    area = old.common(f).Area
                    if area > most + 1e-9:
                        best, most = "Face%d" % (i + 1), area
    except Exception as err:
        _fw_log("smbaselink.py:place", err)
        return name
    return best


def _numbers(obj):
    """Gives obj's picks their numbers on the sheet it is on now, as far as they are where they were."""
    base, picks = obj.baseObject[0], _moved.get((obj.Document.Name, obj.Name))
    if not picks or base.Shape.isNull() or "Invalid" in base.State:
        return
    names = list(obj.baseObject[1])
    if len(names) != len(picks):
        return
    now = [_place(base.Shape, name, old) for name, old in zip(names, picks)]
    if len(set(now)) == len(now) and now != names:
        _set(obj, base, now)


def _set(obj, base, names):
    _busy.append(obj)
    try:
        obj.baseObject = (base, names)
    finally:
        _busy.pop()


def _picked(obj):
    """The edges or faces that obj was picked on, or [] when one of them is lost already."""
    if not obj.baseObject or obj.baseObject[0] is None or obj.baseObject[0].Shape.isNull():
        return []
    out = []
    for sub in obj.baseObject[1]:
        name = sub.split(".")[-1]
        if not name.startswith(("Edge", "Face")):
            return []
        out.append(obj.baseObject[0].Shape.getElement(name))
    return out


class _Observer:
    def slotBeforeChangeObject(self, obj, prop):
        if prop != "BaseFeature":
            return
        try:
            if _ours(obj, prop) and obj.BaseFeature is not None:
                # taken out of the body it has none, and gets one again when it is put in at another place
                key = obj.Document.Name, obj.Name
                _was[key] = bool(obj.baseObject) and obj.baseObject[0] is obj.BaseFeature
                if _was[key] and key not in _moved:
                    _moved[key] = _picked(obj)
        except Exception as err:
            _fw_log("smbaselink.py:before", err)

    def slotChangedObject(self, obj, prop):
        if prop == "baseObject" and _moved and not _busy and not obj.Document.Recomputing:
            key = obj.Document.Name, obj.Name
            if key not in _was:                 # (else it is only put on its new base)
                _moved.pop(key, None)           # picked anew
        if prop != "BaseFeature":
            return
        try:
            if _ours(obj, prop) and obj.BaseFeature is not None:
                key = obj.Document.Name, obj.Name
                if _was.pop(key, False) and on():
                    _set(obj, obj.BaseFeature, list(obj.baseObject[1]) if obj.baseObject else [])
                    _numbers(obj)
                else:
                    _moved.pop(key, None)
        except Exception as err:
            _fw_log("smbaselink.py:follow", err)

    def slotRecomputedObject(self, obj):
        if not _moved:
            return
        try:
            _moved.pop((obj.Document.Name, obj.Name), None)
            for doc, name in list(_moved):
                user = obj.Document.getObject(name) if doc == obj.Document.Name else None
                if user is not None and user.baseObject and user.baseObject[0] is obj:
                    _numbers(user)
        except Exception as err:
            _fw_log("smbaselink.py:numbers", err)

    def slotUndoDocument(self, doc):
        for key in [k for k in _moved if k[0] == doc.Name]:
            del _moved[key]

    slotRedoDocument = slotAbortTransaction = slotUndoDocument

    def slotDeletedDocument(self, doc):
        self.slotUndoDocument(doc)
        for key in [k for k in _was if k[0] == doc.Name]:
            del _was[key]


_observer = [None]


def register():
    if _observer[0] is None:
        _observer[0] = _Observer()
        App.addDocumentObserver(_observer[0])
