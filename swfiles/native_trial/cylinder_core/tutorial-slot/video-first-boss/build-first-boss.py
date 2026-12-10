"""Build and verify the first-boss checkpoint for SOLIDWORKS Exercise #18."""

from argparse import ArgumentParser
from dataclasses import dataclass
from math import cos, isclose, pi, radians, sin
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import FreeCAD as App
import Part
import Sketcher


HERE = Path(__file__).resolve().parent
DEFAULT_OUTPUT = HERE / "Exercise-18-First-Boss.FCStd"


@dataclass(frozen=True)
class Dimensions:
    span: float
    radius: float
    bore: float
    offset: float
    angle: float
    depth: float

    def centers(self):
        angle = radians(self.angle)
        x = self.span / 2 + self.offset * cos(angle)
        y = self.offset * sin(angle)
        return ((x, y), (x, -y), (-x, y), (-x, -y))

    def dimensions(self):
        return (("CenterSpan", self.span, "mm"), ("SlotRadius", self.radius, "mm"),
                ("BoreRadius", self.bore, "mm"), ("BoreCenterOffset", self.offset, "mm"),
                ("BoreCenterAngle", self.angle, "deg"))


CHECKPOINT = Dimensions(100, 38, 10, 25, 55, 15)
EDITED = Dimensions(116, 41, 9, 26, 50, 17)


def v(x, y):
    return App.Vector(x, y, 0)


def _constraint(sketch, name, *definition):
    index = sketch.addConstraint(Sketcher.Constraint(*definition))
    sketch.renameConstraint(index, name)


def _outer_slot(sketch, dimensions):
    half, radius = dimensions.span / 2, dimensions.radius
    low_left, low_right = v(-half, -radius), v(half, -radius)
    high_left, high_right = v(-half, radius), v(half, radius)
    sketch.addGeometry([
        Part.LineSegment(low_left, low_right),
        Part.Arc(low_right, v(half + radius, 0), high_right),
        Part.LineSegment(high_right, high_left),
        Part.Arc(high_left, v(-half - radius, 0), low_left),
    ], False)
    sketch.addConstraint([
        Sketcher.Constraint("Tangent", index, 2, (index + 1) % 4, 1) for index in range(4)
    ] + [
        Sketcher.Constraint("Horizontal", 0),
        Sketcher.Constraint("Horizontal", 2),
        Sketcher.Constraint("Symmetric", 1, 3, 3, 3, -1, 1),
    ])
    _constraint(sketch, "CenterSpan", "Distance", 0, dimensions.span)
    _constraint(sketch, "SlotRadius", "Radius", 1, radius)


def _mirrored_bores(sketch, dimensions):
    points = [v(x, y) for x, y in dimensions.centers()]
    arm = sketch.addGeometry(Part.LineSegment(v(dimensions.span / 2, 0), points[0]), True)
    holes = sketch.addGeometry([Part.Circle(point, App.Vector(0, 0, 1), dimensions.bore) for point in points], False)
    first, lower_right, upper_left, lower_left = holes
    sketch.addConstraint([
        Sketcher.Constraint("Coincident", arm, 1, 1, 3),
        Sketcher.Constraint("Coincident", arm, 2, first, 3),
        Sketcher.Constraint("Symmetric", first, 3, lower_right, 3, -1),
        Sketcher.Constraint("Symmetric", first, 3, upper_left, 3, -2),
        Sketcher.Constraint("Symmetric", upper_left, 3, lower_left, 3, -1),
        *(Sketcher.Constraint("Equal", first, hole) for hole in holes[1:]),
    ])
    _constraint(sketch, "BoreRadius", "Radius", first, dimensions.bore)
    _constraint(sketch, "BoreCenterOffset", "Distance", arm, dimensions.offset)
    _constraint(sketch, "BoreCenterAngle", "Angle", arm, radians(dimensions.angle))


def create():
    doc = App.newDocument("Exercise18FirstBoss")
    doc.Label = "Exercise 18 — First Boss"
    body = doc.addObject("PartDesign::Body", "Body")
    sketch = body.newObject("Sketcher::SketchObject", "Sketch1")
    sketch.Label = "Sketch1 (slot and four bores)"
    _outer_slot(sketch, CHECKPOINT)
    _mirrored_bores(sketch, CHECKPOINT)
    pad = body.newObject("PartDesign::Pad", "BossExtrude1")
    pad.Label = "Boss-Extrude1 (blind)"
    pad.Profile = sketch
    pad.Length = CHECKPOINT.depth
    body.Tip = pad
    sketch.Visibility = False
    doc.recompute()
    return doc


def near(actual, expected):
    return isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-8)


def _named(sketch):
    return {dimension.Name: index for index, dimension in enumerate(sketch.Constraints) if dimension.Name}


def validate(doc, dimensions):
    sketch, pad = doc.Sketch1, doc.BossExtrude1
    assert sketch.TypeId == "Sketcher::SketchObject" and sketch.FullyConstrained, sketch.State
    assert sketch.GeometryCount == 9 and sketch.getConstruction(4)
    assert doc.Body.Tip == pad and pad.Profile[0] == sketch
    assert pad.TypeId == "PartDesign::Pad" and pad.Type == "Length" and near(pad.Length.Value, dimensions.depth)
    names = _named(sketch)
    assert set(names) == {name for name, _, _ in dimensions.dimensions()}
    for name, value, unit in dimensions.dimensions():
        index = names[name]
        actual = sketch.Constraints[index].Value
        assert sketch.getDriving(index) and near(actual, radians(value) if unit == "deg" else value), (name, actual)

    for geo, center in zip(sketch.Geometry[5:], dimensions.centers(), strict=True):
        assert type(geo) is Part.Circle and near(geo.Radius, dimensions.bore)
        assert (geo.Center - v(*center)).Length <= 1e-8
    for index in (1, 3):
        assert type(sketch.Geometry[index]) is Part.ArcOfCircle and near(sketch.Geometry[index].Radius, dimensions.radius)

    shape = pad.Shape
    assert shape.isValid() and len(shape.Solids) == 1 and shape.Solids[0].isClosed()
    assert len(shape.Faces) == 10, len(shape.Faces)
    flat_faces = [face for face in shape.Faces if isinstance(face.Surface, Part.Plane)]
    assert len(flat_faces) == 4 and sum(len(face.Wires) == 5 for face in flat_faces) == 2
    bores = [face.Surface for face in shape.Faces if isinstance(face.Surface, Part.Cylinder)
             and near(face.Surface.Radius, dimensions.bore)]
    assert len(bores) == 4
    for x, y in dimensions.centers():
        assert sum(near(surface.Center.x, x) and near(surface.Center.y, y) for surface in bores) == 1
        for fraction in (.15, .5, .85):
            assert not shape.isInside(App.Vector(x, y, fraction * dimensions.depth), 1e-7, False)
    assert shape.isInside(App.Vector(0, 0, dimensions.depth / 2), 1e-7, False)

    end = dimensions.span / 2 + dimensions.radius
    box = shape.BoundBox
    expected = (-end, end, -dimensions.radius, dimensions.radius, 0, dimensions.depth)
    actual = (box.XMin, box.XMax, box.YMin, box.YMax, box.ZMin, box.ZMax)
    assert all(near(known, found) for known, found in zip(expected, actual, strict=True)), (expected, actual)
    area = 2 * dimensions.radius * dimensions.span + pi * (dimensions.radius ** 2 - 4 * dimensions.bore ** 2)
    assert near(shape.Volume, area * dimensions.depth), (shape.Volume, area * dimensions.depth)
    return shape.Volume


def _blocked(event, _args):
    if event.startswith(("subprocess.", "socket.", "ctypes.", "winreg.", "os.exec", "os.spawn")):
        raise AssertionError(f"External runtime operation blocked: {event}")


def _edit_reopen_check(output):
    first = App.openDocument(str(output))
    first.recompute()
    volume = validate(first, CHECKPOINT)
    print(f"REOPEN BASELINE fully constrained, four through bores, 1 closed solid, {volume:.6f} mm^3")
    names = _named(first.Sketch1)
    for name, value, unit in EDITED.dimensions():
        first.Sketch1.setDatum(names[name], App.Units.Quantity(f"{value} {unit}"))
    first.BossExtrude1.Length = EDITED.depth
    first.recompute()
    validate(first, EDITED)
    with TemporaryDirectory(prefix="edit-check-", dir=output.parent) as scratch:
        edited = Path(scratch) / "Exercise-18-Edited.FCStd"
        first.saveAs(str(edited))
        App.closeDocument(first.Name)
        second = App.openDocument(str(edited))
        second.recompute()
        volume = validate(second, EDITED)
        App.closeDocument(second.Name)
    print(f"REOPEN AFTER EDIT fully constrained, four through bores, 1 closed solid, {volume:.6f} mm^3")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--verify", action="store_true", help="Verify an existing checkpoint")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.suffix.lower() != ".fcstd":
        parser.error("--output must use .FCStd")
    sys.addaudithook(_blocked)
    if not args.verify:
        if output.exists():
            parser.error("Checkpoint already exists. Use --verify to reopen it.")
        doc = create()
        validate(doc, CHECKPOINT)
        doc.saveAs(str(output))
        App.closeDocument(doc.Name)
    _edit_reopen_check(output)


if __name__ == "__main__":
    main()
