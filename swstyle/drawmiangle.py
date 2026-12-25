# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: Model Items brings in the model's angle dimensions.

In SolidWorks, Model Items inserts every dimension of the model's sketches into the views square to the sketch:
lengths, radii and diameters, and the angles too (the 30° between a chamfered edge and the base, a V-block's 90°,
the 120° of an arc slot). Here Model Items read only a sketch's Distance, DistanceX, DistanceY, Radius and Diameter
constraints: every Angle was left out, so a drawing of an angled part was missing its angles and they had to be
put in by hand with Smart Dimension.

On, after Model Items has brought in the other dimensions, it brings in each sketch's angles the same way (the
same views, Marked / Not marked, Eliminate duplicates, hidden features, Selected feature, Use dimension
placement in sketch, the sketch's Show Parentheses / Show as Inspection), as TechDraw angle dimensions on the
model's edges:
- an angle between two lines: an Angle dimension on the two view edges that lie on the sketch's lines, its text in
  the opening the sketch measures (between the lines' ends, not the angle beside it);
- an arc's angle (Sketcher's angle on one arc): a three point angle from the arc's ends round its centre.
An angle measured from the sketch's own axes, or between lines the view shows no edge for (a fillet took the
whole line), is left out, as before.

On by default. Switch: Preferences parameter "ModelItemsAngles" (Mod/FreeWorks/Drawings) = True,
read live (off: Model Items as before). install() (drawannot calls it when it loads) wraps drawannot.model_items.
"""

import math

import FreeCAD as App

from . import cosmeticsafe

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "ModelItemsAngles"
TOL = 1e-3              # view mm: a point on a line
ANGLE_TOL = 1e-4        # radians
TEXT_MIN = 10.0         # sheet mm: the angle's text at least this far from its vertex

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


def _is_line(g):
    return hasattr(g, "StartPoint") and hasattr(g, "EndPoint") and not hasattr(g, "Radius")


def _is_arc(g):
    return hasattr(g, "Radius") and hasattr(g, "StartPoint") and hasattr(g, "Center")


def _dist_to_line(p, a, u):
    """Distance from p to the line through a along unit u (x, y only)."""
    dx, dy = p.x - a.x, p.y - a.y
    return abs(dx * u[1] - dy * u[0])


def _unit2(a, b):
    dx, dy = b.x - a.x, b.y - a.y
    L = math.hypot(dx, dy)
    return (dx / L, dy / L) if L > 1e-12 else None


def line_edge(DA, view, a, b):
    """The index of the view's straight edge on the line a-b (view geometry) that overlaps the segment, else None.
    A longer or shorter edge counts (a chamfer or fillet may have trimmed the sketch line)."""
    u = _unit2(a, b)
    if u is None:
        return None
    L = math.hypot(b.x - a.x, b.y - a.y)
    best = None
    for i, e in DA.edges(view):
        try:
            if type(e.Curve).__name__ not in ("Line", "LineSegment") or len(e.Vertexes) < 2:
                continue
            p, q = e.Vertexes[0].Point, e.Vertexes[-1].Point
            if _dist_to_line(p, a, u) > TOL or _dist_to_line(q, a, u) > TOL:
                continue
            s0 = (p.x - a.x) * u[0] + (p.y - a.y) * u[1]
            s1 = (q.x - a.x) * u[0] + (q.y - a.y) * u[1]
            lap = min(max(s0, s1), L) - max(min(s0, s1), 0.0)
            if lap > TOL and (best is None or lap > best[0]):
                best = (lap, i)
        except Exception as error:
            _fw_log("drawmiangle edge", error)
    return best[1] if best else None


def meet(a1, u1, a2, u2):
    """Where two lines (point, unit direction) cross, None when parallel."""
    den = u1[0] * u2[1] - u1[1] * u2[0]
    if abs(den) < 1e-12:
        return None
    t = ((a2.x - a1.x) * u2[1] - (a2.y - a1.y) * u2[0]) / den
    return a1.x + u1[0] * t, a1.y + u1[1] * t


def _away(m, a, b):
    """The unit direction from m towards the far end of segment a-b."""
    fa = math.hypot(a.x - m[0], a.y - m[1])
    fb = math.hypot(b.x - m[0], b.y - m[1])
    far = a if fa > fb else b
    return _unit2(App.Vector(m[0], m[1], 0), far)


def opening(m, s1, s2, value):
    """(d1, d2): the two directions from vertex m whose angle is value (radians), the lines' bodies first."""
    d1, d2 = _away(m, *s1), _away(m, *s2)
    if d1 is None or d2 is None:
        return None
    for f1, f2 in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
        e1, e2 = (d1[0] * f1, d1[1] * f1), (d2[0] * f2, d2[1] * f2)
        dot = max(-1.0, min(1.0, e1[0] * e2[0] + e1[1] * e2[1]))
        if abs(math.acos(dot) - value) < 1e-3:
            return e1, e2, f1 < 0 or f2 < 0
    return d1, d2, False


def text_at(m, d1, d2, k, reach):
    """Sheet place of the angle's text (relative to the view's centre): on the opening's bisector."""
    bx, by = d1[0] + d2[0], d1[1] + d2[1]
    L = math.hypot(bx, by)
    if L < 1e-9:                                 # a straight angle: off to one side
        bx, by, L = -d1[1], d1[0], 1.0
    r = max(TEXT_MIN, reach * k * 0.6)
    return m[0] * k + bx / L * r, m[1] * k + by / L * r


def two_lines(DA, page, view, sk, c):
    g1, g2 = sk.Geometry[c.First], sk.Geometry[c.Second]
    if not (_is_line(g1) and _is_line(g2)):
        return None
    pl = sk.getGlobalPlacement()
    a1, b1 = (DA._project(view, pl.multVec(p)) for p in (g1.StartPoint, g1.EndPoint))
    a2, b2 = (DA._project(view, pl.multVec(p)) for p in (g2.StartPoint, g2.EndPoint))
    u1, u2 = _unit2(a1, b1), _unit2(a2, b2)
    if u1 is None or u2 is None:
        return None
    m = meet(a1, u1, a2, u2)
    if m is None:
        return None
    e1, e2 = line_edge(DA, view, a1, b1), line_edge(DA, view, a2, b2)
    if e1 is None or e2 is None or e1 == e2:
        return None
    dirs = opening(m, (a1, b1), (a2, b2), abs(float(c.Value)))
    if dirs is None:
        return None
    reach = min(max(math.hypot(p.x - m[0], p.y - m[1]) for p in (a1, b1)),
                max(math.hypot(p.x - m[0], p.y - m[1]) for p in (a2, b2)))
    at = text_at(m, dirs[0], dirs[1], DA.DV.view_scale(view), reach)
    if not dirs[2]:
        return DA.dimension(page, view, "Angle", ["Edge%d" % e1, "Edge%d" % e2], at)
    # the sketch measures the angle beside the lines' bodies (180 less the edges' opening), which an angle on the
    # two edges would not show: a three point angle on the vertex and a point along each side it measures
    verts, tags = DA.vertices(view), []
    V = App.Vector
    apex = _vertex_or_point(DA, view, V(m[0], m[1], 0), verts, tags)
    ends = [_vertex_or_point(DA, view, V(m[0] + e[0] * reach, m[1] + e[1] * reach, 0), DA.vertices(view), tags)
            for e in dirs[:2]]
    if apex is None or None in ends:
        return None
    return DA.dimension(page, view, "Angle3Pt", [ends[0], apex, ends[1]], at)


def _vertex_or_point(DA, view, q, verts, made):
    ref = DA._vertex_near(view, q, verts)
    if ref is not None:
        return ref
    try:                                         # a centre the view has no point for: a point of ours there
        made.append(cosmeticsafe.point(view, App.Vector(q.x, q.y, 0)))
        cosmeticsafe.redrawn(view)
        return DA._vertex_near(view, q, DA.vertices(view), 1e-4)
    except Exception as error:
        _fw_log("drawmiangle centre", error)
        return None


def arc_angle(DA, page, view, sk, c, verts):
    g = sk.Geometry[c.First]
    if not _is_arc(g):
        return None
    pl = sk.getGlobalPlacement()
    s, e, ctr = (DA._project(view, pl.multVec(p)) for p in (g.StartPoint, g.EndPoint, g.Center))
    r1, r2 = DA._vertex_near(view, s, verts), DA._vertex_near(view, e, verts)
    if r1 is None or r2 is None or r1 == r2:
        return None
    tags = []
    rc = _vertex_or_point(DA, view, ctr, verts, tags)
    if rc is None:
        return None
    d1, d2 = _unit2(ctr, s), _unit2(ctr, e)
    if d1 is None or d2 is None:
        return None
    mid = (g.FirstParameter + g.LastParameter) / 2.0  # the text inside the arc's own sweep
    pm = DA._project(view, pl.multVec(g.value(mid)))
    dm = _unit2(ctr, pm) or d1
    k = DA.DV.view_scale(view)
    r = max(TEXT_MIN, float(g.Radius) * k * 0.6)
    at = (ctr.x * k + dm[0] * r, ctr.y * k + dm[1] * r)
    return DA.dimension(page, view, "Angle3Pt", [r1, rc, r2], at)


def one_angle(DA, page, view, sk, c, verts):
    if c.Type != "Angle" or c.First < 0:
        return None
    if c.Second >= 0:
        return two_lines(DA, page, view, sk, c)
    if c.Second == -2000:
        return arc_angle(DA, page, view, sk, c, verts)
    return None                                  # an angle from the sketch's axes: no edge to put it on


def angle_items(DA, page, views=None, eliminate_duplicates=True, marked=True, not_marked=False, hidden=True,
                sketch_placement=False, source="Entire model", components=None):
    """Model Items' angles: the sketches' Angle constraints, as model_items brings in the other dimensions."""
    D = DA.D
    sections = set()
    if not views:
        views = [v for v in D.views_of(page) if v.TypeId in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem")]
        secs = [v for v in D.views_of(page) if v.TypeId == "TechDraw::DrawViewSection"]
        sections = {v.Name for v in secs}
        views = views + secs
    made = []
    once = DA._parts_shown(page) if eliminate_duplicates else set()
    seen = {getattr(o, "SWModelItemKey", "") for o in page.Document.Objects if hasattr(o, "SWModelItemKey")} \
        if eliminate_duplicates else set()
    for view in views:
        d, _x, _y = D.view_frame(view)
        verts = DA.vertices(view)
        sketches = [] if source == "Selected component" else DA.model_sketches(view, hidden)
        if source in ("Entire model", "Selected component", "Selected feature"):
            sketches += DA.component_sketches(view, components if source == "Selected component" else None, hidden)
        for sk in sketches:
            if not DA._sketch_ok(sk):
                continue
            n = sk.getGlobalPlacement().Rotation.multVec(App.Vector(0, 0, 1))
            if abs(abs(n.dot(d)) - 1) > 1e-6:
                continue
            unmarked = set(getattr(sk, "FWNotForDrawing", []) or [])
            for ci, c in enumerate(sk.Constraints):
                if c.Type != "Angle" or getattr(c, "InVirtualSpace", False):     # hidden: not a model item
                    continue
                is_marked = c.Driving and (c.Name or "#%d" % ci) not in unmarked
                if (is_marked and not marked) or (not is_marked and not not_marked):
                    continue
                key = "%s/%s:%d" % (view.Name, sk.Name, ci)
                if eliminate_duplicates and key in seen:
                    continue
                real = getattr(sk, "_sk", sk)
                same = (real.Document.Name, real.Name, ci)
                if eliminate_duplicates and same in once:
                    continue
                if view.Name in sections and any(k.endswith("/%s:%d" % (sk.Name, ci)) for k in seen):
                    continue
                try:
                    dim = one_angle(DA, page, view, sk, c, verts)
                except Exception as error:
                    _fw_log("drawmiangle one", error)
                    dim = None
                if dim is None:
                    continue
                if sketch_placement:
                    DA._sketch_place(view, sk, c, dim)
                seen.add(key)
                once.add(same)
                DA._mark_part(dim, same)
                dim.addProperty("App::PropertyString", "SWModelItem", "FreeCAD", "the model dimension it shows")
                dim.SWModelItem = "%s.%s" % (sk.Label, c.Name or "Constraint%d" % (ci + 1))
                dim.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "view/sketch:constraint")
                dim.SWModelItemKey = key
                DA._sketch_display(sk, ci, c, dim)
                made.append(dim)
    if made:
        page.Document.recompute()
    return made


def install(DA):
    if getattr(DA, "_fw_mi_angle", False):
        return
    items0 = DA.model_items

    def model_items(page, views=None, eliminate_duplicates=True, marked=True, not_marked=False, hidden=True,
                    sketch_placement=False, source="Entire model", components=None, _items0=items0):
        made = _items0(page, views, eliminate_duplicates, marked, not_marked, hidden, sketch_placement, source,
                       components)
        if not enabled():
            return made
        try:
            more = angle_items(DA, page, views, eliminate_duplicates, marked, not_marked, hidden, sketch_placement,
                               source, components)
        except Exception as error:
            _fw_log("drawmiangle items", error)
            more = []
        return list(made or []) + more
    DA.model_items = model_items
    DA._fw_mi_angle = True
