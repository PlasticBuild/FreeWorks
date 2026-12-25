# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rounds that can end FreeCAD while a part is being rebuilt.

FreeCAD's kernel (OpenCASCADE 8) can crash, not fail, on a fillet that is exactly as big as an arc it runs along: the
middle line of the round shrinks to a point there (AX-122A Fillet3: a 10 mm round along a 15 degree arc of 10 mm
radius; at 9.999999 mm the same round is only refused). Python cannot catch that: FreeCAD is gone, with everything
that is open in it. Such a round is made in a second, invisible FreeCAD first; when that one does not live through
it, the round counts as one that cannot be made.

Switch FilletGuard (Mod/FreeWorks, on) or FW_FILLET_GUARD=0/1.
"""
import os

NEAR = 1.5e-6       # of the radius. Measured at 10 mm: 1e-7 mm away still crashes, 1e-6 mm away does not
WAIT = 60.0         # seconds; a round that takes longer would hold up FreeCAD just as long


def enabled():
    flag = os.environ.get("FW_FILLET_GUARD")
    if flag in ("0", "1"):
        return flag == "1"
    try:
        import FreeCAD
        return FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FilletGuard", True)
    except Exception:
        return True


def same_size_arcs(shape, names, radius):
    """The names of the open circular arcs among these edges that are as big as the round itself. (A whole circle
    has no end in a corner, and the crash is in the corners.)"""
    found = []
    for name in names:
        try:
            edge = shape.getElement(name)
            size = edge.Curve.Radius if type(edge.Curve).__name__ == "Circle" else None
        except Exception:
            continue
        if size is not None and abs(size - radius) <= NEAR * max(1.0, radius) and len(edge.Vertexes) == 2:
            found.append(name)
    return found


def ends_freecad(step, seen, sandbox):
    """True when this PartDesign fillet, not computed yet, would take FreeCAD down (or hold it up for a minute).
    seen: a dict that keeps the answers for the length of one rebuild; sandbox: rebuild_api._fillet_sandbox."""
    if getattr(step, "TypeId", "") != "PartDesign::Fillet" or not enabled():
        return False
    try:
        base, names = step.Base
        shape, radius = base.Shape, float(step.Radius)
        if shape.isNull() or not same_size_arcs(shape, names, radius):
            return False
    except Exception:
        return False
    key = (base.Name, len(shape.Faces), round(shape.Volume, 6), tuple(names), radius)
    if key not in seen:
        lost = []
        sandbox(shape, radius, [list(names)], wait=WAIT, single=True, lost=lost)
        seen[key] = bool(lost)
    return seen[key]
