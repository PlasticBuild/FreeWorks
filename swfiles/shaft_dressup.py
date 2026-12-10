# SPDX-License-Identifier: LGPL-2.1-or-later
"""Editable construction for a measured pair of tangent shaft rounds and an end bevel."""

from math import atan2, cos, hypot, isclose, sin

import FreeCAD as App
import Part

from .sldtree.shaft_dressup import blend_centres, inner_centre


def _revolve_section(segments):
    """Revolve an ordered, closed meridian of straight lines and genuine arcs."""
    def point(coords):
        return App.Vector(*coords, 0)

    edges = []
    for start, centre, end in segments:
        if centre is None:
            edges.append(Part.makeLine(point(start), point(end)))
            continue
        radius = hypot(start[0] - centre[0], start[1] - centre[1])
        first = atan2(start[1] - centre[1], start[0] - centre[0])
        last = atan2(end[1] - centre[1], end[0] - centre[0])
        turn = atan2(sin(last - first), cos(last - first))
        mid = first + turn / 2
        middle = (centre[0] + radius * cos(mid), centre[1] + radius * sin(mid))
        edges.append(Part.Arc(point(start), point(middle), point(end)).toShape())
    result = Part.Face(Part.Wire(edges)).revolve(App.Vector(), App.Vector(0, 1, 0), 360)
    _require_solid(result)
    return result


def _require_solid(shape):
    if shape.isNull() or not shape.isValid() or len(shape.Solids) != 1 or not shape.isClosed():
        raise ValueError("The shaft edge operation does not form one valid closed solid")


def _circle_pad(pad):
    sketch = pad.Profile[0]
    profile, = [geometry for index, geometry in enumerate(sketch.Geometry) if not sketch.getConstruction(index)]
    if not isinstance(profile, Part.Circle):
        raise ValueError("The shaft pad needs one circular profile")
    origin = sketch.Placement.multVec(profile.Center)
    axis = sketch.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    if (origin.Length > 1e-8 or (axis - App.Vector(0, 1, 0)).Length > 1e-8
            or pad.Reversed or pad.Type != "Length"):
        raise ValueError("The shaft pads must share the original circular axis and start plane")
    return profile.Radius, pad.Length.Value


def _require_ring(shape, radius, height):
    edges = [edge for edge in shape.Edges if isinstance(edge.Curve, Part.Circle)
             and (edge.Curve.Center - App.Vector(0, height, 0)).Length < 1e-8
             and isclose(edge.Curve.Radius, radius, abs_tol=1e-8)
             and abs(abs(edge.Curve.Axis.y) - 1) <= 1e-9]
    if not edges:
        raise ValueError("The selected circular shaft edge did not survive the preceding features")


class ShaftDressup:
    """Regenerate a previously qualified operation without retaining an imported solid."""

    def __init__(self, obj, feature, shaft, collar, inner=None):
        role = feature["native_shaft_dressup"]
        for kind, name, value in (
                ("App::PropertyString", "NativeRole", role),
                ("App::PropertyInteger", "NativeFeatureId", feature["native_object_id"]),
                ("App::PropertyLink", "ShaftPad", shaft),
                ("App::PropertyLink", "CollarPad", collar)):
            obj.addProperty(kind, name, "Source file")
            setattr(obj, name, value)
            obj.setEditorMode(name, 1)
        if role == "outer":
            obj.addProperty("App::PropertyLink", "InnerRound", "Source file")
            obj.InnerRound = inner
            obj.setEditorMode("InnerRound", 1)
        if role == "chamfer":
            obj.addProperty("App::PropertyLength", "Size", "Chamfer")
            obj.Size = feature["distance"]
            obj.addProperty("App::PropertyAngle", "Angle", "Chamfer")
            obj.Angle = 45
            obj.setEditorMode("Angle", 1)
        else:
            obj.addProperty("App::PropertyLength", "Radius", "Fillet")
            obj.Radius = feature["radius"]
        obj.Proxy = self

    def execute(self, obj):
        base = obj.BaseFeature
        small, top = _circle_pad(obj.ShaftPad)
        large, shoulder = _circle_pad(obj.CollarPad)
        shape = base.Shape
        role = obj.NativeRole
        if role == "chamfer":
            size = obj.Size.Value
            if not 0 < size < min(small, top - shoulder):
                raise ValueError("The chamfer size exceeds the original end cylinder")
            _require_ring(shape, small, top)
            corner, upper, lower = (small, top), (small - size, top), (small, top - size)
            tool = _revolve_section(((corner, None, upper), (upper, None, lower), (lower, None, corner)))
            result = shape.cut(tool).removeSplitter()
        elif role == "inner":
            radius = obj.Radius.Value
            _require_ring(shape, small, shoulder)
            centre = inner_centre(small, large, shoulder, radius)
            start, corner, tangent = (small, shoulder), (large, shoulder), (small, centre[1])
            tool = _revolve_section(((start, None, corner), (corner, centre, tangent), (tangent, None, start)))
            result = shape.fuse(tool).removeSplitter()
        elif role == "outer":
            _require_ring(shape, large, shoulder)
            first, second = obj.InnerRound.Radius.Value, obj.Radius.Value
            inside, outside = blend_centres(small, large, shoulder, first, second)
            join = tuple((second * a + first * b) / (first + second) for a, b in zip(inside, outside, strict=True))
            corner, lower = (large, shoulder), (large, outside[1])
            tool = _revolve_section(((lower, None, corner), (corner, inside, join), (join, outside, lower)))
            result = shape.cut(tool).removeSplitter()
        else:
            raise ValueError("Unknown shaft edge operation")
        _require_solid(result)
        obj.Shape = result

    def dumps(self):
        return None

    def loads(self, _state):
        pass


def matches_boundary(built, stored, *, volume_tolerance=5e-6,
                     area_tolerance=0.015, centroid_tolerance=1e-3):
    """Check analytic trims and interior points when their solid intersection is unstable."""
    if built is None or stored is None:
        return False
    _require_solid(built)
    _require_solid(stored)
    if len(built.Faces) != len(stored.Faces) or not isclose(built.Volume, stored.Volume, rel_tol=volume_tolerance):
        return False
    pairs = set()
    for face in built.Faces:
        matches = [index for index, other in enumerate(stored.Faces)
                   if isclose(face.Area, other.Area, abs_tol=area_tolerance, rel_tol=0)
                   and (face.CenterOfMass - other.CenterOfMass).Length <= centroid_tolerance]
        if len(matches) != 1 or matches[0] in pairs:
            return False
        pairs.add(matches[0])
    for shape, other in ((built, stored), (stored, built)):
        shell, = other.Shells
        points = []
        for edge in shape.Edges:
            first, last = edge.FirstParameter, edge.LastParameter
            points.extend(edge.valueAt(first + (last - first) * step / 8) for step in range(9))
        for face in shape.Faces:
            vertices, _ = face.tessellate(0.1)
            points.extend(vertices[::max(1, len(vertices) // 7)])
        if any(shell.distToShape(Part.Vertex(point))[0] > 1e-4 for point in points):
            return False
    return True
