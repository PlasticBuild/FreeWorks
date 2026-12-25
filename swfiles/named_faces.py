# SPDX-License-Identifier: LGPL-2.1-or-later
"""The faces of the body so far that a name of the file means, by the feature that made them.

A Fillet names the faces beside its edges. fwedges.py finds them by their names on the stored body, but a face that a
later feature took away is not there any more. The reader (sldtree/named_faces.py) says which end of which extrusion a
name means, or which segment of the sketch its side stands on; the extrusion itself is already rebuilt.
"""

import Part

from . import fwedges, open_faces


def _revolved_side(rebuilder, o, solid, segment):
    """The faces of the revolve o that this segment of its sketch swept."""
    points = open_faces.points_of(rebuilder, o.Profile[0], segment)
    return [face for face in solid.Faces if points and open_faces.through(face, points)]


def _drafted(rebuilder, faces):
    """These faces, and what a Draft since then has made of them."""
    faces = list(faces)
    for old, new in rebuilder.__dict__.get("_drafted_faces", ()):
        if any(type(old.Surface) is type(face.Surface) and fwedges._on_surface(old, face) for face in faces):
            faces.append(new)
    return faces


def drafted_walls(rebuilder, name):
    """The indexes in tip_shape().Faces of all the faces that a Parting Line draft has made of the wall with this name."""
    walls = [face for names, faces in rebuilder.__dict__.get("_drafted_walls", ()) if tuple(name[:4]) in names
             and (len(name) < 5 or len(name[4]) == 1) for face in faces]
    if not walls:
        return set()
    found = set()
    for index, face in enumerate(rebuilder.tip_shape().Faces):
        u0, u1, v0, v1 = face.ParameterRange
        points = [face.valueAt(u0 + a * (u1 - u0), v0 + b * (v1 - v0)) for a in (.2, .5, .8) for b in (.2, .5, .8)]
        points = [Part.Vertex(point) for point in points if face.isInside(point, 1e-6, True)]
        if points and any(type(face.Surface) is type(wall.Surface) and wall.BoundBox.intersect(face.BoundBox)
                          and all(wall.distToShape(point)[0] < 1e-4 for point in points) for wall in walls):
            found.add(index)
    return found


def _mirror_plane(rebuilder, told, hops):
    """The plane (point, normal) of the Mirror that this name goes through on its way to the feature itself, or None."""
    label = told.get("mirrors", {}).get(hops[0][0])
    row = next((item for item in rebuilder.tree["features"] if item["name"] == label), None)
    if row is None or rebuilder.made.get(label) is None:
        return None
    return (rebuilder._file_mirror_plane(row) or (None, None))[1]


def _loft_side(rebuilder, loft, name):
    """[the side of this Loft along guide curves that the name means]. The stored body has the face, but ours is up to a few
    tenths of a millimetre beside it: SOLIDWORKS bends the sides a little differently where a guide ends beside a profile.
    The name says that it is a side of this Loft, so only which one is left to tell: the one that is far nearer than all others."""
    from .rebuild_api import _prism
    stored = fwedges._stored(rebuilder.tree.get("source_path"))
    if stored is None or len(name) < 5:
        return []
    solid = _prism(loft)
    sides = [face for face in solid.Faces if type(face.Surface).__name__ == "BSplineSurface"]
    found = set()
    for face in stored.named(*name[3:]) or ():
        points = [Part.Vertex(p) for edge in face.Edges for p in edge.discretize(7)]
        away = sorted((sum(side.distToShape(p)[0] for p in points) / len(points), number) for number, side in enumerate(sides))
        if not away or away[0][0] > 0.01 * solid.BoundBox.DiagonalLength or len(away) > 1 and away[1][0] < 5 * away[0][0]:
            return []
        found.add(away[0][1])
    return [sides[number] for number in found] if len(found) == 1 else []


def find(rebuilder, name):
    """The indexes in tip_shape().Faces of the faces that this name means: (feature, stamp, number, class, hops, ...).
    Empty when that isn't sure. A name of several hops is a copy's: only those of one Mirror are looked for."""
    from .rebuild_api import _prism
    told = rebuilder.tree.get("named_faces") or {}
    maker = told.get("makers", {}).get(name[0])
    kind = told.get("classes", {}).get(name[3])
    loft = rebuilder.made.get(told.get("lofts", {}).get(name[0]))
    if loft is not None and hasattr(loft, "FwGuideGap") and loft.AddSubShape.Solids:
        return _in_tip(rebuilder, _drafted(rebuilder, _loft_side(rebuilder, loft, name)))
    hops = name[4] if len(name) > 4 else ()
    plane = _mirror_plane(rebuilder, told, hops) if len(hops) == 2 else None
    if maker is None or kind is None or len(hops) > 1 and plane is None:
        return set()
    o = rebuilder.made.get(maker["feature"])
    if o is None or getattr(o, "AddSubShape", None) is None or o.AddSubShape.isNull():
        return set()
    segment = maker["segments"].get(name[2])
    if o.TypeId in ("PartDesign::Pad", "PartDesign::Pocket"):
        if kind == "end":
            picked = open_faces._end(o, _prism(o), name[2])
        else:
            picked = [] if segment is None else open_faces._side(rebuilder, o, _prism(o), [segment])
    elif o.TypeId in ("PartDesign::Revolution", "PartDesign::Groove") and kind == "side" and segment is not None:
        picked = _revolved_side(rebuilder, o, _prism(o), segment)
    else:
        return set()
    if plane is not None:
        picked = [face.mirror(*plane) for face in picked]
    return _in_tip(rebuilder, _drafted(rebuilder, picked))


def _in_tip(rebuilder, picked):
    """The indexes in tip_shape().Faces of what is left of these faces."""
    return {index for index, face in enumerate(rebuilder.tip_shape().Faces)
            if any(type(face.Surface) is type(other.Surface) and fwedges._on_surface(face, other)
                   and _share_area(face, other) for other in picked)}


def _share_area(face, other):
    try:
        return face.common(other).Area > 1e-3 * min(face.Area, other.Area)
    except Part.OCCError:
        return False
