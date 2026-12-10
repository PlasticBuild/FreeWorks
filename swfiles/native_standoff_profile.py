# SPDX-License-Identifier: LGPL-2.1-or-later
"""Represent a measured six-instance circular sketch pattern with native editable Sketcher constraints."""
from math import pi

import Sketcher


def install(sketch, dimensions, index):
    edges = [index[i] for i in range(6)]
    bore, guide = index[6], index[7]
    diameter, flats = dimensions
    constraint = Sketcher.Constraint
    controls = [constraint("Coincident", a, 2, b, 1) for a,b in zip(edges, edges[1:] + edges[:1])]
    # The source bottom line is horizontal. Its true six-instance pattern fixes
    # the other five orientations and repeats the tangent to the guide circle.
    controls.extend((constraint("Horizontal", edges[0]), constraint("Angle", edges[1], pi/3),
                     constraint("Angle", edges[2], 2*pi/3)))
    controls.extend(constraint("Parallel", a, b) for a,b in zip(edges[:3], edges[3:]))
    controls.extend(constraint("Tangent", edge, guide) for edge in edges)
    controls.extend((constraint("Coincident", bore, 3, guide, 3), constraint("Coincident", bore, 3, -1, 1),
                     constraint("Diameter", bore, diameter), constraint("DistanceY", edges[0], 1, edges[3], 1, flats)))
    applied = sketch.addConstraint(controls)
    sketch.renameConstraint(applied[-2], "D1")
    sketch.renameConstraint(applied[-1], "D2")
    if sketch.solve() != 0 or not sketch.FullyConstrained:
        raise ValueError("The original standoff's two driving dimensions and six-way pattern did not solve")
