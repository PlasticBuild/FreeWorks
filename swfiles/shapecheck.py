# SPDX-License-Identifier: LGPL-2.1-or-later
"""Where a rebuilt SOLIDWORKS part is not the solid saved in its file, for the message on opening.

A tree is shown when its volume is within half a percent of the file's (part.TOLERANCE), or two percent when a fillet,
chamfer or thread is missing. A difference that no feature is named for was not told to anyone: a round that ends in
another way than SOLIDWORKS' own, for example. OCC's volume alone can't tell, it is off by as much on some sound solids
(CrutchPart4: 0.47 %). So the faces that the two solids don't share are compared point by point.

Switch ShapeNotice (Mod/FreeWorks, on) or FW_SHAPE_NOTICE=0/1."""
import os
import time

import FreeCAD as App
import Part

GATE = 1e-4                     # share of the volume from which the faces are compared
LEAST = 0.02                    # mm: a distance that is worth a word
SECONDS = 4.0                   # the comparison takes no longer
SPOTS = (0.12, 0.37, 0.63, 0.88)


def _enabled():
    flag = os.environ.get("FW_SHAPE_NOTICE")
    if flag in ("0", "1"):
        return flag == "1"
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShapeNotice", True)


def _alone(faces, others):
    """The faces that have no twin: the same area and the same centre."""
    rows = sorted((face.Area, index) for index, face in enumerate(others))
    centres = [face.CenterOfMass for face in others]
    out, start = [], 0
    for area, face in sorted(((face.Area, face) for face in faces), key=lambda row: row[0]):
        near = 1e-5 * area + 1e-7
        while start < len(rows) and rows[start][0] < area - near:
            start += 1
        k, centre, twin = start, face.CenterOfMass, False
        while k < len(rows) and rows[k][0] <= area + near and not twin:
            twin = (centres[rows[k][1]] - centre).Length < 1e-3
            k += 1
        if not twin:
            out.append(face)
    return out


def _points(face):
    u0, u1, v0, v1 = face.ParameterRange
    spots = [(u0 + a * (u1 - u0), v0 + b * (v1 - v0)) for a in SPOTS for b in SPOTS]
    return [face.valueAt(u, v) for u, v in spots if face.isPartOfDomain(u, v)]


def _box_distance(box, p):
    return App.Vector(max(box.XMin - p.x, 0, p.x - box.XMax), max(box.YMin - p.y, 0, p.y - box.YMax),
                      max(box.ZMin - p.z, 0, p.z - box.ZMax)).Length


def _distance(p, faces, enough=0.0):
    """From the point to the nearest of [(box, face)]; not measured further when it is less than enough."""
    best, vertex = float("inf"), Part.Vertex(p)
    for away, _index, face in sorted((_box_distance(box, p), index, face) for index, (box, face) in enumerate(faces)):
        if away >= best or best < enough:
            break
        best = min(best, face.distToShape(vertex)[0])
    return best


def difference(shape, reference, err, steps=()):
    """(mm, name): how far the shape is from the reference at the worst place found, and the label of the step whose
    face is there, when it is a fillet, chamfer, shell or draft ("" otherwise); None when they are the same as far as
    can be seen. ``err`` is the volume that only one of the two has, as the rebuild measured it; ``steps`` are the
    features in tree order."""
    if reference is None or shape is None or not _enabled() or err < GATE * abs(reference.Volume):
        return None
    try:
        stop = time.monotonic() + SECONDS
        ours, theirs = _alone(shape.Faces, reference.Faces), _alone(reference.Faces, shape.Faces)
        worst, where, mine = 0.0, None, False
        for faces, other, own in ((ours, reference, True), (theirs, shape, False)):
            boxed = [(face.BoundBox, face) for face in other.Faces]
            half = stop if not own else time.monotonic() + SECONDS / 2
            # small faces first: a round that is not right is smaller than the walls beside it
            for face in sorted(faces, key=lambda face: face.Area):
                for p in _points(face):
                    away = _distance(p, boxed, LEAST)
                    if away > worst:
                        worst, where, mine = away, p, own
                if time.monotonic() > half:
                    break
        if worst < LEAST:
            return None
        name = ""
        if not mine:                    # a face of the file's solid: the face of ours that is nearest to that place
            where = shape.distToShape(Part.Vertex(where))[1][0][0]
        for step in steps:              # the first one that has this face made it
            boxed = [(face.BoundBox, face) for face in step.Shape.Faces]
            if boxed and _distance(where, boxed) < 1e-4:
                name = step.Label if step.isDerivedFrom("PartDesign::DressUp") else ""
                break
        return worst, name
    except Exception as exc:
        App.Console.PrintLog("FreeCAD files: faces not compared (%s)\n" % exc)
        return None
