# SPDX-License-Identifier: LGPL-2.1-or-later
"""The outside edges a sketch is tied to move far in one go: another sketch was changed, or the component they belong to
was moved. FreeCAD's solver then starts from the old shape, and what it ends in can be bent (every relation met, a side
off its direction) or not solved at all, with nothing said: an offset outline did after a step of 30 mm.

The sketch's lines are taken along with the edges they hang on, and solved from there."""

import math

import FreeCAD as App

from . import holdstill

NEAR = 1e-6         # mm, and radians
LIMIT = 1500        # lines and relations: more would hold up every rebuild


def _ends(curve):
    return (curve.StartPoint, curve.EndPoint) if hasattr(curve, "StartPoint") else None


def _spots(curve):
    """The points of an outside edge: its ends, its center."""
    found = [curve.StartPoint, curve.EndPoint] if hasattr(curve, "StartPoint") else []
    if hasattr(curve, "Center"):
        found.append(curve.Center)
    elif hasattr(curve, "X"):
        found.append(App.Vector(curve.X, curve.Y, 0))
    return found


def _bent(before, after, loose=()):
    """How much the shape changed: the turns of its lines and the growth of its arcs and circles, all together. loose:
    the lines that are not fully defined, which may lie anywhere."""
    total = 0.0
    for g, (a, b) in enumerate(zip(before, after)):
        if g in loose:
            continue
        if type(a) is not type(b):
            return math.inf
        if type(a).__name__ == "LineSegment":
            u, v = a.EndPoint - a.StartPoint, b.EndPoint - b.StartPoint
            if u.Length > NEAR and v.Length > NEAR:
                total += abs(math.atan2(u.x * v.y - u.y * v.x, u.x * v.x + u.y * v.y))
        elif hasattr(a, "Radius") and a.Radius > NEAR and b.Radius > NEAR:
            total += abs(math.log(b.Radius / a.Radius))
            if hasattr(a, "StartPoint"):
                total += abs((b.LastParameter - b.FirstParameter) - (a.LastParameter - a.FirstParameter))
    return total


def _carried(sketch, ways):
    """({line of the sketch: the outside edges it hangs on}, {line: how far those went}), the second also for the lines
    that hang on such lines."""
    ties, held, found, todo = {}, {}, {}, []
    for c in sketch.Constraints:
        parts = {g for g in (c.First, c.Second, c.Third) if g not in (-1, -2, -2000)}
        for g in parts:
            if g >= 0:
                ties.setdefault(g, set()).update(parts - {g})
    for g, others in ties.items():
        near = [-o - 1 for o in others if o < 0 and -o - 1 in ways]
        if near:
            moved = [way for k in near for _spot, way in ways[k]]
            held[g], found[g] = near, sum(moved, App.Vector()) * (1.0 / len(moved))
            todo.append(g)
    while todo:
        g = todo.pop(0)
        for o in ties.get(g, ()):
            if o >= 0 and o not in found:
                found[o] = found[g]
                todo.append(o)
    return held, found


def _starts(before, ways, held, found):
    """The two shapes to solve from: each end of a line taken along with the point of its edge that was nearest to it;
    and every line moved as a whole."""
    whole = [g.copy() for g in before]
    for g, way in found.items():
        whole[g].translate(way)
    ends = [g.copy() for g in whole]
    for g, edges in held.items():
        if type(before[g]).__name__ != "LineSegment":
            continue
        spots = [spot for k in edges for spot in ways[k]]
        new = [p + min(spots, key=lambda spot: (spot[0] - p).Length)[1] for p in (before[g].StartPoint, before[g].EndPoint)]
        if (new[1] - new[0]).Length > NEAR:
            ends[g].StartPoint, ends[g].EndPoint = new
    return ends, whole


def _loose(sketch):
    return {g for g, _pos in sketch.getGeometryWithDependentParameters()}


def _met(sketch):
    """Solved, with every size and relation there: the solver reports success beside the target too."""
    return holdstill._sound(sketch) and all(abs(sketch.calculateConstraintError(i)) < 1e-5
                                            for i in range(sketch.ConstraintCount))


def follow(sketch, before, outside):
    """After a rebuild. before, outside: the sketch's lines and its outside edges as they were. True when the sketch
    changed."""
    from .. import geomkeep
    now = sketch.ExternalGeo
    if len(now) != len(outside) or len(before) != sketch.GeometryCount or len(before) + sketch.ConstraintCount > LIMIT:
        return False
    ways = {}           # outside edge -> [(a point of it, how far that went)]
    for k in range(2, len(now)):
        old, new = _spots(outside[k]), _spots(now[k])
        if type(outside[k]) is not type(now[k]) or len(old) != len(new):
            return False
        if old:
            ways[k] = [(p, q - p) for p, q in zip(old, new)]
    if not any(way.Length > NEAR for spots in ways.values() for _spot, way in spots):
        return False
    after, loose, least = geomkeep.read(sketch), set(), math.inf
    solved = _met(sketch)
    if solved:
        loose = _loose(sketch)
        least = _bent(before, after, loose)
    if least < NEAR:
        return False
    best = None
    for start in _starts(before, ways, *_carried(sketch, ways)):
        sketch.Geometry = [after[g] if g in loose else line for g, line in enumerate(start)]     # those stay where they are
        if sketch.solve() == 0 and _met(sketch):
            bent = _bent(before, sketch.Geometry, loose)
            if bent < least - NEAR:
                least, best = bent, geomkeep.read(sketch)
    sketch.Geometry = best or after
    sketch.solve()
    if best and not solved:         # only now is it known which lines are not fully defined: they stay where they were
        loose = _loose(sketch)
        if loose:
            sketch.Geometry = [before[g] if g in loose else line for g, line in enumerate(best)]
            if sketch.solve() != 0 or not _met(sketch) or _bent(best, sketch.Geometry, loose) > NEAR:
                sketch.Geometry = best
                sketch.solve()
    return best is not None
