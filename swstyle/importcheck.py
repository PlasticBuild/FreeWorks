# SPDX-License-Identifier: LGPL-2.1-or-later
"""Features on an imported body must not damage it or take away more than they should.

An imported body (SLDPRT, STEP, IGES ...) keeps the faces and edges of the program that wrote it: a hole's rim
in two pieces, a wall in three. Two things go wrong when FreeCAD builds on such a body, and neither is reported:

1. Refine. FreeCAD merges faces and edges after every cut ("Refine", on by default). On some imported bodies it
   joins two spline edges into one of no length and stretches the corner tolerance to centimetres. It does so
   IN PLACE, on corners the imported body itself shares, so every later cut of that part is wrong as well.
   Here a feature on an imported body is built without Refine, and the merge is tried on a copy first. When the
   copy comes out clean the feature is refined as usual. When it does not, the feature keeps its unmerged faces.
2. The cut itself. OpenCascade now and then drops part of the body, or leaves material inside the cut. After a
   rebuild every changed feature on an imported body is compared with the body before it and with its tool: a
   point just under or over each face near the tool says whether the material there is right.

When OK finds a wrong result, the feature is built once more with a small tolerance, which cures some of them. A
feature that still fails the check has a red mark and a row in What's Wrong, and OK keeps its page open and says why.
Parts without an imported body are not looked at: the first test on every feature is the type of its body's base.

Switches (Mod/FreeWorks): ImportedBodyRefine, ImportedBodyCheck. FW_IMPORT_REFINE=0 / FW_IMPORT_CHECK=0 for tests.
"""

import os
import tempfile
import time

import FreeCAD as App

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
MERGE = "FwMergeFaces"      # on a feature built without Refine: merge its faces when a copy comes out clean
WRONG = "FwWrongResult"     # on a feature whose result is wrong: the reason, saved with the file

TOL_FLOOR = 0.005           # mm: a corner tolerance below this is never called damaged
TOL_GROWTH = 3.0            # a merge may raise the largest corner tolerance this many times
SLACK = 1e-4                # mm between the faces of a tool and the body, for a second try
MAX_FACES = 24              # changed faces looked at per feature, the largest first
MAX_TOOL = 8                # faces of the tool looked for in the result
MAX_ASKED = 3               # of those, points looked up in the whole solid (5 to 15 ms each)
SLICE = 0.08                # seconds of checking per event loop turn after a rebuild

GONE = "This feature removed the whole imported body. FreeCAD could not calculate it: change its size or position a little, or delete it."
LOST = "This feature also removed material outside its own shape. FreeCAD could not calculate it on this imported body: change its size or position a little."
LEFT = "This feature did not change all of the imported body it goes through. FreeCAD could not calculate it: change its size or position a little."
PART = "This feature is missing some of its own shape. FreeCAD could not calculate it on this imported body: change its size or position a little."
FAULTY = "The result has a faulty face, so later features may fail. FreeCAD could not calculate this cleanly on the imported body: change its size or position a little."

ADDS = ("PartDesign::Pad", "PartDesign::Revolution", "PartDesign::Additive")
CUTS = ("PartDesign::Pocket", "PartDesign::Groove", "PartDesign::Hole", "PartDesign::Subtractive")
ROUNDS = {"PartDesign::Fillet": ("Radius",), "PartDesign::Chamfer": ("Size", "Size2")}

TIMES = {"merge": 0.0, "check": 0.0}    # for the checks
_seen = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level)."""
    if site not in _seen:
        _seen.add(site)
        App.Console.PrintLog("FreeCAD importcheck %s: %s\n" % (site, err))


def _on(name, env):
    if os.environ.get(env) == "0":
        return False
    return App.ParamGet(PARAMS).GetBool(name, True)


def refine_on():
    return _on("ImportedBodyRefine", "FW_IMPORT_REFINE")


def check_on():
    return _on("ImportedBodyCheck", "FW_IMPORT_CHECK")


def body_of(obj):
    """The body of a PartDesign feature when it starts from an imported solid, else None."""
    try:
        if not obj.TypeId.startswith("PartDesign::"):
            return None
        body = obj.getParentGeoFeatureGroup()
        base = getattr(body, "BaseFeature", None)
        return body if base is not None and base.TypeId == "Part::Feature" else None
    except Exception:
        return None


def _solid_feature(obj):
    return hasattr(obj, "BaseFeature") and obj.TypeId not in ("PartDesign::Body", "PartDesign::FeatureBase")


def _being_restored(doc):
    return bool(getattr(doc, "Restoring", False) or getattr(doc, "Transacting", False))


# ------------------------------------------------------------------------------------------------ Refine

def _unrefined(obj):
    """Takes Refine off a feature before FreeCAD builds it, and remembers that its faces may be merged."""
    waiting = "Touched" in obj.State
    if MERGE not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", MERGE, "Part Design",
                        "Merge faces when that does not damage the imported body", 0, False, True)
    setattr(obj, MERGE, True)
    obj.Refine = False
    if not waiting:
        obj.purgeTouched()


_sounds = None           # while secondtry looks at a feature: the shapes that were asked for and the answers, each is asked for twice or more


def sound(shape):
    """isValid(), but not fooled by the mesh of a shape that has been on the screen. FreeCAD also checks the mesh's
    lines against the edges, so that a right solid reads as broken once it was drawn. A copy has no mesh."""
    for known, right in _sounds or ():
        if known.isSame(shape):
            return right
    from . import soundshape
    right = soundshape.sound(shape) or shape.copy().isValid()
    if _sounds is not None:
        _sounds.append((shape, right))
    return right


def _corner(shape):
    """The largest corner tolerance of a shape."""
    import Part
    return shape.getTolerance(1, Part.Vertex)


class _State(object):
    """How sound a body was before features were built on it. FreeCAD's fillet, chamfer and merge change the corners
    of the shape they start from, so asking the shape afterwards is too late."""

    def __init__(self, shape, valid=None):
        self.shape, self.corner = shape, _corner(shape)
        self.valid = sound(shape) if valid is None else valid


_states = []        # of the last results found right
_roots = {}         # (document, imported object) -> (_State, an untouched copy, the damaged shapes it replaced)


def _root(body):
    """The imported solid of a body, looked at and copied the first time it is seen."""
    src = body.BaseFeature
    key = (src.Document.Name, src.Name)
    row = _roots.get(key)
    # Cancel and Undo can bring a damaged shape back: it is still the same imported solid
    if row is None or not any(shape.isPartner(src.Shape) for shape in [row[0].shape] + row[2]):
        copy = src.Shape.copy()
        copy.Tag = 0            # so that its elements keep their names when it is put back
        row = _roots[key] = (_State(src.Shape), copy, [])
    return row


def _state_before(shape):
    for state in [row[0] for row in _roots.values()] + _states:
        if state.shape.isPartner(shape):
            return state
    return _State(shape)


def _heal(body):
    """Puts the imported solid back when a feature damaged it in place. Its elements keep their names and nothing
    is rebuilt: the features on it are as they were built."""
    src = body.BaseFeature
    state, copy, damaged = _root(body)
    if _corner(src.Shape) <= max(TOL_FLOOR, TOL_GROWTH * state.corner) and (not state.valid or sound(src.Shape)):
        return False
    first = [o for o in body.Group if o.TypeId == "PartDesign::FeatureBase"]
    if src.Shape.ElementMapSize or "Touched" in src.State or any("Touched" in o.State for o in first):
        return False
    old = src.Shape
    place = src.Placement
    src.Shape = copy.copy()
    src.Placement = place
    src.purgeTouched()
    for obj in first:
        obj.recompute()
        obj.purgeTouched()
        for key, row in list(_known.items()):
            if row[1].isPartner(old):
                _known[key] = (row[0], obj.Shape, row[2])
    fresh = _State(src.Shape, state.valid)
    fresh.corner = state.corner
    _roots[(src.Document.Name, src.Name)] = (fresh, copy, (damaged + [old])[-6:])
    HEALED[0] += 1
    return True


HEALED = [0]        # for the checks


def _room(shape):
    """The box a shape lies in, with some room: once a shape was drawn FreeCAD measures its mesh, and a curved face
    bulges out of that."""
    box = shape.BoundBox
    box.enlarge(1e-3 + 0.05 * box.DiagonalLength)
    return box


class _Change(object):
    """The faces a feature changed: those of the body before it that are gone (old) and those it made (new)."""

    def __init__(self, base, after):
        self.base, self.after = base, after
        kept = {}
        for face in after.Faces:
            kept.setdefault(face.hashCode(), []).append(face)
        self.old, self.same = [], []
        for face in base.Faces:
            rest = kept.get(face.hashCode(), [])
            for i, other in enumerate(rest):
                if other.isSame(face):
                    self.same.append(rest.pop(i))
                    break
            else:
                self.old.append(face)
        self.new = [(f, _room(f)) for rest in kept.values() for f in rest]

    def fits(self, base, after):
        return self.base.isPartner(base) and self.after.isPartner(after)


_changes = []       # the last few


def _change(base, after):
    for row in _changes:
        if row.fits(base, after):
            return row
    row = _Change(base, after)
    _changes.append(row)
    del _changes[:-4]
    return row


def _one_surface(one, two):
    """True when two faces lie on the same plane or cylinder, the surfaces FreeCAD merges."""
    a, b = one.Surface, two.Surface
    if a.TypeId != b.TypeId:
        return False
    if a.TypeId == "Part::GeomPlane":
        return abs(a.Axis.dot(b.Axis)) > 1 - 1e-9 and abs(a.Axis.dot(b.Position - a.Position)) < 1e-4
    if a.TypeId == "Part::GeomCylinder":
        return (abs(a.Radius - b.Radius) < 1e-4 and abs(a.Axis.dot(b.Axis)) > 1 - 1e-9
                and (b.Center - a.Center).cross(a.Axis).Length < 1e-4)
    return False


def _joins(change):
    """True when a new face continues a neighbour, as when a boss ends flush with the part."""
    others = [(f, f.BoundBox) for f in change.same] if change.new else []
    for i, (face, box) in enumerate(change.new):
        near = None
        for other, room in change.new[i + 1:] + others:
            if not box.intersect(room) or not _one_surface(face, other):
                continue
            if near is None:
                near = face.Edges
            if any(e.isSame(x) for x in other.Edges for e in near):
                return True
    return False


def _replica(shape):
    """A copy that shares nothing with shape, but in which corners, edges and surfaces are shared as in shape. With
    copy() each face gets a surface of its own, and damage done through a common surface would not show."""
    import Part
    out = Part.Shape()
    handle, path = tempfile.mkstemp(".bin", "fw-merge-")
    os.close(handle)
    try:
        shape.exportBinary(path)
        out.importBinary(path)
    except Exception as err:
        _fw_log("importcheck.py:replica", err)
    finally:
        os.remove(path)
    if out.isNull():        # no such file could be written: the text form keeps nearly everything too
        out.importBrepFromString(shape.exportBrepToString(), False)
    return out


def _trial_merge(shape):
    """(merged, harmless): shape with its faces merged, made on a copy. merged is None when no face goes away or the
    result is damaged. harmless is True when merging shape itself, in place, cannot hurt the part it was made from:
    no corner is stretched, no old face breaks, and only flat faces were joined. (Joining the
    pieces of a round wall in place can break that wall in the part before the feature: they share its surface.)"""
    copy = shape.copy()
    try:
        merged = copy.removeSplitter()
    except Exception:
        return None, False
    if merged.isNull() or merged.countElement("Face") >= copy.countElement("Face") \
            or merged.countElement("Solid") != copy.countElement("Solid"):
        return None, False
    limit = max(TOL_FLOOR, TOL_GROWTH * _corner(shape))
    change = _Change(copy, merged)
    if _corner(merged) > limit or not all(f.isValid() for f, _box in change.new):
        return None, False
    return merged, _corner(copy) <= limit and all(f.Surface.TypeId == "Part::GeomPlane" and f.isValid()
                                                  for f in change.old)


def _clean_merge(shape, base):
    """True when merging the faces of shape, in place, takes faces away and does no damage, neither to the result nor
    to base, the part before the feature. FreeCAD's own features cannot be given a merged copy, so this is asked on
    a replica of both."""
    import Part
    if _trial_merge(shape)[0] is None:
        return False
    before = base.copy(True, False)         # without its display mesh, which can make a sound face read as broken
    if before.isNull() or not base.Faces:
        return False
    copy, kept = _replica(Part.makeCompound([shape, base])).SubShapes
    if copy.removeSplitter().isNull() or _corner(kept) > max(TOL_FLOOR, TOL_GROWTH * _corner(before)):
        return False
    broken = [i for i, f in enumerate(kept.Faces) if not f.isValid()]
    return not broken or not any(f.isValid() for i, f in enumerate(before.Faces) if i in broken)


_busy = set()


def _merge_faces(obj):
    """Refines a feature that was built without Refine, when its new faces join others and a copy came out clean."""
    shape, base = obj.Shape, getattr(obj.BaseFeature, "Shape", None)
    if base is None or base.isNull() or shape.isNull() or not shape.Solids:
        return False
    if not _joins(_change(base, shape)) or not _clean_merge(shape, base):
        return False
    key = (obj.Document.Name, obj.Name)
    _busy.add(key)
    try:
        obj.purgeTouched()
        obj.Refine = True
        obj.recompute()
    finally:
        obj.Refine = False
        obj.purgeTouched()
        _busy.discard(key)
    return True


# ------------------------------------------------------------------------------------------------- check

def _under(face, room=None):
    """(point on the face, normal) well inside the face's outline and in a box, or None."""
    a, b, c, d = face.ParameterRange
    for i, j in ((.5, .5), (.3, .4), (.7, .6), (.4, .75), (.6, .2), (.15, .5), (.85, .5), (.5, .1), (.5, .9),
                 (.1, .1), (.9, .9), (.1, .9), (.9, .1), (.05, .5), (.95, .5)):
        u, v = a + (b - a) * i, c + (d - c) * j
        try:
            if face.isPartOfDomain(u, v):
                point = face.valueAt(u, v)
                if room is None or room.isInside(point):
                    return point, face.normalAt(u, v)
        except Exception:
            continue
    return None


def _inside(solids, point, tol, edge=True):
    return any(s.isInside(point, tol, edge) for s in solids)


def _still_on(faces, point, tol):
    """True when a point of an old face is on one of the new faces."""
    for face, box in faces:
        if not (box.XMin - tol <= point.x <= box.XMax + tol and box.YMin - tol <= point.y <= box.YMax + tol
                and box.ZMin - tol <= point.z <= box.ZMax + tol):
            continue
        try:
            surface = face.Surface
            u, v = surface.parameter(point)
            if surface.value(u, v).distanceToPoint(point) <= tol and face.isPartOfDomain(u, v):
                return True
        except Exception:
            continue
    return False


def _tool(obj):
    """The solids a feature adds or removes, where the body has them."""
    tool = getattr(obj, "AddSubShape", None)
    if tool is None or tool.isNull() or not tool.Solids:
        return None
    tool = tool.copy()
    tool.Placement = obj.Placement.multiply(tool.Placement)
    return tool


def _kind(obj):
    kind = obj.TypeId
    if kind in ROUNDS:
        return "round"
    if kind.startswith(CUTS):
        return "cut"
    if kind.startswith(ADDS):
        return "add"
    return "other"


def _size(obj):
    """The radius of a fillet, the longer side of a chamfer."""
    return max(float(getattr(getattr(obj, name, 0.0), "Value", 0.0)) for name in ROUNDS[obj.TypeId])


def verdict(obj):
    """None when the feature's result fits the body before it and its tool, else (what, text): "gone", "lost",
    "left", "part" or "faulty"."""
    base = getattr(getattr(obj, "BaseFeature", None), "Shape", None)
    after = obj.Shape
    if base is None or base.isNull() or not base.Solids or getattr(obj, "Suppressed", False):
        return None
    if after.isNull() or not after.Solids:
        return "gone", GONE
    kind = _kind(obj)
    tool = _tool(obj) if kind in ("cut", "add") else None
    if tool is None and after.isPartner(base):
        return None
    if tool is not None or kind == "round":
        change = _change(base, after)
        wrong = (tool is not None and _tool_wrong(change, tool, kind)
                 or _faces_wrong(change, tool, kind, 3.0 * _size(obj) if kind == "round" else 0.0))
        if wrong:
            return wrong, {"lost": LOST, "left": LEFT, "part": PART}[wrong]
    state = _state_before(base)
    if not sound(after):
        # a broken result can also be an empty one: a solid with faces and no volume
        if abs(after.Volume) <= 1e-6 * abs(base.Volume):
            return "gone", GONE
        return ("faulty", FAULTY) if state.valid else None
    if kind == "round" and _corner(after) > max(0.05, 0.5 * _size(obj), TOL_GROWTH * state.corner):
        return "faulty", FAULTY         # corners as wide as the fillet itself: what comes next goes wrong there
    _states.append(_State(after, True))
    del _states[:-64]
    return None


def _tool_wrong(change, tool, kind):
    """"left" when the body still has material inside a cut's tool, "part" when a boss's is not full, else None."""
    after, tools = change.after, tool.Solids
    depth, room = _depth(change.base), _room(tool)
    # no face of the result may have material under it (a cut) or air over it (a boss) inside the tool
    side, what = (-depth, "left") if kind == "cut" else (depth, "part")
    for face, box in change.new + [(f, _room(f)) for f in change.same]:
        if not box.intersect(room):
            continue
        at = _under(face, room)
        if at is None:
            continue
        point = at[0] + at[1] * side
        if (_inside(tools, point, 2 * depth, False) and _off(tool, point) > 2 * depth
                and _inside(after.Solids, point, 0.1 * depth) == (kind == "cut")):
            return what
    # a tool that did nothing at all leaves no such face: its own faces should be in the result
    room, asked = _room(after), 0
    for face in sorted(tool.Faces, key=lambda f: -f.BoundBox.DiagonalLength)[:MAX_TOOL]:
        at = _under(face, room if kind == "cut" else None)
        if at is None or _still_on(change.new, at[0], 0.1 * depth):
            continue
        inner = at[0] - at[1] * depth
        there = False
        if room.isInside(inner):
            if asked >= MAX_ASKED:
                break
            asked += 1
            there = _inside(after.Solids, inner, 0.1 * depth)
        if there == (kind == "cut") and _inside(tools, inner, 0.1 * depth, False):
            return what
    return None


def _depth(base):
    """How far under a face a point is looked at."""
    return max(1e-3, min(base.BoundBox.DiagonalLength * 1e-4, 0.02))


def _faces_wrong(change, tool, kind, reach):
    """"lost" when material is gone where the feature did not go, else None.
    reach: how far from an edge a fillet or chamfer may take material away."""
    if not change.old:
        return None
    base, after = change.base, change.after
    depth = _depth(base)
    olds, nows = base.Solids, after.Solids
    tools, box = (tool.Solids, _room(tool)) if tool is not None else ([], None)
    for face in sorted(change.old, key=lambda f: -f.BoundBox.DiagonalLength)[:MAX_FACES]:
        at = _under(face)
        if at is None:
            continue
        point, normal = at
        inner = point - normal * depth
        near = box is not None and box.isInside(inner)
        if _still_on(change.new, point, 0.1 * depth):
            continue
        # the face is gone here: right where the feature went, wrong elsewhere
        if kind == "cut" and near and _inside(tools, inner, 2 * depth):
            continue
        if _inside(nows, inner, 0.1 * depth) or not _inside(olds, inner, 0.1 * depth):
            continue
        if kind == "round" and inner.distanceToPoint(_nearest(after, inner)) <= reach:
            continue
        return "lost"
    return None


def _nearest(shape, point):
    import Part
    return shape.distToShape(Part.Vertex(point))[1][0][0]


def _off(shape, point):
    """How far a point is from the skin of a shape."""
    import Part
    return min(shell.distToShape(Part.Vertex(point))[0] for shell in shape.Shells)


_known = {}     # (document, feature) -> (its shape, the shape before it, verdict)


def checked(obj):
    """verdict(), once per result."""
    from . import wildface
    why = wildface.fault(obj)
    if why:
        return "lost", why          # it can stand for the part before it, which has no fault
    key = (obj.Document.Name, obj.Name)
    base = getattr(getattr(obj, "BaseFeature", None), "Shape", None)
    row = _known.get(key)
    if row is not None and base is not None and row[0].isPartner(obj.Shape) and row[1].isPartner(base):
        return row[2]
    start = time.perf_counter()
    try:
        found = verdict(obj)
    except Exception as err:
        _fw_log("verdict", err)
        found = None
    TIMES["check"] += time.perf_counter() - start
    if base is not None:
        _known[key] = (obj.Shape, base, found)
        if found or _kind(obj) not in ("cut", "add"):
            try:
                _heal(body_of(obj))
            except Exception as err:
                _fw_log("heal", err)
    return found


def text(obj):
    """Why the result of this feature is wrong, "" when it is right."""
    try:
        from . import axisside, uptoends        # a wrong axis, or an extrude that does not end on its face, on any body
        return getattr(obj, WRONG, "") or uptoends.text(obj) or axisside.text(obj)
    except Exception:
        return ""


def _mark(obj, found, quiet=False):
    words = found[1] if found else ""
    if words == getattr(obj, WRONG, ""):
        return False
    waiting = "Touched" in obj.State
    if WRONG not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", WRONG, "Part Design", "Why the result is wrong", 0, False, True)
    setattr(obj, WRONG, words)
    if not waiting:
        obj.purgeTouched()
    if words and not quiet:
        App.Console.PrintWarning("FreeCAD: %s: %s\n" % (obj.Label, words))
    return True


# ---------------------------------------------------------------------------------------------- observer

_queue = {}         # document -> names of the features rebuilt since the last check
_strained = {}      # document -> names of the bodies whose imported solid a feature may have damaged


def _half_done(obj):
    """A drafted extrude is built twice: the first, straight shape is not looked at."""
    try:
        from . import draftends
        return bool(draftends.busy(obj) or draftends.pending(obj))
    except Exception:
        return False


class _Observer(object):
    def slotChangedObject(self, obj, prop):
        if prop != "BaseFeature" or not getattr(obj, "Refine", False):
            return
        try:
            body = body_of(obj)
            if body is None or _being_restored(obj.Document):
                return
            _root(body)
            if refine_on():
                _unrefined(obj)
        except Exception as err:
            _fw_log("new feature", err)

    def slotBeforeRecomputeDocument(self, doc):
        try:
            bodies = [b for b in doc.findObjects("PartDesign::Body")
                      if b.BaseFeature is not None and b.BaseFeature.TypeId == "Part::Feature"]
            if not bodies or _being_restored(doc):
                return
            for body in bodies:
                _root(body)
                for obj in body.Group if refine_on() else ():
                    if getattr(obj, "Refine", False) and obj.TypeId.startswith("PartDesign::"):
                        _unrefined(obj)
        except Exception as err:
            _fw_log("before rebuild", err)

    def slotRecomputedObject(self, obj):
        if body_of(obj) is None or not _solid_feature(obj):
            return
        doc = obj.Document
        if (doc.Name, obj.Name) in _busy or _being_restored(doc) or _half_done(obj):
            return
        try:
            if _kind(obj) not in ("cut", "add"):
                _strained.setdefault(doc.Name, set()).add(body_of(obj).Name)
            if "Invalid" in obj.State or getattr(obj, "Suppressed", False):
                _mark(obj, None)
                return
            if getattr(obj, MERGE, False) and not obj.Refine and refine_on():
                start = time.perf_counter()
                _merge_faces(obj)
                TIMES["merge"] += time.perf_counter() - start
            names = _queue.setdefault(doc.Name, [])
            if obj.Name not in names:
                names.append(obj.Name)
        except Exception as err:
            _fw_log("rebuilt", err)

    def slotRecomputedDocument(self, doc):
        if not _queue.get(doc.Name) and not _strained.get(doc.Name):
            return
        if not App.GuiUp:
            check_waiting(doc.Name)
            return
        _later(doc.Name)

    def _brought_back(self, doc):
        """Undo, Redo and Cancel: a damaged imported solid that came back with them is replaced again."""
        try:
            names = [key[1] for key, row in _roots.items() if key[0] == doc.Name and row[2]]
            bodies = [b.Name for b in doc.findObjects("PartDesign::Body")
                      if b.BaseFeature is not None and b.BaseFeature.Name in names] if names else []
            if bodies and check_on():
                _strained.setdefault(doc.Name, set()).update(bodies)
                if App.GuiUp:
                    _later(doc.Name)
                else:
                    check_waiting(doc.Name)
        except Exception as err:
            _fw_log("brought back", err)

    slotUndoDocument = slotRedoDocument = slotAbortTransaction = _brought_back

    def slotDeletedDocument(self, doc):
        _queue.pop(doc.Name, None)
        _strained.pop(doc.Name, None)
        for table in (_known, _roots):
            for key in [k for k in table if k[0] == doc.Name]:
                table.pop(key, None)


def _later(name, wait=0):
    from PySide import QtCore
    QtCore.QTimer.singleShot(wait, lambda: check_waiting(name, SLICE))


def check_waiting(name, seconds=None):
    """Checks the features rebuilt since the last time, in slices so that the window stays alive. A feature whose
    page is open is checked when its OK is pressed."""
    names = _queue.get(name) or []
    doc = App.listDocuments().get(name)
    if doc is None or not check_on():
        _queue.pop(name, None)
        _strained.pop(name, None)
        return
    if App.GuiUp:
        from . import whatswrong
        if doc.Recomputing or whatswrong._page_open():
            _later(name, 300)
            return
    start, changed = time.perf_counter(), False
    while names:
        obj = doc.getObject(names.pop(0))
        if obj is None or "Invalid" in obj.State:
            continue
        changed = _mark(obj, checked(obj)) or changed
        if seconds is not None and names and time.perf_counter() - start > seconds:
            _later(name)
            break
    if not names:
        _queue.pop(name, None)
        for body in [doc.getObject(n) for n in _strained.pop(name, ())]:
            if body is not None and body.BaseFeature is not None:
                _heal(body)
    if changed and App.GuiUp:
        from . import whatswrong
        whatswrong.after_recompute(doc)


def refusal(obj):
    """What OK on the feature's page says when the result is wrong, else None."""
    if obj is None or body_of(obj) is None or not _solid_feature(obj) or not check_on():
        return None
    if "Touched" in obj.State:
        obj.Document.recompute()
    if "Invalid" in obj.State:
        return None             # FreeCAD's own error has its own words
    found = checked(obj)
    if found and _second_try(obj):
        return None
    return found[1] if found else None


def _second_try(obj):
    """Build a wrong feature again with SLACK mm between its faces and the body's. OpenCascade then finds where they cross
    on some bodies whose edges lie a little off their faces. True when that comes out right; else all is as it was."""
    try:
        before = obj.FuzzyTolerance
        if _tool(obj) is None or before >= SLACK:
            return False
        obj.FuzzyTolerance = SLACK
        obj.Document.recompute()
        if "Invalid" not in obj.State and checked(obj) is None:
            App.Console.PrintLog("FreeCAD: %s: built with a tolerance of %g mm\n" % (obj.Label, SLACK))
            return True
        obj.FuzzyTolerance = before
        obj.Document.recompute()
    except Exception as err:
        _fw_log("second_try", err)
    return False


# ------------------------------------------------------------------------------------------------ window

def _patch():
    """The red mark, the tooltip and What's Wrong know a wrong result."""
    from . import fmtree, rebuilderrors, whatswrong
    if getattr(whatswrong.errors, "_fw_importcheck", False):
        return

    def errors(doc, _old=whatswrong.errors):
        found = list(_old(doc))
        have = {o.Name for o, _t in found}
        for obj in doc.Objects:
            words = text(obj)
            if words and obj.Name not in have and not whatswrong._rolled_back(obj):
                found.append((obj, words))
        order = {o.Name: i for i, o in enumerate(doc.Objects)}
        found.sort(key=lambda row: order.get(row[0].Name, 0))
        return found
    errors._fw_importcheck = True
    whatswrong.errors = errors

    def failed(obj, _old=fmtree._failed):
        return _old(obj) or bool(text(obj))
    fmtree._failed = failed

    def any_failed_now(doc, _old=fmtree._any_failed_now):
        return _old(doc) or any(text(o) for o in doc.Objects)
    fmtree._any_failed_now = any_failed_now

    def tooltip(obj, _old=rebuilderrors.tooltip):
        words = text(obj)
        return "Rebuild error: " + words if words else _old(obj)
    rebuilderrors.tooltip = tooltip


def install(gui=True):
    if _observers:
        return
    _observers.append(_Observer())
    App.addDocumentObserver(_observers[0])
    if gui:
        _patch()


_observers = []
