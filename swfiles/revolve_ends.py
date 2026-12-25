"""Which way Direction 1 of a two-direction revolve turns, shown by the end faces of the stored solid.

The angles alone do not say it, and a revolve whose ends lie outside the material leaves the same solid both
ways round. An end face the revolve made stays in the solid at Direction 1's angle on one side of the profile
or at Direction 2's angle on the other, so the faces that are there tell the two ways apart.
Equal angles leave the same faces both ways round: then only the points the file draws the two angles between tell.
"""
from __future__ import annotations

import math

import FreeCAD as App
import Part

_FLAT = 1e-9          # 1 - |cos| between two planes taken as parallel
_SHARE = 1e-3         # part of the profile an end face must cover
_DRAWN = 1e-6         # mm, points of an angle dimension


def _ends(sense, angle, angle2):
    """[(turn from the profile in degrees, way the end looks)] of Direction 1 and Direction 2."""
    return [(sense * angle, sense), (-sense * angle2, -sense)]


def count(stored, region, point, axis, sense, angle, angle2, cut):
    """How many of the two ends made with sense lie on faces of the stored solid."""
    tolerance = 1e-6 * max(1.0, region.BoundBox.DiagonalLength)
    flat = [face for face in stored.Faces if type(face.Surface).__name__ == "Plane"]
    found = 0
    for turn, looks in _ends(sense, angle, angle2):
        end = region.copy()
        end.rotate(point, axis, turn)
        middle = end.CenterOfMass
        out = axis.cross(middle - point) * looks         # the way the turn goes on at that end
        if out.Length < 1e-9:
            continue
        out.normalize()
        out = -out if cut else out                       # the material of a cut lies past its end
        for face in flat:
            u, v = face.Surface.parameter(face.Vertexes[0].Point)
            normal = face.normalAt(u, v)
            if normal.dot(out) < 1.0 - _FLAT or abs((face.Vertexes[0].Point - middle).dot(out)) > tolerance:
                continue
            if abs(face.common(end).Area) > _SHARE * abs(end.Area):
                found += 1
                break
    return found


def shown(stored, sketch, axis_line, reversed_, angle, angle2, cut):
    """True when the stored solid has an end face of this revolve and fewer of the opposite one."""
    if stored is None or axis_line is None:
        return False
    wires = [Part.Wire(edges) for edges in Part.sortEdges(sketch.Shape.Edges)]
    region = Part.makeFace(wires, "Part::FaceMakerBullseye")
    point, axis = axis_line
    sense = -1 if reversed_ else 1
    own = count(stored, region, point, axis, sense, angle, angle2, cut)
    other = count(stored, region, point, axis, -sense, angle, angle2, cut)
    return own > other


def drawn(points, normal, axis_line, reversed_, angle, angle2):
    """True when the file draws both angles about this axis with Direction 1 on the side reversed_ gives."""
    if not points or axis_line is None:
        return False
    start, first, second, centre = (App.Vector(*point) for point in points)
    origin, axis = axis_line
    arm = start - centre
    if (centre - origin).cross(axis).Length > _DRAWN or abs(arm.dot(axis)) > _DRAWN or abs(arm.dot(normal)) > _DRAWN:
        return False
    sense = -1 if reversed_ else 1
    return all(App.Rotation(axis, turn).multVec(arm).distanceToPoint(end - centre) <= _DRAWN
               for turn, end in ((sense * angle, first), (-sense * angle2, second)))
