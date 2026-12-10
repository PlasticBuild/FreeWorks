# SPDX-License-Identifier: LGPL-2.1-or-later
"""Analytic dimensions and native curve order for the ISO rounded-tube profiles."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Tube:
    width: float
    height: float
    radius: float
    thickness: float

    def quarter(self):
        return self.width / 2 - self.radius, self.height / 2 - self.radius

    def curves(self):
        x, y = self.quarter()
        ro = self.radius
        ri = ro - self.thickness

        def arc(sx, sy, radius, first_vertical):
            centre = (sx * x, sy * y)
            vertical = (sx * (x + radius), sy * y)
            horizontal = (sx * x, sy * (y + radius))
            return (centre, vertical, horizontal, radius) if first_vertical else (centre, horizontal, vertical, radius)

        def lines(radius):
            xr, yr = x + radius, y + radius
            return (
                ((-x, -yr), (x, -yr)), ((-xr, -y), (-xr, y)),
                ((x, yr), (-x, yr)), ((xr, y), (xr, -y)),
            )

        arcs = (
            arc(1, 1, ro, True), arc(1, -1, ro, False),
            arc(-1, -1, ro, True), arc(-1, 1, ro, False),
            arc(-1, 1, ri, False), arc(1, 1, ri, True),
            arc(1, -1, ri, False), arc(-1, -1, ri, True),
        )
        return arcs, lines(ri) + lines(ro)


DRIVERS = {"V_leg": 30, "H_leg": 31, "D1": 34, "Thickness": 35}


def constraint_specs(section, square):
    for line in range(8, 16):
        yield ("Horizontal" if line % 2 == 0 else "Vertical", line), "", ""
    joints = (
        ((15, 1), (14, 1)), ((12, 2), (15, 2)), ((13, 1), (12, 1)), ((14, 2), (13, 2)),
        ((10, 2), (9, 2)), ((11, 1), (10, 1)), ((8, 2), (11, 2)), ((9, 1), (8, 1)),
    )
    for arc, neighbours in enumerate(joints):
        for end, (line, line_end) in enumerate(neighbours, 1):
            yield ("Tangent", arc, end, line, line_end), "", ""
    for primary in (0, 4):
        for arc in range(primary + 1, primary + 4):
            yield ("Equal", primary, arc), "", ""
    width_name = "V_leg" if square else "H_leg"
    yield ("DistanceY", 12, 1, 14, 1, section.height), "V_leg", ""
    yield (("DistanceX", 13, 1, 15, 1, section.width), "" if square else "H_leg",
           ".Constraints.V_leg" if square else "")
    yield ("DistanceY", 14, 1, section.height / 2), "", ".Constraints.V_leg / 2"
    yield ("DistanceX", 15, 1, section.width / 2), "", f".Constraints.{width_name} / 2"
    yield ("Radius", 0, section.radius), "D1", ""
    yield ("DistanceX", 11, 1, 15, 1, section.thickness), "Thickness", ""
    yield ("DistanceX", 13, 1, 9, 1, section.thickness), "", ".Constraints.Thickness"
    yield ("DistanceY", 10, 1, 14, 1, section.thickness), "", ".Constraints.Thickness"
    yield ("DistanceY", 12, 1, 8, 1, section.thickness), "", ".Constraints.Thickness"
    yield ("Radius", 4, section.radius - section.thickness), "", ".Constraints.D1 - .Constraints.Thickness"


def vector(app, xy):
    return app.Vector(*xy, 0)


def arc_midpoint(app, curve):
    centre, start, end, radius = curve
    c, a, b = (vector(app, xy) for xy in (centre, start, end))
    chord = a + b - 2 * c
    return c + chord * (radius / chord.Length)


def add_geometry(sketch, section, square):
    import FreeCAD as App
    import Part
    import Sketcher

    arcs, lines = section.curves()
    for arc in arcs:
        _, start, end, _ = arc
        sketch.addGeometry(Part.Arc(vector(App, start), arc_midpoint(App, arc), vector(App, end)), False)
    for start, end in lines:
        sketch.addGeometry(Part.LineSegment(vector(App, start), vector(App, end)), False)
    specs = tuple(constraint_specs(section, square))
    sketch.addConstraint([Sketcher.Constraint(*args) for args, _, _ in specs])
    for index, (_, name, expression) in enumerate(specs):
        if name:
            sketch.renameConstraint(index, name)
        if expression:
            sketch.setExpression(f"Constraints[{index}]", expression)


def validate_sketch(sketch, section, square):
    import FreeCAD as App
    from .iso_pipe_profile import require

    specs = tuple(constraint_specs(section, square))
    expected_expressions = {f"Constraints[{i}]": expr for i, (_, _, expr) in enumerate(specs) if expr}
    require(dict(sketch.ExpressionEngine) == expected_expressions and not sketch.ExternalGeometry,
            "Keep the tube's built-in dimensions and relationships")
    require(len(sketch.Constraints) == len(specs), "The original tube constraint list changed")
    for i, (actual, (args, name, _)) in enumerate(zip(sketch.Constraints, specs, strict=True)):
        kind, first, *fields = args
        if kind == "Tangent" or kind in ("DistanceX", "DistanceY") and len(fields) == 4:
            positions = tuple(fields[:3])
        elif kind == "Equal":
            positions = (0, fields[0], 0)
        elif kind in ("DistanceX", "DistanceY"):
            positions = (fields[0], -2000, 0)
        else:
            positions = (0, -2000, 0)
        require((actual.Type, actual.First, actual.FirstPos, actual.Second, actual.SecondPos)
                == (kind, first, *positions) and actual.Name == name and actual.Third == -2000
                and actual.ThirdPos == 0,
                "The original tube constraint graph changed")
        if kind in ("DistanceX", "DistanceY", "Radius"):
            require(sketch.getDriving(i), "Keep the tube dimensions driving")
    require(sketch.solve() == 0 and sketch.FullyConstrained, "The native tube sketch must solve")
    edits = sketch.Geometry
    require(tuple(curve.TypeId for curve in edits) == ("Part::GeomArcOfCircle",) * 8 + ("Part::GeomLineSegment",) * 8
            and all(not sketch.getConstruction(i) for i in range(16)), "Keep both native rounded tube loops")
    arcs, lines = section.curves()
    for i, (centre, start, end, radius) in enumerate(arcs):
        model = edits[i]
        mid = model.value((model.FirstParameter + model.LastParameter) / 2)
        require((model.Center - vector(App, centre)).Length < 1e-7 and abs(model.Radius - radius) < 1e-7
                and (mid - arc_midpoint(App, arcs[i])).Length < 1e-7
                and (sketch.getPoint(i, 1) - vector(App, start)).Length < 1e-7
                and (sketch.getPoint(i, 2) - vector(App, end)).Length < 1e-7,
                "The tube arc no longer matches the driving dimensions")
    for i, (start, end) in enumerate(lines, 8):
        require((sketch.getPoint(i, 1) - vector(App, start)).Length < 1e-7
                and (sketch.getPoint(i, 2) - vector(App, end)).Length < 1e-7,
                "The tube edge no longer matches the driving dimensions")
    shape = sketch.Shape
    require(shape.isValid() and len(shape.Edges) == 16 and len(shape.Wires) == 2
            and all(wire.isClosed() for wire in shape.Wires), "The tube must have two valid closed loops")
