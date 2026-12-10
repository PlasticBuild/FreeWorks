"""Editable FreeCAD reconstruction of the measured circular forming recipient."""

from math import isclose, sqrt

import FreeCAD as App
import Part

from .native_forming_recipient import FormedSheet, require


def _vector(radius, z):
    return App.Vector(radius, 0, z)


def _arc(center, radius, first, last):
    direction = (first - center) + (last - center)
    require(direction.Length > 0, "Circular blend cannot use an ambiguous half turn")
    middle = center + direction.normalize() * radius
    return Part.Arc(first, middle, last).toShape()


def formed_sheet(blank, thickness, depth, diameter, inside, outside):
    """Replace a concentric disk of the flat blank with both tangent sheet profiles."""
    require(0 < thickness < min(inside, outside) and 0 < depth < inside + outside,
            "Unsupported circular emboss or sheet thickness")
    box = blank.BoundBox
    require(blank.isValid() and len(blank.Solids) == 1 and len(blank.Faces) == 6
            and isclose(box.ZLength, thickness, abs_tol=1e-8) and isclose(box.ZMax, 0, abs_tol=1e-8)
            and isclose(blank.Volume, box.XLength * box.YLength * thickness, abs_tol=1e-7),
            "Expected one flat rectangular recipient with a top face at Z=0")
    inner_rim = diameter / 2 - inside
    center_z = depth - inside - outside
    center_r = sqrt((inside + outside) ** 2 - center_z ** 2)
    outer_rim = inner_rim + center_r
    require(inner_rim > 0 and min(box.XMax, box.YMax, -box.XMin, -box.YMin) > outer_rim + 2,
            "Forming profile no longer fits inside the base flange")
    inner_center = _vector(inner_rim, inside - depth)
    outer_center = _vector(outer_rim, -outside)
    towards_outer = (outer_center - inner_center).normalize()

    def skin(offset):
        tip = _vector(inner_rim, -depth - offset)
        rim = _vector(outer_rim, -offset)
        join = inner_center + towards_outer * (inside + offset)
        return tip, join, rim

    tip_top, join_top, rim_top = skin(0)
    tip_bottom, join_bottom, rim_bottom = skin(thickness)
    disk_radius = outer_rim + 2
    axis_top, axis_bottom = _vector(0, -depth), _vector(0, -depth - thickness)
    margin_top, margin_bottom = _vector(disk_radius, 0), _vector(disk_radius, -thickness)
    edges = [
        Part.makeLine(axis_top, tip_top),
        _arc(inner_center, inside, tip_top, join_top),
        _arc(outer_center, outside, join_top, rim_top),
        Part.makeLine(rim_top, margin_top),
        Part.makeLine(margin_top, margin_bottom),
        Part.makeLine(margin_bottom, rim_bottom),
        _arc(outer_center, outside - thickness, rim_bottom, join_bottom),
        _arc(inner_center, inside + thickness, join_bottom, tip_bottom),
        Part.makeLine(tip_bottom, axis_bottom),
        Part.makeLine(axis_bottom, axis_top),
    ]
    disk = Part.Face(Part.Wire(edges)).revolve(App.Vector(), App.Vector(0, 0, 1), 360)
    cut = Part.makeCylinder(disk_radius - 1, thickness + 2, App.Vector(0, 0, -thickness - 1))
    result = blank.cut(cut).fuse(disk).removeSplitter()
    require(result.isValid() and result.isClosed() and len(result.Solids) == 1 and len(result.Faces) == 12,
            "The formed sheet did not recompute as a closed twelve-face solid")
    return result.Solids[0]


class CircularForm:
    def __init__(self, feature, base, record):
        feature.BaseFeature = base
        values = (
            ("FormingDepth", record.depth),
            ("ToolDiameter", record.diameter),
            ("InnerFillet", record.inside),
            ("OuterFillet", record.outside),
        )
        for name, value in values:
            feature.addProperty("App::PropertyLength", name, "Circular form")
            setattr(feature, name, value)
        feature.addProperty("App::PropertyString", "EmbeddedToolSource", "Source archive")
        feature.EmbeddedToolSource = record.tool_path
        feature.setEditorMode("EmbeddedToolSource", 1)
        feature.Proxy = self

    def execute(self, feature):
        base = feature.BaseFeature
        feature.Shape = formed_sheet(base.Shape, base.Length.Value, feature.FormingDepth.Value,
                                     feature.ToolDiameter.Value, feature.InnerFillet.Value,
                                     feature.OuterFillet.Value)


def build(doc, record):
    from Sketcher import Constraint

    body = doc.addObject("PartDesign::Body", "SheetBody")
    sketch = body.newObject("Sketcher::SketchObject", "RecipientSketch")
    sketch.Label = record.sketch
    corners = [App.Vector(*point) for point in record.outline]
    sketch.addGeometry([Part.LineSegment(point, corners[(index + 1) % 4]) for index, point in enumerate(corners)],
                       False)
    sketch.addConstraint([Constraint("Coincident", i, 2, (i + 1) % 4, 1) for i in range(4)])
    flange = body.newObject("PartDesign::Pad", "BaseFlange")
    flange.Label = record.flange
    flange.Profile = sketch
    flange.Reversed = True
    flange.Length = record.thickness
    form = body.newObject("PartDesign::FeaturePython", "CircularEmboss")
    form.Label = record.form
    CircularForm(form, flange, record)
    for feature, identity in ((sketch, record.sketch_id), (flange, record.flange_id), (form, record.form_id)):
        feature.addProperty("App::PropertyInteger", "NativeFeatureId", "Source archive")
        feature.NativeFeatureId = identity
        feature.setEditorMode("NativeFeatureId", 1)
    body.Tip = form
    sketch.Visibility = False
    flange.Visibility = False
    doc.recompute()
    require(not form.Shape.isNull() and form.Shape.isValid(), "Editable forming recipient failed to build")
    return body


def rebuild(doc, values, reference):
    if reference is None or not reference.isValid() or len(reference.Solids) != 1 or len(reference.Faces) != 12:
        return False
    record = FormedSheet(**values)
    before = {obj.Name for obj in doc.Objects}
    try:
        body = build(doc, record)
        shape = body.Shape
        disagreement = shape.cut(reference).Volume + reference.cut(shape).Volume
        require(disagreement <= 1e-6, "Rebuilt formed sheet disagrees with the archived body")
        return True
    except (RuntimeError, ValueError):
        for obj in reversed(doc.Objects):
            if obj.Name not in before and doc.getObject(obj.Name) is not None:
                doc.removeObject(obj.Name)
        return False
