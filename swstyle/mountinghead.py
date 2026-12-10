# SPDX-License-Identifier: LGPL-2.1-or-later
"""mountinghead-050: Mounting Boss gets SolidWorks' Head hardware type.

SolidWorks' Mounting Boss PropertyManager, Boss Type box: the hardware type is Head (the side the
screw's head goes in: a clearance hole down the boss with a recess for the head at its top) or
Thread (the side the screw threads into: a Hole, or a Pin standing on the boss).

FreeWorks' Mounting Boss (fastening.py) had the Thread side only: Hole or Pin.

With this on, the Boss Type box has the hardware type first:
  * Thread (the default, and what every existing Mounting Boss is): Hole or Pin, exactly as before;
  * Head: Head diameter and Head depth (the recess at the top of the boss) and the Hole diameter
    (the clearance hole, which goes all the way down the boss to the face). Hole depth and Hole/Pin
    are hidden for Head.
Fins, draft, position and Reverse work the same for both.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/MountingBossHead (bool; read at start-up).
fastening.py is not edited: two fields are added to its MOUNTING_BOSS spec and its compute is wrapped
at start-up. A Mounting Boss from an older file gets Hardware = Thread, so it is rebuilt as it was.
"""
import math

import FreeCAD as App

PARAM = "MountingBossHead"
ORIGINAL = {}
V = App.Vector
TINY = 1e-3


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- plain math (for the tests)
def head_cut_volume(height, hole_d, head_d, head_depth):
    """What a Head boss's hole takes out of a straight boss: the head recess plus the clearance hole below it."""
    depth = min(head_depth, height)
    return math.pi * (head_d / 2.0) ** 2 * depth + math.pi * (hole_d / 2.0) ** 2 * (height - depth)


def check_head(top_radius, hole_d, head_d, head_depth):
    """None when the sizes fit, else what is wrong."""
    if hole_d <= 0 or head_d <= 0 or head_depth <= 0:
        return "Head: the hole and head diameters and the head depth must be more than 0"
    if hole_d >= head_d:
        return "Head: the hole must be thinner than the head"
    if head_d >= 2 * top_radius:
        return "Head: the head must be thinner than the boss"
    return None


# --------------------------------------------------------------------------- the feature
class _NoHole:
    """The feature as fastening's boss code sees it for a Head boss: no hole of its own."""

    def __init__(self, obj):
        self.__dict__["_obj"] = obj

    def __getattr__(self, name):
        if name == "HoleDiameter":
            return 0.0
        return getattr(self.__dict__["_obj"], name)


def is_head(obj):
    return getattr(obj, "Hardware", "Thread") == "Head"


def compute(obj, base):
    if not is_head(obj):
        return ORIGINAL["compute"](obj, base)
    from . import fastening as fa
    add, _cut, place = fa._boss_shapes(_NoHole(obj))
    if add is None:
        return None, None
    import Part
    height, radius = float(obj.Height), float(obj.Diameter) / 2.0
    top = max(radius - height * math.tan(math.radians(float(obj.DraftAngle))), radius * 0.05)
    hole_d, head_d, head_depth = float(obj.HoleDiameter), float(obj.HeadDiameter), float(obj.HeadDepth)
    why = check_head(top, hole_d, head_d, head_depth)
    if why:
        raise RuntimeError(why)
    depth = min(head_depth, height)
    cut = Part.makeCylinder(hole_d / 2.0, height + 2 * TINY, V(0, 0, -TINY), V(0, 0, 1)).fuse(
        Part.makeCylinder(head_d / 2.0, depth + TINY, V(0, 0, height - depth), V(0, 0, 1)))
    cut.Placement = place
    result = base.fuse(add, 1e-6) if base is not None and not base.isNull() else add
    result = result.cut(cut)
    return result, add.cut(cut)


def _thread(o):
    return getattr(o, "Hardware", "Thread") != "Head"


def _head(o):
    return getattr(o, "Hardware", "Thread") == "Head"


def extend(spec):
    """Add Hardware / HeadDiameter / HeadDepth to the Mounting Boss spec (once)."""
    from .simplefeature import Field
    names = [f.name for f in spec.fields]
    if "Hardware" in names:
        return False
    at = names.index("BossType")
    hw = Field("Hardware", "radio", "Hardware type", "Thread", values=["Head", "Thread"], box="Boss Type",
               legacy="Thread",
               tip="Head: the side the screw's head goes in (clearance hole and head recess). "
                   "Thread: the side the screw threads into (a hole or a pin)")
    spec.fields.insert(at, hw)
    by = {f.name: f for f in spec.fields}
    by["BossType"].shown = _thread
    by["HoleDepth"].shown = _thread
    at = [f.name for f in spec.fields].index("HoleDepth") + 1
    spec.fields[at:at] = [
        Field("HeadDiameter", "length", "Head diameter", 6.0, shown=_head, box="Boss",
              tip="The recess for the screw's head at the top of the boss"),
        Field("HeadDepth", "length", "Head depth", 3.0, shown=_head, box="Boss")]
    return True


def install():
    """Extend fastening.MOUNTING_BOSS and wrap its compute; True when on."""
    if not enabled():
        return False
    from . import fastening as fa
    spec = fa.MOUNTING_BOSS
    extend(spec)
    if spec.compute is not compute:
        ORIGINAL.setdefault("compute", spec.compute)
        spec.compute = compute
    return True
