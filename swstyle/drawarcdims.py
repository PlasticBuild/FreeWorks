# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a distance dimensioned to a circle's Min or Max (Leaders tab > Arc Condition) stays associative: when
the model changes, Update View / Rebuild writes its value again from the new geometry, as it does for the other
worked-out dimension texts (drawdimpm.refresh_dimensions calls refresh()).

Before this the Min/Max value was written once, when the condition was set, and then kept as fixed text: move a
hole or change its diameter and the dimension went on showing the old number.

On by default. Switch: Preferences parameter "ArcConditionFollowsModel"
(Mod/FreeWorks/Drawings) = True.

The dimension's own text options (tolerance, dual, override units: SWDimOptions) are written with it: drawdimpm.apply
takes the worked-out value where it would take TechDraw's.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "ArcConditionFollowsModel"

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


def conditions(dim):
    """[first, second] arc conditions of dim, or None when it has none set (no property, or Center|Center measured by TechDraw)."""
    conds = (getattr(dim, "SWArcCondition", "") or "").split("|")
    if len(conds) < 2 or (all(c == "Center" for c in conds[:2]) and not getattr(dim, "SWArcText", "")):
        return None
    return conds[:2]


def refresh(doc):
    """Each Min/Max dimension of doc written again from the model as it is now. Returns how many changed."""
    if not enabled():
        return 0
    from . import drawdimpm as DP
    n = 0
    for dim in doc.Objects:
        if dim.TypeId != "TechDraw::DrawViewDimension":
            continue
        conds = conditions(dim)
        if conds is None or getattr(dim, "SWArcTangent", ""):       # drawarcext's: TechDraw measures it
            continue
        try:
            before = dim.FormatSpec
            DP.set_arc_condition(dim, conds)
            if dim.FormatSpec != before:
                n += 1
        except Exception as error:
            _fw_log("drawarcdims refresh", error)
    return n
