# SPDX-License-Identifier: LGPL-2.1-or-later
"""Four kinds of fillet that must not close FreeCAD: as big as the arc it runs along, wider than a face and on round an arc, at a
difficult corner, or beside a round that is nearer than it reaches. And a chamfer that must not go on for ever: at a corner of a cone.

FreeCAD's kernel (OpenCASCADE 8) can crash on a constant fillet whose radius is exactly that of an open arc in its path, when the
fillet ends at an end of that arc: the middle line of the round shrinks to a point there. About one in eight of such fillets on
simple shapes did. Python cannot catch that: FreeCAD is gone, with everything that is open in it. A millionth of a millimetre less
is made or refused as any other fillet is.

The kernel can also crash when a fillet runs on round an arc, ends at a corner, and is wider than a flat face on its way.
A hair less does not help there: such a fillet is refused, as others that do not fit are.

And it can crash, or go on for ever, at a corner where four edges meet, or a free-form face, or an edge shorter than the radius: one
in 600 of such fillets, and none of 2,500 at other corners. It can go on for minutes too along the rim of an undercut pocket where a
small cut left a short piece of that rim.

And it crashes beside another round: the rim of a pocket, with less flat face than the radius between it and the rounded rim of the next
pocket. One in seven of such fillets did, none beside a sharp or a chamfered rim.

So such a fillet is tried in a second, invisible FreeCAD first (fillettrial.py). Only when that one crashes, FreeCAD gets the smaller
radius. The wide one is made here only when it was made there, the one at a difficult corner or beside a round unless that one crashed.

A chamfer has gone on for ever where the round edge of a cone and another picked edge meet at a corner: 12 of 153 round the top of a cone
that stands against a higher wall, none at a cylinder or a slope. Most of the others there come out broken, some with edges of many metres:
one in seven took more than 8 seconds to draw, up to minutes. So such a chamfer is tried in the second FreeCAD too, and refused when it does
not come back or is far larger than the part. One that is only a little broken is made, as ever, and seamturn.py cures or marks it.
Switch FilletArcGuard (Mod/FreeWorks, on).
"""
import math

import FreeCAD as App

FILLET, CHAMFER = "PartDesign::Fillet", "PartDesign::Chamfer"
SIZE = {FILLET: "Radius", CHAMFER: "Size"}
LESS = 1e-6         # mm. At 10 mm 1e-7 less still crashes
NEAR = 5e-7         # mm: as big as the arc
GOES_ON = 1e-4      # radians: the next edge goes on from the arc without a corner
LINES = ("Line", "LineSegment")
SIMPLE = ("Plane", "Cylinder", "Cone", "Sphere", "Toroid")
FAR = 4.0           # times the radius: so far a fillet comes at an edge of 28 degrees
SMOOTH = 0.1        # radians: FreeCAD's fillet runs on into the next edge
WAIT = 30.0         # seconds for the trial at most, 5 for a small part (a sound chamfer took 1.3); a slower one counts as a crash

REFUSED = "The fillet could not be made at these sizes: try smaller ones."
REFUSED_CHAMFER = "The chamfer could not be made with these edges at this size: try another size, or fewer edges."

_observer = None
_running = set()    # the documents that are being rebuilt
_held = {}          # (document, fillet or chamfer) -> the size that would crash and its rule, taken out for one rebuild
_tried = {}         # what was tried -> True (made), False (refused) or "crash"
_looked = {}        # (solid, edge number, radius) -> the fillet runs past one of the edge's two flat faces
_last_key = []      # the last solid and its key
_sides = []         # the last solid and what _flat_sides made of it
_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FilletArcGuard", True)


def _kind(edge):
    try:
        return type(edge.Curve).__name__
    except TypeError:       # a kind of curve that FreeCAD has no name for
        return ""


def _same_size(edge, radius):
    return _kind(edge) == "Circle" and abs(edge.Curve.Radius - radius) < NEAR and len(edge.Vertexes) == 2


def typed(value):
    """The size a person typed, for one that was made LESS smaller: 1.999999 is 2."""
    whole = round(value + LESS, 4)
    return whole if abs(whole - LESS - value) < 1e-9 else value


def _along(edge, at):
    """The edge's direction there, or None where it has none (the tip of a cone, a bad curve)."""
    try:
        return edge.tangentAt(edge.Curve.parameter(at)) if _kind(edge) else edge.tangentAt(
            min(edge.ParameterRange, key=lambda u: edge.valueAt(u).distanceToPoint(at)))
    except Exception:
        return None


def _next(shape, edge, vertex, angle):
    """The edges that go on from this end of the edge, turning less than angle."""
    import Part
    at = vertex.Point
    along = _along(edge, at)
    out = []
    for other in shape.ancestorsOfType(vertex, Part.Edge):
        if other.isSame(edge) or other.Degenerated:
            continue
        way = _along(other, at)
        turn = 1.0 if along is None or way is None else along.getAngle(way)
        if min(turn, 3.141592653589793 - turn) < angle:
            out.append(other)
    return out


def _path(shape, edges):
    """(edge, the edges it runs on into at each of its ends) for all that FreeCAD's fillet of these edges takes."""
    path, seen = list(edges), {e.hashCode() for e in edges}
    while path:
        edge = path.pop()
        if edge.Degenerated:
            continue
        ends = [_next(shape, edge, vertex, SMOOTH) for vertex in edge.Vertexes] if len(edge.Vertexes) == 2 else []
        for other in (o for end in ends for o in end):
            if other.hashCode() not in seen:
                seen.add(other.hashCode())
                path.append(other)
        yield edge, ends


def at_risk(shape, edges, radius):
    """An arc of this radius with a corner at one of its ends lies in the path of the fillet."""
    return any(_same_size(e, radius) for e in shape.Edges) and any(
        _same_size(edge, radius) and not all(_next(shape, edge, vertex, GOES_ON) for vertex in edge.Vertexes)
        for edge, _ends in _path(shape, edges))


def _solid_key(shape):
    """The same for a solid that was rebuilt the same way, with its edges in the same order. Volume, area and corner points are not
    enough: a slot closed by an arc at one end has all three, whichever end is round. As a hash: the points of a large part take 200 KB."""
    if _last_key and _last_key[0].isSame(shape):        # it takes up to a quarter of a second, and many sizes are tried on one solid
        return _last_key[1]
    at, edges = [], shape.Edges
    for edge in edges:
        first, last = edge.ParameterRange
        try:
            ends = edge.valueAt(first), edge.valueAt((first + last) / 2.0)
        except Exception:
            ends = ()           # the tip of a cone
        at.append(tuple(round(x, 5) for p in ends for x in (p.x, p.y, p.z)))
    _last_key[:] = shape, (len(edges), round(shape.Volume, 6), round(shape.Area, 6), hash(tuple(at)))
    return _last_key[1]


def wide(shape, edges, radius):
    """A run of tangent edges with an arc in it and a corner at its end goes along a flat face that is narrower than the fillet."""
    import Part
    from . import conicfillet
    met, solid = set(), None
    for picked in edges:
        if picked.hashCode() in met:
            continue
        run = list(_path(shape, [picked]))
        met.update(edge.hashCode() for edge, _ends in run)
        straight = [edge for edge, _ends in run if _kind(edge) in LINES]
        if len(straight) == len(run) or all(all(ends) for _edge, ends in run):
            continue
        for edge in straight:
            faces = shape.ancestorsOfType(edge, Part.Face)
            if len(faces) == 2 and all(type(f.Surface).__name__ == "Plane" for f in faces):
                # an import tries edges of the same solid a hundred times, each time rebuilt: this look takes up to a second
                solid = solid or _solid_key(shape)
                key = solid, shape.findSubShape(edge)[1], radius
                if key not in _looked:
                    while len(_looked) > 2000:
                        del _looked[next(iter(_looked))]
                    _looked[key] = conicfillet.overflows(shape, edge, faces, radius, radius, radius)
                if _looked[key]:
                    return True
    return False


def hard_corner(shape, edges, radius):
    """The path of the fillet has a corner with four edges, with a free-form face or with an edge shorter than the radius, or a piece at
    a sharp edge that is shorter than the fillet reaches there, or it ends in a piece shorter than the radius (a pocket's rim that runs on
    into the round it cuts), or another round is nearer than the fillet reaches."""
    import Part
    run = list(_path(shape, edges))
    if any(edge.Length < radius and any(ends) and not all(ends) for edge, ends in run):
        return True
    path = [edge for edge, _ends in run]
    taken, seen = {edge.hashCode() for edge in path}, set()
    for vertex in (v for edge in path for v in edge.Vertexes):
        if vertex.hashCode() in seen:
            continue
        seen.add(vertex.hashCode())
        here = {e.hashCode(): e for e in shape.ancestorsOfType(vertex, Part.Edge) if not e.Degenerated}
        if len(here) > 3 or any(e.Length < radius for code, e in here.items() if code not in taken):
            return True
        if len(here) == 3 and any(_face_kind(f) not in SIMPLE for f in shape.ancestorsOfType(vertex, Part.Face)):
            return True
    return any(edge.Length < 2 * radius and edge.Length < 1.05 * _reach(shape, edge, radius) for edge in path) or \
        any(_beside_a_round(shape, edge, radius, taken) for edge in path)


def _beside_a_round(shape, edge, radius, taken):
    """On a flat face beside this edge a round begins nearer than the fillet comes. taken: the edges of the fillet itself."""
    faces, beside = _flat_sides(shape), []
    sides = faces.get(edge.hashCode(), ())
    far = _box(edge, radius * FAR)
    for flat, rows in (side for side in sides if side[1]):
        beside += [(flat, near, face) for near, code, face, box in rows if code not in taken and far.intersect(box)]
    if not beside or len(sides) != 2:
        return False
    at = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
    one, other = (face.normalAt(*face.Surface.parameter(at)) for face, _rows in sides)
    wide = radius * min(math.tan(min(one.getAngle(other), 3.0) / 2), FAR)
    return any(1e-6 < edge.distToShape(near)[0] < wide and _smooth(near, flat, face) for flat, near, face in beside)


def _smooth(edge, flat, face):
    """The face goes on from the flat one without a corner there."""
    at = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
    return face.normalAt(*face.Surface.parameter(at)).getAngle(flat.normalAt(0, 0)) < SMOOTH


def _box(edge, more=0.0):
    """A box that the edge is in for certain: FreeCAD's own is that of its picture, short on an arc."""
    box = edge.BoundBox
    if not box.isValid():
        return App.BoundBox(-1e9, -1e9, -1e9, 1e9, 1e9, 1e9)
    box.enlarge((0.0 if _kind(edge) in LINES else 0.5 * box.DiagonalLength) + 1e-3 + more)
    return box


def _flat_sides(shape):
    """{hash code of an edge: [(face beside it, what may be a round next to that face)]}, the latter only for a flat face: (edge, its hash
    code, the face behind it, a box round the edge). Made once for a solid: many sizes are tried on it."""
    if _sides and _sides[0].isSame(shape):
        return _sides[1]
    owners, faces = {}, [(face, _face_kind(face) == "Plane", [(e, e.hashCode()) for e in face.Edges]) for face in shape.Faces]
    for n, (_face, _flat, edges) in enumerate(faces):
        for _edge, code in edges:
            owners.setdefault(code, []).append(n)
    rows = []
    for n, (_face, flat, edges) in enumerate(faces):
        behind = [(e, code, m) for e, code in edges for m in owners[code] if m != n and not faces[m][1]] if flat else []
        rows.append([(e, code, faces[m][0], _box(e)) for e, code, m in behind if not e.Degenerated])
    _sides[:] = shape, {code: [(faces[n][0], rows[n]) for n in found] for code, found in owners.items()}
    return _sides[1]


def _reach(shape, edge, radius):
    """How far the fillet comes on the two faces beside a sharp edge, 0 at any other."""
    import Part
    faces = shape.ancestorsOfType(edge, Part.Face)
    if len(faces) != 2:
        return 0.0
    at = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
    one, other = (face.normalAt(*face.Surface.parameter(at)) for face in faces)
    turn = one.getAngle(other)
    return radius * math.tan(turn / 2) if 1.6 < turn < 3.1 else 0.0


def _face_kind(face):
    try:
        return type(face.Surface).__name__
    except TypeError:       # a kind of surface that FreeCAD has no name for
        return ""


def _names(shape, edges):
    return ["Edge%d" % shape.findSubShape(e)[1] for e in edges]


def _trial(shape, picks, radius, chamfer=False):
    """What the second FreeCAD made of it: True, False (refused), "crash" or None (there is no second FreeCAD).
    picks: edge names, with one radius or (at the start, at the end) for all; or (edge name, radius at its start, at its end).
    chamfer: radius is its size, (one, other) or a step's (type, size, other size, angle, side)."""
    from . import fillettrial
    key = (_solid_key(shape), tuple(picks), radius, chamfer)
    if key not in _tried:
        got = fillettrial.tried(shape, picks, radius if isinstance(radius, tuple) else (radius,),
                                min(WAIT, 5 + len(shape.Faces) / 20), chamfer)
        if got is None:
            return None
        while len(_tried) > 200:
            del _tried[next(iter(_tried))]
        _tried[key] = got
    return _tried[key]


def safe(shape, edges, radius):
    """The radius with which FreeCAD's fillet of these edges does not crash: this one, a hair less, or 0 when there is none."""
    try:
        if radius <= 10 * LESS or not _on():
            return radius
        arc, broad = at_risk(shape, edges, radius), wide(shape, edges, radius)
        if not arc and not broad:
            return 0.0 if _crashes(shape, edges, radius) else radius
        got = _trial(shape, _names(shape, edges), radius)
        if arc and got in ("crash", None):      # no second FreeCAD: the smaller radius or none is safe
            radius -= LESS
            if not broad:
                return 0.0 if _crashes(shape, edges, radius) else radius
            got = _trial(shape, _names(shape, edges), radius)
        if broad and got is not True:       # refused there, it can still crash here: it depends on what is in memory
            return 0.0
    except Exception as err:
        _fw_log("arcfillet.py:safe", err)
    return radius


def _crashes(shape, edges, radius):
    return hard_corner(shape, edges, radius) and _trial(shape, _names(shape, edges), radius) == "crash"


def _cone_corner(shape, edges):
    """In the path of the chamfer an edge of a cone meets another edge at a corner."""
    import Part
    path = [edge for edge, _ends in _path(shape, edges)]
    taken = {edge.hashCode() for edge in path}
    for edge in path:
        if len(edge.Vertexes) == 2 and any(_face_kind(face) == "Cone" for face in shape.ancestorsOfType(edge, Part.Face)):
            for vertex in edge.Vertexes:
                on = {e.hashCode() for e in _next(shape, edge, vertex, SMOOTH)}
                here = {e.hashCode() for e in shape.ancestorsOfType(vertex, Part.Edge) if not e.isSame(edge)}
                if (here & taken) - on:
                    return True
    return False


def endless(shape, edges, sizes, rows=None):
    """FreeCAD's chamfer of these edges would go on for ever, or come out far larger than the part.
    sizes: as in _trial, or rows: (edge number, one size, the other) of each."""
    try:
        if not _on() or not _cone_corner(shape, edges):
            return False
        picks = _names(shape, edges)
        every = {size for _i, *ends in rows for size in ends} if rows else set(sizes)
        if len(sizes) == 5:
            every = set(sizes[1:2] if sizes[0] == "Equal distance" else sizes[1:3] if sizes[0] == "Two distances" else ())
        if len(every) == 1:         # the same chamfer, however it is asked for: tried once
            sizes = tuple(every)
        elif rows:
            picks = [("Edge%d" % i, *ends) for i, *ends in rows]
        return _trial(shape, picks, sizes, True) == "crash"
    except Exception as err:
        _fw_log("arcfillet.py:endless", err)
        return False


def chamfer(shape, *sizes_and_edges):
    """shape.makeChamfer(size, edges) or (size, other size, edges), refused where that would go on for ever."""
    *sizes, edges = sizes_and_edges
    if endless(shape, edges, tuple(sizes)):
        raise RuntimeError(REFUSED_CHAMFER)
    return shape.makeChamfer(*sizes, edges)


def fitting_chamfer(shape, *sizes_and_edges):
    """The same for a feature that nothing looks at later: refused too when it comes out broken and with far more or less than the chamfer.
    One with only a small flaw stays, as it did."""
    out = chamfer(shape, *sizes_and_edges)
    *sizes, edges = sizes_and_edges
    size, run = max(sizes), sum(edge.Length for edge, _ends in _path(shape, edges))
    if shape.Solids:
        wrong = len(out.Solids) != len(shape.Solids) or abs(out.Volume - shape.Volume) > 4 * size * size * run
    else:
        wrong = abs(out.Area - shape.Area) > 8 * size * run
    if wrong and not out.isValid():
        raise RuntimeError(REFUSED_CHAMFER)
    return out


def make(shape, radius, edges, end=None):
    """shape.makeFillet with a safe radius. end: another radius at the end of each edge."""
    if end is not None and end != radius:
        numbers = [shape.findSubShape(e)[1] for e in edges]
        _i, radius, end = _less_rows(shape, [(i, radius, end) for i in numbers])[0]
        if _on():
            broad = wide(shape, edges, max(radius, end))
            if broad or hard_corner(shape, edges, max(radius, end)):
                got = _trial(shape, _names(shape, edges), (radius, end))
                if got == "crash" or broad and got is not True:
                    raise RuntimeError(REFUSED)
        return shape.makeFillet(radius, end, edges)
    radius = safe(shape, edges, radius)
    if not radius:
        raise RuntimeError(REFUSED)
    return shape.makeFillet(radius, edges)


def safe_rows(shape, rows):
    """The same for (edge number, radius at its start, at its end) rows: a hair less wherever an arc's size could crash.
    A size that changes along the edge and is the arc's at one end crashes too, one in 200."""
    rows = _less_rows(shape, rows)
    if _wide_rows(shape, rows):
        raise RuntimeError(REFUSED)
    return rows


def _wide_rows(shape, rows):
    try:
        if not _on():
            return False
        edges = shape.Edges
        broad = any(wide(shape, [edges[i - 1]], max(ends)) for i, *ends in rows)
        if not broad and not hard_corner(shape, [edges[i - 1] for i, *_ends in rows], max(r for _i, *ends in rows for r in ends)):
            return False
        got = _trial(shape, [("Edge%d" % i, *ends) for i, *ends in rows], 0.0)
        return got == "crash" or broad and got is not True
    except Exception as err:
        _fw_log("arcfillet.py:wide", err)
        return False


def _less_rows(shape, rows):
    try:
        if not _on():
            return rows
        edges = shape.Edges
        arcs = [e.Curve.Radius for e in edges if _kind(e) == "Circle"]
        sizes = {r for _i, *ends in rows for r in ends if r > 10 * LESS and any(abs(a - r) < NEAR for a in arcs)}
        risky = {r for r in sizes if at_risk(shape, [edges[i - 1] for i, *ends in rows if r in ends], r)}
        return [(i, *(r - LESS if r in risky else r for r in ends)) for i, *ends in rows] if risky else rows
    except Exception as err:
        _fw_log("arcfillet.py:rows", err)
        return rows


def _edges_of(fillet, shape):
    if getattr(fillet, "UseAllEdges", False):
        return shape.Edges
    out = []
    for name in fillet.Base[1]:
        part = shape.getElement(name)
        out += [part] if part.ShapeType == "Edge" else part.Edges
    return out


def _radius_back(fillet):
    """True when check() had taken this fillet's radius or chamfer's size out."""
    if (fillet.Document.Name, fillet.Name) not in _held:
        return False
    radius, rule = _held.pop((fillet.Document.Name, fillet.Name))
    setattr(fillet, SIZE[fillet.TypeId], radius)
    if rule is not None:
        fillet.setExpression(SIZE[fillet.TypeId], rule)
    return True


def _give_back(doc, only=None):
    """The rebuild is over: the fillets that were not tried get their radius back and keep the error."""
    for name in [name for where, name in _held if where == doc.Name and only in (None, name)]:
        fillet = doc.getObject(name)
        if fillet is None:
            del _held[doc.Name, name]
        elif _radius_back(fillet):
            App.Console.PrintWarning("%s: the %s can't be made at this %s. Edit it and try a smaller one.\n" % (
                fillet.Label, *(("fillet", "radius") if fillet.TypeId == FILLET else ("chamfer", "size"))))


def check(fillet):
    """The feature is about to be rebuilt: a radius that would crash FreeCAD is made a hair less."""
    try:
        if fillet.TypeId not in SIZE or fillet.Base is None or getattr(fillet, "Suppressed", False):
            return
        shape = fillet.Base[0].Shape
        if shape.isNull():
            return
        _radius_back(fillet)        # what it stands on is new since the first look
        size = SIZE[fillet.TypeId]
        rule, value = _now(fillet, size)
        radius = float(getattr(value, "Value", value))
        if fillet.TypeId == FILLET:
            less = safe(shape, _edges_of(fillet, shape), radius)
        else:
            others = (float(getattr(value, "Value", value)) for value in (_now(fillet, name)[1] for name in ("Size2", "Angle")))
            edges = _edges_of(fillet, shape)
            less = 0.0 if endless(shape, edges, (fillet.ChamferType, radius, *others, fillet.FlipDirection)) else radius
        if less == radius:
            return
        if not less:        # FreeCAD refuses a radius of 0 without a try
            _held[fillet.Document.Name, fillet.Name] = radius, rule
            if rule is not None:
                fillet.setExpression(size, None)
            setattr(fillet, size, 0)
            return
        if rule is None:
            fillet.Radius = less
        else:
            unit = " mm" if hasattr(value, "Value") else ""
            fillet.setExpression("Radius", "(%s) - %.6f%s" % (rule, LESS, unit))
        App.Console.PrintWarning("%s: a fillet of exactly the arc's radius closes FreeCAD here. It is made %g mm smaller.\n"
                                 % (fillet.Label, LESS))
    except Exception as err:
        _fw_log("arcfillet.py:check", err)


def _now(step, name):
    """(its rule or None, its value) of a size, also when the rule was not worked out yet."""
    rule = next((text for path, text in step.ExpressionEngine if path.lstrip(".") == name), None)
    return rule, getattr(step, name) if rule is None else step.evalExpression(rule)


def recompute(obj):
    """obj.recompute(), which no observer hears of before."""
    if obj.TypeId == "PartDesign::Draft":
        from . import draftwait
        return draftwait.recompute(obj)
    if obj.TypeId not in SIZE:
        return obj.recompute()
    check(obj)
    try:
        return obj.recompute()
    finally:
        _give_back(obj.Document, obj.Name)      # the others may still wait for the document's rebuild


def refused(obj, text):
    """FreeCAD's reason is the size of 0 that check() gave this fillet or chamfer."""
    size = SIZE.get(getattr(obj, "TypeId", ""))
    return "greater than zero" in (text or "") and size is not None and getattr(obj, size).Value > 0


def hint(fillet):
    """What the Fillet page adds when a fillet as big as an arc in its path is refused, or ""."""
    try:
        size = fillet.Radius.Value
        shape = fillet.Base[0].Shape
        edges = _edges_of(fillet, shape)
        if at_risk(shape, edges, size) or at_risk(shape, edges, size + LESS):
            return " An arc in its path has exactly this radius: a slightly smaller one can work."
    except Exception as err:
        _fw_log("arcfillet.py:hint", err)
    return ""


class _Observer:
    def slotBeforeRecomputeDocument(self, doc):
        _give_back(doc)
        _running.add(doc.Name)
        for fillet in doc.findObjects(FILLET) + doc.findObjects(CHAMFER):
            if "Touched" in fillet.State:
                check(fillet)

    def slotRecomputedObject(self, obj):
        """What a fillet stands on, or takes its radius from, is new; the fillet comes after it. Not after one step on its own:
        nothing would give the radius back, and a saved file or a Redo had 0."""
        for user in obj.InList:
            if user.TypeId in SIZE and user.Document.Name in _running:
                check(user)

    def slotRecomputedDocument(self, doc):
        _running.discard(doc.Name)
        _give_back(doc)


def install():
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
