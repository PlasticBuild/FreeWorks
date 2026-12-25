# SPDX-License-Identifier: LGPL-2.1-or-later
"""The least turn that brings one direction onto another.

FreeCAD.Rotation(a, b) is "not a number" one time in three when the two directions are equal or opposite but for their
last digits, as those of two faces laid on each other in parts that stand askew: it takes the arc cosine of
1.0000000000000002. When it is a number for two opposite ones, it can turn about a wrong axis (up to 30 degrees off).
Such a placement hides a part or leaves it standing askew, breaks a shape, and ended FreeCAD in the assembly solver."""
import math

import FreeCAD as App


def onto(a, b):
    """FreeCAD.Rotation(a, b), and right for two directions (nearly) in line too."""
    a, b = App.Vector(a), App.Vector(b)
    across, size = a.cross(b), a.Length * b.Length
    if not size or across.Length > 1e-6 * size:
        return App.Rotation(a, b)
    if across.Length > 1e-8 * size:
        return App.Rotation(across * (1.0 / across.Length), math.degrees(math.atan2(across.Length, a.dot(b))))
    if a.dot(b) > 0:                            # in line, to the last digits
        return App.Rotation()
    across = a.cross(App.Vector(1, 0, 0))       # opposite: FreeCAD's own axis where they are exactly so
    if across.Length < 1e-3 * a.Length:
        across = a.cross(App.Vector(0, 1, 0))
    return App.Rotation(across, 180)
