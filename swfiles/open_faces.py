# SPDX-License-Identifier: LGPL-2.1-or-later
"""The faces a Shell leaves open, on the body as it is rebuilt.

They are gone from the stored body, so they can't be found by their names there, as the ends of extrusions are
(named_face.py).  The reader (sldtree/open_faces.py) says which extrusion made each of them, and whether it is one of
its ends or the side that stands on a certain segment of its sketch.
"""

import FreeCAD as App
import Part

from . import fwedges, picked_areas
from .sldtree.face_names import _COPIES

def _is_end(row):
    """True for an end face, False for a side. An end face has the number 0 or 1, a side counts from 1, and a class of
    names has only the one kind; None when the names of this class in the file don't tell."""
    numbers = {name[2] for name in row["names"] if name[3] == row["name"][3]}
    if row.get("end") is not None:  # another class of names of the same extrusion is that of its sides
        return row["end"]
    return True if 0 in numbers and max(numbers) < 2 else False if min(numbers) and max(numbers) > 1 else None


def _direction(o):
    """The way Direction 1 of the extrusion o runs."""
    way = o.Profile[0].Placement.Rotation.multVec(App.Vector(0, 0, 1))
    return -way if (o.TypeId == "PartDesign::Pocket") != bool(o.Reversed) else way


def _end(o, solid, number):
    """The faces at the end of the extrusion o: number 1 where Direction 1 ends, 0 at the other end."""
    way = _direction(o)
    flat = [(face, face.Vertexes[0].Point.dot(way)) for face in solid.Faces
            if isinstance(face.Surface, Part.Plane) and face.Surface.Axis.cross(way).Length < 1e-6]
    if not flat:
        return []
    far = max(at for _face, at in flat) if number else min(at for _face, at in flat)
    points = [vertex.Point.dot(way) for vertex in solid.Vertexes]
    if abs(far - (max(points) if number else min(points))) > 1e-5:
        # a round end: the faces that neither stand along the extrusion nor are its other, flat end
        return [face for face in solid.Faces if _faces_way(face, way if number else -way)]
    return [face for face, at in flat if abs(at - far) < 1e-5]


def _faces_way(face, way):
    u0, u1, v0, v1 = face.ParameterRange
    return all(face.normalAt(u0 + a * (u1 - u0), v0 + b * (v1 - v0)).dot(way) > 1e-3 for a in (.2, .5, .8) for b in (.2, .5, .8))


def _side(rebuilder, o, solid, segments):
    """The faces of the extrusion o that stand on these segments of its sketch."""
    sk = o.Profile[0]
    points = points_of(rebuilder, sk, segments[0]) if len(segments) == 1 else []
    way = _direction(o)
    return [face for face in solid.Faces if points and through(face, points)
            and not (isinstance(face.Surface, Part.Plane) and face.Surface.Axis.cross(way).Length < 1e-6)]


def points_of(rebuilder, sk, segment):
    """Three points along this segment of the sketch sk as the file has it, in the coordinates of the body; [] when the
    sketch has none with this index."""
    row = picked_areas._sketch_row(rebuilder, sk) or next((
        item["sketch"] for item in rebuilder.tree["features"]       # the copy that holds the areas a feature uses
        if item.get("sketch") and sk.Label.startswith(item["name"] + " ")), None)
    geometry = next((rebuilder.segment(item) for item in (row or {}).get("segments", ()) if item["index"] == segment), None)
    return [sk.Placement.multVec(point) for point in picked_areas._points(geometry.toShape())] if geometry else []


def through(face, points):
    """True when the surface of the face runs through all these points."""
    surface = face.Surface
    try:
        return all((surface.value(*surface.parameter(point)) - point).Length < 1e-4 for point in points)
    except Exception:           # a surface that can't be asked
        return False


def numbers_of(rebuilder, row):
    """The numbers of the faces of the solid so far that this row of the reader names; [] when there is none."""
    from .rebuild_api import _prism
    o = rebuilder.made.get(row["feature"])
    if o is None or o.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket") or o.AddSubShape.isNull():
        return []
    solid, is_end = _prism(o), _is_end(row)
    if is_end is None:
        return []
    picked = _end(o, solid, row["name"][2]) if is_end else _side(rebuilder, o, solid, row["segments"])
    return [number for number, face in enumerate(rebuilder.tip_shape().Faces, 1)
            if any(type(face.Surface) is type(other.Surface) and fwedges._on_surface(face, other)
                   and face.common(other).Area > 1e-3 * min(face.Area, other.Area) for other in picked)]


def _apart(face, other, distance):
    """True when the two faces are planes, or cylinders round one axis, that lie this far apart."""
    one, two = face.Surface, other.Surface
    if type(one) is not type(two) or not isinstance(one, (Part.Plane, Part.Cylinder)) or one.Axis.cross(two.Axis).Length > 1e-6:
        return False
    if isinstance(one, Part.Plane):
        return abs(abs((one.Position - two.Position).dot(two.Axis)) - distance) < 1e-5
    return (one.Center - two.Center).cross(two.Axis).Length < 1e-5 and abs(abs(one.Radius - two.Radius) - distance) < 1e-5


def walls_of(rebuilder, row):
    """As numbers_of, for a face that the Shell row["hops"][0] made opposite to a side of an extrusion."""
    from .rebuild_api import _prism
    o, shell = rebuilder.made.get(row["feature"]), rebuilder.made.get(row["hops"][0])
    thickness = getattr(shell, "Value", None)
    if o is None or thickness is None or o.TypeId != "PartDesign::Pad" or _is_end(row) is not False:
        return []
    sides = _side(rebuilder, o, _prism(o), row["segments"])
    return [number for number, face in enumerate(rebuilder.tip_shape().Faces, 1)
            if any(_apart(face, side, getattr(thickness, "Value", thickness)) for side in sides)]


def faces_for(rebuilder, f):
    """["Face<n>", ...] of the solid so far for the faces picked for the Shell f; None when one of them isn't found."""
    names = []
    for row in f["open_faces"]:
        found = ["Face%d" % number for number in numbers_of(rebuilder, row)]
        if not found:
            return None
        names += [name for name in found if name not in names]
    return names


def inward(rebuilder, f):
    """True when the walls that the Shell f made lie inside the solid so far, False when outside; None when no wall of
    it is left on the stored body to tell."""
    path = rebuilder.tree.get("source_path")
    stored = fwedges._stored(path) if path and f.get("shell_id") else None
    if stored is None:
        return None
    shape, votes = rebuilder.tip_shape(), []
    for owner, values in stored.values.items():
        if values[1] != f["shell_id"] or values[0] not in _COPIES or len(votes) >= 9:
            continue
        face = stored.shape(owner)
        point = _point_on(face) if face is not None else None
        if point is not None and not any(
                other.distToShape(Part.Vertex(point))[0] < 1e-4 for other in shape.Faces):
            votes.append(shape.isInside(point, 1e-5, False))
    return votes[0] if votes and len(set(votes)) == 1 else None


def _point_on(face):
    u0, u1, v0, v1 = face.ParameterRange
    for a, b in ((.5, .5), (.3, .6), (.7, .4), (.2, .2), (.8, .8)):
        point = face.valueAt(u0 + a * (u1 - u0), v0 + b * (v1 - v0))
        if face.isInside(point, 1e-6, True):
            return point
    return None
