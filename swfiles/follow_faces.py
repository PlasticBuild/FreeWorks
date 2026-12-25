# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sketches drawn on a face of the part go with that face.

In SOLIDWORKS a sketch on a face moves when an earlier feature gets longer. The file gives the place of such a sketch,
but the rebuild only ties the ones on the far face of a simple blind boss to it (rebuild_api.follow_pad_cap). The others
stood still: after a longer first boss, a hole started inside the part, or a boss hung in the air as a second solid.

This runs once, after the tree is built and matches the file. A sketch that the file places on a face (sketch["on_face"])
is attached to the flat face it lies on (FlatFace, with the offset that keeps its place), on the feature that made that face.
The place of a Hole Wizard hole always is, unless the hole names a plane. Anything unclear stays as it was. Then the part is rebuilt once: when a sketch or a feature is not where it was, every
attachment made here is taken back.

Switch: Mod/FreeWorks ImportSketchesOnFaces (default on); FW_FOLLOW_FACES=0/1 wins.
"""
import os

import FreeCAD as App
import Part

V = App.Vector
NEAR = 1e-6         # mm: a face this near is the plane of the sketch
_HELPERS = ("PartDesign::Plane", "PartDesign::Line", "PartDesign::Point", "PartDesign::CoordinateSystem")


def on():
    flag = os.environ.get("FW_FOLLOW_FACES")
    if flag in ("0", "1"):
        return flag == "1"
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ImportSketchesOnFaces", True)


def _is_step(obj):
    return obj.isDerivedFrom("PartDesign::Feature") and obj.TypeId not in _HELPERS


def _by_script(step):
    """A step whose shape FreeWorks computes itself, such as an open cut. FreeCAD cannot follow the names of the faces it
    makes: after an edit with another number of faces, a sketch attached to one stops with an error."""
    return step.TypeId.endswith("Python")


def _flat_faces(step, cache):
    """[(name, normal, distance from the origin, face)] of the flat faces of a step."""
    if step.Name not in cache:
        rows = []
        for number, face in enumerate(step.Shape.Faces, 1):
            surface = face.Surface
            if isinstance(surface, Part.Plane):
                rows.append(("Face%d" % number, surface.Axis, surface.Axis.dot(surface.Position), face))
        cache[step.Name] = rows
    return cache[step.Name]


def _in_plane(step, normal, distance, cache):
    return [(name, face) for name, axis, at, face in _flat_faces(step, cache)
            if abs(abs(axis.dot(normal)) - 1) < 1e-10 and abs(at * (1 if axis.dot(normal) > 0 else -1) - distance) < NEAR]


def _profile_points(sketch):
    """Points of the sketch's own lines in the part."""
    points = []
    for index, curve in enumerate(sketch.Geometry):
        if sketch.getConstruction(index):
            continue
        try:
            edge = curve.toShape()
            if edge.ShapeType != "Edge":
                points.append(edge.Point)
                continue
            first, last = edge.FirstParameter, edge.LastParameter
            points.extend(edge.valueAt(first + t * (last - first)) for t in (0.0, 0.29, 0.53, 0.81))
        except Exception:
            continue
        if len(points) > 160:
            break
    return [sketch.Placement.multVec(p) for p in points]


def _on_face(face, points):
    """For each of the points that lies on the face, True."""
    around = App.BoundBox(face.BoundBox)
    around.enlarge(1e-4)
    return (True for p in points if around.isInside(p) and face.distToShape(Part.Vertex(p))[0] < 1e-5)


def _face_under(step, normal, distance, points, cache, lies=False):
    """(the one face of the step that the profile lies on, it does lie on it), or None.

    lies: it lies on a face of a later step. Then a face that it doesn't lie on isn't the same one, but another of that
    height, such as the top of the next boss."""
    faces = _in_plane(step, normal, distance, cache)
    if not faces:
        return None
    if len(faces) == 1:
        here = any(_on_face(faces[0][1], points))
        return (faces[0][0], here) if here or not lies else None
    ranked = sorted(((sum(_on_face(face, points)), face.Area, name) for name, face in faces), reverse=True)
    return (ranked[0][2], True) if ranked[0][0] else None


def _told(rebuilder, features, sketch, feature, user):
    """The plane of the face this sketch stands on, as (normal, height), or None when the file names no face.

    A Hole Wizard hole always stands on a face or a plane. The rebuild makes the sketch for its place again, so the face
    is the one in the plane of that sketch, unless the hole names a reference plane."""
    normal = sketch.Placement.Rotation.multVec(V(0, 0, 1))
    at = normal.dot(sketch.Placement.Base)
    if feature is None:
        if user is None or user.TypeId != "PartDesign::Hole":
            return None
        hole = next((features[name] for name, obj in rebuilder.made.items()
                     if name in features and getattr(obj, "Name", "") == user.Name), None)
        if hole is None or any(rebuilder.plane_feature(name) for name in hole.get("parents", [])):
            return None
        return normal, at
    face = (feature.get("sketch") or {}).get("on_face")
    if not face:
        return None
    way = normal.dot(V(*face["normal"]))
    if abs(abs(way) - 1) > 1e-9 or abs(at - (face["height"] if way > 0 else -face["height"])) > 1e-4:
        return None
    return normal, at


def _base_of(step):
    base = getattr(step, "BaseFeature", None)
    return base if base is not None and _is_step(base) else None


def _numbers(step):
    shape = step.Shape
    return (shape.Volume, shape.Area, len(shape.Faces), len(shape.Solids)) if not shape.isNull() else (0.0, 0.0, 0, 0)


def _alike(a, b):
    return a[2:] == b[2:] and all(abs(x - y) <= 1e-7 * max(1.0, abs(x)) for x, y in zip(a[:2], b[:2]))


def attach(rebuilder, tree):
    """Attaches the sketches of a finished tree. Returns [(sketch, step, face name)]."""
    if not on():
        return []
    body, doc = rebuilder.body, rebuilder.body.Document
    group = list(body.Group)
    names = {f["name"]: f for f in tree["features"]}
    of_tree = {obj.Name: names[name] for name, obj in rebuilder.made.items() if name in names and hasattr(obj, "Name")}
    _tie_corners(rebuilder, group)
    cache, made = {}, []
    before = {o.Name: _numbers(o) for o in group if _is_step(o)}
    for sketch in group:
        if (sketch.TypeId != "Sketcher::SketchObject" or str(sketch.MapMode) != "Deactivated" or sketch.ExpressionEngine
                or sketch.ExternalGeometry or getattr(sketch, "FwConvertedSupport", None) is not None):
            continue
        users = [o for o in group if _is_step(o) and sketch in o.OutList]
        told = _told(rebuilder, names, sketch, of_tree.get(sketch.Name), users[0] if users else None)
        if told is None:
            continue
        normal, distance = told
        step = _base_of(users[0]) if users else None
        if step is None:
            earlier = [o for o in group[:group.index(sketch)] if _is_step(o)]
            step = earlier[-1] if earlier else None
        while step is not None and (step.Shape.isNull() or sketch in step.OutListRecursive):
            step = _base_of(step)
        points, found, lies = _profile_points(sketch), None, False
        while step is not None:
            under = _face_under(step, normal, distance, points, cache, lies)
            if under is None:
                break
            face, lies = under
            found = (step, face)                            # go back to the feature that made the face
            step = _base_of(step)
        if found is None or _by_script(found[0]):
            continue
        placement = App.Placement(sketch.Placement)
        try:
            sketch.AttachmentSupport = [(found[0], [found[1]])]
            sketch.MapMode = "FlatFace"
            sketch.AttachmentOffset = sketch.Placement.inverse().multiply(placement)
            kept = _same_place(sketch.Placement, placement)
        except Exception:
            kept = False
        if kept:
            made.append((sketch, found[0], found[1], placement))
        else:
            _undo(sketch, placement)
    if made:
        doc.recompute()
        if not (all(_same_place(sketch.Placement, placement) for sketch, _step, _face, placement in made)
                and all(doc.getObject(name).isValid() and _alike(old, _numbers(doc.getObject(name)))
                        for name, old in before.items())):
            for sketch, _step, _face, placement in made:
                _undo(sketch, placement)
            doc.recompute()
            rebuilder.note(body.Label, "sketches on faces left fixed", reason="the part changed")
            return []
    for sketch, step, face, _placement in made:
        rebuilder.note(sketch.Label, "sketch attached", to=step.Label, face=face)
    return [(sketch, step, face) for sketch, step, face, _placement in made]


def _tie_corners(rebuilder, group):
    """A fillet corner the rebuild made as a web along the edge (rebuild_api.line_fillet) ends on the wall the edge ran
    into. Its end is tied to that flat face, so that no gap opens when the wall moves. Kept when the part is as near
    to the file's as before."""
    body, doc = rebuilder.body, rebuilder.body.Document
    steps = [o for o in group if _is_step(o)]

    def off():
        return abs(body.Shape.Volume - rebuilder.ref_vol)

    for step in steps:
        if (not step.Label.endswith(" (corner)") or step.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket")
                or str(step.Type) != "Length"):
            continue
        sketch = step.Profile[0] if isinstance(step.Profile, tuple) else step.Profile
        normal = sketch.Placement.Rotation.multVec(V(0, 0, 1))
        points = [p + normal * step.Length.Value for p in _profile_points(sketch)]
        distance = normal.dot(sketch.Placement.Base) + step.Length.Value
        cache, base, found, lies = {}, _base_of(step), None, False
        while base is not None:
            under = _face_under(base, normal, distance, points, cache, lies)
            if under is None:
                break
            found, lies, base = (base, under[0]), under[1], _base_of(base)
        if found is None or _by_script(found[0]):
            continue
        before, solids = off(), len(body.Shape.Solids)
        step.UpToFace = (found[0], [found[1]])
        step.Type = "UpToFace"
        doc.recompute()
        if (all(o.isValid() for o in steps) and body.Shape.isValid() and len(body.Shape.Solids) == solids
                and off() <= before + 1e-7 * rebuilder.ref_vol):
            rebuilder.note(step.Label, "end attached", to=found[0].Label, face=found[1])
        else:
            step.Type = "Length"
            step.UpToFace = None
            doc.recompute()


def _same_place(a, b):
    return (a.Base - b.Base).Length < 1e-7 and a.Rotation.isSame(b.Rotation, 1e-9)


def _undo(sketch, placement):
    sketch.MapMode = "Deactivated"
    sketch.AttachmentSupport = None
    sketch.AttachmentOffset = App.Placement()
    sketch.Placement = placement
