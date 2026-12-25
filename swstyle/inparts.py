# SPDX-License-Identifier: LGPL-2.1-or-later
"""A fillet or chamfer of many edges, made in parts where FreeCAD refuses all of them at once.

Bosses and cuts that run into each other have edges that turn out and in at one corner, and edges that belong to different steps.
OpenCascade often can't do such a corner in one go, but it can do the edges of one step that turn the same way, and then the next ones
on that result. Which ones go first matters: some orders fail, and some give a sound solid of the wrong shape. So the orders that make
sense are tried, and a result counts only when nothing of the edges is left and it takes away and adds about as much as their length and
angle say. It comes after everything else that is tried for a refused or broken step (seamturn.py), and
after FreeWorks' own ways on the page (ownround.checked).
"""
import math

FILLET = "PartDesign::Fillet"
MOST = 4.0          # seconds after which no further part is begun
OFF = 0.12          # share of what the edges add and take away: right ones are within 0.09 (their corners), wrong ones 0.19 and more off
AGREED = 0.25       # the same where two orders give the same: large rounds at many corners
DEEP = 0.3          # share of a round's depth under the sharp corner that it must have (a round beside a curved wall is less deep)


class _Done:
    """A part of the edges is done: what ownround asks a step."""
    Suppressed = False

    def __init__(self, shape, before):
        self.Shape, self.BaseFeature = shape, before

    def isValid(self):
        return True

    def isDerivedFrom(self, kind):
        return kind == "PartDesign::DressUp"


def made(obj):
    """The part with this step's edges rounded or chamfered in parts, or None."""
    from . import seamturn
    base = obj.Base[0].Shape
    return by_parts(obj, obj.Base[0], base, seamturn._picked(obj, base))


def by_parts(obj, last, base, edges):
    """base, the part up to the step last, with these edges done in parts as obj tells (a step, or an ownround.Round), or None."""
    import time
    from . import ownround, seamturn
    size = _size(obj)
    if size is None or len(edges) < 2 or len(edges) > 60:
        return None
    parts = {}
    for edge in edges:
        out = _turn(base, edge)
        if out is None or obj.TypeId != FILLET and obj.ChamferType == "Distance and Angle" and abs(abs(out[1]) - math.pi / 2) > 1e-4:
            return None         # smooth: there is nothing to round; or the angle gives another distance there
        parts.setdefault((out[0], _owner(last, edge)), []).append(edge)
    if len(parts) < 2:
        return None
    want = [sum(_section(obj, size, _turn(base, e)[1]) * e.Length * (-1 if out else 1) for e in some) for (out, _k), some in parts.items()]
    much, start, found = sum(abs(v) for v in want), time.monotonic(), []
    known = {(): (base, last)}       # the first parts of an order -> (the part with them done or None, the step for the next)
    ways = (lambda key: (not key[0], key[1]), lambda key: (key[0], key[1]), lambda key: (-key[1], key[0]), lambda key: (key[1], key[0]))
    seen = set()
    for way in ways:
        order = tuple(sorted(parts, key=way))
        if order in seen:
            continue
        seen.add(order)
        for k in range(len(order)):
            shape, step = known[order[:k]]
            if shape is None or time.monotonic() - start > MOST:
                shape = None
                break
            if order[:k + 1] not in known:
                left = [e for e in shape.Edges if any(ownround._on(e, line) for line in parts[order[k]])]
                new = _one(obj, step, shape, left, size) if left else None
                known[order[:k + 1]] = new, new and _Done(new, step)
            shape = known[order[:k + 1]][0]
        if shape is None or not seamturn._right(shape, base) or any(ownround._on(e, line) for e in shape.Edges for line in edges):
            continue
        if not all(_done_there(shape, base, e, obj, size) for e in edges):
            continue
        off = abs(shape.Volume - base.Volume - sum(want)) / much
        if off < OFF or off < AGREED and any(abs(shape.Volume - other) < 1e-3 * much for other in found):
            return shape
        found.append(shape.Volume)
    return None


def _size(obj):
    """The radius or the one distance of the chamfer, or None: it has two."""
    if obj.TypeId == FILLET:
        return obj.Radius.Value
    from . import ownround
    a, b = ownround._distances(obj)
    return a if abs(a - b) < 1e-9 else None


def _one(obj, step, shape, edges, size):
    """shape, which is the part up to step, with these edges done, or None."""
    from . import arcfillet, ownround, seamturn

    def make(part, some):
        if obj.TypeId == FILLET:
            return arcfillet.make(part, size, some)
        # On a part that already has some of its edges done, FreeCAD's chamfer can take minutes, beside an oval boss too, not only a
        # cone (arcfillet.endless). Without a second FreeCAD to try it in, this way is left out: the step keeps the mark it has.
        if arcfillet._trial(part, arcfillet._names(part, some), (size,), True) is not True:
            raise RuntimeError(arcfillet.REFUSED_CHAMFER)
        return part.makeChamfer(size, some)
    try:
        got = make(shape, edges)
        if seamturn._right(got, shape):
            return got
    except Exception:
        pass            # refused
    try:
        got = ownround._remade(obj, step, shape, edges)
        if got is not None and seamturn._right(got, shape):
            return got
    except Exception:
        pass            # refused on the body of its own step too
    return seamturn.attempt(shape, edges, make)     # the line of a round face beside it may be in the way


def _turn(shape, edge):
    """(the edge stands out, the angle between the outward sides of its two faces), or None where they go on smoothly."""
    import Part
    from . import filletrescue
    out, faces = filletrescue.convex(shape, edge), shape.ancestorsOfType(edge, Part.Face)
    if out is None or len(faces) != 2:
        return None
    at = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
    one, other = (face.normalAt(*face.Surface.parameter(at)) for face in faces)
    return out, one.getAngle(other)


def _done_there(shape, base, edge, obj, size):
    """The sharp corner is gone along this edge: cut away where it stood out, filled where it was an inner one. The volume can't tell
    that of an edge with little to round: OpenCascade puts a thin ridge there now and then, on the wrong side."""
    import Part
    out, turn = _turn(base, edge)
    deep = size / math.cos(turn / 2) - size if obj.TypeId == FILLET else size * math.sin(turn / 2)
    skin, first, long = Part.Compound(shape.Faces), edge.FirstParameter, edge.LastParameter - edge.FirstParameter
    for share in (0.5, 0.3, 0.7):       # (one is enough: beside a corner the next edge's round decides)
        at = edge.valueAt(first + long * share)
        if shape.isInside(at, 1e-7, True) != out and skin.distToShape(Part.Vertex(at))[0] > DEEP * deep:
            return True
    return False


def _section(obj, size, turn):
    """The area between the sharp corner and the round or the chamfer."""
    if obj.TypeId == FILLET:
        return size * size * (math.tan(turn / 2) - turn / 2)
    return size * size * math.sin(turn) / 2


def _owner(step, edge):
    """How many steps back the boss or cut is that has the edge, or -1."""
    from . import ownround
    k = 0
    while step is not None:
        if any(ownround._on(edge, line) for tool, _cut in ownround._body(step) for line in tool.Edges):
            return k
        step, k = getattr(step, "BaseFeature", None), k + 1
    return -1
