# SPDX-License-Identifier: LGPL-2.1-or-later
"""Where a weldment stands in the document.

The members are not in the part's body, the sketches and faces they are made on are. A shape in a body is in the
body's own coordinates: a member that took its line as it stands there missed it when the body, or a group round
it, was moved or turned. Here the picks are read in the document's coordinates, and a member keeps the place its
path's part has (PathPlace). When the part moves later, the members go with it, and so do the points the later
weldment features keep (the face of a gusset, the edges of a chamfer).

Members made before this have no PathPlace. They stay as they were until one of the weldment's pages rebuilds them
or a member's page is closed with OK (adopt).
"""
import json
import re

import FreeCAD as App
import Part

GROUP = "Base"
MODE = "NormalToEdge"
FAR = 1e-9
REF = re.compile(r"\w+:\d+(?:/[\w.]+)*$")       # a body, or a further piece of it ("Member:0/TrimExtend.1", and so on)


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


def still(place):
    return place.isSame(App.Placement(), FAR)


# ---------------------------------------------------------------- reading picks
def place_of(obj):
    """Where the coordinates obj's shape is in stand in the document: its body, with the groups round it. The
    path of a Primary or Secondary Member stands where what it was made on does."""
    from . import smedgegeom
    if obj is None:
        return App.Placement()
    return smedgegeom._body_placement(getattr(obj, "PathFrame", None) or obj)


def placed(shape, place):
    if still(place):
        return shape
    return shape.transformed(place.toMatrix())      # the same faces and edges, standing elsewhere


def shape_of(obj, sub=""):
    """obj's shape, or its element sub, in the document's coordinates."""
    shape = Part.getShape(obj, sub, needSubElement=True) if sub else Part.getShape(obj)
    return placed(shape, place_of(obj))


# ---------------------------------------------------------------- a member and its path
def add_place(obj):
    """Gives a member (Target is its path) the place of its path's part."""
    if "PathPlace" not in obj.PropertiesList:
        obj.addProperty("App::PropertyPlacement", "PathPlace", GROUP, "Where the path's part stands in the document")
        obj.setEditorMode("PathPlace", 2)
    _set_place(obj, place_of(obj.Target[0]))
    watch()


def _set_place(obj, place):
    """FreeCAD's own attachment puts the member at its path in the coordinates of the path's part, again after each
    rebuild. It does so only for a part that was not moved; else position() does, and the part's place is added."""
    obj.PathPlace = place
    mode = MODE if still(place) else "Deactivated"
    if obj.MapMode != mode:
        obj.MapMode = mode


def position(obj):
    """Stands a member (its profile) on its path."""
    place = path_place(obj)
    if still(place):
        obj.positionBySupport()
        return
    engine = Part.AttachEngine(obj.AttacherType)
    engine.readParametersFromFeature(obj)
    engine.Mode = MODE
    obj.Placement = place.multiply(engine.calculateAttachedPlacement(App.Placement()))


def path_place(base):
    place = getattr(base, "PathPlace", None)
    return place if place is not None else App.Placement()


def path_edge(base):
    """The path edge a member (its profile) stands on, in the document's coordinates."""
    target, subs = base.Target
    return placed(target.getSubObject(subs[0]), path_place(base))


def frame_of(base):
    """What a member's path was made on."""
    target = base.Target[0]
    return getattr(target, "PathFrame", None) or target


# ---------------------------------------------------------------- the later weldment features
def _current(doc):
    """False while the document has members made before this, which stand in their part's own coordinates. The later
    features read their picks there too, until the weldment is rebuilt."""
    return not any(type(getattr(o, "Proxy", None)).__name__ == "Profile" and hasattr(o, "Target")
                   and "PathPlace" not in o.PropertiesList for o in doc.Objects)


def source_place(source):
    """Where the coordinates of source, what a later feature is made on, stand in the document."""
    place = place_of(source)
    return place if still(place) or _current(source.Document) else App.Placement()


def solid_of(obj):
    """obj's shape beside the members."""
    return placed(obj.Shape, source_place(obj))


# ---------------------------------------------------------------- the part moves
def _carry(value, step):
    """value (from JSON) with each point and direction kept for a member moved as the member was. step(ref) is
    the move of that member, or None."""
    def triple(x):
        return isinstance(x, list) and len(x) == 3 and all(isinstance(n, (int, float)) for n in x)

    def refs(x):
        return [r for r in x if isinstance(r, str) and REF.match(r)]
    if isinstance(value, dict):
        named = refs([value.get("ref")]) or refs(value.get("order") or [])
        move = step(named[0]) if named else None
        out = {}
        for k, v in value.items():
            if move is not None and k in ("point", "center") and triple(v):
                out[k] = list(move.multVec(App.Vector(*v)))
            elif move is not None and k in ("normal", "dir") and triple(v):
                out[k] = list(move.Rotation.multVec(App.Vector(*v)))
            else:
                out[k] = _carry(v, step)
        return out
    if isinstance(value, list):         # [member, point] of a chamfer, [point, member] of a Secondary Member
        named = refs(value)
        move = step(named[0]) if named else None
        return [list(move.multVec(App.Vector(*v))) if move is not None and triple(v) else _carry(v, step)
                for v in value]
    return value


def _carry_instances(pattern, step):
    """The copies of a connection element: each placement leads from the seed's corner to the copy's, so it changes
    with the move of both."""
    def move_of(key):
        return next((m for m in map(step, re.findall(r"\w+:\d+", key)) if m is not None), App.Placement())
    try:
        found = json.loads(pattern.Instances or "[]")
        seed = move_of(getattr(pattern.Seed, "CornerKey", "") or "").inverse()
        for one in found:
            place = App.Placement(App.Matrix(*one["matrix"]))
            one["matrix"] = list(move_of(one["key"]).multiply(place).multiply(seed).toMatrix().A)
        text = json.dumps(found)
        if text != pattern.Instances:
            pattern.Instances = text
    except Exception as _fw_err:
        _fw_log("weplace.py:instances", _fw_err)


_OURS = {}      # document's name: the names of its weldment features, until an object is made or deleted there
_DONE = {}      # document's name: the names of what its running rebuild has rebuilt


def _ours(doc):
    names = _OURS.get(doc.Name)
    if names is None:       # a look at every object: once, not for each part that moves in an assembly
        names = _OURS[doc.Name] = [o.Name for o in doc.Objects if type(getattr(o, "Proxy", None)).__module__.rsplit(
            ".", 1)[-1].startswith("we") or o.TypeId == "Part::Mirroring" and "WeldMirrorSource" in o.PropertiesList]
    return [o for o in map(doc.getObject, names) if o is not None]


def _touch_made_on_part(ours):
    """Cuts, trim planes, gussets and beads made on the part itself read it again."""
    for o in ours:
        if any(getattr(o, p, None) for p in ("Source", "Profile", "CutFeature")) or any(
                '"obj"' in (getattr(o, p, None) or "") for p in ("Faces", "Paths")):
            o.touch()


def follow(doc):
    """A part of doc was moved: the weldment made on it goes with it."""
    from . import wemember
    ours = _ours(doc)
    if not ours:
        return
    from . import weattach
    weattach.hold(doc)
    for stay in weattach.stays(doc):
        stay.touch()
    _touch_made_on_part(ours)
    moved = {}
    for o in ours:
        if "PathPlace" in o.PropertiesList and getattr(o, "Target", None):
            now = place_of(o.Target[0])
            if not now.isSame(o.PathPlace, FAR):
                moved[o.Name] = now.multiply(o.PathPlace.inverse())
                _set_place(o, now)          # the member is made again there at the next recompute
    if not moved:
        return
    for sm in wemember.structural_members(doc):
        move = next((moved[m.Name] for m in sm.Members if m.Name in moved), None)
        for m in sm.Members if move is not None else ():
            if m.TypeId == "Part::Feature" and m.Name.startswith(("MemberEnd", "MemberFill")):
                m.Placement = move.multiply(m.Placement)
    _carry_all(doc, ours, moved)


def adopt(doc):
    """Before the members of doc are made again: if they were made before this, they will now stand where their part
    does, and the points kept for them go along."""
    from . import wemember, westructure
    if _current(doc):
        return False
    ours = _ours(doc)
    _touch_made_on_part(ours)
    moved = {}
    for sm in wemember.structural_members(doc):
        made = type(sm.Proxy).__name__ in ("PrimaryMember", "SecondaryMember")
        for m in sm.Members:
            if "PathPlace" in m.PropertiesList or not getattr(m, "Target", None):
                continue
            place = place_of(westructure._frame(sm) if made else m.Target[0])
            if not still(place):
                moved[m.Name] = place
    if moved:
        _carry_all(doc, ours, moved)
    return True


def settle(doc):
    """OK on a member's page: a weldment made before this goes to its part's place."""
    from . import wemember
    if not _current(doc):
        wemember.refresh(doc)


def _carry_all(doc, ours, moved):
    """Moves the points and directions the later features keep. moved: {member's name: its move}."""
    from . import wecopies, wemember, wetrim

    def step(ref):
        name, k = wetrim.member_of(ref)
        sm = doc.getObject(name)
        if sm is None or not wemember.is_structural_member(sm) or k >= len(sm.Bodies):
            return None
        base = wetrim.base_of(sm.Bodies[k])
        if base is not None:
            return moved.get(base.Name)
        return next((moved[m.Name] for m in sm.Members if m.Name in moved), None)       # an arc, a merged chain
    for o in ours:
        for prop in o.PropertiesList:
            kind = o.getTypeIdOfProperty(prop)
            if kind == "App::PropertyStringList" and any(text[:1] == "{" for text in getattr(o, prop)):
                setattr(o, prop, [json.dumps(_carry(json.loads(text), step)) if text[:1] == "{" else text
                                  for text in getattr(o, prop)])
            if kind != "App::PropertyString":
                continue
            text = getattr(o, prop)
            if text[:1] not in ("[", "{"):
                continue
            try:
                value = json.loads(text)
                if prop == "Points" and getattr(o, "TrimmedBody", None) is not None:        # a chamfered member
                    base = wetrim.base_of(o)
                    move = moved.get(base.Name) if base is not None else None
                    new = [dict(p, point=list(move.multVec(App.Vector(*p["point"])))) if isinstance(p, dict)
                           else list(move.multVec(App.Vector(*p))) for p in value] if move is not None else value
                else:
                    new = _carry(value, step)
                if new != value:
                    setattr(o, prop, json.dumps(new))
            except Exception as _fw_err:
                _fw_log("weplace.py:carry", _fw_err)
        source = wecopies.source_of(o)
        base = wetrim.base_of(source) if source is not None else None
        if base is not None and base.Name in moved:
            move = moved[base.Name]
            if "Move" in o.PropertiesList:                          # the next member of a pattern of bodies
                o.Move = move.multiply(o.Move).multiply(move.inverse())
            else:                                                   # a mirrored body: its plane
                o.Base, o.Normal = move.multVec(o.Base), move.Rotation.multVec(o.Normal)
        if getattr(o, "Seed", None) is not None and "Instances" in o.PropertiesList:     # Connection Element Pattern
            _carry_instances(o, step)
        if getattr(o, "UseThrough", False) and getattr(o, "A", None) is not None:
            base = wetrim.base_of(o.A)
            if base is not None and base.Name in moved:
                o.Through = moved[base.Name].multVec(o.Through)


_BACK = {}      # document's name: the objects its running Undo or Redo brought back


def _show_again(name, back):
    """The members an Undo brought back are shown. FreeCAD hides what depends on a sketch while it is edited: those that
    were made again as the sketch closed had been taken out hidden. A shape that a later feature took over is hidden: it
    can come back shown, as a second body in the place of the member."""
    from . import wemember, weplates, werebuild, wetrim
    doc = App.listDocuments().get(name)
    if doc is None or doc.HasPendingTransaction:
        return
    members, features = wemember.structural_members(doc), wetrim.chain(doc)
    tips = {wetrim.current_tip(doc, ref) for sm in members for ref in wetrim.refs_of(sm)} | set(weplates.shown(doc))
    for shape in [m for sm in members for m in sm.Members] + [o for te in features for o in te.Created]:
        view, newest = shape.ViewObject, shape in tips
        if shape.Name in back and view.Visibility != newest:
            view.Visibility = newest
        if shape.Name in back and "ShowInTree" in view.PropertiesList and view.ShowInTree != newest:
            view.ShowInTree = newest
    werebuild.flag(doc)


class _Watch:
    """Sees a body or a group move. All that follow() changes is in the move's own Undo step."""

    def slotCreatedObject(self, obj):
        doc = obj.Document
        _OURS.pop(doc.Name, None)
        if doc.Transacting:
            _BACK.setdefault(doc.Name, set()).add(obj.Name)
        elif obj.TypeId.startswith("PartDesign::"):
            from . import weattach, webodycut
            webodycut.made(obj)
            if obj.TypeId == "PartDesign::ShapeBinder":
                weattach.made(obj)

    def slotDeletedObject(self, obj):
        _OURS.pop(obj.Document.Name, None)

    def slotDeletedDocument(self, doc):
        for kept in (_OURS, _BACK, _DONE):
            kept.pop(doc.Name, None)
        from . import weattach, webodycut, weldnext
        webodycut.closed(doc.Name)
        weldnext.closed(doc.Name)
        weattach.closed(doc.Name)

    def slotChangedObject(self, obj, prop):
        if prop in ("Proxy", "WeldMirrorSource"):
            _OURS.pop(obj.Document.Name, None)
        if prop not in ("Placement", "Group") or not hasattr(obj, "Group") \
                or prop == "Group" and obj.TypeId == "PartDesign::Body":
            return
        doc = obj.Document
        if doc is None or doc.Transacting or doc.Restoring:
            return
        try:
            follow(doc)
        except Exception as _fw_err:
            _fw_log("weplace.py:follow", _fw_err)

    def slotBeforeRecomputeDocument(self, doc):
        _DONE.pop(doc.Name, None)

    def slotRecomputedObject(self, obj):
        _DONE.setdefault(obj.Document.Name, set()).add(obj.Name)

    def slotRecomputedDocument(self, doc):
        done = _DONE.pop(doc.Name, set())
        try:
            if _ours(doc):
                from . import werebuild
                werebuild.after_recompute(doc, done)
        except Exception as _fw_err:
            _fw_log("weplace.py:recomputed", _fw_err)

    def slotUndoDocument(self, doc):
        """The members were not in the step when the part's move was recomputed after it."""
        back = _BACK.pop(doc.Name, ())
        if back or _ours(doc):          # error marks are no part of an Undo step
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda name=doc.Name: _show_again(name, back))
        if any("PathPlace" in o.PropertiesList and "Touched" in o.State for o in doc.Objects):
            from PySide import QtCore
            name = doc.Name

            def again():
                d = App.listDocuments().get(name)
                if d is not None and not d.HasPendingTransaction:
                    d.recompute()
            QtCore.QTimer.singleShot(0, again)

    slotRedoDocument = slotUndoDocument


_WATCH = []


def watch():
    if not _WATCH:
        _WATCH.append(_Watch())
        App.addDocumentObserver(_WATCH[0])
