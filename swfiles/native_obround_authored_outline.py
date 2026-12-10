# SPDX-License-Identifier: LGPL-2.1-or-later
"""Identify an independently drawn patterned obround by its three driving selections."""
from math import dist, isclose, pi

from .native_body_position import require


STANDARD_POINTS_MM = ((0.,-5.),(20.,-5.),(20.,0.),(20.,5.),(0.,5.),(0.,0.))


def outline_roles(sketch):
    curves = list(sketch.Geometry)
    selections = {}
    for index, constraint in enumerate(sketch.Constraints):
        if constraint.Type in ("Distance", "Radius", "Diameter"):
            require(constraint.Type not in selections, "Ambiguous obround sketch dimensions")
            selections[constraint.Type] = (index, constraint.First)
    require(set(selections) == {"Distance", "Radius", "Diameter"} and len(curves) == 5
            and all(not sketch.getConstruction(i) for i in range(5))
            and all(0 <= i < 5 for _, i in selections.values()), "The three original stock dimensions are required")
    lower, right, hole = (selections[k][1] for k in ("Distance", "Radius", "Diameter"))
    lines = [i for i, curve in enumerate(curves) if curve.TypeId == "Part::GeomLineSegment"]
    arcs = [i for i, curve in enumerate(curves) if curve.TypeId == "Part::GeomArcOfCircle"]
    require(len(lines) == len(arcs) == 2 and lower in lines and right in arcs
            and curves[hole].TypeId == "Part::GeomCircle", "The stock drivers must select the lower rail, right cap and bore")
    upper, = [i for i in lines if i != lower]
    left, = [i for i in arcs if i != right]
    require(all(dist(curves[i].Axis, (0, 0, 1)) < 1e-9 for i in (right, left, hole))
            and abs(curves[hole].Center.z) < 1e-9 and isclose(curves[right].Radius, 5, rel_tol=0, abs_tol=1e-8)
            and all(pi/2 < curves[i].LastParameter - curves[i].FirstParameter < 3*pi/2 for i in arcs),
            "The stock sketch requires two outward XY arcs and a 5 mm driving right radius")
    loop = (lower, right, upper, left)
    require(all(dist(curves[i].EndPoint, curves[j].StartPoint) < 1e-8
                for i, j in zip(loop, loop[1:] + loop[:1])), "The directed obround sketch must form one closed outer loop")
    points = (curves[lower].StartPoint, curves[lower].EndPoint, curves[right].Center,
              curves[upper].StartPoint, curves[upper].EndPoint, curves[left].Center)
    require(all(abs(p.z) < 1e-9 for p in points), "The obround sketch must lie in XY")
    span = sketch.getDatum(selections["Distance"][0]).Value
    require(isclose(dist(points[0], points[1]), span, abs_tol=1e-8, rel_tol=0),
            "The authored lower rail disagrees with its driving span")
    roles = dict(lower=lower, right=right, upper=upper, left=left, hole=hole)
    return roles, tuple((p.x, p.y) for p in points), span
