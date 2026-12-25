# SPDX-License-Identifier: LGPL-2.1-or-later
"""The relations of a side that a sketch tool draws again.

FreeCAD's own fillet and split take away every Tangent and Perpendicular that names a line or an arc as a whole when
they cut it: a side that touched a circle no longer touched it after one of its corners was rounded, without a word.
read() before the tool, give_back() after it: what is still true and is no longer there is written again.

    held = touchkeep.read(sketch); ...; touchkeep.give_back(sketch, held)
"""
import math

import Part
import Sketcher

NONE = -2000
TYPES = ("Tangent", "Perpendicular")
WHOLE = ("Horizontal", "Vertical", "Parallel", "Perpendicular", "Tangent", "PointOnObject")
TOL = 1e-5


def read(sketch):
    """[(type, ((geometry id or outside index, position), ...), name, hidden)] of the relations between whole curves."""
    out = []
    for c in sketch.Constraints:
        if c.Type not in TYPES or c.Second == NONE or int(c.FirstPos) or not getattr(c, "IsActive", True):
            continue
        refs = [(c.First, 0), (c.Second, int(c.SecondPos))] + ([(c.Third, int(c.ThirdPos))] if c.Third != NONE else [])
        if refs[1][1] or c.First < 0 and c.Second < 0:
            continue
        out.append((c.Type, tuple((sketch.getGeometryId(g) if g >= 0 else g, p) for g, p in refs), c.Name,
                    bool(getattr(c, "InVirtualSpace", False))))
    return out


def carry(sketch, pairs):
    """Relations of a whole side stand on the side again. pairs: (construction line up to the kept corner, side), as
    geomkeep.hand_on() gives them. FreeCAD's fillet leaves Horizontal, Parallel and the like of one of the two sides on
    the short construction line: its symbols stood at the corner, and the side itself listed none. Returns how many."""
    sides = dict(pairs)
    if not sides:
        return 0
    gone, new, looks = [], [], []
    for i, c in enumerate(sketch.Constraints):
        if c.Type not in WHOLE or c.Third != NONE or not getattr(c, "IsActive", True):
            continue
        refs = [(c.First, int(c.FirstPos))] + ([(c.Second, int(c.SecondPos))] if c.Second != NONE else [])
        if not any(g in sides and not p for g, p in refs) or c.Type != "PointOnObject" and any(p for _g, p in refs):
            continue
        refs = [(sides.get(g, g) if not p else g, p) for g, p in refs]
        if c.Type == "PointOnObject":
            new.append(Sketcher.Constraint(c.Type, refs[0][0], refs[0][1], refs[1][0]))
        else:
            new.append(Sketcher.Constraint(c.Type, *(g for g, _p in refs)))
        gone.append(i)
        looks.append((c.Name, bool(getattr(c, "InVirtualSpace", False))))
    if not gone:
        return 0
    sketch.delConstraints(gone, False, True)        # nothing moves in between: solved below, once
    first = sketch.ConstraintCount
    sketch.addConstraint(new)
    sketch.solve()
    for i, (name, hidden) in enumerate(looks, first):
        if name:
            sketch.renameConstraint(i, name)
        if hidden:
            sketch.setVirtualSpace(i, True)
    return len(new)


def give_back(sketch, held, pieces=None):
    """Writes the relations of held that are gone and still true. pieces {geometry id: other entities it was cut
    into}: the relation goes to the piece that touches. Returns how many came back."""
    if not held:
        return 0
    other = {sketch.getGeometryId(g): number for number, cut in (pieces or {}).items() for g in cut}
    there = {_same(kind, refs, other) for kind, refs, _name, _hidden in read(sketch)}
    lost = [h for h in held if _same(h[0], h[1]) not in there]
    if not lost:
        return 0
    index = {sketch.getGeometryId(i): i for i in range(sketch.GeometryCount)}
    geos, count = sketch.Geometry, 0
    for kind, refs, name, hidden in lost:
        if any(g >= 0 and g not in index for g, _p in refs):
            continue
        third = refs[2] if len(refs) > 2 else None
        ways = [(a, b) for a in _pieces(refs[0][0], index, pieces) for b in _pieces(refs[1][0], index, pieces)]
        point = sketch.getPoint(index.get(third[0], third[0]), third[1]) if third else None
        true = [w for w in ways if _true(kind, _curve(sketch, geos, w[0]), _curve(sketch, geos, w[1]), point)]
        if not true:
            continue
        a, b = next((w for w in true if _on_both(kind, _curve(sketch, geos, w[0]), _curve(sketch, geos, w[1]))), true[0])
        if third:
            new = Sketcher.Constraint(kind + "ViaPoint", a, b, index.get(third[0], third[0]), third[1])
        else:
            new = Sketcher.Constraint(kind, a, b)
        before = sketch.ConstraintCount
        sketch.addConstraint([new])
        if sketch.solve() != 0 or sketch.RedundantConstraints or sketch.ConflictingConstraints:
            sketch.delConstraint(before)        # the others say it already
            sketch.solve()
            continue
        if name and all(c.Name != name for c in sketch.Constraints):
            sketch.renameConstraint(before, name)
        if hidden:
            sketch.setVirtualSpace(before, True)
        count += 1
    return count


def _same(kind, refs, other={}):
    refs = tuple((other.get(g, g), p) for g, p in refs)
    return (kind,) + tuple(sorted(refs[:2])) + tuple(refs[2:])


def _pieces(number, index, pieces):
    if number < 0:
        return [number]
    return [index[number]] + list((pieces or {}).get(number, ()))


def _curve(sketch, geos, g):
    return geos[g] if g >= 0 else sketch.ExternalGeo[-g - 1]


def _direction(line):
    d = line.EndPoint - line.StartPoint
    return d.normalize() if d.Length > 1e-9 else None


def _true(kind, a, b, point):
    """Does the relation hold where the two curves are now?"""
    try:
        if point is not None:
            ways = []
            for g in (a, b):
                u = g.parameter(point)
                if (g.value(u) - point).Length > TOL:
                    return False
                ways.append(g.tangent(u)[0].normalize())
            turn = abs(ways[0].cross(ways[1]).z)
            return turn < TOL if kind == "Tangent" else abs(turn - 1.0) < TOL
        lines = [g for g in (a, b) if isinstance(g, Part.LineSegment)]
        rounds = [g for g in (a, b) if not isinstance(g, Part.LineSegment)]
        if len(lines) == 2:
            u, v = _direction(a), _direction(b)
            if kind == "Perpendicular":
                return abs(u.dot(v)) < TOL
            return abs(u.cross(v).z) < TOL and abs(u.cross(b.StartPoint - a.StartPoint).z) < TOL
        if len(lines) == 1:
            u, c = _direction(lines[0]), rounds[0]
            away = abs(u.cross(c.Center - lines[0].StartPoint).z)
            if kind == "Perpendicular":
                return hasattr(c, "Radius") and away < TOL
            if hasattr(c, "Radius"):
                return abs(away - c.Radius) < TOL
            turn = math.atan2(u.x, -u.y) - c.AngleXU        # an ellipse: how far it reaches across the line
            return abs(away - math.hypot(c.MajorRadius * math.cos(turn), c.MinorRadius * math.sin(turn))) < TOL
        if all(hasattr(g, "Radius") for g in rounds):
            d = (a.Center - b.Center).Length
            if kind == "Perpendicular":
                return abs(d - math.hypot(a.Radius, b.Radius)) < TOL
            return min(abs(d - a.Radius - b.Radius), abs(d - abs(a.Radius - b.Radius))) < TOL
    except Exception:
        pass
    return False


def _on_both(kind, a, b):
    """The two pieces themselves touch, not only the curves they are cut from."""
    if kind != "Tangent":
        return False
    try:
        return a.toShape().distToShape(b.toShape())[0] < 1e-4
    except Exception:
        return False
