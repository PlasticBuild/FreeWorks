# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild the measured line-and-midpoint constraints of the 608 bearing sketch."""
from collections import defaultdict

import FreeCAD as App
import Part
import Sketcher

from .sldtree.bearing_profile import ENDS, HORIZONTAL, MIDPOINTS, SYMMETRIC, VERTICAL


def constraint_rules(sketch, drivers, index, midpoint_geometry):
    """Construct the 52 constraints for the original bearing line and construction-point roles."""
    if set(index) != set(range(len(ENDS))):
        raise ValueError("The original eighteen bearing lines are required")
    handles = defaultdict(list)
    for i,pair in enumerate(ENDS):
        for pos, handle in enumerate(pair,1):
            handles[handle].append((index[i],pos))
    for line,mid in MIDPOINTS:
        p = midpoint_geometry[mid]
        handles[mid].append((p,1))
    point = {handle:references[0] for handle,references in handles.items()}
    C = Sketcher.Constraint
    rules = [C("Coincident",*refs[0],*end) for refs in handles.values() for end in refs[1:]]
    rules.append(C("Coincident",*point[0],-1,1))
    rules.extend(C("Vertical",index[i]) for i in VERTICAL)
    rules.extend(C("Horizontal",index[i]) for i in HORIZONTAL)
    for line,mid in MIDPOINTS:
        rules.append(C("Symmetric",index[line],1,index[line],2,*point[mid]))
        rules.append(C("PointOnObject",*point[mid],index[0]))
    # The four midpoint relations already impose symmetry on four opposite
    # endpoint pairs. Only the two remaining pairs are independent in Sketcher.
    for a,b in SYMMETRIC[:2]:
        rules.append(C("Symmetric",*point[a],*point[b],index[0]))
    # SOLIDWORKS keeps the finite extent of both centerlines without exposing
    # two extra driving dimensions. Preserve the saved endpoints in Sketcher.
    helper_start = len(rules)
    for i in (0,1):
        rules.append(C("Distance", index[i], sketch.Geometry[index[i]].length()))
    for j,(kind,a,b) in enumerate((("Distance",19,1),("DistanceX",20,7),("DistanceX",11,5),
                                   ("DistanceY",5,7),("DistanceY",13,15),("Distance",20,1))):
        # Each radial dimension measures a horizontal material line against the
        # revolution centerline. Its true native midpoint is constrained above.
        operands = (*point[a],index[b]) if kind=="Distance" else (*point[a],*point[b])
        rules.append(C(kind,*operands,drivers[j][1]))
    return rules, helper_start


def install(sketch, spec, index):
    midpoints = {mid:sketch.addGeometry(Part.Point(App.Vector(*spec["midpoints"][str(mid)])),True)
                 for _,mid in MIDPOINTS}
    drivers = spec["drivers"]
    rules, helper_start = constraint_rules(sketch, drivers, index, midpoints)
    added = sketch.addConstraint(rules)
    for i in added[helper_start:helper_start+2]:
        sketch.setVirtualSpace(i, True)
    for (name,_),i in zip(drivers,added[-6:],strict=True):
        sketch.renameConstraint(i,name)
    if sketch.solve()!=0 or not sketch.FullyConstrained:
        raise ValueError("The six native bearing dimensions did not fully constrain the profile")

