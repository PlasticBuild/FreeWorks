# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild the measured shared inward offset of the native rectangular tube sketch."""

from math import isclose
import Sketcher


def install(sk, spec, index):
    """Attach the three native drivers to the eight existing source line segments."""
    dims = spec["dimensions"]
    wall = dims["D1"]
    if not 0 < 2 * wall < min(dims["D2"], dims["D3"]):
        raise ValueError("The tube wall does not fit within the outer profile")

    # The native endpoints are shared by handle, while FreeCAD line endpoints
    # are separate until joined. Keep the imported geometries and their IDs.
    points = {}
    for ordinal, ends in enumerate(spec["endpoints"]):
        for pos, handle in enumerate(ends, 1):
            points.setdefault(handle, []).append((index[ordinal], pos))
    if len(points) != 8 or any(len(ends) != 2 for ends in points.values()):
        raise ValueError("Expected two closed four-sided native tube contours")
    if any((sk.getPoint(*a) - sk.getPoint(*b)).Length > 1e-7 for a, b in points.values()):
        raise ValueError("The native tube handles do not meet at their shared corners")
    if sk.getPoint(*points[spec["anchor"]][0]).Length > 1e-7:
        raise ValueError("The native tube corner does not lie on the sketch origin")
    constraint = Sketcher.Constraint
    rules = [constraint("Coincident", *a, *b) for a, b in points.values()]
    rules.append(constraint("Coincident", *points[spec["anchor"]][0], -1, 1))
    for kind, group in (("Horizontal", "horizontal"), ("Vertical", "vertical")):
        rules.extend(constraint(kind, index[edge]) for edge in spec[group])

    drivers = []
    for name, axis in (("D2", "DistanceY"), ("D3", "DistanceX")):
        a, b = (points[handle][0] for handle in spec["distance_points"][name])
        vector = sk.getPoint(*b) - sk.getPoint(*a)
        measured = vector.y if axis == "DistanceY" else vector.x
        if not isclose(measured, dims[name], rel_tol=0, abs_tol=1e-7):
            raise ValueError("The outer tube dimension does not match its point handles")
        drivers.append(constraint(axis, *a, *b, dims[name]))

    offsets = []
    for outer, inner in spec["offset_pairs"]:
        horizontal = outer in spec["horizontal"]
        axis = "DistanceY" if horizontal else "DistanceX"
        # The outer right and top faces measure toward decreasing coordinates.
        # Reversing that point pair keeps the three expressions unsigned.
        a, b = (index[outer], 1), (index[inner], 1)
        delta = sk.getPoint(*b) - sk.getPoint(*a)
        separation = delta.y if horizontal else delta.x
        far = sk.getPoint(index[inner], 2) - sk.getPoint(index[outer], 2)
        if (not isclose(abs(separation), wall, rel_tol=0, abs_tol=1e-7) or
                not isclose(far.y if horizontal else far.x, separation, rel_tol=0, abs_tol=1e-7)):
            raise ValueError("The original tube offset does not join these two edges")
        if separation < 0:
            a, b = b, a
        rules.append(constraint("Parallel", index[outer], index[inner]))
        offsets.append(constraint(axis, *a, *b, wall))
    sk.addConstraint(rules)
    for name, driver in zip(("D2", "D3"), sk.addConstraint(drivers)):
        sk.renameConstraint(driver, name)

    primary, *followers = sk.addConstraint(offsets)
    sk.renameConstraint(primary, "D1")
    sk.setVirtualSpace(followers, True)
    for slot in followers:
        sk.setExpression(f"Constraints[{slot}]", "Constraints.D1")
    if sk.solve() != 0 or not sk.FullyConstrained:
        raise ValueError("The native rectangle dimensions and common wall offset did not solve")
