"""Rebuild the measured face-attached Sketch2 for the native center cut."""

from math import isclose, pi

import FreeCAD as App
import Part
import Sketcher


def support_face(pad):
    matches = [f"Face{index}" for index,face in enumerate(pad.Shape.Faces,1)
               if type(face.Surface) is Part.Plane and abs(face.Surface.Axis.z) > .999 and
               isclose(face.CenterOfMass.z,65,rel_tol=0,abs_tol=1e-8) and
               isclose(face.Area,pi*27.5**2,rel_tol=0,abs_tol=1e-8)]
    if len(matches) != 1:
        raise ValueError("The original 65 mm center Pad has no unique circular support face")
    return matches[0]


def attach_center_cut(sketch, pad, diameter):
    sketch.AttachmentSupport = [(pad,[support_face(pad)])]
    sketch.MapMode = "FlatFace"
    circle = sketch.addGeometry(Part.Circle(App.Vector(),App.Vector(0,0,1),diameter/2),False)
    sketch.addConstraint(Sketcher.Constraint("Coincident",circle,3,-1,1))
    index = sketch.addConstraint(Sketcher.Constraint("Diameter",circle,diameter))
    sketch.renameConstraint(index,"CenterCutDiameter")
    sketch.recompute()
    if not sketch.FullyConstrained or (sketch.Placement.Base-App.Vector(0,0,65)).Length > 1e-8:
        raise ValueError("The center cut sketch did not solve on its actual support face")
