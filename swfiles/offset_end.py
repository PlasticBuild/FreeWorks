"""Rebuild an extrusion whose end is Offset From Surface as a Pad or Pocket "Up to face" with an offset.

The file keeps the offset, Translate surface, Reverse offset and the length SOLIDWORKS evaluated. The end is
linked only when the file shows that a face was picked (not a reference plane) and exactly one flat face gives
that length, or one of several is the face the file names. Anything less certain raises, and the caller builds
the length instead.

A round face has to be named by the file. FreeCAD can only move it along the extrusion, so its true offset is a
hidden Offset Surface that the Pad or Pocket goes up to; the distance is on that one's page.
"""
from __future__ import annotations

import math
import os

import FreeCAD as App
import Part

# The two settings the Extrude page keeps with the feature (swstyle.pmfields: TRANSLATE_PROP, _NORMAL_SCALE)
TRANSLATE = "SWTranslateSurface"
NORMAL_SCALE = "SWNormalOffsetScale"
_MIN_COS = 1e-3
ROUND = ("Sphere", "Cylinder", "Cone")


def _region(profile):
    if not profile.Shape.Edges:
        profile.recompute()
    wires = [Part.Wire(edges) for edges in Part.sortEdges(profile.Shape.Edges)]
    return Part.makeFace(wires, "Part::FaceMakerBullseye")


def _lowest(region, gradient):
    """The least value of gradient . p over the region."""
    size = gradient.Length
    if size < 1e-12:
        return 0.0
    if all(type(edge.Curve).__name__ in ("Line", "LineSegment") for edge in region.Edges):
        return min(gradient.dot(vertex.Point) for vertex in region.Vertexes)
    turned = region.copy()
    turned.Placement = App.Placement(App.Vector(), App.Rotation(gradient, App.Vector(1, 0, 0))).multiply(turned.Placement)
    return size * turned.optimalBoundingBox(False, False).XMin


def _candidates(base, region, along, offset, translate, past, length, tolerance):
    """[(face number, plane point, plane normal, scale, end shift)] of the flat faces that give length."""
    out = []
    origin = region.Vertexes[0].Point if region.Vertexes else region.CenterOfMass
    for number, face in enumerate(base.Faces, 1):
        if type(face.Surface).__name__ != "Plane":
            continue
        normal = App.Vector(face.Surface.Axis)
        cos = normal.dot(along)
        if cos < 0:
            normal, cos = -normal, -cos
        if cos < _MIN_COS:
            continue
        scale = 1.0 if translate else 1.0 / cos
        shift = (offset if past else -offset) * scale
        point = face.Surface.Position
        # the distance along the extrusion from p to the plane is (point - p) . normal / cos
        gradient = (normal - along * cos) * (-1.0 / cos)
        nearest = (point - origin).dot(normal) / cos - gradient.dot(origin) + _lowest(region, gradient)
        if abs(nearest + shift - length) <= tolerance:
            out.append((number, point, normal, scale, shift))
    return out


def _elsewhere(obj):
    """Shapes of the document that are not in obj's body: a face picked on one of them is not a face of the base."""
    body = obj.getParentGeoFeatureGroup()
    return [other.Shape for other in obj.Document.Objects
            if other != body and other.getParentGeoFeatureGroup() != body
            and other.TypeId.startswith(("PartDesign::Body", "Part::")) and other.Shape.Faces]


def _keep(obj, kind, name, text, value, mode):
    if name not in obj.PropertiesList:
        obj.addProperty(kind, name, "Offset From Surface", text, 1 if kind == "App::PropertyFloat" else 0)
        obj.setEditorMode(name, mode)
    setattr(obj, name, value)


def attach(obj, cut, f):
    """End obj (its profile, direction and base are set) the file's offset from a flat face of its base."""
    base = obj.BaseFeature
    if base is None or base.Shape.isNull():
        raise ValueError("an offset from surface needs a body before it")
    if not f.get("end_on_face"):
        raise ValueError("the file does not show that the end was measured from a face")
    profile = obj.Profile[0] if isinstance(obj.Profile, tuple) else obj.Profile
    region = _region(profile)
    along = profile.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    if bool(obj.Reversed) != bool(cut):
        along = -along
    offset, length = float(f["end_offset"]), float(f["end_length"])
    translate, past = bool(f["translate_surface"]), bool(f["reverse_offset"])
    tolerance = 1e-6 * max(1.0, length)
    found = _candidates(base.Shape, region, along, offset, translate, past, length, tolerance)
    if not found:
        if f.get("_named_end") and round_ends_on():
            return _from_round(obj, f, base, region, along, offset, translate, past)
        raise ValueError("no flat face of the body gives the length of the offset end")
    if len(found) > 1 and f.get("_named_end"):          # the face the file names is one of them
        from . import named_face
        named = named_face.on(base.Shape, f["_named_end"])
        found = [row for row in found if "Face%d" % row[0] in named]
    if len(found) != 1:
        raise ValueError("%d flat faces of the body give the length of the offset end" % len(found))
    if any(_candidates(shape, region, along, offset, translate, past, length, tolerance) for shape in _elsewhere(obj)):
        raise ValueError("a flat face outside the body gives the length of the offset end too")
    number, point, normal, scale, shift = found[0]
    obj.Type = "UpToFace"
    obj.UpToFace = (base, ["Face%d" % number])
    obj.Offset = shift                 # both sides go past the face for a positive value
    _keep(obj, "App::PropertyBool", TRANSLATE,
          "Translate surface: the end is the face moved along the extrude direction "
          "(off: the face offset along its own normal)", translate, 2)
    if not translate and offset > 0:
        _keep(obj, "App::PropertyFloat", NORMAL_SCALE,
              "Axial distance per unit of normal distance at the last rebuild", scale, 2)
    obj.recompute(True)
    _check(obj, region, along, point + along * shift, normal, tolerance)


def round_ends_on():
    """FW_ROUND_OFFSET_END=0: an offset end from a round face is built as a length, as before."""
    return os.environ.get("FW_ROUND_OFFSET_END", "1") != "0"


def _alike(one, other):
    """Two faces of the same sphere, cylinder or cone (a cut can leave several)."""
    if type(one).__name__ != type(other).__name__:
        return False
    for name in ("Radius", "SemiAngle"):
        if abs(getattr(one, name, 0.0) - getattr(other, name, 0.0)) > 1e-7:
            return False
    if type(one).__name__ == "Sphere":
        return (one.Center - other.Center).Length < 1e-6
    away = other.Center - one.Center
    return one.Axis.cross(other.Axis).Length < 1e-9 and (away - one.Axis * away.dot(one.Axis)).Length < 1e-6


def _met(surface, region, along):
    """Where the extrusion of the outline's middle first meets the surface."""
    start = region.CenterOfMass
    points = surface.intersect(Part.Line(start, start + along))[0]
    ahead = sorted((App.Vector(p.X, p.Y, p.Z) - start).dot(along) for p in points)
    ahead = [d for d in ahead if d > 1e-6]
    if not ahead:
        raise ValueError("the named end face does not lie ahead of the profile")
    return start + along * ahead[0]


def stored_radius(stored, end, offset):
    """The radius of the round end, when the stored part has a face at that offset of the named sphere or cylinder on
    one side only. The flag Reverse offset doesn't tell when the extrusion starts at an offset beyond the face (AX 116 A:
    down to 10 below a sphere, with the flag of a boss that stops 10 before it). None when it isn't proven."""
    surface = end.Surface
    if type(surface).__name__ not in ("Sphere", "Cylinder"):
        return None
    found = set()
    for face in stored.Faces:
        other = face.Surface
        if type(other) is not type(surface):
            continue
        for radius in (surface.Radius - offset, surface.Radius + offset):
            if abs(other.Radius - radius) < 1e-6:
                same = surface.copy()
                same.Radius = radius
                if _alike(same, other):
                    found.add(radius)
    return found.pop() if len(found) == 1 else None


def _from_round(obj, f, base, region, along, offset, translate, past):
    """End obj at the true offset of the round face that the file names."""
    from . import named_face
    names = named_face.on(base.Shape, f["_named_end"])
    faces = [base.Shape.getElement(name) for name in names]
    if not faces or any(type(face.Surface).__name__ not in ROUND or not _alike(faces[0].Surface, face.Surface)
                        for face in faces):
        raise ValueError("the named end face of the offset end is not one round face of the body")
    surface = faces[0].Surface
    at = _met(surface, region, along)
    normal = surface.normal(*surface.parameter(at)).normalize()
    if abs(normal.dot(along)) < 0.05:
        raise ValueError("the profile only grazes the named end face of the offset end")
    if translate:
        obj.Type = "UpToFace"
        obj.UpToFace = (base, [names[0]])
        obj.Offset = offset if past else -offset
        _keep(obj, "App::PropertyBool", TRANSLATE,
              "Translate surface: the end is the face moved along the extrude direction "
              "(off: the face offset along its own normal)", True, 2)
        obj.recompute(True)
        if not obj.isValid() or obj.Shape.isNull():
            raise ValueError(obj.getStatusString())
        return
    if (normal.dot(along) > 0) != past:
        normal = -normal
    if f.get("_end_radius"):
        outward = at - surface.Center
        if type(surface).__name__ == "Cylinder":
            outward = outward - surface.Axis * outward.dot(surface.Axis)
        if (normal.dot(outward) > 0) != (f["_end_radius"] > surface.Radius):
            normal = -normal
    helper = _offset_surface(obj, base, names, offset, at + normal * offset, surface)
    binder = obj.getParentGeoFeatureGroup().newObject("PartDesign::ShapeBinder", "UpToSurfaceBinder")
    try:
        helper.Label = "%s (end)" % f["name"]
        binder.Label = "%s up to surface" % f["name"]
        binder.Support = [(helper, ("Face1",))]
        binder.Visibility = False
        binder.recompute()
        obj.Type = "UpToFace"
        obj.UpToFace = (binder, ["Face1"])
        obj.Offset = 0
        obj.recompute(True)
        if not obj.isValid() or obj.Shape.isNull():
            raise ValueError(obj.getStatusString() or "OCC can't end the extrusion on the offset face")
    except Exception:
        obj.UpToFace = None
        obj.Type = "Length"
        for made in (binder, helper):
            obj.Document.removeObject(made.Name)
        raise


def _offset_surface(obj, base, names, offset, through, surface):
    """FreeWorks' own Offset Surface of those faces, on the side where it runs through that point. It goes on past
    the faces' edges there, as the end of an extrusion does in SOLIDWORKS."""
    from swstyle import surfacepms
    helper = obj.Document.addObject("Part::FeaturePython", "Surface_Offset")
    try:
        surfacepms.SurfaceOffset(helper)
        helper.Faces = [(base, [name]) for name in names]
        helper.Distance = offset
        out = through - surface.Center
        if type(surface).__name__ != "Sphere":
            out = out - surface.Axis * out.dot(surface.Axis)
        helper.addProperty("App::PropertyVector", "SWEndSide", "Offset From Surface",
                           "The surface goes on past its faces on this side of its middle")
        helper.setEditorMode("SWEndSide", 2)
        helper.SWEndSide = out
        for flip in (False, True):
            helper.Flip = flip
            helper.recompute(True)
            if helper.isValid() and helper.Shape.Faces:
                end = helper.Shape.Faces[0].Surface
                if (end.value(*end.parameter(through)) - through).Length < 1e-6:
                    if App.GuiUp:
                        surfacepms.View(helper.ViewObject)
                    helper.Visibility = False
                    return helper
        raise ValueError("the named end face cannot be offset")
    except Exception:
        obj.Document.removeObject(helper.Name)
        raise


def _check(obj, region, along, point, normal, tolerance):
    """The built prism ends on the plane through point and has the volume that end gives."""
    if not obj.isValid() or obj.Shape.isNull():
        raise ValueError(obj.getStatusString())
    prism = obj.AddSubShape.copy()              # kept in the feature's own placement
    prism.Placement = obj.Placement.multiply(prism.Placement)
    reach = (point - region.CenterOfMass).dot(normal) / normal.dot(along)
    if not math.isclose(abs(prism.Volume), region.Area * reach, rel_tol=1e-6, abs_tol=1e-9):
        raise ValueError("the up-to-face end does not give the volume of the offset end")
    if not any(type(face.Surface).__name__ == "Plane" and face.Surface.Axis.cross(normal).Length < 1e-7
               and abs((face.Surface.Position - point).dot(normal)) <= tolerance for face in prism.Faces):
        raise ValueError("the up-to-face end is not on the plane of the offset end")
