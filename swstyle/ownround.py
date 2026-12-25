# SPDX-License-Identifier: LGPL-2.1-or-later
"""A fillet or chamfer on edges of a boss or cut before it, made on that boss's or cut's own body.

Where another step cuts into such an edge or comes near it (a pocket over the rounded rim of another one), OpenCascade refuses the
round, leaves a broken solid, or a valid one that is a little off, without a word. On the boss or cut alone the same edge is whole and
simple. So it is rounded there, and the boss is joined to the part (the cut taken out of it) once more: the same shape by
another way. seamturn uses it for a result that is broken, and to look at one that seems right where another step is that near.
"""
import math

import FreeCAD as App

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


OFF = 0.01          # share of what the round adds or takes away: a right result is far closer
RIM = 0.1           # the same for a rim or a boss's foot: beside a hole near it FreeCAD bends the round to the hole's edge, which is sound
BACK = 12           # so many steps back the boss or cut that the edges belong to is looked for
FILLET, CHAMFER = "PartDesign::Fillet", "PartDesign::Chamfer"


def remade(obj, out=None):
    """The shape of FreeCAD's fillet or chamfer obj by way of the boss or cut below it, or None. out: see _remade."""
    step, picks = obj.Base[0], obj.Base[1]
    if getattr(obj, "UseAllEdges", False) or not all(name.startswith("Edge") for name in picks) or not obj.Placement.isIdentity():
        return None
    base = step.Shape
    return _remade(obj, step, base, [base.getElement(name) for name in picks], out)


def _remade(obj, step, base, picks, out=None):
    """The part up to step, with these edges of it rounded as obj tells, or None: the edges, with those they run on into, are not all
    of one boss or cut, step or one before it, or some of the same edge are not among them, or a later step adds to the round. out: what
    another way made of it; None then too where that is right, and where no other step has an edge as near to them as the round reaches."""
    import Part
    if not picks:
        return None
    middle = Part.Vertex(picks[0].valueAt((picks[0].FirstParameter + picks[0].LastParameter) / 2))
    later = []              # [a step after it, the part before that one, what _made says or None: not asked yet], the last step first
    for _k in range(BACK):
        before = getattr(step, "BaseFeature", None)
        if before is None:
            return None
        if not getattr(step, "Suppressed", False):
            made = _body(step)
            if made:
                here = made[0][0].BoundBox.isInside(middle.Point) and made[0][0].distToShape(middle)[0] < 1e-6
            elif out is not None or not step.isValid():
                return None
            else:           # what it did takes up to a second to find out, so only for the step that the edge comes from
                if not _has(step.Shape, middle):
                    return None
                here = not step.isDerivedFrom("PartDesign::DressUp") and not _has(before.Shape, middle)
                made = _made(step, before.Shape) if here else None
            if here and len(made) == 1:
                tool, cut = made[0]
                try:
                    new = _remade_on(obj, step, cut, before.Shape, tool, later, base, picks, out)
                except Exception:
                    if out is not None or not any(_dresses(one[0]) for one in later):
                        raise
                    new = None
                if new is not None:
                    return new if out is None or _is_off(new, out, base, picks[0], cut) else None
            if out is None and made and any(_dresses(one[0]) for one in later) and \
                    any(_on(edge, line) for edge in _run(base, picks) for line in made[0][0].Edges):
                dressed = _dressed(before.Shape, *made[0], later)
                new = dressed and _remade_on(obj, step, made[0][1], before.Shape, *dressed, base, picks, None)
                if new:
                    return new
            later.append([step, before.Shape, made])
        step = before
    return None


def _body(step):
    """[(the body of a boss or a cut, whether it takes away)], or [] for a step that has none (a pattern, a fillet)."""
    from . import patterns
    tool = patterns._tool_shape(step) if hasattr(step, "AddSubShape") else None
    return [(tool, patterns._subtractive(step))] if tool is not None and tool.Solids else []


def _has(shape, point):
    """The point is on an edge of the shape."""
    import Part
    return Part.makeCompound(shape.Edges).distToShape(point)[0] < 1e-6


def _made(step, before):
    """[(what the step took away from the part before it, True), (what it added, False)], from the part before and after it."""
    after = step.Shape
    return [(tool, cut) for tool, cut in ((before.cut(after), True), (after.cut(before), False)) if tool.Solids]


def _dresses(step):
    """A fillet, chamfer or draft, one of FreeWorks' own too."""
    return not _body(step) and not step.isDerivedFrom("PartDesign::Transformed")


def _dressed(whole, tool, cut, later):
    """(the body of a boss or a cut with what later fillets, chamfers and drafts did to it, the later steps without that), or None.
    whole: the part before it."""
    import Part
    steps, first = later[::-1], 0
    for k, (step, _before, _made_) in enumerate(steps):
        if _dresses(step):
            first = k + 1
        elif not _body(step) or _body(step)[0][0].distToShape(tool)[0] < 1e-6:
            break
    body, rest = tool, []

    def take(before, then):
        """What is new round the tool goes to its body; the other changes, or None."""
        found = _between(before, then, tool)
        if found is None:
            return None
        ours, other = [[s for s in some if s.distToShape(tool)[0] < 1e-6] for some in found], []
        for some, own, flag in zip(found, ours, (True, False)):
            some = [s for s in some if not any(s is o for o in own)]
            if some:
                other.append((Part.makeCompound(some), flag))
        return ours if cut else ours[::-1], other

    if first:       # all of them at once up to the first step that runs into the tool: from the part without it that is quick
        new = take(whole, steps[first - 1][0].Shape)
        if new is None or len(new[0][0]) != 1:
            return None
        body, rest = Part.makeCompound(new[0][0]), [[steps[first - 1][0], whole, new[1]]]
    for one in steps[first:]:
        if _dresses(one[0]):
            new = take(one[1], one[0].Shape)
            if new is None:
                return None
            (more, less), other = new
            body = body.fuse(more) if more else body
            body = body.cut(less) if less else body
            one = [one[0], one[1], other]
        rest.append(one)
    body = body.removeSplitter()
    return (body, rest[::-1]) if body.isValid() and len(body.Solids) == 1 else None


def _between(before, then, tool):
    """(the solids taken away from a part, the ones added) up to then, or None. FreeCAD needs 4 s and more to compare two whole parts with
    many rounds, and can be wrong there: near the tool first, and further out only where that is not all."""
    import Part
    last = None
    for wide in (.2, 1., None):
        one, two = before, then
        if wide:
            box = App.BoundBox(tool.BoundBox)
            box.enlarge(wide * box.DiagonalLength)
            near = Part.makeBox(box.XLength, box.YLength, box.ZLength, App.Vector(box.XMin, box.YMin, box.ZMin))
            one, two = before.common(near), then.common(near)
        away, more = one.cut(two), two.cut(one)
        missing = before.Volume - away.Volume + more.Volume - then.Volume
        if abs(missing) <= 1e-7 * before.Volume:
            return (away.Solids, more.Solids) if away.Volume < 0.9 * one.Volume else None
        if last is not None and abs(missing - last) < 1e-3 * abs(missing):
            break           # it is not further out
        last = missing
    return None


def _changes(later):
    """[(what a later step took away or added, whether it took it away)], the last step first. It takes a while: ask last."""
    for one in later:
        one[2] = _made(*one[:2]) if one[2] is None else one[2]
    return [two for one in later for two in one[2]]


def _apart(change, later):
    """No later step added something that touches this change."""
    return all(cut or change.distToShape(tool)[0] > 1e-6 for tool, cut in _changes(later))


def _remade_on(obj, step, cut, whole, tool, later, base, picks, out):
    """_remade for edges of step itself. cut: it takes away. whole: the part before it. tool: its own body. later, out: see _remade."""
    # FreeCAD goes on along edges that run into each other smoothly, here on the part and below on the tool alone
    picked = _run(base, picks)
    new = _with_run(obj, step, cut, whole, tool, later, base, picks, picked, out)
    # it goes on past a bend of 5 degrees too, where another step's edge starts by chance
    if new is None and out is None and not _stands(obj):
        smooth = _run(base, picks, 0.01)
        if len(smooth) < len(picked):
            return _with_run(obj, step, cut, whole, tool, later, base, picks, smooth, None)
    return new


def _stands(obj):
    """FreeCAD made obj whole, if only loosely joined at an edge: its round goes on past a slight bend, and one that ends there is no cure."""
    from . import filletrescue
    return hasattr(obj, "Shape") and obj.isValid() and not obj.Shape.isNull() and filletrescue.whole(obj.Shape)


def _with_run(obj, step, cut, whole, tool, later, base, picks, picked, out):
    """_remade_on for these edges: the picks and those they run on into."""
    import Part
    from . import arcfillet, filletrescue
    if not hasattr(step, "AddSubShape") and len(tool.Solids) > 1:       # the copies of a pattern that the picks are on
        tool = Part.makeCompound([s for s in tool.Solids if any(s.distToShape(e)[0] < 1e-6 for e in picks)])
    if len(whole.Solids) != 1 or len(tool.Edges) > 60:
        return None
    of_tool = tool.Edges
    size, near = obj.Radius.Value if obj.TypeId == FILLET else max(_distances(obj)), out is not None
    if cut and filletrescue.convex(base, picked[0]) is True:
        return _rim(obj, base, whole, tool, later, picks, picked, size, near)
    if not cut and filletrescue.convex(base, picked[0]) is False:
        return _foot(obj, step, base, tool, later, picks, picked, size, near)
    if near and not _disturbed(base, of_tool, picked, size):
        return None         # first: with most rounds it is all there is to do, and this runs at every rebuild
    own = _owned(base, tool, picked, None if near else not cut)
    if own is None:
        return None
    if obj.TypeId == CHAMFER:
        sizes = _sizes(obj, base, tool, {of_tool[i]: [e for e in edges if any(e.isSame(p) for p in picks)] for i, edges in own.items()})
        if sizes is None:
            return None
    parts, changes = [], []
    for part in tool.Solids:        # a sketch with several outlines makes several
        was = part
        edges = [of_tool[i] for i in own if any(e.isSame(of_tool[i]) for e in part.Edges)]
        if edges:
            part = arcfillet.make(part, obj.Radius.Value, edges) if obj.TypeId == FILLET else _chamfered(part, edges, sizes)
        if not part.isValid() or len(part.Solids) != 1:
            return None
        if edges:
            changes.append(was.cut(part))
            if not _apart(changes[-1], later):
                return None
        parts.append(part.Solids[0])
    if near:        # how much the round has to add or take away is quick to tell, and mostly out is right
        for other in [other for other, _cut in _changes(later)]:
            changes = [change.cut(other) for change in changes]
        much = sum((change.common(whole) if cut else change.cut(whole)).Volume for change in changes)
        if abs(abs(out.Volume - base.Volume) - much) <= max(0.5 * OFF * much, 1e-8 * base.Volume) and (out.Volume > base.Volume) == cut:
            return None
        if _owned(base, tool, picked, not cut) is None:
            return None
    out = whole.cut(parts) if cut else whole.fuse(parts)
    if getattr(step, "Refine", False):
        out = out.removeSplitter()
    if not out.isValid() or len(out.Solids) != 1:
        return None
    both = sum(whole.common(part).Volume for part in parts)     # it has to add up: OpenCascade's cut can lose some too
    if abs((whole.Volume - both if cut else whole.Volume + sum(p.Volume for p in parts) - both) - out.Volume) > 1e-7 * whole.Volume:
        return None
    for other, away in _changes(later)[::-1]:
        part, both, out = out, out.common(other).Volume, out.cut(other) if away else out.fuse(other)
        want = part.Volume - both if away else part.Volume + other.Volume - both
        if not out.isValid() or len(out.Solids) != 1 or abs(want - out.Volume) > 1e-6 * part.Volume + 1e-3 * both:
            return None
    return Part.Shape(out.Solids[0])


def _owned(base, tool, picked, out, stands=True):
    """{number of an edge of the tool: the picked edges of the part that are pieces of it}, or None: one is on none of them, or a piece
    is not picked. out: the edges stand out on the part; None: not asked, it takes a while. stands: they do on the tool."""
    from . import filletrescue
    of_tool, own = tool.Edges, {}
    for edge in picked:
        i = next((i for i, t in enumerate(of_tool) if _on(edge, t)), None)
        if i is None or \
                out is not None and (filletrescue.convex(tool, of_tool[i]) is not stands or filletrescue.convex(base, edge) is not out):
            return None
        own.setdefault(i, []).append(edge)
    also = _run(tool, [of_tool[i] for i in own])
    also = [i for i, t in enumerate(of_tool) if i not in own and any(t.isSame(e) for e in also)]
    short = [i for i, edges in own.items() if sum(e.Length for e in edges) < of_tool[i].Length - 1e-6]
    for i in short + also:          # each piece of it has to be rounded on the part too
        if any(_on(e, of_tool[i]) and not any(e.isSame(p) for p in own.get(i, ())) for e in base.Edges):
            return None
    return own


def _rim(obj, base, whole, tool, later, picks, picked, size, near):
    """The same for the rim of a cut in a flat face, or in its own floor (a counterbore's): rounded in a block that has only this cut, and
    what the round takes away there is taken from the part. Another cut that runs into the rim stays in the round."""
    import Part
    from . import arcfillet
    box = tool.BoundBox

    def around(face):
        up, at = face.normalAt(0, 0), face.CenterOfMass
        return all(abs((e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k) - at).dot(up)) < 1e-6
                   for e in picked for k in (0.0, 0.37, 1.0))
    flats = [(any(_same_plane(f, t) and f.normalAt(0, 0).dot(t.normalAt(0, 0)) < 0 and _wall(t, picked[0]) for t in tool.Faces), f)
             for f in base.ancestorsOfType(picked[0], Part.Face) if isinstance(f.Surface, Part.Plane) and around(f)]
    if not flats or not box.isValid():
        return None
    inside, flat = min(flats, key=lambda two: two[0])       # inside: it is the cut's own floor
    up, at = flat.normalAt(0, 0), flat.CenterOfMass
    wide = 2 * box.DiagonalLength + 8 * size
    square = _square(up, box.Center - up * (box.Center - at).dot(up), wide)
    block = square.extrude(up * -wide)
    if inside:
        block = block.fuse(square.extrude(up * wide)).removeSplitter()
    block = block.cut(tool)
    if len(block.Solids) != 1 or near and not _disturbed(base, block.Edges, picked, size):
        return None
    block = block.Solids[0]
    own = _owned(base, block, picked, True)
    if own is None:
        return None
    lines = block.Edges
    edges = [lines[i] for i in own]
    if obj.TypeId == FILLET:
        made = arcfillet.make(block, obj.Radius.Value, edges)
    else:
        sizes = _sizes(obj, base, block, {lines[i]: [e for e in on if any(e.isSame(p) for p in picks)] for i, on in own.items()})
        if sizes is None:
            return None
        made = _chamfered(block, edges, sizes)
    if not made.isValid() or len(made.Solids) != 1:
        return None
    away = block.cut(made)
    if not away.Solids or abs(away.Volume - (block.Volume - made.Volume)) > 1e-6 * away.Volume + 1e-9 or not _apart(away, later):
        return None
    top = [f for f in away.Faces if isinstance(f.Surface, Part.Plane) and abs(abs(f.normalAt(0, 0).dot(up)) - 1) < 1e-9
           and abs((f.CenterOfMass - at).dot(up)) < 1e-6]
    ground = [Part.Face(f.OuterWire) for f in (whole.common(square) if inside else whole).Faces if _same_plane(f, flat)]
    if not top or not ground:
        return None
    over = top[0].multiFuse(top[1:]) if len(top) > 1 else top[0]
    for f in over.cut(ground).Faces:    # past the border of that face only where the border runs into the rim
        if min(f.distToShape(e)[0] for e in edges) > 1e-6:
            return None
    for f in () if inside else whole.common(over.extrude(up * (0.01 * size))).Faces:    # what stands there reaches down to the round
        if _same_plane(f, flat):
            away = away.cut(f.extrude(up * -wide))
    out = base.cut(away.Solids)
    if not out.isValid() or len(out.Solids) != 1 or \
            abs(base.Volume - base.common(away).Volume - out.Volume) > 1e-7 * base.Volume:
        return None
    return Part.Shape(out.Solids[0])


def _square(up, middle, wide):
    """A square face with its normal up."""
    import Part
    side = up.cross(App.Vector(1, 0, 0) if abs(up.x) < 0.7 else App.Vector(0, 1, 0)).normalize()
    other = up.cross(side)
    corner = middle - (side + other) * (wide / 2)
    return Part.Face(Part.makePolygon([corner, corner + side * wide, corner + (side + other) * wide, corner + other * wide, corner]))


def _foot(obj, step, base, tool, later, picks, picked, size, near):
    """The same for the foot of a boss on a flat face: made where the boss stands on a block alone, and what the round adds there is
    added to the part, but not over another step's hole in the ground, nor where a later cut runs."""
    import Part
    from . import arcfillet
    box = tool.BoundBox
    points = [e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k) for e in picked for k in (0.0, 0.37, 1.0)]
    flat = next((f for f in base.ancestorsOfType(picked[0], Part.Face) if isinstance(f.Surface, Part.Plane)
                 and all(abs((p - f.CenterOfMass).dot(f.normalAt(0, 0))) < 1e-6 for p in points)
                 and not any(_same_plane(f, t) and f.normalAt(0, 0).dot(t.normalAt(0, 0)) > 0 for t in tool.Faces)), None)
    if flat is None or not box.isValid():
        return None
    up, at = flat.normalAt(0, 0), flat.CenterOfMass
    wide = 2 * box.DiagonalLength + 8 * size
    block = _square(up, box.Center - up * (box.Center - at).dot(up), wide).extrude(up * -wide).fuse(tool).removeSplitter()
    if len(block.Solids) != 1 or near and not _disturbed(base, block.Edges, picked, size):
        return None
    block = block.Solids[0]
    own = _owned(base, block, picked, False, False)
    if own is None:
        return None
    lines = block.Edges
    edges = [lines[i] for i in own]
    if obj.TypeId == FILLET:
        made = arcfillet.make(block, obj.Radius.Value, edges)
    else:
        sizes = _sizes(obj, base, block, {lines[i]: [e for e in on if any(e.isSame(p) for p in picks)] for i, on in own.items()})
        if sizes is None:
            return None
        made = _chamfered(block, edges, sizes)
    if not made.isValid() or len(made.Solids) != 1:
        return None
    more = made.cut(block)
    if not more.Solids or abs(more.Volume - (made.Volume - block.Volume)) > 1e-6 * more.Volume + 1e-9:
        return None
    under = [f for f in more.Faces if isinstance(f.Surface, Part.Plane) and abs(abs(f.normalAt(0, 0).dot(up)) - 1) < 1e-9
             and abs((f.CenterOfMass - at).dot(up)) < 1e-6]
    ground = [f for f in base.Faces if _same_plane(f, flat) and f.normalAt(0, 0).dot(up) > 0]
    if not under:
        return None
    under = under[0].multiFuse(under[1:]) if len(under) > 1 else under[0]
    later = [other for other, cut in _changes(later) if cut]
    # past the border only where that runs into the foot, or a later cut made it
    for f in under.cut([Part.Face(g.OuterWire) for g in ground] + later).Faces:
        if min(f.distToShape(e)[0] for e in edges) > 1e-6:
            return None
    for f in under.cut(ground).Faces:
        more = more.cut(f.extrude(up * wide))
    for other in later:
        more = more.cut(other)
    if not more.Solids:
        return None
    out = base.fuse(more.Solids)
    if getattr(step, "Refine", False):
        out = out.removeSplitter()
    if not out.isValid() or len(out.Solids) != 1 or abs(base.Volume + more.Volume - out.Volume) > 1e-7 * base.Volume:
        return None
    return Part.Shape(out.Solids[0])


def _same_plane(face, other):
    import Part
    if not isinstance(face.Surface, Part.Plane) or not isinstance(other.Surface, Part.Plane):
        return False
    way = other.normalAt(0, 0)
    return face.normalAt(0, 0).cross(way).Length < 1e-7 and abs((face.CenterOfMass - other.CenterOfMass).dot(way)) < 1e-6


def _wall(face, edge):
    """The edge is on this face, and not only at a corner of it."""
    import Part
    middle = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
    return face.distToShape(Part.Vertex(middle))[0] < 1e-6


def _distances(obj):
    """The chamfer's distance on the face it starts from, and the one on the other face where the two are square to each other."""
    a = obj.Size.Value
    if obj.ChamferType == "Equal distance":
        return a, a
    return a, obj.Size2.Value if obj.ChamferType == "Two distances" else a * math.tan(math.radians(obj.Angle.Value))


def _normal(face, point):
    return face.normalAt(*face.Surface.parameter(point))


def _sizes(obj, base, tool, own):
    """[(edge of the tool, its first face, the distance on that one, the distance on its other face)], or None where that can't be told.
    own: edge of the tool -> the picked edges of the part on it; none for one that the chamfer only runs on into.
    FreeCAD starts from the first face of a picked edge, with Flip direction from the last."""
    import Part
    a, b = _distances(obj)
    faces = {t: tool.ancestorsOfType(t, Part.Face) for t in own}
    if any(len(two) != 2 for two in faces.values()):
        return None
    if obj.ChamferType == "Distance and Angle":
        for t, two in faces.items():
            points = [t.valueAt(t.FirstParameter + (t.LastParameter - t.FirstParameter) * k) for k in (0.1, 0.5, 0.8)]
            if any(abs(_normal(two[0], p).dot(_normal(two[1], p))) > 1e-5 for p in points):
                return None
    if abs(a - b) < 1e-9:
        return [(t, two[0], a, a) for t, two in faces.items()]
    first = {}          # edge of the tool -> the distance on its first face
    for t, edges in own.items():
        if edges:           # pieces of one line can have their faces in another order: the first pick decides
            middle = edges[0].valueAt((edges[0].FirstParameter + edges[0].LastParameter) / 2)
            way = _normal(base.ancestorsOfType(edges[0], Part.Face)[-1 if obj.FlipDirection else 0], middle)
            on = [abs(way.dot(_normal(face, middle))) > 0.999 for face in faces[t]]
            if on[0] == on[1]:
                return None
            first[t] = a if on[0] else b
    settled = {}            # the same with the edges that a chamfer runs on into: it stays on the faces of the first pick
    for pick in first:
        going = [] if pick in settled else [(pick, first[pick])]
        while going:
            s, size = going.pop()
            if s in settled:
                continue
            settled[s], run = size, _run(tool, [s])
            for t in own:
                pair = next(((i, j) for i in (0, 1) for j in (0, 1) if faces[s][i].isSame(faces[t][j])), None)
                if t not in settled and pair and any(t.isSame(e) for e in run):
                    going.append((t, size if pair[0] == pair[1] else a + b - size))
    if len(settled) < len(own):
        return None
    return [(t, faces[t][0], settled[t], a + b - settled[t]) for t in own]


def _chamfered(part, edges, sizes):
    """part with its edges chamfered as sizes tells for the whole tool."""
    import Part
    rows = []
    for edge in edges:
        face, one, other = next((face, one, other) for t, face, one, other in sizes if t.isSame(edge))
        rows.append((one, other) if part.ancestorsOfType(edge, Part.Face)[0].isSame(face) else (other, one))
    if len(set(rows)) == 1:
        from . import arcfillet
        return arcfillet.chamfer(part, *(rows[0] if rows[0][0] != rows[0][1] else rows[0][:1]), edges)
    from . import multiradius
    return multiradius.per_edge(part, "Chamfer", [(part.findSubShape(e)[1], *row) for e, row in zip(edges, rows)])


def _run(shape, edges, bend=0.1):
    """The edges, and those that go on from them smoothly: FreeCAD still rounds on past a bend of up to 5.7 degrees (sine 0.1)."""
    import Part
    from . import filletrescue
    found, i = list(edges), 0
    while i < len(found):
        for v in found[i].Vertexes:
            way = _way(found[i], v)
            for other in shape.ancestorsOfType(v, Part.Edge):
                if not any(other.isSame(e) for e in found) and way.cross(_way(other, v)).Length < bend \
                        and filletrescue.convex(shape, other) is not None:
                    found.append(other)
        i += 1
    return found


def _way(edge, v):
    """The direction of the edge at its end v."""
    a, b = edge.FirstParameter, edge.LastParameter
    return edge.tangentAt(a if (edge.valueAt(a) - v.Point).Length <= (edge.valueAt(b) - v.Point).Length else b)


def _room(edge, more=0.0):
    """A box that the edge is in for certain: FreeCAD's own is that of its picture, short on an arc, most on a large part."""
    box = edge.BoundBox
    if not box.isValid():       # FreeCAD has none for a few edges
        return App.BoundBox(-1e9, -1e9, -1e9, 1e9, 1e9, 1e9)
    box.enlarge(0.5 * box.DiagonalLength + 1e-3 + more)
    return box


def _on(edge, line):
    """edge is a piece of line."""
    import Part
    if edge.Degenerated:        # the point of a cone or ball: it has no curve
        return False
    a, b = edge.FirstParameter, edge.LastParameter
    if not _room(line).isInside(edge.valueAt(a)) or type(edge.Curve) is not type(line.Curve):
        return False
    points = [edge.valueAt(a + (b - a) * k) for k in (0.0, 0.31, 0.77, 1.0)]
    if isinstance(line.Curve, Part.Line):       # the same as FreeCAD's distance below, which takes a hundred times as long
        start, end = line.valueAt(line.FirstParameter), line.valueAt(line.LastParameter)
        return all(p.distanceToLineSegment(start, end).Length < 1e-6 for p in points)
    return all(line.distToShape(Part.Vertex(p))[0] < 1e-6 for p in points)


def _disturbed(base, of_tool, picked, size):
    """The faces beside the picked edges have an edge of another step within size of them."""
    import Part
    of_step = []        # (edge, whether it is one of the boss or cut), each asked once
    for edge in picked:
        room = _room(edge, size)
        for face in base.ancestorsOfType(edge, Part.Face):
            for other in face.Edges:
                if not room.intersect(_room(other)):
                    continue
                own = next((on for e, on in of_step if e.isSame(other)), None)
                if own is None:
                    own = any(_on(other, line) for line in of_tool)
                    of_step.append((other, own))
                if not own and edge.distToShape(other)[0] < size:
                    return True
    return False


class Round:
    """What to make, told as FreeCAD's fillet or chamfer does: a radius; or a distance and an angle, or two distances, the first one on
    an edge's first face (flip: on its last)."""

    def __init__(self, radius=None, distance=0.0, other=0.0, angle=0.0, flip=False):
        self.TypeId = CHAMFER if radius is None else FILLET
        self.ChamferType = "Distance and Angle" if angle else "Two distances"
        self.Radius, self.Size, self.Size2 = (App.Units.Quantity(x or 0.0, App.Units.Length) for x in (radius, distance, other))
        self.Angle, self.FlipDirection = App.Units.Quantity(angle, App.Units.Angle), flip


def by_its_own(what, step, base, edges, out=None):
    """The part up to step with these edges of it made as what tells, by way of the boss or cut that step is, or None. out: what another
    way made of it; None then too where that is right."""
    if not base.Placement.isIdentity():
        return None
    return _remade(what, step, base, edges, out)


def checked(what, step, base, edges, make):
    """What make() gives, one of FreeWorks' own ways to make this; or by_its_own() where make() refuses it or is off. Where both
    refuse it: made in parts."""
    refused = out = None
    try:
        out = make()
    except Exception as err:
        refused = err
    try:
        new = by_its_own(what, step, base, edges, out)
    except Exception as err:
        _fw_log("ownround.py:checked", err)
        new = None
    if new is None and refused is not None:
        from . import inparts, seamturn
        new = seamturn._own(inparts.by_parts, what, step, base, edges) if base.Placement.isIdentity() else None
        if new is None:
            raise refused
    return new or out


def better(obj, out):
    """The right shape where out, that seems right, is off."""
    return remade(obj, out)


def _is_off(new, out, base, edge, cut):
    """out is wrong, going by new. cut: the edge is one of a cut, else of a boss."""
    from . import filletrescue
    was, convex = base.Volume, filletrescue.convex(base, edge)
    rim = out.Volume > new.Volume if cut and convex is True else out.Volume < new.Volume and not cut and convex is False
    off = abs(new.Volume - out.Volume)
    return off > (RIM if rim else OFF) * abs(new.Volume - was) and off > 1e-8 * was
