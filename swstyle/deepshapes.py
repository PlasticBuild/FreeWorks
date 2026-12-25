# SPDX-License-Identifier: LGPL-2.1-or-later
"""A shape does not lie in ever more layers.

Part's cut and common wrap their result in a compound, around the one of the shape they started from. A plate that a macro
drills hole by hole, or a long chain of Part workbench cuts with Refine off, is a solid in as many compounds as there were
cuts. FreeCAD copies a shape one layer inside the other: for a drawing view, for Mass Properties, in FreeWorks' own tools. On
Windows, whose stack is small, 234 layers were too many for a view, and FreeCAD was gone with all that was not saved.

The layers mean nothing: each holds just the next one. As soon as an object's shape has more than LAYERS of them it gets the
innermost, which has the same faces and edges in the same order. So a chain of cuts of any length
stays below that, and a file made before is put right when it opens."""

import FreeCAD as App

LAYERS = 20                     # more than anything built by hand has: one or two
_FW_SEEN = set()
_OBSERVER = []
_BUSY = [False]
_LOOKED = set()                 # documents whose shapes were looked at after opening
_OTHERS = ("PartDesign::", "Sketcher::")        # one layer always
_TAKEN = ("PartDesign::FeatureBase", "PartDesign::Body")        # but these hold the shape that a body starts from


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def innermost(shape):
    """(the compound in shape's innermost layer, the number of layers around it)."""
    n = 0
    while shape.ShapeType == "Compound":
        inside = shape.childShapes()
        if len(inside) != 1 or inside[0].ShapeType != "Compound":
            break
        shape, n = inside[0], n + 1
    return shape, n


def deep(obj):
    """What obj's shape has in its innermost layer when it lies in too many, else None."""
    if _BUSY[0] or not obj.isDerivedFrom("Part::Feature") or (obj.TypeId.startswith(_OTHERS) and obj.TypeId not in _TAKEN):
        return None
    shape = obj.Shape
    if shape.isNull():
        return None
    inner, n = innermost(shape)
    return inner if n > LAYERS else None


def settle(obj):
    """Takes needless layers off obj's shape. True when there were too many."""
    inner = deep(obj)
    if inner is None:
        return False
    place = obj.Placement
    if not inner.Placement.isSame(place, 1e-12):        # moved inside its layers: one stays
        import Part
        inner.Placement = place.inverse().multiply(inner.Placement)
        inner = Part.makeCompound([inner])
        inner.Placement = place
    _BUSY[0] = True
    try:
        obj.Shape = inner
    finally:
        _BUSY[0] = False
    return True


class _Observer:
    def slotRecomputedObject(self, obj):
        try:
            settle(obj)                         # in the rebuild: what comes after obj starts from it
        except Exception as error:
            _fw_log("deepshapes.py:rebuilt", error)

    def slotChangedObject(self, obj, prop):
        if prop != "Shape" or _BUSY[0]:
            return
        try:                                    # a macro gives a plain shape object its shape; nothing rebuilds it
            doc = obj.Document
            if obj.TypeId == "Part::Feature" and not (doc.Restoring or doc.Transacting or doc.Recomputing):
                settle(obj)
        except Exception as error:
            _fw_log("deepshapes.py:changed", error)

    def slotBeforeRecomputeDocument(self, doc):
        opened(doc)                             # rebuilt before restorehook had its turn

    def slotDeletedDocument(self, doc):
        _LOOKED.discard(doc.Name)


def opened(doc):
    """The shapes that a file made before brings along, once."""
    if doc.Name in _LOOKED:
        return
    _LOOKED.add(doc.Name)
    try:
        found = [o for o in doc.Objects if deep(o) is not None]
        if not found:
            return
        # FreeCAD adds a letter to the names of the faces as it takes the shape, and touches what is built on them (a
        # fillet, a link in an assembly): nothing of that is another shape than before
        touched = {(o.Document.Name, o.Name) for o in _objects() if "Touched" in o.State}
        with _as_before():
            for o in found:
                settle(o)
            for o in _objects():
                if "Touched" in o.State and (o.Document.Name, o.Name) not in touched:
                    o.purgeTouched()
    except Exception as error:
        _fw_log("deepshapes.py:opened", error)


def _objects():
    return [o for d in App.listDocuments().values() for o in d.Objects]


def _as_before():
    """What was not edited still counts as not edited."""
    if App.GuiUp:
        from . import cleanopen
        return cleanopen.none_changed()
    import contextlib
    return contextlib.nullcontext()


def install():
    if not _OBSERVER:
        from . import restorehook
        _OBSERVER.append(_Observer())
        App.addDocumentObserver(_OBSERVER[0])
        restorehook.on_restored(opened)
