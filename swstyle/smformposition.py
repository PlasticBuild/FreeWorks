# SPDX-License-Identifier: LGPL-2.1-or-later
"""The positions of a Form Tool Feature, kept in a sketch on the placement face.

SolidWorks keeps them so: the page's Position part is a sketch of points, which take dimensions and relations to the
part's edges. A click on the face adds a point; Edit Sketch opens the sketch. A form made before this keeps its positions
as plain points until its sketch is asked for.
"""
import FreeCAD as App
import FreeCADGui as Gui
import Part

from . import naming

GROUP = "Forming Tool"


def add_props(obj):
    if "PositionSketch" not in obj.PropertiesList:
        obj.addProperty("App::PropertyLink", "PositionSketch", GROUP, "The sketch with the tool's positions as points")
        obj.setEditorMode("PositionSketch", 1)


def sketch_of(obj):
    return getattr(obj, "PositionSketch", None)


def _indexes(sketch):
    return [i for i, g in enumerate(sketch.Geometry) if g.TypeId == "Part::GeomPoint" and not sketch.getConstruction(i)]


def points(sketch):
    """The sketch's points, in the body's coordinates."""
    place = sketch.Placement
    return [place.multVec(App.Vector(sketch.Geometry[i].X, sketch.Geometry[i].Y, 0)) for i in _indexes(sketch)]


def _face_name(obj):
    from .smformingtool import _face_at
    from .smnormalcut import baked
    shape = baked(obj.BaseFeature.Shape)
    face = _face_at(shape, obj.FacePoint, obj.FaceNormal)
    return next(("Face%d" % i for i, f in enumerate(shape.Faces, 1) if face is not None and f.isSame(face)), None)


def _attach(obj, sketch):
    name = _face_name(obj)
    if name is None:
        raise ValueError("The placement face is no longer there.")
    sketch.AttachmentSupport = (obj.BaseFeature, [name])
    sketch.MapMode = "FlatFace"
    sketch.recompute()


def put(obj, places):
    """The positions, in the body's coordinates: the points of the sketch that are at one of them stay, with their
    dimensions; the others go."""
    from .smformingtool import _body_of
    add_props(obj)
    sketch = sketch_of(obj)
    doc = obj.Document
    if sketch is None:
        sketch = doc.addObject("Sketcher::SketchObject", "Sketch")
        _body_of(obj).insertObject(sketch, obj)
        sketch.Label = naming.next_label(doc, "Sketch")
        sketch.ViewObject.Visibility = False
        _attach(obj, sketch)
        obj.PositionSketch = sketch
    left = list(places)
    for i in reversed(_indexes(sketch)):
        at = sketch.Placement.multVec(App.Vector(sketch.Geometry[i].X, sketch.Geometry[i].Y, 0))
        same = next((p for p in left if (p - at).Length < 1e-6), None)
        if same is None:
            sketch.delGeometry(i)
        else:
            left.remove(same)
    into = sketch.Placement.inverse()
    for p in left:
        q = into.multVec(p)
        sketch.addGeometry(Part.Point(App.Vector(q.x, q.y, 0)), False)


def new_face(obj, place):
    """Another placement face was picked: the sketch goes there, with one point."""
    sketch = sketch_of(obj)
    if sketch is not None:
        sketch.deleteAllGeometry()
        _attach(obj, sketch)
    put(obj, [place])


def edit(name, sketch_name):
    """Opens the sketch (after the page has closed)."""
    doc = App.listDocuments().get(name)
    if doc is not None and doc.getObject(sketch_name) is not None and not Gui.Control.activeDialog():
        Gui.getDocument(name).setEdit(doc.getObject(sketch_name), 0)
