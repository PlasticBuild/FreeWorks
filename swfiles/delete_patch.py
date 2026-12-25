# SPDX-License-Identifier: LGPL-2.1-or-later
"""Editable healing of a selected straight cylindrical through bore."""

from math import isclose, pi

import FreeCAD as App
import Part

MODE_NAMES = ("Delete", "Delete and Patch", "Delete and Fill", "Delete and Fill with tangent fill")


def feature_mode(feature):
    mode = MODE_NAMES[:3].index(getattr(feature, "Option", MODE_NAMES[1]))
    return 3 if mode == 2 and getattr(feature, "TangentFill", False) else mode


def close(a,b):
    return isclose(a,b,rel_tol=0,abs_tol=1e-7)


def cylinder_data(face):
    surface = face.Surface
    if not isinstance(surface,Part.Cylinder) or not close(abs(surface.Axis.z),1):
        return None
    return surface.Center.x,surface.Center.y,surface.Radius


def same_circle(first,second):
    return first is not None and all(close(a,b) for a,b in zip(first,second,strict=True))


def cylinder(shape, circle):
    x,y,radius = circle
    bounds = shape.BoundBox
    return Part.makeCylinder(radius,bounds.ZLength,App.Vector(x,y,bounds.ZMin))


def stock_cap(shape, face):
    if not isinstance(face.Surface, Part.Plane):
        return None
    box, bounds = shape.BoundBox, face.BoundBox
    for side, height in (("top", box.ZMax), ("bottom", box.ZMin)):
        if close(bounds.ZMin, height) and close(bounds.ZMax, height):
            return side
    return None


def is_top_plane(shape, face):
    return stock_cap(shape, face) == "top"


def seed_plate(result, circles):
    bounds = result.BoundBox
    if not (close(bounds.XMin, 0) and close(bounds.YMin, 0) and close(bounds.ZMin, 0)):
        raise ValueError("The measured Delete Face plate must start at the origin")
    seed = Part.makeBox(bounds.XLength, bounds.YLength, bounds.ZLength)
    for circle in circles:
        seed = seed.cut(cylinder(seed, circle))
    return seed


def seed_reference(result, op):
    mode = op.get("delete_face_mode", 1)
    if mode != 1:
        selected = op["patch_expected"]
        seed = seed_plate(result, op["patch_candidates"])
        wall = seed.getElement(face_name(seed, selected))
        if not matches_result(delete_face(seed, wall, mode), result, mode):
            raise ValueError("The native result does not identify the original Delete Face cut")
        return seed, selected
    if result.isNull() or not result.isValid() or len(result.Solids)!=1:
        raise ValueError("Delete and Patch requires one exact native result solid")
    observed = [row for face in result.Faces if (row:=cylinder_data(face)) is not None]
    candidates = op["patch_candidates"]
    missing = [row for row in candidates if not any(same_circle(face,row) for face in observed)]
    if len(missing)!=1 or len(observed)!=len(candidates)-1:
        raise ValueError("The native solid does not identify one deleted bore")
    selected, = missing
    if op["patch_expected"] is not None and not same_circle(selected,op["patch_expected"]):
        raise ValueError("Stored face-axis selection disagrees with the native solid")
    seed = result.cut(cylinder(result,selected)).removeSplitter()
    if not seed.isValid() or len(seed.Solids)!=1 or len(seed.Faces)!=len(result.Faces)+1:
        raise ValueError("The editable bore could not be restored in the upstream seed")
    return seed,selected


def face_name(shape, selection):
    possible = [f"Face{index}" for index, face in enumerate(shape.Faces,1)
                if (stock_cap(shape, face) == selection if isinstance(selection, str)
                    else same_circle(cylinder_data(face), selection))]
    if len(possible)!=1:
        raise ValueError("Expected one matching face in the editable upstream cut")
    return possible[0]


def selected_face(feature):
    source, subnames = feature.SelectedFace
    if source!=feature.BaseFeature or len(subnames)!=1:
        raise ValueError("Select one supported face on the previous editable cut")
    return source.Shape.getElement(subnames[0])


def delete_face(shape, face, mode):
    selected = cylinder_data(face)
    if mode == 3 and stock_cap(shape, face) and len(face.Wires) == 3:
        keep = [other for other in shape.Faces if not other.isSame(face)]
        cap = Part.makeFace(face.Wires, "Part::FaceMakerBullseye")
        from swstyle import sewtol
        joined = sewtol.joined(keep, fresh=[cap])
        shell, = joined.Shells
        if shell.isClosed():
            filled = Part.Solid(shell)
            if filled.Volume < 0:
                filled.reverse()
            if matches_result(filled, shape, mode):
                return filled
        raise ValueError("Filling the stock cap did not recover the validated planar boundary")
    if selected is None or not close(face.BoundBox.ZLength, shape.BoundBox.ZLength):
        raise ValueError("Delete Face requires a straight cylindrical through bore")
    if mode == 1:
        result = shape.fuse(cylinder(shape, selected)).removeSplitter()
        expected = shape.Volume + pi * selected[2] ** 2 * shape.BoundBox.ZLength
        if (not result.isValid() or len(result.Solids) != 1 or not close(result.Volume, expected)
                or len(result.Faces) != len(shape.Faces) - 1):
            raise ValueError("Patching the selected bore did not recover a valid single body")
        return result

    keep, fresh = [other for other in shape.Faces if not other.isSame(face)], []
    if mode in (2, 3):
        # Here both contact rims are coaxial circles in parallel planes.
        # The native Fill surface spans these rims and retains the through bore.
        wall, = (item for item in cylinder(shape, selected).Faces if cylinder_data(item) is not None)
        fresh.append(wall)
    from swstyle import sewtol
    joined = sewtol.joined(keep, fresh=fresh)
    shell, = joined.Shells
    if mode == 0 and not shell.isClosed() and shell.isValid() and len(shell.Faces) == len(shape.Faces) - 1:
        return shell
    if mode in (2, 3) and shell.isClosed():
        filled = Part.Solid(shell)
        if filled.Volume < 0:
            filled.reverse()
        if filled.isValid() and close(filled.Volume, shape.Volume) and len(filled.Faces) == len(shape.Faces):
            return filled
    raise ValueError("The selected cylindrical wall did not produce the expected Delete Face result")


def matches_result(actual, expected, mode):
    if actual is None or actual.isNull() or not actual.isValid() or len(actual.Faces) != len(expected.Faces):
        return False
    if mode != 0:
        from .body_transform import matches_solid

        return matches_solid(actual, expected)
    if (actual.Solids or expected.Solids or len(actual.Shells) != 1 or len(expected.Shells) != 1
            or actual.Shells[0].isClosed() or expected.Shells[0].isClosed()):
        return False
    unmatched = list(expected.Faces)
    for face in actual.Faces:
        candidates = [index for index, other in enumerate(unmatched)
                      if type(face.Surface) is type(other.Surface) and close(face.Area, other.Area)
                      and (face.CenterOfMass - other.CenterOfMass).Length < 1e-7]
        if len(candidates) != 1:
            return False
        unmatched.pop(candidates[0])
    for shell, other in ((actual, expected), (expected, actual)):
        for edge in shell.Edges:
            start, end = edge.FirstParameter, edge.LastParameter
            for number in range(9):
                point = edge.valueAt(start + (end - start) * number / 8)
                if other.distToShape(Part.Vertex(point))[0] > 1e-6:
                    return False
    return True


class DeletePatch:
    def __init__(self, feature, source, subname, mode=1):
        group = MODE_NAMES[mode]
        feature.addProperty("App::PropertyLinkSub","SelectedFace",group,
                            "The selected face of the preceding cut")
        feature.SelectedFace = (source,[subname])
        self._setup_mode(feature, mode)
        feature.Proxy = self

    def _setup_mode(self, feature, mode):
        if "Option" not in feature.PropertiesList:
            feature.addProperty("App::PropertyEnumeration","Option","Delete Face","The native Delete Face mode")
            feature.Option = list(MODE_NAMES[:3])
            feature.Option = MODE_NAMES[2 if mode == 3 else mode]
        if "TangentFill" not in feature.PropertiesList:
            feature.addProperty("App::PropertyBool", "TangentFill", "Delete Face",
                                "Use tangent fill when the option is Delete and Fill")
            feature.TangentFill = mode == 3

    def onDocumentRestored(self, feature):
        self._setup_mode(feature, 1)

    def execute(self, feature):
        feature.Shape = delete_face(feature.BaseFeature.Shape, selected_face(feature), feature_mode(feature))

    def dumps(self):
        return None

    def loads(self, _state):
        pass
