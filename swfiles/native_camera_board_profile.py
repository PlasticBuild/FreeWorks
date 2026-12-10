# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recover the original six drivers of a four-hole camera mounting board."""
from collections import defaultdict

import Sketcher


def install(sketch, dimensions, indices):
    make = Sketcher.Constraint
    positions = defaultdict(list)
    ends = ((4,10),(0,3),(0,2),(2,1),(3,1),(4,8),(4,7),(7,5),(8,5),(8,11))
    for i,pair in enumerate(ends):
        for terminal,handle in enumerate(pair,1):
            positions[handle].append((indices[i],terminal))
    for i,center in enumerate((4,8,5,7),10):
        positions[center].append((indices[i],3))

    constraints = [make("Coincident",*locations[0],*other) for locations in positions.values()
                   for other in locations[1:]]
    constraints.append(make("Coincident",*positions[0][0],-1,1))
    constraints.extend((make("PointOnObject",*positions[10][0],indices[2]),
                        make("PointOnObject",*positions[11][0],indices[4])))
    constraints.extend(make("Horizontal",indices[i]) for i in (1,3,5,7,0,9))
    constraints.extend(make("Vertical",indices[i]) for i in (2,4,6,8))
    constraints.extend(make("Equal",indices[a],indices[b]) for a,b in ((0,9),(13,12),(12,11),(11,10)))

    width,height,pitch_x,pitch_y,top_offset,hole_diameter = dimensions
    constraints.extend((make("DistanceX",*positions[2][0],*positions[1][0],width),
                        make("DistanceY",*positions[0][0],*positions[2][0],height),
                        make("DistanceX",*positions[4][0],*positions[8][0],pitch_x),
                        make("DistanceY",*positions[7][0],*positions[4][0],pitch_y),
                        make("DistanceY",*positions[4][0],*positions[2][0],top_offset),
                        make("Diameter",indices[13],hole_diameter)))
    result = sketch.addConstraint(constraints)
    for i,handle in enumerate(result[-6:],1):
        sketch.renameConstraint(handle,f"D{i}")
    if sketch.solve() != 0 or not sketch.FullyConstrained:
        raise ValueError("The recovered camera-board sketch constraints did not fully solve")
