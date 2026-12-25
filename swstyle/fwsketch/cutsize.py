# SPDX-License-Identifier: LGPL-2.1-or-later
"""A new size for a Sketch Fillet or a Sketch Chamfer cuts more or less off the same corner: the lines and arcs it lies
between stay where they are, as in SolidWorks, and so does everything else. FreeCAD's solver spreads the change over all
that is free, so in a sketch that is not fully defined other corners moved too (up to 4 mm for a fillet of 3 mm).

shape(...) gives the sketch's geometry with the corner cut to the new size. Set after the new value and solved, it holds
already, so the solver has nothing to move (holdstill._try_cut)."""
import math

import FreeCAD as App

LINE, ARC, CIRCLE, POINT = "LineSegment", "ArcOfCircle", "Circle", "Point"
NONE = -2000


def _kind(geometry):
    return type(geometry).__name__


def _flat(p):
    return App.Vector(p.x, p.y, 0)


class _Cut(Exception):
    """This size is not one of a plain fillet or chamfer."""


def _ties(constraints):
    """{(curve, end): [(curve, end, mirror line or None), ...]}: the points that are one, and mirror images."""
    out = {}
    for c in constraints:
        a, b = (c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))
        axis = None
        if c.Type == "Symmetric" and a[1] and b[1] and c.Third not in (None, NONE) and not int(c.ThirdPos):
            axis = c.Third
        elif c.Type not in ("Coincident", "Tangent", "Perpendicular") or not (a[1] and b[1]) or b[0] in (None, NONE) \
                or c.Third not in (None, NONE):
            continue
        out.setdefault(a, []).append((*b, axis))
        out.setdefault(b, []).append((*a, axis))
    return out


def _mirrored(sketch, p, axis):
    a, b = _flat(sketch.getPoint(axis, 1)), _flat(sketch.getPoint(axis, 2))
    if axis in (-1, -2):            # the sketch's own axes
        a, b = App.Vector(), App.Vector(1, 0, 0) if axis == -1 else App.Vector(0, 1, 0)
    u = b - a
    if u.Length < 1e-9:
        raise _Cut
    u.normalize()
    d = p - a
    return a + u * (2 * d.dot(u)) - d


def _spread(sketch, geometry, ties, moves):
    """The new places passed on to every point that is the same one, or its mirror image."""
    todo = list(moves)
    while todo:
        at = todo.pop()
        for g, pos, axis in ties.get(at, ()):
            if g < 0:
                raise _Cut          # a point of the origin or of the part: it can't follow
            p = moves[at] if axis is None else _mirrored(sketch, moves[at], axis)
            if (g, pos) not in moves:
                moves[(g, pos)] = p
                todo.append((g, pos))
            elif (moves[(g, pos)] - p).Length > 1e-6:
                raise _Cut


def _beside(constraints, geometry, arc):
    """[(curve, end)] the arc is tangent to at its start and at its end."""
    found = {}
    for c in constraints:
        if c.Type != "Tangent" or c.Third not in (None, NONE) or c.Second in (None, NONE):
            continue
        for g, pos, other, end in ((c.First, int(c.FirstPos), c.Second, int(c.SecondPos)),
                                   (c.Second, int(c.SecondPos), c.First, int(c.FirstPos))):
            if g == arc and pos in (1, 2) and end in (1, 2) and other >= 0 and _kind(geometry[other]) in (LINE, ARC):
                found[pos] = (other, end)
    if len(found) != 2 or found[1][0] == found[2][0]:
        raise _Cut
    return [found[1], found[2]]


def _path(curve, centre, radius):
    """Where the centre of an arc with this radius lies when it is tangent to the curve on the side it is on now:
    ("line", normal, distance) or ("circle", centre, radius)."""
    if _kind(curve) == LINE:
        a, u = _flat(curve.StartPoint), _flat(curve.EndPoint - curve.StartPoint)
        if u.Length < 1e-9:
            raise _Cut
        u.normalize()
        n = App.Vector(-u.y, u.x, 0)
        if (centre - a).dot(n) < 0:
            n = n * -1.0
        return "line", n, a.dot(n) + radius
    k = _flat(curve.Location)
    r = curve.Radius + radius if (centre - k).Length > curve.Radius else curve.Radius - radius
    if r < 1e-6:
        raise _Cut
    return "circle", k, r


def _meet(one, two, near):
    """The point on both, the one nearest to near."""
    if one[0] == "circle" and two[0] == "line":
        one, two = two, one
    if two[0] == "line":
        n, m = one[1], two[1]
        det = n.x * m.y - n.y * m.x
        if abs(det) < 1e-6:
            raise _Cut              # parallel, as in a slot: there the radius is the width
        return App.Vector((one[2] * m.y - two[2] * n.y) / det, (n.x * two[2] - m.x * one[2]) / det, 0)
    if one[0] == "line":
        n, k, r = one[1], two[1], two[2]
        foot = k + n * (one[2] - k.dot(n))
        h = r * r - (foot - k).Length ** 2
        along = App.Vector(-n.y, n.x, 0)
    else:
        k, r = one[1], one[2]
        d = two[1] - k
        if d.Length < 1e-6:
            raise _Cut
        x = (d.Length ** 2 + r * r - two[2] ** 2) / (2 * d.Length)
        d.normalize()
        foot, h, along = k + d * x, r * r - x * x, App.Vector(-d.y, d.x, 0)
    if h < 0:
        raise _Cut                  # too large for this corner
    return min((foot + along * math.sqrt(h), foot - along * math.sqrt(h)), key=lambda p: (p - near).Length)


def _touch(curve, centre, radius):
    """Where an arc round centre touches the curve."""
    if _kind(curve) == LINE:
        a, u = _flat(curve.StartPoint), _flat(curve.EndPoint - curve.StartPoint)
        u.normalize()
        return a + u * (centre - a).dot(u)
    k = _flat(curve.Location)
    d = centre - k
    d.normalize()
    return k + d * curve.Radius


def _fillet_moves(sketch, constraints, geometry, arc, radius):
    """The new places of the ends and the centre of this fillet and of those that are Equal to it."""
    arcs = [arc]
    for g in arcs:                                  # grows while it is read
        for c in constraints:
            if c.Type == "Equal" and g in (c.First, c.Second):
                other = c.Second if c.First == g else c.First
                if other < 0 or _kind(geometry[other]) != ARC:
                    raise _Cut
                if other not in arcs:
                    arcs.append(other)
    moves = {}
    for g in arcs:
        sides, centre = _beside(constraints, geometry, g), _flat(geometry[g].Location)
        if any(s[0] in arcs for s in sides):
            raise _Cut
        new = _meet(*[_path(geometry[s[0]], centre, radius) for s in sides], centre)
        moves[(g, 3)] = new
        for pos, side in zip((1, 2), sides):
            moves[(g, pos)] = moves[side] = _touch(geometry[side[0]], new, radius)
    return moves


def _chamfer_moves(sketch, constraints, geometry, indices, value, ties):
    """The new ends of the lines a chamfer is between: each at its distance from the corner that was cut off. With a
    distance and an angle the other line's end goes along."""
    moves = {}
    for i in indices:
        c = constraints[i]
        corner, line, pos = c.First, c.Second, int(c.SecondPos)
        if c.Type != "Distance" or corner < 0 or line is None or line < 0 or _kind(geometry[corner]) != POINT \
                or _kind(geometry[line]) != LINE or pos not in (1, 2):
            raise _Cut
        if not any(k.Type == "PointOnObject" and k.First == corner and k.Second == line for k in constraints):
            raise _Cut
        p, end = _flat(sketch.getPoint(corner, 1)), _flat(sketch.getPoint(line, pos))
        if (end - p).Length < 1e-6:
            raise _Cut
        moves[(line, pos)] = p + (end - p) * (value / (end - p).Length)
        if len(indices) > 1:
            continue
        for g, q, axis in ties.get((line, pos), ()):
            if axis is None and g >= 0 and _kind(geometry[g]) == LINE and q in (1, 2) and any(
                    k.Type == "Angle" and g in (k.First, k.Second) and line in (k.First, k.Second) for k in constraints):
                far = _flat(sketch.getPoint(g, 3 - q))
                moves[(g, 3 - q)] = p + (far - p) * (value / (end - p).Length)
    return moves


def _around(centre, p):
    return math.atan2(p.y - centre.y, p.x - centre.x)


def _place(geometry, moves):
    """The curves with their points at the new places."""
    for g in {at[0] for at in moves}:
        curve, kind = geometry[g], _kind(geometry[g])
        new = {pos: moves[(g, pos)] for pos in (1, 2, 3) if (g, pos) in moves}
        if kind == LINE:
            a, b = new.get(1, _flat(curve.StartPoint)), new.get(2, _flat(curve.EndPoint))
            was = _flat(curve.EndPoint - curve.StartPoint)
            if 3 in new or (b - a).Length < 1e-4 or (b - a).dot(was) <= 0:
                raise _Cut          # nothing would be left of the line
            curve.StartPoint, curve.EndPoint = a, b
        elif kind == POINT:
            curve.X, curve.Y = new[1].x, new[1].y
        elif kind == CIRCLE:
            curve.Location = new[3]
        elif kind == ARC:
            if 3 in new and not (1 in new and 2 in new):
                raise _Cut
            centre = new.get(3, _flat(curve.Location))
            a, b = new.get(1, _flat(curve.StartPoint)), new.get(2, _flat(curve.EndPoint))
            radius, span = (a - centre).Length, curve.LastParameter - curve.FirstParameter
            if radius < 1e-6 or abs((b - centre).Length - radius) > 1e-6:
                raise _Cut
            # an arc counts its angles from its own zero, which is not always at the right
            zero = _around(_flat(curve.Location), curve.StartPoint) - curve.FirstParameter
            first = _around(centre, a) - zero
            turn = (_around(centre, b) - zero - first) % (2 * math.pi)
            if turn < 1e-6 or abs(turn - span) > math.pi:
                raise _Cut
            curve.Location, curve.Radius = centre, radius
            curve.setParameterRange(first, first + turn)
        else:
            raise _Cut


def shape(sketch, index, value, followers=()):
    """The sketch's geometry with the fillet or chamfer of dimension index at its new value (mm), all else as it is;
    None when the dimension is not the size of a plain fillet or chamfer, or when there is no room for it.
    followers: the hidden dimensions that get the same value."""
    from .. import geomkeep
    constraints = sketch.Constraints
    c = constraints[index]
    if value <= 1e-6 or c.First is None or c.First < 0:
        return None
    try:
        geometry = geomkeep.read(sketch)
        ties = _ties(constraints)
        if c.Type in ("Radius", "Diameter") and _kind(geometry[c.First]) == ARC:
            moves = _fillet_moves(sketch, constraints, geometry, c.First, value * (0.5 if c.Type == "Diameter" else 1.0))
        elif c.Type == "Distance":
            moves = _chamfer_moves(sketch, constraints, geometry, (index, *followers), value, ties)
        else:
            return None
        _spread(sketch, geometry, ties, moves)
        _place(geometry, moves)
        return geometry
    except _Cut:
        return None


def offset_shape(sketch, index, value, followers, bases):
    """The sketch's geometry with the offset of dimension index at its new distance (mm), what it was made from as it is.
    None when it isn't as Offset Entities draws it. FreeCAD's error for a size that can't be (invalid.value_error) when
    there is no room for it: the solver would put a piece on the wrong side, or move what the offset was made from."""
    from .. import geomkeep, offsetentities
    constraints = sketch.Constraints
    c = constraints[index]
    if value <= 1e-6 or c.Type not in ("Distance", "DistanceX", "DistanceY"):
        return None
    try:
        geometry = geomkeep.read(sketch)
        pairs = [(constraints[i].First, constraints[i].Second) for i in (index, *followers)]
        first = min(max(p) for p in pairs)
        made = [min(p) for p in pairs]
        drawn = [g for g in range(first, len(geometry)) if _kind(geometry[g]) in (LINE, ARC)]
        for some in (list(dict.fromkeys(made + list(bases))), list(dict.fromkeys(made))):
            moves = offsetentities.moves_to(sketch, value, abs(c.Value), some, drawn, max(pairs[0]))
            if moves == {}:
                raise ValueError("Invalid constraint index: %d" % index)
            if moves:
                _spread(sketch, geometry, _ties(constraints), moves)
                _place(geometry, moves)
                return geometry
    except _Cut:
        pass
    return None
