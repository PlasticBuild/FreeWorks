# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a distance dimensioned to a circle's Min or Max has its extension line on that side of the circle
(tangent to it), not at its centre, and measures there itself.

Before this only the number changed: the extension line stayed at the centre and the value was a worked-out text
over TechDraw's centre-to-point measurement.

How: the dimension's reference to the circle (its centre point, or the circle edge) is swapped for a point on the
circle's near (Min) or far (Max) side, a cosmetic vertex, along what the dimension measures (horizontal, vertical
or aligned with the other item). TechDraw then draws and measures to it, so the value is TechDraw's own (no
worked-out text) and it stays right while the dimension is dragged. The circle it came from is kept on the
dimension (SWArcTangent), so:
- the Dimension PM's Arc Condition still shows Min / Max and changing it moves the point;
- Update View / Rebuild (drawdimpm.refresh_dimensions) moves the point to where the circle is now; the vertex is
  moved in place (its index, and so the reference, stays), a new one is made only if it cannot be moved;
- Center puts the original reference back (the cosmetic point stays in the view, unreferenced: taking it away
  would renumber the cosmetic points after it).

On by default. Switch: Preferences parameter "ArcConditionTangentLine" (Mod/FreeWorks/Drawings)
= True. install() (drawannot calls it when it loads) wraps drawdimpm.set_arc_condition, arc_radii and
refresh_dimensions.
"""

import json
import math

import FreeCAD as App

from . import cosmeticsafe

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "ArcConditionTangentLine"
KEY = "SWArcTangent"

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


def state(dim):
    try:
        return json.loads(getattr(dim, KEY, "") or "{}")
    except ValueError:
        return {}


def _set_state(dim, st):
    if KEY not in dim.PropertiesList:
        dim.addProperty("App::PropertyString", KEY, "FreeCAD", "Arc condition: original refs and the circles")
        dim.setPropertyStatus(KEY, ["Hidden"])
    setattr(dim, KEY, json.dumps(st) if st else "")


def _subs(dim):
    return list(dim.References2D[0][1]) if dim.References2D else []


def _circle_of(view, sub):
    """(centre (x, y), radius) of the circle sub names (its edge, or a vertex at its centre), else None."""
    from . import drawannot as DA
    circ = DA.circles(view)
    if sub.startswith("Edge"):
        for i, c, r in circ:
            if "Edge%d" % i == sub:
                return (c.x, c.y), r
        return None
    if sub.startswith("Vertex"):
        try:
            q = view.getVertexByIndex(int(sub[6:])).Point
        except Exception:
            return None
        for _i, c, r in circ:
            if abs(c.x - q.x) < 1e-4 and abs(c.y - q.y) < 1e-4:
                return (c.x, c.y), r
    return None


def _point_of(view, sub):
    """The point a reference stands for: a vertex, or a circle's centre."""
    if sub.startswith("Vertex"):
        try:
            q = view.getVertexByIndex(int(sub[6:])).Point
            return q.x, q.y
        except Exception:
            return None
    got = _circle_of(view, sub)
    if got is not None:
        return got[0]
    try:                                            # a straight edge: its middle
        e = view.getEdgeByIndex(int(sub[4:]))
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        return m.x, m.y
    except Exception:
        return None


def tangent(kind, centre, r, other, cond):
    """The point on the circle (centre, r) on its far (Max) or near (Min) side from other, along kind."""
    cx, cy = centre
    if kind == "DistanceX":
        u = (1.0 if cx >= other[0] else -1.0, 0.0)
    elif kind == "DistanceY":
        u = (0.0, 1.0 if cy >= other[1] else -1.0)
    else:
        dx, dy = cx - other[0], cy - other[1]
        L = math.hypot(dx, dy) or 1.0
        u = (dx / L, dy / L)
    s = r if cond == "Max" else -r
    return cx + s * u[0], cy + s * u[1]


def _vertex_sub(view, tag):
    for i in range(2000):
        try:
            cv = view.getCosmeticVertexBySelection("Vertex%d" % i)
        except Exception:
            cv = None
        if cv is not None and getattr(cv, "Tag", None) == tag:
            return "Vertex%d" % i
        try:
            view.getVertexByIndex(i)
        except Exception:
            return None
    return None


def _at(view, sub, t):
    try:
        q = view.getVertexByIndex(int(sub[6:])).Point
        return abs(q.x - t[0]) < 1e-4 and abs(q.y - t[1]) < 1e-4
    except Exception:
        return False


def _place_vertex(view, t, tag=None):
    """A vertex of view at geometry point t: tag's cosmetic vertex moved there when it can be (its index, and so
    the references to it, stay), else the view's vertex there or a new cosmetic one. Returns (tag, "VertexN").
    A vertex it could not move is left where it was: taking it away would renumber the cosmetic vertices after it,
    which other dimensions may point at."""
    from . import drawdimtools as DT
    if tag:
        try:
            cv = view.getCosmeticVertex(tag)
        except Exception:
            cv = None
        if cv is not None:
            q = cosmeticsafe.flat(view, App.Vector(t[0], t[1], 0))
            for x, y in ((q.x, q.y), (q.x, -q.y)):          # as stored: TechDraw keeps some with y turned over
                try:
                    with cosmeticsafe.editing(view):        # Undo and Cancel move it back
                        cv.Point = App.Vector(x, y, 0)
                    view.touch()
                    cosmeticsafe.redrawn(view)
                    sub = _vertex_sub(view, tag)
                    if sub is not None and _at(view, sub, t):
                        return tag, sub
                except Exception as error:
                    _fw_log("drawarcext move vertex", error)
    sub = DT._point_ref(view, t)                    # its vertex there, else a cosmetic one (drawdimtools' way)
    if sub is None:
        return None, None
    try:
        cv = view.getCosmeticVertexBySelection(sub)
        return (getattr(cv, "Tag", None) if cv is not None else None), sub
    except Exception:
        return None, sub


def apply(dim, conds):
    """dim's references set for conds ([first, second] of Center / Min / Max). Returns True when it handled them
    (a distance to at least one circle), False to leave them to drawdimpm's worked-out value."""
    if dim.Type not in ("DistanceX", "DistanceY", "Distance") or not dim.References2D:
        return False
    from . import drawmaint
    view = dim.References2D[0][0]
    st = state(dim)
    orig = st.get("orig") or _subs(dim)
    if len(orig) < 2:
        return False
    circles = [_circle_of(view, s) for s in orig[:2]]
    if not any(circles):
        return False
    tags = list(st.get("tags") or [None, None])
    subs = list(orig[:2])
    for i in range(2):
        c = circles[i]
        cond = conds[i] if i < len(conds) else "Center"
        if c is None or cond not in ("Min", "Max"):
            continue
        other = _point_of(view, orig[1 - i])
        if other is None:
            return False
        t = tangent(dim.Type, c[0], c[1], other, cond)
        tag, sub = _place_vertex(view, t, tags[i])
        if sub is None:
            return False
        tags[i], subs[i] = tag, sub
    if all(c in ("Center", "") for c in list(conds)[:2]):
        if st:                                      # back to the original references; drawdimpm does the rest
            dim.References2D = [(view, orig[:2])]
            drawmaint.measured_anew(dim)
            _set_state(dim, {})
        return False
    from . import drawdimpm as DP
    DP._sprop(dim, "SWArcCondition", "|".join(list(conds)[:2]), "Arc condition (first|second)")
    if getattr(dim, "SWArcText", ""):               # TechDraw measures it now: no worked-out text
        dim.FormatSpec = dim.SWArcText
        dim.Arbitrary = False
        DP._sprop(dim, "SWArcText", "", "")
    if subs != _subs(dim):
        dim.References2D = [(view, subs)]
        drawmaint.measured_anew(dim)
    _set_state(dim, {"orig": orig[:2], "tags": tags,
                     "radii": [c[1] if c else None for c in circles]})
    return True


def refresh(doc):
    """Each tangent-point dimension's points moved to where its circles are now. Returns how many."""
    n = 0
    for dim in doc.Objects:
        if dim.TypeId != "TechDraw::DrawViewDimension" or not state(dim):
            continue
        conds = (getattr(dim, "SWArcCondition", "") or "Center|Center").split("|")
        try:
            if apply(dim, conds):
                n += 1
        except Exception as error:
            _fw_log("drawarcext refresh", error)
    return n


def install(DP):
    if getattr(DP, "_fw_arc_tangent", False):
        return
    set0, radii0, refresh0 = DP.set_arc_condition, DP.arc_radii, DP.refresh_dimensions

    def set_arc_condition(dim, conds, _set0=set0):
        if enabled() or state(dim):
            try:
                if apply(dim, list(conds)):
                    return None
            except Exception as error:
                _fw_log("drawarcext set", error)
        return _set0(dim, conds)

    def arc_radii(dim, _radii0=radii0):
        st = state(dim)
        if st.get("radii"):
            return list(st["radii"])                # the circles it was swapped from (the PM shows Min / Max)
        return _radii0(dim)

    def refresh_dimensions(doc, _refresh0=refresh0):
        n = _refresh0(doc)          # (drawarcdims may already have moved some: moving them again is harmless)
        try:
            n += refresh(doc)
        except Exception as error:
            _fw_log("drawarcext refresh", error)
        return n
    DP.set_arc_condition, DP.arc_radii, DP.refresh_dimensions = set_arc_condition, arc_radii, refresh_dimensions
    DP._fw_arc_tangent = True
