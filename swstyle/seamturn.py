# SPDX-License-Identifier: LGPL-2.1-or-later
"""Fillets and chamfers that come out broken across the line where a round face starts.

A full cylinder or cone face starts and ends at one line, its seam (the 0 degree side of the sketch circle). Where a
fillet or chamfer beside such a face reaches over that line, OpenCascade can leave a face with a wrong outline or a round
face the wrong way about. FreeCAD's own Fillet and Chamfer then say "Up-to-date" over a solid that is not one: the volume
is wrong, and later steps fail or go wrong. A small change of an earlier size is enough to get there.

Two cures, in this order:

- mended(): a flat face gets rid of the wrong lines in its outline. Nothing else changes.
- turned(): the round face gets its line on another side, and the fillet is made again. The shape is the same; only
  the line is elsewhere.

attempt() is for FreeWorks' own fillets. FreeCAD's Fillet and Chamfer are mended right after their rebuild, before
anything that uses them is rebuilt, whether a page is open or not; the names of their faces and edges are handed on,
so later steps keep their picks.

A result that is broken and that neither cure helps (another reason, such as two rounds that no longer fit on a thinner
plate) is not left without a word: the feature has the red or the yellow mark, a row in What's Wrong and its text in
the tooltip, and the Report view says so (fault()).

One that runs into a closed hollow of the part fills the hollow without a word (filletrescue.fills_hollow). It is made again as
if the hollow were not there, and the hollow cut out of it.

A chamfer that FreeCAD carried on along edges tangent to the picked ones, round a corner too tight for its size, is left out as
in SOLIDWORKS: the step has the shape of the one before it and the red mark, until it fits again. That goes for a broken
solid, and for a sound one where an edit of an earlier step or the chamfer's page brings it about. An older part, a macro or an
import keeps its sound one.
"""
import math
import re

import FreeCAD as App

from . import arcfillet, inparts, ownround

FILLET, CHAMFER = "PartDesign::Fillet", "PartDesign::Chamfer"
SWITCH = "FilletAcrossSeam"     # Mod/FreeWorks: off = FreeCAD's own result as it is
TIGHT = "ChamferTightRefused"   # Mod/FreeWorks: off = a sound chamfer round a corner too tight for it stays
TIGHT_NEW = "ChamferTightRefusedNew"    # off = the Chamfer page makes one, and only an edit of an earlier step brings the refusal
SIDES = (180, 100, -100, 140, -140)     # where the line goes, in degrees from the picked edges
MANY = 40                       # faces: turning the round faces' seams takes longer than some more fillets then
LOOSE = 0.1                     # mm: an edge of a round face that runs this far from the face is a wrong one
SEVERAL = 8                     # picked edges: with fewer, another order never helped
_faults = {}                    # (document, feature): (the broken shape's number, text, True for an error)
_hopeless = []                  # the last steps whose own shape is really broken
_before = {}                    # (document, feature): a chamfer's shape from before the rebuild that is running
_busy = set()
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def _refuses_tight():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(TIGHT, True)


def _asked_for(obj):
    """obj is on its page now, and the page makes chamfers round a corner too tight for them (TIGHT_NEW is off)."""
    if App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(TIGHT_NEW, True) or not App.GuiUp:
        return False
    from . import filletpm
    page = filletpm.current()
    return page is not None and getattr(page, "feature", None) is obj and not getattr(page, "_taken_back", False)


def _curved(face):
    return type(face.Surface).__name__ in ("Cylinder", "Cone")


def _round_faces(shape, edges):
    """The cylinder and cone faces that go all the way round and that the edges touch."""
    ends = {v.hashCode() for e in edges for v in e.Vertexes}
    return [f for f in shape.Faces if any(v.hashCode() in ends for v in f.Vertexes)
            and _curved(f) and any(e.isSeam(f) for e in f.Edges)]


def _far(shape):
    """A tolerance that no edge of a result on shape can have rightly: larger than all of shape. OpenCascade gives it to the
    edges of a corner patch that flew off, some million kilometres, in a fillet it calls valid."""
    return max([shape.BoundBox.DiagonalLength] + [e.Tolerance for e in shape.Edges])


def loose(out, shape):
    """A round face of out has an edge far from it that shape has not. OpenCascade calls such a result valid: it gives the
    edge a tolerance as large as the gap (29 mm on a cone), and the volume is wrong."""
    from . import filletrescue
    most = max([e.Tolerance for e in out.Edges] or [0.0])
    if most <= LOOSE:
        return False
    if most > _far(shape):
        return True
    wide = [e.Tolerance for f in filletrescue.changed_faces(out, shape) if _curved(f) for e in f.Edges]
    return bool(wide) and max(wide) > max([LOOSE] + [e.Tolerance for e in shape.Edges])


def _gap(shape, v):
    """How far the ends of the edges at v are from it."""
    import Part
    return max(min((e.valueAt(t) - v.Point).Length for t in e.ParameterRange) for e in shape.ancestorsOfType(v, Part.Edge))


def tighten(shape):
    """Such a result also widens the corner points that it shares with shape, the step before it. Give them back what
    they need: the distance to the ends of their edges."""
    import Part
    for v in shape.Vertexes:
        if v.Tolerance > LOOSE:
            gap = _gap(shape, v)
            if gap < v.Tolerance / 10:
                v.fixTolerance(max(1e-7, 1.01 * gap), Part.Vertex)


def _right(out, shape):
    """out is a sound result on shape."""
    from . import filletrescue
    return (not out.isNull() and len(out.Solids) == len(shape.Solids) and out.Volume > 0 and filletrescue.whole(out)
            and not loose(out, shape) and all(abs(f.Area) < shape.Area for f in filletrescue.changed_faces(out, shape)
                                              if any(e.Degenerated for e in f.Edges)))      # _off_its_patch; an area takes 4 ms


def _off(face, edge, parts=4):
    """How far the edge's line on the face's surface runs from the edge itself."""
    line, a, b = face.curveOnSurface(edge)
    t0, t1 = edge.ParameterRange
    worst = 0.0
    for k in [i / parts for i in range(parts + 1)]:
        q = line.value(a + (b - a) * k)
        worst = max(worst, (face.Surface.value(q.x, q.y) - edge.valueAt(t0 + (t1 - t0) * k)).Length)
    return worst


def mended(out, shape):
    """Cure out in place: a flat face needs no line of its own for an edge, so a wrong one is taken off, and the edges'
    lines are set to run in step with them again. The faces and edges stay the same ones. True when out is sound now."""
    import Part
    from . import filletrescue
    broken = [f for f in filletrescue.changed_faces(out, shape) if len(f.Edges) <= 400 and not filletrescue.whole(f)]
    if not any(type(f.Surface).__name__ == "Plane" for f in broken):
        return False
    fix = Part.ShapeFix.Edge()
    for f in broken:
        if type(f.Surface).__name__ == "Plane":
            for e in f.Edges:
                if _off(f, e) > 1e-4:
                    fix.fixRemovePCurve(e, f)
    for f in broken:
        for e in f.Edges:
            fix.fixSameParameter(e)
    return _right(out, shape)


def _fitted(out, shape):
    import Part
    from . import filletrescue
    wide = [(f, e) for f in filletrescue.changed_faces(out, shape) for e in f.Edges if e.Tolerance > LOOSE]
    if not wide or len(wide) > 100:
        return False
    before = {v.hashCode() for v in shape.Vertexes}
    fix = Part.ShapeFix.Edge()
    for _f, e in wide:
        e.fixTolerance(1e-7, Part.Edge)
        for v in e.Vertexes:
            v.fixTolerance(1e-3, Part.Vertex)       # with a wide corner point a wrong line is not seen
    for f, e in wide:
        if (type(f.Surface).__name__ in ("Cylinder", "Cone", "Toroid") and _off(f, e) > 1e-3 and not e.isSeam(f)
                and fix.fixRemovePCurve(e, f)):
            fix.fixAddPCurve(e, f, False, 1e-5)
    for _f, e in wide:
        fix.fixSameParameter(e)
    for f, e in wide:
        far = 1.1 * _off(f, e, 60)
        if far > LOOSE:
            return False
        if far > e.Tolerance:
            e.fixTolerance(far, Part.Edge)
        for v in e.Vertexes:
            need = max(max([1.01 * _gap(s, v)] + [o.Tolerance for o in s.ancestorsOfType(v, Part.Edge)])     # no edge's is larger
                       for s in ((out, shape) if v.hashCode() in before else (out,)))
            if need > 2 * LOOSE:
                return False
            if v.Tolerance < need:
                v.fixTolerance(need, Part.Vertex)
    return out.isValid() and _right(out, shape)


def fitted(out, shape):
    """Cure out in place where only its edges' tolerances are too wide: the edges lie on their faces, but their lines on
    the faces were off. Tried on a copy first, so that out stays as it is when that does not help."""
    if not loose(out, shape):
        return False
    before = {e.hashCode() for e in shape.Edges if e.Tolerance > LOOSE}
    if before and any(e.hashCode() in before for e in out.Edges):
        return False            # the step before has them too, and it is not to change
    return _fitted(out.copy(), shape) and _fitted(out, shape)


def _off_its_patch(face):
    """A line of the corner patch face ends outside the patch: OpenCascade took the number for it from the patch beside it."""
    if type(face.Surface).__name__ != "BSplineSurface" or not any(e.Degenerated for e in face.Edges):
        return False
    a, b, c, d = face.Surface.bounds()
    far = 0.01 * max(b - a, d - c)
    for e in face.Edges:
        line, t0, t1 = face.curveOnSurface(e)
        if any(not (a - far < q.x < b + far and c - far < q.y < d + far) for q in (line.value(t0), line.value(t1))):
            return True
    return False


def _repatched(out, shape):
    """out with new lines on the corner patches that flew off, or None. Their surface is right and so are the edges in space;
    an edge of no length, where the patch runs to a point, gets its line anew too."""
    import itertools
    import Part
    out, pairs, fix = out.copy(), [], Part.ShapeFix.Edge()
    for old in out.Faces:
        if not _off_its_patch(old):
            continue
        edges = [e for e in old.OuterWire.OrderedEdges if not e.Degenerated]
        for e in edges:
            if e.Tolerance > LOOSE:
                need = max([_off(f, e, 60) for f in out.ancestorsOfType(e, Part.Face) if not f.isSame(old)] or [0.0])
                e.fixTolerance(max(1e-4, 1.1 * need), Part.Edge)
        for v in old.Vertexes:
            v.fixTolerance(max([1e-4, 1.01 * _gap(out, v)] + [e.Tolerance for e in out.ancestorsOfType(v, Part.Edge)]), Part.Vertex)
        surface = old.Surface
        face = Part.Face(surface, Part.Wire(edges))
        for e in face.Edges:
            fix.fixAddPCurve(e, face, False, 1e-5)
        wire = Part.ShapeFix.Wire(face.OuterWire, face, 1e-4)
        wire.fixDegenerated()
        face = Part.Face(surface, wire.wire())
        if not face.isValid():
            return None
        pairs.append((old, face, face.reversed()))
    if not 0 < len(pairs) < 4:
        return None
    for ways in itertools.product((1, 2), repeat=len(pairs)):       # which side is out does not follow from the old face
        new = out.replaceShape([(pair[0], pair[way]) for pair, way in zip(pairs, ways)])
        if _right(new, shape) or fitted(new, shape):
            return new
    return None


def _point(p):
    return (round(p.x, 4), round(p.y, 4), round(p.z, 4))


def _flat(v, axis):
    return v - axis * v.dot(axis)


def _started_at(face, way):
    """The same round face with its line on the side way, or None."""
    s = face.Surface
    axis = s.Axis
    u0, u1, v0, v1 = face.ParameterRange
    old, way = _flat(s.value(0, (v0 + v1) / 2) - s.Center, axis), _flat(way, axis)
    turn = math.degrees(math.atan2(old.cross(way).dot(axis), old.dot(way)))
    new = s.copy()
    new.rotate(App.Placement(s.Center, App.Rotation(axis, turn)))     # about the axis through the placement's position
    beyond = 0.05 * (v1 - v0)

    def radius(v):
        return _flat(s.value(0, v) - s.Center, axis).Length
    if min(radius(v0 - beyond), radius(v1 + beyond)) < 0.2 * min(radius(v0), radius(v1)):
        beyond = 0.0            # a cone: not over its tip
    whole = new.toShape(0, 2 * math.pi, v0 - beyond, v1 + beyond)
    pieces = whole.generalFuse([e for e in face.Edges if not e.isSeam(face)])[0].Faces
    same = [p for p in pieces if abs(p.Area - face.Area) < 1e-6 * face.Area]
    if len(same) != 1:
        return None
    at = face.valueAt((u0 + u1) / 2, (v0 + v1) / 2)
    out = same[0]
    n = out.normalAt(*out.Surface.parameter(at))
    return out if n.dot(face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)) > 0 else out.reversed()


def _joined(new, old_ends, shape):
    """new without the points where the old lines ended: they would still divide the outlines there."""
    import Part
    if len(new.Edges) == len(shape.Edges):
        return new
    ends = {_point(v.Point) for v in old_ends}
    one = Part.ShapeUpgrade.UnifySameDomain(new, True, False, False)
    one.keepShapes([v for v in new.Vertexes if _point(v.Point) not in ends])
    one.build()
    out = one.shape()
    return out.Solids[0] if len(out.Solids) == 1 else new


def _again(new, edges):
    """The same edges on new, or None."""
    out, all_edges = [], new.Edges
    for e in edges:
        m, size = _middle(e), e.Length
        hit = [g for g in all_edges if abs(g.Length - size) < 1e-5 * max(1.0, size) and (_middle(g) - m).Length < 1e-5]
        if len(hit) != 1:
            return None
        out.append(hit[0])
    return out


def _middle(e):
    return e.valueAt((e.FirstParameter + e.LastParameter) / 2)


def turned(shape, edges):
    """(shape, edges) with the line of the round faces beside the edges on another side, one side after the other."""
    import Part
    tighten(shape)
    solids = shape.Solids
    if len(solids) > 1:             # several bodies: only the one with the edges is made again
        wanted = {e.hashCode() for e in edges}
        mine = [i for i, s in enumerate(solids) if wanted <= {e.hashCode() for e in s.Edges}]
        if len(mine) == 1:
            for new, found in turned(solids[mine[0]], edges):
                yield Part.makeCompound([new if i == mine[0] else s for i, s in enumerate(solids)]), found
        return
    faces = _round_faces(shape, edges)
    if not faces or len(shape.Shells) != 1:
        return
    toward = {}
    for f in faces:
        s = f.Surface
        mine = [e for e in edges if any(v.isSame(w) for v in e.Vertexes for w in f.Vertexes)]
        way = App.Vector()
        for e in mine:
            for k in (0.0, 0.5, 1.0):
                way = way + _flat(e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k) - s.Center, s.Axis)
        if way.Length < 1e-6:
            way = _flat(s.value(0, f.ParameterRange[2]) - s.Center, s.Axis)
        toward[f.hashCode()] = way
    for side in SIDES:
        try:
            swap = {f.hashCode(): _started_at(f, App.Rotation(f.Surface.Axis, side).multVec(toward[f.hashCode()])) for f in faces}
            if None in swap.values():
                continue
            skin = Part.makeCompound([swap.get(f.hashCode(), f) for f in shape.Faces])
            skin.sewShape()
            if len(skin.Shells) != 1 or len(skin.Faces) != len(shape.Faces):
                continue
            new = _joined(Part.Solid(skin.Shells[0]), [v for f in faces for e in f.Edges if e.isSeam(f) for v in e.Vertexes], shape)
            if new.Volume < 0:
                new.reverse()
            if abs(new.Volume - shape.Volume) > 1e-6 * abs(shape.Volume) or not new.isValid():
                continue
            found = _again(new, edges)
        except Exception as err:
            _fw_log("seamturn.py:turned", err)
            continue
        if found:
            yield new, found


def attempt(shape, edges, make, out=None):
    """make(shape, edges) once more where its result out came back broken (or None: refused). Returns a sound result or None."""
    try:
        if not enabled() or not _round_faces(shape, edges):
            return None
        if out is not None and mended(out, shape):
            return out
    except Exception as err:
        _fw_log("seamturn.py:mended", err)
    for new, found in turned(shape, edges):
        try:
            got = make(new, found)
            if _right(got, shape):
                return got
        except Exception:
            continue            # refused on this side too
    return None


# FreeCAD's own Fillet and Chamfer

def _picked(obj, shape):
    """The edges of shape that a Fillet or Chamfer rounds."""
    if getattr(obj, "UseAllEdges", False):
        return shape.Edges
    out = {}
    for sub in obj.Base[1]:
        s = shape.getElement(sub)
        for e in ([s] if s.ShapeType == "Edge" else s.Edges):
            out[e.hashCode()] = e
    return list(out.values())


def _ways(obj):
    """What the step does, as make(shape, edges): two of them for a chamfer with two sizes, whose sides may swap."""
    if obj.TypeId == FILLET:
        r = obj.Radius.Value
        return [lambda shape, edges: arcfillet.make(shape, r, edges)]
    a = obj.Size.Value
    if obj.ChamferType == "Equal distance":
        return [lambda shape, edges: arcfillet.chamfer(shape, a, edges)]
    if obj.ChamferType == "Two distances":
        b = obj.Size2.Value
        return [lambda shape, edges: arcfillet.chamfer(shape, a, b, edges), lambda shape, edges: arcfillet.chamfer(shape, b, a, edges)]
    return []


def _curve(edge):
    """The kind of edge's curve; None for one that FreeCAD has no name for (it raises then)."""
    try:
        return type(edge.Curve)
    except TypeError:
        return None


def _around(edge):
    """(kind of curve, middle, a box that surely holds the edge, or None): asked before the exact distance, which is slow."""
    box = edge.BoundBox
    if box.isValid():
        box.enlarge(0.01 + 0.5 * box.DiagonalLength)      # it comes from the display mesh, which cuts curves short
    else:
        box = None
    return _curve(edge), _middle(edge), box


def _pairs(new, old):
    """[(name in new, name in old)] of the vertices, edges and faces that are the same in both."""
    import Part
    at = {}
    for i, v in enumerate(old.Vertexes, 1):
        at.setdefault(_point(v.Point), "Vertex%d" % i)
    out = []
    for i, v in enumerate(new.Vertexes, 1):
        name = at.pop(_point(v.Point), None)
        if name:
            out.append(("Vertex%d" % i, name))
    old_edges, new_edges = old.Edges, new.Edges
    at = {}
    for i, e in enumerate(old_edges):
        at.setdefault((_point(_middle(e)), round(e.Length, 3)), i)
    edges = {}
    for i, e in enumerate(new_edges):
        j = at.pop((_point(_middle(e)), round(e.Length, 3)), None)
        if j is not None:
            edges[i] = j
    # an outline that the line divides elsewhere now: the old piece with the fewest new ones it can be goes first
    taken, left = set(edges.values()), [i for i in range(len(new_edges)) if i not in edges]
    maybe, about = [], {i: _around(new_edges[i]) for i in left}
    for j, e in enumerate(old_edges):
        if j not in taken and left:
            curve, middle, box = _around(e)
            on = Part.Vertex(middle)
            near = [i for i, (its, its_middle, its_box) in about.items() if its is curve and (
                    ((its_box is None or its_box.isInside(middle)) and new_edges[i].distToShape(on)[0] < 1e-5)
                    or ((box is None or box.isInside(its_middle)) and e.distToShape(Part.Vertex(its_middle))[0] < 1e-5))]
            if near:
                maybe.append((len(near), j, near))
    for _n, j, near in sorted(maybe):
        i = next((i for i in near if i not in edges), None)
        if i is not None:
            edges[i] = j
    out += [("Edge%d" % (i + 1), "Edge%d" % (j + 1)) for i, j in edges.items()]
    # a face is the one with the most of its edges
    number = {e.hashCode(): i for i, e in enumerate(new_edges)}
    of_edge = {}
    old_number = {e.hashCode(): j for j, e in enumerate(old_edges)}
    old_faces = old.Faces
    for k, f in enumerate(old_faces):
        for e in f.Edges:
            of_edge.setdefault(old_number[e.hashCode()], set()).add(k)
    votes = []
    for i, f in enumerate(new.Faces):
        count = {}
        for e in f.Edges:
            for k in of_edge.get(edges.get(number[e.hashCode()]), ()):
                if type(old_faces[k].Surface) is type(f.Surface):
                    count[k] = count.get(k, 0) + 1
        votes += [(-n, i, k) for k, n in count.items()]
    faces, used = {}, set()
    for _n, i, k in sorted(votes):
        if i not in faces and k not in used:
            faces[i] = k
            used.add(k)
    return out + [("Face%d" % (i + 1), "Face%d" % (k + 1)) for i, k in faces.items()]


def _prefix(hasher, numbers, name):
    """The number that FreeCAD writes for the name of an element of the step before, as "#3e:1". numbers: {text: number}.
    Without a table of numbers (hasher None: no step before was made from a sketch) FreeCAD writes the name itself."""
    if hasher is None:
        return name
    m = re.match("(#[0-9a-f]+:|[A-Za-z]+)([0-9a-f]+)(;.*)", name)
    text, index = (m.group(1) + m.group(3), m.group(2)) if m else (name, "")
    if m and name[0] != "#":
        index = "%x" % int(index)
    number = numbers[text] if text in numbers else hasher.getID(text).Value
    return "#%x" % number + (":" + index if index else "")


def _from_before(new, base, names, step):
    """{name: element of new} for edges and faces that names leaves out: the broken result had lost them, such as the
    round top edge of the boss, or the line divides the edge now. Their names come from base, the step before. An
    element without any name would be known by its number only, and a later pick on it could move to another one."""
    import Part
    have, out, last = set(names.values()), {}, {}
    for name, its in base.ElementMap.items():
        last.setdefault(its, name)
    on_base = about = None
    old_edges, old_faces = base.Edges, base.Faces
    numbers = {text: number for number, text in base.Hasher.Table.items()} if base.Hasher else {}
    for kind, items in (("Edge", new.Edges), ("Face", new.Faces)):
        for i, item in enumerate(items, 1):
            element = "%s%d" % (kind, i)
            if element in have:
                continue
            if kind == "Edge":
                if any(item.isSeam(f) for f in new.ancestorsOfType(item, Part.Face)):
                    continue        # the line itself
                about = about or [_around(e) for e in old_edges]
                curve, middle = _curve(item), _middle(item)
                at = Part.Vertex(middle)
                near = [j for j, (its, _m, box) in enumerate(about, 1) if its is curve and (box is None or box.isInside(middle))
                        and old_edges[j - 1].distToShape(at)[0] < 1e-5]
                its = "Edge%d" % near[0] if len(near) == 1 else None
                whole = its and abs(old_edges[near[0] - 1].Length - item.Length) < 1e-5 * item.Length
            else:
                at, size = item.CenterOfMass, item.Area
                near = [j for j, f in enumerate(old_faces, 1) if type(f.Surface) is type(item.Surface) and abs(f.Area - size) < 1e-5 * size
                        and (f.CenterOfMass - at).Length < 1e-4]
                whole = len(near) == 1
                if whole:
                    its = "Face%d" % near[0]
                else:
                    on_base = on_base or dict(_pairs(new, base))
                    its = on_base.get(element) or _lies_in(item, old_faces)
            if its not in last:
                continue
            start, k = _prefix(base.Hasher, numbers, last[its]), 0
            name = "%s;:H%x,%s" % (start, base.Tag, kind[0]) if whole else ""
            while not name or name in names or name in out:
                k += 1
                end = ";:M%s;%s" % (k if k > 1 else "", step)
                name = "%s%s;:H%x:%x,%s" % (start, end, base.Tag, len(end), kind[0])
            out[name] = element
    return out


def _lies_in(face, faces):
    """The name of the one of faces that face is a piece of, or None: a round wall whose outlines are all cut elsewhere now."""
    import Part
    a, b, c, d = face.ParameterRange
    steps = (.5, .25, .75, .1, .9)
    at = next(((u, v) for u in (a + (b - a) * s for s in steps) for v in (c + (d - c) * s for s in steps) if face.isPartOfDomain(u, v)), None)
    if at is None:
        return None
    on = Part.Vertex(face.valueAt(*at))
    near = [j for j, f in enumerate(faces, 1) if type(f.Surface) is type(face.Surface) and f.distToShape(on)[0] < 1e-6]
    return "Face%d" % near[0] if len(near) == 1 else None


def _between(new, base, names, step):
    """{name: edge of new} for the edges that neither shape before had, such as the mouth of a hollow that is open now: the
    names of the two faces that meet there."""
    import Part
    of, out = {its: name for name, its in names.items()}, {}
    faces = {f.hashCode(): of.get("Face%d" % k) for k, f in enumerate(new.Faces, 1)}
    for i, edge in enumerate(new.Edges, 1):
        if "Edge%d" % i in of:
            continue
        two = sorted(faces[f.hashCode()] or "" for f in new.ancestorsOfType(edge, Part.Face))
        if len(two) != 2 or not two[0] or two[0] == two[1]:
            continue
        name, k = "", 0
        while not name or name in out:
            k += 1
            end = ";:U%s(%s);%s" % (k if k > 1 else "", two[1], step)
            name = "%s%s;:H%x:%x,E" % (two[0], end, base.Tag, len(end))
        out[name] = "Edge%d" % i
    return out


def _named(new, old, pairs, base, step):
    """new with the element names of old. The dictionary makes the map, setElementName adds the string ids: without them
    the names would be gone in the saved file."""
    mine = {its: name for name, its in pairs}
    names = {name: mine[its] for name, its in old.ElementMap.items() if its in mine}
    if names and base.ElementMapSize:
        names.update(_from_before(new, base, names, step))
        names.update(_between(new, base, names, step))
    new.Tag, new.Hasher = old.Tag, old.Hasher
    if names:
        new.ElementMap = names
        done = set()
        for name, element in names.items():
            if new.ElementMapSize:      # asking for the size readies the map: without it setElementName finds none
                ids = [old.Hasher.getID(int(i, 16)) for i in re.findall("#([0-9a-f]+)", name)]
                new.setElementName(element=element, name=name, sid=ids, overwrite=element not in done)
                done.add(element)       # an element can have two names
    return new


LINKS = "App::PropertyLinkSub", "App::PropertyLinkSubList"
OWN = re.compile(r"(?:#([0-9a-f]+)(:[0-9a-f]*)?)?(.*);:H([0-9a-f]+)(?::[0-9]+)?,[EFV]")


def _put(obj, shape):
    """obj.Shape = shape, with the names that FreeCAD's own result has. FreeCAD writes one more ending behind every name of a shape that
    Python puts into a step, so later steps lost their edges whenever a cure came or went. A name taken over from the step before
    goes in without this step's ending, which FreeCAD then adds itself; a new edge's or face's name is written again afterwards. The
    long names stay as second ones, for the links of files saved with them. A part without a table of names (an imported one) gets
    its plain names back too, but there the steps after the next one still ask for their edges."""
    import Part
    base, taken, new = obj.BaseFeature, [], []
    try:
        for name, element in shape.ElementMap.items() if base and shape.ElementMapSize else ():
            own = OWN.fullmatch(name)
            if own and int(own[4], 16) == base.ID and bool(own[1]) == bool(shape.Hasher):
                (new if own[3] else taken).append((name, element, own))
        if taken:
            shape = Part.Shape(shape)
            _name(shape, taken, 0)
            shape.Tag = base.ID
    except Exception as err:
        _fw_log("seamturn.py:put", err)
    obj.Shape = shape
    try:
        if taken or new:
            out = Part.Shape(obj.Shape)         # it has its names in common with the step's own shape
            _name(out, new, base.ID)
            for user in set(obj.InList) if new else ():         # the links to this step take the names in front
                for prop in user.PropertiesList:
                    if user.getTypeIdOfProperty(prop) in LINKS and _links_to(getattr(user, prop), obj):
                        if prop == "ExternalGeometry":          # read-only, and a sketch keeps the name beside it too
                            _external_again(user, obj)
                        else:
                            setattr(user, prop, getattr(user, prop))
            for name, element, _own in taken + new:
                if out.ElementMapSize:
                    out.setElementName(element=element, name=name + ";:H," + element[0])
    except Exception as err:
        _fw_log("seamturn.py:put", err)


def _external_again(sketch, obj):
    """The sketch's external geometry on obj takes the names in front, so it stays with its edges when the cure goes."""
    from . import persistrefs
    picks = [(step, name) for step, names in sketch.ExternalGeometry for name in names]
    for i, (step, name) in enumerate(picks):
        if step is obj and name:
            persistrefs._ext_rewrite(sketch, i, name)


def _links_to(value, obj):
    """A link (step, names) or a list of them has names on obj, and none of them is lost."""
    rows = [(step, [names] if isinstance(names, str) else names) for step, names in (value if isinstance(value, list) else [value] if value else [])]
    return any(step is obj and any(names) for step, names in rows) and not any("?" in name for _step, names in rows for name in names)


def _name(shape, rows, tag):
    """Give the elements of rows their names, one by one. Asking for ElementMapSize each time readies the map."""
    done = set()
    for name, element, own in rows:
        if shape.ElementMapSize:
            first = {"overwrite": element not in done}
            if own[1]:
                shape.setElementName(element=element, name="#" + own[1] + (own[2] or ""), postfix=own[3], tag=tag,
                                     sid=[shape.Hasher.getID(int(own[1], 16))], **first)
            else:
                shape.setElementName(element=element, name=name, **first)
            done.add(element)


def _shown_again(obj):
    """Draw obj from its cured faces."""
    view = getattr(obj, "ViewObject", None)
    if view is not None and view.Visibility:
        view.update()


def _passes(out, base):
    """The quick look at every result. Good faces are not enough: two rounds that no longer fit on a plate leave two solids
    of the wrong size with only good faces. A large part gets the shorter check (0.2 s on 400 faces, the whole one 0.4 s)."""
    from . import filletrescue
    if loose(out, base):
        return False
    if len(out.Faces) <= 200:
        return filletrescue.whole(out)
    return len(out.Solids) == len(base.Solids) and all(s.isClosed() for s in out.Shells) and filletrescue.sound(out, base)


def _size(obj, pick=max):
    """The radius of a fillet, the larger distance of a chamfer (pick=min: the smaller one)."""
    if obj.TypeId == FILLET:
        return obj.Radius.Value
    a = obj.Size.Value
    return pick(a, {"Two distances": obj.Size2.Value, "Distance and Angle": a * math.tan(math.radians(obj.Angle.Value))}.get(obj.ChamferType, a))


def _widest(obj, edges):
    """More than the edges' rounds or chamfers can add or take away: four times size x size along them."""
    size = _size(obj)
    return 4 * size * size * sum(e.Length for e in edges)


RUNS_ON = "The chamfer goes on along edges that are tangent to the picked one, and it does not fit there."
LEFT_OUT = RUNS_ON + " It is left out. Edit it and try a smaller size, or turn Tangent propagation off."


def _shrinks(shape, edge, size):
    """Does edge turn so tightly that a line size away from it, on a face beside it, has no radius left? That is the outline of a
    face at a rounded corner. Round the mouth of a pocket the radius grows on the face, and any size fits."""
    import Part
    a, b = edge.ParameterRange
    for k in range(1, 8):
        u = a + (b - a) * k / 8.0
        if edge.curvatureAt(u) * size <= 1 + 1e-6:
            continue
        p, way, centre = edge.valueAt(u), edge.tangentAt(u), edge.normalAt(u)
        for f in shape.ancestorsOfType(edge, Part.Face):
            side = f.normalAt(*f.Surface.parameter(p)).cross(way)
            side.normalize()
            step = side * (0.01 / edge.curvatureAt(u))
            bare = f.copy()         # without its picture, whose box is short on an arc and spoils such small distances
            if bare.distToShape(Part.Vertex(p - step))[0] < bare.distToShape(Part.Vertex(p + step))[0]:
                side = side * -1
            if side.dot(centre) * edge.curvatureAt(u) * size > 1 + 1e-6:
                return True
    return False


def _tight_corner(shape, edges, size):
    """Does the tangent chain that FreeCAD follows from edges take in another edge, one round a corner too tight for size?"""
    try:
        return _met_tight(shape, edges, size)
    except Exception as err:        # such as a curve FreeCAD has no name for: the result keeps the mark it had
        _fw_log("seamturn.py:tight", err)
        return False


def _met_tight(shape, edges, size):
    from . import conicfillet
    met, todo = list(edges), list(edges)
    while todo:
        e = todo.pop()
        beside = conicfillet._tangent_neighbours(shape, [e])
        for v in e.Vertexes:
            way = conicfillet._direction_at(e, v) * -1
            for g in beside(v):
                if any(g.isSame(m) for m in met) or conicfillet._direction_at(g, v).getAngle(way) > 0.1 or not conicfillet._sharp(shape, g):
                    continue
                if _shrinks(shape, g, size):
                    return True
                met.append(g)
                todo.append(g)
    return False


def _runs_on(obj, out, base, edges):
    """FreeCAD carried the chamfer on round a corner that is too tight for it, and the result is no solid that a small repair
    makes right."""
    if obj.TypeId != CHAMFER or not _tight_corner(base, edges, _size(obj)):
        return False
    try:
        tried = out.copy()
        tried.fix(1e-7, 1e-7, 1e-4)
        return not (tried.isValid() and len(tried.Solids) == len(base.Solids) and abs(tried.Volume - out.Volume) < 1e-6 * base.Volume)
    except Exception:
        return True


def _went_straight(key):
    """Was the chamfer left out before this rebuild, or did it go round no corner at all? It has not gone round one by the
    user's choice then: an edit of an earlier step made it do so."""
    old = _before.get(key)
    if old is None or old.isNull() or not _refuses_tight():
        return False
    found = _faults.get(key)
    if found and found[1] == LEFT_OUT and found[0] == old.hashCode():       # not a mark from before an Undo or Cancel
        return True
    names = [old.getElementMappedName("Face%d" % i) or "" for i in range(1, len(old.Faces) + 1)]
    made = [f for f, name in zip(old.Faces, names) if ":G;CHF" in name.rsplit(";:H", 1)[0][-12:]]
    if not made:
        return any(";CHF;" in name for name in names)      # left out, and that shape came back with Undo
    return all(type(f.Surface).__name__ == "Plane" for f in made)


def _left_out(obj, out, base, place):
    """obj gets the shape of the step before it. A face that the chamfer would have cut keeps the name it had with it."""
    import Part
    left = Part.Shape(base)
    left = _named(left, out, _pairs(left, out), base, "CHF")
    left.Placement = place
    _put(obj, left)
    obj.purgeTouched()


def _healed(base):
    """FreeCAD cuts the tolerances of a broken chamfer or fillet down to 1e-7, also on the edges it shares with the step before
    it. A right step reads as broken then, and so does everything after it. True when base is right (again)."""
    from . import filletrescue
    if any(base.isPartner(b) for b in _hopeless):
        return False
    if filletrescue.whole(base):
        return True
    import Part
    from Part import ShapeFix
    tool = ShapeFix.Edge()
    held = [(s, s.getTolerance(0, kind), kind) for kind, subs in ((Part.Vertex, base.Vertexes), (Part.Edge, base.Edges)) for s in subs]
    for e in base.Edges:
        tool.fixSameParameter(e)
        tool.fixVertexTolerance(e)
    if max(e.Tolerance for e in base.Edges) < 1e-2 and filletrescue.whole(base):
        return True
    filletrescue.put_back(held)     # really broken: a wide tolerance would only hide it
    _hopeless.append(base)
    del _hopeless[:-8]
    return False


def _is_left_out(obj, out, base):
    """A saved file has only the shape: a chamfer that takes nothing away."""
    return obj.TypeId == CHAMFER and len(out.Faces) == len(base.Faces) and abs(out.Volume - base.Volume) < 1e-9 * base.Volume


def _set_fault(obj, out, base, edges, left=False, filled=False):
    """Keep what is wrong with obj's result for fault(), and say it once in the Report view."""
    key, what = (obj.Document.Name, obj.Name), "fillet" if obj.TypeId == FILLET else "chamfer"
    error = left or filled or len(out.Solids) != len(base.Solids) or abs(out.Volume - base.Volume) > _widest(obj, edges)
    words = LEFT_OUT if left else ("The %s does not fit at this size, and its solid is wrong. Edit it and try a smaller size." if error else
             "The %s's solid does not pass FreeCAD's check, so later features can fail. A slightly different size can help.") % what
    new = key not in _faults or _faults[key][1] != words
    _faults[key] = (obj.Shape.hashCode(), words, error)
    if new:
        App.Console.PrintWarning("%s: %s\n" % (obj.Label, words))
        if error and App.GuiUp:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda name=obj.Document.Name: _show_errors(name))


def _show_errors(name):
    """What's Wrong opens by itself, as it does for a feature that failed."""
    from . import whatswrong
    try:
        whatswrong.after_recompute(App.getDocument(name))
    except Exception as err:
        _fw_log("seamturn.py:show", err)        # closed meanwhile


def fault(obj):
    """(text, True for an error) while obj shows a result that repair() could not cure, else None."""
    found = _faults.get((obj.Document.Name, obj.Name)) if _faults and obj is not None else None
    if found is None or found[0] != obj.Shape.hashCode() or getattr(obj, "Suppressed", False):
        return None
    return found[1:]


def same_again(obj, was):
    """obj's shape was read back from what it was: its mark, if it has one, goes on."""
    key = obj.Document.Name, obj.Name
    found = _faults.get(key)
    if found is not None and found[0] == was.hashCode():
        _faults[key] = (obj.Shape.hashCode(),) + found[1:]


def tight(obj):
    """A sound chamfer that goes on round a corner too tight for its size. SOLIDWORKS makes none; older parts keep theirs."""
    if not enabled() or not _refuses_tight() or obj.TypeId != CHAMFER or obj.Shape.isNull() or not obj.Base or left_out(obj):
        return False
    if any("?" in sub for sub in obj.Base[1]):
        return False            # an edge that is gone: the page is to open, so that another one can be picked
    base = obj.Base[0].Shape
    return _tight_corner(base, _picked(obj, base), _size(obj, min))


def refuse(obj):
    """Leave out a chamfer that is tight() on its page."""
    import Part
    if _asked_for(obj) or not tight(obj):
        return
    place, out, base = obj.Placement, Part.Shape(obj.Shape), Part.Shape(obj.Base[0].Shape)
    out.Placement = base.Placement = App.Placement()
    _busy.add((obj.Document.Name, obj.Name))
    try:
        _left_out(obj, out, base, place)
    finally:
        _busy.discard((obj.Document.Name, obj.Name))
    _set_fault(obj, out, base, _picked(obj, base), True)


def left_out(obj):
    """What the page of a chamfer that was left out says, or None."""
    found = fault(obj)
    return RUNS_ON + " Try a smaller size, or turn Tangent propagation off." if found and found[0] == LEFT_OUT else None


GOES_ON = "The chamfer goes on round a corner that is too tight for its size. It is left as it is. To end it before the corner, edit it " \
          "and turn Tangent propagation off, or try a smaller size."
STOPS = "The fillet is wider than the face beside it and stops at a corner that is too tight for it. It is left as it is. Edit it " \
        "and try a smaller radius, or turn Tangent propagation off."


def _wide_and_tight(obj):
    """A fillet of ours, made before the page refused it, that stops where its edge goes on round a corner too tight for it."""
    if (getattr(obj, "Overflow", "") != "Default" or "ItemRadii" not in obj.PropertiesList or getattr(obj, "StopAtTangent", False)
            or not obj.isValid() or obj.BaseFeature is None):
        return False
    from . import filletrescue, multiradius
    base, source, subs = obj.BaseFeature.Shape, obj.Base[0] if obj.Base else obj.BaseFeature, multiradius.feature_subs(obj)
    if not subs or any("?" in sub for sub in subs):
        return False
    return filletrescue.runs_into_corner(base, [(base.Edges[i - 1], r) for i, r in multiradius.edge_radii(
        base, source.Shape, subs, list(obj.ItemRadii), obj.Radius.Value)])


def _note(obj):
    """An older chamfer or wide fillet that the page would refuse now keeps its shape, and gets the yellow mark that says why."""
    try:
        words = None if getattr(obj, "Suppressed", False) or obj.Shape.isNull() else GOES_ON if tight(obj) else STOPS if _wide_and_tight(obj) else None
    except Exception as err:
        _fw_log("seamturn.py:note", err)
        return
    if words:
        _faults[(obj.Document.Name, obj.Name)] = (obj.Shape.hashCode(), words, False)


def _a_hair_less(obj, base, edges):
    """The fillet with a radius some hundred-thousandths of a millimetre smaller, where two of them agree: with many rounds
    that touch each other OpenCascade can fail at one size and be right a hair beside it. Where it fails there too, the order
    of the edges often decides, and which order is right differs from one rebuild to the next."""
    import random
    if obj.TypeId != FILLET:
        return None
    r, found = obj.Radius.Value, []
    for i in range(14):
        if i == 8 and not found:
            break
        order = edges if i < 2 else random.Random(i).sample(edges, len(edges))
        try:
            got = arcfillet.make(base, r - (1e-4 if i == 1 else 1e-5), order)
            if not _right(got, base) and not fitted(got, base):
                continue
        except Exception:
            continue            # refused this way
        for other in found:
            if abs(got.Volume - other.Volume) < 1e-3 * abs(got.Volume - base.Volume):
                return other
        found.append(got)
    return None


def _over_hollow(base, edges, make):
    from . import filletrescue
    try:
        return filletrescue.over_hollow(base, edges, make)
    except Exception:
        return None             # refused without the hollow too


def _own(way, *args):
    try:
        return way(*args)
    except Exception as err:
        _fw_log("seamturn.py:own", err)     # refused on its own body too
        return None


def repair(obj):
    """Right after obj was rebuilt: cure its result where it is broken. True when it was changed."""
    import Part
    from . import filletrescue
    key = (obj.Document.Name, obj.Name)
    out, base = obj.Shape, obj.Base[0].Shape
    filled = not out.isNull() and filletrescue.fills_hollow(base, out)      # a closed hollow of the part, gone without a word
    sound = not filled and (out.isNull() or _passes(out, base))
    straight = obj.TypeId == CHAMFER and not out.isNull() and _went_straight(key) and not _asked_for(obj)
    if sound and not straight:
        _faults.pop(key, None)
        new = _own(ownround.better, obj, out)
        if new is not None:
            out, base = Part.Shape(out), Part.Shape(base)
            _put(obj, _named(new, out, _pairs(new, out), base, "FLT" if obj.TypeId == FILLET else "CHF"))
            obj.purgeTouched()
        _note(obj)
        return new is not None
    place = obj.Placement
    out, base = Part.Shape(out), Part.Shape(base)       # the same faces, in the step's own coordinates
    out.Placement = base.Placement = App.Placement()
    if not sound:
        if not _healed(base):
            _faults.pop(key, None)
            return False        # broken before this step
        sound = not filled and _passes(out, base)      # only the tolerances it shares with the step before were wrong
    if sound:
        edges = _picked(obj, base)
        if not straight or not _tight_corner(base, edges, _size(obj, min)):
            _faults.pop(key, None)
            return False
        _left_out(obj, out, base, place)
        _set_fault(obj, out, base, edges, True)
        return True
    if not filled and (mended(out, base) or fitted(out, base)):
        _faults.pop(key, None)
        _shown_again(obj)
        return True
    edges, new, pairs = _picked(obj, base), None, []
    flown = max([e.Tolerance for e in out.Edges] or [0.0]) > _far(base)
    many = not loose(out, base) and len(base.Faces) > MANY
    if (flown or many) and not filled:
        new = (_own(_repatched, out, base) if flown else None) or _own(_a_hair_less, obj, base, edges)
        pairs = _pairs(new, out) if new is not None else []
    for make in _ways(obj) if new is None else ():
        got = _over_hollow(base, edges, make) if filled else attempt(base, edges, make)
        if got is not None:
            found = _pairs(got, out)
            if len(found) > len(pairs):
                new, pairs = got, found
    if new is None and not filled and not flown and not many and not loose(out, base):
        new = _own(_a_hair_less, obj, base, edges)
        pairs = _pairs(new, out) if new is not None else []
    left = new is None and not filled and _runs_on(obj, out, base, edges)
    if new is None and not filled and not left:
        new = _own(ownround.remade, obj)
        if new is None and not filletrescue.whole(out):     # one that is only loose at an edge is no better in another order
            new = _own(_other_order, obj, base, 2.0)
        new = new or _own(inparts.made, obj)
        pairs = _pairs(new, out) if new is not None else []
    if new is None:
        if left:
            _left_out(obj, out, base, place)
        _set_fault(obj, out, base, edges, left, filled)
        return left
    _faults.pop(key, None)
    new = _named(new, out, pairs, base, "FLT" if obj.TypeId == FILLET else "CHF")
    new.Placement = place
    _put(obj, new)
    obj.purgeTouched()
    return True


_no_order = {}          # (document, feature) -> what it was, when no order of its edges was right
_an_order = {}          # (document, feature) -> the order that was right at the last rebuild


def _other_order(obj, base, most=4.0):
    """The fillet of many edges with these in another order, or None: which order OpenCascade can do is chance. Always the same
    orders. A right corner patch fits its neighbours to a tenth of a micrometre; one that bulges beside them does not."""
    import random
    import time
    edges, key = _picked(obj, base), (obj.Document.Name, obj.Name)
    if obj.TypeId != FILLET or len(edges) < SEVERAL:
        return None
    what = obj.Radius.Value, tuple(obj.Base[1]), round(base.Volume, 6), round(base.Area, 6)
    if _no_order.get(key) == what:
        return None
    found, start = [], time.monotonic()
    first = _an_order.get(key, 0)
    for i in [first] + [i for i in range(20) if i != first]:
        if time.monotonic() - start > most:
            break
        try:
            got = arcfillet.make(base, obj.Radius.Value, random.Random(i).sample(edges, len(edges)))
        except Exception:
            continue            # refused in this order
        if _right(got, base) and got.Volume != base.Volume:
            wide = max(e.Tolerance for e in got.Edges)
            if wide < 1e-3:
                _an_order[key] = i
                return got
            found.append((wide, i, got))
    if not found:
        _no_order[key] = what
    return min(found)[2] if found else None


def made_again(obj):
    """Right after a rebuild in which FreeCAD refused obj, a Fillet or Chamfer that was there before an earlier step was changed: make
    it on the boss or cut of its edges alone, or with its edges in another order. True when it is built."""
    import Part
    if getattr(obj, "TypeId", "") not in (FILLET, CHAMFER) or not enabled() or not obj.Base or getattr(obj, "Suppressed", True):
        return False
    base, key = obj.Base[0].Shape, (obj.Document.Name, obj.Name)
    if base.isNull() or key in _busy:
        return False
    new = _own(ownround.remade, obj) or _own(_other_order, obj, base) or _own(inparts.made, obj)
    if new is None or not _passes(new, base):
        return False
    old, base = Part.Shape(obj.Shape), Part.Shape(base)
    new = _named(new, old, [] if old.isNull() else _pairs(new, old), base, "FLT" if obj.TypeId == FILLET else "CHF")
    _busy.add(key)
    try:
        obj.Suppressed = True       # FreeCAD takes the error away only when it could build the step
        try:
            built = obj.recompute()
        finally:
            obj.Suppressed = False
        if not built or "Invalid" in obj.State:
            return False
        _put(obj, new)
        obj.purgeTouched()
    finally:
        _busy.discard(key)
    _faults.pop(key, None)
    _note(obj)
    return True


class _Watch:
    def slotBeforeChangeObject(self, obj, prop):
        if prop == "Shape" and getattr(obj, "TypeId", "") == CHAMFER:
            key = (obj.Document.Name, obj.Name)
            if key not in _busy:
                _before[key] = obj.Shape

    def slotRecomputedObject(self, obj):
        if getattr(obj, "TypeId", "") not in (FILLET, CHAMFER):
            if enabled() and "Overflow" in getattr(obj, "PropertiesList", ()):
                _faults.pop((obj.Document.Name, obj.Name), None)
                _note(obj)
            return
        key = (obj.Document.Name, obj.Name)
        if key in _busy:
            return
        _busy.add(key)
        try:
            if enabled() and obj.isValid() and not getattr(obj, "Suppressed", False) and obj.Base:
                repair(obj)
        except Exception as err:
            _fw_log("seamturn.py:recomputed", err)
        finally:
            _busy.discard(key)
            _before.pop(key, None)

    def slotDeletedDocument(self, doc):
        del _hopeless[:]
        for kept in (_faults, _before, _no_order, _an_order):
            for key in [k for k in kept if k[0] == doc.Name]:
                del kept[key]


def _patch():
    """The marks in the tree, the tooltip and the rows of What's Wrong know fault()."""
    from . import fmtree, rebuilderrors, whatswrong

    def rows(doc, error):
        for o in doc.Objects if _faults else ():
            found = fault(o)
            if found and found[1] == error and not whatswrong._rolled_back(o):
                yield o, found[0]

    def after(module, name, more):
        old = getattr(module, name)

        def new(arg):
            return more(arg, old(arg))
        for mark in vars(old):          # what other modules noted on it
            setattr(new, mark, getattr(old, mark))
        setattr(module, name, new)

    def added(error):
        def more(doc, found):
            have, order = {o.Name for o, _t in found}, {o.Name: i for i, o in enumerate(doc.Objects)}
            extra = [row for row in rows(doc, error) if row[0].Name not in have]
            return sorted(found + extra, key=lambda row: order.get(row[0].Name, 0)) if extra else found
        return more
    after(whatswrong, "errors", added(True))
    after(whatswrong, "warnings", added(False))
    after(fmtree, "_failed", lambda obj, was: was or bool(fault(obj) and fault(obj)[1]))
    after(fmtree, "_any_failed_now", lambda doc, was: was or any(rows(doc, True)))
    after(fmtree, "_warned", lambda obj, was: was or bool(fault(obj) and not fault(obj)[1]))
    after(rebuilderrors, "tooltip", lambda obj, was: was or (
        ("Rebuild error: " if fault(obj)[1] else "Warning: ") + fault(obj)[0] if fault(obj) else was))


def _opened(doc):
    """A file saved with a broken result: it gets its mark back. To be quick only the number of solids is asked, and each new
    face by itself, for half a second at most; the rest at the next rebuild."""
    import time
    from . import filletrescue
    start = time.monotonic()

    def broken(out, base):
        return any(not f.copy(True, False).isValid() for f in filletrescue.changed_faces(out, base) if time.monotonic() - start < 0.5)
    for obj in doc.Objects if enabled() else ():
        try:
            if "Overflow" in obj.PropertiesList:
                _note(obj)
            if obj.TypeId not in (FILLET, CHAMFER) or not obj.Base or getattr(obj, "Suppressed", False) or obj.Shape.isNull():
                continue
            out, base = obj.Shape, obj.Base[0].Shape
            if _is_left_out(obj, out, base):
                _set_fault(obj, out, base, [], True)
            elif len(out.Solids) != len(base.Solids):
                if not out.isValid():
                    _set_fault(obj, out, base, [])
            else:
                edges = _picked(obj, base)
                if (_round_faces(base, edges) and (loose(out, base) or not filletrescue.sound(out, base))
                        or broken(out, base) and not filletrescue.sound(out, base)) and filletrescue.whole(base):
                    _set_fault(obj, out, base, edges)
                else:
                    _note(obj)
        except Exception as err:
            _fw_log("seamturn.py:opened", err)


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Watch()
        App.addDocumentObserver(WATCH[0])
        if App.GuiUp:
            from . import restorehook
            _patch()
            restorehook.on_restored(_opened)


def remove():
    if WATCH[0] is not None:
        App.removeDocumentObserver(WATCH[0])
        WATCH[0] = None
        if App.GuiUp:
            from . import restorehook
            restorehook.remove(_opened)
        _faults.clear()
