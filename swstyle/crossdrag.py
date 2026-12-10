# SPDX-License-Identifier: LGPL-2.1-or-later
"""crossdrag-050: drag a feature from one part window into another part's window to copy it there.

SolidWorks, two part windows tiled: a feature dragged from one part's FeatureManager tree and dropped
on a face of the other part (its window) is copied into that part: Extrude, Cut, Revolve, Hole
Wizard holes onto a flat face (the sketch comes along, relations to the first part's geometry are
dropped after the Copy Confirmation), Fillet and Chamfer onto an edge. A feature cannot be moved
to another part, so no Ctrl is needed there.

FreeWorks' tree drag copy (treedrag, featurecopy050-r3) worked inside one part only: "Not done:
copying into ANOTHER part window". Over another part's window the drag showed "no drop".

With this on (and FeatureCopyDrag on, which arms the tree drag):
  * the dragged feature is the one from the window the drag started in, wherever the pointer goes;
  * over another part's window, that window becomes active and the face or edge under the pointer is
    picked, as in the first part; Ctrl is not needed there;
  * the drop copies into the other part's body: the sketch is copied, its links to the first part
    dropped (external geometry after the Copy Confirmation, as in one part), attached to the face with
    the middle of its geometry at the drop point; the feature is copied onto it, its other links to
    the first part cleared (an origin axis or plane becomes the same one of the new part); Fillet and
    Chamfer go onto the edge or face of the new part as it is now. One undo step in the new part.
Assemblies and drawings are not drop targets here. Same-part drops are as before.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/FeatureCopyAcrossWindows (bool; read at start-up).
treedrag.py is not edited: its arm, _dragged, _view_for, _ctrl, plan and copy are wrapped at start-up.
"""
import time

import FreeCAD as App

PARAM = "FeatureCopyAcrossWindows"
ORIGINAL = {}
SOURCE = {"doc": None, "names": None, "t": 0.0}
LIFE = 120.0          # s: a drag older than this is not ours any more


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _td():
    from . import treedrag
    return treedrag


def _is_part_doc(doc):
    try:
        objs = doc.Objects
    except Exception:
        return False
    if any(o.TypeId in ("Assembly::AssemblyObject", "TechDraw::DrawPage") for o in objs):
        return False
    return any(o.TypeId == "PartDesign::Body" for o in objs)


def _source_doc():
    doc = SOURCE["doc"]
    if doc is None or time.time() - SOURCE["t"] > LIFE:
        return None
    try:
        doc.Name
    except Exception:
        return None
    return doc


def across(target_doc):
    """True when a drop on target_doc is a drop into another part than the one dragged from."""
    src = _source_doc()
    return src is not None and target_doc is not None and target_doc is not src and _is_part_doc(target_doc)


# --------------------------------------------------------------------------- wraps of treedrag
def arm():
    """A tree drag is starting: it starts in the active document's window."""
    SOURCE.update(doc=App.ActiveDocument, t=time.time())
    return ORIGINAL["arm"]()


def _dragged(mime):
    src = _source_doc()
    if src is None or src is App.ActiveDocument:
        return ORIGINAL["_dragged"](mime)
    td = _td()
    try:
        if not mime.hasFormat(td.MIME):
            return None
        names = [n for n in bytes(mime.data(td.MIME)).decode().split("\n") if n]
        return src.getObject(names[0]) if len(names) == 1 else None
    except Exception:
        return None


def _view_for(widget, doc):
    view = ORIGINAL["_view_for"](widget, doc)
    if view is not None:
        return view
    try:
        import FreeCADGui as Gui
        gdoc = Gui.ActiveDocument            # _view_for made the window under the pointer active
        if gdoc is not None and across(gdoc.Document):
            return gdoc.ActiveView
    except Exception:
        pass
    return None


def _ctrl(event):
    try:
        import FreeCADGui as Gui
        gdoc = Gui.ActiveDocument
        if gdoc is not None and across(gdoc.Document):
            return True                      # into another part: always a copy
    except Exception:
        pass
    return ORIGINAL["_ctrl"](event)


def target_of(obj):
    """(body, feature whose faces are under the pointer) of the part dropped on, or (None, None)."""
    td = _td()
    if obj is None:
        return None, None
    if obj.TypeId == td.BODY:
        return obj, obj.Tip
    body = td.body_of(obj)
    return (body, obj) if body is not None else (None, None)


def plan(feat, obj, comp):
    if feat is None or obj is None or obj.Document is feat.Document:
        return ORIGINAL["plan"](feat, obj, comp)
    td = _td()
    kind = td.kind_of(feat)
    if kind is None:
        return None, "Extrude, Cut, Revolve, Hole, Fillet and Chamfer features copy to another part"
    body, target = target_of(obj)
    if body is None or target is None:
        return None, "Drop %s on a face of a part's body" % feat.Label
    comp = comp or ""
    if kind == "sketch":
        if not comp.startswith("Face"):
            return None, "Drop %s on a flat face" % feat.Label
        if not td._planar(td._element(target, comp)):
            return None, "%s is not flat" % comp
        return target, None
    if target is not body.Tip:
        return None, "Drop %s on the part as it is now (roll forward first)" % feat.Label
    if not (comp.startswith("Edge") or comp.startswith("Face")):
        return None, "Drop %s on an edge" % feat.Label
    return target, None


def _origin_twin(obj, body):
    """The same origin axis / plane (by its Role) of body's origin, else None."""
    role = getattr(obj, "Role", None)
    origin = getattr(body, "Origin", None)
    if not role or origin is None:
        return None
    for o in getattr(origin, "OriginFeatures", []) or []:
        if getattr(o, "Role", None) == role:
            return o
    return None


def relink(new, body, old_sketch, new_sketch):
    """Links of the copied feature new that still point into another document: the old sketch becomes the new
    one, an origin feature its twin in body, anything else is cleared. Returns the names of the cleared links."""
    cleared = []
    for prop in new.PropertiesList:
        try:
            kind = new.getTypeIdOfProperty(prop)
        except Exception:
            continue
        if not kind.startswith("App::PropertyLink") or prop in ("Profile", "BaseFeature", "_Body"):
            continue
        try:
            value = getattr(new, prop)
        except Exception:
            continue
        if value is None or value == [] or value == ():
            continue
        obj, subs = (value[0], value[1]) if isinstance(value, tuple) and len(value) == 2 and \
            not isinstance(value[0], tuple) else (value, None)
        if not hasattr(obj, "Document") or obj.Document is new.Document:
            continue
        if obj is old_sketch:
            swap = new_sketch
        else:
            swap = _origin_twin(obj, body)
        try:
            if swap is None:
                setattr(new, prop, None)
                cleared.append(prop)
            else:
                setattr(new, prop, (swap, subs) if subs is not None else swap)
        except Exception:
            cleared.append(prop)
    return cleared


def cross_copy(feat, obj, comp, point=None, ask=None):
    """treedrag.copy for a drop on another part: (new feature, None) or (None, why not)."""
    td = _td()
    target, why = plan(feat, obj, comp)
    if target is None:
        return None, why
    kind = td.kind_of(feat)
    sketch = td.profile_sketch(feat) if kind == "sketch" else None
    if sketch is not None and td.outside_refs(sketch):
        text = ("The sketch of %s refers to other geometry of its part. The copy cannot keep those "
                "relations. Delete them in the copy?" % feat.Label)
        if ask is not None and not ask(text):
            return None, "Copy cancelled"
    body, _t = target_of(obj)
    doc = body.Document
    old_tip = body.Tip
    doc.openTransaction("Copy %s" % feat.Label)
    try:
        new_sketch = None
        if kind == "sketch":
            new_sketch = doc.copyObject(sketch, False)
            td._drop_outside(new_sketch)
            try:
                new_sketch.AttachmentSupport = None
            except Exception:
                pass
            body.addObject(new_sketch)
            td._place(new_sketch, target, comp, point)
        new = doc.copyObject(feat, False)
        if kind == "sketch":
            subs = feat.Profile[1] if isinstance(feat.Profile, (tuple, list)) else []
            new.Profile = (new_sketch, list(subs) if subs else [""])
        else:
            new.Base = (target, [comp])
        relink(new, body, sketch, new_sketch)
        body.addObject(new)
        doc.recompute()
        td._show_only(new, old_tip, new_sketch)
        doc.commitTransaction()
        return new, None
    except Exception as err:
        doc.abortTransaction()
        return None, "Could not copy %s: %s" % (feat.Label, err)


def copy(feat, obj, comp, point=None, ask=None):
    if feat is not None and obj is not None and obj.Document is not feat.Document:
        return cross_copy(feat, obj, comp, point, ask)
    return ORIGINAL["copy"](feat, obj, comp, point, ask)


NAMES = ("arm", "_dragged", "_view_for", "_ctrl", "plan", "copy")


def install():
    """Wrap treedrag (featurecopy050-r3); True when on."""
    if not enabled():
        return False
    td = _td()
    mine = globals()
    for n in NAMES:
        if getattr(td, n) is not mine[n]:
            ORIGINAL.setdefault(n, getattr(td, n))
            setattr(td, n, mine[n])
    return True
