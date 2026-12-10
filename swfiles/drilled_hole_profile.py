"""Reconstruct the measured native Hole Wizard as a FreeCAD Hole and position sketch."""

from math import isclose

import FreeCAD as App
import Part
import Sketcher


def _support_face(support, point):
    matches = [f"Face{index}" for index, face in enumerate(support.Shape.Faces,1)
               if type(face.Surface) is Part.Plane and abs(face.Surface.Axis.z) > .999 and
               isclose(face.CenterOfMass.z,point.z,rel_tol=0,abs_tol=1e-8) and
               face.isInside(point,1e-7,False)]
    if len(matches) != 1:
        raise ValueError("The original lateral Pad has no unique right drill support face")
    return matches[0]


def attach_positions(sketch, support, centers):
    points = tuple(App.Vector(*point) for point in centers)
    sketch.AttachmentSupport = [(support,[_support_face(support,points[1])])]
    sketch.MapMode = "FlatFace"
    sketch.recompute()
    inverse = sketch.Placement.inverse()
    for name,point in zip(("LeftHolePosition","RightHolePosition"),points,strict=True):
        local = inverse.multVec(point)
        if abs(local.y) > 1e-8 or abs(local.z) > 1e-8:
            raise ValueError("The two native drill positions do not lie on the attached sketch axis")
        vertex = sketch.addGeometry(Part.Point(App.Vector(local.x,0,0)),False)
        sketch.addConstraint(Sketcher.Constraint("PointOnObject",vertex,1,-1))
        dimension = sketch.addConstraint(Sketcher.Constraint("DistanceX",vertex,1,local.x))
        sketch.renameConstraint(dimension,name)
    sketch.recompute()
    if not sketch.FullyConstrained:
        raise ValueError("The two attached drill placement points did not solve")


def new_hole(body, base, sketch, name, dimensions):
    hole = body.newObject("PartDesign::Hole","Feature")
    hole.Label = name
    hole.BaseFeature = base
    hole.Profile = sketch
    hole.Diameter = dimensions["diameter"]
    hole.Depth = dimensions["depth"]
    hole.DepthType = "Dimension"
    hole.DrillPoint = "Angled"
    hole.DrillPointAngle = dimensions["point_angle"]
    hole.DrillForDepth = False
    hole.HoleCutType = "Countersink"
    hole.HoleCutCustomValues = True
    hole.HoleCutDiameter = dimensions["countersink_diameter"]
    hole.HoleCutCountersinkAngle = dimensions["countersink_angle"]
    hole.Refine = True
    return hole
