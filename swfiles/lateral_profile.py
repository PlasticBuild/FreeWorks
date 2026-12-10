"""Sketch-backed profile for the controlled Exercise 18 six-region lateral Pad."""

from math import isclose

import FreeCAD as App
import Part
import Sketcher


BASE_ARRANGEMENT = (*range(4), *range(5, 14))
SIDES = ("right", "left", "upper", "lower")
NEW_ROLES = tuple(f"{side}-{role}" for side in SIDES for role in ("flank-A", "flank-B", "tip")) + (
    "upper-R5", "lower-R5",
)
FACE_NAMES = [f"Face{index}" for index in range(1, 7)]
EPSILON = 1e-8


def v(x=0, y=0, z=0):
    return App.Vector(x, y, z)


def lateral_geometry(native_curves):
    if len(native_curves) != len(NEW_ROLES):
        raise ValueError("Expected the fourteen measured native lateral curves")
    curves = []
    for segment in native_curves:
        if segment["kind"] == "line":
            curve = Part.LineSegment(v(*segment["start"]), v(*segment["end"]))
        elif segment["full_circle"]:
            curve = Part.Circle(v(*segment["center"]), v(0,0,1), segment["radius"])
        else:
            center = v(*segment["center"])
            outward = center / center.Length
            curve = Part.Arc(v(*segment["start"]), center + outward*segment["radius"], v(*segment["end"]))
        curves.append(curve)
    return curves


def lateral_relations(sketch, assigned):
    constraints = []
    for start, end, tip in zip(assigned[:12:3], assigned[1:12:3], assigned[2:12:3], strict=True):
        for flank, endpoint in ((start, 2), (end, 1)):
            join = sketch.getPoint(flank, endpoint)
            positions = [pos for pos in (1,2) if (sketch.getPoint(tip,pos)-join).Length < EPSILON]
            if len(positions) != 1:
                raise ValueError("The native tip has lost its exact flank endpoint")
            constraints.append(Sketcher.Constraint("Coincident", flank, endpoint, tip, positions[0]))
        constraints.extend((Sketcher.Constraint("PointOnObject", start,1,13),
                            Sketcher.Constraint("PointOnObject", end,2,13)))
    return constraints


def add_lateral_geometry(sketch, native_curves):
    if sketch.GeometryCount != 14 or not sketch.FullyConstrained:
        raise ValueError("Expected the measured, fully constrained Exercise 18 base sketch")
    assigned = sketch.addGeometry(lateral_geometry(native_curves), True)
    sketch.addConstraint(lateral_relations(sketch, assigned))
    return assigned


def matches_native_geometry(sketch, native_curves):
    if [sketch.getConstruction(index) for index in range(28)] != [index == 4 or index >= 14 for index in range(28)]:
        return False
    for actual, expected in zip(sketch.Geometry[14:], lateral_geometry(native_curves), strict=True):
        a, b = actual.toShape(), expected.toShape()
        ac, bc = a.Curve, b.Curve
        if type(ac) is not type(bc) or a.isClosed() != b.isClosed():
            return False
        if isinstance(ac,Part.Circle) and ((ac.Center-bc.Center).Length > EPSILON or abs(ac.Radius-bc.Radius) > EPSILON):
            return False
        if not a.isClosed():
            start_a, end_a = a.valueAt(a.FirstParameter), a.valueAt(a.LastParameter)
            start_b, end_b = b.valueAt(b.FirstParameter), b.valueAt(b.LastParameter)
            forward = (start_a-start_b).Length + (end_a-end_b).Length
            reverse = (start_a-end_b).Length + (end_a-start_b).Length
            middle_a = a.valueAt((a.FirstParameter+a.LastParameter)/2)
            middle_b = b.valueAt((b.FirstParameter+b.LastParameter)/2)
            if min(forward,reverse) > EPSILON or (middle_a-middle_b).Length > EPSILON:
                return False
    return True


def lobe_envelope(sketch_geometry, names, side):
    first = sketch_geometry[names[f"{side}-flank-A"]]
    second = sketch_geometry[names[f"{side}-flank-B"]]
    tip = sketch_geometry[names[f"{side}-tip"]]
    center = sketch_geometry[13]
    radial = tip.Center - center.Center
    radial.normalize()
    for endpoint in (first.StartPoint, second.EndPoint):
        if abs((endpoint - center.Center).Length - center.Radius) > EPSILON:
            raise ValueError("The lateral tangent flanks must still meet the center circle")
    short_arc = Part.Arc(second.EndPoint, center.Center + radial * center.Radius, first.StartPoint)
    return Part.Face(Part.Wire([first.toShape(), tip.toShape(), second.toShape(), short_arc.toShape()]))


def selected_regions(sketch, construction):
    geometry = sketch.Geometry
    if len(geometry) != 28 or list(construction) != list(range(14, 28)):
        raise ValueError("Expected the measured 28-curve master sketch")
    if not all(sketch.getConstruction(index) for index in construction):
        raise ValueError("Lateral geometry must remain construction geometry in the prior Pad profiles")
    names = dict(zip(NEW_ROLES, construction, strict=True))
    arrangement = BASE_ARRANGEMENT + tuple(construction)
    boundary = Part.Face(Part.makePolygon([v(-100, -65), v(100, -65), v(100, 65),
                                           v(-100, 65), v(-100, -65)]))
    split, images = boundary.generalFuse([geometry[index].toShape() for index in arrangement])
    descendants = {index: tuple(edge for item in children for edge in item.Edges)
                   for index, children in zip(arrangement, images[1:], strict=True)}
    cells = []
    for side in SIDES[:2]:
        envelope = lobe_envelope(geometry, names, side)
        matching = []
        for face in split.Faces:
            overlap = face.common(envelope).Area
            if overlap > EPSILON and isclose(overlap, face.Area, rel_tol=0, abs_tol=EPSILON):
                matching.append(face)
        if len(matching) != 3 or not isclose(sum(face.Area for face in matching), envelope.Area,
                                             rel_tol=0, abs_tol=EPSILON):
            raise ValueError(f"Expected exactly three fully covering selected faces on the {side}")
        upper, middle, lower = sorted(matching, key=lambda face: -face.CenterOfMass.y)
        for face, required_indices in ((upper, [names["upper-flank-A"], names["upper-flank-B"]]),
                                       (middle, [names[f"{side}-tip"]]),
                                       (lower, [names["lower-flank-A"], names["lower-flank-B"]])):
            if not touches(face, descendants[13]) or not any(touches(face, descendants[index])
                                                              for index in required_indices):
                raise ValueError(f"Unexpected source curves for a selected region on the {side}")
        cells.extend((upper, middle, lower))
    return cells


def touches(face, descendants):
    return any(edge.isSame(source) for edge in face.Edges for source in descendants)


class SixRegionProfile:
    """Rebuild the six ordered profile faces directly from one shared sketch."""

    def __init__(self, obj, sketch, construction):
        obj.addProperty("App::PropertyLink", "MasterSketch", "Profile", "Shared Exercise 18 sketch")
        obj.addProperty("App::PropertyIntegerList", "ConstructionIndices", "Profile", "Four lobes and four circles")
        obj.MasterSketch = sketch
        obj.ConstructionIndices = list(construction)
        obj.setEditorMode("MasterSketch", 1)
        obj.setEditorMode("ConstructionIndices", 2)
        obj.Proxy = self

    def execute(self, obj):
        try:
            faces = selected_regions(obj.MasterSketch, obj.ConstructionIndices)
        except ValueError:
            obj.Shape = Part.Shape()
            raise
        obj.Shape = Part.makeCompound(faces)

    def dumps(self):
        return None

    def loads(self, _state):
        pass
