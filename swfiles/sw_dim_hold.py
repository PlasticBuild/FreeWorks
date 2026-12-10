# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change a sketch dimension the way SOLIDWORKS does: hold the end SOLIDWORKS holds. Off unless the preference
NativeSketchDimHold (Mod/FreeWorks) is set (post-0.5.0 trial).

In an under-defined sketch FreeCAD's solver spreads a dimension change over both ends (a 40 mm rectangle made 46 mm
grows 3 mm each way); SOLIDWORKS moves one end and keeps the other (featcap-08: the dimensioned line's start point
stayed, x -20..26). set_datum puts a temporary lock on the held point along the dimension's direction, sets the
value, and takes the lock off again, so the sketch's degrees of freedom are what they were. When the lock cannot be
added cleanly (the point is already held by the sketch's own constraints, or the dimension is not one this knows),
it is FreeCAD's plain setDatum.

Rule, from SOLIDWORKS's own edits (featcap-08 job 41 and featcap-09 job 42, chain 79), for a DistanceX, DistanceY or
Distance between the two ends of one line:
- a line joined to other sketch geometry (a rectangle side) keeps its START point: rectangles drawn from the lower-left
  corner grew right/up, the one drawn from the upper-right corner grew left (x 20 kept) and down (y 15 kept);
- a lone line keeps its end with the LOWER coordinate along the dimension: drawn right to left (10 -> -10) the start
  moved (16), drawn left to right (-12 -> 12) the end moved (18). (Both lone lines had their dimension text on the
  upper right, so "the end away from the text stays" fits as well; same result for these placements.)

For a hole's position, a DistanceX or DistanceY with a circle's centre at one end or both (featcap-11 job 44):
- ends mirrored about the sketch origin along the dimension (emax motor: holes at y -4.5 and 4.5, 9 -> 10 mm) move
  both, half each way: the lower end is locked half the change outward while the value is set;
- otherwise the end nearer the sketch origin along the dimension stays (raspberry pi: holes at x 3.5 and 61.5,
  58 -> 60 mm, the x 61.5 holes moved)."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeSketchDimHold", False)
    except Exception:
        return False


def held_point(sketch, index):
    """(geometry index, point position, axes to lock) SOLIDWORKS would keep when constraint `index` changes, or None
    when the rule does not cover it. Axes: (0,) for DistanceX, (1,) for DistanceY, (0, 1) for Distance."""
    try:
        c = sketch.Constraints[index]
    except Exception:
        return None
    axes = {"DistanceX": (0,), "DistanceY": (1,), "Distance": (0, 1)}.get(getattr(c, "Type", ""))
    if axes is None:
        return None
    ends = ((c.First, c.FirstPos), (c.Second, c.SecondPos))
    if axes != (0, 1) and all(g >= 0 and p in (1, 2, 3) for g, p in ends) and any(p == 3 for _, p in ends):
        return _held_centre(sketch, ends, axes[0])
    if any(g < 0 or p not in (1, 2) for g, p in ends):
        return None        # to the origin, an axis or a centre: not known yet
    try:
        at = [_xy(sketch.getPoint(*e)) for e in ends]
        line = _line_between(sketch, ends, at)
    except Exception:
        return None
    if line is None:
        return None        # no one line runs between the two points: not known yet
    start, end = _xy(sketch.getPoint(line, 1)), _xy(sketch.getPoint(line, 2))
    if _joined(sketch, line):
        keep = start
    else:
        order = (lambda p: p) if axes != (1,) else (lambda p: (p[1], p[0]))
        keep = start if order(start) <= order(end) else end
    i = 0 if _near(at[0], keep) else 1
    return ends[i][0], ends[i][1], axes


def _held_centre(sketch, ends, axis):
    """A hole position: ("mirror", ends, axis) when the ends are mirrored about the sketch origin along `axis`, else
    the end nearer the origin with its axis."""
    try:
        at = [_xy(sketch.getPoint(*e)) for e in ends]
    except Exception:
        return None
    a, b = at[0][axis], at[1][axis]
    if abs(a + b) <= 1e-7 and abs(at[0][1 - axis] - at[1][1 - axis]) <= 1e-7 and abs(a) > 1e-7:
        return "mirror", ends, axis
    if abs(abs(a) - abs(b)) <= 1e-7:
        return None        # as near as each other: not known
    i = 0 if abs(a) < abs(b) else 1
    return ends[i][0], ends[i][1], (axis,)


def _xy(p):
    return float(p.x), float(p.y)


def _near(a, b, tol=1e-7):
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def _line_between(sketch, ends, at):
    """The line SOLIDWORKS dimensioned: the constraint's own line when both points are its ends, else the one sketch
    line whose ends sit at the two points (a rectangle side when the import put the distance between corners of
    different sides). None when there is none, or more than one."""
    if ends[0][0] == ends[1][0]:
        return ends[0][0] if "LineSegment" in sketch.Geometry[ends[0][0]].TypeId else None
    found = []
    for g, geo in enumerate(sketch.Geometry):
        if "LineSegment" not in getattr(geo, "TypeId", ""):
            continue
        a, b = _xy(sketch.getPoint(g, 1)), _xy(sketch.getPoint(g, 2))
        if (_near(a, at[0]) and _near(b, at[1])) or (_near(a, at[1]) and _near(b, at[0])):
            found.append(g)
    return found[0] if len(found) == 1 else None


def _joined(sketch, geo):
    """True when an end of the line is coincident with other geometry (a side of a profile, not a lone line)."""
    for c in sketch.Constraints:
        if getattr(c, "Type", "") == "Coincident" and geo in (c.First, c.Second) and c.First != c.Second:
            return True
    return False


def set_datum(sketch, index, quantity, hold=None):
    """setDatum, holding the point SOLIDWORKS holds when the switch is on (hold=None reads the preference). Returns
    the held (geometry, position) or None when it was FreeCAD's plain setDatum."""
    if not (enabled() if hold is None else hold):
        sketch.setDatum(index, quantity)
        return None
    held = held_point(sketch, index)
    if held is None:
        sketch.setDatum(index, quantity)
        return None
    import Sketcher
    count = len(sketch.Constraints)
    added = []
    try:
        if held[0] == "mirror":
            # the lower end locked at its new place (half the change outward), so the other end takes the other half
            _, ends, axis = held
            at = [(sketch.getPoint(*e).x, sketch.getPoint(*e).y)[axis] for e in ends]
            i = 0 if at[0] < at[1] else 1
            geo, pos = ends[i]
            change = float(getattr(quantity, "Value", quantity)) - float(sketch.Constraints[index].Value)
            added.append(sketch.addConstraint(Sketcher.Constraint(
                "DistanceX" if axis == 0 else "DistanceY", geo, pos, at[i] - change / 2.)))
        else:
            geo, pos, axes = held
            point = sketch.getPoint(geo, pos)
            for axis in axes:
                added.append(sketch.addConstraint(Sketcher.Constraint(
                    "DistanceX" if axis == 0 else "DistanceY", geo, pos, (point.x, point.y)[axis])))
        if sketch.solve() != 0:
            raise ValueError("lock not clean")
    except Exception:
        _drop(sketch, count)
        sketch.setDatum(index, quantity)
        return None
    try:
        sketch.setDatum(index, quantity)
    finally:
        _drop(sketch, count)
        sketch.solve()
    return geo, pos


def _drop(sketch, count):
    """Delete the temporary locks (every constraint past the first `count`), last first."""
    for i in range(len(sketch.Constraints) - 1, count - 1, -1):
        sketch.delConstraint(i)
