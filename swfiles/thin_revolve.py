# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild a SOLIDWORKS thin boss revolve as an editable Revolve with Thin Feature on.

Everything comes from the file (sldtree.thin_revolve): the axis, the way it turns, both thicknesses and the side
each one lies on. The stored solid is not asked which side is which, since equal thicknesses fit both ways round.
The result is checked against those same points; anything else raises, and the feature is reported as not rebuilt."""
from __future__ import annotations

import math
import sys

import FreeCAD as App
import Part

_TOLERANCE = 1e-6


def _centerline(sketch, axis):
    """("Axis<k>", True when the sketch line runs against the stored direction) of the one line that is the axis."""
    placement = sketch.getGlobalPlacement()
    origin, direction = App.Vector(*axis["origin"]), App.Vector(*axis["direction"])
    end = origin + direction * axis["length_mm"]
    lines = [g for i, g in enumerate(sketch.Geometry) if sketch.getConstruction(i) and isinstance(g, Part.LineSegment)]
    found = []
    for number, line in enumerate(lines):
        here, there = placement.multVec(line.StartPoint), placement.multVec(line.EndPoint)
        for first, last, against in ((here, there, False), (there, here, True)):
            if first.distanceToPoint(origin) < _TOLERANCE and last.distanceToPoint(end) < _TOLERANCE:
                found.append(("Axis%d" % number, against))
    if len(found) != 1:
        raise ValueError("the stored axis is not one construction line of the sketch")
    return found[0]


def _profile_wire(sketch):
    edges = [g.toShape() for i, g in enumerate(sketch.Geometry)
             if not sketch.getConstruction(i) and not isinstance(g, Part.Point)]
    if len(edges) != 1 or not isinstance(edges[0].Curve, Part.Line):
        raise ValueError("the thin revolve is not made from one line")
    return Part.Wire(edges)


def _first_on_right(sketch, wire, walls, points):
    """The Reverse setting that puts the first thickness on the side the file draws it."""
    from swstyle.contours import thin_faces
    inverse = sketch.getGlobalPlacement().inverse()
    drawn = [[inverse.multVec(App.Vector(*p)) for p in pair] for pair in points]
    if any(abs(p.z) > _TOLERANCE for pair in drawn for p in pair) \
            or any(abs((b - a).Length - wall) > _TOLERANCE for (a, b), wall in zip(drawn, walls, strict=True)) \
            or wire.distToShape(Part.Vertex(drawn[0][0]))[0] > _TOLERANCE:
        raise ValueError("the thicknesses are not drawn from the profile in its sketch plane")
    fits = []
    for right in (False, True):
        face = Part.makeCompound(thin_faces([wire], "Two-Direction", walls[0], walls[1], right))
        # each wall reaches exactly as far as its own thickness: 1 % inside is in it, 1 % outside is not
        if all(face.distToShape(Part.Vertex(a + (b - a) * 0.99))[0] < _TOLERANCE
               and face.distToShape(Part.Vertex(a + (b - a) * 1.01))[0] > 0.005 * (b - a).Length for a, b in drawn):
            fits.append(right)
    if len(fits) == 2 and abs(walls[0] - walls[1]) <= _TOLERANCE:
        # equal walls look the same both ways round: ask with the first wall alone
        fits = [right for right in fits if Part.makeCompound(thin_faces([wire], "One-Direction", walls[0], walls[0], right))
                .distToShape(Part.Vertex(drawn[0][0] + (drawn[0][1] - drawn[0][0]) * 0.5))[0] < _TOLERANCE]
    if len(fits) != 1:
        raise ValueError("the thicknesses do not fit one side of the profile each")
    return fits[0]


def _check(shape, axis, thin, reverse):
    """Turned about the axis the way the file says, both walls are full from the sketch plane to the angle."""
    if shape.isNull() or not shape.isValid() or len(shape.Solids) != 1:
        raise ValueError("the thin revolve is not one valid solid")
    origin, direction = App.Vector(*axis["origin"]), App.Vector(*axis["direction"])
    angle = math.degrees(thin["angle"]) * (-1 if reverse else 1)

    def inside(point, share):
        turn = App.Rotation(direction, angle * share)
        return shape.isInside(origin + turn.multVec(point - origin), _TOLERANCE, False)

    for here, there in thin["wall_points"]:
        here, there = App.Vector(*here), App.Vector(*there)
        near, past = here + (there - here) * 0.99, here + (there - here) * 1.01
        if not (inside(near, 0.01) and inside(near, 0.5) and inside(near, 0.99)) or inside(past, 0.5):
            raise ValueError("the thin revolve does not have the walls the file draws")
        if abs(angle) < 359.0 and (inside(near, -0.01 * min(1.0, 360.0 / abs(angle) - 1.0))
                                   or inside(near, 1.0 + 0.01 * min(1.0, 360.0 / abs(angle) - 1.0))):
            raise ValueError("the thin revolve does not end where the file ends it")


def _not_new(obj):
    """The panel treats a revolve added in the last five seconds as one the user has just started: it empties the axis
    box and waits for a pick. This one has its axis, however soon it is opened."""
    panel = sys.modules.get("swstyle.revolvepm")
    if panel is not None:
        panel._made.pop(obj.Document.Name + "." + obj.Name, None)


def build(rebuilder, f):
    from swstyle import contours

    thin, axis = f["thin_revolve"], f["revolution_axis"]
    before, tip = set(o.Name for o in rebuilder.doc.Objects), rebuilder.body.Tip
    try:
        sketch = rebuilder.made.get(axis["profile"])
        if sketch is None or sketch.TypeId != "Sketcher::SketchObject":
            raise ValueError("no sketch")
        reference, against = _centerline(sketch, axis)
        right = _first_on_right(sketch, _profile_wire(sketch), thin["walls"], thin["wall_points"])
        obj = rebuilder.body.newObject("PartDesign::Revolution", "Feature")
        obj.Label = f["name"]
        obj.Profile = (sketch, [])
        obj.ReferenceAxis = (sketch, [reference])
        obj.Angle = min(math.degrees(thin["angle"]), 360.0)
        obj.Reversed = bool(f.get("reverse")) != against
        obj.Refine = True
        helper = contours.set_options(obj, Thin=True, ThinType="Two-Direction", ThinT1=thin["walls"][0],
                                      ThinT2=thin["walls"][1], ThinReverse=right, CapEnds=False, AutoFillet=False)
        if not helper or contours.helper_of(obj) != helper or contours.sketch_of(obj) != sketch \
                or not rebuilder.recompute_ok(obj) or rebuilder.body.Tip != obj:
            raise ValueError("the thin revolve did not build")
        shape = obj.AddSubShape.copy()                 # kept in the feature's own placement
        shape.Placement = obj.Placement.multiply(shape.Placement)
        _check(shape, axis, thin, bool(f.get("reverse")))
    except Exception as exc:
        rebuilder._drop_new(before, tip)
        rebuilder.note(f["name"], "not rebuilt", kind="revolve thin", error=str(exc)[:200])
        return
    _not_new(obj)
    sketch.Visibility = helper.Visibility = False
    rebuilder.made[f["name"]] = obj
    rebuilder.note(f["name"], "rebuilt", kind="revolve thin", wall=thin["walls"][0], wall2=thin["walls"][1],
                   mismatch=rebuilder.pct(rebuilder.mismatch(rebuilder.tip_shape())))
