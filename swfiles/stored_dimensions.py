# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add the sketch dimensions read from the file (sldtree.stored_dims) as named FreeCAD constraints.

Each keeps its SOLIDWORKS name (D1), so a size can be changed by double-clicking it. A dimension stays only when
the sketch still solves and nothing in it moves; otherwise the sketch is left as it was and the log says so.
"""
from __future__ import annotations

import math

import Sketcher

_TOL = 1e-7
_REPLACEABLE = ("Horizontal", "Vertical", "PointOnObject", "Parallel", "Perpendicular", "Equal")


def _direction(sk, geo, pos):
    line = sk.Geometry[geo]
    way = line.EndPoint - line.StartPoint
    return way if pos == 1 else way * -1.0


def _angle_constraints(sk, a, b, degrees):
    """The ways to write an angle between two lines so that it measures ``degrees`` as drawn; the ends nearest to
    where the lines meet come first."""
    found = []
    for pa in (1, 2):
        for pb in (1, 2):
            u, v = _direction(sk, a, pa), _direction(sk, b, pb)
            turn = math.degrees(math.atan2(u.x * v.y - u.y * v.x, u.x * v.x + u.y * v.y))
            if abs(abs(turn) - degrees) > 1e-6:
                continue
            first, second = ((a, pa), (b, pb)) if turn > 0 else ((b, pb), (a, pa))
            gap = (sk.getPoint(a, pa) - sk.getPoint(b, pb)).Length
            found.append((gap, len(found), first + second))
    return [Sketcher.Constraint("Angle", *ends, math.radians(degrees)) for _gap, _n, ends in sorted(found)[:1]]


def _constraint(rebuild, sk, sketch, index, row):
    kind, value = row["kind"], float(row["value"])
    a = rebuild._relation_entity(sk, sketch, index, row["a"])
    b = rebuild._relation_entity(sk, sketch, index, row["b"]) if row["b"] is not None else None
    if a is None or (row["b"] is not None and b is None):
        return None
    if kind in ("Radius", "Diameter"):
        return Sketcher.Constraint(kind, a[1], value) if a[0] == "seg" else None
    if b is None:
        return None
    if kind == "Angle":
        return next(iter(_angle_constraints(sk, a[1], b[1], value)), None)
    if a[0] == b[0] == "seg":
        return Sketcher.Constraint("Distance", a[1], 1, b[1], value)
    if "seg" in (a[0], b[0]):
        line, point = (a, b) if a[0] == "seg" else (b, a)
        return Sketcher.Constraint("Distance", point[1], point[2], line[1], value)
    if kind == "Distance":
        return Sketcher.Constraint(kind, a[1], a[2], b[1], b[2], value)
    p, q = sk.getPoint(a[1], a[2]), sk.getPoint(b[1], b[2])
    if (q.x - p.x if kind == "DistanceX" else q.y - p.y) < 0:
        a, b = b, a
    return Sketcher.Constraint(kind, a[1], a[2], b[1], b[2], value)


def _mirrored(relation):
    return relation.get("sw_type") == 11 and len(relation.get("entities") or ()) == 3


def without_mirrored(sketch):
    """The sketch without its symmetric relations: ``add`` puts those last, as FreeCAD writes one as two equations
    that easily say something twice next to the sketch's tangents and sizes."""
    rows = sketch.get("relations") or ()
    return dict(sketch, relations=[r for r in rows if not _mirrored(r)]) if any(map(_mirrored, rows)) else sketch


def _sizes(sk):
    return [getattr(g, "Radius", None) for g in sk.Geometry]


def _kept(rebuild, sk, constraint, driving=True):
    """The number of the constraint when the sketch solves with it and nothing moves, else None (it is taken out)."""
    before, sizes, number = rebuild.geometry_points(sk), _sizes(sk), -1
    try:
        number = sk.addConstraint(constraint)
        if not driving:
            sk.setDriving(number, False)
        if (sk.solve() == 0 and rebuild.same_points(before, rebuild.geometry_points(sk))
                and all(a is None or b is None or abs(a - b) < _TOL for a, b in zip(sizes, _sizes(sk)))):
            return number
    except Exception:
        pass
    if number >= 0:
        sk.delConstraint(number)
    sk.Geometry = before[1]
    sk.solve()
    return None


def _kept_instead(rebuild, sk, constraint):
    """Take a relation of two points that ``_kept`` refused in the place of the one relation that it makes superfluous.

    Two lines at the same height, both vertical, are half mirrored already: FreeCAD then calls one of the two verticals
    redundant and refuses the whole sketch. Without that vertical everything is still said, and the lines stay mirrored
    when a size changes. The same with the middle line of a slot, that ends in the centres of both round ends. Only
    when nothing moves and the sketch has less freedom than before."""
    before, sizes, rows, free = rebuild.geometry_points(sk), _sizes(sk), sk.Constraints, sk.DoF
    try:
        added = sk.addConstraint(constraint)
        sk.solve()
        extra = [number - 1 for number in sk.RedundantConstraints]
        if len(extra) == 1 and extra[0] != added and rows[extra[0]].Type in _REPLACEABLE and not rows[extra[0]].Name:
            sk.delConstraint(extra[0])
            if (sk.solve() == 0 and sk.DoF < free and rebuild.same_points(before, rebuild.geometry_points(sk))
                    and all(a is None or b is None or abs(a - b) < _TOL for a, b in zip(sizes, _sizes(sk)))):
                return True
    except Exception:
        pass
    sk.Constraints = rows
    sk.Geometry = before[1]
    sk.solve()
    return False


def _joined(sk, constraint):
    """The two points are held together by a relation of the sketch already, directly or through others."""
    def ends(c):
        return (c.First, c.FirstPos), (c.Second, c.SecondPos)

    first, second = ends(constraint)
    pairs = [ends(c) for c in sk.Constraints if c.FirstPos and c.SecondPos and c.Third == -2000
             and c.Type in ("Coincident", "Tangent", "Perpendicular")]
    group, size = {first}, 0
    while len(group) != size:
        size = len(group)
        for a, b in pairs:
            if a in group or b in group:
                group |= {a, b}
    return second in group


def add(rebuild, sk, sketch, index):
    """Add the dimensions, then the symmetric relations. Returns the names of the dimensions that were added."""
    done, between = [], []
    mirrored = [r for r in sketch.get("relations") or () if _mirrored(r)]
    if sk.solve() != 0:
        return done                                     # already in trouble: nothing more on top of it
    for row in sketch.get("stored_dimensions") or ():
        if any(c.Name == row["name"] for c in sk.Constraints):
            continue
        try:
            constraint = _constraint(rebuild, sk, sketch, index, row)
        except Exception:
            constraint = None
        if constraint is None:
            continue
        number = _kept(rebuild, sk, constraint, row["driving"])
        if number is None:
            rebuild.note(sk.Label, "dimension not rebuilt", kind="sketch", name=row["name"])
            continue
        sk.renameConstraint(number, row["name"])
        done.append(row["name"])
        if constraint.Type == "Distance" and row["driving"] and constraint.SecondPos == 0:
            ends = [rebuild._relation_entity(sk, sketch, index, row[end]) for end in ("a", "b")]
            if ends[0][0] == ends[1][0] == "seg":
                between.append((ends[0][1], ends[1][1]))
    for relation in mirrored:
        for constraint in rebuild.relation_constraints(sk, dict(sketch, relations=[relation]), index):
            if _kept(rebuild, sk, constraint) is None:
                _kept_instead(rebuild, sk, constraint)
    for constraint in rebuild.relation_constraints(sk, without_mirrored(sketch), index):
        if constraint.Type == "Coincident" and not _joined(sk, constraint):
            _kept_instead(rebuild, sk, constraint)
    for first, second in between:
        # a size between two lines keeps them parallel in SOLIDWORKS; FreeCAD measures it from one end of the first
        # line, so without this the lines turned apart when another size changed
        _kept(rebuild, sk, Sketcher.Constraint("Parallel", first, second))
    return done


__all__ = ["add", "without_mirrored"]
