# SPDX-License-Identifier: LGPL-2.1-or-later
"""Faces, planes, vertices and bodies of another body, for the ends and the start of an extrude.

FreeCAD reads the face an extrude goes up to in the coordinates of the body that face is in, and forgets where that body
stands. When it was moved or turned the extrude ends at the wrong place without a message. So the feature is given such
a pick through a hidden copy in its own body (refplane.datum_ref): the copy has the same element names, stands where the
other body stands, and is made again when that body moves. What names or shows the pick uses source().
"""
import FreeCAD as App

SWITCH = "EndsOnMovedBody"      # Mod/FreeWorks: off = a plain link, as before


def _fw_log(site, err):
    App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))


def source(obj):
    """What the user picked: the object itself, or the one a hidden copy stands for."""
    from . import weattach
    name = getattr(obj, "FwDatumRef", "") if obj is not None else ""
    return weattach.source(obj.Document.getObject(name) or obj if name else obj)


def is_plane(obj):
    return obj.TypeId == "PartDesign::Plane" or obj.isDerivedFrom("App::Plane")


def here(feature, obj, sub=""):
    """(object, element) for a pick, as feature can use it: the pick itself, or the same element of its copy. (None, ""),
    with a message on the page, when what is picked is made from the feature's own body and stands elsewhere."""
    try:
        from . import ownframe, refplane
        body = feature.getParentGeoFeatureGroup()
        if obj is None or body is None or body.TypeId != "PartDesign::Body" or obj.Document is not feature.Document \
                or not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True):
            return obj, sub
        owner = obj.getParentGeoFeatureGroup()
        if obj.TypeId == "PartDesign::Body" or owner is None or owner.TypeId != "PartDesign::Body":
            owner = obj             # a body, or a solid beside the bodies
        if owner is body or ownframe._from(obj) is not None:    # a surface beside the bodies already stands for it
            return obj, sub
        if refplane.made_from(obj, body, feature):          # a copy would go round in a circle
            if refplane._frame_of(obj).isSame(body.getGlobalPlacement(), 1e-9):
                return obj, sub         # right as it is; when that body is moved later, strays() tells
            refplane.refuse(obj)
            return None, ""
        return refplane.datum_ref(obj, sub, body, always=True)
    except Exception as err:
        _fw_log("otherbody.py:here", err)
        return obj, sub


def whole(feature, obj):
    """The body obj belongs to as it is now, for Up To Body; None as in here()."""
    from . import upbody
    now, other = upbody._current(obj, feature), upbody._body_of(obj)
    copy = here(feature, other or now)[0]
    return now if copy is other else copy


def gone(feature):
    """Whether what the feature starts from or ends at was in another body and is no longer in the part. FreeCAD keeps
    the last shape of the copy, so the feature itself stays as it was."""
    from . import refplane
    return any(getattr(copy, "FwDatumRef", "") and not refplane.reads(copy)
               for near in feature.OutList for copy in [near] + near.OutList)   # (a vertex: through its hidden plane;
                                                                                # From: through the profile)


def astray(feature):
    """Whether a copy still stands where the other body was before that was put into a part (refplane.mend can't help when
    a body in that part is made from this one)."""
    from . import refplane
    body = feature.getParentGeoFeatureGroup()
    return body is not None and any(
        getattr(copy, "FwDatumRef", "") and refplane.off_its_way(copy) and
        not refplane._frame_of(feature.Document.getObject(copy.FwDatumRef)).isSame(body.getGlobalPlacement(), 1e-9)
        for near in feature.OutList for copy in [near] + near.OutList)


def placed(feature, obj):
    """What moves obj's shape, as FreeCAD reads it for feature, to where obj stands; None when it is there already."""
    from . import refplane
    body = feature.getParentGeoFeatureGroup()
    if obj is None or body is None or obj.getParentGeoFeatureGroup() is body or obj is body or \
            obj.Document is not feature.Document or \
            not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True):
        return None
    frame = obj.getGlobalPlacement().multiply(obj.Placement.inverse()) if obj.TypeId == "PartDesign::Body" else \
        refplane._frame_of(obj)
    way = body.getGlobalPlacement().inverse().multiply(frame)
    return None if way.isIdentity(1e-9) else way


def tidy(feature):
    """The copies that nothing uses any more go."""
    try:
        from . import refplane
        refplane.tidy(feature.Document, feature.getParentGeoFeatureGroup())
    except Exception as err:
        _fw_log("otherbody.py:tidy", err)


class _Watch:
    def slotUndoDocument(self, doc, *_):
        try:
            from . import refplane
            refplane.mend(doc)
        except Exception as err:
            _fw_log("otherbody.py:mend", err)

    slotRedoDocument = slotAbortTransaction = slotUndoDocument

    def slotBeforeRecomputeDocument(self, doc):
        try:
            from . import refplane
            refplane.mend(doc, back=False)      # a body was put into a part, or taken out of one
        except Exception as err:
            _fw_log("otherbody.py:before", err)


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Watch()
        App.addDocumentObserver(WATCH[0])
