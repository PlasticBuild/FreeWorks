# SPDX-License-Identifier: LGPL-2.1-or-later
"""Track only the two original dimensions of an origin-bound, equal-sided SOLIDWORKS square."""

from math import isclose, isfinite

from .native_body_position import require

MARKER = "FreeWorksNativeEqualSidedPadState"


def candidate(sketch):
    profile = sketch.get("sketch", {})
    dims = sketch.get("dimensions", [])
    return (len(dims) == 1 and dims[0].get("driving") and dims[0].get("point_ids") == [0, 2]
            and profile.get("corner_on_origin")
            and profile.get("rectangle_anchor", {}).get("external_handle") == 6
            and len(profile.get("rectangle_equal_edges", ())) == 2)


def live_side(sketch):
    dimensions = [(i, c) for i, c in enumerate(sketch.Constraints) if c.Name]
    require(len(dimensions) == 1 and sketch.GeometryCount == 4 and sketch.FullyConstrained,
            "The origin-bound square needs four edges and one driving dimension")
    index, dim = dimensions[0]
    require(dim.Name == "D1" and dim.Type == "Distance" and sketch.getDriving(index),
            "The original driving side dimension is missing")
    value = sketch.getDatum(index).Value
    require(isfinite(value) and .1 <= value <= 1000., "Unsupported square side length")
    return value


def projection(sketch):
    length = live_side(sketch)
    expected = ((0,0,1,0), (0,0,0,1), (0,1,1,1), (1,0,1,1))

    def normalize(root):
        lines = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry/LineSegment")
        require(len(lines) == 4, "The original square sketch needs four straight edges")
        for line, factors in zip(lines, expected, strict=True):
            for label, factor in zip(("StartX", "StartY", "EndX", "EndY"), factors, strict=True):
                require(isclose(float(line.attrib[label]), factor * length, rel_tol=0, abs_tol=1e-9),
                        "The original constrained square corners moved independently")
                line.set(label, str(factor))
        drivers = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain[@Name='D1']")
        require(len(drivers) == 1 and drivers[0].get("IsDriving") == "1"
                and isclose(float(drivers[0].attrib["Value"]), length, rel_tol=0, abs_tol=1e-9),
                "Expected the persisted, editable square side dimension")
        drivers[0].set("Value", "1")
    return normalize
