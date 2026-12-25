# SPDX-License-Identifier: LGPL-2.1-or-later
"""A mate on an imported part stays on its face, edge or point, or shows that it can't be found.

A body read from a STEP file has no history: its faces are numbers. When the file is read in again, or a newer version
of it takes its place, the faces can come in another order, and the mate stood on whatever had its number: the part
moved there without a message. Here the pick is found by what can be seen of it:
1. the body is the same, only in another order: the element that is exactly where the pick was;
2. the body changed and its faces come in the same order (they meet in the same edges and face the same ways): the same
   number, wherever it is now (a block made longer), unless another one is exactly where the pick was;
3. another order: the element that is exactly as it was, or lies in the same plane, cylinder or line.
Otherwise it is not known, and the mate waits as one on a lost face does.
A part with features of its own on an imported body has a history, but it starts at the import's numbers: when these are
in another order, the history says something else than it did, and the pick is found in the same way."""
import hashlib
import re

import FreeCAD as App

_MOST = 300         # so many faces' ways are kept with a mate; of a larger body every second, third ... one
_SAME = 0.6         # part of the faces that must face as before for their order to count as the same
_FEATURE = re.compile(r";:H-?[0-9a-f]|#[0-9a-f]")
_JOINS = re.compile(r"(?m)^[+-]\d+ \d+.*$")
_READ = {}          # (document, part) -> its last shapes, each with what was read of it: [(shape, {what: ...}), ...]


def _fw_log(site, err):
    from . import asmtrail
    asmtrail._fw_log(site, err)


def is_plain(shape):
    """FreeCAD knows no history of this shape: no names, or names that only number what a script put together."""
    if getattr(shape, "ElementMapSize", 1) == 0:
        return True
    from . import asmtrail
    n = shape.countElement("Face")
    return n > 0 and nameless([asmtrail._raw(shape, "Face%d" % (i + 1)) for i in {0, n // 3, n // 2, n - 1}])


def nameless(raws):
    """None of these history names holds the number of a feature."""
    return not any(r and _FEATURE.search(r) for r in raws)


def _code(face):
    """Kind and direction of a face in a few letters: a plane's normal, the axis of a round one."""
    surf = face.Surface
    kind = type(surf).__name__
    way = face.normalAt(0, 0) if kind == "Plane" else _upright(surf.Axis) if hasattr(surf, "Axis") else None
    text = kind + ("" if way is None else ",".join("%d" % round(x * 500) for x in way))
    return hashlib.md5(text.encode()).hexdigest()[:3]


def _upright(v):
    """An axis has no way round: the first number that is not 0 is positive."""
    v = App.Vector(v).normalize()
    first = next((x for x in v if abs(x) > 1e-6), 1.0)
    return v if first > 0 else v * -1


def order(shape):
    """[how the faces meet, in their order; which way each of them faces]"""
    text = shape.exportBrepToString()           # quick, also for some thousand faces: only what is made of what counts
    joins = "".join(_JOINS.findall(text, text.find("TShapes"), text.rfind("*") + 1))
    faces = shape.Faces
    step = len(faces) // _MOST + 1
    return [hashlib.md5(joins.encode()).hexdigest()[:16], "".join(_code(f) for f in faces[::step])]


def _read(target, shape, what, make):
    """What make() reads of a part's shape, once for all mates on it."""
    key = (target.Document.Name, target.Name)
    held = _READ.pop(key, [])
    _READ[key] = held               # the last one used is the last one to go
    while len(_READ) > 20:
        _READ.pop(next(iter(_READ)))
    known = next((d for s, d in held if s.isSame(shape)), None)
    if known is None:
        known = {}
        held.append((shape, known))
        del held[:-3]               # as it was, as it is, and one step of Undo
    if what not in known:
        known[what] = make()
    return known[what]


def waits(e, target, shape, g):
    """The part is made on an import and is not through with its rebuild (g: its state, -1 in the middle of one): it
    still has the shape from before the import was read in again."""
    if is_plain(shape):
        return False
    at = (e or {}).get("at")
    if at is not None and not at[0].isSame(shape) and not (
            _order(target, at[0]) == _order(target, shape) and _body(target, at[0]) == _body(target, shape)):
        return False                # it has the new one: the mates are solved right after this, on what is told now
    names = _read(target, shape, "names", lambda: [o.Name for o in getattr(target, "OutListRecursive", ())
                                                   if o.TypeId == "Part::Feature"])
    found = (target.Document.getObject(n) for n in names)
    return any(o is not None and (g < 0 or "Touched" in o.State) and is_plain(o.Shape) for o in found)


def replaced(e, shape):
    """A body without history was given another shape, and its part has not been rebuilt since: nothing counted that."""
    at = e.get("at")
    return at is not None and not at[0].isSame(shape) and is_plain(shape)


def imports(target, shape):
    """{name: shape} of the bodies without history that a part with features of its own is made on."""
    if is_plain(shape):
        return {}
    return _read(target, shape, "imports", lambda: {
        o.Name: o.Shape for o in getattr(target, "OutListRecursive", ())
        if o.TypeId == "Part::Feature" and not o.Shape.isNull() and is_plain(o.Shape)})


def taken(e, target, shape):
    """The part as the pick is known on it: (its shape, itself, the shapes of the imports it is made on)."""
    at = e.get("at")
    if at is not None and at[0].isSame(shape):
        return at
    based = imports(target, shape)
    if at is not None and at[2] and any(n in at[2] and not at[2][n].isSame(s) for n, s in based.items()) and \
            _order(target, at[0]) == _order(target, shape) and _body(target, at[0]) == _body(target, shape):
        # the import is a new one and the part is still as it was: it has not been rebuilt on it yet
        based.clear()
        based.update(at[2])
    return shape, target, based


def _order(target, shape):
    return _read(target, shape, "order", lambda: order(shape))


def _whole(shape):
    """The body as such, in whatever order its faces come: how many faces, where its corners are."""
    points = [v.Point for v in shape.Vertexes]
    return [len(shape.Faces), len(points)] + [
        round(sum(f(p) for p in points), 6)
        for f in (lambda p: p.x, lambda p: p.y, lambda p: p.z, lambda p: p.x * p.y + p.z * p.z, lambda p: p.x * p.z)]


def _body(target, shape):
    return _read(target, shape, "whole", lambda: _whole(shape))


def unplaced(shape):
    """The same shape, not a copy, without its place."""
    import Part
    shape = Part.Shape(shape)
    shape.Placement = App.Placement()
    return shape


def same_body(a, b):
    """The same faces in the same order, wherever the two stand."""
    try:
        a, b = unplaced(a), unplaced(b)
        return order(a) == order(b) and _near(_whole(a), _whole(b))
    except Exception as err:
        _fw_log("asmplainpick same", err)
        return False


def _own(shape, name):
    """What the pick itself looks like: its kind and direction, or those of the faces round an edge or a point."""
    try:
        import Part
        el = shape.getElement(name)
        if name.startswith("Face"):
            return _code(el)
        return "".join(sorted(_code(f) for f in shape.ancestorsOfType(el, Part.Face)))
    except Exception:
        return None


def carrier(el):
    """The plane, cylinder, line ... an element lies in, as numbers, or None. A mate only depends on that."""
    try:
        if el.ShapeType == "Vertex":
            return ["Point"] + list(el.Point)
        g = el.Surface if el.ShapeType == "Face" else el.Curve
        kind = type(g).__name__
        if kind == "Plane":
            n = el.normalAt(0, 0)
            return [kind] + list(n) + [n.dot(g.Position)]
        if kind in ("Cylinder", "Cone", "Toroid", "Circle"):
            a, c = _upright(g.Axis), App.Vector(g.Apex if kind == "Cone" else g.Center)
            if kind == "Cylinder":
                c = c - a * c.dot(a)
            size = {"Cone": lambda: [abs(g.SemiAngle)], "Toroid": lambda: [g.MajorRadius, g.MinorRadius]}
            return [kind] + list(a) + list(c) + size.get(kind, lambda: [g.Radius])()
        if kind == "Sphere":
            return [kind] + list(g.Center) + [g.Radius]
        if kind == "Line":
            a = _upright(g.Direction)
            c = App.Vector(g.Location)
            return [kind] + list(a) + list(c - a * c.dot(a))
    except Exception as err:
        _fw_log("asmplainpick carrier", err)
    return None


def _axis(lies):
    """The axis of what an element lies in, as a short text, or None: "Cylinder", x, y, z of its way, of a point on it."""
    if not lies or lies[0] not in ("Cylinder", "Cone", "Toroid", "Circle"):
        return None
    a, c = App.Vector(*lies[1:4]), App.Vector(*lies[4:7])
    text = ",".join("%.3f" % (round(x, 3) + 0.0) for x in tuple(a) + tuple(c - a * c.dot(a)))
    return hashlib.md5(text.encode()).hexdigest()[:5]


def _axes(target, shape):
    """The axes of the body's round faces."""
    return _read(target, shape, "axes", lambda: sorted({_axis(carrier(f)) for f in shape.Faces} - {None})[:_MOST])


def _anothers(told, held, target, shape, name):
    """The round element of this number has left the pick's axis, and it is on one that was another's, or another one is
    on the pick's now: holes that changed places in the file (one was moved, or their sizes changed too)."""
    was, now = _axis(held), _axis(carrier(shape.getElement(name)))
    return was is not None and now is not None and was != now and \
        (now in told.get("a", ()) or was in _axes(target, shape))


def _in_same(a, b):
    return a is not None and b is not None and a[0] == b[0] and len(a) == len(b) and _near(a[1:], b[1:])


def _near(a, b):
    return len(a) == len(b) and all(abs(x - y) <= 1e-6 * max(1.0, abs(x)) for x, y in zip(a, b))


def _elements(target, shape, name):
    """[(name, element, what it lies in)] of all faces, edges or points of the part."""
    kind = name.rstrip("0123456789")
    items = {"Face": "Faces", "Edge": "Edges", "Vertex": "Vertexes"}[kind]
    return _read(target, shape, kind, lambda: [("%s%d" % (kind, i + 1), el, carrier(el))
                                               for i, el in enumerate(getattr(shape, items))])


def _names(e):
    return [str(x).rsplit(".", 1)[-1].lstrip("?") for x in e["subs"]]


def facts(e):
    """What tells the picks apart on a part without history, or on an import, for the file; None for another part."""
    if e.get("plain"):
        return e["plain"]
    shape, target, based = e.get("at") or (None, None, None)
    if shape is None or not based and not (nameless(e["raw"]) and is_plain(shape)):
        return None
    try:
        names, picks = _names(e), []
        for n in names:
            own = carrier(shape.getElement(n))
            picks.append([_own(shape, n), own and [own[0]] + [round(x, 7) + 0.0 for x in own[1:]]])
        told = {"o": _order(target, shape), "w": _body(target, shape), "e": picks,
                "a": _axes(target, shape)}
        if based:
            told["b"] = {_name(target, n): _order(target.Document.getObject(n) or target, s) for n, s in based.items()}
        e["plain"] = told
        return told
    except Exception as err:
        _fw_log("asmplainpick facts", err)
        return None


def _name(target, name):
    """What an import is called in the part itself (target can be a configuration's copy of it)."""
    from . import asmhome
    return asmhome.name(target.Document.getObject(name))


def counts(e, target, shape):
    """The pick is found by what can be seen of it: there is no history to tell by, or it starts at numbers that stand
    for other faces now."""
    if is_plain(shape):
        from . import asmtrail
        if asmtrail.in_assembly(target) and asmtrail._arrays(target):
            return False            # the mates move it as a whole; its copies are told by their numbers
        return nameless(e["raw"]) and bool(e.get("plain") or e.get("at"))
    try:
        if e.get("at"):
            return moved_on(e, target, shape)
        return bool((e.get("plain") or {}).get("b")) and not _imports_as_before(e["plain"], target, shape)
    except Exception as err:
        _fw_log("asmplainpick counts", err)
        return False


def moved_on(e, target, shape):
    """An import that the part is made on has another shape than when the pick was looked at."""
    was = e["at"][2] if e.get("at") else None
    return bool(was) and any(n in was and not was[n].isSame(s) for n, s in imports(target, shape).items())


def read_again(e):
    """An import that the pick's part was made on has been given another shape since: nothing is learned from it now."""
    try:
        _shape, target, based = e.get("at") or (None, None, {})
        return any(not getattr(target.Document.getObject(n), "Shape", s).isSame(s) for n, s in based.items())
    except Exception:
        return True                 # the part is gone


def _imports_as_before(told, target, shape):
    """The faces of the imports the part is made on come in the order they had."""
    now = [(_name(target, n), _order(target.Document.getObject(n), s)) for n, s in imports(target, shape).items()]
    return all(_ordered(told["b"][n], x) for n, x in now if n in told["b"])


def _ordered(a, b):
    """The faces of two bodies come in the same order: they meet in the same edges and face the same ways."""
    return a[0] == b[0] and _ways(a[1], b[1]) >= _SAME


def look(e, target, shape):
    """asmtrail._look() for a part without history: ("is", name) or ("gone",) per pick, None when nothing is known."""
    told = facts(e)
    if not told:
        return [None] * len(e["subs"])
    try:
        found = [_find(e, k, told, target, shape, n) for k, n in enumerate(_names(e))]
        # on an import that was read in again it is learned anew: its history starts at other numbers now
        return [("new",) + x[1:] if "b" in told and x[0] == "is" else x for x in found]
    except Exception as err:
        _fw_log("asmplainpick look", err)
        return [None] * len(e["subs"])


def _ways(a, b):
    """How much of two bodies' faces, number by number, faces the same way (0 to 1)."""
    if len(a) != len(b) or not a:
        return 0.0
    n = len(a) // 3
    return sum(a[3 * i:3 * i + 3] == b[3 * i:3 * i + 3] for i in range(n)) / float(n)


def _find(e, k, told, target, shape, name):
    from . import asmtrail
    own, held = told["e"][k]
    was, memo, now = e["print"][k], e["memo"][k], _order(target, shape)
    spot = asmtrail._in_place(shape, was, memo)
    if spot is not None and _near(told["w"], _body(target, shape)):
        return "is", spot
    if "b" in told:
        ordered = False
        same = asmtrail._named(shape, e["raw"][k], name) if _imports_as_before(told, target, shape) else None
    else:
        ordered = _ordered(told["o"], now)
        same = name if ordered else None
    if same and _own(shape, same) == own:
        # two equal holes can have changed places in the file: then the number says one and the place says the other
        if spot == same or spot is None and not _anothers(told, held, target, shape, same):
            return "is", same
        return ("gone",)
    if spot is not None:
        return "is", spot
    if held and was is not None:
        # in the same plane, line ...: the one that reaches to where the pick was
        at = App.Vector(*was[1:4])
        there = [(n, el.BoundBox) for n, el, lies in _elements(target, shape, name) if _in_same(held, lies)]
        there = [(n, box) for n, box in there if _reaches(box, at)]
        if there:
            return "is", min(there, key=lambda x: (x[1].Center - at).Length)[0]
    if ordered and memo is not None:            # turned a little, the others stand: a draft was changed
        there = _pr_signature(shape, name)
        if there is not None and there[1] == memo[1] and memo[3] is not None and there[3] is not None and \
                abs(App.Vector(there[3]).normalize().dot(App.Vector(memo[3]).normalize())) > 0.7:
            return "is", name
    return ("gone",)


def _reaches(box, point):
    wide = App.BoundBox(box)
    wide.enlarge(1e-4)
    return wide.isInside(point)


def _pr_signature(shape, name):
    from . import persistrefs
    return persistrefs.signature(shape, name)
