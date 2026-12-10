# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate and describe the editable rectangular profile and one through bore."""

from functools import lru_cache
from math import isfinite
from pathlib import Path
from runpy import run_path

from .native_body_position import require


DEFAULT_PROFILE = (.030, .020, .015, .010, .003)
MIN_CLEARANCE = 1e-6


def near(left, right):
    return abs(left - right) < 1e-7


def valid_profile(profile):
    width, height, x, y, radius = profile
    return (all(map(isfinite, profile)) and radius > MIN_CLEARANCE
            and min(x, y, width - x, height - y) - radius > MIN_CLEARANCE)


def section(rectangle, bore, *, require_origin=False):
    import FreeCAD as App

    require(rectangle.TypeId == bore.TypeId == "Sketcher::SketchObject"
            and rectangle.Placement.isIdentity() and bore.Placement.isIdentity()
            and not rectangle.ExternalGeometry and not bore.ExternalGeometry,
            "Expected the original local sketches on Front Plane")
    require(rectangle.GeometryCount == 4 and (not require_origin or rectangle.FullyConstrained),
            "Expected four sides and the original rectangle layout")
    expected = {"D2": "DistanceX", "D1": "DistanceY"}
    drives = [(constraint.Name, constraint.Type, abs(rectangle.getDatum(index).Value))
              for index, constraint in enumerate(rectangle.Constraints)
              if constraint.Name in expected and rectangle.getDriving(index)]
    require(len(drives) == len(expected) and {name for name, _, _ in drives} == expected.keys()
            and all(kind == expected[name] and isfinite(value) and value > 0 for name, kind, value in drives),
            "Expected driving rectangle dimensions D1 and D2")
    sizes = {name: value for name, _, value in drives}
    width, height = sizes["D2"], sizes["D1"]
    corners = ((0., 0.), (width, 0.), (width, height), (0., height))
    outline = {frozenset((corners[index], corners[(index + 1) % 4])) for index in range(4)}
    measured = set()
    for index, edge in enumerate(rectangle.Geometry):
        require(edge.TypeId == "Part::GeomLineSegment" and not rectangle.getConstruction(index),
                "Expected four original rectangle sides")
        endpoints = []
        for point in (edge.StartPoint, edge.EndPoint):
            matches = [corner for corner in corners if near(point.x, corner[0]) and near(point.y, corner[1])]
            require(len(matches) == 1 and near(point.z, 0.), "Expected rectangle corners on Front Plane")
            endpoints.append(matches[0])
        measured.add(frozenset(endpoints))
    require(measured == outline, "Expected the original rectangle outline")
    require(bore.GeometryCount == 1 and bore.ConstraintCount == 0 and not bore.getConstruction(0),
            "Expected one unconstrained editable circle in the bore sketch")
    circle = bore.Geometry[0]
    require(circle.TypeId == "Part::GeomCircle" and near(circle.Center.z, 0.)
            and (circle.Axis - App.Vector(0, 0, 1)).Length < 1e-7, "Expected a planar bore circle")
    result = tuple(value / 1000. for value in (width, height, circle.Center.x, circle.Center.y, circle.Radius))
    require(valid_profile(result), "Keep the bore strictly inside the rectangular profile with clearance")
    return result


@lru_cache(maxsize=1)
def native_profiles():
    helper = Path(__file__).with_name("native_trial") / "composed_body/history/profile_history.py"
    return run_path(str(helper))
