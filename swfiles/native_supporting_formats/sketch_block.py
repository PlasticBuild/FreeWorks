"""Open measured SOLIDWORKS block definitions as editable FreeCAD sketches."""

from hashlib import file_digest, sha256
from math import isclose
from pathlib import Path

import FreeCAD as App
import Part
import Sketcher

from . import sldblk


MARKER_LAYOUT_SHA256 = "b1e5cb67c0997190152099ce47744b6c8715b8e0d99434b30c1643d113c66184"
CFB_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def is_legacy(path):
    with Path(path).open("rb") as source:
        return source.read(len(CFB_MAGIC)) == CFB_MAGIC


def read_with_relation(path, legacy):
    if legacy:
        compound = sldblk.open_block(path)
        block, offsets, _ = sldblk.inspect(compound)
        if not (len(block.lines) == 3 and len(block.circles) == 1 and block.notes_present):
            return block, None
        radial = block.circles[0].radial_point
        invariant = sldblk.replace_definition_range(compound, offsets[radial], bytes(16))
        if sha256(invariant).hexdigest() != MARKER_LAYOUT_SHA256:
            return block, None
    else:
        from . import modern_marker, rectangle_block
        archive = modern_marker.load_archive(path)
        block = rectangle_block.read(archive)
        if block is not None:
            return block, None
        block = modern_marker.read(path, archive=archive)
    circle, = block.circles
    start, end = (App.Vector(*block.points_mm[index], 0)
                  for index in (block.lines[0].start, block.lines[0].end))
    delta = end - start
    normal = App.Vector(-delta.y, delta.x, 0).normalize()
    center = App.Vector(*block.points_mm[circle.center], 0)
    normal_distance = (center - start).dot(normal)
    sldblk.require(normal_distance > 0 and abs(normal.x) > 1e-4, "The measured marker base orientation changed")
    return block, (center - normal * normal_distance, normal)


def open_sketch(path):
    source = Path(path).resolve()
    legacy = is_legacy(source)
    block, tangent = read_with_relation(source, legacy)
    doc = App.newDocument("NativeBlock")
    doc.Label = source.stem
    try:
        sketch = doc.addObject("Sketcher::SketchObject", "BlockSketch")
        points = [App.Vector(x, y, 0) for x, y in block.points_mm]
        for line in block.lines:
            index = sketch.addGeometry(Part.LineSegment(points[line.start], points[line.end]), False)
            if tangent is not None:
                sketch.addConstraint(Sketcher.Constraint("Block", index))
        for circle in block.circles:
            center = points[circle.center] if tangent is None else tangent[0] + tangent[1] * circle.radius_mm
            index = sketch.addGeometry(Part.Circle(center, App.Vector(0, 0, 1), circle.radius_mm), tangent is not None)
            if not legacy and not block.notes_present:
                continue
            center_x = sketch.addConstraint(Sketcher.Constraint("DistanceX", index, 3, center.x))
            if tangent is None:
                sketch.addConstraint(Sketcher.Constraint("DistanceY", index, 3, center.y))
                sketch.addConstraint(Sketcher.Constraint("Radius", index, circle.radius_mm))
            else:
                radius = sketch.addConstraint(Sketcher.Constraint("Radius", index, circle.radius_mm))
                sketch.addConstraint(Sketcher.Constraint("Tangent", 0, index))
                sketch.renameConstraint(center_x, "CenterAbscissa")
                sketch.renameConstraint(radius, "MarkerRadius")
                contact, normal = tangent
                sketch.setExpression("Constraints.CenterAbscissa",
                                     f"{contact.x:.17g} mm + {normal.x:.17g} * Constraints.MarkerRadius")
        doc.recompute()
        metadata = {**doc.Meta, "NativeBlockPath": str(source), "NativeBlockSHA256": digest(source)}
        if tangent is not None:
            sldblk.require(sketch.solve() == 0 and sketch.FullyConstrained, "The tangent marker sketch did not solve")
            metadata["NativeMarkerExpression"] = repr(sketch.ExpressionEngine)
        if not legacy and block.notes_present:
            from . import modern_marker
            sketch.addProperty("App::PropertyString", "NativeBlockNote", "Source archive")
            sketch.NativeBlockNote = modern_marker.NOTE
            sketch.setEditorMode("NativeBlockNote", 1)
        doc.Meta = metadata
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def close_point(point, xy):
    return (point - App.Vector(*xy, 0)).Length <= 1e-7


def export_marker(doc, target):
    source = Path(doc.Meta["NativeBlockPath"])
    sldblk.require(digest(source) == doc.Meta.get("NativeBlockSHA256"), "The source block changed on disk")
    legacy = is_legacy(source)
    original, tangent = read_with_relation(source, legacy)
    circle, = original.circles
    sketch = doc.getObject("BlockSketch")
    sldblk.require(sketch is not None and sketch.TypeId == "Sketcher::SketchObject"
                   and sketch.Placement.isIdentity()
                   and sketch.GeometryCount == len(original.lines) + 1,
                   "Expected the original local sketch with three edges and one circle")
    for index, (line, expected) in enumerate(zip(sketch.Geometry[:-1], original.lines, strict=True)):
        sldblk.require(line.TypeId == "Part::GeomLineSegment" and not sketch.getConstruction(index)
                       and close_point(line.StartPoint, original.points_mm[expected.start])
                       and close_point(line.EndPoint, original.points_mm[expected.end]),
                       "The elevation marker outline changed")
    index = len(original.lines)
    geometry = sketch.Geometry[index]
    sldblk.require(geometry.TypeId == "Part::GeomCircle" and sketch.getConstruction(index) == (tangent is not None)
                   and (geometry.Axis - App.Vector(0, 0, 1)).Length < 1e-7,
                   "Expected the original planar circle construction role and orientation")
    radius_constraints = [i for i, constraint in enumerate(sketch.Constraints)
                          if constraint.Type == "Radius" and constraint.First == index]
    sldblk.require(len(radius_constraints) == 1 and sketch.getDriving(radius_constraints[0]),
                   "Expected the original driving circle dimension")
    radius_mm = sketch.getDatum(radius_constraints[0]).Value
    sldblk.require(isclose(radius_mm, geometry.Radius, rel_tol=0, abs_tol=1e-7),
                   "The circle is not solved at its driving radius")
    if tangent is None:
        sldblk.require(not sketch.ExpressionEngine
                       and close_point(geometry.Center, original.points_mm[circle.center]),
                       "Expected the original planar circle center")
    else:
        references = [c for c in sketch.Constraints if c.Type == "Tangent"
                      and {c.First, c.Second} == {0, index}]
        expected_center = tangent[0] + tangent[1] * radius_mm
        sldblk.require(len(references) == 1 and sketch.FullyConstrained
                       and repr(sketch.ExpressionEngine) == doc.Meta.get("NativeMarkerExpression")
                       and (geometry.Center - expected_center).Length <= 1e-7,
                       "The circle must preserve its tangent outline edge and measured center travel")
    if legacy:
        return sldblk.set_marker_radius(source, target, radius_mm)
    from . import modern_marker
    sldblk.require(sketch.NativeBlockNote == modern_marker.NOTE,
                   "Modern marker Save As supports radius changes only")
    modern_marker.write(source, target, radius_mm)
    return modern_marker.read(target)
