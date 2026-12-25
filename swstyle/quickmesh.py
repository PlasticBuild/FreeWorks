# SPDX-License-Identifier: LGPL-2.1-or-later
"""Quicker display meshes for flat parts with many holes. OpenCascade ships two ways to triangulate a face;
its default one takes seconds on a flat face with hundreds of holes (13 s on a plate with 400 at FreeWorks'
8° curves), the other ("Delabella") makes the same number of triangles there about ten times faster. That one
goes wrong on some other shapes (it can leave an extruded curved face out), so it is used only while a page
builds or shows a part made of plain surfaces with such a face, and every face is checked for its mesh after.
OpenCascade reads the choice from the environment at each mesh. Switch QuickHoleMesh (on)."""

import contextlib
import os

import FreeCAD as App

KEY = "CSF_MeshAlgo"
HOLES = 20      # a flat face with this many outlines is worth it
_PLAIN = ("Plane", "Cylinder", "Cone", "Sphere", "Toroid")
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("QuickHoleMesh", True)
    except Exception:
        return True


def few_others():
    """How many faces of other surfaces a part may have when its mesh is measured after (QuickMeshMeasured, on)."""
    on_ = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("QuickMeshMeasured", True)
    return 200 if on_ else 0


def _odd(face):
    """A face the quick way can get wrong: one that is no plain surface, or a cone cut by anything but circles and
    straight lines (a bolt head's chamfer), which it can fold."""
    kind = type(face.Surface).__name__
    return kind not in _PLAIN or kind == "Cone" and any(
        not e.Degenerated and type(e.Curve).__name__ not in ("Line", "LineSegment", "Circle") for e in face.Edges)


def fits(shape, others=0):
    """A flat face with many holes, and no more than others faces the quick way can get wrong (the ends of a round that
    runs into holes)."""
    many = False
    for face in shape.Faces:
        if _odd(face):
            others -= 1
            if others < 0:
                return False
        elif not many and type(face.Surface).__name__ == "Plane":
            many = face.countElement("Wire") >= HOLES
    return many


@contextlib.contextmanager
def using(shape, others=0):
    """Meshes made inside are quick ones when the shape fits; the choice is always put back. others: see fits, only
    for a caller that asks whole() after."""
    quick = False
    try:
        quick = on() and shape is not None and KEY not in os.environ and fits(shape, others)
    except Exception as error:
        _fw_log("quickmesh.py:fits", error)
    if quick:
        os.environ[KEY] = "delabella"
    try:
        yield quick
    finally:
        if quick:
            os.environ.pop(KEY, None)


def _covered(face):
    """The triangles of a curved face have its area: none missing, none folded over."""
    points, triangles = face.tessellate(1e4)            # only reads the triangles the face has
    area = sum((points[b] - points[a]).cross(points[c] - points[a]).Length for a, b, c in triangles) / 2.0
    return abs(area - face.Area) < 0.03 * face.Area


def whole(shape):
    """Every face has its triangles, and a face the quick way can get wrong has them over all its area."""
    return all(face.countTriangles() > 0 and (not _odd(face) or _covered(face)) for face in shape.Faces)


def check(meshed):
    """A shown feature that got a quick mesh: made again the default way should a face be without its triangles."""
    try:
        view = meshed.ViewObject
        if view.Visibility and not whole(meshed.Shape):
            fine = float(view.AngularDeflection)
            view.AngularDeflection = fine * 1.01        # a changed setting meshes it again
            view.AngularDeflection = fine
    except Exception as error:
        _fw_log("quickmesh.py:check", error)


def show(obj, tip=None):
    """Shows a feature (or a Body, which shows and meshes its tip), meshing it the quick way where that
    fits; made again the default way should a face be left without triangles."""
    meshed = tip if tip is not None else obj
    with using(getattr(meshed, "Shape", None), few_others()) as quick:
        obj.ViewObject.Visibility = True
    if quick:
        check(meshed)
