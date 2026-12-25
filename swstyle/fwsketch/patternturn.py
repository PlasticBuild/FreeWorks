# SPDX-License-Identifier: LGPL-2.1-or-later
"""A new spacing for a circular sketch pattern turns every copy about the pattern's center, all at the same time, and
leaves the original where it is, as in SolidWorks.

The pattern has one spacing angle; the angles of the other copies follow it by an expression, so only at the next
rebuild. In between the new angle stood beside the old ones, and the solver pulled the shapes apart to have both: a
shape with a spline came out bent, or a thousand times as large. set_spacing() turns the drawing itself first and gives
all the angles their values together, so the solver has nothing left to move."""
import math
import re

import FreeCAD as App

NONE = -2000
NAME = re.compile(r"PatternSpacing\d*$")
ANY = re.compile(r"PatternSpacing\d*(_t\d+)?$")
LINKS = ("Coincident", "Tangent", "Perpendicular", "PointOnObject", "InternalAlignment", "Symmetric")


def angles(sketch, index):
    """{constraint: k}: the spacing angle itself (1) and the angles that are k times it, or None when constraint index is
    not the spacing of a circular pattern."""
    constraints = sketch.Constraints
    dim = constraints[index]
    if dim.Type != "Angle" or not NAME.match(dim.Name or "") or min(dim.First, dim.Second) < 0:
        return None
    follows = re.compile(r"(?:(\d+) \* )?\.?Constraints\.%s$" % re.escape(dim.Name))
    times = {}
    for path, expression in sketch.ExpressionEngine:
        if path == ".Constraints.%s" % dim.Name or path == "Constraints.%s" % dim.Name:
            return None                         # it follows something itself: its value is not for us to set
        found = follows.match(expression)
        if found:
            times[path.rpartition(".")[2]] = int(found.group(1) or 1)
    out = {index: 1}
    for i, c in enumerate(constraints):
        if i != index and c.Name in times:
            if c.Type != "Angle" or min(c.First, c.Second) < 0:
                return None
            out[i] = times[c.Name]
    return out


def _turns(sketch, index, times, center):
    """{curve: how many spacings it turns}, or None when something would have to turn by two amounts. The curves of a copy
    hang together, and its lines and the pattern's own lines have an angle to those of the original."""
    constraints = sketch.Constraints
    links = {}

    def link(a, b, k):
        links.setdefault(a, []).append((b, k))
        links.setdefault(b, []).append((a, -k))

    for i, c in enumerate(constraints):
        if i in times:
            link(c.First, c.Second, times[i])
        elif c.Type == "Angle" and ANY.match(c.Name or "") and min(c.First, c.Second) >= 0:
            link(c.First, c.Second, 0)          # a pattern of a copy goes along with it
        elif c.Type in LINKS and c.First >= 0:
            if int(c.FirstPos) and c.Type != "InternalAlignment" and \
                    (sketch.getPoint(c.First, int(c.FirstPos)) - center).Length < 1e-6:
                continue                        # the center is everybody's
            for other in (c.Second, c.Third):
                if other is not None and other >= 0 and other != c.First:
                    link(c.First, other, 0)
    # the pattern's lines are drawn after one another, the original's first; each shape that doesn't hang together with
    # the others (a second hole) has its own
    turns = {}
    for start in [min(constraints[index].First, constraints[index].Second)] + \
            sorted(min(constraints[i].First, constraints[i].Second) for i in times):
        if start in turns:
            continue
        turns[start], todo = 0, [start]
        while todo:
            at = todo.pop()
            for other, k in links.get(at, ()):
                if other not in turns:
                    turns[other] = turns[at] + k
                    todo.append(other)
                elif turns[other] != turns[at] + k:
                    return None
    return turns


def set_spacing(sketch, index, quantity):
    """True when constraint index is the spacing of a circular pattern and the pattern has its new spacing."""
    from . import holdstill as H
    from .. import geomkeep
    times = angles(sketch, index)
    if times is None or H._spare(sketch):
        return False
    before = sketch.Constraints
    dim, goal = before[index], H._kept_unit(before[index], quantity)
    first = min(dim.First, dim.Second)
    if type(sketch.Geometry[first]).__name__ != "LineSegment":
        return False
    center = sketch.getPoint(first, 1)
    turns = _turns(sketch, index, times, center)
    if turns is None:
        return False
    geometry, new, odd = geomkeep.read(sketch), geomkeep.read(sketch), H._odd(sketch)
    for g, k in turns.items():
        if k:
            new[g].transform(App.Placement(App.Vector(), App.Rotation(App.Vector(0, 0, 1), math.degrees(goal - dim.Value) * k),
                                           center).toMatrix())
    try:
        # all at once: setDatum solves after each
        sketch.Constraints = [H.altered(c, Value=float(goal * times[i])) if i in times else c for i, c in enumerate(before)]
        sketch.Geometry = new
        ok = sketch.solve() == 0 and H._took(sketch.Constraints[index], quantity) and H._sound(sketch, True, odd)
        # something else can be tied to a copy: then the solver moves a little, never as far as another shape
        ok = ok and not H._thrown(new, sketch.Geometry, 0.0) and not H._flat(sketch, geometry)
    except Exception as err:
        H._fw_log("fwsketch/patternturn.py:spacing", err)
        ok = False
    if not ok:
        sketch.Constraints = before
        H._give_back(sketch, [], geometry)
    return ok
