# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Section View and Detail View on TechDraw, with their PropertyManagers.

- Section View: Cutting Line Vertical, Horizontal or Auxiliary (two clicks: a point and the line's angle); a click in a
  view puts the cutting line there, and with Auto-start section view on the next click places the section on that
  side. Then Flip Direction, the Label (the sheet's Next view label, A, B, ...), Display Style and Scale.
- Detail View: a click in a view sets the circle's centre, the next its size, the next places the detail view.
  Label, Full outline (the circle around the detail), Pin position, Scale (twice the parent's, as SolidWorks starts).

A click on the sheet maps into the view's model: view geometry = (sheet - view centre) / scale, with the model's
bounding-box centre at the geometry origin.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import math
import sys

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import cosmeticsafe
from . import drawcrop
from . import drawcut
from . import drawings as D
from . import drawlive as DL
from . import symbolbox
from . import drawcutends, drawplacing, drawunfold

V = App.Vector


# --------------------------------------------------------------------------- view geometry
def view_scale(v):
    try:
        return float(v.getScale())
    except Exception:
        return float(v.Scale)


def view_extent(v):
    """(width, height) of a view on the sheet, mm (its visible lines; 40 x 40 until TechDraw has them)."""
    xs, ys = [], []
    try:
        for e in v.getVisibleEdges() or []:
            bb = e.BoundBox
            xs += [bb.XMin, bb.XMax]
            ys += [bb.YMin, bb.YMax]
    except Exception as _fw_err:
        _fw_log("drawviews.py:53", _fw_err)
    if not xs:
        return 40.0, 40.0
    return max(xs) - min(xs), max(ys) - min(ys)


# --------------------------------------------------------------------------- a model drawn as its parts
# TechDraw cuts a detail view out of its parent view's shape one source object at a time. An assembly given as one
# object (the assembly, or asmdrawing's view model) is cut as one compound, which also splits every part where it
# touches the next: 7.4 s for the excavator's detail. Given as its parts it is 2.7 s, the same lines. So an
# assembly view lists hidden "model parts" (one per child shape of the model) as its XSource, and the drawing code
# reads the model back through xsource() / source_shapes(). Drawings saved before this (XSource = the model)
# still read and draw as they did.
MODEL_PART = "FwModelPart"
_SYNC = set()


def is_model_part(o):
    return getattr(o, "SWKind", "") == MODEL_PART


def unsplit(objs):
    """objs with each model part replaced by its model (once, in order)."""
    out = []
    for o in objs or []:
        if is_model_part(o):
            o = getattr(o, "SWModel", None)
            if o is None:
                continue
        if o not in out:
            out.append(o)
    return out


def xsource(v):
    """The view's XSource as the model(s) it shows (model parts read back as their model)."""
    return unsplit(list(getattr(v, "XSource", []) or []))


def source_shapes(v):
    from . import drawviewbodies
    source = getattr(v, "Source", None) or []
    if not isinstance(source, list):        # one object: a table's cells, what a Draft or a BIM view draws
        return []
    return unsplit(drawviewbodies.as_shown(getattr(v, "XSource", []))) + source


def whole_shapes(v):
    """source_shapes(v), with the model itself for a view that shows it broken out or mirrored."""
    from . import drawviewbodies
    from .asmdrawing import shown_by
    out = []
    for o in source_shapes(v):
        while getattr(o, "Kind", "") in ("BrokenOut", "Mirror") and isinstance(o.Proxy, DrawingShape) and o.Base:
            *more, o = drawviewbodies.as_shown(shown_by(o.Base))
            out += more
        out.append(o)
    return out


def drawn(source):
    """What a view draws for one of its source_shapes: the object, or some solids of a Body (drawviewbodies)."""
    return getattr(source, "drawn_by", source)


def _weld_slots(doc):
    """{body name: "StructuralMember:k"} for the weldment's bodies (a frame edit makes the members again, under
    new names, in the same slots). An end cap or gusset that no later feature changed has "EndCap:*", for all its bodies."""
    from . import wemember, weplates, wetrim
    out = {}
    for sm in wemember.structural_members(doc):
        for slot in wetrim.refs_of(sm):
            tip = wetrim.current_tip(doc, slot)
            if tip is not None:
                out[tip.Name] = slot
    parted = weplates.changed(doc)
    for holder in weplates.makers(doc):
        out.update({tip.Name: ref for ref, tip in parted[holder.Name]} if holder.Name in parted else
                   {holder.Name: holder.Name + ":*"})
    return out


def _slot_order(slot):
    name, _colon, k = slot.partition("/")[0].partition(":")
    return name, -1 if k == "*" else int(k), slot


def _in_slot(model, slot):
    """The bodies that stand in a slot of _weld_slots now."""
    from . import weplates, wetrim
    name, _colon, k = slot.partition(":")
    if k == "*":
        holder = model.getObject(name)
        return [tip for _ref, tip in weplates.changed(model).get(name, [(slot, holder)] if holder is not None else [])]
    tip = wetrim.current_tip(model, slot)
    return [tip] if tip is not None else []


def _same_body(model, entry):
    """True while the body an entry ("slot=name=id") names is still that object (a rebuilt member may come back
    under the same name: its object id differs)."""
    _slot, name, oid = entry.split("=")
    o = model.getObject(name)
    return o is not None and str(getattr(o, "ID", 0)) == oid


_FOLLOWED = {}          # (drawing's Uid, view, property) -> {body name: (model's Uid, solid name, place in the list)}
_MODEL_LINKS = ("Source", "XSource", "SWOriginalSource")


def _body_of_repeat(link):
    """body_made_from for a solid that its file holds several times: the repeats are links, and the body is made from a
    copy (solidbody._copy_of) that stands where the link, hidden since, does."""
    from . import solidbody
    if not solidbody.is_repeat(link) or solidbody.shown(link):
        return None
    place = solidbody._place_of(link).multiply(link.Placement)
    for body in [o for o in link.Document.Objects if o.TypeId == "PartDesign::Body"]:
        base = body.BaseFeature
        if base is not None and base.TypeId == "Part::Feature" and base.Placement.isSame(place, 1e-7) and \
                abs(base.Shape.Volume - link.Shape.Volume) <= 1e-6 * link.Shape.Volume:
            return body
    return None


def body_made_from(solid):
    """The body that goes on with an imported solid (its first feature made it), else None."""
    if solid is not None and solid.TypeId == "App::Link":
        return _body_of_repeat(solid)
    if solid is None or solid.TypeId != "Part::Feature":
        return None
    return next((u for u in solid.InList if u.TypeId == "PartDesign::Body" and u.Document is solid.Document
                 and getattr(u, "BaseFeature", None) is solid), None)


def follow_imported_bodies(doc):
    """The first feature on an imported part makes a body around the solid, and the views went on showing the bare
    solid: a drawing without the cut, and no message. Such a view follows to the body, and back to the solid when Undo
    takes the body away. drawmaint sees another shape then: a dimension stays on a line that is as before, and one on a
    line that the cut changed is shown as lost. Returns the views linked again."""
    done = []
    for v in [o for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawViewPart") or o.TypeId == "TechDraw::DrawProjGroup"]:
        changed = {}
        for prop in _MODEL_LINKS:
            shown = list(getattr(v, prop, None) or [])
            key = (doc.Uid, v.Name, prop)
            now = list(shown)
            held = _FOLLOWED.get(key, {})
            for name in list(held):
                model, solid, place = held[name]
                model = next((d for d in App.listDocuments().values() if d.Uid == model), None)
                solid = model.getObject(solid) if model is not None else None
                body = model.getObject(name) if model is not None else None
                if solid is None or body is None or body_made_from(solid) is not body:
                    del held[name]
                    if solid is not None and body is None and solid not in now:
                        now.insert(min(place, len(now)), solid)
            for i, o in enumerate(now):
                body = body_made_from(o)
                if body is not None and body not in now:
                    now[i] = body
                    _FOLLOWED.setdefault(key, {})[body.Name] = (body.Document.Uid, o.Name, i)
            if now != shown:
                changed[prop] = now
        for prop, value in changed.items():
            setattr(v, prop, value)
        if changed:
            done.append(v)
    return done


_HAD_SOLID = set()      # (drawing's Uid, view): it showed a Body with a solid since FreeCAD was started


def relink_weldment_views(doc):
    """A weldment's frame edited makes its member bodies again, and the drawing views lost them (PC/bench 11-13:
    the frame view showed only the weld bead). Each view keeps the slots of the members it shows ("slot=name");
    a member whose body is gone is replaced by the slot's new body, and a view of the whole frame takes new
    members too, as SolidWorks' views follow the model. Returns the views linked again."""
    done = []
    try:
        from . import drawmaint, drawviewbodies, wemember
    except Exception:
        return done
    for v in [o for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawViewPart")]:
        try:
            xs = list(getattr(v, "XSource", []) or [])
        except Exception:
            continue
        saved = list(getattr(v, "SWWeldSlots", []) or [])
        real = [o for o in xs if not drawviewbodies.is_bodies(o)]       # a body left out of the view is held by one of those
        model = real[0].Document if real else App.listDocuments().get(getattr(v, "SWWeldDoc", "") or "")
        if model is None or model is doc or not wemember.structural_members(model):
            continue
        slots = _weld_slots(model)
        if xs and all(o.TypeId == "PartDesign::Body" for o in xs):
            if any(not o.Shape.isNull() for o in xs):
                _HAD_SOLID.add((doc.Uid, v.Name))
            elif (doc.Uid, v.Name) not in _HAD_SOLID:   # else its solid was deleted a moment ago, and Undo brings it back
                from . import drawings
                shapes = drawings.model_shapes(model)       # made when a view took the sketches' own body: it was empty
                if shapes != xs:
                    v.XSource = xs = shapes
                    done.append(v)
        lost = [e for e in saved if e.count("=") == 2 and (not _same_body(model, e) or e.split("=")[1] not in slots)]
        whole = bool(getattr(v, "SWWeldWhole", False))
        known = {e.split("=")[0] for e in saved}
        if lost or whole and any(sl not in known for sl in slots.values()):
            keep = [o for o in xs if o.Name not in slots]                 # the beads, plates... still there
            want = [e.split("=", 1)[0] for e in saved if e.count("=") == 2]
            if whole:
                want += [sl for sl in sorted(set(slots.values()), key=_slot_order)
                         if sl not in want]
            bodies = []
            for sl in want:
                bodies += [tip for tip in _in_slot(model, sl) if tip not in bodies]
            v.XSource = bodies + keep
            xs = bodies + keep
            done.append(v)
        if whole and all(o.Document is model for o in xs):      # not where Select Bodies left one out (it stands in xs then)
            from . import drawings
            old = {e.split("=")[1] for e in saved if e.count("=") == 2 and e.split("=")[1] not in slots}
            now = [o for o in xs if o.Name not in old]          # not a member that a later step goes on with
            listed = drawings.model_shapes(model)
            more = [o for o in listed if o not in now]          # a gusset, a bead, a solid made since
            now = [o for o in now if o.Name in slots or o in listed or not any(o in m.OutListRecursive for m in more)]
            now += more                                         # (without the solid that one of them is a chamfer of)
            if now != xs:
                v.XSource = xs = now
                done.append(v)
        if v not in done and "Touched" in v.State and "Invalid" not in v.State and not drawmaint.held(v.findParentPage(), v):
            done.append(v)                                      # Undo took a solid away, without a rebuild of the part
        _note_members(v, model, xs, slots)
    return done


def _note_members(v, model, xs, slots):
    """Keeps which of the weldment's members are in xs, what v shows."""
    mine = ["%s=%s=%s" % (slots[o.Name], o.Name, getattr(o, "ID", 0)) for o in xs if o.Name in slots]
    if mine != list(getattr(v, "SWWeldSlots", []) or []):
        if "SWWeldSlots" not in v.PropertiesList:
            v.addProperty("App::PropertyStringList", "SWWeldSlots", "FreeCAD", "the weldment members it shows")
            v.addProperty("App::PropertyString", "SWWeldDoc", "FreeCAD", "the weldment it shows")
            v.addProperty("App::PropertyBool", "SWWeldWhole", "FreeCAD", "it shows every member")
            for prop in ("SWWeldSlots", "SWWeldDoc", "SWWeldWhole"):
                v.setPropertyStatus(prop, ["Hidden"])
        v.SWWeldSlots = mine
        v.SWWeldDoc = model.Name
        v.SWWeldWhole = bool(mine) and len(set(e.split("=")[0] for e in mine)) == len(set(slots.values())) \
            and not getattr(v, "SWCutListItem", "")


def note_members(v):
    """The bodies that v shows were picked: noted in the same Undo step. Noted at the next rebuild only, Undo took the
    members out of the view and left the note, and they came back at once."""
    from . import drawviewbodies, wemember
    xs = list(v.XSource)
    real = [o for o in xs if not drawviewbodies.is_bodies(o)]
    model = real[0].Document if real else App.listDocuments().get(getattr(v, "SWWeldDoc", "") or "")
    if model is not None and model is not v.Document and wemember.structural_members(model):
        _note_members(v, model, xs, _weld_slots(model))


SHAPE_GEN = [0]     # counts model changes (a shape or placement of a model object changed, a model rebuilt)


def same_shape(a, b, gen=None):
    """a and b the same shape: FreeCAD gives a new copy (another hash code) each time a Shape is read, with the
    same inner shape (a partner) where nothing changed. An assembly's compound can keep its inner shape while a
    part in it changed (bench 11-13: the block edited, the assembly view kept the old block): a cached shape is
    taken only while no model changed since (gen, from SHAPE_GEN when it was cached)."""
    try:
        if gen is not None and gen != SHAPE_GEN[0]:
            return False
        return a.isPartner(b) and a.Orientation == b.Orientation and a.Placement.isSame(b.Placement, 1e-12)
    except Exception:
        return False


_KIDS = {}      # (document, model): (model change count, shape, child shapes): every part of a 301-part model
                # asks for them in one recompute


def _children(model):
    try:
        watch_parts()
        copies = sys.modules.get(__package__ + ".asmcpattern")
        if copies is not None:
            copies.give_back_now()      # the copies of a component pattern are left out for a moment when the tree is drawn
        sh = model.Shape
        if sh.isNull():
            return []
        key = (model.Document.Name, model.Name)
        got = _KIDS.get(key)
        if got is None or not same_shape(got[1], sh, got[0]):
            if len(_KIDS) > 200:
                _KIDS.clear()
            got = _KIDS[key] = (SHAPE_GEN[0], sh, sh.childShapes())
        return list(got[2])
    except Exception as _fw_err:
        _fw_log("drawviews.py:204", _fw_err)
        return []


class ModelPart:
    """A hidden child shape of a model (FwModelPart): SWModel's child number SWIndex."""

    def __init__(self, obj):
        obj.Proxy = self

    def execute(self, obj):
        import Part
        kids = _children(obj.SWModel) if obj.SWModel is not None else []
        i = int(obj.SWIndex)
        if 0 <= i < len(kids):
            # a solid as it is (TechDraw cuts a compound source the slow way); in a recompute the feature's
            # Placement is put on its shape, so it takes the child's own first
            obj.Placement = kids[i].Placement
            obj.Shape = kids[i]
        else:
            obj.Shape = Part.Shape()
        if kids and len(kids) != len(model_parts(obj.Document, obj.SWModel)):
            key = (obj.Document.Name, obj.SWModel.Document.Name, obj.SWModel.Name)
            if key not in _SYNC:
                _SYNC.add(key)
                QtCore.QTimer.singleShot(0, lambda d=obj.Document, m=obj.SWModel, k=key: _resync(d, m, k))

    def dumps(self):
        return None

    def loads(self, state):
        return None


def model_parts(doc, model):
    out = [o for o in doc.Objects if is_model_part(o) and getattr(o, "SWModel", None) is model]
    return sorted(out, key=lambda o: int(o.SWIndex))


def in_step(view):
    """The parts that a view of an assembly is drawn from are those of its model now. (When there are more or fewer of them
    they are made, and the view is drawn with them, only after the rebuild: until then it has another middle.)"""
    from .drawviewbodies import is_bodies       # (the one shape a view with hidden bodies is drawn from; a rebuild makes it)
    have = [o.SWModel for o in getattr(view, "XSource", None) or []
            if is_model_part(o) and not is_bodies(o) and o.SWModel is not None]
    return all(len(_children(model)) in (0, have.count(model)) for model in set(have))


def _new_part(doc, model, i):
    o = doc.addObject("Part::FeaturePython", "ModelPart")
    ModelPart(o)
    o.addProperty("App::PropertyString", "SWKind", "FreeCAD", "a part of a drawing view's model")
    o.SWKind = MODEL_PART
    o.addProperty("App::PropertyXLink", "SWModel", "FreeCAD", "the model this is a part of")
    o.SWModel = model
    o.addProperty("App::PropertyInteger", "SWIndex", "FreeCAD", "its child number in the model's shape")
    o.SWIndex = i
    for prop in ("SWKind", "SWModel", "SWIndex"):
        o.setEditorMode(prop, 1)
    o.Label = "%s part %d" % (model.Label, i + 1)
    try:
        o.ViewObject.Visibility = False
        o.ViewObject.ShowInTree = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:257", _fw_err)
    return o


def sync_parts(doc, model):
    """doc's model parts of model, as many as its shape has children (made / removed); the views that list them
    list them all."""
    n = len(_children(model))
    have = model_parts(doc, model)
    if not n:           # every component hidden or suppressed: without its parts a view never finds its model again
        return have
    for i in range(len(have), n):
        have.append(_new_part(doc, model, i))
    extra = have[n:]
    have = have[:n]
    for v in doc.Objects:
        xs = list(getattr(v, "XSource", []) or []) if v.isDerivedFrom("TechDraw::DrawViewPart") else []
        if any(is_model_part(o) and o.SWModel is model for o in xs):
            keep = [o for o in xs if not (is_model_part(o) and o.SWModel is model)]
            if list(xs) != keep + have:
                v.XSource = keep + have
    for o in extra:
        doc.removeObject(o.Name)
    return have


def drop_unused_parts(doc):
    """Removes doc's model parts no view lists any more."""
    used = set()
    for v in doc.Objects:
        if v.isDerivedFrom("TechDraw::DrawViewPart"):
            used.update(o.Name for o in (getattr(v, "XSource", []) or []) if is_model_part(o))
    from . import drawviewbodies
    for o in [o for o in doc.Objects if is_model_part(o) and o.Name not in used and
              not (drawviewbodies.is_bodies(o) and o.InList)]:        # a cut or mirrored view's shape shows it
        doc.removeObject(o.Name)


class _PartsObserver:
    """A model's document rebuilt: the drawings' model parts of it read it again at their next recompute (they
    link to it in another document, which FreeCAD does not mark for them)."""

    def slotChangedObject(self, obj, prop):
        if prop in ("Shape", "Placement", "LinkPlacement"):
            try:
                from . import drawviewbodies
                if (not is_model_part(obj) or drawviewbodies.is_bodies(obj)) and not obj.isDerivedFrom("TechDraw::DrawView"):
                    SHAPE_GEN[0] += 1
            except Exception as _fw_err:
                _fw_log("drawviews.py:301", _fw_err)

    def slotRecomputedDocument(self, doc):
        try:
            if not any(o.TypeId == "TechDraw::DrawPage" for o in doc.findObjects("TechDraw::DrawPage")):
                SHAPE_GEN[0] += 1          # a model rebuilt (a drawing's own recompute leaves the caches)
        except Exception:
            SHAPE_GEN[0] += 1
        try:
            for d in App.listDocuments().values():
                if d is doc:
                    continue
                touched = []
                for o in d.findObjects("Part::FeaturePython"):
                    m = getattr(o, "SWModel", None) if is_model_part(o) else None
                    if m is None:
                        continue
                    # the assembly itself, or a part file its components link to (a part edited and rebuilt)
                    if m.Document is doc or doc in _dependencies(m.Document):
                        o.touch()
                        touched.append(o)
                if touched:
                    # a part file edited: the assembly's shape (its children) is read again only when its own
                    # document recomputes, so recompute that first (engine drawing 11-13: a piston edit left the
                    # section's old piston)
                    for md in {getattr(o.SWModel, "Document", None) for o in touched}:
                        if md is not None and md is not doc and md is not d:
                            QtCore.QTimer.singleShot(0, lambda n=md.Name: _recompute_doc(n))
                    from . import drawmaint
                    drawmaint.update_later(d, touched)     # Automatically update views: the drawing follows
        except Exception as error:
            App.Console.PrintLog("FreeCAD: view model parts: %s\n" % error)


def _recompute_doc(name):
    try:
        App.getDocument(name).recompute()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: model refresh: %s\n" % error)


def _dependencies(doc):
    try:
        return [x for x in doc.getDependentDocuments() if x is not doc]
    except Exception:
        return []


_PARTS_OBS = []


def watch_parts():
    if not _PARTS_OBS:
        _PARTS_OBS.append(_PartsObserver())
        App.addDocumentObserver(_PARTS_OBS[0])


def _resync(doc, model, key):
    _SYNC.discard(key)
    try:
        if doc is None or model is None:
            return
        sync_parts(doc, model)
        doc.recompute()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: view model parts: %s\n" % error)


def splits(model):
    """True for a model drawn as its parts: an assembly or an assembly view model with more than one child."""
    kind = getattr(model, "TypeId", "")
    if kind != "Assembly::AssemblyObject" and getattr(model, "FwKind", "") != "FwDrawingViewModel":
        return False
    return len(_children(model)) > 1


def split_source(view, model):
    """view's XSource: model's parts (model: an assembly or an assembly view model)."""
    watch_parts()
    parts = sync_parts(view.Document, model)
    for o in parts:
        if o.Shape.isNull():
            o.touch()
    view.XSource = parts
    return parts


def has_own_middle(v):
    """FreeCAD 26.3 draws this view around another point than the middle of the model: a section around its SectionOrigin, a
    detail view around its circle. (An aligned section has a middle of its own, which it doesn't tell.)"""
    return tuple(map(int, App.Version()[:2])) >= (26, 3) and (
        v.TypeId in ("TechDraw::DrawViewSection", "TechDraw::DrawViewDetail") or
        v.TypeId == "TechDraw::DrawComplexSection" and v.ProjectionStrategy == "Offset")


def own_middle(v, centre):
    """The model point in the middle of such a view, None for any other. centre: gives the middle of a detail's parent view."""
    if not has_own_middle(v):
        return None
    if v.TypeId != "TechDraw::DrawViewDetail":
        return V(v.SectionOrigin)
    from . import drawdetailcircle
    _d, x, y = D.view_frame(v.BaseView)
    turn = -math.radians(float(v.BaseView.Rotation))
    (ax, ay), c, s = drawdetailcircle.place(v), math.cos(turn), math.sin(turn)
    return centre(v.BaseView) + x * (ax * c - ay * s) + y * (ax * s + ay * c)


def model_centre(v):
    """The centre TechDraw centres a view on: the tight box of what the view shows, in the view's own axes
    (TechDraw's findCentroid; the plain BoundBox of a curved part is larger by its tolerance gap)."""
    box, shapes = None, []
    for o in source_shapes(v):
        try:
            b = o.Shape.BoundBox
            shapes.append(o.Shape)
        except Exception as _fw_err:
            _fw_log("drawviews.py:399", _fw_err)
            continue
        if box is None:
            box = App.BoundBox(b)
        else:
            box.add(b)
    if box is None:
        return V(0, 0, 0)
    try:
        own = own_middle(v, model_centre)
        if own is not None:
            return own
        if getattr(v, "TypeId", "") == "TechDraw::DrawViewSection":
            kept = _section_kept(v, shapes)      # FreeCAD before 26.3 centres a section on the half it keeps
            if kept is not None:
                return _tight_centre(v, [kept])
        return _tight_centre(v, shapes)
    except Exception:
        return box.Center


SECTION_MESSAGE = ("Select Cutting Line and place it on a view.\n\nOptions: Use the Section View popup to add offsets to the Cutting Line.\nOR\nSelect Auto-start section view for immediate preview and placement of the section view.")    # SW text (Drawing Basics 7:36)

# SolidWorks' Section View Assist message once the cutting line is placed (SW read 3d)
# SolidWorks' Detail View page 1 message (SW read 3e): the circle tool starts by itself
DETAIL_MESSAGE = ("Please sketch a circle to continue view creation. If you do not want a circular profile, please "
                  "create the profile before selecting the detail view command.")
SECTION_OK_MESSAGE = ("Select OK to place section view.\nOR\nContinue to modify cutting line by selecting another "
                      "offset from Section View popup.")

_KEPT = {}      # section name: (model change count, origin, normal, shapes, kept half)


def _section_kept(v, shapes):
    """The part of the model a section view keeps: what lies behind its cutting plane (opposite SectionNormal),
    the shape TechDraw projects and centres the section on (PC engine169: the whole model's centre put Model
    Items' points 2.5 mm off in an assembly section). None when it can't be made."""
    import Part
    try:
        n = V(v.SectionNormal)
        o = V(v.SectionOrigin)
    except Exception as _fw_err:
        _fw_log("drawviews.py:429", _fw_err)
        return None
    if n.Length < 1e-12:
        return None
    n.normalize()
    key = (v.Document.Name, v.Name)
    got = _KEPT.get(key)
    if got is not None and got[0] == SHAPE_GEN[0] and got[1].isEqual(o, 1e-9) and got[2].isEqual(n, 1e-12) \
            and len(got[3]) == len(shapes) and all(same_shape(a, b) for a, b in zip(got[3], shapes)):
        return got[4]
    box = App.BoundBox()
    for s in shapes:
        box.add(s.BoundBox)
    big = max(box.DiagonalLength, (box.Center - o).Length) * 4 + 100.0
    half = Part.makeBox(2 * big, 2 * big, big)
    half.Placement = App.Placement(o, App.Rotation(V(0, 0, 1), n)).multiply(
        App.Placement(V(-big, -big, 0), App.Rotation()))
    comp = Part.makeCompound([s.copy() for s in shapes]) if len(shapes) > 1 else shapes[0]
    kept = comp.cut(half)
    if kept.isNull() or not kept.Vertexes:
        kept = None
    if len(_KEPT) > 200:
        _KEPT.clear()
    _KEPT[key] = (SHAPE_GEN[0], o, n, list(shapes), kept)
    return kept


def centre_section_origin(s):
    """Move a new section's SectionOrigin, within its cutting plane, to the middle of the half it keeps. The cut
    stays. FreeCAD 26 then draws the view in line with its parent; from a clicked point it drew it shifted."""
    if getattr(s, "ProjectionStrategy", "Offset") != "Offset":
        return                                 # an aligned section turns about its origin
    from . import drawannot as DA
    try:
        shapes = [DA.shown_shape(o) for o in source_shapes(s) if hasattr(o, "Shape")]
        kept = _section_kept(s, shapes) if shapes else None
        if kept is None:
            return
        n = D._unit(V(s.SectionNormal))
        middle = _tight_centre(s, [kept])
        s.SectionOrigin = middle + n * (V(s.SectionOrigin) - middle).dot(n)
    except Exception as _fw_err:
        _fw_log("drawviews.py:centre_section_origin", _fw_err)


def _tight_centre(v, shapes):
    return box_middle(V(v.Direction), V(getattr(v, "XDirection", V(1, 0, 0))), shapes)


def box_middle(d, x, shapes):
    """The middle of the tight box round shapes that stands along x, seen from d."""
    import Part
    if d.Length < 1e-12:
        raise ValueError("no direction")
    d.normalize()
    if x.Length < 1e-12 or abs(abs(x.dot(d)) - 1) < 1e-9:
        raise ValueError("no x direction")
    x = x - d * x.dot(d)
    x.normalize()
    y = d.cross(x)
    m = App.Matrix(x.x, x.y, x.z, 0, y.x, y.y, y.z, 0, d.x, d.y, d.z, 0, 0, 0, 0, 1)   # global -> view axes
    comp = Part.makeCompound([s.copy() for s in shapes]) if len(shapes) > 1 else shapes[0].copy()
    comp.transformShape(m)
    c = comp.optimalBoundingBox(True, False).Center
    return x * c.x + y * c.y + d * c.z


_BOXES = {}


def crop_of(v):
    """(xmin, ymin, xmax, ymax) on the sheet of the crop view v is in, else None."""
    clip = next((o for o in v.InList if o.TypeId == "TechDraw::DrawViewClip"), None)
    if clip is None:
        return None
    x, y, w, h = (float(q) for q in (clip.X, clip.Y, clip.Width, clip.Height))
    return x - w / 2, y - h / 2, x + w / 2, y + h / 2


def view_box(v, fresh=False):
    """(xmin, ymin, xmax, ymax) of the view on the sheet, from its visible lines (TechDraw keeps them scaled).
    Kept for a moment for the same view at the same place and scale: one click of a sheet tool asks for every
    view's box several times, and reading a 50-part view's lines took 34 ms each time. fresh: read again (after a change
    of scale the lines are the old ones until TechDraw has drawn the new ones)."""
    import time
    try:
        key = (v.Document.Name, v.Name)
        crop = crop_of(v)
        sig = (D.view_position(v), float(v.Scale), float(getattr(v, "Rotation", 0) or 0), tuple(v.Direction),
               bool(getattr(v, "CoarseView", False)), crop)
    except Exception:
        key = sig = crop = None
    now = time.perf_counter()
    hit = _BOXES.get(key) if key is not None else None
    if hit is not None and hit[0] == sig and now - hit[1] < 0.75 and not fresh:
        return hit[2]
    box = _view_box(v)
    if crop is not None:                # what the crop hides is not there to be clicked
        inside = max(box[0], crop[0]), max(box[1], crop[1]), min(box[2], crop[2]), min(box[3], crop[3])
        box = inside if inside[0] < inside[2] and inside[1] < inside[3] else crop
    if key is not None:
        if len(_BOXES) > 200:
            _BOXES.clear()
        _BOXES[key] = (sig, now, box)
    return box


def _view_box(v):
    x0, y0 = D.view_position(v)
    xs, ys = [], []
    try:
        for e in v.getVisibleEdges():
            for p in e.Vertexes:
                xs.append(p.Point.x)
                ys.append(p.Point.y)
            bb = e.BoundBox
            xs += [bb.XMin, bb.XMax]
            ys += [bb.YMin, bb.YMax]
    except Exception as _fw_err:
        _fw_log("drawviews.py:485", _fw_err)
    if not xs:
        return x0 - 5, y0 - 5, x0 + 5, y0 + 5
    return x0 + min(xs), y0 - max(ys), x0 + max(xs), y0 - min(ys)          # y points down in these edges


def view_at(page, p, margin=3.0):
    """The part view under sheet point p, else None. Where view boxes overlap, the view with an edge under the
    pointer wins (SolidWorks picks the geometry you click), then the smallest box."""
    vs = views_at(page, p, margin)
    return vs[0] if vs else None


def any_view_at(page, p, margin=3.0):
    """view_at for dimensions and annotations, which go on a detail view as on any other. (view_at leaves detail views out: the
    tools that make a view or a table from the one that is clicked don't take them.)"""
    vs = views_at(page, p, margin, details=True)
    return vs[0] if vs else None


def views_at(page, p, margin=3.0, details=False):
    """Every part view whose box holds sheet point p: the one with an edge nearest the pointer (within 2 mm)
    first, then the smallest box."""
    hold = []
    for v in D.views_of(page):
        if v.TypeId == "TechDraw::DrawViewDetail" and (not details or getattr(v, "SWGraphicOverlayOf", "")):
            continue
        a, b, c, d = view_box(v)
        if a - margin <= p[0] <= c + margin and b - margin <= p[1] <= d + margin:
            hold.append(((c - a) * (d - b), v))
    if not hold:
        return []
    hold.sort(key=lambda t: t[0])
    out = [v for _, v in hold]
    if len(hold) > 1:
        near = [(_edge_gap(v, p), i, v) for i, (_, v) in enumerate(hold)]
        near = sorted((t for t in near if t[0] <= 2.0), key=lambda t: (round(t[0], 3), t[1]))
        first = [t[2] for t in near]
        out = first + [v for v in out if v not in first]
    return out


def _edge_gap(v, p):
    """How far (sheet mm) sheet point p is from view v's nearest drawn edge (1e9 when none)."""
    best = 1e9
    try:
        import Part
        k = view_scale(v) or 1.0
        g = to_geometry(v, p)
        pt = Part.Vertex(App.Vector(g[0] * k, -g[1] * k, 0))       # these edges have the sheet's size and y down
        for e in v.getVisibleEdges():
            best = min(best, e.distToShape(pt)[0])
    except Exception as _fw_err:
        _fw_log("drawviews.py:531", _fw_err)
    return best


def focus_view(page, p, margin=3.0):
    """The view new sketch entities and annotations go into: none while Lock Sheet Focus is on (page
    FWLockSheetFocus), the locked view while Lock View Focus is on (page FWLockViewFocus), else the view under p."""
    if getattr(page, "FWLockSheetFocus", False):
        return None
    name = getattr(page, "FWLockViewFocus", "") or ""
    if name:
        v = page.Document.getObject(name)
        if v is not None and v.isDerivedFrom("TechDraw::DrawView"):
            return v
    return view_at(page, p, margin)


def to_geometry(v, p):
    """Sheet point -> the view's 2D geometry coordinates (unscaled, centred)."""
    x0, y0 = D.view_position(v)
    k = view_scale(v)
    return (p[0] - x0) / k, (p[1] - y0) / k


def placed_centre(v):
    """model_centre in the document's coordinates, where TechDraw draws the model: the shape of a body or solid that
    stands in a moved group (App::Part) does not have the group's place."""
    from . import drawannot
    return drawannot._shown_centre(v)


def placed_shape(o):
    """The shape of one of a view's source_shapes in the document's coordinates (placed_centre)."""
    from . import drawannot
    return drawannot.shown_shape(o)


def to_model(v, p):
    """Sheet point -> the 3D point of the document it is over (on the plane through the model's centre)."""
    from . import breakkeep
    u, w = to_geometry(v, p)
    if is_broken_view(v) and v.Breaks:
        return breakkeep.Plan(v).on_part(V(u, w, 0))
    _d, x, y = D.shown_frame(v)
    return placed_centre(v) + x * u + y * w


def _next_letter(text):
    """A -> B, Z -> AA (SolidWorks' next view label), leaving letters SolidWorks skips (I, O, Q) out."""
    s = (text or "A").upper()
    chars = list(s)
    i = len(chars) - 1
    while i >= 0:
        if chars[i] != "Z":
            chars[i] = chr(ord(chars[i]) + 1)
            while chars[i] in "IOQ":
                chars[i] = chr(ord(chars[i]) + 1)
            return "".join(chars)
        chars[i] = "A"
        i -= 1
    return "A" + "".join(chars)


def _drawing_option(text, default):
    """extapps83: Tools > Options > System Options > Drawings: that row's kept value."""
    try:
        from . import optionspages
        return optionspages.stored("Drawings", text, default)
    except Exception:
        return default


def _reuse_letters():
    return bool(_drawing_option("Reuse view letters from deleted auxiliary, detail, and section views", False))


def _detail_factor():
    try:
        return float(_drawing_option("Detail view scaling", 2.0) or 2.0)
    except (TypeError, ValueError):
        return 2.0


def take_label(page):
    """The sheet's Next view label, and moves it on."""
    cur = getattr(page, "FreeWorksNextViewLabel", "") if hasattr(page, "FreeWorksNextViewLabel") else ""
    cur = "A" if _reuse_letters() else (cur or "A")    # extapps83: Reuse view letters: the first free one
    used = {getattr(o, "SectionSymbol", "") for o in page.Document.Objects} | \
           {getattr(o, "Reference", "") for o in page.Document.Objects if o.TypeId == "TechDraw::DrawViewDetail"} | \
           {getattr(o, "SWAuxiliary", "") for o in page.Document.Objects} | \
           {getattr(o, "SWViewLetter", "") for o in page.Document.Objects}
    while cur in used:
        cur = _next_letter(cur)
    if not hasattr(page, "FreeWorksNextViewLabel"):
        page.addProperty("App::PropertyString", "FreeWorksNextViewLabel", "FreeCAD", "Next view label")
    page.FreeWorksNextViewLabel = _next_letter(cur)
    return cur


def _peek_label(page):
    """The label take_label would give next (nothing moves on)."""
    cur = (getattr(page, "FreeWorksNextViewLabel", "") if hasattr(page, "FreeWorksNextViewLabel") else "") or "A"
    used = {getattr(o, "SectionSymbol", "") for o in page.Document.Objects} | \
           {getattr(o, "Reference", "") for o in page.Document.Objects if o.TypeId == "TechDraw::DrawViewDetail"} | \
           {getattr(o, "SWAuxiliary", "") for o in page.Document.Objects}
    if _reuse_letters():
        cur = "A"                           # extapps83
    while cur in used:
        cur = _next_letter(cur)
    return cur


# --------------------------------------------------------------------------- Section View
def section_frame(base, kind, line, side, third_angle=True):
    """(direction to the viewer, XDirection, plane normal) of a section of base cut along line (two sheet points)
    and seen from side (a sheet offset from the line)."""
    d, x, y = D.shown_frame(base)
    (ax, ay), (bx, by) = line
    if kind == "Vertical":
        ex, ey = 0.0, 1.0
    elif kind == "Horizontal":
        ex, ey = 1.0, 0.0
    else:
        L = math.hypot(bx - ax, by - ay)
        ex, ey = ((bx - ax) / L, (by - ay) / L) if L > 1e-9 else (0.0, 1.0)
    nx, ny = -ey, ex
    if nx * side[0] + ny * side[1] < 0:
        nx, ny = -nx, -ny
    # a section is seen from where it is placed, looking at the cutting line (its arrows point away from it), in
    # first angle drawings too (SolidWorks); third_angle is kept for callers
    nd = D._unit(x * nx + y * ny)
    along = D._unit(x * ex + y * ey)
    if kind == "Horizontal":
        xdir = D._unit(d.cross(nd))       # the section keeps the view's X, the side toward its viewer up (seen
                                          # from the other side it is turned left-right, never upside down)
    elif kind == "Vertical":
        xdir = D._unit(y.cross(nd))       # and its up along a vertical cut
    else:
        xdir = along                      # an auxiliary cut: X along the cutting line
    return nd, xdir, nd


def make_section(page, base, kind, line, at, label=None, flip=False, style=None, scale=None, side=None):
    """A section view of base, cut along line, placed at sheet point at; side (a sheet direction) sets which way
    it looks when it is not the side at is on (Auto Flip off)."""
    doc = page.Document
    from . import drawviewcmds, newdoc
    newdoc._serial_projections()
    bx, by = D.view_position(base)
    mid = ((line[0][0] + line[1][0]) / 2.0, (line[0][1] + line[1][1]) / 2.0)
    side = side or (at[0] - mid[0], at[1] - mid[1])
    nd, xdir, normal = section_frame(base, kind, line, side, D.third_angle(page))
    if flip:
        nd, normal = -nd, -normal
        xdir = -xdir                      # still upright, seen from the other side
    s = doc.addObject("TechDraw::DrawViewSection", "SectionView")
    page.addView(s)
    s.BaseView = base
    drawviewcmds.note_turn(s, base)
    D.link_source(s, source_shapes(base))
    s.SectionOrigin = to_model(base, mid)
    s.SectionNormal = normal
    s.Direction = nd
    s.XDirection = xdir
    try:
        s.SectionDirection = "Aligned"
    except Exception as _fw_err:
        _fw_log("drawviews.py:657", _fw_err)
    label = label or take_label(page)
    s.SectionSymbol = label
    s.Label = "Section View %s-%s" % (label, label)
    s.ScaleType = "Custom"
    s.Scale = scale if scale is not None else view_scale(base)
    D.set_display_style(s, style or getattr(base, "SWDisplayStyle", "") or "Hidden Lines Removed")
    centre_section_origin(s)
    drawviewcmds.put(s, at)
    doc.recompute()
    hatch_soon(s)
    return s


HALF_SHAPES = ("Top Side Right", "Top Side Left", "Bottom Side Right", "Bottom Side Left",
               "Left Side Up", "Left Side Down", "Right Side Up", "Right Side Down")


def half_profile(base, centre, shape, margin=4.0):
    """The cutting line of a half section (sheet points): in from one side of the view to centre, then out."""
    a, b, c, d = view_box(base)
    cx, cy = centre
    top, bottom, left, right = d + margin, b - margin, a - margin, c + margin
    first, side = shape.split(" Side ")
    start = {"Top": (cx, top), "Bottom": (cx, bottom), "Left": (left, cy), "Right": (right, cy)}[first]
    if first in ("Top", "Bottom"):
        end = (right, cy) if side == "Right" else (left, cy)
    else:
        end = (cx, top) if side == "Up" else (cx, bottom)
    return [start, (cx, cy), end]


def offset_line(base, kind, line, offsets):
    """Section View Assist: the cutting line (Vertical, Horizontal or Auxiliary through line) across the whole of
    base, stepped by offsets: ("Single", start, to) moves the line from start on, to the side of to;
    ("Notch", start, end, to) moves it between start and end only; ("Arc", start, to) as Single, the step an arc
    (a quarter circle as wide as the step is deep). Sheet points; returns the polyline."""
    (ax, ay), (bx, by) = line
    if kind == "Vertical":
        ex, ey = 0.0, 1.0
    elif kind == "Horizontal":
        ex, ey = 1.0, 0.0
    else:
        L = math.hypot(bx - ax, by - ay)
        ex, ey = (bx - ax) / L, (by - ay) / L
    nx, ny = -ey, ex
    a, b, c, e = view_box(base)
    reach = math.hypot(c - a, e - b) + 10.0
    ox, oy = (ax + bx) / 2.0, (ay + by) / 2.0

    def t_of(q):
        return (q[0] - ox) * ex + (q[1] - oy) * ey

    def n_of(q):
        return (q[0] - ox) * nx + (q[1] - oy) * ny
    lo, hi = -reach, reach                    # the far ends of the line, past the view on both sides
    steps = []                                # (start t, normal offset, end t) of each offset
    arcs = []                                 # start t of the Arc Offsets
    for off in offsets:
        if off[0] in ("Single", "Arc"):
            steps.append((t_of(off[1]), n_of(off[2]), hi))
            if off[0] == "Arc":
                arcs.append(t_of(off[1]))
        else:
            t0, t1 = sorted((t_of(off[1]), t_of(off[2])))
            steps.append((t0, n_of(off[3]), t1))
    # the normal offset along the line: later offsets win where they overlap
    cuts = sorted({lo, hi} | {x for st in steps for x in st[::2]})

    def depth(t):
        d = 0.0
        for t0, n, t1 in steps:
            if t0 <= t < t1:
                d = n
        return d
    loc = []                                  # (t, n) along and across the line
    for i in range(len(cuts) - 1):
        t0, t1 = cuts[i], cuts[i + 1]
        n = depth((t0 + t1) / 2.0)
        for t in (t0, t1):
            if not loc or math.hypot(t - loc[-1][0], n - loc[-1][1]) > 1e-9:
                loc.append((t, n))
    for ta in arcs:                           # Arc Offset: the jog at ta becomes a quarter circle
        for i in range(len(loc) - 1):
            (t_a, n_a), (t_b, n_b) = loc[i], loc[i + 1]
            if abs(t_a - ta) < 1e-9 and abs(t_b - ta) < 1e-9 and abs(n_b - n_a) > 1e-9:
                r = abs(n_b - n_a)
                sg = 1.0 if n_b > n_a else -1.0
                arc = [(ta + r - r * math.cos(a), n_a + sg * r * math.sin(a))
                       for a in [math.pi / 2 * k / 8 for k in range(9)]]
                rest = [q for q in loc[i + 2:] if q[0] > ta + r + 1e-9]
                loc = loc[:i] + arc + rest
                break
    return [(ox + ex * t + nx * n, oy + ey * t + ny * n) for t, n in loc]


def settle_section(s):
    """A new complex section is cut once on its own before its base view is recomputed: TechDraw 1.1's base view
    draws the section line from the section's cut (its size is 0 until the section has run), throws
    BRepSweep_Translation, goes Invalid, and the section that depends on it is never recomputed."""
    doc = s.Document
    doc.recompute()
    base = getattr(s, "BaseView", None)
    if "Touched" not in s.State and (base is None or "Invalid" not in base.State):
        return
    try:
        from . import tdclose
        tdclose.finish()
        s.recompute()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: section %s: %s\n" % (s.Label, error))
    s.touch()
    if base is not None:
        base.touch()
    doc.recompute()


def make_offset_section(page, base, kind, points, at, label=None, style=None, scale=None, side=None):
    """A section along a stepped cutting line (Section View Assist's Single / Notch Offset): TechDraw's complex
    section with the Offset strategy, seen square to the cutting line's legs from the side of at."""
    import Part
    doc = page.Document
    from . import drawviewcmds, newdoc
    newdoc._serial_projections()
    leg = (points[0], points[1])
    if kind == "Vertical":
        ex, ey = 0.0, 1.0
    elif kind == "Horizontal":
        ex, ey = 1.0, 0.0
    else:
        L = math.hypot(leg[1][0] - leg[0][0], leg[1][1] - leg[0][1])
        ex, ey = (leg[1][0] - leg[0][0]) / L, (leg[1][1] - leg[0][1]) / L
    cx = sum(q[0] for q in points) / len(points)
    cy = sum(q[1] for q in points) / len(points)
    side = side or (at[0] - cx, at[1] - cy)
    far = ((points[0][0], points[0][1]), (points[0][0] + ex, points[0][1] + ey))
    nd, xdir, normal = section_frame(base, kind, far, side, D.third_angle(page))
    wire = doc.addObject("Part::Feature", "SectionProfile")
    wire.Shape = drawcutends.guarded([to_model(base, q) for q in points], (), None, None)
    try:
        wire.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:795", _fw_err)
    s = doc.addObject("TechDraw::DrawComplexSection", "SectionView")
    page.addView(s)
    label = label or take_label(page)
    s.SectionSymbol = label
    s.BaseView = base
    drawviewcmds.note_turn(s, base)
    D.link_source(s, source_shapes(base))
    s.SectionNormal = normal
    s.Direction = nd
    s.XDirection = xdir
    s.SectionOrigin = to_model(base, points[0])
    s.ScaleType = "Custom"
    s.Scale = scale if scale is not None else view_scale(base)
    s.ProjectionStrategy = "Offset"
    centre_section_origin(s)              # before its place: that puts it in line with its parent
    drawviewcmds.put(s, at)
    _hatch_now(s)
    s.CuttingToolWireObject = wire
    s.Label = "Section View %s-%s" % (label, label)
    s.addProperty("App::PropertyString", "SWSectionKind", "FreeCAD", "Aligned / Half Section shape")
    s.SWSectionKind = "%s Offset" % kind
    D.set_display_style(s, style or getattr(base, "SWDisplayStyle", "") or "Hidden Lines Removed")
    settle_section(s)
    if drawcutends.out_of_reach(s):
        _rebuild_twin(s)
    if drawunfold.hatches(s):
        auto_hatch(s)
    return s


class SectionAssist(QtWidgets.QFrame):
    """The Section View Assist pop-up beside the cutting line: Single Offset, Notch Offset, Undo, OK, Cancel."""

    def __init__(self, panel, parent):
        super().__init__(parent)
        self.setObjectName("SWSectionAssistPopup")
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        self.setAutoFillBackground(True)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self.panel = panel
        for text, name, tip in (("Arc Offset", "SWSectionArcOffset", "Arc Offset"),
                                ("Single Offset", "SWSectionSingleOffset", "Single Offset"),
                                ("Notch Offset", "SWSectionNotchOffset", "Notch Offset"),
                                ("Undo", "SWSectionAssistUndo", "Undo"),
                                ("\u2714", "SWSectionAssistOK", "OK"),
                                ("\u2716", "SWSectionAssistCancel", "Cancel")):
            b = QtWidgets.QToolButton(self)
            b.setText(text)
            b.setObjectName(name)
            b.setToolTip(tip)
            b.setCheckable(name in ("SWSectionArcOffset", "SWSectionSingleOffset", "SWSectionNotchOffset"))
            b.clicked.connect(lambda *_, n=name: panel.assist(n))
            row.addWidget(b)
        self.adjustSize()


def make_complex_section(page, base, points, at, strategy="Offset", label=None, style=None, scale=None):
    """An aligned or half section of base along the cutting line through sheet points, placed at at. The cutting
    line is a wire in the drawing's file (TechDraw's complex section); an aligned view looks square to its last
    leg, a half section along its first leg."""
    import Part
    doc = page.Document
    from . import drawviewcmds, newdoc
    newdoc._serial_projections()
    leg = (points[-2], points[-1])
    mid = ((leg[0][0] + leg[1][0]) / 2.0, (leg[0][1] + leg[1][1]) / 2.0)
    side = (at[0] - mid[0], at[1] - mid[1])
    nd, xdir, normal = section_frame(base, "Auxiliary", leg, side, D.third_angle(page))
    if strategy == "Offset":
        # TechDraw cuts an offset profile only when its jog comes in from the viewer's side: the half section
        # looks along the jog (from where the cutting line starts) at the half it cuts
        nd = D._unit(to_model(base, points[0]) - to_model(base, points[1]))
        normal = nd
    # upright, as section_frame has it for a horizontal cut: seen upside down, TechDraw puts the legs of an aligned section
    # at different heights
    xdir = D._unit(D.view_frame(base)[0].cross(nd))
    turned = strategy != "Offset" and drawunfold.height_sign(base) < 0
    if turned:                          # TechDraw takes the height of each leg from the other side then: upside down, and turned
        xdir = xdir * -1.0              # over on the sheet, the legs are at one height
    wire = doc.addObject("Part::Feature", "SectionProfile")
    wire.Shape = drawcutends.guarded([to_model(base, q) for q in points], [c["shape"] for c in components(source_shapes(base))],
                                     drawcutends._up(base), None if strategy == "Offset" else drawcutends.long_normal(normal))
    try:
        wire.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:870", _fw_err)
    s = doc.addObject("TechDraw::DrawComplexSection", "SectionView")
    page.addView(s)
    label = label or take_label(page)
    s.SectionSymbol = label                 # first: TechDraw throws when it is set after the cutting wire
    s.BaseView = base
    drawviewcmds.note_turn(s, base)
    D.link_source(s, source_shapes(base))
    s.SectionNormal = normal if strategy == "Offset" else drawcutends.long_normal(normal)
    s.Direction = nd
    s.XDirection = xdir
    if turned:
        s.Rotation = 180.0
    s.SectionOrigin = to_model(base, points[1] if len(points) > 2 else mid)
    s.ScaleType = "Custom"
    s.Scale = scale if scale is not None else view_scale(base)
    s.ProjectionStrategy = strategy
    centre_section_origin(s)              # before its place: that puts it in line with its parent
    drawviewcmds.put(s, at)
    _hatch_now(s)
    s.CuttingToolWireObject = wire
    s.Label = "Section View %s-%s" % (label, label)
    s.addProperty("App::PropertyString", "SWSectionKind", "FreeCAD", "Aligned / Half Section shape")
    if strategy != "Offset":
        s.SWSectionKind = "Aligned"
    D.set_display_style(s, style or getattr(base, "SWDisplayStyle", "") or "Hidden Lines Removed")
    settle_section(s)
    if drawcutends.out_of_reach(s) or drawcutends.shows_front(s):
        _rebuild_twin(s)
    if strategy != "Offset":
        # TechDraw draws an unfolded section as far above its place as the model is above the document's origin
        from . import drawready
        drawready.settle()
        (a, b, c, e), (x, y) = view_box(s, fresh=True), D.view_position(s)
        drawn = "Touched" not in s.State
        drawviewcmds.put(s, (x + at[0] - (a + c) / 2.0, y + at[1] - (b + e) / 2.0))
        if drawn:                       # only its place is new: its lines are not worked out again
            s.purgeTouched()
    if drawunfold.hatches(s):
        auto_hatch(s)
    return s


def make_half_section(page, base, points, at, shape, label=None, style=None, scale=None):
    """A half section: a view looking along the cutting line's first leg (from where it comes in) with the material
    in front of the cut taken out on the side the line leaves by (TechDraw's own offset cut fails from two sides,
    so the cut is made on the model, as Broken-out Section does)."""
    doc = page.Document
    from . import newdoc
    newdoc._serial_projections()
    start, centre, end = (to_model(base, q) for q in points)
    nd = D._unit(start - centre)
    bd = D.view_frame(base)[0]
    xdir = D._unit(bd.cross(nd))
    ydir = nd.cross(xdir)
    L = 1e4
    side = (end - centre).dot(xdir)
    rect = (0.0, -L, L, L) if side > 0 else (-L, -L, 0.0, L)
    src = source_shapes(base)
    cut = drawing_shape(doc, src, "Half", centre, nd, xdir, ydir, rect, 0.0, label="Half Section of %s" % base.Label)
    label = label or take_label(page)
    v = D.new_view(page, [], nd, xdir, at, scale if scale is not None else view_scale(base),
                   style or getattr(base, "SWDisplayStyle", "") or "Hidden Lines Removed",
                   label="Section View %s-%s" % (label, label))
    v.XSource = []
    v.Source = [cut]
    v.addProperty("App::PropertyString", "SWSectionKind", "FreeCAD", "Aligned / Half Section shape")
    v.SWSectionKind = "Half Section " + shape
    v.addProperty("App::PropertyString", "SectionSymbol", "FreeCAD", "section label")
    v.SectionSymbol = label
    v.addProperty("App::PropertyVectorList", "SWCutLine", "FreeCAD", "the cutting line (model)")
    v.SWCutLine = [start, centre, end]
    D.set_parent(v, base)
    try:
        from . import drawhalfcut
        drawhalfcut.begin(v, base)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: half section: %s\n" % error)
    doc.recompute()
    return v


def section_options(s, only_cut=False, scale_hatch=False, emphasize=False, hatch_scale=1.0, hatch_angle=0.0):
    """SolidWorks' Section View options on a TechDraw section (a half section, made on the model, has no hatch)."""
    for name, val in (("SWOnlyCutFaces", only_cut), ("SWScaleHatch", scale_hatch), ("SWEmphasizeOutline", emphasize)):
        if name not in s.PropertiesList:
            s.addProperty("App::PropertyBool", name, "FreeCAD", "Section View option")
        setattr(s, name, val)
    if hasattr(s, "TrimAfterCut"):
        s.TrimAfterCut = bool(only_cut)
    if hasattr(s, "HatchScale"):
        s.HatchScale = hatch_scale * (view_scale(s) if scale_hatch else 1.0)
        s.HatchRotation = hatch_angle
    try:
        vo = s.ViewObject
        if "SWBaseLineWidth" not in s.PropertiesList:
            s.addProperty("App::PropertyFloat", "SWBaseLineWidth", "FreeCAD", "line width before Emphasize outline")
            s.SWBaseLineWidth = float(vo.LineWidth)
        vo.LineWidth = s.SWBaseLineWidth * (1.8 if emphasize and not EMPHASIZE_CUT_OUTLINE else 1.0)
    except Exception as _fw_err:
        _fw_log("drawviews.py:963", _fw_err)
    if EMPHASIZE_CUT_OUTLINE:
        try:
            emphasize_cut_outline(s)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Emphasize outline: %s\n" % error)
    if drawunfold.hatches(s):
        auto_hatch(s)


def hide_shoulders(s, on=True):
    """Hide cutting line shoulders (an offset section): TechDraw's cutting line on the base view gives way to one
    drawn here with only its two end legs and letters; off: TechDraw's line again."""
    from . import drawannot as DA, drawattach
    doc = s.Document
    page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None)
    base = s.BaseView
    if getattr(base, "SWDepthTwinOf", ""):
        base = doc.getObject(base.SWDepthTwinOf)
    if page is None or base is None:
        return None
    for o in list(page.Views):
        if getattr(o, "SWShouldersOf", "") == s.Name:
            doc.removeObject(o.Name)
    if "SWHideShoulders" not in s.PropertiesList:
        s.addProperty("App::PropertyBool", "SWHideShoulders", "FreeCAD", "Hide cutting line shoulders")
    s.SWHideShoulders = bool(on)
    pts = [(q.x, q.y) for q in (getattr(s, "SWCutPoints", None) or [])]
    try:
        base.ViewObject.ShowSectionLine = not on
    except Exception as _fw_err:
        _fw_log("drawviews.py:987", _fw_err)
    if not on or len(pts) < 2:
        doc.recompute()
        return None
    cx = sum(q[0] for q in pts) / len(pts)
    cy = sum(q[1] for q in pts) / len(pts)
    body = ""
    for a, b in ((pts[0], pts[1]), (pts[-1], pts[-2])):
        (x0, y0), (x1, y1) = a, b
        L = math.hypot(x1 - x0, y1 - y0) or 1.0
        x1, y1 = x0 + (x1 - x0) / L * min(L, 8.0), y0 + (y1 - y0) / L * min(L, 8.0)
        body += ('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="0.7"/>'
                 % (x0 - cx, -(y0 - cy), x1 - cx, -(y1 - cy)))
        body += ('<text x="%g" y="%g" font-family="osifont, Arial" font-size="5" text-anchor="middle">%s</text>'
                 % (x0 - cx, -(y0 - cy) - 2, s.SectionSymbol))
    reach = max(math.hypot(q[0] - cx, q[1] - cy) for q in pts) + 6
    line = DA.svg_symbol(page, "SectionLine", body, reach, (cx, cy), "Section Line %s-%s (no shoulders)" % (
        s.SectionSymbol, s.SectionSymbol), "SectionLine")
    line.addProperty("App::PropertyString", "SWShouldersOf", "FreeCAD", "its section view")
    line.SWShouldersOf = s.Name
    drawattach.attach(line, base)
    doc.recompute()
    return line


class SectionViewPanel(D._Panel):
    TITLE = "Section View"
    PIXMAP = "TechDraw_SectionView"
    GROUP_ORDER = ("Display State", "Display Style", "Scale", "Dimension Type", "Cosmetic Thread Display",
                   "Automatic View Update")      # as the Drawing View PM and SolidWorks'
    KINDS = ("Vertical", "Horizontal", "Auxiliary", "Aligned")

    def build(self):
        self.say(SECTION_MESSAGE)   # SW text (Drawing Basics 7:36)
        self.tabs = QtWidgets.QTabBar(self.form)
        self.tabs.setObjectName("SWSectionTabs")
        self.tabs.addTab("Section")
        self.tabs.addTab("Half Section")
        self.lay.addWidget(self.tabs)
        hbox, hlay = D._group("Half Section", self.form)
        self.half = QtWidgets.QComboBox(hbox)
        self.half.setObjectName("SWHalfSectionShape")
        self.half.addItems(HALF_SHAPES)
        hlay.addWidget(self.half)
        self.lay.addWidget(hbox)
        self.half_box = hbox
        hbox.hide()
        self.points = []
        box, lay = D._group("Cutting Line", self.form)
        row = QtWidgets.QGridLayout()           # two by two: the four in one row made the pane wider than 300 px
        self.kind = QtWidgets.QButtonGroup(box)
        for n, k in enumerate(self.KINDS):
            b = QtWidgets.QToolButton(box)
            b.setText(k)
            b.setCheckable(True)
            b.setObjectName("SWSectionCut" + k)
            b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            self.kind.addButton(b, n)
            row.addWidget(b, n // 2, n % 2)
            if k == "Vertical":
                b.setChecked(True)
        lay.addLayout(row)
        self.cut_box = box
        self.tabs.currentChanged.connect(self.tab_changed)
        self.auto = QtWidgets.QCheckBox("Auto-start section view", box)
        self.auto.setObjectName("SWSectionAutoStart")
        self.auto.setChecked(False)          # SolidWorks' default (SW read 3d): the pop-up waits for OK
        lay.addWidget(self.auto)
        self.lay.addWidget(box)
        box, lay = D._group("Section Line", self.form)
        self.line_box = box                  # titled Cutting Line on page 2, as SolidWorks' Section View A-A
        self.flip = QtWidgets.QPushButton("Flip Direction", box)
        self.flip.setObjectName("SWSectionFlip")
        self.flip.clicked.connect(self.flip_direction)
        lay.addWidget(self.flip)
        self.auto_flip = QtWidgets.QCheckBox("Auto Flip", box)
        self.auto_flip.setObjectName("SWSectionAutoFlip")
        self.auto_flip.setToolTip("On: the section looks the way of the side you place it on. Off: it keeps the "
                                  "cutting line's direction wherever it goes.")
        lay.addWidget(self.auto_flip)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Label:", box))
        self.label = QtWidgets.QLineEdit(self._peek_label(), box)
        self.label.setObjectName("SWSectionLabel")
        self.label.editingFinished.connect(self.relabel)
        row.addWidget(self.label)
        lay.addLayout(row)
        D.label_font_row(self, lay, "SWSection")
        self.lay.addWidget(box)
        box, lay = D._group("Section View", self.form)
        self.partial = QtWidgets.QCheckBox("Partial section", box)
        self.partial.setObjectName("SWSectionPartial")
        self.partial.setToolTip("Live when the cutting line is shorter than the model: only what it crosses is cut.")
        self.partial.hide()               # drawings-land274: shown once the cutting line is short (never greyed)
        self.partial.toggled.connect(self.repartial)
        lay.addWidget(self.partial)
        self.only_cut = QtWidgets.QCheckBox("Slice section", box)        # SolidWorks: only the cut faces
        self.only_cut.setObjectName("SWSectionOnlyCut")
        self.auto_hatch_main = QtWidgets.QCheckBox("Auto hatching", box)
        self.auto_hatch_main.setObjectName("SWSectionAutoHatching")
        self.randomize = QtWidgets.QCheckBox("Randomize scale", box)
        self.randomize.setObjectName("SWSectionRandomizeScale")
        self.randomize.hide()             # shown with Auto hatching on
        self.shoulders = QtWidgets.QCheckBox("Hide cutting line shoulders", box)
        self.shoulders.setObjectName("SWSectionHideShoulders")
        self.shoulders.hide()             # shown once the cutting line has offsets
        self.scale_hatch = QtWidgets.QCheckBox("Scale hatch pattern", box)
        self.scale_hatch.setObjectName("SWSectionScaleHatch")
        self.emphasize = QtWidgets.QCheckBox("Emphasize outline", box)
        self.emphasize.setObjectName("SWSectionEmphasize")
        lay.addWidget(self.only_cut)
        lay.addWidget(self.auto_hatch_main)
        lay.addWidget(self.randomize)
        lay.addWidget(self.shoulders)
        for w in (self.only_cut, self.scale_hatch, self.emphasize):
            w.toggled.connect(self.reoption)
        lay.addWidget(self.scale_hatch)
        lay.addWidget(self.emphasize)
        self.auto_hatch_main.toggled.connect(self.main_auto_hatch)
        self.randomize.toggled.connect(self.rerandom)
        self.shoulders.toggled.connect(self.reshoulders)
        self.lay.addWidget(box)
        box, lay = D._group("Surface Bodies", self.form)
        box.setCheckable(True)
        box.setChecked(True)
        box.setObjectName("SWSectionSurfaceBodiesGroup")
        self.surface_bodies = QtWidgets.QCheckBox("Display surface bodies", box)
        self.surface_bodies.setObjectName("SWSectionDisplaySurfaceBodies")
        self.surface_bodies.setChecked(True)
        self.surface_bodies.toggled.connect(self.resurfaces)
        lay.addWidget(self.surface_bodies)
        self.lay.addWidget(box)
        DL.fold(box)
        box, lay = D._group("Hatch", self.form)
        grid = QtWidgets.QGridLayout()
        self.hatch_scale = QtWidgets.QDoubleSpinBox(box)
        self.hatch_scale.setObjectName("SWSectionHatchScale")
        self.hatch_scale.setRange(0.01, 100)
        self.hatch_scale.setValue(1.0)
        self.hatch_angle = QtWidgets.QDoubleSpinBox(box)
        self.hatch_angle.setObjectName("SWSectionHatchAngle")
        self.hatch_angle.setRange(-360, 360)
        self.hatch_angle.setSuffix("\u00b0")
        grid.addWidget(QtWidgets.QLabel("Hatch pattern scale:", box), 0, 0)
        grid.addWidget(self.hatch_scale, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Hatch pattern angle:", box), 1, 0)
        grid.addWidget(self.hatch_angle, 1, 1)
        self.hatch_scale.valueChanged.connect(self.reoption)
        self.hatch_angle.valueChanged.connect(self.reoption)
        lay.addLayout(grid)
        self.lay.addWidget(box)
        box, lay = D._group("Section Depth", self.form)
        self.depth_on = QtWidgets.QCheckBox("Section depth", box)
        self.depth_on.setObjectName("SWSectionDepthOn")
        self.depth = QtWidgets.QDoubleSpinBox(box)
        self.depth.setObjectName("SWSectionDepth")
        self.depth.setRange(0.01, 100000)
        self.depth.setValue(10.0)
        self.depth.setSuffix("mm")
        DL.sets(self.depth_on, True, self.depth)        # a depth typed turns Section depth on
        self.depth_on.toggled.connect(self.redepth)
        self.depth.editingFinished.connect(self.redepth)
        lay.addWidget(self.depth_on)
        lay.addWidget(self.depth)
        self.lay.addWidget(box)
        # SolidWorks' Section View dialog of an assembly (Section Scope): shown once a section of an assembly is placed
        box, lay = D._group("Section Scope", self.form)
        box.setObjectName("SWSectionScopeGroup")
        lay.addWidget(QtWidgets.QLabel("Excluded components:", box))
        self.scope_list = QtWidgets.QListWidget(box)
        self.scope_list.setObjectName("SWSectionScopeList")
        self.scope_list.setMaximumHeight(140)
        lay.addWidget(self.scope_list)
        self.scope_instances = QtWidgets.QCheckBox("Don't cut all instances", box)
        self.scope_instances.setObjectName("SWSectionScopeAllInstances")
        self.scope_instances.setToolTip("Checked: excluding a component excludes all its instances.")
        self.scope_fasteners = QtWidgets.QCheckBox("Exclude fasteners", box)
        self.scope_fasteners.setObjectName("SWSectionScopeFasteners")
        self.scope_show_fasteners = QtWidgets.QCheckBox("Show excluded fasteners", box)
        self.scope_show_fasteners.setObjectName("SWSectionScopeShowFasteners")
        self.scope_show_fasteners.setChecked(True)
        self.scope_auto_hatch = QtWidgets.QCheckBox("Auto hatching", box)
        self.scope_auto_hatch.setObjectName("SWSectionAutoHatch")
        self.scope_auto_hatch.setToolTip("Each component's cut gets its own hatch (45\u00b0, 135\u00b0, then "
                                         "closer lines).")
        self.scope_auto_hatch.setChecked(True)
        for w in (self.scope_instances, self.scope_fasteners, self.scope_show_fasteners, self.scope_auto_hatch):
            lay.addWidget(w)
        self.scope_box = box
        self.scope_comps = []
        self.scope_busy = False
        self.scope_list.itemChanged.connect(self.scope_item_changed)
        self.scope_fasteners.toggled.connect(self.scope_fasteners_changed)
        self.scope_instances.toggled.connect(lambda *_: self.rescope())
        self.scope_show_fasteners.toggled.connect(lambda *_: self.rescope())
        self.scope_auto_hatch.toggled.connect(self.re_auto_hatch)
        self.scope_auto_hatch.toggled.connect(lambda on: self._sync_hatch(on))
        self.lay.addWidget(box)
        box.hide()
        # SolidWorks' Section View dialog of a part with ribs: the ribs the cut leaves unhatched
        box, lay = D._group("Excluded Ribs", self.form)
        box.setObjectName("SWSectionRibGroup")
        lay.addWidget(QtWidgets.QLabel("Rib features not cut:", box))
        self.rib_list = QtWidgets.QListWidget(box)
        self.rib_list.setObjectName("SWSectionRibList")
        self.rib_list.setMaximumHeight(120)
        lay.addWidget(self.rib_list)
        self.rib_list.itemChanged.connect(lambda *_: self.rerib())
        self.rib_box = box
        self.lay.addWidget(box)
        box.hide()
        D._import_group(self, "Import annotation from", "SWSection")
        box, lay = D._group("Display Style", self.form)
        self.style = D.StyleButtons(box, "SWDrawDisplayStyle", "Hidden Lines Removed")
        self.style.currentTextChanged.connect(self.restyle)
        lay.addWidget(self.style)
        self.lay.addWidget(box)
        D.extra_groups(self, "Projected", "Draft quality", lay, "SWSection")
        DL.sets(self.parent_style, False, *self.style.buttons.values())   # a style clicked turns Use parent style off
        self.parent_style.toggled.connect(self.parent_style_changed)
        # SolidWorks' Section View A-A page: Scale (o) Use parent scale ( ) Use sheet scale ( ) Use custom scale
        box, lay = D._group("Scale", self.form)
        self.use_parent = QtWidgets.QRadioButton("Use parent scale", box)
        self.use_parent.setObjectName("SWSectionParentScale")
        self.use_parent.setChecked(True)
        self.use_sheet = QtWidgets.QRadioButton("Use sheet scale", box)
        self.use_sheet.setObjectName("SWSectionSheetScale")
        self.use_custom = QtWidgets.QRadioButton("Use custom scale", box)
        self.use_custom.setObjectName("SWSectionCustomScale")
        self.scale_combo = QtWidgets.QComboBox(box)
        self.scale_combo.setObjectName("SWSectionScaleCombo")
        self.scale_combo.setEditable(True)
        self.scale_combo.addItems(D.SCALES)
        self.scale_combo.setCurrentText(D.scale_text(1.0))
        combo = self.scale_combo          # live, as the other view PMs: a scale picked makes it the custom scale
        combo.activated.connect(lambda *_: QtWidgets.QApplication.focusWidget() in (combo, combo.lineEdit(),
                                                                                     combo.view())
                                and self.use_custom.setChecked(True))
        combo.lineEdit().textEdited.connect(lambda *_: self.use_custom.setChecked(True))
        combo.currentTextChanged.connect(lambda *_: self.use_custom.isChecked() and self.rescale())
        for w in (self.use_parent, self.use_sheet, self.use_custom):
            w.toggled.connect(lambda on: on and self.rescale())
        for w in (self.use_parent, self.use_sheet, self.use_custom, self.scale_combo):
            lay.addWidget(w)
        self.lay.addWidget(box)
        self._after.append(lambda: self.set_page(1))
        self.base = None
        self.line = None
        self.first = None
        self.section = None
        self.offsets = []
        self.offset_mode = None
        self.offset_clicks = []
        self.snaps = None, []       # (where the view is, the points of its lines): see caught
        self.popup = None

    # ---- Section View Assist
    def show_assist(self, p):
        gv = D.page_view(self.page)
        if gv is None:
            return
        if self.popup is None:
            self.popup = SectionAssist(self, gv.viewport())
        vp = gv.mapFromScene(D.to_scene(p[0], p[1]))
        r = gv.viewport().rect()
        x = min(max(4, vp.x() + 20), r.width() - self.popup.width() - 4)
        y = min(max(4, vp.y() - self.popup.height() - 20), r.height() - self.popup.height() - 4)
        self.popup.move(x, y)
        self.popup.show()
        self.popup.raise_()

    def hide_assist(self):
        if self.popup is not None:
            self.popup.hide()

    def assist(self, name):
        modes = {"SWSectionArcOffset": "Arc", "SWSectionSingleOffset": "Single", "SWSectionNotchOffset": "Notch"}
        if name in modes:
            mode = modes[name]
            self.offset_mode = None if self.offset_mode == mode else mode
            self.offset_clicks = []
            for n, m in modes.items():
                b = self.popup.findChild(QtWidgets.QToolButton, n)
                b.setChecked(self.offset_mode == m)
            self.say({"Single": "Single Offset: click where the step starts on the cutting line, then where the line "
                                "goes.",
                      "Arc": "Arc Offset: click where the arc starts on the cutting line, then where the line goes.",
                      "Notch": "Notch Offset: click the notch's start and end on the cutting line, then its depth.",
                      None: SECTION_OK_MESSAGE}[self.offset_mode])
        elif name == "SWSectionAssistUndo":
            if self.offsets:
                self.offsets.pop()
            self.offset_clicks = []
            self.say("Offset undone. %d offset(s) left." % len(self.offsets))
        elif name == "SWSectionAssistOK":
            self.placing()
        elif name == "SWSectionAssistCancel":
            self.hide_assist()
            self.line, self.offsets, self.offset_mode, self.offset_clicks = None, [], None, []
            self.set_page(1)
            self.say("Cutting line canceled. Click in a view to place it again.")
        drawplacing.section(self)

    def _assist_click(self, p):
        """A click while an offset is being added; True when it was used."""
        if self.offset_mode is None or not isinstance(self.line, tuple):
            return False
        self.offset_clicks.append(p)
        need = 3 if self.offset_mode == "Notch" else 2
        if len(self.offset_clicks) < need:
            self.say("Click %d of %d for the %s Offset." % (len(self.offset_clicks) + 1, need, self.offset_mode))
            return True
        self.offsets.append(tuple([self.offset_mode] + self.offset_clicks))
        self.offset_clicks = []
        self.assist({"Arc": "SWSectionArcOffset", "Single": "SWSectionSingleOffset"}.get(self.offset_mode,
                                                                                       "SWSectionNotchOffset"))
        self.say(SECTION_OK_MESSAGE)
        return True

    # ---- the cutting line and the new view in blue, as the pointer moves
    def sheet_move(self, p):
        drawplacing.section(self, self.caught(p))

    def caught(self, p):
        """p, or the center, end point or midpoint of the view's lines beside it: the cutting line goes through it exactly.
        (A line a little beside a hole's center showed the hole too narrow in the section, without a word.)"""
        if p is None or self.section is not None or self.line is not None and self.offset_mode is None:
            return p                    # the next click places the view
        v = self.base if self.line is not None or self.first is not None or self.points else view_at(self.page, p)
        if v is None:
            return p
        try:
            at = (v.Name, float(v.X), float(v.Y), view_scale(v), float(v.Rotation))
            if self.snaps[0] != at or not self.snaps[1]:
                from . import drawsketchedit
                self.snaps = at, [(kind != "Center Point", q) for kind, q in drawsketchedit._view_edges(self.page, v)[0]
                                  if kind in ("Center Point", "Point", "Midpoint")]
            gv = D.page_view(self.page)
            pixels = (gv.mapFromScene(D.to_scene(100, 0)) - gv.mapFromScene(D.to_scene(0, 0))).x() / 100.0 if gv is not None else 0
            reach = max(2.0, 8 / pixels if pixels > 0 else 0)
            # a center comes first: the lines of its center mark have ends and midpoints right beside it
            near = [(other, math.dist(p, q), q) for other, q in self.snaps[1] if math.dist(p, q) <= reach]
            return tuple(min(near)[2]) if near else p
        except Exception as _fw_err:
            _fw_log("drawviews.py:caught", _fw_err)
            return p

    sheet_clicked = sheet_move

    def sheet_drawn(self, p):
        """The mouse button came up away from where it went down: an Auxiliary line drawn in one go."""
        if self.first is not None and self.line is None:
            self.sheet_click(p)

    def tab_changed(self, n):
        half = n == 1
        self.half_box.setVisible(half)
        for b in self.kind.buttons():
            DL.row(b, not half)
        self.say("Click the center of the half section in a view." if half else
                 SECTION_MESSAGE)

    def _peek_label(self):
        cur = getattr(self.page, "FreeWorksNextViewLabel", "") if hasattr(self.page, "FreeWorksNextViewLabel") else ""
        return cur or "A"

    def set_page(self, n):
        """SolidWorks' two pages: Section View Assist (Section | Half Section tabs, Cutting Line) until the cutting
        line is done, then Section View A-A (Cutting Line: Flip Direction, label; Section View; Scale...)."""
        self.page_no = n
        first = n == 1
        keep = ("SWDrawGroup_Message", "SWSectionScopeGroup", "SWSectionRibGroup", "SWDrawGroup_HalfSection",
                "SWDrawGroup_CuttingLine")
        for box in self.form.findChildren(QtWidgets.QGroupBox):
            if box.parent() is self.form and box.objectName() not in keep:
                box.setVisible(not first)
        self.tabs.setVisible(first)
        self.cut_box.setVisible(first)
        self.half_box.setVisible(first and self.tabs.currentIndex() == 1)
        self.line_box.setTitle("Section Line" if first else "Cutting Line")
        if not first:
            label = self.label.text().strip() or "A"
            self.form.setWindowTitle("Section View %s-%s" % (label, label))

    def placing(self):
        """The cutting line is done: page 2, the section view follows the next click."""
        self.hide_assist()
        self.offset_mode = None
        self.set_page(2)
        self.say("Click in the graphics area to place the new view.")

    def parent_scale(self):
        return view_scale(self.base) if self.base is not None else 1.0

    def rescale(self):
        s = self.section
        if s is None or self.base is None:
            return
        mode, factor = D.view_scale_choice(self, self.base)
        if mode == "Parent":
            D.follow_parent_scale(s, self.base)
        elif mode == "Sheet":
            s.ScaleType = "Page"
            D.set_scale_mode(s, "Sheet")
        else:
            s.ScaleType = "Custom"
            s.Scale = factor
            D.set_scale_mode(s, "Custom")
        self.doc.recompute()

    def _style(self):
        if self.parent_style.isChecked() and self.base is not None:
            return getattr(self.base, "SWDisplayStyle", "") or self.style.currentText()
        return self.style.currentText()

    def kind_name(self):
        b = self.kind.checkedButton()
        return b.text() if b is not None else "Vertical"

    def sheet_click(self, p):
        if self.section is not None:
            return False
        p = self.caught(p)
        if self._assist_click(p):
            return True
        if self.line is None and (self.tabs.currentIndex() == 1 or self.kind_name() == "Aligned"):
            if not self.points:
                v = view_at(self.page, p)
                if v is None:
                    self.say("Click inside a drawing view to place the cutting line.")
                    return True
                self.base = v
            self.points.append(p)
            if self.tabs.currentIndex() == 1:
                self.line = half_profile(self.base, p, self.half.currentText())
            elif len(self.points) == 1:
                self.say("Click the end of the first cutting line.")
                return True
            elif len(self.points) == 2:
                self.say("Click the end of the second cutting line.")
                return True
            else:
                c, p1, p2 = self.points
                self.line = [p1, c, p2]
            self.points = []
            self.placing()             # no offsets for a half / aligned line: no pop-up to wait on
            return True
        if self.line is None:
            if self.first is None:
                v = view_at(self.page, p)
                if v is None:
                    self.say("Click inside a drawing view to place the cutting line.")
                    return True
                self.base = v
                if self.kind_name() == "Auxiliary":
                    self.first = p
                    self.say("Click to set the cutting line's angle.")
                    return True
                if self.kind_name() == "Vertical":
                    self.line = ((p[0], p[1] - 1.0), (p[0], p[1] + 1.0))
                else:
                    self.line = ((p[0] - 1.0, p[1]), (p[0] + 1.0, p[1]))
            else:
                self.line = (self.first, p)
                self.first = None
            if self.auto.isChecked():
                self.placing()               # SolidWorks: Auto-start section view places it at once, no pop-up
                return True
            self.show_assist(p)
            self.say(SECTION_OK_MESSAGE)
            return True
        self.hide_assist()
        if getattr(self, "page_no", 2) == 1:
            self.set_page(2)
        label = self.label.text().strip() or None
        if label is None or label == self._peek_label():
            label = take_label(self.page)
        if isinstance(self.line, list) and self.tabs.currentIndex() == 1:
            self.section = make_half_section(self.page, self.base, self.line, p, self.half.currentText(), label,
                                             style=self._style())
        elif isinstance(self.line, list):
            pts = drawplacing.to_ends(self.line, view_box(self.base, fresh=True))
            self.section = make_complex_section(self.page, self.base, pts, p, "Aligned", label, style=self._style())
            self.section.SWSectionKind = "Aligned"
        elif self.offsets:
            pts = drawplacing.to_ends(offset_line(self.base, self.kind_name(), self.line, self.offsets),
                                      view_box(self.base, fresh=True))
            self.section = make_offset_section(self.page, self.base, self.kind_name(), pts, p, label,
                                               style=self._style(), side=self.fixed_side())
            self.section.addProperty("App::PropertyVectorList", "SWCutPoints", "FreeCAD", "cutting line (sheet)")
            self.section.SWCutPoints = [V(q[0], q[1], 0) for q in pts]
        else:
            self.section = make_section(self.page, self.base, self.kind_name(), self.line, p, label,
                                        style=self._style(), side=self.fixed_side())
        if self.section.TypeId == "TechDraw::DrawComplexSection":
            drawcutends.note(self.section)
            drawunfold.follow(self.section)
        self.label.setText(label)
        self.form.setWindowTitle("Section View %s-%s" % (label, label))
        self.made.append(self.section)
        self._after_place()
        if not self.use_parent.isChecked():
            self.rescale()
        if self.section.TypeId != "TechDraw::DrawViewPart":
            self.reoption()
            if self.depth_on.isChecked():
                self.redepth()
        self.fill_scope()
        self.fill_ribs()
        if getattr(self.section, "SWSectionKind", "") == "Aligned" and not (drawcutends.drawable(self.section)
                                                                            and self.section.getVisibleEdges()):
            self.say("FreeCAD can't draw Section View %s-%s right along this cutting line. Cancel, and %s."
                     % (label, label, drawcutends.way_out(self.section)))
            return True
        self.say("Section View %s-%s placed. Flip Direction or change the label, then OK." % (label, label))
        return True

    # ---- Section Scope
    def fill_scope(self):
        s = self.section
        if s is None or s.TypeId == "TechDraw::DrawViewPart" or self.base is None:
            return
        comps = components(source_shapes(self.base))
        if len(comps) < 2:
            return
        self.scope_comps = comps
        self.scope_busy = True
        self.scope_list.clear()
        for c in comps:
            it = QtWidgets.QListWidgetItem(c["label"], self.scope_list)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Unchecked)
            it.setData(QtCore.Qt.UserRole, c["name"])
        self.scope_busy = False
        self.scope_box.show()
        self.re_auto_hatch(self.scope_auto_hatch.isChecked())

    def fill_ribs(self):
        s = self.section
        if s is None or s.TypeId == "TechDraw::DrawViewPart" or self.base is None:
            return
        ribs = ribs_of(source_shapes(self.base))
        if not ribs:
            return
        self.rib_list.blockSignals(True)
        self.rib_list.clear()
        for r in ribs:
            it = QtWidgets.QListWidgetItem(r.Label, self.rib_list)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Unchecked)      # SolidWorks: the ribs picked here are left unhatched
            it.setData(QtCore.Qt.UserRole, r.Name)
        self.rib_list.blockSignals(False)
        self.rib_box.show()
        self.rerib()

    def rerib(self):
        if self.section is None:
            return
        names = [self.rib_list.item(i).data(QtCore.Qt.UserRole) for i in range(self.rib_list.count())
                 if self.rib_list.item(i).checkState() == QtCore.Qt.Checked]
        try:
            set_excluded_ribs(self.section, names)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: excluded ribs: %s\n" % error)

    def re_auto_hatch(self, on):
        if self.section is not None and self.scope_comps:
            set_auto_hatch(self.section, on)

    def scope_item_changed(self, item):
        if self.scope_busy:
            return
        if self.scope_instances.isChecked():
            # all instances of the part go together
            n = item.data(QtCore.Qt.UserRole)
            part = next((c["part"] for c in self.scope_comps if c["name"] == n), None)
            self.scope_busy = True
            for i in range(self.scope_list.count()):
                other = self.scope_list.item(i)
                c = self.scope_comps[i]
                if other is not item and c["part"] == part:
                    other.setCheckState(item.checkState())
            self.scope_busy = False
        self.rescope()

    def scope_fasteners_changed(self, on):
        self.scope_busy = True
        for i in range(self.scope_list.count()):
            if is_fastener(self.scope_comps[i]):
                self.scope_list.item(i).setCheckState(QtCore.Qt.Checked if on else QtCore.Qt.Unchecked)
        self.scope_busy = False
        self.rescope()

    def scope_names(self):
        return [self.scope_list.item(i).data(QtCore.Qt.UserRole) for i in range(self.scope_list.count())
                if self.scope_list.item(i).checkState() == QtCore.Qt.Checked]

    def rescope(self):
        if self.section is None or self.scope_busy or not self.scope_comps:
            return
        names = self.scope_names()
        hidden = [] if self.scope_show_fasteners.isChecked() else \
            [c["name"] for c in self.scope_comps if c["name"] in names and is_fastener(c)]
        set_section_scope(self.section, names, hidden)

    def fixed_side(self):
        """Auto Flip off: the cutting line's own direction (to the right of the line as drawn: Vertical, drawn
        upwards, puts the view to its right, Horizontal below), wherever the view is put. On: None (the side
        clicked)."""
        if self.auto_flip.isChecked() or not isinstance(self.line, tuple):
            return None
        kind = self.kind_name()
        if kind == "Vertical":
            return (1.0, 0.0)
        if kind == "Horizontal":
            return (0.0, -1.0)
        (ax, ay), (bx, by) = self.line
        return (by - ay, -(bx - ax))

    def short_line(self):
        """(u0, u1, model axis) of an Auxiliary cutting line that does not cross the whole view, else None."""
        if self.kind_name() != "Auxiliary" or not isinstance(self.line, tuple) or self.offsets or self.base is None:
            return None
        (ax, ay), (bx, by) = self.line
        L = math.hypot(bx - ax, by - ay)
        if L < 1e-6:
            return None
        ex, ey = (bx - ax) / L, (by - ay) / L
        a, b, c, e = view_box(self.base)
        mx, my = (ax + bx) / 2.0, (ay + by) / 2.0
        ts = [(x - mx) * ex + (y - my) * ey for x in (a, c) for y in (b, e)]
        if -L / 2 <= min(ts) + 1e-6 and max(ts) - 1e-6 <= L / 2:
            return None                           # it crosses the whole view
        k = view_scale(self.base)
        axis = D._unit(to_model(self.base, (mx + ex, my + ey)) - to_model(self.base, (mx, my)))
        return (-L / 2 / k, L / 2 / k, axis)

    def _after_place(self):
        s = self.section
        DL.row(self.partial, self.short_line() is not None and s.TypeId == "TechDraw::DrawViewSection")
        DL.row(self.shoulders, bool(self.offsets))
        DL.row(self.randomize, self.auto_hatch_main.isChecked())
        self.annotation_views.clear()
        it = QtWidgets.QListWidgetItem(D.annotation_view_name(self.base), self.annotation_views)
        it.setCheckState(QtCore.Qt.Checked)
        if self.auto_hatch_main.isChecked() and not getattr(s, "SWAutoHatch", False):
            self.main_auto_hatch(True)
        if not self.surface_bodies.isChecked():
            self.resurfaces(False)

    def _sync_hatch(self, on):
        self.auto_hatch_main.blockSignals(True)
        self.auto_hatch_main.setChecked(on)
        self.auto_hatch_main.blockSignals(False)
        DL.row(self.randomize, on)

    def main_auto_hatch(self, on):
        """Section View > Auto hatching (the same as Section Scope's): each cut body its own hatch."""
        DL.row(self.randomize, on)
        self.scope_auto_hatch.blockSignals(True)
        self.scope_auto_hatch.setChecked(on)
        self.scope_auto_hatch.blockSignals(False)
        if self.section is not None and self.section.TypeId != "TechDraw::DrawViewPart":
            self.re_auto_hatch(on)

    def rerandom(self, on):
        s = self.section
        if s is None:
            return
        if "SWAutoHatchRandom" not in s.PropertiesList:
            s.addProperty("App::PropertyBool", "SWAutoHatchRandom", "FreeCAD", "Auto hatching: Randomize scale")
        s.SWAutoHatchRandom = bool(on)
        auto_hatch(s)
        self.doc.recompute()

    def repartial(self, on):
        s = self.section
        span = self.short_line()
        if s is None or span is None:
            return
        for name, kind in (("SWPartialSection", "App::PropertyBool"), ("SWPartialSpan", "App::PropertyFloatList"),
                           ("SWPartialAxis", "App::PropertyVector")):
            if name not in s.PropertiesList:
                s.addProperty(kind, name, "FreeCAD", "Partial section")
        s.SWPartialSection = bool(on)
        s.SWPartialSpan = [span[0], span[1]]
        s.SWPartialAxis = span[2]
        _rebuild_twin(s)

    def resurfaces(self, on):
        s = self.section
        if s is None or s.TypeId == "TechDraw::DrawViewPart":
            return
        if "SWDisplaySurfaceBodies" not in s.PropertiesList:
            s.addProperty("App::PropertyBool", "SWDisplaySurfaceBodies", "FreeCAD", "Section: Display surface bodies")
        s.SWDisplaySurfaceBodies = bool(on)
        _rebuild_twin(s)

    def reshoulders(self, on):
        if self.section is not None:
            hide_shoulders(self.section, on)

    def flip_direction(self):
        s = self.section
        if s is None:
            return
        want = -V(s.Direction)
        s.SectionNormal = -V(s.SectionNormal)
        if (V(s.Direction) - want).Length > 1e-9:     # TechDraw turns the view with the normal; else we do
            s.Direction = want
        s.XDirection = -V(s.XDirection)          # seen from the other side, still upright
        self.doc.recompute()
        if (getattr(s.BaseView, "SWDepthTwinOf", "") or section_scope(s)[0] or getattr(s, "SWAutoHatch", False)
                or drawcutends.shows_front(s)):
            _rebuild_twin(s)

    def relabel(self):
        s = self.section
        t = self.label.text().strip()
        if s is None or not t:
            return
        s.SectionSymbol = t
        s.Label = "Section View %s-%s" % (t, t)
        self.doc.recompute()
        if getattr(s, "SWSectionDepth", 0.0) or section_scope(s)[0] or getattr(s, "SWAutoHatch", False):
            _rebuild_twin(s)

    def reoption(self, *_):
        s = self.section
        if s is not None:
            section_options(s, self.only_cut.isChecked(), self.scale_hatch.isChecked(), self.emphasize.isChecked(),
                            self.hatch_scale.value(), self.hatch_angle.value())
            self.doc.recompute()

    def redepth(self, *_):
        if self.section is not None and self.section.TypeId != "TechDraw::DrawViewPart":
            set_section_depth(self.section, self.depth.value() if self.depth_on.isChecked() else 0.0)

    def restyle(self, style):
        if self.section is not None:
            D.set_display_style(self.section, style)
            self.doc.recompute()

    def parent_style_changed(self, on):
        if on and self.base is not None:
            self.style.setCurrentText(getattr(self.base, "SWDisplayStyle", "") or "Hidden Lines Removed")

    def drop_assist(self):
        if self.popup is not None:
            self.popup.hide()
            self.popup.setObjectName("")
            self.popup.deleteLater()
            self.popup = None

    def accept(self):
        """Enter or the green check with the cutting line on the view: on to placing the section, as the pop-up's check.
        (The page closed and there was no section.)"""
        if self.section is None and self.line is not None and self.page_no == 1:
            self.placing()
            return False
        return D._Panel.accept(self)

    def reject(self):
        self.drop_assist()
        return D._Panel.reject(self)

    def finish(self):
        self.drop_assist()
        if self.section is not None:
            if self.parent_style.isChecked() and self.base is not None:
                D.set_display_style(self.section, getattr(self.base, "SWDisplayStyle", "") or self.style.currentText())
            D.apply_extra(self, self.section)
            if self.base is not None:
                D.set_parent(self.section, self.base)
                if self.use_parent.isChecked():
                    D.set_scale_mode(self.section, "Parent")
            D.apply_label_font(self, self.section)
            D.run_import(self, self.section)


# --------------------------------------------------------------------------- Detail View
def make_detail(page, base, centre, radius, at, label=None, scale=None, outline=False, pin=False):
    """A detail view of base around sheet point centre with sheet radius radius, placed at at."""
    doc = page.Document
    from . import newdoc
    newdoc._serial_projections()
    k = view_scale(base)
    from . import drawbrokenlines
    u, w = drawbrokenlines.geometry(base, centre)
    dt = doc.addObject("TechDraw::DrawViewDetail", "DetailView")
    page.addView(dt)
    dt.BaseView = base
    D.link_source(dt, source_shapes(base))
    dt.Direction = base.Direction
    dt.XDirection = base.XDirection
    dt.Radius = radius / k
    label = label or take_label(page)
    dt.Reference = label
    from . import drawdetailcircle
    drawdetailcircle.fit(dt, (u, w))
    dt.ScaleType = "Custom"
    dt.Scale = scale if scale is not None else _detail_factor() * k      # extapps83: Detail view scaling
    try:
        dt.ShowMatting = outline
    except Exception as _fw_err:
        _fw_log("drawviews.py:1657", _fw_err)
    dt.LockPosition = pin
    a, b = _ratio(float(dt.Scale))
    dt.Label = "Detail View %s (%s : %s)" % (label, a, b)
    dt.X, dt.Y = at
    D.set_display_style(dt, getattr(base, "SWDisplayStyle", "") or "Hidden Lines Removed")
    doc.recompute()
    draw_detail_hatch(dt)                       # the detail gets the section's hatch (drawings-land281)
    return dt


def draw_detail_hatch(dt):
    """detail_hatch for a detail just made or changed, in the caller's undo step."""
    if not dt.BaseView.isDerivedFrom("TechDraw::DrawViewSection"):
        return []
    try:
        return detail_hatch(dt)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: detail hatch: %s\n" % error)
        return []


def _ratio(scale):
    from fractions import Fraction
    f = Fraction(scale).limit_denominator(1000)
    return f.numerator, f.denominator


DETAIL_STYLES = ("Per Standard", "Broken", "With Leader", "No Leader", "Connected")


def detail_style(page, dt, style):
    """SolidWorks' detail circle Style: Broken draws the circle open (break line), With Leader / Connected add a
    leader from the circle to its label / to the detail view."""
    from . import drawannot as DA
    if "SWDetailStyle" not in dt.PropertiesList:
        dt.addProperty("App::PropertyString", "SWDetailStyle", "FreeCAD", "detail circle style")
    dt.SWDetailStyle = style
    from . import drawdetailcircle
    drawdetailcircle.fit(dt)
    for o in list(page.Views):
        if getattr(o, "SWDetailLeaderOf", "") == dt.Name:
            page.Document.removeObject(o.Name)
    if style in ("With Leader", "Connected"):
        detail_leader(page, dt, style)


def detail_leader(page, dt, style, into=None):
    """The leader of dt's circle on its parent. into: the leader that is there, put right."""
    from . import drawannot as DA
    (cx, cy), r = detail_circle_on_sheet(dt)
    if style == "Connected":
        tx, ty = D.view_position(dt)
    else:
        tx, ty = cx + r * 1.6, cy + r * 1.6
    L = math.hypot(tx - cx, ty - cy)
    if L <= r:
        return
    sx, sy = cx + (tx - cx) * r / L, cy + (ty - cy) * r / L
    mx, my = (sx + tx) / 2, (sy + ty) / 2
    body = '<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="0.25"/>' % (
        sx - mx, -(sy - my), tx - mx, -(ty - my))
    s = DA.svg_symbol(page, "DetailLeader", body, L / 2, (mx, my), "Detail Leader %s" % dt.Reference, "DetailLeader", into)
    if into is None:
        s.addProperty("App::PropertyString", "SWDetailLeaderOf", "FreeCAD", "its detail view")
        s.SWDetailLeaderOf = dt.Name


# SolidWorks: right-click a detail circle > Edit Sketch edits the circle: its centre and size change and the detail view
# follows. On: Edit Sketch on a detail circle opens a short PM (click the new centre, then a point on the circle, or
# type the Radius), in one undo step. Off: Edit Sketch opens the view's PM, as before.
DETAIL_CIRCLE_EDIT = True


def set_detail_circle(dt, centre=None, radius=None):
    """The detail view dt's circle moved to sheet point centre and/or sized to sheet radius radius (on its parent);
    the detail view follows, its circle style (leader) and auto hatch with it. False for a profile detail (its
    profile is its own sketch) or a radius too small."""
    if getattr(dt, "SWDetailProfile", ""):
        return False
    base = dt.BaseView
    k = view_scale(base)
    if radius is not None:
        if radius < 0.1:
            return False
        dt.Radius = radius / k
    from . import drawbrokenlines, drawdetailcircle
    drawdetailcircle.fit(dt, None if centre is None else drawbrokenlines.geometry(base, centre))
    page = next((p for p in dt.InList if p.TypeId == "TechDraw::DrawPage"), None)
    style = getattr(dt, "SWDetailStyle", "") or "Per Standard"
    if page is not None and style in ("With Leader", "Connected"):
        detail_style(page, dt, style)          # the leader from the circle where it is now
    dt.Document.recompute()
    draw_detail_hatch(dt)
    return True


def detail_circle_on_sheet(dt):
    """((cx, cy), r) of dt's circle on the sheet."""
    from . import drawbrokenlines, drawdetailcircle
    there = drawbrokenlines.circle(dt)
    if there:
        return there
    base = dt.BaseView
    bx, by = D.view_position(base)
    k = view_scale(base)
    x, y = drawdetailcircle.at(dt)
    return (bx + x * k, by + y * k), float(dt.Radius) * k


class EditDetailCirclePanel(D._Panel):
    TITLE = "Detail Circle"
    PIXMAP = "TechDraw_DetailView"

    def build(self):
        self.say("Click the new center of the detail circle, then a point on the circle. Or type the Radius.")
        box, lay = D._group("Detail Circle", self.form)
        self.radius = QtWidgets.QDoubleSpinBox(box)
        self.radius.setObjectName("SWDetailCircleRadius")
        self.radius.setRange(0.1, 100000)
        self.radius.setSuffix("mm")
        self.radius.setPrefix("Radius: ")
        lay.addWidget(self.radius)
        self.lay.addWidget(box)
        self.dt = None
        self.centre = None

    def start(self, dt):
        self.dt = dt
        _c, r = detail_circle_on_sheet(dt)
        self.radius.setValue(r)
        self.radius.valueChanged.connect(self.typed)

    def typed(self, r):
        if self.dt is not None:
            set_detail_circle(self.dt, radius=r)

    # ---- the circle in blue, as the pointer moves
    def sheet_move(self, p):
        drawplacing.circle(self, p)

    sheet_clicked = sheet_move

    def sheet_drawn(self, p):
        """The mouse button came up away from where it went down: the circle drawn in one go, from its centre out."""
        if self.centre is not None:
            self.sheet_click(p)

    def sheet_click(self, p):
        if self.dt is None:
            return False
        if self.centre is None:
            self.centre = p
            set_detail_circle(self.dt, centre=p)
            self.say("Click a point on the circle (sets its size), or OK.")
            return True
        r = math.hypot(p[0] - self.centre[0], p[1] - self.centre[1])
        if r < 0.1:
            return True
        self.radius.blockSignals(True)
        self.radius.setValue(r)
        self.radius.blockSignals(False)
        set_detail_circle(self.dt, radius=r)
        QtCore.QTimer.singleShot(0, self.accept)
        return True


def edit_detail_circle(dt):
    """Right-click a detail circle > Edit Sketch (DETAIL_CIRCLE_EDIT); None for a profile detail."""
    if not DETAIL_CIRCLE_EDIT or dt is None or getattr(dt, "SWDetailProfile", ""):
        return None
    page = next((p for p in dt.InList if p.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = EditDetailCirclePanel(page)
    pn.start(dt)
    D._show(pn)
    return pn


def detail_profile(page, dt, points):
    """The detail's Profile on its parent: the closed profile (sheet points) drawn in place of TechDraw's circle."""
    from . import drawannot as DA
    if "SWDetailProfile" not in dt.PropertiesList:
        dt.addProperty("App::PropertyString", "SWDetailProfile", "FreeCAD", "detail profile corners (sheet)")
    dt.SWDetailProfile = ";".join("%g,%g" % (q[0], q[1]) for q in points)
    from . import drawdetailcircle
    drawdetailcircle.fit(dt)
    cx = sum(q[0] for q in points) / len(points)
    cy = sum(q[1] for q in points) / len(points)
    rel = ["%g,%g" % (q[0] - cx, -(q[1] - cy)) for q in points]
    body = ('<polygon points="%s" fill="none" stroke="#000" stroke-width="0.35" stroke-dasharray="6 1.2 1.2 1.2"/>'
            % " ".join(rel))
    reach = max(math.hypot(q[0] - cx, q[1] - cy) for q in points) + 1
    s = DA.svg_symbol(page, "DetailProfile", body, reach, (cx, cy), "Detail Profile %s" % dt.Reference,
                      "DetailProfile")
    s.addProperty("App::PropertyString", "SWDetailProfileOf", "FreeCAD", "its detail view")
    s.SWDetailProfileOf = dt.Name
    return s


def detail_jagged(page, dt, intensity):
    """SolidWorks' Jagged outline: a zig-zag ring round the detail view (intensity 1..5 = tooth depth), drawn as a
    symbol that follows the view; intensity 0 removes it."""
    from . import drawannot as DA
    for o in list(page.Views):
        if getattr(o, "SWDetailJaggedOf", "") == dt.Name:
            page.Document.removeObject(o.Name)
    if "SWDetailJagged" not in dt.PropertiesList:
        dt.addProperty("App::PropertyInteger", "SWDetailJagged", "FreeCAD", "jagged outline intensity (0 off)")
    dt.SWDetailJagged = int(intensity)
    if not intensity:
        return None
    r = float(dt.Radius) * view_scale(dt)
    n = max(16, int(2 * math.pi * r / 2.5))
    depth = 0.4 * intensity
    pts = []
    for i in range(2 * n):
        a = math.pi * i / n
        rr = r + (depth if i % 2 else 0.0)
        pts.append("%g,%g" % (rr * math.cos(a), rr * math.sin(a)))
    body = '<polygon points="%s" fill="none" stroke="#000" stroke-width="0.35"/>' % " ".join(pts)
    s = DA.svg_symbol(page, "DetailJagged", body, r + depth, D.view_position(dt),
                      "Jagged Outline %s" % dt.Reference, "DetailJagged")
    s.addProperty("App::PropertyString", "SWDetailJaggedOf", "FreeCAD", "its detail view")
    s.SWDetailJaggedOf = dt.Name
    return s


# --------------------------------------------------------------------------- Detail: Display graphic bodies
GRAPHIC_FACETS = 3000            # meshes over this are decimated first (speed)


def graphic_meshes(base):
    """The visible graphic (mesh) bodies of the documents base shows."""
    docs = []
    for o in source_shapes(base):
        d = getattr(getattr(o, "LinkedObject", o), "Document", None) or o.Document
        for dd in (o.Document, d):
            if dd not in docs:
                docs.append(dd)
    out = []
    for d in docs:
        for m in d.Objects:
            if m.isDerivedFrom("Mesh::Feature"):
                try:
                    if not m.ViewObject.Visibility:
                        continue
                except Exception as _fw_err:
                    _fw_log("drawviews.py:1790", _fw_err)
                out.append(m)
    return out


def _mesh_body(m):
    """A hidden Part copy of mesh m (its flat regions merged) that TechDraw can project; kept until the mesh is another one."""
    import Part
    d = m.Document
    mesh = m.Mesh.copy()
    mesh.Placement = App.Placement()            # the copy gets the mesh's placement itself
    b = mesh.BoundBox
    made_of = " ".join("%.6g" % q for q in (mesh.CountFacets, mesh.CountPoints, mesh.Area, b.XMin, b.YMin, b.ZMin, b.XMax,
                                            b.YMax, b.ZMax))
    o = next((o for o in d.Objects if getattr(o, "SWGraphicBodyOf", "") == m.Name), None)
    if o is not None and getattr(o, "SWGraphicMesh", "") == made_of:
        if o.Placement != m.Placement:
            o.Placement = m.Placement
        return o
    if mesh.CountFacets > GRAPHIC_FACETS:
        try:
            mesh.decimate(0.5, 1.0 - float(GRAPHIC_FACETS) / mesh.CountFacets)
        except Exception as _fw_err:
            _fw_log("drawviews.py:1807", _fw_err)
    sh = Part.Shape()
    sh.makeShapeFromMesh(mesh.Topology, 0.05)
    try:
        sh = Part.makeShell(sh.Faces).removeSplitter()
    except Exception as _fw_err:
        _fw_log("drawviews.py:1813", _fw_err)
    if o is None:
        o = d.addObject("Part::Feature", "GraphicBody")
    o.Shape = sh
    o.Placement = m.Placement
    o.Label = m.Label + " (graphic body)"
    for name, value, text in (("SWGraphicBodyOf", m.Name, "the mesh it is drawn from"),
                              ("SWGraphicMesh", made_of, "that mesh when it was drawn")):
        if name not in o.PropertiesList:
            o.addProperty("App::PropertyString", name, "FreeCAD", text)
        setattr(o, name, value)
    try:
        o.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:1823", _fw_err)
    return o


def graphic_bodies(page, dt, on=True):
    """Display graphic bodies (Detail View): the mesh bodies drawn in the detail too. TechDraw draws no meshes,
    so a Part copy of each is projected by a second detail laid exactly over dt (its base view hidden)."""
    doc = page.Document
    if "SWGraphicBodies" not in dt.PropertiesList:
        dt.addProperty("App::PropertyBool", "SWGraphicBodies", "FreeCAD", "Display graphic bodies")
    dt.SWGraphicBodies = bool(on)
    for o in list(page.Views):
        if getattr(o, "SWGraphicOverlayOf", "") == dt.Name and o.TypeId == "TechDraw::DrawViewDetail":
            doc.removeObject(o.Name)
    for o in list(page.Views):
        if getattr(o, "SWGraphicOverlayOf", "") == dt.Name:
            doc.removeObject(o.Name)
    base = dt.BaseView
    meshes = graphic_meshes(base) if (on and base is not None) else []
    if not meshes:
        doc.recompute()
        return None
    bodies = [_mesh_body(m) for m in meshes]
    twin = doc.addObject("TechDraw::DrawViewPart", "GraphicTwin")
    page.addView(twin)
    D.link_source(twin, bodies)
    twin.Direction = base.Direction
    twin.XDirection = base.XDirection
    twin.ScaleType = "Custom"
    twin.Scale = base.Scale
    twin.X, twin.Y = base.X, base.Y
    twin.LockPosition = True
    over = doc.addObject("TechDraw::DrawViewDetail", "GraphicDetail")
    page.addView(over)
    over.BaseView = twin
    D.link_source(over, bodies)
    over.Direction = base.Direction
    over.XDirection = base.XDirection
    for o in (twin, over):
        o.addProperty("App::PropertyString", "SWGraphicOverlayOf", "FreeCAD", "its detail view")
        o.SWGraphicOverlayOf = dt.Name
    sync_graphic(dt, over, twin)
    try:
        twin.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:1868", _fw_err)
    for v in (over,):
        for prop, val in (("KeepLabel", False), ("ShowMatting", False)):
            try:
                setattr(v.ViewObject if prop == "KeepLabel" else v, prop, val)
            except Exception as _fw_err:
                _fw_log("drawviews.py:1874", _fw_err)
    try:
        over.Caption = ""
    except Exception as _fw_err:
        _fw_log("drawviews.py:1878", _fw_err)
    over.Label = dt.Label + " graphic bodies"
    doc.recompute()
    return over


def sync_graphic(dt, over=None, twin=None):
    """Keep the graphic bodies overlay on its detail: same place, scale, circle and (shifted) centre."""
    page = next((o for o in dt.InList if o.TypeId == "TechDraw::DrawPage"), None)
    if page is None:
        return
    for o in page.Views:
        if getattr(o, "SWGraphicOverlayOf", "") == dt.Name:
            if o.TypeId == "TechDraw::DrawViewDetail":
                over = over or o
            else:
                twin = twin or o
    if over is None or twin is None or dt.BaseView is None:
        return
    from . import drawdetailcircle
    if twin.Rotation != dt.BaseView.Rotation:
        twin.Rotation = dt.BaseView.Rotation
    _d, x, y = drawdetailcircle.shown_axes(dt.BaseView)
    shift = model_centre(dt.BaseView) - model_centre(twin)
    ax, ay = drawdetailcircle.place(dt)
    dx, dy = drawdetailcircle.off(twin)
    over.AnchorPoint = V(ax + shift.dot(x) + dx, ay + shift.dot(y) + dy, 0)
    over.Radius = dt.Radius
    over.ScaleType = "Custom"
    over.Scale = dt.Scale
    over.X, over.Y = dt.X, dt.Y
    for prop in ("X", "Y", "Scale", "Radius"):
        try:
            over.setExpression(prop, "%s.%s" % (dt.Name, prop))        # follows the detail when it is moved
        except Exception as _fw_err:
            _fw_log("drawviews.py:1909", _fw_err)
    over.LockPosition = True
    try:
        over.ViewObject.LineWidth = dt.ViewObject.LineWidth
    except Exception as _fw_err:
        _fw_log("drawviews.py:1914", _fw_err)


# SolidWorks' Detail View PM, Detail View group: "Scale hatch pattern" (the detail of a section view draws its hatch
# at the detail's scale instead of the parent's). Shown only when the detail has a hatch to scale.
DETAIL_SCALE_HATCH = True


def detail_has_hatch(base, dt):
    """True when the detail's parent is a hatched section view: the detail is hatched then."""
    return dt is not None and base is not None and base.isDerivedFrom("TechDraw::DrawViewSection") and hatched(base)


class DetailViewPanel(D._Panel):
    TITLE = "Detail View"
    PIXMAP = "TechDraw_DetailView"
    GROUP_ORDER = ("Display State", "Display Style", "Scale", "Dimension Type", "Cosmetic Thread Display",
                   "Automatic View Update")      # as the Drawing View PM and SolidWorks'

    def build(self):
        self.say(DETAIL_MESSAGE)
        box, lay = D._group("Detail Circle", self.form)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Label:", box))
        cur = getattr(self.page, "FreeWorksNextViewLabel", "") if hasattr(self.page, "FreeWorksNextViewLabel") else ""
        self.label = QtWidgets.QLineEdit(cur or "A", box)
        self.label.setObjectName("SWDetailLabel")
        self.label.editingFinished.connect(self.relabel)
        row.addWidget(self.label)
        lay.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Style:", box))
        self.circle_style = QtWidgets.QComboBox(box)
        self.circle_style.setObjectName("SWDetailStyle")
        self.circle_style.addItems(DETAIL_STYLES)
        self.circle_style.currentTextChanged.connect(self.update_detail)
        row.addWidget(self.circle_style)
        lay.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.as_circle = QtWidgets.QRadioButton("Circle", box)
        self.as_circle.setObjectName("SWDetailCircle")
        self.as_profile = QtWidgets.QRadioButton("Profile", box)
        self.as_profile.setObjectName("SWDetailProfile")
        self.as_circle.setChecked(True)
        self.as_profile.toggled.connect(lambda on: self.say(
            "Click the corners of the profile in a view; click the first corner again to close it." if on else
            DETAIL_MESSAGE))
        row.addWidget(self.as_circle)
        row.addWidget(self.as_profile)
        lay.addLayout(row)
        D.label_font_row(self, lay, "SWDetail")
        self.profile = []
        self.lay.addWidget(box)
        box, lay = D._group("Detail View", self.form)
        self.no_outline = QtWidgets.QCheckBox("No outline", box)
        self.no_outline.setObjectName("SWDetailNoOutline")
        self.outline = QtWidgets.QCheckBox("Full outline", box)
        self.outline.setObjectName("SWDetailFullOutline")
        self.jagged = QtWidgets.QCheckBox("Jagged outline", box)
        self.jagged.setObjectName("SWDetailJagged")
        self.jag_shape = QtWidgets.QSpinBox(box)
        self.jag_shape.setObjectName("SWDetailJaggedShape")
        self.jag_shape.setRange(1, 5)
        self.jag_shape.setValue(3)
        self.jag_shape.setPrefix("Shape intensity: ")
        # SolidWorks: the three are exclusive, and all off by default (the outline per the standard)
        trio = (self.no_outline, self.outline, self.jagged)
        for w in trio:
            w.toggled.connect(lambda on, w=w: on and [o.setChecked(False) for o in trio if o is not w])
            w.toggled.connect(self.update_detail)
        DL.sets(self.jagged, True, self.jag_shape)       # a shape intensity typed turns Jagged outline on
        self.jag_shape.valueChanged.connect(self.update_detail)
        self.pin = QtWidgets.QCheckBox("Pin position", box)
        self.pin.setObjectName("SWDetailPin")
        self.pin.setChecked(False)                  # on, the mouse can't move the view, and a new one has to be put in its place
        self.pin.toggled.connect(self.update_detail)
        lay.addWidget(self.no_outline)
        lay.addWidget(self.outline)
        lay.addWidget(self.jagged)
        lay.addWidget(self.jag_shape)
        lay.addWidget(self.pin)
        self.scale_hatch = QtWidgets.QCheckBox("Scale hatch pattern", box)
        self.scale_hatch.setObjectName("SWDetailScaleHatch")
        self.scale_hatch.setVisible(False)       # shown once the detail has a hatch to scale (no dead control)
        self.scale_hatch.toggled.connect(self.update_detail)
        lay.addWidget(self.scale_hatch)
        self.lay.addWidget(box)
        D._import_group(self, "Options", "SWDetail")
        box, lay = D._group("Display Style", self.form)
        self.style = D.StyleButtons(box, "SWDetailDisplayStyle", "Hidden Lines Removed")
        lay.addWidget(self.style)
        self.graphic_bodies = QtWidgets.QCheckBox("Display graphic bodies", box)
        self.graphic_bodies.setObjectName("SWDetailGraphicBodies")
        # shown only when there are graphic (mesh) bodies to show: a greyed box is a dead control
        self.graphic_bodies.setVisible(any(o.isDerivedFrom("Mesh::Feature") for n in App.listDocuments()
                                           for o in App.getDocument(n).Objects))
        self.graphic_bodies.setToolTip("Show the model's graphic (mesh) bodies in the detail view")
        self.graphic_bodies.toggled.connect(self.update_detail)
        lay.addWidget(self.graphic_bodies)
        self.lay.addWidget(box)
        self.style.currentTextChanged.connect(self.update_detail)
        D.extra_groups(self, "True", "Draft quality", lay, "SWDetail")
        DL.sets(self.parent_style, False, *self.style.buttons.values())   # a style clicked turns Use parent style off
        self.parent_style.toggled.connect(lambda on: self.update_detail())
        box, lay = D._group("Scale", self.form)
        self.use_parent = QtWidgets.QRadioButton("Use parent scale", box)
        self.use_parent.setObjectName("SWDetailParentScale")
        self.use_sheet = QtWidgets.QRadioButton("Use sheet scale", box)
        self.use_sheet.setObjectName("SWDetailSheetScale")
        self.use_custom = QtWidgets.QRadioButton("Use custom scale", box)
        self.use_custom.setObjectName("SWDetailCustomScale")
        self.use_custom.setChecked(True)
        self.scale = QtWidgets.QDoubleSpinBox(box)
        self.scale.setObjectName("SWDetailScale")
        self.scale.setDecimals(3)
        self.scale.setRange(0.001, 1000)
        self.scale.setValue(_detail_factor())
        for w in (self.use_parent, self.use_sheet, self.use_custom, self.scale):
            lay.addWidget(w)
            if isinstance(w, QtWidgets.QRadioButton):
                w.toggled.connect(self.update_detail)
        self.scale.valueChanged.connect(self.update_detail)
        self.lay.addWidget(box)
        self._after.append(lambda: self.set_page(1))
        self.base = None
        self.centre = None
        self.radius = None
        self.detail = None
        self.scale_set = False

    def set_page(self, n):
        """SolidWorks' Detail View page 1 (sketch the circle: Display Style, Cosmetic Thread Display) and, once the
        circle is drawn, Detail View B (Detail Circle, Detail View, Options, Scale...). The Detail Circle group stays
        on page 1 here: its Profile choice is how a non-round profile is drawn (SolidWorks wants it sketched first)."""
        keep = ("SWDrawGroup_Message", "SWDrawGroup_DetailCircle", "SWDrawGroup_DisplayStyle",
                "SWDrawGroup_CosmeticThreadDisplay")
        for box in self.form.findChildren(QtWidgets.QGroupBox):
            if box.parent() is self.form and box.objectName() not in keep:
                box.setVisible(n != 1)
        if n != 1:
            label = self.label.text().strip() or "A"
            self.form.setWindowTitle("Detail View %s" % label)

    def chosen_scale(self):
        if self.use_parent.isChecked() and self.base is not None:
            return view_scale(self.base)
        if self.use_sheet.isChecked():
            return float(self.page.Scale)
        return float(self.scale.value())

    def profile_click(self, p):
        """Profile: the corners of a closed sketched profile; the detail is made of the circle round it (a TechDraw
        detail is round), and the profile is drawn on the parent view in place of the circle."""
        if not self.profile:
            v = view_at(self.page, p)
            if v is None:
                self.say("Click inside a drawing view for the profile's first corner.")
                return True
            self.base = v
            if not self.scale_set:
                self.scale.blockSignals(True)
                self.scale.setValue(_detail_factor() * view_scale(v))
                self.scale.blockSignals(False)
        if len(self.profile) >= 3 and math.hypot(p[0] - self.profile[0][0], p[1] - self.profile[0][1]) < 2.0:
            pts = self.profile
            cx = sum(q[0] for q in pts) / len(pts)
            cy = sum(q[1] for q in pts) / len(pts)
            self.centre = (cx, cy)
            self.radius = max(0.5, max(math.hypot(q[0] - cx, q[1] - cy) for q in pts))
            self.set_page(2)
            self.say("Click in the graphics area to place the new view.")
            return True
        self.profile.append(p)
        self.say("Corner %d. Click the next corner, or the first one to close the profile." % len(self.profile))
        return True

    # ---- the detail circle and the new view in blue, as the pointer moves
    def sheet_move(self, p):
        drawplacing.detail(self, p)

    sheet_clicked = sheet_move

    def sheet_drawn(self, p):
        """The mouse button came up away from where it went down: the circle drawn in one go, from its centre out."""
        if self.centre is not None and self.radius is None:
            self.sheet_click(p)

    def sheet_click(self, p):
        if self.detail is not None:
            return False
        if self.as_profile.isChecked() and self.radius is None:
            return self.profile_click(p)
        if self.centre is None:
            v = view_at(self.page, p)
            if v is None:
                self.say("Click inside a drawing view to set the detail circle's center.")
                return True
            self.base = v
            self.centre = p
            if not self.scale_set:
                self.scale.blockSignals(True)
                self.scale.setValue(_detail_factor() * view_scale(v))
                self.scale.blockSignals(False)
            self.say("Click to set the circle's size.")
            return True
        if self.radius is None:
            self.radius = max(0.5, math.hypot(p[0] - self.centre[0], p[1] - self.centre[1]))
            self.set_page(2)
            self.say("Click in the graphics area to place the new view.")
            return True
        label = self.label.text().strip()
        cur = getattr(self.page, "FreeWorksNextViewLabel", "") if hasattr(self.page, "FreeWorksNextViewLabel") else ""
        label = take_label(self.page) if not label or label == (cur or "A") else label
        self.detail = make_detail(self.page, self.base, self.centre, self.radius, p, label, self.chosen_scale(),
                                  self.outline.isChecked(), self.pin.isChecked())
        self.label.setText(label)
        self.made.append(self.detail)
        self.annotation_views.clear()
        it = QtWidgets.QListWidgetItem(D.annotation_view_name(self.base), self.annotation_views)
        it.setCheckState(QtCore.Qt.Checked)
        if self.as_profile.isChecked() and len(self.profile) >= 3:
            detail_profile(self.page, self.detail, self.profile)
        if self.circle_style.currentText() != "Per Standard":
            self.doc.recompute()
            detail_style(self.page, self.detail, self.circle_style.currentText())
        self.update_detail()
        self.say("Detail View %s placed. Change its options, then OK." % label)
        return True

    def relabel(self):
        if self.detail is None:
            return
        t = self.label.text().strip()
        if t:
            self.detail.Reference = t
            a, b = _ratio(float(self.detail.Scale))
            self.detail.Label = "Detail View %s (%s : %s)" % (t, a, b)
            self.doc.recompute()

    def update_detail(self, *_):
        dt = self.detail
        if dt is None:
            return
        dt.Scale = self.chosen_scale()
        has_hatch = DETAIL_SCALE_HATCH and detail_has_hatch(self.base, dt)
        self.scale_hatch.setVisible(has_hatch)
        scale_hatch = has_hatch and self.scale_hatch.isChecked()   # off: the hatch keeps the parent's pattern size
        if "SWScaleHatch" not in dt.PropertiesList:
            dt.addProperty("App::PropertyBool", "SWScaleHatch", "FreeCAD", "Detail View option")
        dt.SWScaleHatch = scale_hatch
        draw_detail_hatch(dt)
        try:
            dt.ShowMatting = self.outline.isChecked()
        except Exception as _fw_err:
            _fw_log("drawviews.py:2131", _fw_err)
        dt.LockPosition = self.pin.isChecked()
        if self.parent_style.isChecked() and self.base is not None:
            D.set_display_style(dt, getattr(self.base, "SWDisplayStyle", "") or "Hidden Lines Removed")
        else:
            D.set_display_style(dt, self.style.currentText())
        D.apply_extra(self, dt)
        detail_style(self.page, dt, self.circle_style.currentText())
        self.doc.recompute()
        detail_jagged(self.page, dt, self.jag_shape.value() if self.jagged.isChecked() else 0)
        self.relabel()
        on = self.graphic_bodies.isChecked() and self.graphic_bodies.isEnabled()
        if on or getattr(dt, "SWGraphicBodies", False):
            graphic_bodies(self.page, dt, on)
        self.doc.recompute()

    def finish(self):
        if self.detail is not None:
            D.apply_label_font(self, self.detail)
            D.run_import(self, self.detail)


# --------------------------------------------------------------------------- Break (Broken View)
BREAK_STYLES = ("Straight Cut", "Curve Cut", "Zig Zag Cut", "Small Zig Zag Cut", "Jagged Cut")
_BREAK_TYPE = {"Straight Cut": "Simple", "Curve Cut": "Simple", "Zig Zag Cut": "ZigZag",
               "Small Zig Zag Cut": "ZigZag", "Jagged Cut": "ZigZag"}


_DRAWN = ("Curve Cut", "Small Zig Zag Cut", "Jagged Cut")      # TechDraw has no such lines: FreeWorks draws them


def set_break_style(bv, style):
    """SolidWorks' break line style on a broken view. Straight and Zig Zag are TechDraw's own; Curve, Small Zig
    Zag and Jagged are drawn as cosmetic lines at the two sides of each gap, in the caller's undo step."""
    try:
        bv.ViewObject.BreakLineType = "None" if style in _DRAWN else _BREAK_TYPE.get(style, "ZigZag")
    except Exception as _fw_err:
        _fw_log("drawviews.py:2171", _fw_err)
    if "Touched" in bv.State:
        bv.Document.recompute()         # the breaks and the gap as they are now
    if _clear_break_lines(bv) or style in _DRAWN:
        draw_break_lines(bv, style)
        bv.touch()                      # the view's lines are made again with the new break lines only
        bv.Document.recompute()
    return list(getattr(bv, "SWBreakLines", []) or [])


# SolidWorks' Un-Break View / Break View (broken view right-click): the whole view shown again with its breaks
# kept, and broken again later. Off: no menu row; a broken view stays broken.
UNBREAK_VIEW = True


def is_broken_view(v):
    return getattr(v, "TypeId", "") == "TechDraw::DrawBrokenView"


def is_unbroken(v):
    return bool(list(getattr(v, "SWUnbrokenBreaks", []) or []))


def unbreak_view(bv):
    """Un-Break View: the broken view shows the whole model; its break sketches are kept (SWUnbrokenBreaks)."""
    if not is_broken_view(bv) or is_unbroken(bv) or not list(bv.Breaks or []):
        return False
    from . import drawbrokenlines
    drawbrokenlines.adopt(bv)
    if "SWUnbrokenBreaks" not in bv.PropertiesList:
        bv.addProperty("App::PropertyLinkListHidden", "SWUnbrokenBreaks", "FreeCAD", "Un-Break View: the breaks kept")
    bv.SWUnbrokenBreaks = list(bv.Breaks)
    _clear_break_lines(bv)
    bv.Breaks = []
    bv.touch()
    _rehatch_broken(bv)
    return True


def rebreak_view(bv):
    """Break View: the breaks Un-Break View kept go back on, with their break line style."""
    if not is_broken_view(bv) or not is_unbroken(bv):
        return False
    from . import drawbrokenlines
    drawbrokenlines.adopt(bv)
    bv.Breaks = list(bv.SWUnbrokenBreaks)
    bv.SWUnbrokenBreaks = []
    bv.touch()
    set_break_style(bv, getattr(bv, "SWBreakStyle", "") or "Zig Zag Cut")
    _rehatch_broken(bv)
    return True


def _rehatch_broken(bv):
    if getattr(bv, "SWBrokenSection", ""):
        page = next((o for o in bv.InList if getattr(o, "TypeId", "") == "TechDraw::DrawPage"), None)
        if page is not None:
            bv.Document.recompute()
            hatch_broken_section_drawn(page, bv)


def toggle_break(bv):
    """The right-click row: Un-Break View on a broken view, Break View on one shown whole. One undo step."""
    doc = bv.Document
    unbroken = is_unbroken(bv)
    doc.openTransaction("Break View" if unbroken else "Un-Break View")
    try:
        from . import breakkeep
        with breakkeep.kept(bv):
            done = rebreak_view(bv) if unbroken else unbreak_view(bv)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    doc.recompute()
    return done


def _clear_break_lines(bv):
    tags = list(getattr(bv, "SWBreakLines", []) or [])
    if tags:
        cosmeticsafe.drop_edges(bv, tags)
        bv.SWBreakLines = []
    return bool(tags)


def break_gaps(bv):
    """[(g0, g1, lo, hi, vertical)], one for each break of the view: the two sides of the gap and the extent of the
    part along the break lines, in the view's 2D coordinates (model sizes, before Rotate View)."""
    _d, x, y = D.view_frame(bv)
    o = placed_centre(bv)
    out = []
    for cut in bv.Breaks:
        lines = [g for g in getattr(cut, "Geometry", []) if hasattr(g, "StartPoint")][:2]
        if len(lines) < 2:
            continue
        ends = [[cut.Placement.multVec(p) for p in (g.StartPoint, g.EndPoint)] for g in lines]
        along = ends[0][1] - ends[0][0]
        vertical = abs(along.dot(y)) > abs(along.dot(x))
        sides = [bv.mapPoint3dToView((p + q) * 0.5) for p, q in ends]
        axis = y if vertical else x
        reach = [bv.mapPoint3dToView(o + axis * t) for t in _across(bv, axis)]
        at = sorted(p.x if vertical else p.y for p in sides)
        out.append(tuple(at) + tuple(sorted(p.y if vertical else p.x for p in reach)) + (vertical,))
    return out


def _break_path(style, at, lo, hi, k, intensity=3):
    """The points of one break line at 'at' from lo to hi (view units; k the view scale), as (along, across)."""
    out = []
    span = hi - lo
    if style == "Curve Cut":
        amp = 2.5 / k
        n = 24
        for i in range(n + 1):
            t = i / float(n)
            out.append((at + amp * math.sin(2 * math.pi * t), lo + span * t))
    elif style == "Small Zig Zag Cut":
        pitch = 2.0 / k
        n = max(4, int(span / pitch))
        for i in range(n + 1):
            out.append((at + (0.8 / k if i % 2 else -0.8 / k), lo + span * i / float(n)))
    else:                                       # Jagged Cut: an uneven torn edge (the same every time)
        n = max(6, int(span / (2.5 / k)))
        for i in range(n + 1):
            r = ((i * 7919) % 13) / 13.0 - 0.5
            out.append((at + r * intensity / k, lo + span * i / float(n)))   # Jagged cut shape intensity 1..5
    return out


def draw_break_lines(bv, style):
    """The break lines of a style TechDraw does not have, on a view without them. Their tags."""
    if style not in _DRAWN or not list(bv.Breaks or []):
        return []
    if not bv.getVisibleEdges():
        from . import drawready
        drawready.settle()              # a view made just now: FreeCAD takes no line before it has drawn the view
        if not bv.getVisibleEdges():
            return []
    k = view_scale(bv) or 1.0
    pad = 2.0 / k
    tags = []
    for g0, g1, lo, hi, vertical in break_gaps(bv):
        for at in (g0, g1):
            pts = _break_path(style, at, lo - pad, hi + pad, k, int(getattr(bv, "SWBreakJagged", 3) or 3))
            pts = [V(p, q, 0) if vertical else V(q, p, 0) for p, q in pts]
            tags += [bv.makeCosmeticLine(p, q) for p, q in zip(pts, pts[1:])]
    if "SWBreakLines" not in bv.PropertiesList:
        bv.addProperty("App::PropertyStringList", "SWBreakLines", "FreeCAD", "the drawn break lines")
    bv.SWBreakLines = tags
    if drawcut.DRAWN_FOR not in bv.PropertiesList:
        bv.addProperty("App::PropertyString", drawcut.DRAWN_FOR, "FreeCAD", "what the break lines were drawn for", 4 | 8 | 16)
    setattr(bv, drawcut.DRAWN_FOR, break_lines_sig(bv))
    return tags


def break_lines_sig(bv):
    """What the drawn break lines of bv are drawn for: the gaps, the part's extent along them and the scale."""
    return drawcut.signature([], break_gaps(bv), view_scale(bv), getattr(bv, "SWBreakStyle", ""),
                             int(getattr(bv, "SWBreakJagged", 3) or 3))


def _across(base, axis):
    """(min, max) of base's model along the view direction axis, measured from the model centre (view geometry)."""
    c = placed_centre(base)
    vals = []
    for o in source_shapes(base):
        try:
            bb = placed_shape(o).BoundBox
            pts = [V(bb.XMax if i & 1 else bb.XMin, bb.YMax if i & 2 else bb.YMin, bb.ZMax if i & 4 else bb.ZMin)
                   for i in range(8)]
            vals += [(p - c).dot(axis) for p in pts]
        except Exception as _fw_err:
            _fw_log("drawviews.py:break across", _fw_err)
    if not vals:
        return -10.0, 10.0
    return min(vals), max(vals)


# SolidWorks: Break View on a view already broken adds the new break to that view (several breaks, either
# direction). Off: a second break makes a new broken view of the whole model, as before.
BREAK_ADDS = True


def _axis_index(v):
    c = (abs(v.x), abs(v.y), abs(v.z))
    return c.index(max(c))


def unbroken_point(bv, u, w):
    """The model point under the broken view bv's 2D point (u, w) (unscaled, from the view's centre): TechDraw's
    mapPoint2dFromView gives the expanded coordinates along the view's X and Y basis axes; the rest is the
    compressed view's own point."""
    c = bv.getCompressedCenter()
    d, x, y = D.view_frame(bv)
    p = c + x * u + y * w
    m = bv.mapPoint2dFromView(V(u, w, 0))
    comps = [p.x, p.y, p.z]
    comps[_axis_index(x)] = m.x
    comps[_axis_index(y)] = m.y
    return V(*comps)


def add_break(page, bv, vertical, a, b):
    """Break View on a broken view: two more break lines (at sheet points a and b) in the same view."""
    import Part
    from . import drawbrokenlines
    drawbrokenlines.adopt(bv)
    doc = page.Document
    d, x, y = D.view_frame(bv)
    vertical, a, b = _break_as_drawn(bv, vertical, a, b)
    ga, gb = to_geometry(bv, a), to_geometry(bv, b)
    o = placed_centre(bv)
    pa, pb = unbroken_point(bv, *ga), unbroken_point(bv, *gb)
    ua, wa = (pa - o).dot(x), (pa - o).dot(y)
    ub, wb = (pb - o).dot(x), (pb - o).dot(y)
    if abs((ub - ua) if vertical else (wb - wa)) < 1e-6:
        raise ValueError("the two break lines are in one place")
    m = App.Matrix(x.x, y.x, d.x, 0, x.y, y.y, d.y, 0, x.z, y.z, d.z, 0, 0, 0, 0, 1)
    cut = doc.addObject("Sketcher::SketchObject", "Break")
    cut.Placement = App.Placement(o, App.Rotation(m))
    lo, hi = _across(bv, y if vertical else x)
    k0 = view_scale(bv) or 1.0
    lo, hi = lo - 3.0 / k0, hi + 3.0 / k0
    for u, w in ((ua, wa), (ub, wb)):
        if vertical:
            cut.addGeometry(Part.LineSegment(V(u, lo, 0), V(u, hi, 0)))
        else:
            cut.addGeometry(Part.LineSegment(V(lo, w, 0), V(hi, w, 0)))
    cut.Label = "Break%d" % (1 + len([q for q in doc.Objects if q.Label.startswith("Break")]))
    try:
        cut.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:add break", _fw_err)
    cut.recompute()
    bv.Breaks = list(bv.Breaks) + [cut]
    if "SWBreakAt" in bv.PropertiesList:
        bv.SWBreakAt = sorted(list(bv.SWBreakAt) + ([ua, ub] if vertical else [wa, wb]))
    bv.touch()
    set_break_style(bv, getattr(bv, "SWBreakStyle", "") or "Zig Zag Cut")
    doc.recompute()
    if getattr(bv, "SWBrokenSection", ""):
        hatch_broken_section_drawn(page, bv)
    return bv


def _break_as_drawn(v, vertical, a, b):
    """The break lines (vertical, a, b) on a view that is turned on the sheet, as they are on the view before its turn."""
    turn = float(getattr(v, "Rotation", 0.0) or 0.0)
    if not turn:
        return vertical, a, b
    x0, y0 = D.view_position(v)
    back = App.Rotation(V(0, 0, 1), -turn)
    a, b = (back.multVec(V(p[0] - x0, p[1] - y0, 0)) for p in (a, b))
    if round(turn / 90.0) % 2:
        vertical = not vertical
    return vertical, (x0 + a.x, y0 + a.y), (x0 + b.x, y0 + b.y)


def make_break(page, base, vertical, a, b, gap=10.0, style="Zig Zag Cut"):
    """Break base between sheet points a and b (vertical break lines at a.x and b.x, else horizontal ones at a.y
    and b.y): the view becomes a broken view, gap mm between the pieces on the sheet."""
    if BREAK_ADDS and is_broken_view(base) and not is_unbroken(base):
        from . import breakkeep
        with breakkeep.kept(base):
            add_break(page, base, vertical, a, b)
        return base
    doc = page.Document
    from . import newdoc
    newdoc._serial_projections()
    x0, y0 = D.view_position(base)
    vertical, a, b = _break_as_drawn(base, vertical, a, b)
    ua, wa = to_geometry(base, a)
    ub, wb = to_geometry(base, b)
    if abs((ub - ua) if vertical else (wb - wa)) < 1e-6:
        raise ValueError("the two break lines are in one place")
    # TechDraw's break: a sketch in the view's plane with two parallel lines across the part
    import Part
    d, x, y = D.view_frame(base)
    m = App.Matrix(x.x, y.x, d.x, 0, x.y, y.y, d.y, 0, x.z, y.z, d.z, 0, 0, 0, 0, 1)
    cut = doc.addObject("Sketcher::SketchObject", "Break")
    cut.Placement = App.Placement(placed_centre(base), App.Rotation(m))
    # the break lines run across the part and a little past it (SolidWorks), not the part's whole diagonal both
    # ways: TechDraw draws them as long as these sketch lines
    lo, hi = _across(base, y if vertical else x)
    k0 = view_scale(base) or 1.0
    lo, hi = lo - 3.0 / k0, hi + 3.0 / k0
    for u, w in ((ua, wa), (ub, wb)):
        if vertical:
            cut.addGeometry(Part.LineSegment(V(u, lo, 0), V(u, hi, 0)))
        else:
            cut.addGeometry(Part.LineSegment(V(lo, w, 0), V(hi, w, 0)))
    cut.Label = "Break%d" % (1 + len([o for o in doc.Objects if o.Label.startswith("Break")]))
    try:
        cut.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:2331", _fw_err)
    cut.recompute()
    from . import breakkeep
    noted = breakkeep.note(base)
    label = base.Label
    users = [o for o in base.InList if o is not page and o.TypeId not in ("TechDraw::DrawProjGroup",) + breakkeep.CARRIED]
    replace = base.TypeId == "TechDraw::DrawViewPart" and not users
    bv = doc.addObject("TechDraw::DrawBrokenView", "BrokenView")
    if replace:
        # the view keeps its name, as SolidWorks breaks the view itself (named before the breaks go on: a
        # rename of a broken view throws in TechDraw)
        base.Label = label + " (unbroken)"
        bv.Label = label
    else:
        bv.Label = label + " (broken)"
    section = base.isDerivedFrom("TechDraw::DrawViewSection")
    if section:
        # SolidWorks breaks a section view as cut, hatched: the broken view shows the section's cut model
        base.Label = label + " (unbroken)"
        bv.Label = label
    page.addView(bv)
    cutobj = None
    if section:
        n = D._unit(base.SectionNormal)
        u = D._unit(base.XDirection)
        cutobj = drawing_shape(doc, source_shapes(base), "Cut", base.SectionOrigin, n, u, n.cross(u),
                               label="%s cut" % label)
        bv.XSource = []
        bv.Source = [cutobj]
    else:
        D.link_source(bv, source_shapes(base))
    bv.Breaks = [cut]
    bv.Direction = base.Direction
    bv.XDirection = base.XDirection
    k = view_scale(base)
    bv.ScaleType = "Custom"
    bv.Scale = k
    bv.Gap = gap / k
    bv.X, bv.Y = x0, y0
    if not section:
        bv.Rotation = base.Rotation
    D.set_display_style(bv, getattr(base, "SWDisplayStyle", "") or "Hidden Lines Removed")
    breakkeep.looks_as(base, bv)
    try:
        bv.addProperty("App::PropertyString", "SWBreakStyle", "FreeCAD", "Break line style")
        bv.SWBreakStyle = style
        bv.addProperty("App::PropertyBool", "SWBreakVertical", "FreeCAD", "break lines are vertical")
        bv.SWBreakVertical = bool(vertical)
    except Exception as _fw_err:
        _fw_log("drawviews.py:2375", _fw_err)
    set_break_style(bv, style)
    if section:
        try:
            bv.addProperty("App::PropertyString", "SWBrokenSection", "FreeCAD", "the section view this breaks")
            bv.SWBrokenSection = base.Name
            bv.addProperty("App::PropertyFloatList", "SWBreakAt", "FreeCAD", "break lines (view geometry)")
            bv.SWBreakAt = sorted([ua, ub] if vertical else [wa, wb])
        except Exception as _fw_err:
            _fw_log("drawviews.py:2384", _fw_err)
    doc.recompute()
    left = breakkeep.put(noted, bv)
    if replace and not left:
        page.removeView(base)
        doc.removeObject(base.Name)
    else:
        base.ViewObject.Visibility = False     # a view others hang on (sections, details, a group) stays, hidden
    from . import drawbrokenlines
    drawbrokenlines.begin(page, base, bv, not replace or bool(left))
    breakkeep.link_symbols(noted, bv)
    if left:
        App.Console.PrintWarning("FreeCAD: %d dimension%s of %s can't be shown with this break. Undo brings %s back.\n" % (
            left, "s" if left > 1 else "", label, "them" if left > 1 else "it"))
    doc.recompute()
    if section:
        hatch_broken_section_drawn(page, bv)
    return bv


def ribs_of(objs):
    """The Rib features (FreeWorks' SolidWorks Rib) of the bodies a view shows."""
    out = []
    for o in objs or []:
        group = list(getattr(o, "Group", []) or []) if o.TypeId == "PartDesign::Body" else [o]
        for f in group:
            if type(getattr(f, "Proxy", None)).__name__ == "RibFeature" and f not in out:
                out.append(f)
    return out


def _rib_material(rib):
    sh = rib.Shape.copy()
    base = getattr(rib, "BaseFeature", None)
    if base is not None and not base.Shape.isNull():
        sh = sh.cut(base.Shape)
    from . import drawannot
    sh.Placement = drawannot._above(rib).multiply(sh.Placement)     # a feature's shape has the place of neither body nor group
    return sh


def set_excluded_ribs(s, names):
    """Section View > Excluded ribs, as SolidWorks: a rib the cutting plane runs along is drawn unhatched (its cut
    shown white with its outline over the section's hatch). Returns the masks made."""
    import Part
    from . import drawannot as DA
    doc = s.Document
    if "SWExcludedRibs" not in s.PropertiesList:
        s.addProperty("App::PropertyStringList", "SWExcludedRibs", "FreeCAD", "Section View: ribs not cut")
    s.SWExcludedRibs = list(names)
    for o in [o for o in doc.Objects if getattr(o, "SWRibMaskOf", "") == s.Name]:
        doc.removeObject(o.Name)
    page = next((p for p in s.InList if p.isDerivedFrom("TechDraw::DrawPage")), None)
    if page is None or not names:
        doc.recompute()
        return []
    n = D._unit(s.SectionNormal)
    dist = n.dot(s.SectionOrigin)
    srcs = source_shapes(s)
    shapes = [placed_shape(o) for o in srcs if hasattr(o, "Shape") and not o.Shape.isNull()]
    if not shapes:
        return []
    whole = shapes[0] if len(shapes) == 1 else Part.makeCompound(shapes)
    # TechDraw centres a section on the box of the piece it keeps (the side away from the normal)
    L = max(10.0, whole.BoundBox.DiagonalLength) * 2.0
    u = D._unit(s.XDirection)
    w = n.cross(u)
    m = App.Matrix(u.x, w.x, n.x, 0, u.y, w.y, n.y, 0, u.z, w.z, n.z, 0, 0, 0, 0, 1)
    box = Part.makeBox(2 * L, 2 * L, 2 * L)
    box.Placement = App.Placement(s.SectionOrigin + App.Rotation(m).multVec(V(-L, -L, -2 * L)), App.Rotation(m))
    try:
        centre = whole.common(box).BoundBox.Center
    except Exception:
        centre = whole.BoundBox.Center
    d, x, y = D.view_frame(s)
    made = []
    for rib in ribs_of(xsource(s) + list(getattr(s, "Source", []) or [])):
        if rib.Name not in names and rib.Label not in names:
            continue
        try:
            wires = _rib_material(rib).slice(n, dist)
        except Exception:
            wires = []
        for wire in wires:
            try:
                pts = wire.discretize(Deflection=0.02)
                flat = [V((q - centre).dot(x), (q - centre).dot(y), 0) for q in pts]
                face = Part.Face(Part.makePolygon(flat + [flat[0]]))
            except Exception:
                continue
            body, R, at = DA.hatch_svg(face, s, pattern="Solid", color="#ffffff")
            k = view_scale(s)
            fb = face.BoundBox
            cx, cy = (fb.XMin + fb.XMax) / 2, (fb.YMin + fb.YMax) / 2
            outline = "M" + " L".join("%g %g" % ((q.x - cx) * k, -(q.y - cy) * k) for q in flat) + " Z"
            body += '<path d="%s" fill="none" stroke="#000" stroke-width="0.35"/>' % outline
            mk = DA.svg_symbol(page, "RibMask", body, R, at, "%s rib %s" % (s.Label, rib.Label), "SectionRib")
            mk.addProperty("App::PropertyString", "SWRibMaskOf", "FreeCAD", "the section view")
            mk.SWRibMaskOf = s.Name
            mk.addProperty("App::PropertyFloat", "SWRibArea", "FreeCAD", "the rib's cut area")
            mk.SWRibArea = face.Area
            made.append(mk)
    doc.recompute()
    return made


def broken_point(bv, g):
    """Where geometry point g of the unbroken model lands in broken view bv (None if a break takes it out)."""
    at = list(getattr(bv, "SWBreakAt", []) or [])
    if len(at) != 2:
        return g
    lo, hi = at
    shrink = (hi - lo) - float(bv.Gap)
    i = 0 if getattr(bv, "SWBreakVertical", True) else 1
    q = list(g)
    if q[i] <= lo:
        q[i] += shrink / 2.0
    elif q[i] >= hi:
        q[i] -= shrink / 2.0
    else:
        return None
    return tuple(q)


def hatch_broken_section(page, bv):
    """The section hatch on the cut faces of broken section view bv (TechDraw hatches only section views):
    one area hatch per piece of each cut face. Returns the hatch symbols made."""
    sec = page.Document.getObject(getattr(bv, "SWBrokenSection", "") or "")
    if sec is None or not list(bv.Source or []):
        return []
    again = drawcut.Redraw(page, broken_section_hatches(bv), broken_section_sig(bv))
    _broken_section_symbols(bv, sec, again)
    made = again.done()
    if made:
        page.Document.recompute()
    return made


def broken_section_hatches(bv):
    return [o for o in bv.Document.Objects if getattr(o, "SWHatchView", "") == bv.Name and
            getattr(o, "SWSectionHatch", False)]


def broken_section_sig(bv):
    """What the hatch on broken section view bv is drawn for: the cut model, the breaks and the gap."""
    sec = bv.Document.getObject(getattr(bv, "SWBrokenSection", "") or "")
    return drawcut.signature(
        source_shapes(bv) + list(bv.Breaks), bv.Direction, bv.XDirection, view_scale(bv), bv.Gap,
        list(getattr(bv, "SWBreakAt", []) or []), *((sec.SectionOrigin, sec.SectionNormal) if sec is not None else ()))


def _broken_section_symbols(bv, sec, again):
    from . import drawannot as DA
    src = list(bv.Source or [])
    n = D._unit(sec.SectionNormal)
    faces = [f for f in src[0].Shape.Faces if f.Surface.__class__.__name__ == "Plane" and
             abs(abs(f.normalAt(0, 0).dot(n)) - 1) < 1e-6 and abs((f.CenterOfMass - sec.SectionOrigin).dot(n)) < 1e-6]
    centre = bv.projectPoint(model_centre(bv))
    seen = []
    pattern = "ANSI31 (Iron BrickStone)"
    for f in faces:
        # sample points inside the face, a few on each side of the break
        pts = []
        u0, u1 = f.ParameterRange[0], f.ParameterRange[1]
        v0, v1 = f.ParameterRange[2], f.ParameterRange[3]
        for a in range(1, 12):
            for b in range(1, 6):
                q = f.valueAt(u0 + (u1 - u0) * a / 12.0, v0 + (v1 - v0) * b / 6.0)
                if f.isInside(q, 1e-6, True):
                    pts.append(q)
        for q in pts:
            p2 = bv.projectPoint(q)
            g = broken_point(bv, (p2.x - centre.x, p2.y - centre.y))
            if g is None:
                continue
            if any(r.isInside(V(g[0], g[1], 0), 1e-6, True) for r in seen):
                continue
            region = DA.region_at(bv, g)
            if region is None:
                continue
            seen.append(region)
            body, R, where = DA.hatch_svg(region, bv, pattern=pattern)
            again.put("AreaHatch", body, R, where, "%s hatch" % bv.Label, "AreaHatch", dict(
                _area_hatch_props(bv, region, pattern),
                SWSectionHatch=("App::PropertyBool", True, "broken section hatch")), bv)


def hatch_broken_section_drawn(page, bv):
    """hatch_broken_section once TechDraw has the broken view's lines (it works them out in the background), in the
    caller's undo step."""
    from . import drawready
    drawready.settle()
    try:
        return hatch_broken_section(page, bv)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: broken section hatch: %s\n" % error)
        return []


def _break_gap_default(doc):
    """docprops051: Document Properties > Detailing > View break lines > Gap (SOLIDWORKS 2024 read), 10 mm."""
    try:
        from . import drawdocprops
        if drawdocprops._read051() and doc is not None:
            return float(drawdocprops.prop(doc, "vb_gap") or 10.0)
    except Exception as _fw_err:
        _fw_log("drawviews.py:break-gap", _fw_err)
    return 10.0


class BreakPanel(D._Panel):
    TITLE = "Broken View"
    PIXMAP = "TechDraw_BrokenView"

    def build(self):
        self.say("Click in a view to place the first break line, then click to place the second.")
        box, lay = D._group("Broken View Settings", self.form)
        row = QtWidgets.QVBoxLayout()           # one above the other: side by side made the pane 397 px wide
        self.dir = QtWidgets.QButtonGroup(box)
        for n, (name, text) in enumerate((("Vertical", "Add vertical break line"),
                                          ("Horizontal", "Add horizontal break line"))):
            b = QtWidgets.QToolButton(box)
            b.setText(text)
            b.setCheckable(True)
            b.setObjectName("SWBreak" + name)
            self.dir.addButton(b, n)
            row.addWidget(b)
            if n == 0:
                b.setChecked(True)
        lay.addLayout(row)
        g = QtWidgets.QHBoxLayout()
        g.addWidget(QtWidgets.QLabel("Gap size:", box))
        self.gap = QtWidgets.QDoubleSpinBox(box)
        self.gap.setObjectName("SWBreakGap")
        self.gap.setRange(0.1, 1000)
        self.gap.setValue(_break_gap_default(getattr(self, "doc", None) or App.ActiveDocument))
        self.gap.setSuffix("mm")
        self.gap.valueChanged.connect(self.update_break)
        g.addWidget(self.gap)
        lay.addLayout(g)
        lay.addWidget(QtWidgets.QLabel("Break line style:", box))
        self.style = QtWidgets.QComboBox(box)
        self.style.setObjectName("SWBreakStyle")
        self.style.addItems(BREAK_STYLES)
        self.style.setCurrentText("Zig Zag Cut")
        self.style.currentTextChanged.connect(self.update_break)
        lay.addWidget(self.style)
        # SolidWorks: Jagged cut shape intensity (1..5)
        self.jagged = QtWidgets.QSpinBox(box)
        self.jagged.setObjectName("SWBreakJagged")
        self.jagged.setRange(1, 5)
        self.jagged.setValue(3)
        self.jagged.setPrefix("Shape intensity: ")
        self.jagged.valueChanged.connect(self.update_break)
        lay.addWidget(self.jagged)
        self.style.currentTextChanged.connect(lambda t: self.jagged.setVisible(t == "Jagged Cut"))
        self.jagged.setVisible(False)
        self.lay.addWidget(box)
        self.base = None
        self.first = None
        self.broken = None

    def sheet_click(self, p):
        if self.broken is not None:
            return False
        if self.first is None:
            v = view_at(self.page, p)
            if v is None:
                self.say("Click inside a drawing view to place the first break line.")
                return True
            self.base, self.first = v, p
            self.say("Click to place the second break line.")
            return True
        vertical = self.dir.checkedId() == 0
        a, b = (self.first, p) if (p[0] > self.first[0] if vertical else p[1] > self.first[1]) else (p, self.first)
        try:
            self.broken = make_break(self.page, self.base, vertical, a, b, self.gap.value(), self.style.currentText())
        except ValueError as error:
            self.first = None
            self.say("%s. Click in a view to place the first break line." % str(error).capitalize())
            return True
        self.made.append(self.broken)
        if self.style.currentText() == "Jagged Cut" and self.jagged.value() != 3:
            self.update_break()
        from . import breakkeep
        left = breakkeep.left_on(self.base, self.broken)
        self.say("The view is broken. Change the gap or the line style, then OK." if not left else
                 "The view is broken. %d dimension%s of it can't be shown with this break. Cancel brings %s back." % (
                     left, "s" if left > 1 else "", "them" if left > 1 else "it"))
        return True

    def update_break(self, *_):
        bv = self.broken
        if bv is None:
            return
        gap = self.gap.value() / view_scale(bv)
        if abs(float(bv.Gap) - gap) > 1e-9:
            from . import breakkeep
            with breakkeep.kept(bv):
                bv.Gap = gap
        try:
            bv.SWBreakStyle = self.style.currentText()
            if "SWBreakJagged" not in bv.PropertiesList:
                bv.addProperty("App::PropertyInteger", "SWBreakJagged", "FreeCAD", "jagged cut shape intensity")
            bv.SWBreakJagged = self.jagged.value()
        except Exception as _fw_err:
            _fw_log("drawviews.py:2660", _fw_err)
        self.doc.recompute()
        set_break_style(bv, self.style.currentText())


# SolidWorks: a broken view's Broken View PM opens again (click a break line) to change the Gap size and the Break
# line style after the break is made. On: the broken view's right-click menu has Edit Broken View...: the same PM
# with the view's own Gap, style and shape intensity, live, one undo step. Off: set only while breaking.
BREAK_EDIT = True


def break_settings(bv):
    """(gap on the sheet mm, style, jagged intensity) of broken view bv."""
    k = view_scale(bv) or 1.0
    return (float(bv.Gap) * k, getattr(bv, "SWBreakStyle", "") or "Zig Zag Cut",
            int(getattr(bv, "SWBreakJagged", 3) or 3))


class EditBreakPanel(BreakPanel):
    """The Broken View PM on a view already broken: Gap size and Break line style (no new break lines)."""

    def build(self):
        BreakPanel.build(self)
        for b in self.dir.buttons():             # the break lines are there: no direction to choose
            b.setVisible(False)
        self.say("Change the gap or the line style, then OK.")

    def start(self, bv):
        gap, style, jag = break_settings(bv)
        self.gap.setValue(gap)                   # (no view yet: these do not touch it)
        self.style.setCurrentText(style)
        self.jagged.setValue(jag)
        self.broken = bv

    def sheet_click(self, p):
        return False

    def finish(self):
        if self.broken is not None and getattr(self.broken, "SWBrokenSection", ""):
            try:
                hatch_broken_section_drawn(self.page, self.broken)    # the cut hatched across the new gap
            except Exception as _fw_err:
                _fw_log("drawviews.py:edit break hatch", _fw_err)


def edit_break(bv):
    """Right-click a broken view > Edit Broken View... (BREAK_EDIT)."""
    if not BREAK_EDIT or not is_broken_view(bv) or is_unbroken(bv):
        return None
    page = next((p for p in bv.InList if p.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = EditBreakPanel(page)
    pn.start(bv)
    D._show(pn)
    return pn


# SolidWorks: an Auxiliary View's PM on the placed view still has Flip direction, and its reference edge can be
# picked again; the view turns to look square to it and its arrow follows. On: the auxiliary view's right-click menu
# has Edit Auxiliary View...: Flip direction (live) and a click on another straight edge of the parent, one undo
# step. Off: both are fixed once the view is placed (Arrow and label stay in the view's PM).
AUX_EDIT = True


def aux_parent(v):
    name = getattr(v, "SWParent", "") or ""
    return v.Document.getObject(name) if name else None


def is_auxiliary(v):
    return bool(getattr(v, "SWAuxiliary", "")) and hasattr(v, "SWAuxEdge") and aux_parent(v) is not None


def set_aux_frame(v, edge=None, flip=None):
    """The auxiliary view v square to its parent's straight edge edge (else its own) seen from the other side when
    flip (else as it is); its turn, arrow and alignment follow. The caller holds the undo step."""
    parent = aux_parent(v)
    if parent is None:
        return False
    edge = int(v.SWAuxEdge if edge is None else edge)
    flip = bool(getattr(v, "SWAuxFlip", False) if flip is None else flip)
    px, py = D.view_position(parent)
    vx, vy = D.view_position(v)
    d, x = D.auxiliary_frame(parent, edge, vx - px, vy - py)
    if flip:
        d, x = -d, -x
    turn, x = D.aux_turn(parent, edge, d, x)
    v.Direction, v.XDirection = d, x
    v.Rotation = turn
    from . import drawviewcmds as VC
    VC.note_turn(v, parent)
    v.SWAuxEdge, v.SWAuxFlip = edge, flip
    page = next((p for p in v.InList if p.TypeId == "TechDraw::DrawPage"), None)
    if page is not None:
        arrows = [o for o in page.Views if getattr(o, "SWArrowOf", "") == v.Name]
        if arrows:
            letter = str(arrows[0].Label).replace("View Arrow ", "") or v.SWAuxiliary
            for o in arrows:
                v.Document.removeObject(o.Name)
            D.view_arrow(page, parent, v, letter, D.aux_arrow_at(v, parent))
    v.Document.recompute()
    try:
        if VC.keep_aligned(v):
            v.Document.recompute()
    except Exception as _fw_err:
        _fw_log("drawviews.py:aux edit aligned", _fw_err)
    return True


class EditAuxiliaryPanel(D._Panel):
    TITLE = "Auxiliary View"
    PIXMAP = "TechDraw_ProjectionGroup"

    def build(self):
        self.say("Flip the direction, or click another straight edge of the parent view for the reference edge.")
        box, lay = D._group("Arrow", self.form)
        self.flip = QtWidgets.QCheckBox("Flip direction", box)
        self.flip.setObjectName("SWAuxEditFlip")
        lay.addWidget(self.flip)
        self.lay.addWidget(box)
        self.view = None

    def start(self, v):
        self.view = v
        self.flip.setChecked(bool(getattr(v, "SWAuxFlip", False)))
        self.flip.toggled.connect(lambda on: set_aux_frame(self.view, flip=on))

    def sheet_click(self, p):
        from . import drawannot as DA
        parent = aux_parent(self.view) if self.view is not None else None
        if parent is None or view_at(self.page, p) is not parent:
            return False
        hit = DA.edge_at(parent, to_geometry(parent, p), 3.0 / (view_scale(parent) or 1.0))
        if hit is None or type(getattr(hit[1], "Curve", None)).__name__ not in ("Line", "LineSegment"):
            self.say("Click a straight edge of the parent view.")
            return True
        set_aux_frame(self.view, edge=hit[0])
        self.say("Reference edge: Edge%d. OK when done." % hit[0])
        return True


def edit_auxiliary(v):
    """Right-click an auxiliary view > Edit Auxiliary View... (AUX_EDIT)."""
    if not AUX_EDIT or not is_auxiliary(v):
        return None
    page = next((p for p in v.InList if p.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = EditAuxiliaryPanel(page)
    pn.start(v)
    D._show(pn)
    return pn


# SolidWorks: a new Orientation picked for a parent view (Drawing View PM) turns its projected views with it, so
# they stay its Top / Right / ... views. On: the views projected from it (and theirs) turn the same way, where they
# are, in the same undo step. Off: only the picked view turns; its projected views keep their old
# direction. Auxiliary, section, detail and flat pattern views are left as they are.
PROJECTED_FOLLOW = True


def _projected_children(v):
    doc = v.Document
    out = []
    for o in doc.Objects:
        if o is v or getattr(o, "TypeId", "") != "TechDraw::DrawViewPart" or getattr(o, "SWParent", "") != v.Name:
            continue
        if getattr(o, "SWAuxiliary", "") or getattr(o, "SWFlatPattern", False) or getattr(o, "SWCutListItem", ""):
            continue
        out.append(o)
    return out


def projected_descendants(v):
    """The plain projected views made from v, theirs, and so on (each once)."""
    out, todo = [], [v]
    while todo:
        for c in _projected_children(todo.pop(0)):
            if c not in out and c is not v:
                out.append(c)
                todo.append(c)
    return out


def _orientation_name(d, x):
    for name, (od, ox) in D.ORIENTATIONS.items():
        od, ox = D._unit(od), D._unit(ox)
        if (od - d).Length < 1e-6 and (ox - x).Length < 1e-6:
            return name
    return ""


def follow_orientation(parent, old):
    """The views projected from parent turned as parent turned from frame old (D.view_frame before the change):
    each keeps the same direction relative to it. Returns the views turned. The caller holds the undo step."""
    d0, x0, y0 = old
    d1, x1, y1 = D.view_frame(parent)

    def turn(w):
        return D._unit(d1 * w.dot(d0) + x1 * w.dot(x0) + y1 * w.dot(y0))
    out = []
    for c in projected_descendants(parent):
        cd, cx, _ = D.view_frame(c)
        nd, nx = turn(cd), turn(cx)
        if (nd - cd).Length < 1e-9 and (nx - cx).Length < 1e-9:
            continue
        c.Direction, c.XDirection = nd, nx
        if "SWOrientation" in c.PropertiesList:
            c.SWOrientation = _orientation_name(nd, nx)
        out.append(c)
    return out


def _follows_parent(orient0):
    def set_orientation(v, name):
        if not PROJECTED_FOLLOW:
            return orient0(v, name)
        old = D.view_frame(v)
        out = orient0(v, name)
        try:
            follow_orientation(v, old)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: projected views: %s\n" % error)
        return out
    set_orientation.__wrapped__ = orient0
    set_orientation._fw_follow = True
    return set_orientation


def install_follow_orientation():
    """The Drawing View PM's Orientation (drawselect.set_orientation) turns the projected views too, while
    PROJECTED_FOLLOW is on."""
    try:
        from . import drawselect as DS
        if not getattr(DS.set_orientation, "_fw_follow", False):
            DS.set_orientation = _follows_parent(DS.set_orientation)
    except Exception as _fw_err:
        _fw_log("drawviews.py:projected follow", _fw_err)


# SolidWorks: right-click a section view > Isometric Section View shows the cut model in isometric, in the section
# view's place (again to go back). On: that checked row on a section view (one cutting plane) and on its isometric
# view; the model, cut where the section cuts it, is drawn isometric (from the side the section looks at) at the
# section's scale and place, the section view hidden under it; it follows the cutting plane and the model, and a
# drag moves both. One undo step each way. Off: no row, nothing changes. Hatch on the cut faces of the
# isometric view: ISO_HATCH below.
ISO_SECTION = True
ISO_DEFAULT = (1.0, -1.0, 1.0)          # SolidWorks' isometric: from front right, above


def is_plain_section(v):
    return getattr(v, "TypeId", "") == "TechDraw::DrawViewSection" and getattr(v, "BaseView", None) is not None


def iso_direction(n):
    """The isometric direction (to the viewer) that sees the cut face of a section with normal n: each axis takes
    n's side where n leans that way, else the standard isometric's."""
    sx, sy, sz = [(1.0 if c > 0 else -1.0) if abs(c) > 1e-6 else dflt
                  for c, dflt in zip((n.x, n.y, n.z), ISO_DEFAULT)]
    d = App.Vector(sx, sy, sz)
    return d * (1.0 / d.Length)


def iso_xdirection(d):
    """View X of direction d kept level (square to the model's Z), as SolidWorks' isometric."""
    x = App.Vector(0, 0, 1).cross(d)
    if x.Length < 1e-9:
        x = App.Vector(1, 0, 0)
    return x * (1.0 / x.Length)


def iso_of(s):
    """The isometric view shown for section s, else None."""
    for o in s.Document.Objects:
        if getattr(o, "SWIsoSectionOf", "") == s.Name:
            return o
    return None


def section_of_iso(v):
    name = getattr(v, "SWIsoSectionOf", "") or ""
    return v.Document.getObject(name) if name else None


def _iso_sig(s):
    o, n = s.SectionOrigin, s.SectionNormal
    parts = [("%.6g,%.6g,%.6g|%.6g,%.6g,%.6g" % (o.x, o.y, o.z, n.x, n.y, n.z))]
    for src in source_shapes(s.BaseView):
        try:
            sh = placed_shape(src)
            b = sh.BoundBox
            parts.append("%s:%.6g:%.6g,%.6g,%.6g,%.6g" % (src.Name, sh.Volume, b.XMin, b.XMax, b.YMin, b.ZMax))
        except Exception:
            parts.append(src.Name)
    if ISO_HATCH and ISO_HATCH_SECTION_STYLE:
        parts.append("hatch %r" % (iso_hatch_style(s),))     # the section's hatch changed: hatched again
    return ";".join(parts)


def iso_cut_shape(s):
    """The section's model with what lies in front of its cutting plane (the side its normal points to) taken
    away, as the section view shows it."""
    import Part
    shapes = []
    for src in source_shapes(s.BaseView):
        try:
            shapes.append(placed_shape(src))
        except Exception as _fw_err:
            _fw_log("drawviews.py:iso shape", _fw_err)
    shapes = [sh for sh in shapes if sh is not None and not sh.isNull()]
    if not shapes:
        raise ValueError("the section has no model")
    whole = Part.makeCompound(shapes)
    o, n = App.Vector(s.SectionOrigin), App.Vector(s.SectionNormal)
    n = n * (1.0 / (n.Length or 1.0))
    r = whole.BoundBox.DiagonalLength + (whole.BoundBox.Center - o).Length + 10.0
    u = n.cross(App.Vector(0, 0, 1) if abs(n.z) < 0.9 else App.Vector(1, 0, 0))
    u = u * (1.0 / u.Length)
    w = n.cross(u)
    corner = o - u * r - w * r                      # a 2r square on the plane, pushed out the front side
    face = Part.Face(Part.makePolygon([corner, corner + u * 2 * r, corner + u * 2 * r + w * 2 * r,
                                       corner + w * 2 * r, corner]))
    tool = face.extrude(n * 2 * r)
    return whole.cut(tool)


def _iso_body(s, shape):
    doc = s.Document
    for o in doc.Objects:
        if getattr(o, "SWIsoBodyOf", "") == s.Name:
            o.Shape = shape
            return o
    b = doc.addObject("Part::Feature", "IsoSectionBody")
    b.Shape = shape
    b.addProperty("App::PropertyString", "SWIsoBodyOf", "FreeCAD", "the section view it is cut for")
    b.SWIsoBodyOf = s.Name
    b.Label = s.Label + " (cut model)"
    try:
        b.Visibility = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:iso body hide", _fw_err)
    return b


def _set_shown(v, on):
    try:
        v.ViewObject.Visibility = bool(on)
    except Exception as _fw_err:
        _fw_log("drawviews.py:iso show", _fw_err)


def set_isometric_section(s, on):
    """Isometric Section View on (the cut model isometric in s's place, s hidden) or off (s again). One undo step.
    Returns the isometric view (on) or None."""
    if not is_plain_section(s):
        return None
    doc = s.Document
    page = next((p for p in s.InList if p.TypeId == "TechDraw::DrawPage"), None)
    doc.openTransaction("Isometric Section View")
    try:
        iso = iso_of(s)
        if not on:
            drop_iso_hatch(s)
            for o in [iso] + [b for b in doc.Objects if getattr(b, "SWIsoBodyOf", "") == s.Name]:
                if o is not None and doc.getObject(o.Name) is not None:
                    doc.removeObject(o.Name)
            _set_shown(s, True)
            return None
        if iso is None:
            body = _iso_body(s, iso_cut_shape(s))
            d = iso_direction(App.Vector(s.SectionNormal))
            iso = D.new_view(page, [body], d, iso_xdirection(d), D.view_position(s), view_scale(s),
                             getattr(s, "SWDisplayStyle", "") or None, label=s.Label)
            iso.addProperty("App::PropertyString", "SWIsoSectionOf", "FreeCAD", "the section view shown isometric")
            iso.SWIsoSectionOf = s.Name
            iso.addProperty("App::PropertyString", "SWIsoSig", "FreeCAD", "what the cut model was made from")
            iso.SWIsoSig = _iso_sig(s)
            if ISO_HATCH:
                hatch_isometric(page, s, iso)
        _set_shown(s, False)
        _set_shown(iso, True)
        return iso
    finally:
        doc.commitTransaction()
        doc.recompute()


def refresh_isometric(s):
    """The isometric view of s cut again when its cutting plane or model changed. True when it was."""
    iso = iso_of(s)
    if iso is None:
        return False
    sig = _iso_sig(s)
    if getattr(iso, "SWIsoSig", "") == sig:
        return False
    _iso_body(s, iso_cut_shape(s))
    d = iso_direction(App.Vector(s.SectionNormal))
    iso.Direction, iso.XDirection = d, iso_xdirection(d)
    iso.SWIsoSig = sig
    if ISO_HATCH:
        page = next((p for p in s.InList if p.TypeId == "TechDraw::DrawPage"), None)
        hatch_isometric(page, s, iso)
    return True


# SolidWorks hatches the cut faces of an isometric section view, as the section view shows them. On (with
# ISO_SECTION): an area hatch on each cut face, made in the same undo step as the isometric view, made again when it
# is cut again, moved with it (and scaled with it), deleted with it. Off: no hatch, as before.
ISO_HATCH = True
ISO_HATCH_PATTERN = "ANSI31 (Iron BrickStone)"

# SolidWorks hatches the isometric view's cut faces as its section view is hatched: the same pattern, scale and
# angle, a solid fill for a solid one and none when the section has none. On (with ISO_HATCH): taken from the
# section (Cut Surface Display, pattern name, Hatch Scale, Hatch Rotation). Off: ANSI31 at the standard
# spacing whatever the section shows. Auto hatching and SVG patterns keep ANSI31 (not yet).
ISO_HATCH_SECTION_STYLE = True
ISO_HATCH_SPACING = 2.5                 # drawannot.hatch_svg's spacing at Hatch Scale 1
ISO_HATCH_ANGLE = 45.0                  # ANSI31's lines at Hatch Rotation 0


def iso_hatch_style(s):
    """(pattern, spacing, angle) for the hatch on s's isometric view; pattern None: no hatch."""
    dflt = (ISO_HATCH_PATTERN, ISO_HATCH_SPACING, ISO_HATCH_ANGLE)
    if not ISO_HATCH_SECTION_STYLE or getattr(s, "SWAutoHatch", False):
        return dflt
    shown = "PatHatch" if drawunfold.hatches(s) else str(getattr(s, "CutSurfaceDisplay", "PatHatch") or "PatHatch")
    if shown in ("Hide", "None"):
        return (None, ISO_HATCH_SPACING, ISO_HATCH_ANGLE)
    try:
        k = float(getattr(s, "HatchScale", 1.0) or 1.0)
    except (TypeError, ValueError):
        k = 1.0
    try:
        turn = float(getattr(s, "HatchRotation", 0.0) or 0.0)
    except (TypeError, ValueError):
        turn = 0.0
    spacing, angle = ISO_HATCH_SPACING * (k if k > 0 else 1.0), ISO_HATCH_ANGLE + turn
    if shown == "Color":
        return ("Solid", spacing, angle)
    if shown != "PatHatch":
        return dflt
    from . import drawannot as DA
    name = str(getattr(s, "NameGeomPattern", "") or "").strip().lower()
    pattern = next((p for p in DA.HATCHES if p.split(" ")[0].lower() == name), None)
    return (pattern or ISO_HATCH_PATTERN, spacing, angle)


def iso_cut_faces(shape, s):
    """The faces section s's cutting plane leaves on shape: flat, on the plane, square to its normal."""
    o = App.Vector(s.SectionOrigin)
    n = App.Vector(s.SectionNormal)
    n = n * (1.0 / (n.Length or 1.0))
    out = []
    for f in list(getattr(shape, "Faces", None) or []):
        try:
            if f.Surface.__class__.__name__ != "Plane":
                continue
            if abs(abs(f.normalAt(0, 0).dot(n)) - 1) < 1e-6 and abs((f.CenterOfMass - o).dot(n)) < 1e-6:
                out.append(f)
        except Exception as _fw_err:
            _fw_log("drawviews.py:iso cut faces", _fw_err)
    return out


def _iso_ring(iso, c, w):
    """Wire w as the isometric view draws it: its points in the view's own geometry, closed once."""
    from . import drawannot as DA
    pts = []
    for q in DA._wire_points(w):
        p = iso.projectPoint(q)
        pts.append(App.Vector(p.x - c.x, p.y - c.y, 0))
    if len(pts) > 1 and (pts[-1] - pts[0]).Length < 1e-9:
        pts = pts[:-1]
    return pts


def iso_hatch_regions(iso, faces):
    """The cut faces as iso draws them, as flat faces in its own geometry (centred as TechDraw centres it). The
    model in front of a cut face was cut away and the view looks at the cut side, so each is seen whole: no
    projection lines needed."""
    import Part
    c = iso.projectPoint(model_centre(iso))
    out = []
    for f in faces:
        try:
            outer = f.OuterWire
            ring = _iso_ring(iso, c, outer)
            if len(ring) < 3:
                continue
            r = Part.Face(Part.makePolygon(ring + [ring[0]]))
            for w in f.Wires:
                if w.isSame(outer):
                    continue
                hole = _iso_ring(iso, c, w)
                if len(hole) >= 3:
                    r = r.cut(Part.Face(Part.makePolygon(hole + [hole[0]])))
            out.extend(r.Faces)
        except Exception as _fw_err:
            _fw_log("drawviews.py:iso hatch region", _fw_err)
    return out


def iso_hatches(s):
    return [o for o in s.Document.Objects if getattr(o, "SWIsoHatchOf", "") == s.Name]


def drop_iso_hatch(s):
    doc = s.Document
    for o in iso_hatches(s):
        if doc.getObject(o.Name) is not None:
            doc.removeObject(o.Name)


def hatch_isometric(page, s, iso):
    """The section hatch on the cut faces of s's isometric view iso (made again: the old ones go). Returns them."""
    again = drawcut.Redraw(page, iso_hatches(s), getattr(iso, "SWIsoSig", ""))
    if page is not None:
        _iso_hatch_symbols(s, iso, again)
    return again.done()


def _iso_hatch_symbols(s, iso, again):
    from . import drawannot as DA
    body = next((o for o in s.Document.Objects if getattr(o, "SWIsoBodyOf", "") == s.Name), None)
    if body is None:
        return
    pattern, spacing, angle = iso_hatch_style(s)
    if pattern is None:
        return
    for region in iso_hatch_regions(iso, iso_cut_faces(body.Shape, s)):
        try:
            if ISO_HATCH_SECTION_STYLE:
                svg, R, where = DA.hatch_svg(region, iso, spacing=spacing, angle=angle, pattern=pattern)
            else:
                svg, R, where = DA.hatch_svg(region, iso, pattern=ISO_HATCH_PATTERN)
            again.put("AreaHatch", svg, R, where, "%s hatch" % iso.Label, "AreaHatch", dict(
                _area_hatch_props(iso, region, pattern),
                SWIsoHatchOf=("App::PropertyString", s.Name, "its section view")), iso)     # moves with the view
        except Exception as _fw_err:
            _fw_log("drawviews.py:iso hatch", _fw_err)


_ISO_WATCH = []


class _IsoWatch:
    """A recomputed section cuts its isometric view again; a dragged isometric view takes its section along."""

    def slotRecomputedObject(self, obj):
        try:
            if obj.TypeId != "TechDraw::DrawViewSection" or iso_of(obj) is None:
                return
            dname, name = obj.Document.Name, obj.Name
        except Exception:
            return

        def later():
            doc = App.listDocuments().get(dname)
            s = doc.getObject(name) if doc is not None else None
            if s is not None:
                try:
                    with drawcut.following():
                        if refresh_isometric(s):
                            doc.recompute()
                except Exception as error:
                    App.Console.PrintWarning("FreeCAD: isometric section: %s\n" % error)
        QtCore.QTimer.singleShot(0, later)

    def slotChangedObject(self, obj, prop):
        if prop not in ("X", "Y"):
            return
        try:
            s = section_of_iso(obj)
            if s is not None and (abs(float(s.X) - float(obj.X)) > 1e-9 or abs(float(s.Y) - float(obj.Y)) > 1e-9):
                s.X, s.Y = obj.X, obj.Y
        except Exception as _fw_err:
            _fw_log("drawviews.py:iso drag", _fw_err)


def install_iso_watch():
    if not ISO_SECTION or _ISO_WATCH:
        return
    _ISO_WATCH.append(_IsoWatch())
    App.addDocumentObserver(_ISO_WATCH[0])


# --------------------------------------------------------------------------- Crop
def make_crop(page, base, a, b):
    """Crop base to the sheet rectangle between corners a and b (a TechDraw clip frame round it)."""
    doc = page.Document
    x0, y0 = D.view_position(base)
    cx, cy = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
    w, h = abs(b[0] - a[0]), abs(b[1] - a[1])
    if w < 1 or h < 1:
        raise ValueError("the crop area has no size")
    clip = doc.addObject("TechDraw::DrawViewClip", "Crop")
    page.addView(clip)
    clip.X, clip.Y = cx, cy
    clip.Width, clip.Height = w, h
    clip.ShowFrame = False                # SolidWorks shows the cropped view with no frame
    clip.Label = base.Label + " Crop"
    clip.addView(base)                    # (the view stays on the sheet's list too, as TechDraw keeps it)
    base.X, base.Y = x0 - cx, y0 - cy     # the view stays where it was on the sheet
    doc.recompute()
    drawcrop.place(page)
    return clip


def _is_rectangle(ring):
    if len(ring) != 4:
        return False
    xs = sorted(round(q[0], 6) for q in ring)
    ys = sorted(round(q[1], 6) for q in ring)
    return xs[0] == xs[1] and xs[2] == xs[3] and ys[0] == ys[1] and ys[2] == ys[3]


def crop_mask(page, clip, ring):
    """Crop to a closed profile that is not an upright rectangle (SolidWorks crops to any closed profile):
    TechDraw clips to the profile's box; outside the profile, inside the box, a paper-white mask covers the view,
    so only what is inside the profile shows. ring: the profile's sheet points. Remove Crop takes it away."""
    import json
    if "SWCropProfile" not in clip.PropertiesList:
        clip.addProperty("App::PropertyString", "SWCropProfile", "FreeCAD", "the closed profile it crops to")
    clip.SWCropProfile = json.dumps(ring)
    if _is_rectangle(ring):
        return None
    doc = page.Document
    cx, cy = float(clip.X), float(clip.Y)
    w, h = float(clip.Width) / 2 + 0.6, float(clip.Height) / 2 + 0.6
    inner = " ".join("%s%g %g" % ("M" if i == 0 else "L", x - cx, -(y - cy)) for i, (x, y) in enumerate(ring))
    body = ('<path d="M%g %g L%g %g L%g %g L%g %g Z %s Z" fill="#fff" fill-rule="evenodd" stroke="none"/>'
            % (-w, -h, w, -h, w, h, -w, h, inner))
    R = max(w, h) + 1
    mask = doc.addObject("TechDraw::DrawViewSymbol", "CropMask")
    page.addView(mask)
    mask.addProperty("App::PropertyString", "SWCropMaskOf", "FreeCAD", "the crop it shapes")
    mask.SWCropMaskOf = clip.Name
    mask.Symbol = symbolbox.square(body, R)
    mask.Label = clip.Label + " (profile)"
    mask.X, mask.Y = cx, cy
    for prop in ("X", "Y"):
        try:
            mask.setExpression(prop, "%s.%s" % (clip.Name, prop))
        except Exception as _fw_err:
            _fw_log("drawviews.py:2723", _fw_err)
    try:
        mask.ViewObject.StackOrder = 50
        mask.ViewObject.KeepLabel = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:2728", _fw_err)
    doc.recompute()
    return mask


# SolidWorks' Crop View PropertyManager (2020 and later): Crop View Options, "No outline" (the default) or
# "Jagged outline" with a Shape intensity (1..5), as for detail views.
CROP_OUTLINE_OPTIONS = True


def crop_ring(clip):
    """The crop's outline as sheet points (its frame rectangle, counter-clockwise)."""
    cx, cy = float(clip.X), float(clip.Y)
    w, h = float(clip.Width) / 2.0, float(clip.Height) / 2.0
    return [(cx - w, cy - h), (cx + w, cy - h), (cx + w, cy + h), (cx - w, cy + h)]


def jagged_ring(ring, intensity, step=1.25):
    """A zig-zag ring round the closed polygon ring (sheet points): teeth every `step` mm along each side, every
    other point pushed outward by 0.4 mm x intensity (the depth detail_jagged uses)."""
    area = sum(ring[i - 1][0] * ring[i][1] - ring[i][0] * ring[i - 1][1] for i in range(len(ring))) / 2.0
    sign = 1.0 if area > 0 else -1.0                # counter-clockwise: the outward normal is (dy, -dx)
    depth = 0.4 * intensity
    out, k = [], 0
    for i in range(len(ring)):
        (x0, y0), (x1, y1) = ring[i], ring[(i + 1) % len(ring)]
        L = math.hypot(x1 - x0, y1 - y0)
        if L <= 1e-9:
            continue
        nx, ny = sign * (y1 - y0) / L, -sign * (x1 - x0) / L
        n = max(1, int(round(L / step)))
        for j in range(n):
            t = j / float(n)
            d = depth if k % 2 else 0.0
            out.append((x0 + t * (x1 - x0) + d * nx, y0 + t * (y1 - y0) + d * ny))
            k += 1
    return out


def crop_jagged(page, clip, intensity):
    """Jagged outline round a crop view (intensity 1..5); 0 = No outline (removes it). Drawn as a symbol."""
    from . import drawannot as DA
    for o in list(page.Views):
        if getattr(o, "SWCropJaggedOf", "") == clip.Name:
            page.Document.removeObject(o.Name)
    if "SWCropJagged" not in clip.PropertiesList:
        clip.addProperty("App::PropertyInteger", "SWCropJagged", "FreeCAD", "jagged outline intensity (0 = no outline)")
    clip.SWCropJagged = int(intensity)
    if not intensity:
        return None
    cx, cy = float(clip.X), float(clip.Y)
    pts = jagged_ring(crop_ring(clip), int(intensity))
    body = '<polygon points="%s" fill="none" stroke="#000" stroke-width="0.35"/>' % " ".join(
        "%g,%g" % (x - cx, -(y - cy)) for x, y in pts)
    reach = max(max(abs(x - cx), abs(y - cy)) for x, y in pts)
    s = DA.svg_symbol(page, "CropJagged", body, reach, (cx, cy), "Jagged Outline %s" % clip.Label, "CropJagged")
    s.addProperty("App::PropertyString", "SWCropJaggedOf", "FreeCAD", "its crop view")
    s.SWCropJaggedOf = clip.Name
    for prop in ("X", "Y"):                         # it follows the crop when the view is dragged
        try:
            s.setExpression(prop, "%s.%s" % (clip.Name, prop))
        except Exception as _fw_err:
            _fw_log("drawviews.py:crop_jagged", _fw_err)
    return s


def remove_crop(clip):
    """Crop View > Remove Crop: the view back on the sheet, whole."""
    page = D.page_of(clip)
    doc = clip.Document
    for o in list(page.Views):
        if getattr(o, "SWCropMaskOf", "") == clip.Name or getattr(o, "SWCropJaggedOf", "") == clip.Name:
            doc.removeObject(o.Name)
    cx, cy = float(clip.X), float(clip.Y)
    for v in list(clip.Views):
        x, y = float(v.X) + cx, float(v.Y) + cy
        clip.removeView(v)
        if v not in page.Views:
            page.addView(v)
        v.X, v.Y = x, y
    page.removeView(clip)
    doc.removeObject(clip.Name)
    doc.recompute()


class CropPanel(D._Panel):
    TITLE = "Crop View"
    PIXMAP = "TechDraw_ClipGroup"

    def build(self):
        self.say("Click one corner of the area of the view to keep, then the opposite corner.")
        self.first = None
        self.base = None
        self.clip = None
        self.jagged = None
        if not CROP_OUTLINE_OPTIONS:
            return
        box, lay = D._group("Crop View", self.form)          # SolidWorks: Crop View Options
        self.no_outline = QtWidgets.QRadioButton("No outline", box)
        self.no_outline.setObjectName("SWCropNoOutline")
        self.no_outline.setChecked(True)
        self.jagged = QtWidgets.QRadioButton("Jagged outline", box)
        self.jagged.setObjectName("SWCropJagged")
        self.jag_shape = QtWidgets.QSpinBox(box)
        self.jag_shape.setObjectName("SWCropJaggedShape")
        self.jag_shape.setRange(1, 5)
        self.jag_shape.setValue(3)
        self.jag_shape.setPrefix("Shape intensity: ")
        DL.sets(self.jagged, True, self.jag_shape)        # a shape intensity typed turns Jagged outline on
        for w in (self.no_outline, self.jagged):
            w.toggled.connect(self.update_crop)
        self.jag_shape.valueChanged.connect(self.update_crop)
        lay.addWidget(self.no_outline)
        lay.addWidget(self.jagged)
        lay.addWidget(self.jag_shape)
        self.lay.addWidget(box)

    def update_crop(self, *_):
        if self.clip is None or self.jagged is None:
            return
        crop_jagged(self.page, self.clip, self.jag_shape.value() if self.jagged.isChecked() else 0)
        self.doc.recompute()

    def sheet_click(self, p):
        if self.clip is not None:
            return False
        if self.first is None:
            v = view_at(self.page, p)
            if v is None:
                self.say("Click inside a drawing view for the first corner.")
                return True
            self.base, self.first = v, p
            self.say("Click the opposite corner.")
            return True
        try:
            self.clip = make_crop(self.page, self.base, self.first, p)
        except ValueError as error:
            self.first = None
            self.say("%s. Click a first corner again." % str(error).capitalize())
            return True
        self.made.append(self.clip)
        if self.jagged is None:                   # no options shown: done at the second corner, as before
            QtCore.QTimer.singleShot(0, self.accept)
            return True
        self.update_crop()                        # (Cancel aborts the whole transaction, outline included)
        self.say("The view is cropped. Choose the outline, then OK.")
        return True


# SolidWorks' Crop View > Edit Crop: a cropped view's crop area is picked again (two corners, as Crop View) and the view
# is cropped to it, in one undo step; the view stays where it is on the sheet and keeps its outline choice. On: the
# Crop View right-click submenu has Edit Crop. Off: only Remove Crop, as before.
EDIT_CROP = True


def edit_crop(clip, a, b):
    """The crop clip cropped again to the sheet rectangle between corners a and b; the view keeps its place on the
    sheet. A profile mask (a crop to a non-rectangular profile) gives way to the new rectangle."""
    import json
    w, h = abs(b[0] - a[0]), abs(b[1] - a[1])
    if w < 1 or h < 1:
        raise ValueError("the crop area has no size")
    page = D.page_of(clip)
    doc = clip.Document
    cx0, cy0 = float(clip.X), float(clip.Y)
    cx, cy = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
    for v in list(clip.Views):                  # each view stays where it was on the sheet
        v.X, v.Y = float(v.X) + cx0 - cx, float(v.Y) + cy0 - cy
    clip.X, clip.Y = cx, cy
    clip.Width, clip.Height = w, h
    for o in list(page.Views if page is not None else []):
        if getattr(o, "SWCropMaskOf", "") == clip.Name:
            doc.removeObject(o.Name)
    if "SWCropProfile" in clip.PropertiesList:
        x0, x1, y0, y1 = cx - w / 2, cx + w / 2, cy - h / 2, cy + h / 2
        clip.SWCropProfile = json.dumps([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
    k = int(getattr(clip, "SWCropJagged", 0) or 0)
    if k and page is not None:
        crop_jagged(page, clip, k)              # the jagged outline round the new area
    doc.recompute()
    return clip


class EditCropPanel(D._Panel):
    TITLE = "Edit Crop"
    PIXMAP = "TechDraw_ClipGroup"

    def build(self):
        self.say("Click one corner of the new area of the view to keep, then the opposite corner.")
        self.clip = None
        self.first = None
        self.done = False

    def sheet_click(self, p):
        if self.done or self.clip is None:
            return False
        if self.first is None:
            self.first = p
            self.say("Click the opposite corner.")
            return True
        try:
            edit_crop(self.clip, self.first, p)
        except ValueError as error:
            self.first = None
            self.say("%s. Click a first corner again." % str(error).capitalize())
            return True
        self.done = True
        QtCore.QTimer.singleShot(0, self.accept)
        return True


def edit_crop_start(clip):
    """Right-click Crop View > Edit Crop (EDIT_CROP)."""
    if not EDIT_CROP or clip is None:
        return None
    page = D.page_of(clip) or D.active_page()
    if page is None:
        return None
    pn = EditCropPanel(page)
    pn.clip = clip
    D._show(pn)
    return pn


def picked_crop():
    for sel in Gui.Selection.getSelectionEx("", 0):
        o = sel.Object
        if o.TypeId == "TechDraw::DrawViewClip":
            return o
        for i in o.InList:
            if i.TypeId == "TechDraw::DrawViewClip":
                return i
    return None


# --------------------------------------------------------------------------- Empty, Predefined, Relative To Model
def make_empty(page, at, size=(50.0, 40.0)):
    """Empty View: an empty frameless view to sketch or put things in, named Drawing ViewN."""
    doc = page.Document
    v = doc.addObject("TechDraw::DrawViewClip", "EmptyView")
    page.addView(v)
    v.Width, v.Height = size
    v.ShowFrame = False
    v.X, v.Y = at
    v.Label = D._next_label(page)
    doc.recompute()
    return v


class EmptyViewPanel(D._Panel):
    TITLE = "Empty View"
    PIXMAP = "TechDraw_ClipGroup"

    def build(self):
        self.say("Click on the sheet to place the empty view.")
        self.view = None

    def sheet_click(self, p):
        if self.view is None:
            self.view = make_empty(self.page, p)
            self.made.append(self.view)
            QtCore.QTimer.singleShot(0, self.accept)
        return True


class PredefinedViewPanel(D._SourcePick, D._Panel):
    """Predefined View: a view with an orientation and scale, the model put in now or later (Insert Model)."""
    TITLE = "Drawing View"
    PIXMAP = "TechDraw_View"

    def build(self):
        self.say("Set the orientation, then click on the sheet to place the predefined view.")
        box, lay = D._group("Orientation", self.form)
        grid = QtWidgets.QGridLayout()
        self.orient = QtWidgets.QButtonGroup(box)
        for n, name in enumerate(D.ORIENTATIONS):
            b = QtWidgets.QToolButton(box)
            b.setText(name)
            b.setCheckable(True)
            b.setObjectName("SWDrawOrient" + name)
            self.orient.addButton(b, n)
            grid.addWidget(b, n // 3, n % 3)
            b.setChecked(name == "Front")
        lay.addLayout(grid)
        self.lay.addWidget(box)
        box, lay = D._group("Insert Model", self.form)
        self.insert = QtWidgets.QCheckBox("Insert a model now", box)
        self.insert.setObjectName("SWPredefinedInsert")
        lay.addWidget(self.insert)
        self.lay.addWidget(box)
        self.source_group()
        self.view = None

    def sheet_click(self, p):
        if self.view is not None:
            return False
        d, x = D.ORIENTATIONS[self.orient.checkedButton().text()]
        shapes = []
        if self.insert.isChecked():
            src = self.source()
            if src is None or not D.saved_source(src, self.doc):
                return True
            shapes = D.model_shapes(src)
        doc = self.doc
        from . import newdoc
        newdoc._serial_projections()
        v = doc.addObject("TechDraw::DrawViewPart", "View")
        self.page.addView(v)
        if shapes:
            D.link_source(v, shapes)
        v.Direction, v.XDirection = D._unit(d), D._unit(x)
        v.X, v.Y = p
        v.Label = D._next_label(self.page)
        v.addProperty("App::PropertyBool", "SWPredefined", "FreeCAD", "Predefined view")
        v.SWPredefined = True
        doc.recompute()
        self.view = v
        self.made.append(v)
        QtCore.QTimer.singleShot(0, self.accept)
        return True


def insert_model(view, source):
    """Insert Model into a predefined (empty) view."""
    D.link_source(view, D.model_shapes(source))
    view.Document.recompute()


# A predefined view left empty (from a drawing template, or placed with no model) gets its model later, as in
# SolidWorks: its right-click Insert Model... picks an open part or assembly (or Browse), and the drawing's other
# empty predefined views take the same model with it, in one undo step. Off: no Insert Model entry; an
# empty predefined view could only be filled by Make Drawing from Part/Assembly, as before.
PREDEFINED_INSERT = True


def is_empty_predefined(v):
    """A predefined view with no model in it yet."""
    return bool(getattr(v, "SWPredefined", False)) and not list(getattr(v, "XSource", []) or []) and \
        not list(getattr(v, "Source", []) or [])


def empty_predefined(doc):
    return [o for o in doc.Objects if is_empty_predefined(o)]


def fill_predefined(view, source, every=True, undo=True):
    """The model source into the empty predefined view (and, with every, the drawing's other empty predefined
    views). The views filled."""
    doc = view.Document
    views = [view] + ([o for o in empty_predefined(doc) if o is not view] if every else [])
    shapes = D.model_shapes(source)
    if not shapes:
        return []
    if undo:
        doc.openTransaction("Insert Model")
    try:
        for v in views:
            D.link_source(v, shapes)
        from . import metastep
        with metastep.keeps(doc):
            D.set_made_from(doc, source)     # the drawing's model (View Palette, custom properties)
    finally:
        if undo:
            doc.commitTransaction()
    doc.recompute()
    return views


def draw_empty(view):
    """The lines of a model view no longer has, taken off the sheet: TechDraw keeps the last lines of a view without
    a model, so for a moment it is given one that has none. Not an undo step."""
    import Part
    doc = view.Document
    seen = getattr(view, "SWModelSig", None)
    none = doc.addObject("Part::Feature", "Nothing")
    try:
        none.Shape = Part.Compound([Part.Vertex(0, 0, 0)])      # an empty compound counts as no model
        view.Source = [none]
        doc.recompute([view])
        from . import drawready
        drawready.settle()
    finally:
        view.Source = []
        doc.removeObject(none.Name)
        if seen is not None:
            view.SWModelSig = seen      # drawmaint's note of the model the view showed last
        view.purgeTouched()


class _EmptiedViews:
    """Undo of Insert Model leaves the predefined view without a model: its lines go too."""

    def slotUndoDocument(self, doc):
        if any(o.getVisibleEdges() for o in empty_predefined(doc) if o.isDerivedFrom("TechDraw::DrawViewPart")):
            QtCore.QTimer.singleShot(0, lambda name=doc.Name: self.clear(name))

    slotRedoDocument = slotAbortTransaction = slotUndoDocument

    @staticmethod
    def clear(name):
        doc = App.listDocuments().get(name)
        if doc is None or doc.HasPendingTransaction:
            return
        for v in empty_predefined(doc):
            if v.isDerivedFrom("TechDraw::DrawViewPart") and v.getVisibleEdges():
                draw_empty(v)


class _ParentLines:
    """TechDraw draws a section's cutting line and a detail's circle with the view they are taken from, and draws that
    view again when one is made or deleted, but not when Undo, Redo or Cancel does it: the line of a section that was
    undone stayed on the sheet and went into its PDF."""
    parents = {}

    def slotDeletedObject(self, obj):
        self.note(obj)

    def slotChangedObject(self, obj, _prop):
        self.note(obj)

    def note(self, obj):
        if obj.TypeId in LINE_ON_PARENT and obj.Document.Transacting and getattr(obj, "BaseView", None) is not None:
            self.parents.setdefault(obj.Document.Name, set()).add(obj.BaseView.Name)

    def slotUndoDocument(self, doc):
        names = self.parents.pop(doc.Name, None)
        if names:
            from . import drawready
            QtCore.QTimer.singleShot(0, lambda: drawready.when_drawn(lambda: self.paint(doc.Name, names)))

    slotRedoDocument = slotAbortTransaction = slotUndoDocument

    def slotDeletedDocument(self, doc):
        self.parents.pop(doc.Name, None)

    @staticmethod
    def paint(name, names):
        doc = App.listDocuments().get(name)
        for view in filter(None, map(doc.getObject, names)) if doc is not None else ():
            view.requestPaint()


class InsertModelPanel(D._SourcePick, D._Panel):
    """Insert Model on an empty predefined view: an open part or assembly (or Browse); OK puts it in."""
    TITLE = "Insert Model"
    PIXMAP = "TechDraw_View"

    def build(self):
        self.say("Select a part or assembly from the list or Browse; OK puts it in the predefined view.")
        self.source_group()
        self.view = None

    def finish(self):
        src = self.source()
        if self.view is None or src is None or not D.saved_source(src, self.doc):
            return
        self.made += fill_predefined(self.view, src, undo=False)


def insert_model_into(v):
    """Right-click Insert Model... on an empty predefined view (PREDEFINED_INSERT)."""
    if not PREDEFINED_INSERT or not is_empty_predefined(v):
        return None
    page = next((p for p in v.InList if p.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = InsertModelPanel(page)
    pn.view = v
    D._show(pn)
    return pn


FACE_ORIENTS = ("Front", "Back", "Top", "Bottom", "Left", "Right")


def relative_frame(first, n1, second, n2):
    """(direction to the viewer, XDirection) from two faces' normals and the orientations given to them."""
    n1, n2 = D._unit(n1), D._unit(n2)
    d = x = up = None

    def put(name, n):
        nonlocal d, x, up
        if name in ("Front", "Back"):
            d = n if name == "Front" else -n
        elif name in ("Right", "Left"):
            x = n if name == "Right" else -n
        else:
            up = n if name == "Top" else -n
    put(first, n1)
    put(second, n2)
    if d is None:
        if x is None or up is None:
            raise ValueError("pick two faces for two different kinds of orientation")
        d = D._unit(x.cross(up))
    if x is None:
        if up is None:
            raise ValueError("the two faces give the same orientation")
        x = D._unit(up.cross(d))
    x = D._unit(x - d * x.dot(d))
    if x.Length < 1e-9:
        raise ValueError("the faces are parallel")
    return d, x


def face_normal(obj, sub):
    f = obj.getSubObject(sub)
    u0, u1, v0, v1 = f.ParameterRange
    n = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
    return n


class _PickEdit(QtWidgets.QLineEdit):
    """A selection box of one pick: a click on it, and the next pick goes there."""
    pressed = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self.pressed.emit()


class RelativeViewPanel(D._SourcePick, D._Panel):
    """Relative To Model: two faces of the model and the orientation each one faces, then a click places the view."""
    TITLE = "Relative View"
    PIXMAP = "TechDraw_View"

    def build(self):
        self.say("In the model's window select a face for the First orientation and one for the Second, "
                 "then OK and click on the sheet to place the view.")
        self.source_group()
        box, lay = D._group("Orientation", self.form)
        grid = QtWidgets.QGridLayout()
        self.first = QtWidgets.QComboBox(box)
        self.first.setObjectName("SWRelativeFirst")
        self.first.addItems(FACE_ORIENTS)
        self.second = QtWidgets.QComboBox(box)
        self.second.setObjectName("SWRelativeSecond")
        self.second.addItems(FACE_ORIENTS)
        self.second.setCurrentText("Right")
        self.face1 = _PickEdit(box)
        self.face1.setObjectName("SWRelativeFace1")
        self.face1.pressed.connect(lambda: self.next_pick(0))
        self.face2 = _PickEdit(box)
        self.face2.setObjectName("SWRelativeFace2")
        self.face2.pressed.connect(lambda: self.next_pick(1))
        grid.addWidget(QtWidgets.QLabel("First:", box), 0, 0)
        grid.addWidget(self.first, 0, 1)
        grid.addWidget(self.face1, 1, 0, 1, 2)
        grid.addWidget(QtWidgets.QLabel("Second:", box), 2, 0)
        grid.addWidget(self.second, 2, 1)
        grid.addWidget(self.face2, 3, 0, 1, 2)
        lay.addLayout(grid)
        self.lay.addWidget(box)
        # SolidWorks' Bodies: in a multibody part (a weldment's cut list body) the view can show picked bodies only
        bbox, blay = D._group("Bodies", self.form)
        self.only_bodies = QtWidgets.QCheckBox("Selected bodies only", bbox)
        self.only_bodies.setObjectName("SWRelativeOnlyBodies")
        self.only_bodies.setToolTip("The view shows only the bodies the picked faces are on")
        self.bodies = QtWidgets.QListWidget(bbox)
        self.bodies.setObjectName("SWRelativeBodies")
        self.bodies.setProperty("swpickbox", True)     # a selection box: its SolidWorks colour strip (every-PM pass)
        self.bodies.setMaximumHeight(60)
        blay.addWidget(self.only_bodies)
        blay.addWidget(self.bodies)
        self.lay.addWidget(bbox)
        self.picked_bodies = []
        self.faces = []
        self.again = None               # the box that was clicked: the next face replaces the one in it
        self.place = None
        self.sources.currentItemChanged.connect(lambda *_: QtCore.QTimer.singleShot(0, self.other_model))
        Gui.Selection.addObserver(self)

    @classmethod
    def start(cls, page, model=None, orients=()):
        """SolidWorks goes to the model's window for the face picks: the page opens there."""
        panel = cls(page)
        for row in range(panel.sources.count()):
            if model is not None and panel.sources.item(row).data(QtCore.Qt.UserRole) == model.Name:
                panel.sources.blockSignals(True)
                panel.sources.setCurrentRow(row)
                panel.sources.blockSignals(False)
        for box, text in zip((panel.first, panel.second), orients):
            box.setCurrentText(text)
        return D.show_in_model(panel, panel.source())

    def other_model(self):
        """Another model picked in the list: the page goes on in that model's window."""
        src = self.source() if D.page_is_open(self) else None
        if src is not None and src.Name != self.pane:
            orients = self.first.currentText(), self.second.currentText()
            self._stop()
            D._Panel.reject(self)
            self.start(self.page, src, orients)

    def addSelection(self, doc, obj, sub, pos):
        if not D.page_is_open(self):            # its window was closed
            return self._stop()
        if not sub or not sub.split(".")[-1].startswith("Face"):
            return
        try:
            o = App.getDocument(doc).getObject(obj)
            n = face_normal(o, sub)
        except Exception:
            return
        face = (o.Label + "." + sub.split(".")[-1], n, o)
        again, self.again = self.again, None
        if again is not None:
            self.faces[again] = face
        else:
            if len(self.faces) >= 2:
                self.faces = []
            self.faces.append(face)
        self.picked_bodies = []
        self.bodies.clear()
        for f in self.faces:
            self.add_body(f[2])
        self.face1.setText(self.faces[0][0])
        self.face2.setText(self.faces[1][0] if len(self.faces) > 1 else "")
        if len(self.faces) == 2:
            self.say("Click OK, then click on the sheet to place the view.")

    def next_pick(self, n):
        """A click on box n: the next face goes there and the other one stays."""
        if n < len(self.faces):
            self.again = n
            self.say("Select the face for the %s orientation." % ("First", "Second")[n])

    def add_body(self, o):
        """The body a picked face is on (a member body, or a part's Body) goes in Bodies."""
        body = next((p for p in o.InList if p.TypeId == "PartDesign::Body"), None) or o
        if body not in self.picked_bodies:
            self.picked_bodies.append(body)
            self.bodies.addItem(body.Label)

    def shapes(self, src):
        if self.only_bodies.isChecked() and self.picked_bodies:
            return list(self.picked_bodies)
        return D.model_shapes(src)

    def _stop(self):
        try:
            Gui.Selection.removeObserver(self)
            if getattr(self, "pane", ""):
                Gui.Selection.clearSelection(self.pane)     # its picks
        except Exception as _fw_err:
            _fw_log("drawviews.py:3027", _fw_err)

    def reject(self):
        self._stop()
        out = super().reject()
        try:                                     # SolidWorks goes back to the drawing when the PM is cancelled
            from . import drawsheet
            drawsheet.show_page(self.page)
        except Exception as _fw_err:
            _fw_log("drawviews.py:3036", _fw_err)
        return out

    def accept(self):
        if self.source() is None or len(self.faces) < 2:
            self.say("Select two faces of the model, then OK.")
            return False
        out = super().accept()
        if self.place:
            _Placer.start(self.page, *self.place)
        else:
            from . import drawsheet
            drawsheet.show_page(self.page)
        return out

    def finish(self):
        self._stop()
        src = self.source()
        d, x = relative_frame(self.first.currentText(), self.faces[0][1], self.second.currentText(),
                              self.faces[1][1])
        if D.saved_source(src, self.doc):
            self.place = (self.shapes(src), d, x)


class _Placer:
    """After a PropertyManager closes: the next click on the sheet places the view (SolidWorks' view on the
    pointer)."""
    me = None

    @classmethod
    def start(cls, page, shapes, d, x):
        cls.me = cls(page, shapes, d, x)

    def __init__(self, page, shapes, d, x):
        self.page, self.shapes, self.d, self.x = page, shapes, d, x
        try:
            from . import drawsheet
            drawsheet.show_page(page)
        except Exception as _fw_err:
            _fw_log("drawviews.py:3066", _fw_err)
        QtCore.QTimer.singleShot(300, self._hook)
        self.view = None

    def _hook(self):
        self.clicks = D.SheetClicks(self.page, self)

    def sheet_click(self, p):
        doc = self.page.Document
        doc.openTransaction("Relative View")
        try:
            self.view = D.new_view(self.page, self.shapes, self.d, self.x, p)
        except BaseException:
            try:
                doc.abortTransaction()
            except Exception:
                pass
            raise
        doc.commitTransaction()
        doc.recompute()
        self.clicks.stop()
        _Placer.me = None
        return True

    def sheet_move(self, p):
        pass


# --------------------------------------------------------------------------- Section Scope (components)
FASTENER_WORDS = ("bolt", "screw", "nut", "washer", "pin", "rivet", "stud", "fastener", "iso 4", "iso 7", "din 9",
                  "din 1", "ansi b18")


def _is_container(o):
    return o.TypeId in ("App::Part", "Assembly::AssemblyObject") or (
        o.isDerivedFrom("App::DocumentObjectGroup") and o.TypeId != "App::DocumentObjectGroup") or \
        getattr(o, "FwKind", "") == "FwAssembly"


def components(objs, placed=True):
    """The components a view shows, as SolidWorks lists them for Section Scope: the assembly's own components
    (each instance; its sub-assemblies whole), else each body or part shown. [{name, label, part, shape}],
    shapes where the view sees them; part is what an instance is a copy of (for all instances). placed: see
    DrawingShape's Placed."""
    import Part
    from . import asmdrawing, drawpartcfg
    out = []
    for o in asmdrawing.view_models(objs):
        if o is None:
            continue
        if asmdrawing.is_model(o):          # a view with its own configuration, explode or hidden components
            out += asmdrawing.listed(o)
            continue
        if drawpartcfg.is_config_shape(o):
            out += drawpartcfg.listed(o)
            continue
        kids = []
        if _is_container(o) or (o.TypeId == "App::Link" and _is_container(getattr(o, "LinkedObject", None) or o)):
            root = o
            group = o.Group if hasattr(o, "Group") else getattr(o.LinkedObject, "Group", [])
            for c in group:
                if c.TypeId.startswith("Assembly::") and "Joint" in c.TypeId or c.TypeId in (
                        "Assembly::JointGroup", "Assembly::ViewGroup", "Assembly::BomGroup", "App::Origin"):
                    continue
                if not hasattr(c, "Shape") and c.TypeId != "App::Link":
                    continue
                if not c.Visibility:            # hidden or suppressed: it is not in the assembly's shape either
                    continue
                try:
                    sh = Part.getShape(root, c.Name + ".", transform=True)
                except Exception:
                    sh = None
                if sh is None or sh.isNull():
                    continue
                kids.append(c)
                linked = getattr(c, "LinkedObject", None) if c.TypeId == "App::Link" else None
                part = linked.Name if linked is not None else c.Name
                out.append({"name": c.Name, "label": c.Label, "part": part, "shape": sh})
        if not kids:
            try:
                sh = (placed_shape(o) if placed else o.Shape).copy()
            except Exception:
                continue
            if sh.isNull():
                continue
            out.append({"name": o.Name, "label": o.Label, "part": o.Name, "shape": sh})
    return out


def is_fastener(c):
    t = (c.get("label", "") + " " + c.get("part", "")).lower()
    return any(w in t for w in FASTENER_WORDS)


# --------------------------------------------------------------------------- Removed Section, Broken-out Section
MADE_OF = "SWMadeOf"


def is_drawing_shape(o):
    """(Not by its Proxy: while a file is being opened that is not there yet.)"""
    return getattr(o, "TypeId", "") == "Part::FeaturePython" and "AxisU" in o.PropertiesList


def made_of(o):
    """A short text for the model that DrawingShape o is made from, as it is now: its corners, its place and its size (a curved
    face can change between the same corners)."""
    base = o.Base or []
    shapes = [placed_shape(b) for b in base if hasattr(b, "Shape")]
    return drawcut.signature(base, [s.Placement.Matrix.A for s in shapes],
                             ["%.6g %.6g" % (s.Area, sum(q.Volume for q in s.Solids)) for s in shapes if not s.isNull()])


def is_old(o):
    """DrawingShape o was made from its model as it was before a change. (A model that is not there has not changed.)"""
    return bool(o.Base) and None not in o.Base and getattr(o, MADE_OF, "") != made_of(o)


def old_shapes(views):
    """The DrawingShapes of these views that are old. FreeCAD makes them again by itself when their body changes, but not when
    the group is moved that it stands in."""
    shapes, out = [o for v in views for o in v.XSource + v.Source], []
    for o in shapes:
        if is_drawing_shape(o):
            shapes += o.Base
            if o not in out and is_old(o):
                out.append(o)
    return out


def _common(shape, tool):
    """shape.common(tool), part by part: where two parts of an assembly run into each other (a pin pressed into its hole) the
    common of all of them in one go is empty."""
    import Part
    kids = shape.childShapes() if shape.ShapeType == "Compound" else []
    if len(kids) == 1 and kids[0].ShapeType == "Compound":          # (an assembly that holds one subassembly)
        return _common(kids[0], tool)
    if len(kids) < 2:
        return shape.common(tool)
    found = [_common(k, tool) for k in kids if k.BoundBox.intersect(tool.BoundBox)]
    return Part.makeCompound([k for k in found if k.Vertexes])


class DrawingShape:
    """A shape the drawing makes from the model, kept up to date with it: a Removed Section's slice, or the model
    with a Broken-out Section's pocket taken out."""

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        props = (("App::PropertyXLinkList", "Base", "the model"), ("App::PropertyString", "Kind", "Slice or BrokenOut"),
                 ("App::PropertyVector", "Origin", "plane point"), ("App::PropertyVector", "Normal", "plane normal"),
                 ("App::PropertyVector", "AxisU", "view X"), ("App::PropertyVector", "AxisV", "view Y"),
                 ("App::PropertyFloatList", "Rect", "u0 v0 u1 v1 about Origin"),
                 ("App::PropertyFloat", "Depth", "broken-out depth"),
                 ("App::PropertyVectorList", "Profile", "closed sketch (u v about Origin) instead of Rect"),
                 ("App::PropertyStringList", "Names", "Section Scope: the components left out (ScopeOut: the only "
                                                      "ones kept)"),
                 ("App::PropertyStringList", "Hidden", "Broken-out Section Scope: excluded components not drawn"),
                 ("App::PropertyBool", "Placed", "made where the model's groups place it (off: a drawing before 0.6.0)"))
        for kind, name, tip in props:
            if not hasattr(obj, name):
                obj.addProperty(kind, name, "FreeCAD", tip)

    def onDocumentRestored(self, obj):
        self.setup(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None

    def execute(self, obj):
        import Part

        def give(shape):
            """In a rebuild FreeCAD puts an object's shape at the object's own Placement."""
            obj.Placement, obj.Shape = shape.Placement, shape
        drawcut._keep(obj, MADE_OF, made_of(obj), "the model it was made from")
        shapes = []
        names = set(getattr(obj, "Names", []) or [])
        kept = []                  # Broken-out Section Scope: the excluded components, drawn whole
        if names or obj.Kind in ("ScopeIn", "ScopeOut"):
            # Section Scope: the model by component, the excluded ones left out (or, for ScopeOut, kept alone)
            keep_out = obj.Kind == "ScopeOut"
            hidden = set(getattr(obj, "Hidden", []) or [])
            for c in components(obj.Base or [], obj.Placed):
                if (c["name"] in names) == keep_out:
                    shapes.append(c["shape"])
                elif obj.Kind == "BrokenOut" and c["name"] not in hidden:
                    kept.append(c["shape"])
        else:
            from . import drawpartcfg, drawviewbodies
            for o in drawviewbodies.as_shown(obj.Base or []):
                try:
                    shape = (placed_shape(o) if obj.Placed else o.Shape).copy()
                    shapes += shape.childShapes() if drawpartcfg.is_config_shape(o) else [shape]    # (one by one, as the part's bodies)
                except Exception as _fw_err:
                    _fw_log("drawviews.py:3194", _fw_err)
        shapes = [x for x in shapes if not x.isNull()]
        if not shapes:
            give(Part.makeCompound(kept) if kept else Part.Shape())
            return
        if obj.Kind in ("ScopeIn", "ScopeOut"):
            give(shapes[0] if len(shapes) == 1 else Part.makeCompound(shapes))
            return
        if obj.Kind == "Solids":
            # Section View > Surface Bodies off: the surface bodies left out of the section
            solids = [so for sh in shapes for so in sh.Solids]
            give(Part.makeCompound(solids) if solids else Part.Shape())
            return
        if obj.Kind == "Reach":
            give(Part.makeCompound(shapes + [drawcutends.speck(obj.Origin, D._unit(obj.AxisU), shapes)]))
            return
        try:
            whole = shapes[0] if len(shapes) == 1 else shapes[0].fuse(shapes[1:])
        except Exception:
            whole = Part.makeCompound(shapes)         # a solid with surface bodies need not fuse
        L = max(10.0, whole.BoundBox.DiagonalLength) * 2.0
        n = D._unit(obj.Normal)
        a, b = D._unit(obj.AxisU), D._unit(obj.AxisV)
        m = App.Matrix(a.x, b.x, n.x, 0, a.y, b.y, n.y, 0, a.z, b.z, n.z, 0, 0, 0, 0, 1)
        rot = App.Rotation(m)
        if obj.Kind == "Mirror":
            # Mirror view: the model mirrored in the plane through Origin square to Normal
            whole = whole.mirror(obj.Origin, n)
            if not obj.Placed:                          # as before 0.5.5: its view's marks were made for that
                whole.Placement = App.Placement()
            give(whole)
            return
        if obj.Kind == "Partial":
            # Partial section: only the material across from the cutting line's own length (Rect u0 u1 along AxisU)
            u0, u1 = sorted(list(obj.Rect)[:2])
            box = Part.makeBox(max(0.01, u1 - u0), 2 * L, 2 * L)
            box.Placement = App.Placement(obj.Origin + rot.multVec(V(u0, -L, -L)), rot)
            give(_common(whole, box))
            return
        if obj.Kind == "Depth":
            # Section Depth: only the material from the cut plane back by Depth (Normal looks at the viewer)
            # TechDraw takes away what lies towards the viewer: keep the cut plane (a sliver past it) back by Depth
            d = max(0.01, obj.Depth)
            if obj.Profile:                           # an aligned or offset section: behind each leg of its line
                line = list(obj.Profile), D._unit(obj.AxisU), D._unit(obj.Normal)
                aligned = "Aligned" in obj.PropertiesList
                give(drawcutends.as_large(_common(whole, drawcutends.within(*line, d, shapes, aligned)), *line, shapes, aligned))
                return
            box = Part.makeBox(2 * L, 2 * L, d + 0.05)
            box.Placement = App.Placement(obj.Origin + rot.multVec(V(-L, -L, -d)), rot)
            give(_common(whole, box))
            return
        if obj.Kind == "Cut":
            # a broken section view: the model as its section cuts it (the side away from Normal kept)
            box = Part.makeBox(2 * L, 2 * L, 2 * L)
            box.Placement = App.Placement(obj.Origin + rot.multVec(V(-L, -L, -2 * L)), rot)
            give(_common(whole, box))
            return
        if obj.Kind == "Slice":
            t = 0.02
            box = Part.makeBox(2 * L, 2 * L, t)
            box.Placement = App.Placement(obj.Origin + rot.multVec(V(-L, -L, -t / 2)), rot)
            give(_common(whole, box))
        elif obj.Kind == "Half":
            # a half section: the quarter towards the viewer on the cut side taken out back to the plane at Origin
            u0, v0, u1, v1 = list(obj.Rect)[:4]
            front = max(n.dot(v.Point - obj.Origin) for v in whole.Vertexes) + 0.01
            box = Part.makeBox(abs(u1 - u0), abs(v1 - v0), front)
            box.Placement = App.Placement(obj.Origin + rot.multVec(V(min(u0, u1), min(v0, v1), 0)), rot)
            give(whole.cut(box))
        else:
            u0, v0, u1, v1 = list(obj.Rect)[:4]
            depth = max(0.01, obj.Depth)
            # from the front of the model (towards the viewer) back by depth
            from . import drawviewbodies
            front = max(n.dot(v.Point - obj.Origin) for v in drawviewbodies.points(obj.Base, whole, placed=obj.Placed)) + 0.01
            prof = list(getattr(obj, "Profile", []) or [])
            if len(prof) >= 3:
                wire = Part.makePolygon([V(q.x, q.y, 0) for q in prof] + [V(prof[0].x, prof[0].y, 0)])
                box = Part.Face(wire).extrude(V(0, 0, depth + 0.01))
            else:
                box = Part.makeBox(abs(u1 - u0), abs(v1 - v0), depth + 0.01)
                box.translate(V(min(u0, u1), min(v0, v1), 0))
            box.Placement = App.Placement(obj.Origin + rot.multVec(V(0, 0, front - depth)), rot).multiply(box.Placement)
            cut = whole.cut(box)
            give(Part.makeCompound([cut] + [k for k in kept if not k.isNull()]) if kept else cut)


MIRRORS = ("Horizontal", "Vertical")


def mirror_of(v):
    return getattr(v, "SWMirror", "") or ""


def across(mirrors, p):
    """The document's point p mirrored in the planes of these Mirror shapes, one after the other."""
    for m in mirrors:
        n = D._unit(m.Normal)
        p = p - n * (2 * n.dot(p - m.Origin))
    return p


def mirrors_of(v, over=None):
    """The Mirror shapes v shows its model through, the first one nearest the model. over: only those through which it
    shows this Broken-out Section."""
    out, todo = [], list(getattr(v, "Source", None) or [])
    while todo:
        o = todo.pop()
        if o is not over and is_drawing_shape(o):               # (its Proxy is not there yet while a drawing is opened)
            if o.Kind == "Mirror":
                out.insert(0, o)
            todo += list(o.Base or [])
    return out


def _mirror_on_top(v):
    """A view broken out after Mirror view breaks its mirrored model out. The same as the mirrored break-outs of the
    model, which Mirror view can turn or take off."""
    over, mirror = [], next(iter(v.Source or []), None)
    while mirror is not None and is_broken_out(mirror):
        over.append(mirror)
        mirror = next(iter(mirror.Base or []), None)
    if not over or getattr(mirror, "Kind", "") != "Mirror":
        return
    model, place = list(mirror.Base or []), App.Placement()
    if not mirror.Placed and len(model) == 1:                   # drawn without the body's place until now
        place = model[0].Shape.Placement
        _move_anchors(v, place.multVec)
    if mirror in list(getattr(v, "SWOriginalSource", []) or []):
        v.SWOriginalSource = model
    over[-1].Base = model
    for bo in reversed(over):
        su, sv = (-1 if abs(D._unit(mirror.Normal).dot(D._unit(a))) > 0.5 else 1 for a in (bo.AxisU, bo.AxisV))
        bo.Origin = across([mirror], place.multVec(bo.Origin))
        bo.Rect = [k * r for k, r in zip((su, sv) * 2, bo.Rect)]
        bo.Profile = [V(q.x * su, q.y * sv, 0) for q in bo.Profile]
        bo.recompute()
    mirror.Base = over[:1]
    mirror.recompute()
    v.Source = [mirror]


def set_mirror(v, how):
    """Mirror view: how "Horizontal" (left to right) or "Vertical" (top to bottom), "" for none. The view shows a
    mirrored copy of its model that follows it (a drawing shape), in place of the model."""
    doc = v.Document
    cur = mirror_of(v)
    if cur == (how or ""):
        return
    _mirror_on_top(v)
    old = next((o for o in list(getattr(v, "Source", []) or []) if getattr(o, "Kind", "") == "Mirror"), None)
    model = list(old.Base) if old is not None else source_shapes(v)
    new = None
    if "SWMirror" not in v.PropertiesList:
        v.addProperty("App::PropertyString", "SWMirror", "FreeCAD", "Mirror view")
    v.SWMirror = how or ""
    if how:
        d, x, y = D.view_frame(v)
        bb = None
        for o in model:
            try:
                b = placed_shape(o).BoundBox
                bb = b if bb is None else bb.united(b)
            except Exception as _fw_err:
                _fw_log("drawviews.py:3301", _fw_err)
        centre = bb.Center if bb is not None else V(0, 0, 0)
        new = drawing_shape(doc, model, "Mirror", centre, x if how == "Horizontal" else y, x, y,
                            label="%s mirrored" % v.Label)
    if old is not None and not old.Placed and len(model) == 1:      # drawn without the places of the body and its group
        from . import drawannot
        body, above = model[0].Shape.Placement, drawannot._above(model[0])
        _move_anchors(v, lambda p: across([old], above.multVec(across([old], body.multVec(p)))))
    draw_instead(v, [new] if new else [], () if new else model, [m for m in (old, new) if m is not None])
    if old is not None:
        doc.removeObject(old.Name)
    _mirror_marks(v, -1 if "Horizontal" in (cur, how) else 1, -1 if "Vertical" in (cur, how) else 1)
    # TechDraw skips a view's projection while its page is not kept updated (the PC's drawings: Update
    # View off), so the mirrored copy is projected with KeepUpdated on for this one recompute
    page = D.page_of(v)
    if page is None:
        page = next((p for p in v.InListRecursive if p.isDerivedFrom("TechDraw::DrawPage")), None)
    keep = getattr(page, "KeepUpdated", True) if page is not None else True
    try:
        if page is not None and not keep:
            page.KeepUpdated = True
        from . import tdclose
        doc.recompute()
        v.touch()
        tdclose.finish()
        v.recompute()
        doc.recompute()
    except Exception as _fw_err:
        _fw_log("drawviews.py:3325", _fw_err)
    finally:
        if page is not None and not keep:
            _keep_off_later(page, v)
    _reproject_when_idle(v)


def _mirror_arcs(v, flipped):
    """New arcs for a slot's center mark, a thread end on and the arcs drawn on the view: FreeCAD makes a full circle of an arc
    whose centre changes. A thread's keeps its open quarter at the upper right."""
    from . import drawannot as DA
    edges, names, arcs = dict(DA.edges(v)), cosmeticsafe.names(v), {}
    for tag, name in names.items():
        arc = edges.get(int(name[4:])) if name.startswith("Edge") else None
        if arc is None or type(arc.Curve).__name__ != "Circle" or arc.isClosed() or v.getCosmeticEdge(tag) is None:
            continue
        turns = (90.0, 360.0) if tag in getattr(v, "SWThreadLines", ()) else cosmeticsafe.arc_turns(v, arc, flipped)
        arcs[tag] = flipped(cosmeticsafe.flat(v, arc.Curve.Center)), turns
    return list(cosmeticsafe.new_arcs(v, arcs).values())


def _mirror_marks(v, sx, sy):
    """The view's center marks, centerlines, thread lines and all that is drawn on it go with its geometry, mirrored left to
    right (sx -1), top to bottom (sy -1) or both."""
    def flipped(p):
        return V(p.x * sx, p.y * sy, 0)
    arcs = _mirror_arcs(v, flipped)
    with cosmeticsafe.editing(v):
        for point in v.CosmeticVertexes:
            point.Point = flipped(point.Point)
        for tag in {line.Tag for line in v.CosmeticEdges}.difference(arcs):
            line = v.getCosmeticEdge(tag)
            if (line.Start - line.End).Length < 1e-9:           # a circle: both are its centre
                line.Center = flipped(line.Center)
            else:
                cosmeticsafe.set_ends(line, flipped(line.Start), flipped(line.End))
    cells = [row.split("|") for row in getattr(v, "SWCenterMarkAnchors", ())]
    if cells and sx != sy:
        for row in cells:
            row[6] = "%.6g" % (-float(row[6]) % 360.0)          # how far the mark is turned
        v.SWCenterMarkAnchors = ["|".join(row) for row in cells]


def _reproject_when_idle(v, tries=60):
    """TechDraw skips a view's projection while an earlier one is still running in the background (its execute
    returns at once when waiting for HLR, and the view shows as up to date with the old lines: PC views6, the
    mirrored copy right but the hole not moved). Once the view is idle the projection is run once more."""
    def waiting():
        try:
            from . import tdclose
            return bool(v.isWaitingForHlr()) if hasattr(v, "isWaitingForHlr") else tdclose._busy()
        except Exception:
            return False

    try:
        name, dname = v.Name, v.Document.Name
    except Exception:
        return

    def alive():
        """The view and its drawing still there (a drawing closed meanwhile: PC smwuser aborted in close())."""
        try:
            d = App.listDocuments().get(dname)
            return d is not None and d.getObject(name) is not None
        except Exception:
            return False

    def step(n=tries):
        if not alive():
            return
        if waiting() and n > 0:
            QtCore.QTimer.singleShot(250, lambda: step(n - 1))
            return
        try:
            # no worker runs, but its result can still wait, and taking it starts the next one (lines, then faces): a
            # section drawn again under that one crashes
            from . import drawnothingleft, tdclose
            tdclose.finish()
            v.touch()
            drawnothingleft.redraw(v)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: re-projecting %s: %s\n" % (getattr(v, "Name", "?"), error))
    QtCore.QTimer.singleShot(500, step)


def project_now(page, views, doc=None):
    """Recompute with the views projected even on a page that is not kept updated (Update View off): the page
    is kept updated for this, and turned back once the views are projected."""
    doc = doc or (views[0].Document if views else page.Document)
    keep = getattr(page, "KeepUpdated", True) if page is not None else True
    try:
        if page is not None and not keep:
            page.KeepUpdated = True
            for v in views:
                v.touch()
        doc.recompute()
    finally:
        if page is not None and not keep and views:
            _keep_off_later(page, views[-1])


def _keep_off_later(page, v, tries=60):
    """Turns the page's KeepUpdated off again once the view's lines are back. TechDraw projects in the
    background with the GUI up (the PC), and turning it off at once dropped the mirrored projection; on the PC
    isWaitingForHlr was still False at the first look (the projection had not started), so the page stays kept
    updated for at least 3 s and until the view has been idle for 3 looks in a row (15 s at most)."""
    idle = [0]
    try:
        names = (page.Document.Name, page.Name, v.Name)
    except Exception:
        return

    def alive():                # the drawing closed meanwhile: leave it alone
        try:
            d = App.listDocuments().get(names[0])
            return d is not None and d.getObject(names[1]) is not None and d.getObject(names[2]) is not None
        except Exception:
            return False

    def busy():
        try:
            if hasattr(v, "isWaitingForHlr") and v.isWaitingForHlr():
                return True
            return "Touched" in list(getattr(v, "State", []) or [])
        except Exception as _fw_err:
            _fw_log("drawviews.py:3391", _fw_err)
            return False

    def step(n=tries):
        if not alive():
            return
        idle[0] = 0 if busy() else idle[0] + 1
        if n > 0 and (tries - n < 12 or idle[0] < 3):
            QtCore.QTimer.singleShot(250, lambda: step(n - 1))
            return
        try:
            if not busy():
                page.KeepUpdated = False
            else:
                App.Console.PrintLog("FreeCAD: mirror view: page left kept updated (view still projecting)\n")
        except Exception as _fw_err:
            _fw_log("drawviews.py:3396", _fw_err)
    QtCore.QTimer.singleShot(250, step)


def set_section_depth(s, depth):
    """Section Depth: the section shows only what lies within depth (model mm) behind its cut plane; 0 or None
    shows all of it. TechDraw cuts its base view's model, so the section is cut from a hidden twin of the base
    view that shows only that slab; the cutting line is drawn on the real base view."""
    if "SWSectionDepth" not in s.PropertiesList:
        s.addProperty("App::PropertyFloat", "SWSectionDepth", "FreeCAD", "Section Depth (0: all)")
    s.SWSectionDepth = float(depth or 0.0)
    _rebuild_twin(s)


def section_scope(s):
    """(excluded component names, the excluded ones not drawn) of a section view."""
    return (list(getattr(s, "SWSectionScope", []) or []), list(getattr(s, "SWSectionScopeHidden", []) or []))


def set_section_scope(s, excluded, hidden=()):
    """SolidWorks' Section Scope (assembly section views): the excluded components are not cut; they are drawn
    whole in the section (those in hidden not at all, as Show excluded fasteners off). TechDraw cuts its base
    view's model, so the section is cut from a hidden twin of the base view without them, the excluded ones are
    drawn by an overlay view that follows the section, and the cutting line is drawn on the real base view."""
    for name, tip in (("SWSectionScope", "Section Scope: components excluded from the section"),
                      ("SWSectionScopeHidden", "excluded components not shown (Show excluded fasteners off)")):
        if name not in s.PropertiesList:
            s.addProperty("App::PropertyStringList", name, "FreeCAD", tip)
    s.SWSectionScope = list(excluded or [])
    s.SWSectionScopeHidden = [n for n in (hidden or ()) if n in (excluded or [])]
    _rebuild_twin(s)


def scope_overlay(s):
    page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None)
    for o in (list(page.Views) if page is not None else []):
        if getattr(o, "SWScopeOverlayOf", "") == s.Name:
            return o
    return None


def _cut_piece_centre(s, shape):
    """The model point that section s of shape is drawn around. Before FreeCAD 26.3 the box centre of what it keeps: the side of
    the plane away from the normal."""
    origin, normal = V(s.SectionOrigin), D._unit(V(s.SectionNormal))
    if has_own_middle(s) or shape.isNull():
        return origin
    import Part
    bb = shape.BoundBox
    L = max(10.0, bb.DiagonalLength) * 2.0
    n = D._unit(normal)
    a = D._unit(n.cross(V(0, 0, 1)) if abs(n.z) < 0.9 else n.cross(V(1, 0, 0)))
    b = n.cross(a)
    m = App.Matrix(a.x, b.x, n.x, 0, a.y, b.y, n.y, 0, a.z, b.z, n.z, 0, 0, 0, 0, 1)
    box = Part.makeBox(2 * L, 2 * L, L)
    box.Placement = App.Placement(V(origin) + App.Rotation(m).multVec(V(-L, -L, -L)), App.Rotation(m))
    try:
        piece = shape.common(box)
        if not piece.isNull() and piece.BoundBox.isValid():
            return piece.BoundBox.Center
    except Exception as _fw_err:
        _fw_log("drawviews.py:3454", _fw_err)
    return bb.Center


# SolidWorks: a section's cutting line can be moved after the section is made (drag it, or edit its sketch), and the
# section view follows. On: the cutting line's right-click menu has Move Cutting Line: click where the line goes, or
# type the Offset; the line keeps its direction, one undo step. Off: no way to move it, as before.
SECTION_LINE_MOVE = True


def section_real_base(s):
    """The view a section's cutting line is drawn on (not the hidden twin of Section Depth / Scope)."""
    b = getattr(s, "BaseView", None)
    name = getattr(b, "SWDepthTwinOf", "") if b is not None else ""
    return s.Document.getObject(name) if name else b


def section_line_movable(s):
    """True for a straight section (one plane): an aligned or stepped (complex) section keeps its own sketch."""
    return getattr(s, "TypeId", "") == "TechDraw::DrawViewSection" and section_real_base(s) is not None


def section_offset_of(s, p):
    """How far (model mm, along the section's normal) sheet point p lies from the cutting line."""
    base = section_real_base(s)
    n = D._unit(V(s.SectionNormal))
    return n.dot(to_model(base, p) - V(s.SectionOrigin))


def move_section_line(s, offset):
    """The section's cutting plane moved offset model mm along its normal; the section view (depth, scope, hatch)
    follows. The caller holds the undo step."""
    if not section_line_movable(s) or abs(offset) < 1e-9:
        return False
    n = D._unit(V(s.SectionNormal))
    s.SectionOrigin = V(s.SectionOrigin) + n * offset
    _rebuild_twin(s)
    return True


class MoveCuttingLinePanel(D._Panel):
    TITLE = "Cutting Line"
    PIXMAP = "TechDraw_SectionView"

    def build(self):
        self.say("Click where the cutting line goes, or type the Offset, then OK.")
        box, lay = D._group("Cutting Line", self.form)
        self.offset = QtWidgets.QDoubleSpinBox(box)
        self.offset.setObjectName("SWCuttingLineOffset")
        self.offset.setRange(-100000, 100000)
        self.offset.setSuffix("mm")
        self.offset.setPrefix("Offset: ")
        lay.addWidget(self.offset)
        self.lay.addWidget(box)
        self.section = None
        self.moved = 0.0

    def start(self, s):
        self.section = s
        self.offset.valueChanged.connect(self.typed)

    def typed(self, value):
        if self.section is not None and move_section_line(self.section, value - self.moved):
            self.moved = value

    def sheet_click(self, p):
        if self.section is None:
            return False
        d = section_offset_of(self.section, p)
        if move_section_line(self.section, d):
            self.moved += d
            self.offset.blockSignals(True)
            self.offset.setValue(self.moved)
            self.offset.blockSignals(False)
        QtCore.QTimer.singleShot(0, self.accept)
        return True


def move_cutting_line(s):
    """Right-click a cutting line > Move Cutting Line (SECTION_LINE_MOVE)."""
    if not SECTION_LINE_MOVE or not section_line_movable(s):
        return None
    base = section_real_base(s)
    page = next((p for p in base.InList if p.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = MoveCuttingLinePanel(page)
    pn.start(s)
    D._show(pn)
    return pn


def overlay_sig(s):
    """What the place of section s's excluded components depends on."""
    return drawcut.signature(scope_overlay(s).Source, s.SectionOrigin, s.Direction, s.XDirection)


def place_scope_overlay(s):
    """The components that section s leaves out, on their place beside those it cuts, whatever the section's place, turn and
    scale."""
    ov, k = scope_overlay(s), view_scale(s)
    _d, x, y = D.view_frame(s)
    off = model_centre(ov) - _cut_piece_centre(s, s.BaseView.Source[0].Shape)
    drawcut.tie(ov, s, off.dot(x) * k, off.dot(y) * k, scaled=True)
    drawcut._keep(ov, drawcut.DRAWN_FOR, overlay_sig(s), "what it was drawn for")
    return ov


def cutting_lines_of(s):
    """The cutting line that FreeWorks draws for a section cut from a hidden twin of its base view."""
    page = D.page_of(s)
    return [o for o in (page.Views if page is not None else []) if getattr(o, "SWDepthLineOf", "") == s.Name]


def cutting_line_sig(s):
    real = _cut_view(s)
    more = ()
    if is_broken_view(real):
        from . import drawbrokenlines
        more = drawbrokenlines.Place(real).plan.steps, float(real.Rotation)
    if s.TypeId == "TechDraw::DrawComplexSection" and s.CuttingToolWireObject is not None and not drawcutends.old_depths(s):
        more += tuple(drawcutends.corners(s.CuttingToolWireObject))
    return drawcut.signature(source_shapes(real), placed_centre(real), s.SectionOrigin, s.SectionNormal, real.Direction,
                             real.XDirection, view_scale(real), s.SectionSymbol, *more)


def cutting_line(s):
    """That line on the real base view, where the section cuts the model as it is now."""
    from .drawannot import on_sheet
    real = _cut_view(s)
    if is_broken_view(real) or s.TypeId == "TechDraw::DrawComplexSection":
        from . import drawbrokenlines
        return drawbrokenlines.draw(D.page_of(s), s, real, cutting_lines_of(s), cutting_line_sig(s),
                                    {"SWDepthLineOf": ("App::PropertyString", s.Name, "its section view")})
    k, off, n = view_scale(real), V(s.SectionOrigin) - placed_centre(real), V(s.SectionNormal)
    _d, x, y = D.view_frame(real)
    nx, ny = n.dot(x), n.dot(y)
    L = math.hypot(nx, ny) or 1.0
    ux, uy = -ny / L, nx / L
    far = (off.dot(x) * nx + off.dot(y) * ny) / L * k       # of the line from the view's centre, which its middle is next to
    a, b, c, e = view_box(real)
    half = math.hypot(c - a, e - b) / 2 + 3
    body = ('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="0.5" '
            'stroke-dasharray="8 1.5 1.5 1.5"/>' % (-ux * half, uy * half, ux * half, -uy * half))
    for sg in (1, -1):
        body += ('<text x="%g" y="%g" font-family="osifont, Arial" font-size="5" text-anchor="middle">%s</text>'
                 % (sg * ux * (half + 3), -sg * uy * (half + 3), s.SectionSymbol))
    again = drawcut.Redraw(D.page_of(s), cutting_lines_of(s), cutting_line_sig(s))
    again.put("SectionLine", body, half + 6, on_sheet(real, (nx / L * far, ny / L * far)), "Section Line %s-%s" % (
        s.SectionSymbol, s.SectionSymbol), "SectionLine", {"SWDepthLineOf": ("App::PropertyString", s.Name, "its section view")},
        real, tied=True)
    return again.done()


def _rebuild_twin(s):
    """The hidden twin base view a section is cut from (Section Depth, Section Scope), its cutting line on the
    real base view and the Section Scope overlay: made again from the section's settings."""
    from . import drawannot as DA
    doc = s.Document
    page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None)
    twin = s.BaseView if getattr(s.BaseView, "SWDepthTwinOf", "") else None
    real = doc.getObject(twin.SWDepthTwinOf) if twin is not None else s.BaseView
    if twin is not None:
        s.BaseView = real
        olds, todo = [], [o for o in list(twin.Source)]
        while todo:                               # the chain of drawing shapes the twin shows (Depth, Partial...)
            o = todo.pop()
            if getattr(o, "Kind", "") in ("Depth", "ScopeIn", "Partial", "Solids", "Reach") and o not in olds:
                olds.append(o)
                todo += [b for b in (getattr(o, "Base", None) or [])]
        twin.Source = []
        doc.removeObject(twin.Name)
        for o in olds:
            try:
                o.Base = []
            except Exception as _fw_err:
                _fw_log("drawviews.py:3480", _fw_err)
        for o in olds:
            doc.removeObject(o.Name)
    if page is not None:
        for o in list(page.Views):
            if getattr(o, "SWDepthLineOf", "") == s.Name:
                doc.removeObject(o.Name)
        ov = scope_overlay(s)
        if ov is not None:
            olds = [o for o in list(ov.Source) if getattr(o, "Kind", "") == "ScopeOut"]
            ov.Source = []
            doc.removeObject(ov.Name)
            for o in olds:
                doc.removeObject(o.Name)
    depth = float(getattr(s, "SWSectionDepth", 0.0) or 0.0)
    excluded, hidden = section_scope(s)
    span = list(getattr(s, "SWPartialSpan", []) or [])
    partial = bool(getattr(s, "SWPartialSection", False)) and len(span) == 2
    solids_only = not bool(getattr(s, "SWDisplaySurfaceBodies", True))
    reach = real is not None and drawcutends.out_of_reach(s)
    if not depth and real is not None and drawcutends.shows_front(s):
        depth = 2 * drawcutends._size([c["shape"] for c in components(source_shapes(real))])     # all that is behind the line
    if (not depth and not excluded and not partial and not solids_only and not reach) or real is None or page is None:
        project_now(page, [s], doc) if page is not None else doc.recompute()
        auto_hatch(s)
        return
    n = D._unit(V(s.SectionNormal))
    d, x, y = D.view_frame(s)
    model = source_shapes(real)
    m = None
    if depth:
        m = drawing_shape(doc, model, "Depth", V(s.SectionOrigin), n, x, y, depth=depth,
                          label="%s depth" % s.Label)
        if getattr(s, "CuttingToolWireObject", None) is not None:
            m.AxisU, m.Profile = V(real.Direction), drawcutends.corners(s.CuttingToolWireObject)
            if s.ProjectionStrategy != "Offset":
                m.addProperty("App::PropertyBool", "Aligned", "FreeCAD", "its section shows each leg of the line square on")
            m.recompute()
        if excluded:
            m.Names = excluded
            m.recompute()
    elif excluded:
        m = drawing_shape(doc, model, "ScopeIn", V(s.SectionOrigin), n, x, y, label="%s scope" % s.Label)
        m.Names = excluded
        m.recompute()
    if solids_only:
        m = drawing_shape(doc, [m] if m is not None else model, "Solids", V(s.SectionOrigin), n, x, y,
                          label="%s solids" % s.Label)
    if partial:
        along = D._unit(V(s.SWPartialAxis)) if "SWPartialAxis" in s.PropertiesList else x
        side = D._unit(n.cross(along))
        m = drawing_shape(doc, [m] if m is not None else model, "Partial", V(s.SectionOrigin), n, along, side,
                          rect=span, label="%s partial" % s.Label)
    if reach:
        up = D._unit(V(real.Direction))
        m = drawing_shape(doc, [m] if m is not None else model, "Reach", drawcutends.speck_at(s), n, up, n.cross(up),
                          label="%s reach" % s.Label)
    tw = doc.addObject("TechDraw::DrawViewPart", "SectionDepthBase")
    page.addView(tw)
    tw.Source = [m]
    tw.Direction, tw.XDirection = real.Direction, real.XDirection
    tw.ScaleType = "Custom"
    tw.Scale = view_scale(real)
    tw.X, tw.Y = real.X, real.Y
    tw.addProperty("App::PropertyString", "SWDepthTwinOf", "FreeCAD", "the base view this hidden twin stands for")
    tw.SWDepthTwinOf = real.Name
    try:
        tw.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:3537", _fw_err)
    s.BaseView = tw
    drawcutends.refit(s)
    # the excluded components, whole, where the section draws the model
    shown = [c for c in excluded if c not in hidden]
    if excluded and shown:
        try:
            out = drawing_shape(doc, model, "ScopeOut", V(s.SectionOrigin), n, x, y,
                                label="%s excluded" % s.Label)
            out.Names = shown
            out.recompute()
            if not out.Shape.isNull():
                from . import newdoc
                newdoc._serial_projections()
                ov = doc.addObject("TechDraw::DrawViewPart", "SectionScopeView")
                page.addView(ov)
                ov.Source = [out]
                ov.Direction, ov.XDirection = V(s.Direction), V(s.XDirection)
                ov.ScaleType = "Custom"
                ov.Scale = float(s.Scale)
                ov.Label = "%s excluded components" % s.Label
                ov.addProperty("App::PropertyString", "SWScopeOverlayOf", "FreeCAD", "its section view")
                ov.SWScopeOverlayOf = s.Name
                try:
                    D.set_display_style(ov, getattr(s, "SWDisplayStyle", "") or "Hidden Lines Removed")
                except Exception as _fw_err:
                    _fw_log("drawviews.py:3562", _fw_err)
                place_scope_overlay(s)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: section scope: %s\n" % error)
    # the cutting line on the real base view
    try:
        cutting_line(s)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: section depth line: %s\n" % error)
    project_now(page, [tw, s], doc)       # the twin and the section, also on a page with Update View off
    auto_hatch(s)
    try:
        real.ViewObject.requestPaint()      # without the cutting line that FreeCAD drew there itself
    except Exception as _fw_err:
        _fw_log("drawviews.py:the view's own cutting line", _fw_err)


# SolidWorks' Auto hatching: each component's cut faces hatched its own way (45°, 135°, then closer lines)
AUTO_HATCH_STEPS = ((45.0, 1.0), (135.0, 1.0), (45.0, 0.5), (135.0, 0.5), (45.0, 0.25), (135.0, 0.25),
                    (45.0, 2.0), (135.0, 2.0))
AUTO_HATCH_GAP = 2.5          # mm between hatch lines on the sheet at step scale 1


def auto_hatch_of(s):
    page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None)
    return [o for o in (list(page.Views) if page is not None else []) if getattr(o, "SWAutoHatchOf", "") == s.Name]


def set_auto_hatch(s, on):
    if "SWAutoHatch" not in s.PropertiesList:
        s.addProperty("App::PropertyBool", "SWAutoHatch", "FreeCAD", "Auto hatching (per component)")
    s.SWAutoHatch = bool(on)
    auto_hatch(s)


def _cut_faces(shape, origin, n):
    """The faces a section cuts out of shape: on the cut plane, of the part it keeps."""
    import Part
    bb = shape.BoundBox
    L = max(10.0, bb.DiagonalLength) * 2.0
    origin = V(origin) + (bb.Center - V(origin)).projectToPlane(V(), n)     # beside the part: it may be small and far away
    a = D._unit(n.cross(V(0, 0, 1)) if abs(n.z) < 0.9 else n.cross(V(1, 0, 0)))
    b = n.cross(a)
    m = App.Matrix(a.x, b.x, n.x, 0, a.y, b.y, n.y, 0, a.z, b.z, n.z, 0, 0, 0, 0, 1)
    box = Part.makeBox(2 * L, 2 * L, L)
    box.Placement = App.Placement(V(origin) + App.Rotation(m).multVec(V(-L, -L, -L)), App.Rotation(m))
    try:
        piece = shape.common(box)
    except Exception:
        return []
    out = []
    for f in piece.Faces:
        try:
            if type(f.Surface).__name__ != "Plane":
                continue
            if abs(abs(D._unit(f.Surface.Axis).dot(n)) - 1.0) > 1e-6:
                continue
            if abs((f.Vertexes[0].Point - V(origin)).dot(n)) > 1e-4:
                continue
            out.append(f)
        except Exception as _fw_err:
            _fw_log("drawviews.py:3643", _fw_err)
    return out


def hatch_segments(polys, angle, gap, shift=0.0):
    """Hatch lines at angle (degrees), gap apart (moved on by shift gaps), cut to the area inside polys (even-odd):
    [((x0, y0), (x1, y1))]."""
    a = math.radians(angle)
    ux, uy = math.cos(a), math.sin(a)
    nx, ny = -uy, ux
    edges = []
    for pts in polys:
        for i in range(len(pts)):
            p, q = pts[i], pts[(i + 1) % len(pts)]
            if p != q:
                edges.append((p, q))
    if not edges:
        return []
    offs = [p[0] * nx + p[1] * ny for e in edges for p in e]
    lo, hi = min(offs), max(offs)
    out = []
    j = math.floor(lo / gap)
    while j * gap <= hi:
        o = (j + shift) * gap + gap * 1e-3
        ts = []
        for p, q in edges:
            dp, dq = p[0] * nx + p[1] * ny - o, q[0] * nx + q[1] * ny - o
            if (dp < 0) != (dq < 0):
                t = dp / (dp - dq)
                x, y = p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t
                ts.append(x * ux + y * uy)
        ts.sort()
        for t0, t1 in zip(ts[0::2], ts[1::2]):
            out.append(((nx * o + ux * t0, ny * o + uy * t0), (nx * o + ux * t1, ny * o + uy * t1)))
        j += 1
    return out


def _keep_hatch_off(dname, name):
    try:
        s = App.getDocument(dname).getObject(name)
    except Exception:
        return
    if s is not None and getattr(s, "SWAutoHatch", False) and s.CutSurfaceDisplay != "Hide":
        if not getattr(s, "SWCutSurfaceBefore", ""):
            s.SWCutSurfaceBefore = s.CutSurfaceDisplay
        s.CutSurfaceDisplay = "Hide"
        s.Document.recompute()


# SolidWorks' Emphasize outline thickens only the outline of the section's cut faces. FreeWorks thickened every
# line of the view (LineWidth x 1.8). With EMPHASIZE_CUT_OUTLINE on, the view keeps its line width and the cut
# faces' outlines are drawn thick over it (one sheet symbol per section, following the section like Auto hatching's).
EMPHASIZE_CUT_OUTLINE = True
EMPHASIZE_WIDTH = 0.7          # sheet mm (SolidWorks draws it about twice the visible line)


def emphasis_of(s):
    doc = s.Document
    return [o for o in doc.Objects if getattr(o, "SWEmphasisOf", "") == s.Name]


def face_rings(f):
    """The points along each wire of a cut face, edge by edge. A plane that just touches a hole can leave a wire in the face
    that goes round nothing (one inner edge): it has no ring, and FreeCAD crashed when asked for that whole wire's points."""
    from .drawannot import _wire_points
    return [ring for ring in (_wire_points(w) for w in f.Wires) if len(ring) > 2]


def cut_outline_paths(faces, centre, vx, vy, k):
    """[[(x, y)]] of the cut faces' wires in the section's sheet coordinates (from centre, scale k, y up)."""
    out = []
    for f in faces:
        for ring in face_rings(f):
            out.append([((q - centre).dot(vx) * k, (q - centre).dot(vy) * k) for q in ring])
    return out


def emphasize_cut_outline(s):
    """The thick outline of section s's cut faces (SWEmphasizeOutline on), else none. Returns the symbol or None."""
    doc = s.Document
    page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None)
    again = drawcut.Redraw(page, emphasis_of(s), auto_hatch_sig(s))
    if bool(getattr(s, "SWEmphasizeOutline", False)):
        _emphasis_symbol(s, again)
    return (again.done() or [None])[0]


def _cut_frame(s):
    """(components, origin, normal, centre, x, y) of the cut section s shows: what is cut, the cutting plane and TechDraw's
    centre and axes for the piece it keeps, before the view is turned. None when nothing is cut. The components of an offset or
    aligned section have their cut faces with them, as the view draws them."""
    import Part
    if drawunfold.applies(s):
        comps = drawunfold.cut(s)
        return (comps, V(), V(0, 0, 1), V(), V(1, 0, 0), V(0, 1, 0)) if comps else None
    twin = s.BaseView if getattr(s.BaseView, "SWDepthTwinOf", "") else None
    real = _cut_view(s)
    if real is None:
        return None
    excluded = set(section_scope(s)[0])
    comps = [c for c in components(source_shapes(real)) if c["name"] not in excluded]
    if not comps:
        return None
    origin, n = V(s.SectionOrigin), D._unit(V(s.SectionNormal))
    whole = twin.Source[0].Shape if twin is not None and twin.Source else Part.makeCompound([c["shape"] for c in comps])
    vd, vx = D._unit(V(s.Direction)), D._unit(V(s.XDirection))
    return comps, origin, n, _cut_piece_centre(s, whole), vx, vd.cross(vx)


def _faces_cut(component, origin, n):
    return component["faces"] if "faces" in component else _cut_faces(component["shape"], origin, n)


def _cut_view(s):
    """The view section s cuts (not the hidden twin that stands for it when the section has a depth)."""
    b = s.BaseView
    return s.Document.getObject(b.SWDepthTwinOf) if getattr(b, "SWDepthTwinOf", "") else b


def _emphasis_symbol(s, again):
    frame = _cut_frame(s)
    if frame is None:
        return
    comps, origin, n, centre, vx, vy = frame
    k = float(s.Scale)
    faces = []
    for c in comps:
        faces += _faces_cut(c, origin, n)
    paths = cut_outline_paths(faces, centre, vx, vy, k)
    if not paths:
        return
    xs = [p[0] for q in paths for p in q]
    ys = [p[1] for q in paths for p in q]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    R = max(max(xs) - min(xs), max(ys) - min(ys)) / 2 * 1.5 + 1
    body = ('<path d="%s" stroke="#000" stroke-width="%g" stroke-linejoin="round" fill="none"/>' % (" ".join(
        "M" + " L".join("%g %g" % (x - cx, -(y - cy)) for x, y in q) + " Z" for q in paths), EMPHASIZE_WIDTH))
    from .drawannot import on_sheet
    again.put("Emphasis", body, R, on_sheet(s, (cx, cy)), "%s outline" % s.Label, "EmphasizeOutline",
              {"SWEmphasisOf": ("App::PropertyString", s.Name, "its section view")}, s, tied=True)


_FAR = {}           # signature -> does the cut pass a small component far from the section's middle?


def with_far(sig, cut):
    """sig, marked where a hatch drawn before had left out (or cut short) a small component far from the middle of the section:
    a drawing saved then is hatched again. cut(): (components, a point of the plane, its normal, ...) or None."""
    if sig not in _FAR:
        if len(_FAR) > 2000:
            _FAR.clear()
        frame, _FAR[sig] = cut(), False
        for c in frame[0] if frame is not None else []:
            if "faces" in c:            # an unfolded section: made leg by leg
                continue
            box = c["shape"].BoundBox
            if (box.Center - frame[1]).Length > 1.4 * max(10.0, box.DiagonalLength):
                _FAR[sig] = True
                break
    return sig + "+" if _FAR[sig] else sig


def auto_hatch_sig(s):
    """What Auto hatching's and Emphasize outline's lines on section s are drawn for."""
    real = _cut_view(s)
    legs = [drawunfold.signature(s), bool(getattr(s, "SWAutoHatch", False)), *drawunfold.hatch_look(s)] \
        if drawunfold.applies(s) else []
    from .asmdrawing import view_models
    return with_far(drawcut.signature(
        view_models(source_shapes(real)) if real is not None else [], s.SectionOrigin, s.SectionNormal, s.Direction, s.XDirection, s.Scale,
        section_scope(s), getattr(s, "SWSectionDepth", 0.0), bool(getattr(s, "SWAutoHatchRandom", False)), *legs), lambda: _cut_frame(s))


def auto_hatch(s):
    """Auto hatching on a section: the section's own hatch is turned off and each cut component gets a hatch of
    its own (by component order: 45°, 135°, then closer lines), drawn on the sheet where TechDraw draws the cut
    and following the section (X/Y expressions). Off: the section's own hatch again (in an offset or aligned section that
    is drawn the same way, drawunfold)."""
    doc = s.Document
    if EMPHASIZE_CUT_OUTLINE and getattr(s, "SWEmphasizeOutline", False):
        try:
            emphasize_cut_outline(s)          # the cut moved or changed: its outline with it
        except Exception as error:
            App.Console.PrintLog("FreeCAD: Emphasize outline: %s\n" % error)
    page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None)
    again = drawcut.Redraw(page, auto_hatch_of(s), auto_hatch_sig(s))
    if not getattr(s, "SWAutoHatch", False) and not drawunfold.hatches(s):
        again.done()
        before = getattr(s, "SWCutSurfaceBefore", "")
        if before and s.CutSurfaceDisplay != before:
            s.CutSurfaceDisplay = before
        return []
    _auto_hatch_symbols(s, again)
    made = again.done()
    for dt in details_of(s):
        detail_hatch(dt)
    doc.recompute()
    return made


def _auto_hatch_symbols(s, again):
    frame = _cut_frame(s)
    if frame is None:
        return
    comps, origin, n, centre, vx, vy = frame
    k = float(s.Scale)
    joined = not getattr(s, "SWAutoHatch", False)           # the section's own hatch, in one piece over all legs
    if "SWCutSurfaceBefore" not in s.PropertiesList:
        s.addProperty("App::PropertyString", "SWCutSurfaceBefore", "FreeCAD", "the hatch before Auto hatching")
    if s.CutSurfaceDisplay != "Hide":
        s.SWCutSurfaceBefore = s.CutSurfaceDisplay
        s.CutSurfaceDisplay = "Hide"
    # a new section gets System Options' Area Hatch/Fill just after it is made: the section's own hatch stays off
    QtCore.QTimer.singleShot(60, lambda n=s.Name, d=s.Document.Name: _keep_hatch_off(d, n))
    from .drawannot import on_sheet
    for i, c in enumerate(comps):
        faces = _faces_cut(c, origin, n)
        if not faces:
            continue
        angle, step = _auto_hatch_step(s, i, c)
        polys, xs, ys = [], [], []
        for f in faces:
            for ring in face_rings(f):
                pts = [((q - centre).dot(vx) * k, (q - centre).dot(vy) * k) for q in ring]
                xs += [p[0] for p in pts]
                ys += [p[1] for p in pts]
                polys.append(pts)
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        R = max(max(xs) - min(xs), max(ys) - min(ys)) / 2 * 1.5 + 1
        gap, width = AUTO_HATCH_GAP * step, 0.18
        if joined:
            _pattern, gap, angle = iso_hatch_style(s)
            width = drawunfold.width(s)
        segs = drawunfold.strokes(s, polys) if joined else hatch_segments(polys, angle, gap)
        # SVG Tiny (TechDraw's symbols) has no clipPath: the lines are cut to the faces here (y down in SVG)
        body = ('<path d="%s" stroke="#000" stroke-width="%g" fill="none"/>' % (" ".join(
            "M%g %g L%g %g" % (p0[0] - cx, -(p0[1] - cy), p1[0] - cx, -(p1[1] - cy)) for p0, p1 in segs), width))
        again.put("AutoHatch", body, R, on_sheet(s, (cx, cy)), "%s hatch %s" % (s.Label, c["label"]),
                  "AutoHatch", _auto_hatch_props(s, c, angle, gap), s, tied=True)


def _auto_hatch_step(s, i, component):
    """(angle, spacing in AUTO_HATCH_GAP) of the i-th component's own hatch."""
    angle, step = AUTO_HATCH_STEPS[i % len(AUTO_HATCH_STEPS)]
    if bool(getattr(s, "SWAutoHatchRandom", False)):
        import random                         # Randomize scale: each component's lines a little closer or wider
        step *= random.Random(component["label"]).uniform(0.6, 1.6)
    return angle, step


def _auto_hatch_props(view, component, angle, gap):
    return {"SWAutoHatchOf": ("App::PropertyString", view.Name, "its section view"),
            "SWAutoHatchComponent": ("App::PropertyString", component["name"], "the component it hatches"),
            "SWAutoHatchAngle": ("App::PropertyFloat", angle, "hatch angle"),
            "SWAutoHatchGap": ("App::PropertyFloat", gap, "hatch line spacing (sheet mm)")}


def details_of(s):
    return [o for o in s.InList if o.TypeId == "TechDraw::DrawViewDetail" and o.BaseView == s]


def detail_hatch_sig(dt):
    """What the hatch of detail view dt of a section is drawn for."""
    s = dt.BaseView
    return drawcut.signature([], auto_hatch_sig(s), bool(getattr(s, "SWAutoHatch", False)), list(iso_hatch_style(s)), s.Rotation,
                             dt.AnchorPoint, dt.Radius, dt.Scale, bool(getattr(dt, "SWScaleHatch", False)))


def detail_hatch(dt):
    """A detail view of a hatched section: its cut faces hatched as in the section, inside the detail circle (TechDraw's
    detail has no hatch). The lines are as far apart as in the section, or with Scale hatch pattern as the detail's scale
    makes them. Returns the symbols."""
    page = next((o for o in dt.InList if o.TypeId == "TechDraw::DrawPage"), None)
    again = drawcut.Redraw(page, auto_hatch_of(dt), detail_hatch_sig(dt))
    if page is not None and hatched(dt.BaseView):
        _detail_hatch_symbols(dt, dt.BaseView, again)
    return again.done()


def hatched(s):
    """True when section view s shows a hatch that FreeWorks can draw in its details."""
    return bool(getattr(s, "SWAutoHatch", False)) or iso_hatch_style(s)[0] is not None


def _detail_hatch_symbols(dt, s, again):
    import Part
    from . import drawannot as DA
    frame = _cut_frame(s)
    r, kd = float(getattr(dt.Radius, "Value", dt.Radius)), float(dt.Scale)
    if frame is None or r <= 0 or kd <= 0:
        return
    comps, origin, n, centre, vx, vy = frame
    # the detail circle's place counts as the turned section is shown, and the detail shows it turned
    a = math.radians(float(s.Rotation))
    vx, vy = vx * math.cos(a) - vy * math.sin(a), vx * math.sin(a) + vy * math.cos(a)
    at = V(centre) + vx * float(dt.AnchorPoint.x) + vy * float(dt.AnchorPoint.y)
    wider = kd / view_scale(s) if getattr(dt, "SWScaleHatch", False) else 1.0
    auto = bool(getattr(s, "SWAutoHatch", False))
    for i, c in enumerate(comps):
        size = max(10.0, c["shape"].BoundBox.DiagonalLength) * 4.0
        circle = Part.makeCylinder(r, size, V(at) - n * (size / 2.0), n)
        if auto:
            angle, step = _auto_hatch_step(s, i, c)
            pattern, spacing = ISO_HATCH_PATTERN, AUTO_HATCH_GAP * step
        else:
            pattern, spacing, angle = iso_hatch_style(s)
        for f in [g for face in _faces_cut(c, origin, n) for g in face.common(circle).Faces]:
            flat = Part.Face([Part.makePolygon([V((q - at).dot(vx), (q - at).dot(vy), 0) for q in ring + ring[:1]])
                              for ring in map(_open_ring, face_rings(f)) if len(ring) > 1], "Part::FaceMakerBullseye")
            body, R, where = DA.hatch_svg(flat, dt, spacing * wider, angle + float(s.Rotation), pattern)
            again.put("AutoHatch", body, R, where, "%s hatch %s" % (dt.Label, c["label"]), "AutoHatch",
                      _auto_hatch_props(dt, c, angle, spacing * wider), dt, tied=True)


def _open_ring(points):
    return points[:-1] if len(points) > 1 and (points[0] - points[-1]).Length < 1e-9 else points


def is_drawing_shape(o):
    return "AxisU" in o.PropertiesList and "Kind" in o.PropertiesList


def drawing_shape(doc, base_shapes, kind, origin, normal, u, v, rect=(), depth=0.0, label=""):
    from .asmdrawing import view_models     # of a view with hidden components or its own configuration: what the view shows
    o = doc.addObject("Part::FeaturePython", "FWDrawingShape")
    DrawingShape(o)
    o.Base = [drawn(s) for s in view_models(base_shapes)]
    o.Kind, o.Placed = kind, True
    o.Origin, o.Normal, o.AxisU, o.AxisV = origin, normal, u, v
    o.Rect = list(rect)
    o.Depth = depth
    o.Label = label or kind
    try:
        o.ViewObject.Proxy = 0
        o.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("drawviews.py:3781", _fw_err)
    o.recompute()
    return o


def make_removed_section(page, base, line, at, label=None):
    """Removed Section: the slice of base along the cutting line between two picked points, square to it."""
    doc = page.Document
    mid = ((line[0][0] + line[1][0]) / 2.0, (line[0][1] + line[1][1]) / 2.0)
    side = (at[0] - mid[0], at[1] - mid[1])
    nd, xdir, normal = section_frame(base, "Auxiliary", line, side, D.third_angle(page))
    label = label or take_label(page)
    origin = to_model(base, mid)
    up = D._unit(nd.cross(xdir))
    sl = drawing_shape(doc, source_shapes(base), "Slice", origin, nd, xdir, up, label="Removed Section %s" % label)
    from . import newdoc
    newdoc._serial_projections()
    v = doc.addObject("TechDraw::DrawViewPart", "RemovedSection")
    page.addView(v)
    v.Source = [sl]
    v.Direction, v.XDirection = nd, xdir
    v.ScaleType = "Custom"
    v.Scale = view_scale(base)
    v.X, v.Y = at
    v.Label = "Section View %s-%s" % (label, label)
    v.addProperty("App::PropertyString", "SectionSymbol", "FreeCAD", "Section label")
    v.SectionSymbol = label
    try:
        from . import drawhalfcut
        drawhalfcut.begin(v, base)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: removed section: %s\n" % error)
    doc.recompute()
    return v


class RemovedSectionPanel(D._Panel):
    """SolidWorks' Removed Section: an edge and its opposite edge; Cutting Line Placement Auto (the line runs
    square to the first edge at the click, across to the opposite edge) or Manual (the two clicks are the line's
    ends); then a click places the section."""
    TITLE = "Removed Section"
    PIXMAP = "TechDraw_SectionView"

    def build(self):
        self.say("Click on one edge of the view, then on the opposite edge, then click to place the section.")
        box, lay = D._group("Edges", self.form)
        self.edge1 = _PickEdit(box)
        self.edge1.setObjectName("SWRemovedEdge")
        self.edge1.pressed.connect(lambda: self.next_pick(0))
        self.edge1.setPlaceholderText("Edge")
        self.edge2 = _PickEdit(box)
        self.edge2.setObjectName("SWRemovedOppositeEdge")
        self.edge2.pressed.connect(lambda: self.next_pick(1))
        self.edge2.setPlaceholderText("Opposite edge")
        lay.addWidget(self.edge1)
        lay.addWidget(self.edge2)
        self.lay.addWidget(box)
        box, lay = D._group("Cutting Line Placement", self.form)
        row = QtWidgets.QHBoxLayout()
        self.auto = QtWidgets.QRadioButton("Auto", box)
        self.auto.setObjectName("SWRemovedAuto")
        self.manual = QtWidgets.QRadioButton("Manual", box)
        self.manual.setObjectName("SWRemovedManual")
        self.auto.setChecked(True)
        row.addWidget(self.auto)
        row.addWidget(self.manual)
        lay.addLayout(row)
        self.lay.addWidget(box)
        box, lay = D._group("Section View", self.form)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Label:", box))
        self.label = QtWidgets.QLineEdit(_peek_label(self.page), box)
        self.label.setObjectName("SWRemovedLabel")
        row.addWidget(self.label)
        lay.addLayout(row)
        self.lay.addWidget(box)
        self.points = []
        self.hits = []
        self.clicked = []               # where the edges were clicked (Auto moves points onto its line)
        self.base = None
        self.view = None

    def next_pick(self, n):
        """A click on box n: the next edge goes there. The first edge says which view it is, so the opposite one is
        picked after it again."""
        if self.view is not None or n >= len(self.hits):
            return
        self.points, self.hits = self.clicked[:n], self.hits[:n]
        self.edge2.setText("")
        if n == 0:
            self.edge1.setText("")
        self.say("Click on the opposite edge." if n else "Click on an edge of the view.")

    def _edge(self, v, p):
        from . import drawannot as DA
        k = view_scale(v)
        try:
            return DA.edge_at(v, to_geometry(v, p), 3.0 / k)
        except Exception:
            return None

    # ---- the cutting line and the new view in blue, as the pointer moves
    def sheet_move(self, p):
        drawplacing.removed(self, p)

    sheet_clicked = sheet_move

    def auto_line(self, opposite=None):
        """Auto: from the first click square to its edge, to where that line meets the opposite edge (sheet): the second one
        clicked, or opposite, the edge under the pointer."""
        import Part
        v = self.base
        (i1, e1), (i2, e2) = self.hits[0], opposite or self.hits[1]
        g1 = to_geometry(v, self.points[0])
        q = V(g1[0], g1[1], 0)
        try:
            prm = e1.Curve.parameter(q)
            t = e1.tangentAt(prm)
        except Exception:
            t = e1.Vertexes[-1].Point - e1.Vertexes[0].Point
        if t.Length < 1e-12:
            return None
        n = V(-t.y, t.x, 0)
        n.normalize()
        L = 1e4
        ray = Part.makeLine(q - n * L, q + n * L)
        try:
            dist, pts, _info = ray.distToShape(e2)
        except Exception:
            return None
        if dist > 1e-3 * max(1.0, e2.Length):
            return None
        b = pts[0][0]
        a = e1.Curve.value(prm) if hasattr(e1.Curve, "value") else q
        x0, y0 = D.view_position(v)
        k = view_scale(v)
        return (x0 + a.x * k, y0 + a.y * k), (x0 + b.x * k, y0 + b.y * k)

    def sheet_click(self, p):
        if self.view is not None:
            return False
        if not self.points:
            v = view_at(self.page, p)
            if v is None:
                self.say("Click on an edge inside a drawing view.")
                return True
            hit = self._edge(v, p)
            if hit is None and self.auto.isChecked():
                self.say("Click on an edge of the view.")
                return True
            self.base = v
            self.points = [p]
            self.clicked = [p]
            self.hits = [hit]
            self.edge1.setText("Edge%d of %s" % (hit[0], v.Label) if hit else "%s (%.1f, %.1f)" % (v.Label, p[0], p[1]))
            self.say("Click on the opposite edge.")
            return True
        if len(self.points) == 1:
            if math.hypot(p[0] - self.points[0][0], p[1] - self.points[0][1]) < 0.5:
                return True
            hit = self._edge(self.base, p)
            if self.auto.isChecked() and hit is None:
                self.say("Click on the opposite edge.")
                return True
            self.points.append(p)
            self.hits.append(hit)
            self.edge2.setText("Edge%d of %s" % (hit[0], self.base.Label) if hit else "(%.1f, %.1f)" % p)
            if self.auto.isChecked():
                line = self.auto_line()
                if line is None:
                    self.points, self.hits = self.points[:1], self.hits[:1]
                    self.edge2.setText("")
                    self.say("A line square to the first edge does not reach that edge. Click another opposite edge.")
                    return True
                self.points = list(line)
            self.say("Click to place the section.")
            return True
        label = self.label.text().strip() or None
        if label and label == _peek_label(self.page):
            label = None                      # the sheet's next letter: taken as usual
        self.view = make_removed_section(self.page, self.base, tuple(self.points), p, label)
        self.made.append(self.view)
        QtCore.QTimer.singleShot(0, self.accept)
        return True


def make_broken_out_profile(page, base, poly, depth):
    """Broken-out Section of a closed sketch: poly in view geometry."""
    return _break_out(page, base, poly, depth)


def _shape_swapped(view):
    try:
        from . import drawmaint
        drawmaint.shape_swapped(view)
    except Exception as _fw_err:
        _fw_log("drawviews.py:shape swapped", _fw_err)


def _move_anchors(v, to):
    """The points the view's center marks remember, each p now to(p)."""
    cells = [row.split("|") for row in getattr(v, "SWCenterMarkAnchors", ())]
    for row in cells:
        p = to(V(*[float(t) for t in row[1].split(",")]))
        row[1] = "%.9g,%.9g,%.9g" % (p.x, p.y, p.z)
    if cells:
        v.SWCenterMarkAnchors = ["|".join(row) for row in cells]


def draw_instead(v, made=(), model=(), mirrors=()):
    """v draws these shapes made for the drawing, or its model again. Its center marks keep their places: the points they
    remember are model_centre's, which has the group's place in a made shape only. So do its hole tables' origins.
    mirrors: the Mirror shapes that come or go with it, whose planes the points are mirrored in."""
    from . import drawtables

    def swap():
        v.XSource = []
        v.Source = list(made)
        if model:
            D.link_source(v, model)
    beside = placed_centre(v) - model_centre(v)
    if not mirrors:
        _shape_swapped(v)
    drawtables.shape_swapped(v, swap, lambda p: across(mirrors, p))
    now = placed_centre(v) - model_centre(v)
    if mirrors or (beside - now).Length > 1e-9:
        _move_anchors(v, lambda p: across(mirrors, p + beside) - now)


def make_broken_out(page, base, a, b, depth):
    """Broken-out Section: the model's material inside the picked rectangle taken out to depth (from the front)."""
    (ua, va), (ub, vb) = to_geometry(base, a), to_geometry(base, b)
    return _break_out(page, base, [(ua, va), (ub, va), (ub, vb), (ua, vb)], depth, float(base.Rotation) % 90 == 0)


def _break_out(page, base, poly, depth, square=False):
    """The model's material inside poly (view geometry, as the view shows it) taken out. square: a rectangle along the axes that
    the view has before it is turned on the sheet."""
    from .asmdrawing import view_models
    doc = page.Document
    d, x, y = D.view_frame(base)
    corners = [cosmeticsafe.flat(base, V(q[0], q[1], 0)) for q in poly]
    us, ws = [q.x for q in corners], [q.y for q in corners]
    src = source_shapes(base)
    bo = drawing_shape(doc, src, "BrokenOut", placed_centre(base), d, x, y, (min(us), min(ws), max(us), max(ws)), depth,
                       label="Broken-out Section of %s" % base.Label)
    if not square:
        bo.Profile = corners
        bo.recompute()
    if not hasattr(base, "SWOriginalSource"):
        base.addProperty("App::PropertyXLinkList", "SWOriginalSource", "FreeCAD", "the model before the break-out")
        base.SWOriginalSource = [drawn(s) for s in view_models(src)]
    draw_instead(base, [bo])
    doc.recompute()
    return bo


def hatch_broken_out(page, base, bo):
    """SolidWorks hatches a Broken-out Section's cut: an area hatch on each piece of the face the cut leaves at its
    depth (TechDraw hatches only section views). Returns the hatch symbols made."""
    again = drawcut.Redraw(page, broken_out_hatches(base, bo), broken_out_sig(base, bo))
    _broken_out_symbols(base, bo, again)
    made = again.done()
    if made:
        page.Document.recompute()
    return made


def broken_out_hatches(base, bo):
    return [o for o in base.Document.Objects if getattr(o, "SWHatchView", "") == base.Name and
            getattr(o, "SWBrokenOutHatch", "") == bo.Name]


def broken_out_sig(base, bo):
    """What the hatch of Broken-out Section bo is drawn for."""
    return drawcut.signature([bo] + source_shapes(base), base.Direction, base.XDirection, view_scale(base), bo.Depth)


def _broken_out_symbols(base, bo, again):
    from . import drawannot as DA
    n = D._unit(bo.Normal)
    from . import drawviewbodies
    whole = [placed_shape(o) if bo.Placed else o.Shape for o in drawviewbodies.as_shown(bo.Base or []) if hasattr(o, "Shape")]
    if not whole or bo.Shape.isNull():
        return
    front = max(n.dot(v.Point - bo.Origin) for v in drawviewbodies.points(bo.Base, *whole, placed=bo.Placed)) + 0.01
    level = front - max(0.01, bo.Depth)
    faces = [f for f in bo.Shape.Faces if f.Surface.__class__.__name__ == "Plane" and
             abs(abs(f.normalAt(0, 0).dot(n)) - 1) < 1e-6 and abs((f.CenterOfMass - bo.Origin).dot(n) - level) < 1e-4]
    centre = base.projectPoint(model_centre(base))
    mirrors = mirrors_of(base, bo)
    pattern = "ANSI31 (Iron BrickStone)"
    parts = components(bo.Base or [], bo.Placed)
    seen = []
    for f in faces:
        u0, u1, v0, v1 = f.ParameterRange
        for a in range(1, 10):
            for b in range(1, 10):
                q = f.valueAt(u0 + (u1 - u0) * a / 10.0, v0 + (v1 - v0) * b / 10.0)
                if not f.isInside(q, 1e-6, True):
                    continue
                p2 = base.projectPoint(across(mirrors, q))
                g = (p2.x - centre.x, p2.y - centre.y)
                if any(r.isInside(V(g[0], g[1], 0), 1e-6, True) for r in seen):
                    continue
                region = DA.region_at(base, g)
                if region is None:
                    continue
                seen.append(region)
                # each component of an assembly its own way, as a section's Auto hatching
                own = [(i, c) for i, c in enumerate(parts) if c["shape"].isInside(q, 1e-4, True)] if len(parts) > 1 else []
                angle, step = _auto_hatch_step(base, *own[0]) if own else AUTO_HATCH_STEPS[0]
                body, R, where = DA.hatch_svg(region, base, spacing=AUTO_HATCH_GAP * step, angle=angle, pattern=pattern)
                again.put("AreaHatch", body, R, where, "%s hatch" % bo.Label, "AreaHatch", dict(
                    _area_hatch_props(base, region, pattern),
                    SWBrokenOutHatch=("App::PropertyString", bo.Name, "its broken-out section")), base)


def _area_hatch_props(view, region, pattern):
    return {"SWHatchArea": ("App::PropertyFloat", region.Area, "hatched area (model units)"),
            "SWHatchPattern": ("App::PropertyString", pattern, "hatch pattern"),
            "SWHatchView": ("App::PropertyString", view.Name, "the hatched view"),
            "SWHatchCentre": ("App::PropertyVector", region.BoundBox.Center, "the hatched area's center (view geometry)")}


def hatch_broken_out_drawn(page, base, bo):
    """hatch_broken_out once TechDraw has drawn the view with the break-out (it projects in the background), in the
    caller's undo step."""
    from . import drawready
    drawready.settle()
    try:
        return hatch_broken_out(page, base, bo)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: broken-out hatch: %s\n" % error)
        return []


def broken_out_scope(bo):
    return list(getattr(bo, "Names", []) or []), list(getattr(bo, "Hidden", []) or [])


def set_broken_out_scope(bo, excluded, hidden=()):
    """SolidWorks' Section Scope on an assembly's Broken-out Section: the excluded components are not cut, drawn
    whole (those in hidden not at all: Show excluded fasteners off)."""
    bo.Names = list(excluded or [])
    bo.Hidden = [n for n in (hidden or ()) if n in (excluded or [])]
    bo.recompute()
    views = [v for v in bo.InList if v.isDerivedFrom("TechDraw::DrawViewPart")]
    page = next((p for v in views for p in v.InList if p.TypeId == "TechDraw::DrawPage"), None)
    if page is not None and views:
        project_now(page, views, bo.Document)
    else:
        bo.Document.recompute()
    return bo


# SolidWorks: a Broken-out Section stays editable: right-click > Edit Definition opens its PM (Depth) again, Delete
# takes it out and the view shows the model whole again (other break-outs of the view stay). On: the view's
# right-click menu has a Broken-out Section submenu with both. Off: neither, as before.
EDIT_BROKEN_OUT = True


def is_broken_out(o):
    return getattr(o, "Kind", "") == "BrokenOut" and hasattr(o, "Base")


def broken_outs_of(v):
    """The Broken-out Sections view v shows, newest first (each later one is made from the one before)."""
    out, todo, seen = [], list(getattr(v, "Source", []) or []) + xsource(v), set()
    while todo:
        o = todo.pop(0)
        if o is None or id(o) in seen:
            continue
        seen.add(id(o))
        if is_broken_out(o):
            out.append(o)
        if is_broken_out(o) or getattr(o, "Kind", "") == "Mirror":
            todo += list(o.Base or [])
    return out


def delete_broken_out(v, bo):
    """Delete of a Broken-out Section of view v: whatever showed it (the view, or a later break-out) shows what it
    was made from again; its hatch goes with it. The caller holds the undo step."""
    doc = v.Document
    under = list(bo.Base or [])
    for o in doc.Objects:                 # a later break-out or Mirror view made from this one: made from its base now
        if o is not bo and getattr(o, "Kind", "") in ("BrokenOut", "Mirror") and bo in list(getattr(o, "Base", None) or []):
            o.Base = [x for b in o.Base for x in (under if b is bo else [b])]
            o.recompute()
    if bo in list(getattr(v, "Source", []) or []) or bo in xsource(v):
        draw_instead(v, model=under)
    for o in [o for o in doc.Objects if getattr(o, "SWBrokenOutHatch", "") == bo.Name]:
        doc.removeObject(o.Name)
    doc.removeObject(bo.Name)
    if not broken_outs_of(v) and "SWOriginalSource" in getattr(v, "PropertiesList", []):
        v.removeProperty("SWOriginalSource")    # the view is whole again: a new break-out starts afresh
    doc.recompute()
    return under


class EditBrokenOutPanel(D._Panel):
    """Edit Definition of a Broken-out Section: its Depth (live), the cut hatched again at OK."""
    TITLE = "Broken-out Section"
    PIXMAP = "TechDraw_SectionView"

    def build(self):
        self.say("Set the Depth, then OK.")
        box, lay = D._group("Depth", self.form)
        self.depth = QtWidgets.QDoubleSpinBox(box)
        self.depth.setObjectName("SWBrokenOutEditDepth")
        self.depth.setRange(0.01, 100000)
        self.depth.setSuffix("mm")
        lay.addWidget(self.depth)
        self.lay.addWidget(box)
        self.shape = None
        self.base = None

    def start(self, base, bo):
        self.base, self.shape = base, bo
        self.depth.setValue(float(bo.Depth))
        self.depth.valueChanged.connect(self.update_depth)

    def update_depth(self, *_):
        if self.shape is not None:
            self.shape.Depth = self.depth.value()
            self.shape.recompute()
            self.doc.recompute()

    def finish(self):
        if self.shape is not None and self.base is not None:
            hatch_broken_out_drawn(self.page, self.base, self.shape)


def edit_broken_out(v, bo):
    """Right-click Broken-out Section > Edit Definition (EDIT_BROKEN_OUT)."""
    if not EDIT_BROKEN_OUT:
        return None
    page = next((p for p in v.InList if p.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = EditBrokenOutPanel(page)
    pn.start(v, bo)
    D._show(pn)
    return pn


def delete_broken_out_cmd(v, bo):
    """Right-click Broken-out Section > Delete (EDIT_BROKEN_OUT), one undo step."""
    if not EDIT_BROKEN_OUT:
        return None
    doc = v.Document
    doc.openTransaction("Delete Broken-out Section")
    try:
        delete_broken_out(v, bo)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    page = next((p for p in v.InList if p.TypeId == "TechDraw::DrawPage"), None)
    if page is not None:
        project_now(page, [v], doc)
    return True


class BrokenOutPanel(D._Panel):
    TITLE = "Broken-out Section"
    PIXMAP = "TechDraw_SectionView"

    def build(self):
        self.say("Click two corners of the area to break out, set the Depth, then OK.")
        box, lay = D._group("Depth", self.form)
        self.depth = QtWidgets.QDoubleSpinBox(box)
        self.depth.setObjectName("SWBrokenOutDepth")
        self.depth.setRange(0.01, 100000)
        self.depth.setValue(10.0)
        self.depth.setSuffix("mm")
        self.depth.valueChanged.connect(self.update_depth)
        row = QtWidgets.QHBoxLayout()
        self.ref = QtWidgets.QLineEdit("", box)
        self.ref.setObjectName("SWBrokenOutDepthRef")
        self.ref.setReadOnly(True)
        self.ref.setPlaceholderText("Depth reference: click an edge in another view")
        row.addWidget(self.ref)
        lay.addLayout(row)
        lay.addWidget(self.depth)
        self.preview = QtWidgets.QCheckBox("Preview", box)
        self.preview.setObjectName("SWBrokenOutPreview")
        self.preview.toggled.connect(self.show_preview)
        lay.addWidget(self.preview)
        self.lay.addWidget(box)
        # SolidWorks' Section Scope of an assembly: shown once the area of an assembly view is picked
        box, lay = D._group("Section Scope", self.form)
        box.setObjectName("SWBrokenOutScopeGroup")
        lay.addWidget(QtWidgets.QLabel("Excluded components:", box))
        self.scope_list = QtWidgets.QListWidget(box)
        self.scope_list.setObjectName("SWBrokenOutScopeList")
        self.scope_list.setMaximumHeight(140)
        lay.addWidget(self.scope_list)
        self.scope_instances = QtWidgets.QCheckBox("Don't cut all instances", box)
        self.scope_instances.setObjectName("SWBrokenOutScopeAllInstances")
        self.scope_fasteners = QtWidgets.QCheckBox("Exclude fasteners", box)
        self.scope_fasteners.setObjectName("SWBrokenOutScopeFasteners")
        self.scope_show_fasteners = QtWidgets.QCheckBox("Show excluded fasteners", box)
        self.scope_show_fasteners.setObjectName("SWBrokenOutScopeShowFasteners")
        self.scope_show_fasteners.setChecked(True)
        for w in (self.scope_instances, self.scope_fasteners, self.scope_show_fasteners):
            lay.addWidget(w)
        self.scope_box = box
        self.scope_comps = []
        self.scope_busy = False
        self.scope_list.itemChanged.connect(self.scope_item_changed)
        self.scope_fasteners.toggled.connect(self.scope_fasteners_changed)
        self.scope_instances.toggled.connect(lambda *_: self.rescope())
        self.scope_show_fasteners.toggled.connect(lambda *_: self.rescope())
        self.lay.addWidget(box)
        box.hide()
        self.first = None
        self.base = None
        self.shape = None

    def show_preview(self, *_):
        """Preview on: the view shows the broken-out model now; off: the whole model until OK (SolidWorks)."""
        if self.shape is None or self.base is None:
            return
        if self.preview.isChecked():
            draw_instead(self.base, [self.shape])
        else:
            draw_instead(self.base, model=list(getattr(self.base, "SWOriginalSource", []) or []))
        self.doc.recompute()

    def depth_reference(self, p):
        """A click on an edge of another view: the Depth runs from the front of the model to that point."""
        from . import drawannot as DA
        v = view_at(self.page, p)
        if v is None or v is self.base:
            return False
        d, _, _ = D.view_frame(self.base)
        dv, x, y = D.shown_frame(v)
        if abs(abs(d.dot(dv)) - 1) < 1e-6:
            self.say("That view looks the same way; click an edge in a view from the side.")
            return True
        g = to_geometry(v, p)
        k = view_scale(v)
        hit = DA.edge_at(v, g, 3.0 / k)
        if hit is not None:
            i, e = hit
            import Part
            pt = Part.Vertex(V(g[0], g[1], 0))
            ends = sorted(e.Vertexes, key=lambda q: (q.Point - pt.Point).Length)
            near = ends[0].Point if ends and (ends[0].Point - pt.Point).Length < 3.0 / k else \
                e.distToShape(pt)[1][0][0]
            g = (near.x, near.y)
            self.ref.setText("Edge%d@%s" % (i, v.Label))
        else:
            self.ref.setText("Point@%s" % v.Label)
        P = placed_centre(v) + x * g[0] + y * g[1]
        verts = []
        from . import drawviewbodies
        for o in list(getattr(self.base, "SWOriginalSource", []) or source_shapes(self.base)):
            try:
                verts += [q.Point for q in drawviewbodies.points([drawn(o)], placed_shape(o), placed=True)]
            except Exception as _fw_err:
                _fw_log("drawviews.py:4091", _fw_err)
        if not verts:
            return True
        front = max(d.dot(q) for q in verts)
        self.depth.setValue(max(0.01, front - d.dot(P)))
        self.say("Depth %.2f mm from %s. OK when done." % (self.depth.value(), self.ref.text()))
        return True

    def finish(self):
        if self.shape is None:
            return
        if not self.preview.isChecked():
            self.preview.setChecked(True)
        hatch_broken_out_drawn(self.page, self.base, self.shape)      # at the depth it has now

    def sheet_click(self, p):
        if self.shape is not None:
            return self.depth_reference(p)
        if self.first is None:
            # SolidWorks sketches the profile across the part's edge (to break the whole edge out): a corner just
            # outside the part, inside the view's frame, starts on that view
            v = view_at(self.page, p, 8.0)
            if v is None:
                self.say("Click inside a drawing view for the first corner.")
                return True
            self.base, self.first = v, p
            self.say("Click the opposite corner.")
            return True
        if abs(p[0] - self.first[0]) < 0.5 or abs(p[1] - self.first[1]) < 0.5:
            return True
        self.shape = make_broken_out(self.page, self.base, self.first, p, self.depth.value())
        self.made.append(self.shape)
        self.fill_scope()
        self.show_preview()
        self.say("Set the Depth, or click an edge in another view for the depth reference, then OK.")
        return True

    def fill_scope(self):
        comps = components(list(self.shape.Base or [])) if self.shape is not None else []
        if len(comps) < 2:
            return
        self.scope_comps = comps
        self.scope_busy = True
        self.scope_list.clear()
        for c in comps:
            it = QtWidgets.QListWidgetItem(c["label"], self.scope_list)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Unchecked)
            it.setData(QtCore.Qt.UserRole, c["name"])
        self.scope_busy = False
        self.scope_box.show()

    # the Section View PM's scope list, on the broken-out section
    scope_item_changed = SectionViewPanel.scope_item_changed
    scope_fasteners_changed = SectionViewPanel.scope_fasteners_changed
    scope_names = SectionViewPanel.scope_names

    def rescope(self):
        if self.shape is None or self.scope_busy or not self.scope_comps:
            return
        names = self.scope_names()
        hidden = [] if self.scope_show_fasteners.isChecked() else \
            [c["name"] for c in self.scope_comps if c["name"] in names and is_fastener(c)]
        set_broken_out_scope(self.shape, names, hidden)

    def update_depth(self, *_):
        if self.shape is not None:
            self.shape.Depth = self.depth.value()
            self.shape.recompute()
            self.doc.recompute()


# --------------------------------------------------------------------------- commands
COMMANDS = {
    "FreeWorks_DrawSectionView": ("Section View", "TechDraw_SectionView",
                                  "Adds a section view by cutting the parent view with a cutting line."),
    "FreeWorks_DrawDetailView": ("Detail View", "TechDraw_DetailView",
                                 "Adds a detail view of a circled portion of a view, usually at a larger scale."),
    "FreeWorks_DrawBreak": ("Break View", "TechDraw_BrokenView",
                            "Adds a break line to a selected view."),
    "FreeWorks_DrawCrop": ("Crop View", "TechDraw_ClipGroup",
                           "Crops a view to the area you pick."),
    "FreeWorks_DrawRemoveCrop": ("Remove Crop", "TechDraw_ClipGroupRemove",
                                 "Shows the whole of a cropped view again."),
    "FreeWorks_DrawRemovedSection": ("Removed Section", "TechDraw_SectionView",
                                     "Adds a slice of a view between two opposite edges you pick."),
    "FreeWorks_DrawBrokenOut": ("Broken-out Section", "TechDraw_SectionView",
                                "Removes material to a depth inside an area of a view, to show what is inside."),
    "FreeWorks_DrawEmptyView": ("Empty View", "TechDraw_ClipGroup", "Adds an empty view."),
    "FreeWorks_DrawPredefinedView": ("Predefined View", "TechDraw_View",
                                     "Adds a view with an orientation, its model put in now or later."),
    "FreeWorks_DrawRelativeView": ("Relative View", "TechDraw_View",
                                   "Adds a view oriented by two faces you pick in the model."),
}


class _Command:
    def __init__(self, name):
        self.name = name
        self.text, self.pixmap, self.tip = COMMANDS[name]

    def GetResources(self):
        return {"MenuText": self.text, "ToolTip": self.tip, "Pixmap": D.pixmap(self.pixmap)}

    def IsActive(self):
        page = D.active_page()
        if page is None or D.busy() or not D.sheet_shown(page):
            return False
        if self.name == "FreeWorks_DrawRemoveCrop":
            return picked_crop() is not None
        if self.name in ("FreeWorks_DrawEmptyView", "FreeWorks_DrawPredefinedView", "FreeWorks_DrawRelativeView",
                         "FreeWorks_DrawBreak", "FreeWorks_DrawCrop"):
            return True          # SolidWorks: live on an empty sheet too; they then ask for a view
        return bool(D.views_of(page))

    def Activated(self):
        page = D.active_page()
        if page is None:
            return
        D.sheet_defaults(page)
        if self.name == "FreeWorks_DrawRemoveCrop":
            c = picked_crop()
            if c is not None:
                doc = c.Document
                doc.openTransaction("Remove Crop")
                try:
                    remove_crop(c)
                except BaseException:
                    try:
                        doc.abortTransaction()
                    except Exception:
                        pass
                    raise
                doc.commitTransaction()
            return
        if self.name in ("FreeWorks_DrawBreak", "FreeWorks_DrawCrop") and not D.views_of(page):
            D._status("%s: the sheet has no drawing view yet. Add a view first." % COMMANDS[self.name][0])
            return
        if self.name in ("FreeWorks_DrawCrop", "FreeWorks_DrawBrokenOut"):
            # SolidWorks: a closed sketch in the view picked first is used as the outline
            try:
                from . import drawsketch
                hit = drawsketch.picked_closed_profile()
            except Exception:
                hit = None
            if hit is not None:
                view, index, poly = hit
                doc = page.Document
                if self.name == "FreeWorks_DrawCrop":
                    xs, ys = [q[0] for q in poly], [q[1] for q in poly]
                    x0, y0 = D.view_position(view)
                    k = view_scale(view)
                    doc.openTransaction("Crop View")
                    try:
                        drawsketch.consume(view, index)
                        clip = make_crop(page, view, (x0 + min(xs) * k, y0 + min(ys) * k),
                                         (x0 + max(xs) * k, y0 + max(ys) * k))
                        crop_mask(page, clip, [(x0 + q[0] * k, y0 + q[1] * k) for q in poly])
                    except BaseException:
                        try:
                            doc.abortTransaction()
                        except Exception:
                            pass
                        raise
                    doc.commitTransaction()
                    doc.recompute()
                    return
                panel = BrokenOutPanel(page)
                drawsketch.consume(view, index)
                panel.base = view
                panel.shape = make_broken_out_profile(page, view, poly, panel.depth.value())
                panel.made.append(panel.shape)
                panel.show_preview()
                panel.say("Set the Depth, then OK.")
                D._show(panel)
                return
        if self.name == "FreeWorks_DrawRelativeView":
            RelativeViewPanel.start(page)
            return
        panel = {"FreeWorks_DrawSectionView": SectionViewPanel, "FreeWorks_DrawDetailView": DetailViewPanel,
                 "FreeWorks_DrawBreak": BreakPanel, "FreeWorks_DrawCrop": CropPanel,
                 "FreeWorks_DrawEmptyView": EmptyViewPanel, "FreeWorks_DrawPredefinedView": PredefinedViewPanel,
                 "FreeWorks_DrawRemovedSection": RemovedSectionPanel,
                 "FreeWorks_DrawBrokenOut": BrokenOutPanel}[self.name]
        D._show(panel(page))


# The ANSI hatch patterns SolidWorks' sections use (ANSI31 Iron BrickStone is its default). Stock FreeCAD's
# FCPAT.pat has none of them, so a section set to ansi31 drew no hatch at all (first-hour pass, 11-20). Written
# once, in mm (the standard inch definitions times 25.4), into the user's FreeCAD folder.
ANSI_PAT = """;; ANSI hatch patterns (mm), written by FreeCAD drawings
*ansi31, ANSI Iron, Brick, Stone masonry
45, 0,0, 0,3.175
*ansi32, ANSI Steel
45, 0,0, 0,9.525
45, 4.490128,0, 0,9.525, 3.175,-1.5875
*ansi33, ANSI Bronze, Brass, Copper
45, 0,0, 0,6.35
45, 4.490128,0, 0,6.35, 3.175,-1.5875
*ansi34, ANSI Plastic, Rubber
45, 0,0, 0,19.05
45, 4.490128,0, 0,19.05
45, 8.980256,0, 0,19.05
45, 13.470384,0, 0,19.05
*ansi35, ANSI Fire brick, Refractory material
45, 0,0, 0,6.35
45, 4.490128,0, 0,6.35, 7.9375,-1.5875,0,-1.5875
*ansi36, ANSI Marble, Slate, Glass
45, 0,0, 5.55625,3.175, 7.9375,-1.5875,0,-1.5875
*ansi37, ANSI Lead, Zinc, Magnesium, Sound/Heat/Elec Insulation
45, 0,0, 0,3.175
135, 0,0, 0,3.175
*ansi38, ANSI Aluminum
45, 0,0, 0,3.175
135, 0,0, 6.35,3.175, 7.9375,-4.7625
"""
SECTION_TYPES = ("TechDraw::DrawViewSection", "TechDraw::DrawComplexSection")
LINE_ON_PARENT = SECTION_TYPES + ("TechDraw::DrawViewDetail",)      # drawn on the view they are taken from


def ansi_pat_file():
    import os
    path = os.path.join(App.getUserAppDataDir(), "FreeCAD-hatch", "ANSI.pat")
    try:
        old = open(path, encoding="utf-8").read() if os.path.isfile(path) else None
        if old != ANSI_PAT:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(ANSI_PAT)
    except Exception as _fw_err:
        _fw_log("drawviews.py:ansi pat", _fw_err)
        return None
    return path


def ansi_hatch(s):
    """A section hatched with an ANSI pattern reads it from ANSI.pat. Returns True when the file was changed."""
    try:
        if s is None or s.TypeId not in SECTION_TYPES or str(getattr(s, "CutSurfaceDisplay", "")) != "PatHatch":
            return False
        name = str(getattr(s, "NameGeomPattern", "") or "").strip().lower()
        if not name.startswith("ansi"):
            return False
        f = ansi_pat_file()
        if not f or str(getattr(s, "FileGeomPattern", "")) == f:
            return False
        s.FileGeomPattern = f
        if str(s.NameGeomPattern) != name:
            s.NameGeomPattern = name
        return True
    except Exception as _fw_err:
        _fw_log("drawviews.py:ansi hatch", _fw_err)
        return False


def fix_hatch_files(dname):
    """An open drawing's ANSI-hatched sections pointed at ANSI.pat (drawings saved before it), Modified kept."""
    doc = App.listDocuments().get(dname)
    if doc is None:
        return
    gdoc = Gui.getDocument(dname) if App.GuiUp else None
    was = gdoc.Modified if gdoc is not None else None
    hit = [s for s in doc.Objects if s.TypeId in SECTION_TYPES and ansi_hatch(s)]
    if hit:
        doc.recompute([s for s in hit])
        if gdoc is not None and was is False:
            gdoc.Modified = False


def material_hatch_of(s):
    """The crosshatch of the cut part's material (Edit Material > Crosshatch: pattern, angle, scale), or None."""
    import json
    from . import material
    srcs = list(getattr(s, "Source", []) or []) + list(getattr(s, "XSource", []) or [])
    base = getattr(s, "BaseView", None)
    if not srcs and base is not None:
        srcs = list(getattr(base, "Source", []) or []) + list(getattr(base, "XSource", []) or [])
    for o in srcs:
        try:
            r = material.row(o.Document)
            data = json.loads(getattr(r, "MaterialData", "") or "{}") if r is not None else {}
        except Exception:
            continue
        h = data.get("hatch") if isinstance(data, dict) else None
        if isinstance(h, dict) and h.get("pattern"):
            return h
    return None


def material_hatch(s):
    """SolidWorks: a section of a part with a material is hatched with the material's crosshatch (once, when the
    section is made: a hatch the user sets after that stays). Returns True when the section changed."""
    if s is None or s.TypeId not in SECTION_TYPES or getattr(s, "SWAutoHatch", False):
        return False
    if "SWMaterialHatch" in s.PropertiesList:
        return False
    h = material_hatch_of(s)
    if h is None:
        return False
    s.addProperty("App::PropertyString", "SWMaterialHatch", "FreeCAD", "The material crosshatch the section took")
    s.setEditorMode("SWMaterialHatch", 2)
    pattern = str(h.get("pattern"))
    s.SWMaterialHatch = pattern
    if pattern == "None":
        s.CutSurfaceDisplay = "Hide"
        return True
    s.CutSurfaceDisplay = "PatHatch"
    s.NameGeomPattern = pattern.split(" ")[0].lower()
    for prop, key in (("HatchScale", "scale"), ("HatchRotation", "angle")):
        try:
            if key in h and prop in s.PropertiesList:
                setattr(s, prop, float(h[key]))
        except Exception as _fw_err:
            _fw_log("drawviews.py:material hatch", _fw_err)
    return True


def _hatch_later(dname, name):
    doc = App.listDocuments().get(dname)
    s = doc.getObject(name) if doc is not None else None
    try:
        mat = material_hatch(s)
    except Exception as _fw_err:
        _fw_log("drawviews.py:material hatch later", _fw_err)
        mat = False
    if s is not None and (ansi_hatch(s) or mat):
        s.Document.recompute([s])


def _hatch_now(s):
    """The hatch of the new offset or aligned section s, before it is cut: FreeCAD ends when the hatch of such a section is
    changed while its cut is worked out. A pattern is drawn by FreeWorks (drawunfold)."""
    from . import optionsextras
    optionsextras.section_hatch(s)
    try:
        material_hatch(s)
    except Exception as _fw_err:
        _fw_log("drawviews.py:material hatch now", _fw_err)
    ansi_hatch(s)
    drawunfold.take_hatch(s)


def hatch_soon(s):
    """After a new section takes System Options' Area Hatch/Fill (a moment after it is made): its ANSI file."""
    try:
        dname, name = s.Document.Name, s.Name
    except Exception:
        return
    for ms in (150, 800, 2000):
        QtCore.QTimer.singleShot(ms, lambda: _hatch_later(dname, name))




def register():
    for name in COMMANDS:
        if name not in Gui.listCommands():
            Gui.addCommand(name, _Command(name))
    watch_parts()                          # assembly views' model parts follow their model
    try:
        from . import drawpalette          # View Palette and Alternate Position (no startup.py change needed)
        drawpalette.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: View Palette not added: %s\n" % error)
    try:
        from . import drawviewcmds         # the drawing view right-click commands
        drawviewcmds.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing view commands not added: %s\n" % error)
    try:
        from . import drawsketch           # the drawing Sketch tab and Make Section Line
        from . import drawdocprops         # Document Properties, Virtual Sharp, Detailing Mode
        drawdocprops.register()
        drawsketch.register()
        from . import drawkeys             # SolidWorks' keys on a sheet
        drawkeys.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing sketch tools not added: %s\n" % error)
    try:
        from . import drawselect           # the Drawing View PM on a picked view; sketch buttons on a sheet
        drawselect.start()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Drawing View PM not added: %s\n" % error)
    try:
        from . import drawlayout           # Update View, Replace Model, Format Painter, Title Block Fields
        drawlayout.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing layout commands not added: %s\n" % error)
    try:
        from . import drawblocks           # Blocks: Make, Insert, Edit, Explode, Save
        drawblocks.register()
        from . import drawflagnotes        # Flag Note (bank and flags)
        drawflagnotes.register()
        from . import drawmarkup           # Spell Checker, Automatic Border, Markup tab
        drawmarkup.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: blocks / markup commands not added: %s\n" % error)
    try:
        from . import drawtdtools          # the Drawing Tools tab and menu (FreeCAD drawing tools SW has no button for)
        drawtdtools.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Drawing Tools not added: %s\n" % error)
    try:
        from . import drawclose            # a sheet closed with the mouse on a dimension: TechDraw's hover crash
        drawclose.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: sheet close guard not added: %s\n" % error)
    try:
        from . import drawreattach         # dangling dimensions: drag onto an edge, Dangling Annotations...
        drawreattach.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: dangling annotations not added: %s\n" % error)
    try:
        from . import drawfamily           # Family Table (a tabulated drawing)
        drawfamily.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Family Table not added: %s\n" % error)
    try:
        from . import drawmenus            # the drawing menus (File ... Tools) and their extra commands
        drawmenus.register()
        from . import drawpmparts          # Layer Properties (the PMs' Style and Layer groups)
        drawpmparts.register()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing menu commands not added: %s\n" % error)


# A new view is always drawn in SolidWorks, also with Automatically update views off. TechDraw skips the
# projection of every view on a page that is not kept updated (the PC's held sheets), so a new section, detail,
# break, crop or model view came out empty there until the next Update. Each view maker projects the views it
# made once (project_now), and leaves the page as it was.
_HELD = {}       # id(page) -> the views a page with Update View off is kept updated for, until they are drawn


def _keep_updated(page, on):
    from . import cleanopen
    with cleanopen.unchanged(page.Document):
        page.KeepUpdated = on


def held_pages_as_set(doc):
    """doc is saved: a page kept updated only for its new views is written as the user set it."""
    for h in _HELD.values():
        if h["doc"] is doc:
            _keep_updated(h["page"], False)     # (on again at the next step)


def end_hold(page):
    """The user turns the page's update on: that stays so."""
    _HELD.pop(id(page), None)


def _hold_page(page, views, doc):
    """Keeps a page with Update View off updated until its new views are projected (TechDraw projects in the
    background: the page stays kept updated for at least 3 s and until every view has been idle for 3 looks in
    a row, 30 s at most), then turns it off again. Views made meanwhile join the same hold."""
    h = _HELD.get(id(page))
    if h is None:
        if getattr(page, "KeepUpdated", True):
            doc.recompute()
            return
        h = _HELD[id(page)] = {"views": [], "n": 0, "idle": 0, "page": page, "doc": doc,
                                "step": doc.HasPendingTransaction}
        _keep_updated(page, True)
    h["views"].extend(views)
    h["n"] = h["idle"] = 0
    from . import cleanopen
    with cleanopen.unchanged(doc):
        for v in views:
            v.touch()
        doc.recompute()

    def live():
        out = []
        for v in h["views"]:
            try:
                v.Name
                out.append(v)
            except Exception as _fw_err:
                _fw_log("drawviews.py:4360", _fw_err)
        return out

    def step():
        if _HELD.get(id(page)) is not h:
            return
        vs = live()
        if vs and not page.KeepUpdated:
            _keep_updated(page, True)           # (held_pages_as_set)
        waiting = any(hasattr(v, "isWaitingForHlr") and v.isWaitingForHlr() for v in vs)
        touched = any("Touched" in list(getattr(v, "State", []) or []) for v in vs)
        if touched and not waiting:
            try:
                doc.recompute()
            except Exception as _fw_err:
                _fw_log("drawviews.py:4373", _fw_err)
        h["n"] += 1
        h["idle"] = 0 if waiting or touched else h["idle"] + 1
        if h["n"] < 12 or (h["idle"] < 3 and h["n"] < 120) or (
                vs and doc.HasPendingTransaction and not h["step"]):    # not into an Undo step that has nothing to do with it
            QtCore.QTimer.singleShot(250, step)
            return
        _HELD.pop(id(page), None)
        try:
            _keep_updated(page, False)
        except Exception as _fw_err:
            _fw_log("drawviews.py:4383", _fw_err)
    if h["n"] == 0 and not h.get("running"):
        h["running"] = True
        QtCore.QTimer.singleShot(250, step)


def _projects_new(fn):
    def maker(*args, **kwargs):
        page = args[0] if args and hasattr(args[0], "KeepUpdated") else kwargs.get("page")
        before = set()
        doc = getattr(page, "Document", None)
        if doc is not None:
            before = {o.Name for o in doc.Objects}
        out = fn(*args, **kwargs)
        try:
            if page is not None and doc is not None and (not getattr(page, "KeepUpdated", True) or
                                                         _HELD.get(id(page)) is not None):
                new = [o for o in doc.Objects if o.Name not in before and o.isDerivedFrom("TechDraw::DrawView")
                       and o.TypeId not in ("TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon")]
                if new:
                    _hold_page(page, new, doc)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: projecting new views: %s\n" % error)
        return out
    maker.__name__ = fn.__name__
    maker.__doc__ = fn.__doc__
    maker.__wrapped__ = fn
    return maker


for _name in ("make_section", "make_offset_section", "make_complex_section", "make_half_section", "make_detail",
              "make_break", "make_crop", "make_removed_section", "make_broken_out_profile", "make_broken_out"):
    if _name in globals() and not hasattr(globals()[_name], "__wrapped__"):
        globals()[_name] = _projects_new(globals()[_name])
if not hasattr(D.new_view, "__wrapped__"):
    D.new_view = _projects_new(D.new_view)
del _name
install_follow_orientation()
install_iso_watch()
if PREDEFINED_INSERT:
    App.addDocumentObserver(_EmptiedViews())
    App.addDocumentObserver(_ParentLines())
