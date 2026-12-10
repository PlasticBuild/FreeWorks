# SPDX-License-Identifier: LGPL-2.1-or-later
"""Close a single native open cut along an existing planar stock boundary."""

import FreeCAD as App
import Part


def on_stock_boundary(first, last, direction, feature, tolerance):
    # An earlier cut can remove the stock face that closed a later contour.
    while feature is not None:
        for face in feature.Shape.Faces:
            surface = face.Surface
            if not isinstance(surface, Part.Plane) or abs(surface.Axis.dot(direction)) > tolerance:
                continue
            if all(abs(surface.Axis.dot(point - surface.Position)) <= tolerance for point in (first, last)):
                return True
        feature = getattr(feature, "BaseFeature", None)
    return False


def closed_face(sketch, predecessor):
    tolerance = 1e-7
    edges = [g.toShape() for i, g in enumerate(sketch.Geometry) if not sketch.getConstruction(i)]
    wires = Part.sortEdges(edges)
    if len(wires) != 1:
        raise ValueError("Expected one connected open contour")
    wire = Part.Wire(wires[0])
    if wire.isClosed():
        raise ValueError("The original cut contour is already closed")
    start, end = (wire.OrderedVertexes[i].Point for i in (0, -1))
    first, last = (sketch.Placement.multVec(point) for point in (start, end))
    direction = sketch.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    if not on_stock_boundary(first, last, direction, predecessor, tolerance):
        raise ValueError("Open-cut endpoints no longer lie on a planar stock boundary")

    boundary = Part.Wire([*wire.OrderedEdges, Part.makeLine(end, start)])
    if not boundary.isClosed():
        raise ValueError("The stock boundary could not join the open contour")
    section = Part.makeFace([boundary], "Part::FaceMakerBullseye")
    if not section.isValid() or section.Area <= tolerance:
        raise ValueError("Cannot close the open contour on its stock boundary")
    return section


class OpenBoundaryCut:
    def __init__(self, obj, sketch):
        obj.addProperty("App::PropertyLink", "Profile", "Open Cut")
        obj.Profile = sketch
        obj.setEditorMode("Profile", 1)
        obj.Proxy = self

    def execute(self, obj):
        sketch = obj.Profile
        stock = obj.BaseFeature.Shape
        section = closed_face(sketch, obj.BaseFeature)
        box = stock.BoundBox
        extent = box.DiagonalLength + (box.Center - sketch.Placement.Base).Length
        cutter = section.extrude(App.Vector(0, 0, 2 * extent))
        cutter.translate(App.Vector(0, 0, -extent))
        cutter.Placement = sketch.Placement.multiply(cutter.Placement)
        result = stock.cut(cutter).removeSplitter()
        if (result.isNull() or len(result.Solids) != 1 or not result.isValid()
                or not result.isClosed() or stock.Volume - result.Volume <= 1e-7):
            raise ValueError("The open contour could not make a subtractive through-all cut")
        obj.Shape = result

    def dumps(self):
        return None

    def loads(self, _state):
        pass
