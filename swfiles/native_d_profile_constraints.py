# SPDX-License-Identifier: LGPL-2.1-or-later
"""Two named sketch dimensions for the measured, vertical-chord D-profile Pad."""
from math import isclose, isfinite, sqrt

import FreeCAD as App
import Part
import Sketcher


def _points(radius, chord, bottom_y):
    if not all(isfinite(x) and x > 0 for x in (radius, chord)) or chord > 2 * radius:
        raise ValueError("The chord must be positive and fit inside the driving circle")
    half = chord / 2
    offset = sqrt((radius - half) * (radius + half))
    # Rationalized sagitta remains accurate as the arc becomes shallow.
    sagitta = half * (half / (radius + offset))
    return (App.Vector(0, bottom_y, 0), App.Vector(sagitta, bottom_y + half, 0),
            App.Vector(0, bottom_y + chord, 0))


def _same(a, b):
    return (a - b).Length <= 1e-7


def install(sketch, source, index):
    """Bind native segment handles and sketch frame. Return False for other profiles."""
    records = {kind: (name, index[seg], amount)
               for name, kind, seg, amount in source["native_d_profile_drivers"]}
    radius_name, arc, radius = records["Radius"]
    chord_name, line, chord = records["Distance"]
    ends = {frozenset((index[seg], pt) for seg, pt in pair)
            for pair in source["native_shared_endpoints"]}
    if ends != {frozenset(((line, pt), (arc, pt))) for pt in (1, 2)}:
        return False
    curves = sketch.Geometry
    if not isinstance(curves[line], Part.LineSegment) or not isinstance(curves[arc], Part.ArcOfCircle):
        return False
    lower = curves[line].StartPoint
    if not isclose(lower.y, -10., rel_tol=0, abs_tol=1e-7):
        return False
    # Only this native attachment frame and the right-hand minor/semicircular arc
    # have measured sketch motion. Other frames keep the ordinary sketch rebuild.
    if chord > 2 * radius:
        return False
    equal = chord == 2 * radius
    low, middle, high = _points(radius, chord, lower.y)
    curve = curves[arc]
    if not (_same(curves[line].StartPoint, low) and _same(curves[line].EndPoint, high)
            and _same(curve.StartPoint, low) and _same(curve.EndPoint, high)
            and _same(curve.value((curve.FirstParameter + curve.LastParameter) / 2), middle)
            and _same(curve.Axis, App.Vector(0, 0, 1))):
        return False

    def add(*args):
        return sketch.addConstraint(Sketcher.Constraint(*args))

    add("Coincident", line, 1, arc, 1)
    upper = add("Coincident", line, 2, arc, 2)
    add("Vertical", line)
    add("PointOnObject", line, 1, -2)
    add("DistanceY", line, 1, lower.y)
    # At a diameter the two upper-end coincident equations lose rank. The
    # arc end and centre each lie on the chord axis in this branch.
    sketch.setActive(upper, not equal)
    for endpoint in (2, 3):
        constraint = add("PointOnObject", arc, endpoint, -2)
        sketch.setActive(constraint, equal)
    length_id = add("Distance", line, 1, line, 2, chord)
    radius_id = add("Radius", arc, radius)
    sketch.renameConstraint(length_id, chord_name)
    sketch.renameConstraint(radius_id, radius_name)
    # Adding a PointOnObject briefly solves it even when disabled immediately
    # afterwards. Re-seed the chosen source branch after all nine rules exist.
    set_dimensions(sketch, radius, chord)
    from .native_d_profile_observer import mark
    mark(sketch)
    return True


def _slots(sketch):
    rows = sketch.Constraints
    if len(rows) != 9 or sketch.GeometryCount != 2:
        raise ValueError("The D-profile sketch constraints have changed")

    def one(kind, **args):
        indices = [i for i, c in enumerate(rows)
                   if c.Type == kind and all(getattr(c, key) == value for key, value in args.items())]
        if len(indices) != 1:
            raise ValueError("The D-profile sketch attachment is ambiguous")
        return indices[0]

    radial = one("Radius")
    length = one("Distance")
    arc, line = rows[radial].First, rows[length].First
    one("Distance", First=line, FirstPos=1, Second=line, SecondPos=2)
    one("Vertical", First=line)
    one("Coincident", First=line, FirstPos=1, Second=arc, SecondPos=1)
    one("PointOnObject", First=line, FirstPos=1, Second=-2)
    anchor = one("DistanceY", First=line, FirstPos=1)
    upper = one("Coincident", First=line, FirstPos=2, Second=arc, SecondPos=2)
    special = [one("PointOnObject", First=arc, FirstPos=pt, Second=-2) for pt in (2, 3)]
    selectors = [upper, *special]
    if (not rows[radial].Name or not rows[length].Name or
            any(not sketch.getDriving(i) for i in (radial, length, anchor)) or
            any(not c.IsActive for i,c in enumerate(rows) if i not in selectors) or
            any(rows[i].IsActive == rows[upper].IsActive for i in special)):
        raise ValueError("The D-profile driving constraints or attachment are inactive")
    if sketch.ExpressionEngine:
        raise ValueError("The D-profile dimensions are controlled by an expression")
    return line, arc, radial, length, selectors, sketch.getDatum(anchor).Value


def set_dimensions(sketch, radius_mm, chord_mm):
    """Apply both native sketch dimensions; callers own the document transaction/recompute."""
    from .native_d_profile_observer import editing

    with editing(sketch):
        _apply_dimensions(sketch, radius_mm, chord_mm)


def _apply_dimensions(sketch, radius_mm, chord_mm):
    line, arc, radial, length, selectors, lower_y = _slots(sketch)
    low, middle, high = _points(radius_mm, chord_mm, lower_y)
    # Prepare the new OCC primitive before touching the document.
    target = Part.ArcOfCircle(low, middle, high)
    old = sketch.Geometry
    old_values = [sketch.getDatum(i) for i in (radial, length)]
    ids = [sketch.getGeometryId(i) for i in (line, arc)]
    active = [sketch.Constraints[i].IsActive for i in selectors]
    dimensions = (radial, length)
    modified = (*dimensions, *selectors)

    def apply(curves, values, selection):
        for i in modified:
            sketch.setActive(i, False)
        sketch.Geometry = curves
        for i, value in zip(dimensions, values):
            sketch.setDatum(i, value)
        for i, flag in zip(selectors, selection):
            sketch.setActive(i, flag)
        for i in dimensions:
            sketch.setActive(i, True)
        if sketch.solve() != 0 or not sketch.FullyConstrained:
            raise ValueError("The D-profile solver could not apply these dimensions")

    # Modify copies carrying the existing GeometryExtension IDs. Followers referencing
    # Edge1/Edge2 consequently retain their exact geometry identities on both branches.
    updated = sketch.Geometry
    updated[line].StartPoint, updated[line].EndPoint = low, high
    curve = updated[arc]
    curve.Radius, curve.Center, curve.AngleXU = radius_mm, target.Center, target.AngleXU
    curve.setParameterRange(target.FirstParameter, target.LastParameter)
    values = [App.Units.Quantity(v, App.Units.Length) for v in (radius_mm, chord_mm)]
    equal = chord_mm == 2 * radius_mm
    try:
        apply(updated, values, (not equal, equal, equal))
        measured = sketch.Geometry
        segment, circle = measured[line], measured[arc]
        if (ids != [sketch.getGeometryId(i) for i in (line, arc)]
                or not _same(segment.StartPoint, low) or not _same(segment.EndPoint, high)
                or not _same(circle.StartPoint, low) or not _same(circle.EndPoint, high)
                or not _same(circle.Center, target.Center)
                or not _same(circle.value((circle.FirstParameter + circle.LastParameter) / 2), middle)
                or not isclose(circle.Radius, radius_mm, rel_tol=0, abs_tol=1e-7)):
            raise ValueError("The solved sketch diverged from the requested D-profile")
    except Exception:
        apply(old, old_values, active)
        raise

