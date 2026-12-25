# SPDX-License-Identifier: LGPL-2.1-or-later
"""The end condition "Through All - Both", stored so that FreeCAD makes it fast.

FreeCAD's symmetric Through All makes the cut in two halves and joins them again hole by hole: 7 seconds for a plate
with 100 holes, and four times as long for twice as many. Two directions that both go Through All remove exactly the
same material in a tenth of the time, so a new cut is stored that way. The hidden property SWThroughBoth says that the
two directions belong together: the page shows one End Condition for them, and a draft goes for both.

A cut saved as a symmetric one stays as it is while anything is built on it: its faces would get other names.
"""
import FreeCAD as App

PROP = "SWThroughBoth"
SWITCH = "FastThroughBoth"      # Mod/FreeWorks: off = FreeCAD's symmetric Through All for new cuts too
CONTAINERS = ("PartDesign::Body", "App::Part", "App::DocumentObjectGroup")


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def is_on(obj):
    """Whether obj's two directions are one Through All - Both."""
    return bool(getattr(obj, PROP, False)) and obj.SideType == "Two sides" and obj.Type == "ThroughAll" \
        and obj.Type2 == "ThroughAll"


def symmetric(obj):
    """Whether obj is a Through All - Both as FreeCAD stores it."""
    return getattr(obj, "SideType", "") == "Symmetric" and obj.Type == "ThroughAll"


def mark(obj, on):
    if on and PROP not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", PROP, "FreeCAD", "Both directions are one Through All - Both")
        obj.setPropertyStatus(PROP, "Hidden")
    if PROP in obj.PropertiesList and bool(getattr(obj, PROP)) != bool(on):
        setattr(obj, PROP, bool(on))


def can_be(obj, was_symmetric=False):
    """Whether obj may be stored as two directions. was_symmetric: it came to the page as FreeCAD stores it."""
    if not enabled() or "Type2" not in obj.PropertiesList or "ThroughAll" not in obj.getEnumerationsOfProperty("Type2"):
        return False
    from . import draftends
    if not draftends.enabled() or any(path.lstrip(".") == "TaperAngle" for path, _text in obj.ExpressionEngine):
        return False            # FreeCAD's own taper is used: it has one angle for each direction
    return not was_symmetric or not any(user.TypeId not in CONTAINERS for user in obj.InList)
