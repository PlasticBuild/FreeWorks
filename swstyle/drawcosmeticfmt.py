# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: Line Color, Line Thickness and Line Style also act on the drawing's own lines picked on the sheet
(center marks, centerlines, sketched and cosmetic lines). TechDraw keeps those as cosmetic edges of the view, with
their own format; a pick on one gives an "Edge<n>" name past the view's model edges, which the model-edge format
(formatGeometricEdge) does not reach, so the buttons did nothing on them.

On by default. Switch: Preferences parameter "CosmeticLineFormat" (Mod/FreeWorks/Drawings) = True.
A cosmetic line on a layer takes the layer's look again when that layer is changed (Layer Properties), as the
layer's own lines do.
"""

import FreeCAD as App

from . import cosmeticsafe

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "CosmeticLineFormat"
KEYS = ("style", "weight", "color", "visible")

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


def tag_of(view, sub):
    """The cosmetic line tag of the picked sub ("Edge12") of view, else None (a model edge)."""
    try:
        ce = view.getCosmeticEdgeBySelection(sub)
    except Exception:
        return None
    return getattr(ce, "Tag", None) if ce is not None else None


def get_format(view, tag):
    """(style, weight, (r, g, b)) of the cosmetic line, else None."""
    ce = view.getCosmeticEdge(tag)
    if ce is None:
        return None
    raw = ce.Format
    fmt = dict(raw) if isinstance(raw, dict) else dict(zip(KEYS, list(raw)))
    c = tuple(fmt.get("color", (0.0, 0.0, 0.0)))[:3]
    return int(fmt.get("style", 1)), float(fmt.get("weight", 0.5)), tuple(float(x) for x in c)


def set_format(view, tag, f):
    """The cosmetic line drawn with f = (style, weight, (r, g, b))."""
    ce = view.getCosmeticEdge(tag)
    if ce is None:
        return False
    raw = ce.Format
    fmt = dict(raw) if isinstance(raw, dict) else dict(zip(KEYS, list(raw)))
    st, w, c = f
    old = tuple(fmt.get("color", (0.0, 0.0, 0.0)))
    fmt["style"] = int(st)
    fmt["weight"] = float(w)
    fmt["color"] = tuple(float(x) for x in c) + tuple(old[3:4])       # its alpha kept when it has one
    ce.Format = fmt if isinstance(raw, dict) else tuple(fmt[k] for k in KEYS[:len(raw)])
    if hasattr(view, "replaceCosmeticEdge"):
        view.replaceCosmeticEdge(ce)
    return True


def change(items, edge_fn):
    """The ("cosmetic", view, tag) items given the format edge_fn makes of each one's format."""
    done = 0
    for it in items:
        if it[0] != "cosmetic":
            continue
        try:
            f = get_format(it[1], it[2])
            if f is None:
                continue
            with cosmeticsafe.editing(it[1]):       # Undo and Cancel put the old look back
                done += bool(set_format(it[1], it[2], edge_fn(f)))
        except Exception as error:
            _fw_log("drawcosmeticfmt change", error)
    return done
