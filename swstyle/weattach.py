# SPDX-License-Identifier: LGPL-2.1-or-later
"""What stands on a face or an edge of a weldment's body: a sketch, a plane, the end of an extrusion.

Each step of a weldment makes the shapes of its bodies again, and FreeCAD empties the links to a shape that is deleted.
A sketch on a member's face lost its face that way at the next step and stayed where it was: after the frame was made
wider the cut or the plate made from it was no longer at the member, without a message.

So just before the shapes are made again, each such link is moved to an object that is never deleted (WeldmentFace, not in
the tree). It knows the body by its reference and the place on it (wepick), and holds that face or edge of the body as the
features made before the sketch leave it. Its number there is always the same (Face1), and what was made on the member
goes with the member.
"""
import json
import re

import FreeCAD as App
import Part

from . import wepick, weplace, weplates, werebuild, wetrim

GROUP = "Weldment"
NAME = "WeldmentFace"
NEAR = 1e-3
_LINKS = "App::PropertyLinkSub", "App::PropertyXLinkSub"
_NEW = {}       # document's name: the copies of faces made since the last rebuild
_USED = {}      # document's name: {WeldmentFace: {a name in its shape: what is kept of that element}}, looked at with _SEEN
_SEEN = {}      # document's name: {(object, property): what its link is on}, looked at while the weldment is up to date


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


# ---------------------------------------------------------------- a place on a body
def _pick(e):
    """What is kept of a face, edge or vertex of a body."""
    if e.ShapeType == "Vertex":
        return {"point": list(e.Point)}
    item = {"point": list(wepick._marks(e)[0]), "type": wepick._surface(e)}
    if e.ShapeType == "Face":
        u0, u1, v0, v1 = e.ParameterRange
        item["normal"] = list(e.normalAt((u0 + u1) / 2, (v0 + v1) / 2))
    else:
        item["edge"] = True
        if e.Curve.TypeId == "Part::GeomLine":
            item["dir"] = list(e.tangentAt(e.FirstParameter))
    return item


def _found(body, kind, item):
    """The face, edge or vertex of body that item was on, where the body has it now; None when it is gone."""
    first = None
    for hold in (None, "start", "end", "part"):         # what a cut made stays where it was when the member gets longer
        now = item if hold == "part" else wepick.now(item, body, hold)
        ranked = _ranked(body.Shape, kind, item, now)
        first = first or (now, ranked)
        if ranked and ranked[0][0] <= NEAR:
            return ranked[0][2]
    now, ranked = first
    # the end of a member moves a little with the trim made there, and all of it with the size of its profile
    if ranked and (item.get("end") or now.get("sized")):
        box = item["on"]["box"]
        if ranked[0][0] <= max(box[1] - box[0], box[3] - box[2]) and ranked[0][1] <= max(box[1] - box[0], box[3] - box[2]):
            return ranked[0][2]
    return None


def _ranked(shape, kind, item, now):
    """[(how far off, how far from the place, element)] of shape's elements like item, the nearest first. A flat face is
    off by the distance to its plane: a sketch on it needs no more than that."""
    p = App.Vector(*now["point"])
    spot = Part.Vertex(p)
    flat = kind == "Face" and item["type"] == "Part::GeomPlane"
    if kind == "Vertex":
        found = shape.Vertexes
    elif kind == "Edge":
        found = wepick.along(shape.Edges, App.Vector(*now["dir"])) if now.get("dir") else [
            e for e in shape.Edges if e.Curve.TypeId == item["type"]]
    elif flat:
        found = wepick.facing(shape.Faces, App.Vector(*now["normal"]))
    else:
        found = [f for f in shape.Faces if f.Surface.TypeId == item["type"]]
    ranked = []
    for i, e in enumerate(found):
        away = e.distToShape(spot)[0]
        ranked.append((round(abs((e.CenterOfMass - p).dot(e.normalAt(0, 0))) if flat else away, 4), away, i))
    return [(off, away, found[i]) for off, away, i in sorted(ranked)]


def _at_end(e, item, body):
    """Whether e, picked on body, is a member's end or on it."""
    on = item.get("on") or {}
    if "s" not in on:
        return False
    path = wepick._Path(*wepick._legs(body)[on["part"]])
    home, spot = path.place.inverse(), Part.Vertex(App.Vector(*item["point"]))

    def lengths(shape):
        return [path.length_at(home.multVec(v.Point)) for v in shape.Vertexes]
    along = path.place.Rotation.multVec(path.tangent(on["s"]))
    whole = lengths(body.Shape)
    for face in body.Shape.Faces:
        if face.Surface.TypeId == "Part::GeomPlane" and abs(face.normalAt(0, 0).dot(along)) > 0.1 and \
                face.distToShape(spot)[0] < 1e-6:
            here = lengths(face)
            if min(here) < min(whole) + 1e-6 or max(here) > max(whole) - 1e-6:
                return True
    return False


def _keep(e, body):
    """What is kept of e, a face, edge or vertex of body."""
    item = wepick.keep(_pick(e), body)
    if _at_end(e, item, body):
        item["end"] = True
    return item


def _made_by(doc):
    """{the name of a shape the weldment makes again: the feature that makes it}"""
    from . import wemember
    out = {m.Name: sm for sm in wemember.structural_members(doc) for m in sm.Members}
    out.update((o.Name, te) for te in wetrim.chain(doc) for o in te.Created)
    return out


# ---------------------------------------------------------------- the object that stays
class WeldmentFace:
    def __init__(self, obj):
        obj.addProperty("App::PropertyLink", "Body", GROUP, "The body as the features before leave it")
        obj.addProperty("App::PropertyString", "Pick", GROUP, "The body and the places on it (JSON)")
        for name in ("Body", "Pick"):
            obj.setEditorMode(name, 2)
        obj.Pick = "{}"
        obj.Proxy = self

    def execute(self, obj):
        from . import wemember, wesuppress
        shape = shape_of(obj)
        if shape is not None:
            _set(obj, shape)
        elif not wemember.refreshing() and not wesuppress.paused(obj):
            raise RuntimeError(_gone(obj))

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ViewProviderWeldmentFace:
    def __init__(self, vobj):
        vobj.Proxy = self
        vobj.Visibility = vobj.ShowInTree = False

    def attach(self, vobj):
        self.Object = vobj.Object

    def dumps(self):
        return None

    def loads(self, state):
        return None


def is_stay(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "WeldmentFace"


def hands_on(obj):
    """True for what only hands a face of a body on to a sketch or a plane: FreeCAD's copy of it, or FreeWorks' own."""
    return is_stay(obj) or obj.TypeId.endswith("ShapeBinder") and (
        obj.Name.startswith("Reference") or bool(getattr(obj, "FwDatumRef", "") or getattr(obj, "FWExtRefOf", None)))


def users(stay):
    """The sketches, planes and features that stand on it."""
    out = []
    for obj in stay.InList:
        for user in users(obj) if hands_on(obj) else [obj]:
            if user not in out and user.TypeId not in ("PartDesign::Body", "App::Part"):
                out.append(user)
    return out


def lost(doc):
    """[(object, why)]: what stands on a face that is gone. The object that stays is not in the tree and has the error."""
    return [(user, stay.getStatusString()) for stay in stays(doc) if "Invalid" in stay.State for user in users(stay)]


def is_lost(obj):
    return any(user is obj for user, _why in lost(obj.Document))


def _set(obj, shape):
    obj.Placement = shape.Placement         # FreeCAD gives the shape the object's
    obj.Shape = shape


def source(obj):
    """What the user picked, for an object that stays: the body."""
    return obj.Body or obj if is_stay(obj) else obj


def _call(obj):
    """The name that pages show for a pick."""
    from . import webodies
    if obj.Body is not None:
        pick = json.loads(obj.Pick)
        name = "%s of %s" % (pick["kind"] or "Body", webodies.name_of(obj.Document, pick["ref"]))
        if not obj.Label.startswith(name):      # FreeCAD numbers the second one
            obj.Label = name


def _gone(obj):
    kind = json.loads(obj.Pick).get("kind") or "Body"
    what, on = {"Body": "body"}.get(kind, kind.lower()), users(obj)
    return "The %s of the weldment that %s was made on is gone. Edit it and select another one." % (
        what, on[0].Label if on else "this")


def _at(obj):
    return json.loads(obj.Pick)["at"]


def _tip(doc, pick):
    """The body (an object) as the weldment's features before the pick leave it."""
    later = next((te for te in wetrim.chain(doc) if wetrim.order(te) > pick["at"]), None)
    body = weplates.tip(doc, pick["ref"], later)
    return getattr(body, "holder", body)


def shape_of(obj):
    """What obj holds. None when one of the places picked is gone."""
    return _shape(obj.Document, json.loads(obj.Pick), obj.Body, obj)


def _shape(doc, pick, body, obj=None):
    """The faces or edges picked, on the body as it is now, with the coordinates they have in the part of what stands on
    them: FreeCAD reads them so. obj is the object they are for."""
    if body is None or body.Shape.isNull():
        return None
    if weplates.is_holder(body):
        body = weplates.OneOf(body, wetrim.member_of(pick["ref"])[1])
    found = [_found(body, pick["kind"], item) for item in pick["items"]] if pick["kind"] else [body.Shape]
    if None in found:
        return None
    back = _frame(doc, pick).inverse()
    outer = _place_now(pick, body.Shape, back, body)
    shape = Part.makeCompound([_standing(e, back, _place_now(item, e, back, body), outer) for e, item in zip(found, pick["items"])])
    if obj is not None:
        _name(obj, shape, back, body)
    shape.Placement = outer
    return shape


def _name(obj, shape, back, body):
    """Gives the elements of shape names, by which FreeCAD finds again what later things are on. The body's own names are
    new ones whenever the weldment is built, and the numbers change with a cut or a trim. Here an element that is used
    keeps the name it had in obj's shape, and the others get new ones."""
    old = {} if obj.Shape.isNull() else {e: name.partition(";:")[0] for name, e in obj.Shape.ElementMap.items()}
    used = _USED.get(obj.Document.Name, {}).get(obj.Name, {})
    now = {_number(shape, _kind(name), found): name for name, item in used.items()
           for found in [_found(body, _kind(name), item)] if found is not None for found in [weplace.placed(found, back)]}
    pick = json.loads(obj.Pick)
    for i in range(len(pick["items"]) if pick["kind"] else 0):          # the elements picked come first
        e = "%s%d" % (pick["kind"], i + 1)
        now[e] = old.get(e)
    turn = 1 + max([int(name.rpartition(";W")[2]) for name in list(old.values()) + list(used)], default=-1)
    shape.ElementMap = {}
    shape.Tag = obj.ID
    shape.ElementMap = {now.get(e) or "%s;W%d" % (e, turn): e for kind, found in _elements(shape) for e in
                        ("%s%d" % (kind, i + 1) for i in range(len(found)))}


def _elements(shape):
    return ("Face", shape.Faces), ("Edge", shape.Edges), ("Vertex", shape.Vertexes)


def _kind(name):
    return re.match("[A-Za-z]*", name).group()


def _number(shape, kind, element):
    """Which face, edge or vertex of shape element is, None when it is none."""
    for i, e in enumerate(dict(_elements(shape))[kind]):
        if kind == "Vertex":
            if (e.Point - element.Point).Length < 1e-6:
                return "Vertex%d" % (i + 1)
        elif (e.CenterOfMass - element.CenterOfMass).Length < 1e-6 and abs(e.Mass - element.Mass) < 1e-4:
            return "%s%d" % (kind, i + 1)
    return None


def _frame(doc, pick):
    """Where the part of what stands on the body is."""
    user = doc.getObject(pick["user"])
    return App.Placement() if user is None or _relative(user) else weplace.place_of(user)


def _standing(e, back, place, outer):
    """e moved by back, with place as its Placement in what has the Placement outer. FreeCAD puts a sketch's origin where the
    origin of the Placement falls on the face."""
    e, was = e.copy(), e.Placement
    if e.ShapeType == "Vertex":             # its point holds everything
        was = App.Placement()
    turn = place.inverse().multiply(back).multiply(was)
    e.Placement = App.Placement()
    if not weplace.still(turn):
        e.transformShape(turn.toMatrix(), True)
    if e.ShapeType != "Vertex":
        e.Placement = outer.inverse().multiply(place)
    elif not weplace.still(outer):
        e.transformShape(outer.inverse().toMatrix(), True)
    return e


def _place_now(item, e, back, body):
    """The Placement for e. What had none when it was picked never gets one, else the sketch would jump. A trim takes it
    away (the cut end is a new face): then the one it had goes along with the place that was picked."""
    if not item.get("place"):
        return App.Placement()
    if not weplace.still(e.Placement):
        return back.multiply(e.Placement)
    place = _placement(item["place"])
    if "point" in item:
        place.Base += back.multVec(App.Vector(*wepick.now(item, body)["point"])) - App.Vector(*item["point"])
    return place


def _placement(numbers):
    return App.Placement(App.Vector(*numbers[:3]), App.Rotation(*numbers[3:])) if numbers else App.Placement()


def _numbers(place, back=App.Placement()):
    """What is kept of a Placement, moved by back: nothing when it is none."""
    if weplace.still(place):
        return None
    place = back.multiply(place)
    return list(place.Base) + list(place.Rotation.Q)


# ---------------------------------------------------------------- the links from outside
def _flat(value):
    """[(object, element)] of a link to elements, or of a list of them."""
    if not value:
        return []
    out = []
    for target, subs in value if isinstance(value, list) else [value]:
        out += [(target, s) for s in ([subs] if isinstance(subs, str) else list(subs) or [""])]
    return out


def _links(doc):
    """[(object, property, [(target, element)])]: the links to shapes that the weldment makes again."""
    made = _made_by(doc)
    ours = {o.Name for o in weplace._ours(doc)}
    users = {u.Name: u for name in made for u in doc.getObject(name).InList
             if u.Document is doc and u.Name not in ours and not u.TypeId.startswith(("TechDraw::", "App::Link"))}
    out = []
    for user in users.values():
        for prop in user.PropertiesList:
            kind = user.getTypeIdOfProperty(prop)
            if kind.startswith(_LINKS) and not kind.endswith("Hidden"):
                pairs = _flat(getattr(user, prop))
                if any(t is not None and t.Name in made for t, _s in pairs):
                    out.append((user, prop, pairs))
    return out


def _key(pairs):
    return [(t.Name if t is not None else "", s) for t, s in pairs]


def _place(user, target, sub, maker):
    """Where one link is: what WeldmentFace keeps of it (without the other places in the same link)."""
    ref = weplates.ref_of(target, sub)
    if ref is None:
        return None
    name = sub.rpartition(".")[2]
    kind = name.rstrip("0123456789") if name else ""
    if kind not in ("", "Face", "Edge", "Vertex"):
        return None
    item = {"ref": ref}
    if kind:
        item.update(_keep(target.Shape.getElement(name), target))
    pick = {"ref": ref, "kind": kind, "at": max(user.ID, wetrim.order(maker) + 0.25), "user": user.Name, "items": [item]}
    back = _frame(user.Document, pick).inverse()
    pick["place"] = _numbers(target.Placement, back)
    item["place"] = _numbers(target.Shape.getElement(name).Placement if kind else target.Placement, back)
    return pick


def notice(doc):
    """The weldment is up to date: remembers what the links to its bodies are on. Changes nothing in the file."""
    made = _made_by(doc)
    seen = {at: found for at, found in _SEEN.get(doc.Name, {}).items() if not found[0]}         # see opened
    for user, prop, pairs in _links(doc):
        try:
            seen[user.Name, prop] = (_key(pairs), [
                _place(user, t, s, made[t.Name]) if t is not None and t.Name in made else None for t, s in pairs])
        except Exception as _fw_err:
            _fw_log("weattach.py:notice", _fw_err)
    _SEEN[doc.Name] = seen
    before = _USED.get(doc.Name, {})
    _USED[doc.Name] = {stay.Name: _used(stay, before.get(stay.Name, {})) for stay in stays(doc)}


def _used(stay, before):
    """{name: what is kept of the element} of what later things are on in stay's shape, or in a copy of the whole of it."""
    if stay.Body is None or stay.Shape.isNull() or "Invalid" in stay.State:
        return before
    pick, shape = json.loads(stay.Pick), stay.Shape
    size = [len(found) for _k, found in _elements(shape)]
    subs = set()
    for held in [stay] + [o for o in stay.InList if o.isDerivedFrom("Part::Feature") and not o.Shape.isNull()]:
        if held is stay or [len(found) for _k, found in _elements(held.Shape)] == size:
            subs.update(s.rpartition(".")[2] for user in held.InList for prop in user.PropertiesList
                        if user.getTypeIdOfProperty(prop).startswith(_LINKS) for t, s in _flat(getattr(user, prop)) if t is held)
    names = {e: name.partition(";:")[0] for name, e in shape.ElementMap.items()}
    out = {}
    for sub in subs:
        kind = _kind(sub)
        if sub not in names or kind == pick["kind"] and int(sub[len(kind):]) <= len(pick["items"]):
            continue
        try:
            body = weplates.OneOf(stay.Body, wetrim.member_of(pick["ref"])[1]) if weplates.is_holder(stay.Body) else stay.Body
            out[names[sub]] = _keep(weplace.placed(shape.getElement(sub), _frame(stay.Document, pick)), body)
        except Exception as _fw_err:
            _fw_log("weattach.py:used", _fw_err)
    return out


def made(copy):
    """FreeCAD made a copy of a face for a sketch in the part (weplace's observer)."""
    _NEW.setdefault(copy.Document.Name, set()).add(copy.Name)


def opened(doc):
    """The file of a weldment was opened. Up to 0.5.5 the copy that FreeCAD makes of a member's face for a sketch there
    lost the member at the next step of the weldment. It is known again while it is still on such a face."""
    notice(doc)
    ours = {o.Name for o in weplace._ours(doc)}
    for copy in doc.Objects:
        if copy.TypeId.endswith("ShapeBinder") and copy.Name not in ours and not copy.Support and \
                not copy.Shape.isNull() and len(copy.Shape.Faces) == 1:
            place = _copied(doc, copy)
            if place is not None:
                _SEEN[doc.Name][copy.Name, "Support"] = ([], [place])


def behind(doc):
    """True when such a face has moved and its copy has not."""
    for (name, prop), (key, places) in _SEEN.get(doc.Name, {}).items():
        copy = doc.getObject(name) if not key else None
        if copy is not None and not getattr(copy, prop):
            shape = _shape(doc, places[0], _tip(doc, places[0]))
            if shape is not None and not _same(shape, Part.makeCompound(copy.Shape.Faces)):
                return True
    return False


def _copied(doc, copy):
    """The place that a copy of a face without its member is on."""
    pick = {"kind": "Face", "at": copy.ID, "user": copy.Name}
    later = next((te for te in wetrim.chain(doc) if wetrim.order(te) > pick["at"]), None)
    face = weplace.placed(copy.Shape.Faces[0], weplace.place_of(copy))
    for ref in weplates.all_refs(doc, later):
        body = weplates.tip(doc, ref, later)
        if body is None or body.Shape.isNull() or not body.Shape.BoundBox.intersect(face.BoundBox):
            continue
        for i, f in enumerate(body.Shape.Faces):
            if (f.CenterOfMass - face.CenterOfMass).Length < 1e-6 and _same(f, face):
                return dict(pick, ref=ref, items=[dict(_keep(f, body), ref=ref, place=_numbers(copy.Placement))])
    return None


def closed(name):
    _SEEN.pop(name, None)
    _USED.pop(name, None)
    _NEW.pop(name, None)


def hold(doc, old=True):
    """The links to shapes that the weldment makes again go to objects that stay. old: also the copies of older files that
    lost their member (opened). True when something is not where it should be: doc has to be rebuilt."""
    seen, new = _SEEN.pop(doc.Name, None), _NEW.pop(doc.Name, ())
    if not seen:
        return False
    moves = False
    lost = {at: found for at, found in seen.items() if not found[0]}
    if lost and not old:
        _SEEN[doc.Name] = lost
    for (name, prop), (_none, places) in lost.items() if old else ():
        copy = doc.getObject(name)
        if copy is not None and not getattr(copy, prop):
            setattr(copy, prop, [(_make(doc, places[0], _tip(doc, places[0])), "Face1")])
    for user, prop, pairs in _links(doc) if len(seen) > len(lost) else ():
        key, places = seen.get((user.Name, prop), (None, None))
        if key != _key(pairs):
            continue
        try:
            there = _relative(user) or weplace.still(weplace.place_of(user))
            if not there and user.TypeId == "PartDesign::ShapeBinder" and user.Name not in new:
                # FreeCAD took the numbers of the document for those of the part. What an older version made on such a
                # copy is in that place too: it stays there
                continue
            many = "List" in user.getTypeIdOfProperty(prop)
            link = _held(doc, pairs, places, many)
            if link is None:
                continue
            touched = "Touched" in user.State
            setattr(user, prop, link)
            if App.GuiUp and user.Name in new and user.Name.startswith("Reference"):    # FreeCAD's, for a sketch
                user.ViewObject.Visibility = user.ViewObject.ShowInTree = False
            if len(pairs) == 1:             # a hidden copy of the whole body (refplane.datum_ref, convertentities.binder_for)
                was, stay = pairs[0][0], link[0][0] if many else link[0]
                if getattr(user, "FwDatumRef", "") == was.Name:
                    user.FwDatumRef = stay.Name
                if getattr(user, "FWExtRefOf", None) is was:
                    user.FWExtRefOf = stay
            if there and not touched:
                user.purgeTouched()         # it is on the same face
            moves = moves or not there
        except Exception as _fw_err:
            _fw_log("weattach.py:hold", _fw_err)
    return moves


def _relative(user):
    """True for what looks itself where the part stands."""
    return user.TypeId.endswith("SubShapeBinder") and user.Relative


def tidy(doc):
    """Takes out the objects that nothing stands on any more."""
    for stay in stays(doc):
        if not stay.InList:
            doc.removeObject(stay.Name)


def _held(doc, pairs, places, many):
    if not many:                            # a link to one object: all its elements together
        first = places[0]
        if any(p is None or (p["ref"], p["kind"]) != (first["ref"], first["kind"]) for p in places) or first is None:
            return None
        stay = _make(doc, dict(first, items=[i for p in places for i in p["items"]]), pairs[0][0])
        return stay, ["%s%d" % (first["kind"], n + 1) if first["kind"] else "" for n in range(len(places))]
    return [(t, s) if p is None else (_make(doc, p, t), p["kind"] + "1" if p["kind"] else "")
            for (t, s), p in zip(pairs, places)]


def _make(doc, pick, body):
    text = json.dumps(pick)
    for stay in stays(doc):
        if stay.Pick == text and stay.Body is body:         # a plane has two links to its face
            return stay
    stay = doc.addObject("Part::FeaturePython", NAME)
    WeldmentFace(stay)
    if App.GuiUp:
        ViewProviderWeldmentFace(stay.ViewObject)
    stay.Pick = text
    stay.Body = body
    _call(stay)
    shape = shape_of(stay)
    if shape is not None:
        _set(stay, shape)
    stay.purgeTouched()
    return stay


# ---------------------------------------------------------------- while the weldment is built
def stays(doc):
    return sorted((o for o in weplace._ours(doc) if is_stay(o)), key=_at)


def quiet(doc):
    """The bodies are gone for the moment: no reason to rebuild what stands on them."""
    for stay in stays(doc):
        stay.purgeTouched()


def follow(doc, waiting, feature=None):
    """Those of waiting that were made before a feature (all, without one) get the body as it is now. Returns them."""
    from . import wesuppress
    due = [o for o in waiting if feature is None or _at(o) < wetrim.order(feature)]
    moved = False
    for stay in due:
        stay.Body = _tip(doc, json.loads(stay.Pick))
        _call(stay)
        shape = shape_of(stay)
        if shape is not None and _same(shape, stay.Shape) or shape is None and wesuppress.paused(stay):
            stay.purgeTouched()
        else:
            stay.touch()
            moved = True
    if moved:
        werebuild.recompute(doc)
    return due


def _same(a, b):
    if b.isNull() or len(a.Faces) != len(b.Faces) or len(a.Edges) != len(b.Edges) or len(a.Vertexes) != len(b.Vertexes):
        return False
    return all((p.Point - q.Point).Length < 1e-7 for p, q in zip(a.Vertexes, b.Vertexes)) and \
        all((p.CenterOfMass - q.CenterOfMass).Length < 1e-7 for p, q in zip(a.Edges, b.Edges)) and \
        all((p.normalAt(0, 0) - q.normalAt(0, 0)).Length < 1e-7 for p, q in zip(a.Faces, b.Faces))


def flag(doc):
    """What stands on a face that is gone gets the error mark, or loses it."""
    from . import wesuppress
    for stay in stays(doc):
        if "Invalid" in stay.State or shape_of(stay) is None and not wesuppress.paused(stay):
            werebuild.mark(stay)
