"""Rebuild a validated symmetric four-bore capsule as one editable FreeCAD sketch."""

from math import cos, isclose, sin

import FreeCAD as App
import Part
import Sketcher


def _vector(x, y):
    return App.Vector(x, y, 0)


def _driving(sketch, name, *definition):
    index = sketch.addConstraint(Sketcher.Constraint(*definition))
    sketch.renameConstraint(index, name)


def build_slot_bores(sketch, values):
    span, radius = values["D2"], values["D1"]/2
    half = span/2
    low_left, low_right = _vector(-half, -radius), _vector(half, -radius)
    high_left, high_right = _vector(-half, radius), _vector(half, radius)
    sketch.addGeometry([
        Part.LineSegment(low_left, low_right),
        Part.Arc(low_right, _vector(half+radius, 0), high_right),
        Part.LineSegment(high_right, high_left),
        Part.Arc(high_left, _vector(-half-radius, 0), low_left),
    ], False)
    sketch.addConstraint([
        *(Sketcher.Constraint("Tangent", index, 2, (index+1) % 4, 1) for index in range(4)),
        Sketcher.Constraint("Horizontal", 0),
        Sketcher.Constraint("Horizontal", 2),
        Sketcher.Constraint("Symmetric", 1, 3, 3, 3, -1, 1),
    ])
    _driving(sketch, "D1", "Diameter", 1, values["D1"])
    _driving(sketch, "D2", "Distance", 0, span)

    bore = values["BoreRadius"]
    offset, angle = values["BoreCenterOffset"], values["BoreCenterAngle"]
    x, y = half+offset*cos(angle), offset*sin(angle)
    right_top = _vector(x,y)
    arm = sketch.addGeometry(Part.LineSegment(_vector(half,0), right_top), True)
    first, lower_right, upper_left, lower_left = sketch.addGeometry([
        Part.Circle(center, App.Vector(0,0,1), bore)
        for center in (right_top,_vector(x,-y),_vector(-x,y),_vector(-x,-y))
    ], False)
    sketch.addConstraint([
        Sketcher.Constraint("Coincident", arm, 1, 1, 3),
        Sketcher.Constraint("Coincident", arm, 2, first, 3),
        Sketcher.Constraint("Symmetric", first, 3, lower_right, 3, -1),
        Sketcher.Constraint("Symmetric", first, 3, upper_left, 3, -2),
        Sketcher.Constraint("Symmetric", upper_left, 3, lower_left, 3, -1),
        *(Sketcher.Constraint("Equal", first, item) for item in (lower_right,upper_left,lower_left)),
    ])
    _driving(sketch, "BoreRadius", "Radius", first, bore)
    _driving(sketch, "BoreCenterOffset", "Distance", arm, offset)
    _driving(sketch, "BoreCenterAngle", "Angle", arm, angle)
    if "TrialInnerRadius" in values:
        outer = (first, lower_right, upper_left, lower_left)
        inner = values["TrialInnerRadius"]
        circles = sketch.addGeometry([
            Part.Circle(sketch.Geometry[index].Center, App.Vector(0,0,1), inner) for index in outer
        ], False)
        sketch.addConstraint([
            *(Sketcher.Constraint("Coincident", old, 3, new, 3) for old,new in zip(outer,circles,strict=True)),
            *(Sketcher.Constraint("Equal", circles[0], other) for other in circles[1:]),
        ])
        _driving(sketch, "TrialInnerRadius", "Radius", circles[0], inner)
    if "CenterBossRadius" in values:
        radius = values["CenterBossRadius"]
        circle = sketch.addGeometry(Part.Circle(_vector(0, 0), App.Vector(0,0,1), radius), False)
        sketch.addConstraint(Sketcher.Constraint("Coincident", circle, 3, -1, 1))
        _driving(sketch, "CenterBossRadius", "Radius", circle, radius)


def selected_slot_profile(sketch, bore, inner, annuli, center_radius=None, disk=False):
    capsule, outside, inside, center = [], [], [], []
    sketch.recompute()
    for index, wire in enumerate(sketch.Shape.Wires, 1):
        name = f"Wire{index}"
        edges = wire.Edges
        if len(edges) == 4 and wire.isClosed():
            capsule.append(name)
        elif len(edges) == 1 and wire.isClosed() and isinstance(edges[0].Curve, Part.Circle):
            curve = edges[0].Curve
            radius = curve.Radius
            if isclose(radius,bore,rel_tol=0,abs_tol=1e-8):
                outside.append(name)
            elif isclose(radius,inner,rel_tol=0,abs_tol=1e-8):
                inside.append(name)
            elif (center_radius is not None and isclose(radius, center_radius, rel_tol=0, abs_tol=1e-8) and
                    curve.Center.Length < 1e-8):
                center.append(name)
    center_count = int(center_radius is not None)
    if (len(capsule) != 1 or len(outside) != 4 or len(inside) != 4 or len(center) != center_count or
            len(sketch.Shape.Wires) != 9 + center_count):
        raise ValueError("The selected pad does not resolve to the measured closed capsule and four concentric pairs")
    # The first native Pad selects the exterior and its disk. Their union removes the common center boundary.
    handles = center if disk else outside + inside if annuli else capsule + outside
    return sketch, handles
