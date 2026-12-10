# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build the measured open rectangular slot's original driving relations."""

import Sketcher


def matches_geometry(sketch, depth, width):
    if sketch.GeometryCount != 4 or [sketch.getConstruction(i) for i in range(4)] != [False, False, False, True]:
        return False
    first, shoulder, last, centre = sketch.Geometry
    points = (first.StartPoint, first.EndPoint, shoulder.StartPoint, shoulder.EndPoint,
              last.StartPoint, last.EndPoint, centre.StartPoint, centre.EndPoint)
    expected = ((-width / 2, 0), (-width / 2, depth), (width / 2, depth), (-width / 2, depth),
                (width / 2, depth), (width / 2, 0), (0, 0), (0, centre.EndPoint.y))
    return centre.EndPoint.y > 0 and all(
        max(abs(point.x - x), abs(point.y - y), abs(point.z)) <= 1e-7
        for point, (x, y) in zip(points, expected, strict=True)
    )


def add_dimensions(sketch, depth, width):
    if not matches_geometry(sketch, depth, width):
        raise ValueError("The female yoke slot operands no longer match the native geometry")
    constraint = Sketcher.Constraint
    indices = sketch.addConstraint([
        constraint("Coincident", 3, 1, -1, 1),
        constraint("PointOnObject", 0, 1, -1),
        constraint("Symmetric", 0, 1, 2, 2, 3),
        constraint("DistanceY", 1, 1, depth),
        constraint("DistanceX", 0, 1, 2, 2, width),
    ])
    if sketch.solve() != 0:
        raise ValueError("The native female yoke slot constraints cannot solve")
    sketch.renameConstraint(indices[-2], "D1")
    sketch.renameConstraint(indices[-1], "D2")
