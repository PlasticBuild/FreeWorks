# SPDX-License-Identifier: LGPL-2.1-or-later
"""Live cross-section for a native thin extrusion with rounded line corners."""

from math import acos, tan

import FreeCAD as App
import Part


_TOLERANCE = 1e-7
_NORMAL = App.Vector(0, 0, 1)


def _near(first, second):
    return (first - second).Length <= _TOLERANCE


def _chains(sketch):
    lines = [curve for index, curve in enumerate(sketch.Geometry) if not sketch.getConstruction(index)]
    if not lines or any(not isinstance(curve, Part.LineSegment) for curve in lines):
        raise ValueError("A rounded thin profile needs one open chain of line segments")
    wire_edges, = Part.sortEdges([line.toShape() for line in lines])
    wire = Part.Wire(wire_edges)
    points = [vertex.Point for vertex in wire.OrderedVertexes]
    if wire.isClosed() or len(points) != len(lines) + 1:
        raise ValueError("A rounded thin profile needs a connected open chain")
    first = lines[0]
    native_direction, = [direction for low, high in zip(points, points[1:])
                         for direction in ((1,) if _near(low, first.StartPoint) and _near(high, first.EndPoint)
                                           else (-1,) if _near(low, first.EndPoint) and _near(high, first.StartPoint)
                                           else ())]
    return points if native_direction == 1 else points[::-1]


def _side_edges(points, directions, radius, offset):
    boundaries = [points[0] + _NORMAL.cross(directions[0]) * offset]
    for point, entering, leaving in zip(points[1:-1], directions[:-1], directions[1:], strict=True):
        turn = entering.cross(leaving).z
        if abs(turn) < _TOLERANCE:
            raise ValueError("A rounded thin profile corner must have a finite turn")
        orientation = 1 if turn > 0 else -1
        inner_radius = radius + max(0., orientation * offset)
        angle = acos(max(-1., min(1., entering.dot(leaving))))
        setback = inner_radius * tan(angle / 2.)
        left_before, left_after = _NORMAL.cross(entering), _NORMAL.cross(leaving)
        start, end = point - entering * setback, point + leaving * setback
        center = start + left_before * (orientation * inner_radius)
        middle_direction = -(left_before + left_after) * orientation
        middle_direction.normalize()
        boundaries.append((start, center + middle_direction * inner_radius, end))
    boundaries.append(points[-1] + _NORMAL.cross(directions[-1]) * offset)
    return boundaries


def _offset_rounds(points, directions, radius, offset):
    # Use one concentric arc center for both the offset boundary and the original profile.
    segment = _side_edges(points, directions, radius, offset)
    opposite = [segment[0]]
    for corner, entering, leaving in zip(segment[1:-1], directions[:-1], directions[1:], strict=True):
        left_before, left_after = _NORMAL.cross(entering), _NORMAL.cross(leaving)
        middle_left = left_before + left_after
        middle_left.normalize()
        start, middle, end = corner
        opposite.append((start + left_before * offset, middle + middle_left * offset, end + left_after * offset))
    opposite.append(segment[-1])
    original = [points[0], *segment[1:-1], points[-1]]
    return original, opposite


def _pieces(boundary, directions):
    spans = []
    previous = boundary[0]
    for (start, middle, finish), direction in zip(boundary[1:-1], directions):
        if (start - previous).dot(direction) < _TOLERANCE:
            raise ValueError("The requested corner rounds overlap on the thin profile")
        spans.extend((Part.makeLine(previous, start), Part.Arc(start, middle, finish).toShape()))
        previous = finish
    if (boundary[-1] - previous).dot(directions[-1]) < _TOLERANCE:
        raise ValueError("The requested corner rounds overlap on the thin profile")
    spans.append(Part.makeLine(previous, boundary[-1]))
    return spans


def face(sketch, thickness, radius, left):
    if min(thickness, radius) <= _TOLERANCE:
        raise ValueError("Rounded thin features require positive wall and corner dimensions")
    points = _chains(sketch)
    directions = [b - a for a, b in zip(points, points[1:])]
    for direction in directions:
        direction.normalize()
    inside, outside = _offset_rounds(points, directions, radius, thickness if left else -thickness)
    inner = _pieces(inside, directions)
    outer = _pieces(outside, directions)
    boundary = Part.Wire([
        *inner, Part.makeLine(inside[-1], outside[-1]),
        *(edge.reversed() for edge in reversed(outer)), Part.makeLine(outside[0], inside[0]),
    ])
    shape = Part.Face(boundary)
    if not shape.isValid():
        raise ValueError("The rounded thin wall section is not a valid single face")
    return shape


class RoundedThinProfile:
    """Build the wall section from the original editable sketch and thin dimensions."""

    def __init__(self, feature, sketch, options):
        feature.addProperty("App::PropertyLink", "SourceSketch", "Thin Feature", "Sketch defining the open wall")
        feature.addProperty("App::PropertyLength", "WallThickness", "Thin Feature", "One-sided native thickness")
        feature.addProperty("App::PropertyLength", "CornerRadius", "Thin Feature", "Native inside corner radius")
        feature.addProperty("App::PropertyBool", "OffsetLeft", "Thin Feature", "Offset left of the sketch path")
        feature.SourceSketch = sketch
        feature.WallThickness = options["thickness"]
        feature.CornerRadius = options["corner_radius"]
        feature.OffsetLeft = options["rounded_left"]
        feature.setEditorMode("SourceSketch", 1)
        feature.Proxy = self

    def execute(self, feature):
        try:
            source = feature.SourceSketch
            feature.Shape = face(source, feature.WallThickness.Value, feature.CornerRadius.Value, feature.OffsetLeft)
            feature.Placement = source.Placement
        except (AttributeError, ValueError, Part.OCCError):
            feature.Shape = Part.Shape()
            raise

    def dumps(self):
        return None

    def loads(self, _state):
        pass


def attach_wall_profile(sketch, pad):
    """Keep the bore sketch on the original fitted cap as the wall thickness changes."""
    geometry, = sketch.Geometry
    saved = sketch.Placement
    center = saved.multVec(geometry.Center)
    normal = saved.Rotation.multVec(_NORMAL)
    candidates = [index for index, face in enumerate(pad.Shape.Faces, 1) if isinstance(face.Surface, Part.Plane)
                  and abs(abs(face.Surface.Axis.dot(normal)) - 1.) < _TOLERANCE
                  and face.isInside(center, _TOLERANCE, True)]
    if len(candidates) != 1:
        raise ValueError("The rounded thin bore sketch lost its unique parent wall surface")
    sketch.AttachmentSupport = [(pad, [f"Face{candidates[0]}"])]
    sketch.MapMode = "FlatFace"
    sketch.positionBySupport()
    sketch.AttachmentOffset = sketch.Placement.inverse() * saved
    sketch.positionBySupport()
