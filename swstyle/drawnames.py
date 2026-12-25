# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD's own names for the edges that a drawing dimension is on.

TechDraw knows a view's lines by number only, and a cut gives them new numbers. FreeCAD 26.3 itself knows where each edge of
a feature part comes from: "the upper edge that Pad made from line 1 of Sketch". That stays the same when sizes change, when
features are suppressed or added, and in the file. drawmaint keeps it with each reference of a dimension and asks here first
where the edge is now. An edge of an imported solid or of a box or cylinder that a feature starts from goes by its number in
that solid. Lines without an edge of their own (the sides of a cylinder) have no such name: then drawmaint goes by place, size
and number as before."""
import json
import math
import re
import zlib

import FreeCAD as App
from PySide import QtCore

from . import breakkeep, savenote

BY_NAME = True      # False: by place, size and number only
MOST = 800          # edges to name for one search; a view with more goes by place, size and number
MOST_IN_GROUPS = 2000
GROUPS = ("App::Part", "Assembly::AssemblyObject", "Assembly::AssemblyLink")
CUT_FACES = 200     # the same for the faces that a section cuts: a line of the cut goes by the face it is on
GONE = "gone"
NAMES = "SWRefNames"
MARKS = "SWMarkNames"
SHARED = "SWSharedNames"
MOST_SHOWN = 800    # lines of a view, and
MOST_SOLIDS = 200   # solids of an imported part, to look through for one line
_BASIC = re.compile(r"PartDesign::(Additive|Subtractive)(Box|Cylinder|Cone|Sphere|Ellipsoid|Torus|Prism|Wedge)$")
_SOLIDS = {}        # (document, imported solid) -> (hash of its shape, _numbering)
_KEYS = {}          # (document, object) -> (signature of its shape, {"Edge1": key})
_SHARED = {}        # (document, view) -> the keys that several lines or points of the view had at one time, see _shared()
_KNOWN = {}         # (document, dimension) -> [[print, [keys]] for each reference]
_MARKS = {}         # (document, view) -> {first line of a center mark: the keys of its hole's edge}, {point: keys} of the file
_ASKED = {}         # (document, dimension, number of the reference) -> (what the view showed, its keys, where they were)
_AT = {}            # (document, view) -> (what it was made of, the lines and points of the view with their edges)
_BUILT = {}         # (document, view) -> what it was made of at its last rebuild, see built()
_MOVED = {}         # (document, view model) -> (what it was made of, _moves())
_THERE = {}         # (document, view) -> (the prints of the view, {print: still_there(), ("piece", print): goes_on(),
                    # ("solid", print): only_hidden()})


def _log(where, error):
    from .drawmaint import _fw_log
    _fw_log("drawnames.py:" + where, error)


def _ops(name):
    """What a mapped name says was done ("made", "cut", "upper"), without the counters that change with every edit."""
    out = [re.sub(r"[#\d].*", "", t) for t in name.split(";")]
    return ".".join(t for t in out if re.fullmatch(r":[A-GI-Z]+|[A-Z]{3}", t) and t != "SKT")


def _line(own, mapped):
    """"g12": the sketch line that a mapped name starts with. FreeCAD 26.3 reads a number from 10 up back wrong, its digits
    taken for hexadecimal ones once for each step in between (12, 18, 24, 36, ...), so it says another one after an edit that
    adds or takes away a step. The element's own name (#46:c) has the number as it is."""
    line = mapped.split(";")[0]
    said, true = re.fullmatch(r"(g|Edge|Face|Vertex)(\d+)", line), re.match(r"#[0-9a-f]+:([0-9a-f]+);", own)
    if said and true:
        n = number = int(true[1], 16)
        while 9 < n < int(said[2]):
            n = int(str(n), 16)
        if n == int(said[2]):
            return "%s%d" % (said[1], number)
    return line


def _key(obj, name):
    """The feature that made the element, how, and from which line of which sketch. "" when FreeCAD doesn't know."""
    made, line = None, ""
    history = obj.getElementHistory(name) or []
    for by, mapped, between in history:
        if by is obj or not hasattr(by, "TypeId"):
            continue
        if by.isDerivedFrom("Sketcher::SketchObject"):
            line = "%s.%s" % (by.Name, _line(history[0][1], mapped))
        else:
            made = (by.Name, _ops(mapped)) + tuple(_ops(m) for m in between)
    if not line:
        return _key_of_solid(obj, name, history)
    return "|".join(made + (line,)) if made else ""


def _key_of_solid(obj, name, history, alone=False):
    """The same for an edge that comes from no sketch: its number in the box, cylinder or imported solid that it comes from.
    An edge where two solids meet goes by the two faces that meet there. alone: a face of the part, for that."""
    steps = [(by, mapped) for by, mapped, _between in history if by is not obj and hasattr(by, "TypeId") and by in obj.Group]
    if not steps:
        return ""
    from_, mapped = steps[-1]
    number = re.fullmatch(r"(Edge|Face|Vertex)\d+", _line(history[0][1], mapped))
    if not _BASIC.match(from_.TypeId) and from_.Shape.ElementMapSize:
        if not re.fullmatch(r"[^;]*;:H-?[0-9a-f]+(,[EFV])?", mapped):      # the solid came with names of its own
            number = re.fullmatch(r"(Edge|Face|Vertex)\d+", from_.Shape.getElementName(mapped))
        elif number and from_.Shape.getElementMappedName(number[0]).split(";")[0] != number[0]:
            number = None
    if not number or any(by.isDerivedFrom("PartDesign::Transformed") for by, _mapped in steps) and not _in_place(obj, name, from_, number[0]):
        return ""
    known = _KEYS[obj.Document.Name, obj.Name][1]
    solid = known.get(from_) or known.setdefault(from_, _numbering(from_))
    new = [t for _by, mapped in steps for t in re.findall(r";(:[GUL])", mapped)]
    if new and not alone:
        if "faces" not in known:                # {hash of an edge: [(the edge, its face)]}
            known["faces"] = {}
            for i, face in enumerate(obj.Shape.Faces, 1):
                for e in face.Edges:
                    known["faces"].setdefault(e.hashCode(), []).append((e, "Face%d" % i))
        edge = obj.Shape.getElement(name)
        beside = {f for e, f in known["faces"].get(edge.hashCode(), ()) if e.isSame(edge)}
        keys = sorted(_key_of_solid(obj, f, obj.getElementHistory(f) or [], True) for f in beside)
        return "|".join((from_.Name, ",".join(sorted(set(new))), "&".join(k.replace("|", " ") for k in keys))) if all(keys) else ""
    return "|".join((from_.Name, solid, number[0] + "".join(new)))


def _in_place(obj, name, from_, number):
    """The edge (face, corner) of the part lies on the one with this number in the solid from_. After a pattern it need not: FreeCAD
    can name an edge of a copy "Edge20" of the last feature that is copied, and 20 is then its number in the pattern's own solid.
    That changes with the number of copies, and the feature has another Edge20."""
    if name.rstrip("0123456789") != number.rstrip("0123456789") or _BASIC.match(from_.TypeId):
        return False
    import Part
    try:
        was, back = from_.Shape.getElement(number), obj.Shape.Placement.inverse()
        now = obj.Shape.getElement(name)
        points = [back.multVec(v.Point) for v in now.Vertexes]
        if name.startswith("Vertex"):
            return points[0].distanceToPoint(was.Point) < 1e-4
        if name.startswith("Edge"):
            points += [back.multVec(p) for p in now.discretize(5)]
            if was.distToShape(Part.Vertex(points[-3]))[0] > 1e-4:      # beside it in one line: the same edge of another copy in a row
                return False
            return all(was.Curve.value(was.Curve.parameter(p)).distanceToPoint(p) < 1e-4 for p in points)
        return all(was.Surface.value(*was.Surface.parameter(p)).distanceToPoint(p) < 1e-4 for p in points)
    except Exception as error:
        _log("in_place", error)
        return False


def _numbering(feature):
    """Two solids with the same text have the same numbers for the same edges: a box always, an imported one as long as it is
    that very solid."""
    if _BASIC.match(feature.TypeId):
        return "%d edges" % feature.AddSubShape.countElement("Edge")
    shape, at = feature.Shape, (feature.Document.Name, feature.Name)
    if _SOLIDS.get(at, (None,))[0] != shape.hashCode():
        _SOLIDS[at] = shape.hashCode(), _corners(shape)
    return _SOLIDS[at][1]


def _corners(shape):
    back = shape.Placement.inverse()
    points = ";".join("%.3f,%.3f,%.3f" % tuple(x + 0.00012345 for x in back.multVec(v.Point)) for v in shape.Vertexes)
    return "%d edges %08x" % (len(shape.Edges), zlib.crc32(points.encode()))


def _sign(obj):
    shape = obj.Shape
    return shape.hashCode(), tuple(shape.Placement.Matrix.A), tuple(obj.getGlobalPlacement().Matrix.A)


def key(obj, name):
    sign = _sign(obj)
    at = (obj.Document.Name, obj.Name)
    if _KEYS.get(at, (None,))[0] != sign:
        _KEYS[at] = (sign, {})
    known = _KEYS[at][1]
    if name not in known:
        try:
            known[name] = _key(obj, name)
        except Exception as error:
            _log("key", error)
            known[name] = ""
    return known[name]


def _parent(view):
    """The view that a detail view shows a part of; any other view itself."""
    return view.BaseView if view.TypeId == "TechDraw::DrawViewDetail" else view


def _in_group(group, m, path):
    """[(feature part, m, path)] for those in a group or an assembly that shows at m. path: the components that lead there,
    "" without one: a part can be in an assembly more than once."""
    return _of_members(group.Group, m, path)


def _of_members(objs, m, path):
    out = []
    for o in objs:
        if o.isDerivedFrom("PartDesign::Body"):
            out.append((o, m, path))
        elif o.TypeId in GROUPS:
            out += _in_group(o, m * o.Placement.Matrix, path)
        elif o.TypeId == "App::Link" and not o.ElementCount and o.LinkedObject is not None:
            part = o.getLinkedObject(True)
            at = m * o.Placement.Matrix         # (in place of the part's own, or on top of it)
            way = "%s%s@%s/" % (path, o.Name, part.Document.Uid[:8])
            if part.isDerivedFrom("PartDesign::Body"):
                out.append((part, at if o.LinkTransform else at * part.Placement.inverse().Matrix, way))
            elif part.TypeId in GROUPS:
                out += _in_group(part, at * part.Placement.Matrix if o.LinkTransform else at, way)
    return out


def _mirror(o):
    """The Matrix of a Mirror View's shape."""
    n = App.Vector(o.Normal).normalize()
    rows = [[(i == j) - 2 * n[i] * n[j] for j in range(3)] + [2 * n.dot(o.Origin) * n[i]] for i in range(3)]
    return App.Matrix(*[x for row in rows for x in row], 0, 0, 0, 1)


def _same_shape(a, b, move):
    """b is the shape a, moved: the part has not changed between them. (One can be a copy of the other.)"""
    kinds = "Vertex", "Edge", "Face"
    return [a.countElement(k) for k in kinds] == [b.countElement(k) for k in kinds] and all(
        move.multVec(p.Point).distanceToPoint(q.Point) < 1e-4 for p, q in zip(a.Vertexes, b.Vertexes))


def _in_model(vm, m):
    """_shown for an assembly's view model (asmdrawing): the components that it shows, each where it shows it. None when one of
    them has other sizes there than its part has now (another configuration of the part, or the view model isn't made again yet)."""
    from . import asmdrawing
    asm, shown = asmdrawing.assembly_of_model(vm), vm.Shape
    comps = [asm.Document.getObject(name) for name in vm.Components] if asm is not None else []
    if not comps or not all(comps) or shown.countElement("Edge") > MOST_IN_GROUPS:
        return None
    parts = [_of_members([c], asm.Placement.Matrix, "") for c in comps]
    at, state = (vm.Document.Name, vm.Name), (shown.hashCode(), [_made_of(those) for those in parts])
    if _MOVED.get(at, (None,))[0] != state:
        _MOVED[at] = state, _moves(asm, comps, shown.childShapes(False, False))
    moves = _MOVED[at][1]
    return moves and [(o, m * move * to, path) for move, those in zip(moves, parts) for o, to, path in those]


def _moves(asm, comps, shapes):
    """How far each of shapes, the components as a view model shows them, stands from its component in the assembly (Matrix)."""
    import Part
    out = []
    for comp, shape in zip(comps, shapes):
        now = Part.getShape(asm, comp.Name + ".")
        move = shape.Placement.multiply(now.Placement.inverse())
        if now.isNull() or not _same_shape(now, shape, move):
            return None
        out.append(move.Matrix)
    return out


def _shown(o, m, made):
    """[(feature part, Matrix that takes its Shape to where the view shows it, path)] for what a view shows, seen through m. made
    gets the drawing's own shapes on the way (mirrored, broken out): their lines are the part's, at the same or the mirrored
    place. None for anything else."""
    from . import asmdrawing, drawviews
    if o.isDerivedFrom("PartDesign::Body"):
        return [(o, m * o.getGlobalPlacement().Matrix * o.Placement.inverse().Matrix, "")]
    if o.TypeId in GROUPS:                      # (TechDraw takes a group at its own place, without the groups that it is in)
        return _in_group(o, m * o.Placement.Matrix, "")
    if asmdrawing.is_model(o):
        made.append(o)
        return _in_model(o, m)
    if not drawviews.is_drawing_shape(o) or not o.Placed:
        return None
    made.append(o)
    out = []
    for base in o.Base:
        part = _shown(base, m * _mirror(o) if o.Kind == "Mirror" else m, made)
        if part is None:
            return None
        out += part
    return out


def _assembly_of(objs, made):
    """objs with the hidden parts that an assembly's view is drawn from (drawviews.ModelPart) led back to their assembly, or to
    its view model; they are added to made. None when they are not all there."""
    from . import asmdrawing, drawviews
    parts = [o for o in objs if drawviews.is_model_part(o)]
    if not parts:
        return objs
    counts = {}
    for o in parts:
        counts[o.SWModel] = counts.get(o.SWModel, 0) + 1
    if any(model is None or model.TypeId not in GROUPS and not asmdrawing.is_model(model) or len(drawviews._children(model)) != n for model, n in counts.items()):
        return None
    made += parts
    return drawviews.unsplit(objs)


def _models(view):
    """The feature parts that the view shows, None when it shows anything else, or not all of it as it is."""
    at = _places(view)
    return None if at is None else [at_[0] for at_ in at[0]]


def _once(fn):
    """fn(view), worked out once while drawmaint looks at all dimensions of a drawing in one go."""
    def get(view):
        from .drawmaint import _PASS
        if not _PASS.get("on"):
            return fn(view)
        at = fn.__name__, view.Document.Name, view.Name
        if at not in _PASS:
            _PASS[at] = fn(view)
        return _PASS[at]
    return get


@_once
def _places(view):
    """([(feature part, Matrix that takes its Shape to where the view shows it, path)], the drawing's own shapes among them)."""
    base = _parent(view)
    if base is None or base.TypeId not in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem", "TechDraw::DrawViewSection",
                                           "TechDraw::DrawBrokenView"):
        return None
    base = base.BaseView if base.TypeId == "TechDraw::DrawViewSection" else base
    objs = list(getattr(base, "Source", None) or []) + list(getattr(base, "XSource", None) or [])
    made = []
    objs = _assembly_of(objs, made)
    parts = [_shown(o, App.Matrix(), made) for o in objs or ()]
    if not objs or not all(parts):
        return None
    parts = [p for part in parts for p in part]
    # a big assembly would take more than a second at each change of a part
    return None if len(parts) > len(objs) and sum(p[0].Shape.countElement("Edge") for p in parts) > MOST_IN_GROUPS else (parts, made)


def _failed(body):
    """A feature of the body can't be made: FreeCAD leaves the body marked as changed until that is put right."""
    return any("Invalid" in f.State for f in body.Group)


def _made_of(objs):
    return [(path, o.Name, _sign(o), tuple(m.A)) for o, m, path in objs]


def _look_of(view):
    """What the view shows and how, None when that can't be told."""
    places = _places(view)
    if places is None or view.TypeId == "TechDraw::DrawBrokenView":
        return None
    how = [str(getattr(view, p, "")) for p in ("Direction", "XDirection", "Rotation", "Scale", "SectionOrigin", "SectionNormal",
                                               "AnchorPoint", "Radius")]
    return how, _made_of(places[0]), [o.Name for o in places[1]]


def built(view):
    """view was rebuilt just now (drawmaint's observer). FreeCAD can leave it marked as changed all the same, a section view
    above all, and then _now asks here whether there was a change since."""
    try:
        _BUILT[view.Document.Name, view.Name] = _look_of(view)
    except Exception as error:
        _BUILT.pop((view.Document.Name, view.Name), None)
        _log("built", error)


def _to_rebuild(view):
    """The view is not drawn yet as its model is now."""
    if "Touched" not in view.State:
        return False
    was = _BUILT.get((view.Document.Name, view.Name))
    return was is None or was != _look_of(view)


@_once
def _now(view):
    """{print: [(path, object, "Edge7")]} for the view's lines and points, None when it can't be told: not a view of feature parts, or
    the model was changed and the view is not rebuilt yet."""
    from . import drawmaint
    places = _places(view)
    if places is None:
        return None
    objs, made = places
    if any("Touched" in o.State for o in made + [p[0] for p in objs if not _failed(p[0])]) or \
            _to_rebuild(view) or _to_rebuild(_parent(view)):
        return None
    prints = drawmaint.prints_now(view)
    if not prints:
        return None
    at, made_of = (view.Document.Name, view.Name), (prints, _made_of(objs))
    if _AT.get(at, (None,))[0] != made_of:
        _AT[at] = (made_of, _lines(view, objs, prints))
    return _AT[at][1]


def _drawn(doc, k):
    """The sketch still has the line that made the edge with key k: a line drawn in place of a deleted one is another one, and
    a line that is moved, resized, trimmed or split keeps its number."""
    name, line = k.rsplit("|", 1)[-1].partition(".")[::2]
    number, sketch = re.match(r"g(\d+)", line), doc.getObject(name)
    if number is None or sketch is None or not sketch.isDerivedFrom("Sketcher::SketchObject"):
        return True
    return any(sketch.getGeometryId(i) == int(number[1]) for i in range(sketch.GeometryCount))


def _alive(view, keys):
    """One of the features that made the edges with these keys is still in the part, and so is the line of its sketch."""
    for obj, _m, path in (_places(view) or [()])[0]:
        mine = [k[len(path):] for k in keys if k.startswith(path)]
        done = obj.Group[:obj.Group.index(obj.Tip) + 1] if obj.Tip in obj.Group else obj.Group
        if any(f.Name == k.split("|")[0] and not getattr(f, "Suppressed", False) and _drawn(obj.Document, k) for f in done for k in mine):
            return True
    return False


def _same_solids(view, keys):
    """The imported solids that the numbers in these keys are from are in the part as they were. (A part imported anew: its edges
    can have other numbers.)"""
    for path, k in ((path, k) for _o, _m, path in (_places(view) or [()])[0] for k in keys if k.startswith(path)):
        for name, solid in re.findall(r"(\w+)[| ](\d+ edges [0-9a-f]{8})", k[len(path):]):
            for obj, _m, path_ in _places(view)[0]:
                f = obj.Document.getObject(name) if path_ == path else None
                if f is not None and f in obj.Group and _numbering(f) != solid:
                    return False
    return True


def gone(view, keys):
    """The feature or the sketch line that made the edges with these keys is not in the part any more, whether or not the view
    is drawn again yet."""
    try:
        return bool(keys and BY_NAME) and _places(view) is not None and not _alive(view, keys)
    except Exception as error:
        _log("gone", error)
        return False


@_once
def _indexes(_view):
    return {}


def _index(view, now, kind):
    """{key: {print}} of the view's lines or points of this kind, None when there are too many to name. Made once while drawmaint
    looks at all dimensions or marks of a view."""
    made = _indexes(view)
    if kind not in made:
        from . import drawmaint
        mine = {p: at for p, at in now.items() if drawmaint._kind(p) == kind}
        made[kind] = None
        if len({a for at in mine.values() for a in at}) <= MOST:
            made[kind], edges = {}, {}
            for p, at in mine.items():
                for path, o, n in at:
                    made[kind].setdefault(path + key(o, n), set()).add(p)
                    edges.setdefault(path + key(o, n), set()).add((o.Name, n))
            # (one edge can be several lines too: a circle partly behind something is two arcs. Its name still says which it is)
            _shared(view).update(k for k, prints in made[kind].items() if len(prints) > 1 and len(edges[k]) > 1)
    return made[kind]


def _shared(view):
    """The keys that say nothing: FreeCAD gives the edges of several copies in a pattern one name. When only one of these copies
    is left the name is there once, but it need not be the copy that was meant."""
    at = (view.Document.Name, view.Name)
    if at not in _SHARED:
        _SHARED[at] = set(getattr(view, SHARED, None) or ())
    return _SHARED[at]


def where(view, keys, kind):
    """The print of the line or point (kind) that the edges with these keys, the one in front first, are on now. GONE: the
    feature that made them is gone or suppressed, or the edge is there and not to be seen as it is (seen end on, partly behind
    something). None: it can't be told by name."""
    try:
        now = _now(view) if keys and BY_NAME else None
        if now is None:
            return None
        if not _alive(view, keys):
            return GONE
        index = _index(view, now, kind)
        if not index or not _shared(view).isdisjoint(keys):
            return None
        for k in keys:                          # one that is no longer in the part leaves it to the one behind it
            found = index.get(k, ())
            if found:
                return next(iter(found)) if len(found) == 1 else None
            if _would_show(view, k, kind):
                return GONE
        return GONE if view.TypeId == "TechDraw::DrawViewDetail" and where(view.BaseView, keys, kind) == GONE else None
    except Exception as error:
        _log("where", error)
        return None


def pieces(view, keys, kind):
    """{print} of all lines of this kind that lie on the edge with these keys: a line that something else ends on or partly hides is
    several. Empty when the edge is gone, None when it can't be told by name."""
    there = where(view, keys, kind)
    if there is not None:
        return set() if there == GONE else {there}
    try:
        now = _now(view) if keys and BY_NAME else None
        index = _index(view, now, kind) if now else None
        if not index or not _shared(view).isdisjoint(keys):
            return None
        return next((set(index[k]) for k in keys if index.get(k)), None)
    except Exception as error:
        _log("pieces", error)
        return None


def copies(view, keys, kind):
    """{print} of all lines of this kind with the name that several edges share: the copies of a pattern, or an edge that is in
    pieces. None when these keys name one edge only."""
    try:
        now = _now(view) if keys and BY_NAME else None
        index = _index(view, now, kind) if now else None
        if not index or _shared(view).isdisjoint(keys):
            return None
        return {p for k in keys for p in index.get(k, ())}
    except Exception as error:
        _log("copies", error)
        return None


def _would_show(view, k, kind):
    """The part still has the edge (the corner) with key k, and all of it is in what the view shows, if nothing stands before
    it."""
    if view.TypeId not in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem", "TechDraw::DrawViewSection") or \
            breakkeep.mover(view)(App.Vector(1e4, 1e4, 0)) != App.Vector(1e4, 1e4, 0):
        return False
    known, name = _asked_of(view), "Vertex" if kind == "Vertex" else "Edge"
    if ("in part", kind) not in known:
        known["in part", kind] = there = {}
        for obj, to, path in (_places(view) or [()])[0]:
            n = obj.Shape.countElement(name)
            for i in range(1, n + 1) if n <= MOST else ():
                there.setdefault(path + key(obj, "%s%d" % (name, i)), []).append((obj, to, "%s%d" % (name, i)))
    at = known["in part", kind].get(k, ())
    if view.TypeId != "TechDraw::DrawViewSection":
        return bool(at)
    for obj, to, n in at:
        e = obj.Shape.getElement(n)
        if any((to.multVec(p) - view.SectionOrigin).dot(view.SectionNormal) > 1e-4
               for p in ([e.Point] if name == "Vertex" else e.discretize(9))):
            return False
    return bool(at)


def of_another_part(view, pr, keys):
    """The line or point with print pr belongs to other components of the assembly than the edges with these keys do."""
    def parts(those):                           # "C1@4f2a77c0/Pad|...": without the file, a component's part may be replaced
        return {re.sub(r"@[^/]*/", "/", k.split("|")[0].rpartition("/")[0] + "/") for k in those}
    try:
        at = (_now(view) or {}).get(pr) if keys and BY_NAME else None
        return bool(at) and not parts(keys) & parts([path + "|" for path, _o, _n in at])
    except Exception as error:
        _log("of_another_part", error)
        return False


def _parts_shown(view):
    """[(object, Matrix that takes its Shape to where the view shows it, "")] of all that view shows, feature parts or not."""
    base = _parent(view)
    base = base.BaseView if base.TypeId == "TechDraw::DrawViewSection" else base
    out = []
    for o in list(getattr(base, "Source", None) or []) + list(getattr(base, "XSource", None) or []):
        if hasattr(o, "Shape") and not o.Shape.isNull():
            own = o.isDerivedFrom("Part::Feature") and o.getParentGeoFeatureGroup() is not None
            out.append((o, o.getGlobalPlacement().Matrix * o.Placement.inverse().Matrix if own else App.Matrix(), ""))
    return out


def _asked_of(view):
    """{print: what was found out about it}, empty again as soon as the view shows something else."""
    from . import drawmaint
    at, prints = (view.Document.Name, view.Name), drawmaint.prints_now(view)
    if at not in _THERE or _THERE[at][0] is not prints:
        _THERE[at] = prints, {}
    return _THERE[at][1]


def still_there(view, pr):
    """The part has an edge (a corner) just where the line (the point) with print pr was: it is as before, and what the view shows
    of it now is only what is not hidden."""
    known = _asked_of(view)
    if pr not in known:
        try:
            known[pr] = bool(_lines(view, [p for p in _parts_shown(view) if _reaches(view, p, pr)], [pr]).get(pr))
        except Exception as error:
            _log("still_there", error)
            known[pr] = False
    return known[pr]


def only_hidden(view, pr):
    """The line (the corner) with print pr is on a solid that is as it was before the view's last change. When the view doesn't
    show it any more, something else has come in front of it, however much that looks like the solid with another size."""
    from . import drawmaint
    known, rec = _asked_of(view), drawmaint._looked(view)
    asked = "solid", pr, id(rec and rec["prev"])
    if asked not in known:
        try:
            known[asked] = _as_it_was(view, rec, pr)
        except Exception as error:
            _log("only_hidden", error)
            known[asked] = False
    return known[asked]


def _as_it_was(view, rec, pr):
    """One of the solids with an edge just where the line with print pr was has no edge that the view did not show then, all of
    it or a piece. (One that got another size has such an edge.)"""
    from . import drawmaint
    if not rec or rec["prev"] is None or "Section" in _parent(view).TypeId or len(rec["prev"]) > MOST_SHOWN:
        return False
    flat, look = _flat(view), App.Vector(view.Direction).normalize()
    rounds, lines = [], []
    for p in rec["prev"].edges:
        kind = p and drawmaint._kind(p)
        if kind == "Circle":
            rounds.append((*drawmaint._ends(p)[0], drawmaint._size(p)))
        elif kind == "Line":
            lines.append(drawmaint._ends(p))

    def shown(solid, to):
        zero = to.multVec(App.Vector())
        found = _edges(solid)
        if len(found) < len(solid.Edges):       # one that is neither straight nor round: not known
            return False
        for _name, kind, points, axis, radius in found:
            if kind == "Circle":
                axis = (to.multVec(axis) - zero).normalize()
                (x, y), across = flat(to.multVec(points[0])), axis.cross(look)
                if across.Length < 1e-6:
                    if not any(math.dist((x, y, radius), q) < 6e-3 for q in rounds):
                        return False
                    continue
                if across.Length < 1 - 1e-6:    # an ellipse
                    return False
                middle = to.multVec(points[0])
                points = [middle - across * radius, middle + across * radius]
            else:
                points = [to.multVec(p) for p in points]
            a, b = (flat(p) for p in points)
            if math.dist(a, b) > 2e-3 and not any(_common(a, b, *q) for q in lines):
                return False
        return True
    for part in [p for p in _parts_shown(view) if _reaches(view, p, pr)]:
        obj, to, path = part
        solids = obj.Shape.Solids
        for solid in solids if len(solids) <= MOST_SOLIDS else ():
            own = _Solid(solid)
            if _reaches(view, (own, to, path), pr) and _lines(view, [(own, to, path)], [pr]).get(pr) and shown(solid, to):
                return True
    return False


class _Solid:
    """One solid of a part, for what asks a part for its shape."""

    def __init__(self, shape):
        self.Shape = shape


def _common(a, b, c, d):
    """The lines a b and c d lie on each other for a piece."""
    long = math.dist(a, b)
    u = (b[0] - a[0]) / long, (b[1] - a[1]) / long
    at = [((x - a[0]) * u[0] + (y - a[1]) * u[1], (y - a[1]) * u[0] - (x - a[0]) * u[1]) for x, y in (c, d)]
    return all(abs(off) < 6e-3 for _on, off in at) and min(long, max(on for on, _off in at)) - max(0.0, min(on for on, _off in at)) > 6e-3


def goes_on(view, pr):
    """_goes_on, worked out once: a lost dimension asks at each look."""
    known, piece = _asked_of(view), ("piece", pr)
    if piece not in known:
        known[piece] = _goes_on(view, pr)
    return known[piece]


def _goes_on(view, pr):
    """The visible line with print pr is only a piece of its edge, the rest of it lies behind something: of all edges that run
    along the line the one in front is longer. (The back edge of a plate often lies on the same line as the front edge.)"""
    from . import drawmaint
    parent = _parent(view)
    if parent.TypeId == "TechDraw::DrawComplexSection":
        return False
    cut = parent if parent.TypeId == "TechDraw::DrawViewSection" else None
    flat, look = _flat(view), App.Vector(view.Direction).normalize()
    (ax, ay), (bx, by) = drawmaint._ends(pr)
    long = math.hypot(bx - ax, by - ay)
    ux, uy = (bx - ax) / long, (by - ay) / long
    front = None                                # (how far in front, it is no longer than the line)

    def see(points):
        nonlocal front
        if cut is not None:                     # what lies before the cut is not there
            points = _behind(points, cut)
        at = [((x - ax) * ux + (y - ay) * uy, (y - ay) * ux - (x - ax) * uy) for x, y in map(flat, points)]
        if not at or any(abs(off) > 3e-3 for _on, off in at):
            return
        low, high = min(on for on, _off in at), max(on for on, _off in at)
        if low > 3e-3 or high < long - 3e-3 or high - low < 2e-3:
            return
        deep = [p.dot(look) for p in points]
        if len(points) == 2:                    # a straight one: as far in front as it is at the middle of the line
            deep = [deep[0] + (deep[1] - deep[0]) * (long / 2 - at[0][0]) / (at[1][0] - at[0][0])]
        new = max(deep), high - low <= long + 6e-3
        if front is None or new[0] > front[0] + 1e-4 or new[0] > front[0] - 1e-4 and new[1]:
            front = new
    for obj, to, _path in [p for p in _parts_shown(view) if _reaches(view, p, pr)]:
        for e in obj.Shape.Edges:
            try:
                straight = type(e.Curve).__name__ == "Line"
                see([to.multVec(p) for p in ([v.Point for v in (e.Vertexes[0], e.Vertexes[-1])] if straight else e.discretize(9))])
            except Exception:
                continue                        # (the pole of a ball has no curve)
        if cut is not None:
            back = to.inverse()
            normal, at = back.multVec(cut.SectionNormal) - back.multVec(App.Vector()), back.multVec(cut.SectionOrigin)
            for f in [f for f in obj.Shape.Faces if f.BoundBox.isCutPlane(at, normal)]:
                for e in [e for w in f.slice(normal, normal.dot(at)) for e in w.Edges]:
                    see([to.multVec(v.Point) for v in (e.Vertexes[0], e.Vertexes[-1])])
    return front is not None and not front[1]


def _behind(points, cut):
    """points without those that lie before the plane of a section view, a straight edge up to the plane."""
    before = [(p - cut.SectionOrigin).dot(cut.SectionNormal) for p in points]
    if len(points) != 2 or not min(before) < -1e-4 < 1e-4 < max(before):
        return points if max(before) < 1e-4 else []
    share = before[0] / (before[0] - before[1])
    at = points[0] + (points[1] - points[0]) * share
    return [at if b > 0 else p for p, b in zip(points, before)]


def _reaches(view, part, pr):
    """The box of a part in the view goes round the line with print pr (a big assembly: most parts lie elsewhere)."""
    from . import drawmaint
    if breakkeep.mover(view)(App.Vector(1e4, 1e4, 0)) != App.Vector(1e4, 1e4, 0):
        return True                             # a broken view: the box isn't shown as it is
    obj, to, _path = part
    box = obj.Shape.BoundBox
    seen = [drawmaint._model_xy(view, to.multVec(box.getPoint(i))) for i in range(8)]
    return all(min(p[k] for p in seen) - 0.01 <= end[k] <= max(p[k] for p in seen) + 0.01 for end in drawmaint._ends(pr) for k in (0, 1))


def _known(dim):
    at = (dim.Document.Name, dim.Name)
    if at not in _KNOWN:
        _KNOWN[at] = json.loads(getattr(dim, NAMES, "") or "[]")
    return _KNOWN[at]


def keys_of(dim, i, pr):
    """The keys kept for reference i of dim, when they belong to its line with print pr."""
    known = _known(dim)
    keys = known[i][1] if i < len(known) and known[i][0] == pr else []
    if any(" edges " in k for k in keys):
        try:
            view = dim.References2D[i][0]
            return keys if view is None or _same_solids(view, keys) else []
        except Exception as error:
            _log("keys_of", error)
    return keys


def elsewhere(dim, i, view, pr):
    """The print of the line that reference i of dim is on by its name, when another one just like it lies at its old place (a
    plate turned by half a turn). None: it is there, or it can't be told. Asked anew when the view shows something else."""
    keys = keys_of(dim, i, pr)
    if not keys or _now(view) is None:
        return None
    at, state = (dim.Document.Name, dim.Name, i), _AT[view.Document.Name, view.Name]
    asked = _ASKED.get(at, (None, None, None))
    if asked[0] is not state or asked[1] != keys:
        asked = _ASKED[at] = state, keys, where(view, keys, pr.split("|")[0])
    there = asked[2]
    return there if there not in (None, GONE, pr) else None


def keys_at(view, pr):
    """The keys of the edges that make the line or point of view with print pr, the one in front first. None while TechDraw
    still works on lines, or when the view shows nothing of the part at its place."""
    now = _now(view) if QtCore.QThreadPool.globalInstance().activeThreadCount() == 0 else None
    if not now:
        return None
    from . import drawmaint
    _index(view, now, drawmaint._kind(pr))      # (which names are shared now)
    at = [(path, o, n) for path, o, n in now.get(pr, ()) if key(o, n)]
    if len(at) > 1:
        to, look = {(path, o): m for o, m, path in _places(view)[0]}, App.Vector(view.Direction)
        parent = _parent(view)
        cut = parent if parent.TypeId == "TechDraw::DrawViewSection" else None

        def deep(row):
            path, o, n = row
            if n.startswith("Face"):            # cut there
                return float("inf")
            e = o.Shape.getElement(n)
            p = to[path, o].multVec(e.Point if n.startswith("Vertex") else e.CenterOfMass)
            before = cut is not None and (p - cut.SectionOrigin).dot(cut.SectionNormal) > 1e-4
            return -float("inf") if before else p.dot(look)
        at.sort(key=deep, reverse=True)
    return list(dict.fromkeys(path + key(o, n) for path, o, n in at))


def remember(dim, refs, prints, other=False):
    """refs [(view, "Edge3")] with these prints are where dim is now: keeps the names of their edges. other: the view shows
    another model now."""
    try:
        if other:
            _KNOWN[dim.Document.Name, dim.Name] = []
        known = _known(dim)
        for (view, _sub), k in zip(refs, known):
            # its feature was replaced by another one that made the same line (a view that still shows the part as it was has
            # no edge there)
            if k[1] and view is not None and not (_alive(view, k[1]) and _same_solids(view, k[1])) and keys_at(view, k[0]):
                k[1] = []
                k[0] = ""
        if [k[0] for k in known] == list(prints):
            return
        new = []
        for i, ((view, _sub), pr) in enumerate(zip(refs, prints)):
            keys = keys_of(dim, i, pr)
            if not keys and view is not None and pr:
                keys = keys_at(view, pr)
                if keys is None:
                    return                      # at the next look
                was = known[i][1] if i < len(known) else ()
                keys = [k for k in keys if k in was] or keys        # another edge that came to lie on its line is not it
            new.append([pr, keys])
        _KNOWN[dim.Document.Name, dim.Name] = new
    except Exception as error:
        _log("remember", error)


def _marks(view):
    at = (view.Document.Name, view.Name)
    if at not in _MARKS:
        filed = json.loads(getattr(view, MARKS, "") or "{}")
        rows = [_line_and_point(row) for row in getattr(view, "SWCenterMarkAnchors", None) or ()]
        _MARKS[at] = {line: filed[p] for line, p in rows if p in filed}, filed
    return _MARKS[at]


def _line_and_point(row):
    """Of a row of SWCenterMarkAnchors. Mirror View and its Undo give the marks each other's points, their lines stay. The
    lines have new names when a file is opened."""
    lines, point = row.split("|")[:2]
    return lines.split(",")[0], point


def keys_of_mark(view, row):
    by_line, filed = _marks(view)
    line, point = _line_and_point(row)
    return by_line[line] if line in by_line else filed.get(point, ())


def circle_of_mark(view, row):
    """The number of the view's edge that the center mark with this row is on now, by the name of that edge. GONE and None: see
    where."""
    there = where(view, keys_of_mark(view, row), "Circle")
    if there in (None, GONE):
        return there
    from . import drawmaint
    name = drawmaint.prints_now(view).name_of(there)
    return int(name[4:]) if name else None


def keys_of_circle(view, edge):
    """The keys of the view's circle with this number, [] when they can't be told (now)."""
    from . import drawmaint
    try:
        return keys_at(view, drawmaint._print(view, "Edge%d" % edge)) or []
    except Exception as error:
        _log("keys_of_circle", error)
        return []


def remember_mark(view, row, keys=()):
    """The center mark with this row is on the circle with these keys. Without: a new mark, not looked at yet."""
    _marks(view)[0][_line_and_point(row)[0]] = keys


def _store_marks(doc):
    for dn, name in list(_MARKS):
        view = doc.getObject(name) if dn == doc.Name else None
        if view is None:
            continue
        known = {_line_and_point(row)[1]: keys_of_mark(view, row) for row in getattr(view, "SWCenterMarkAnchors", None) or ()}
        known = {p: keys for p, keys in known.items() if keys}
        text = json.dumps(known) if known else ""
        if getattr(view, MARKS, "") != text:
            if MARKS not in view.PropertiesList:
                view.addProperty("App::PropertyString", MARKS, "FreeCAD", "where the holes of its center marks come from")
                view.setPropertyStatus(MARKS, "Hidden")
            savenote.note(view, MARKS, text)


def _store_shared(doc):
    for (dn, name), keys in list(_SHARED.items()):
        view = doc.getObject(name) if dn == doc.Name else None
        rows = sorted(k for k in keys if k)
        if view is None or list(getattr(view, SHARED, None) or ()) == rows:
            continue
        if SHARED not in view.PropertiesList:
            view.addProperty("App::PropertyStringList", SHARED, "FreeCAD", "names that several edges had")
            view.setPropertyStatus(SHARED, ["Hidden"])
        savenote.note(view, SHARED, rows)


def store_at_save(doc):
    for store in (_store_marks, _store_shared):
        try:
            store(doc)
        except Exception as error:
            _log(store.__name__, error)
    for (dn, name), known in list(_KNOWN.items()):
        dim = doc.getObject(name) if dn == doc.Name else None
        text = json.dumps(known) if any(k[1] for k in known) else ""
        if dim is None or getattr(dim, NAMES, "") == text:
            continue
        try:
            if NAMES not in dim.PropertiesList:
                dim.addProperty("App::PropertyString", NAMES, "FreeCAD", "where the edges it is on come from")
                dim.setPropertyStatus(NAMES, "Hidden")
            savenote.note(dim, NAMES, text)
        except Exception as error:
            _log("store_at_save", error)


def forget(doc_name):
    for kept in (_SOLIDS, _SHARED, _KNOWN, _MARKS, _AT, _ASKED, _KEYS, _BUILT, _THERE, _MOVED):
        for k in [k for k in kept if k[0] == doc_name]:
            del kept[k]


def _edges(shape):
    """[(name, "Line" or "Circle", its ends or its center, axis, radius)] of the straight and round edges."""
    out = []
    for i, e in enumerate(shape.Edges, 1):
        try:
            curve = e.Curve
            kind = type(curve).__name__
            if kind == "Line":
                out.append(("Edge%d" % i, kind, [e.Vertexes[0].Point, e.Vertexes[-1].Point], None, None))
            elif kind == "Circle":
                out.append(("Edge%d" % i, kind, [curve.Center], curve.Axis, curve.Radius))
        except Exception:
            continue                    # (the pole of a ball has no curve)
    return out


def _flat(view):
    """f(point of the model) -> (x, y) where the view shows it, as in the prints."""
    from . import drawmaint
    turn, moved = math.radians(drawmaint._rotation(view)), breakkeep.mover(view)
    c, s = math.cos(turn), math.sin(turn)

    def flat(p):
        q = view.projectPoint(p, False)
        q = moved(App.Vector(q.x * c - q.y * s, q.x * s + q.y * c, 0))
        return q.x, q.y
    return flat


def _lines(view, objs, prints):
    """{print: [(path, object, "Edge7")]}: the edges that lie on the lines and points with these prints, and in a section view the
    faces that are cut there."""
    from . import drawmaint
    parent, flat = _parent(view), _flat(view)
    want = {}
    for p in prints:
        kind = drawmaint._kind(p)
        if kind in ("Line", "Circle", "Vertex"):
            for end in drawmaint._ends(p):
                want.setdefault((kind, round(end[0]), round(end[1])), []).append(p)
    out = {}

    def put(part, name, kind, ends, radius=None):
        for x in {round(ends[0][0] + d) for d in (-0.01, 0.01)}:
            for y in {round(ends[0][1] + d) for d in (-0.01, 0.01)}:
                for p in want.get((kind, x, y), ()):
                    if any(all(math.dist(a, b) < 3e-3 for a, b in zip(way, drawmaint._ends(p))) for way in (ends, ends[::-1])) and \
                            (radius is None or abs(drawmaint._size(p) - radius) < 3e-3) and part + (name,) not in out.setdefault(p, []):
                        out[p].append(part + (name,))
    kinds = {k[0] for k in want}
    look = view.Direction
    edges = {}                      # of a part, once for all its places in an assembly
    for obj, to, path in objs:
        shape, part = obj.Shape, (path, obj)
        zero = to.multVec(App.Vector())
        if obj not in edges:
            edges[obj] = _edges(shape) if kinds & {"Line", "Circle"} else ()
        for name, kind, points, axis, radius in edges[obj]:
            if kind not in kinds:
                continue
            if kind == "Line":
                ends = sorted(flat(to.multVec(p)) for p in points)
                if math.dist(*ends) > 2e-3:
                    put(part, name, "Line", ends)
            elif (to.multVec(axis) - zero).cross(look).Length < 1e-6:
                put(part, name, "Circle", [flat(to.multVec(points[0]))], radius)
        if parent.TypeId == "TechDraw::DrawViewSection" and "Line" in kinds:
            back = to.inverse()
            normal, at = back.multVec(parent.SectionNormal) - back.multVec(App.Vector()), back.multVec(parent.SectionOrigin)
            faces = [(i, f) for i, f in enumerate(shape.Faces, 1) if f.BoundBox.isCutPlane(at, normal)]
            for i, f in faces if len(faces) <= CUT_FACES else ():
                for e in [e for w in f.slice(normal, normal.dot(at)) for e in w.Edges if type(e.Curve).__name__ == "Line"]:
                    put(part, "Face%d" % i, "Line", [flat(to.multVec(v.Point)) for v in (e.Vertexes[0], e.Vertexes[-1])])
        if "Vertex" in kinds:
            for i, v in enumerate(shape.Vertexes, 1):
                put(part, "Vertex%d" % i, "Vertex", [flat(to.multVec(v.Point))])
    return out
