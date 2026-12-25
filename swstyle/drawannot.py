# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' drawing annotations on TechDraw: Center Mark, Centerline, Model Items and Hole Callout.

- Center Mark: click circles in a view. Single, Linear (the marks joined by a connection line) or Circular
  (joined by a circle through the centres); Mark size, Extended lines; Auto Insert For all holes.
- Centerline: click two straight edges of a view; the centerline runs half-way between them, past their ends.
- Model Items: the dimensions of the model's sketches (lengths, distances, radii, diameters), each put in the views
  that look square at its sketch, on the lines and points it measures; Eliminate duplicates.
- Hole Callout: click a hole's circle; a diameter callout with THRU or its depth.

View geometry (getEdgeByIndex, getVertexByIndex, cosmetic lines) is in the view's own coordinates: model units,
centred on the model, y up. A click maps to it with drawviews.to_geometry.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import html
import math
import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import cosmeticsafe
from . import drawballoonfollow
from . import drawings as D
from . import drawleaderstay
from . import drawlinefollow
from . import drawviews as DV
from . import symbolbox
from . import drawlive as DL

V = App.Vector
CENTER_STYLE = 4      # TechDraw line style: dash-dot (center line)
PHANTOM_STYLE = 5     # TechDraw line style: dash-dot-dot (phantom: datum plane traces)
THIN_WEIGHT = 0.18    # SolidWorks: centre marks and centerlines in the Thin line (0.0071in), not the outline's weight


# --------------------------------------------------------------------------- view geometry

def _fw_xs(v):
    """v's XSource as its model(s) (drawviews.xsource: an assembly view's model parts read back as the model)."""
    from . import drawviews as DV
    return DV.xsource(v)

def straight(e):
    """e as a line where it is one. FreeCAD gives straight edges of a section as splines, all of them in an offset one: no
    tool that asks for a line took them."""
    if type(e.Curve).__name__ != "BSplineCurve" or len(e.Vertexes) < 2:
        return e
    a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
    if (b - a).Length < 1e-7 or any(q.distanceToLine(a, b - a) > 1e-6 for q in e.Curve.getPoles()):
        return e
    import Part
    return Part.makeLine(a, b)


def edge(view, i):
    """The view's edge i, a straight one as a line."""
    return straight(view.getEdgeByIndex(i))


def edges(view):
    out = []
    i = 0
    while True:
        try:
            out.append((i, edge(view, i)))
        except Exception:
            return out
        i += 1


def vertices(view):
    out = []
    i = 0
    while True:
        try:
            out.append((i, view.getVertexByIndex(i).Point))
        except Exception as _fw_err:
            _fw_log("drawannot.py:67", _fw_err)
            return out
        i += 1


def circles(view):
    """(edge index, centre, radius) of the view's full circles and arcs."""
    out = []
    for i, e in edges(view):
        c = e.Curve
        if type(c).__name__ == "Circle":
            out.append((i, V(c.Center.x, c.Center.y, 0), c.Radius))
    return out


def _drawn_edge(view, i):
    """Edge i of the view is a line drawn on it (cosmetic), not one of the model's."""
    try:
        return view.getCosmeticEdgeBySelection("Edge%d" % i) is not None
    except Exception:                   # FreeCAD: ValueError for a model edge
        return False


def hole_rims(view, rims=None):
    """The circles that can be a hole's: circles drawn on the view (a cosmetic thread, a bolt circle) left out."""
    rims = circles(view) if rims is None else rims
    if not getattr(view, "CosmeticEdges", None):
        return rims
    return [rim for rim in rims if not _drawn_edge(view, rim[0])]


def hole_rim(view, hit):
    """(edge index, centre, radius) of the hole when hit is its cosmetic thread's circle, else hit as it is."""
    i, centre, radius = hit
    if not _drawn_edge(view, i):
        return hit
    middle = _shown_centre(view)
    for _o, t in shown_threads(view):
        if t.get("internal") and abs(float(t["other"]) - radius) < 1e-3 and \
                (shown_point(view, V(*t["centre"]), middle) - centre).Length < 1e-3:
            for rim in hole_rims(view):
                if abs(rim[2] - float(t["radius"])) < 1e-3 and (rim[1] - centre).Length < 1e-3:
                    return rim
    return hit


def round_edges(view):
    """The view's circles and arcs sorted as SolidWorks' Auto Insert sorts them: "holes" (full circles),
    "slots" (pairs of half circles of one radius, a slot's ends) and "fillets" (the other arcs)."""
    full, halves, arcs = [], [], []
    groups = []                    # TechDraw may split one arc in pieces: pieces of one circle go together
    for i, e in edges(view):
        c = e.Curve
        if type(c).__name__ != "Circle":
            continue
        centre = V(c.Center.x, c.Center.y, 0)
        closed = e.isClosed() or len(e.Vertexes) < 2
        span = 2 * math.pi if closed else abs(e.LastParameter - e.FirstParameter)
        g = next((g for g in groups if (g[1] - centre).Length < 1e-6 and abs(g[2] - c.Radius) < 1e-6), None)
        if g is None:
            groups.append([i, centre, c.Radius, span])
        else:
            g[3] += span
    for i, centre, r, span in groups:
        item = (i, centre, r)
        if span > 2 * math.pi - 1e-3:
            full.append(item)
        elif abs(span - math.pi) < 1e-3:
            halves.append(item)
        else:
            arcs.append(item)
    slots, used = [], set()
    for a in range(len(halves)):
        for b in range(a + 1, len(halves)):
            if a in used or b in used:
                continue
            if abs(halves[a][2] - halves[b][2]) < 1e-6 and (halves[a][1] - halves[b][1]).Length > 1e-6:
                slots.append((halves[a], halves[b]))
                used.update((a, b))
    arcs += [h for n, h in enumerate(halves) if n not in used]
    return {"holes": full, "slots": slots, "fillets": arcs}


def circle_under(page, p, reach):
    """(view, (index, centre, radius)) of the circle within reach (sheet mm) of sheet point p, looking through
    every view under p (view boxes can overlap); (first view or None, None) when none is hit."""
    vs = DV.views_at(page, p, details=True)
    for v in vs:
        k = DV.view_scale(v) or 1.0
        hit = circle_at(v, DV.to_geometry(v, p), reach / k)
        if hit is not None:
            return v, hit
    return (vs[0] if vs else None), None


def circle_at(view, g, tol):
    """The circle of view whose rim is nearest geometry point g, within tol."""
    best = None
    for i, c, r in circles(view):
        dist = abs(math.hypot(g[0] - c.x, g[1] - c.y) - r)
        if dist <= tol and (best is None or dist < best[0]):
            best = (dist, i, c, r)
    return best[1:] if best else None


def line_at(view, g, tol):
    """The straight edge of view nearest geometry point g, within tol: (index, start, end)."""
    best = None
    for i, e in edges(view):
        if type(e.Curve).__name__ not in ("Line", "LineSegment") or len(e.Vertexes) < 2:
            continue
        a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
        dist = _dist_seg(g, a, b)
        if dist <= tol and (best is None or dist < best[0]):
            best = (dist, i, a, b)
    return best[1:] if best else None


def _dist_seg(p, a, b):
    dx, dy = b.x - a.x, b.y - a.y
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 < 1e-18 else max(0.0, min(1.0, ((p[0] - a.x) * dx + (p[1] - a.y) * dy) / L2))
    return math.hypot(p[0] - a.x - t * dx, p[1] - a.y - t * dy)


def _styled(view, tag, style=CENTER_STYLE, weight=THIN_WEIGHT):
    try:
        ce = view.getCosmeticEdge(tag)
        fmt = ce.Format
        if isinstance(fmt, dict):                 # FreeCAD 1.1: {'style', 'weight', 'color', 'visible'}
            fmt = dict(fmt)
            fmt["style"] = style
            if weight:
                fmt["weight"] = weight
            ce.Format = fmt
        else:
            fmt = list(fmt) if isinstance(fmt, tuple) else fmt
            if isinstance(fmt, list) and fmt:
                fmt[0] = style
                if weight and len(fmt) > 1:
                    fmt[1] = weight
                ce.Format = tuple(fmt)
        view.replaceCosmeticEdge(ce) if hasattr(view, "replaceCosmeticEdge") else None
    except Exception as _fw_err:
        _fw_log("drawannot.py:174", _fw_err)
    return tag


class quiet_view:
    """with quiet_view(view): many cosmetic lines at once. TechDraw redraws the whole view for each cosmetic line
    made or restyled; on a big view (50 parts, 400 edges) that was about 6 s for one center mark and 20 minutes
    for Auto insert's center marks on 12 views. Hidden meanwhile, the view is drawn once, at the end (0.08 s a
    mark). A view hidden already, or one inside another quiet_view, is left as it is."""

    def __init__(self, view):
        self.view = view
        self.vo = None

    def __enter__(self):
        _BATCH[0] += 1
        try:
            vo = self.view.ViewObject
            if vo is not None and vo.Visibility:
                vo.Visibility = False
                self.vo = vo
        except Exception as _fw_err:
            _fw_log("drawannot.py:quiet_view", _fw_err)
        return self

    def __exit__(self, *exc):
        _BATCH[0] -= 1
        if _BATCH[0] <= 0:
            _BATCH[0] = 0
            _CENTRES.clear()
        if self.vo is not None:
            try:
                self.vo.Visibility = True
                from . import drawprint
                drawprint.widths_on_screen(self.view)
            except Exception as _fw_err:
                _fw_log("drawannot.py:quiet_view show", _fw_err)
        return False


_BATCH = [0]
_CENTRES = {}


def _model_centre(view):
    """DV.model_centre, kept for the view while a quiet_view batch runs: the model does not change meanwhile, and
    it cost 35 ms a call on a 50-part view (one call per center mark)."""
    if not _BATCH[0]:
        return DV.model_centre(view)
    key = view.Name
    if key not in _CENTRES:
        _CENTRES[key] = DV.model_centre(view)
    return V(_CENTRES[key])


def _shown_middle(view):
    """_shown_centre, kept as _model_centre is."""
    if not _BATCH[0]:
        return _shown_centre(view)
    key = view.Name, "shown"
    if key not in _CENTRES:
        _CENTRES[key] = _shown_centre(view)
    return V(_CENTRES[key])


def _tags(view, name):
    if not hasattr(view, name):
        view.addProperty("App::PropertyStringList", name, "FreeCAD", "Annotations made of cosmetic lines")
    return list(getattr(view, name))


KEPT = []      # (view, cosmetic tag) of every annotation line made this session (PMs put them on a layer)


def _keep(view, name, tags):
    _tags(view, name)
    setattr(view, name, list(getattr(view, name)) + [t for t in tags if t])
    KEPT.extend((view, t) for t in tags if t)


# --------------------------------------------------------------------------- Center Mark
SOLID_STYLE = 1


def center_mark(view, centre, radius, size=2.5, extended=None, gap=1.5, angle=0.0, font=None):
    """A center mark: a cross of mark size at the centre; with extended lines (SolidWorks' default, Document
    Properties > Centerlines/Center Marks) a gap of mark size, then a line out past the rim on each side (sheet
    mm). angle (degrees) turns the cross (SolidWorks' Angle); font False draws it solid (Centerline font: on for
    ISO and the others, off for ANSI, as SolidWorks' templates). None: the drawing's defaults."""
    if extended is None or font is None:
        page = None
        try:
            page = next((p for p in view.InList if p.TypeId == "TechDraw::DrawPage"), None)
        except Exception as _fw_err:
            _fw_log("drawannot.py:center_mark page", _fw_err)
        if extended is None:
            try:
                from . import drawdocprops as DDP
                extended = bool(DDP.row(view.Document, "Centerlines/Center Marks", "Extended lines", True))
            except Exception:
                extended = True
        if font is None:
            font = page is None or _standard(page) != "ANSI"
    with quiet_view(view):
        return _center_mark(view, centre, radius, size, extended, gap, angle, font)


def _mark_lines(view, centre, radius, size, extended, gap, angle):
    """[(end, end)] of a center mark's lines in view geometry: the cross, then the extended lines."""
    k = DV.view_scale(view)
    s = size / k
    lines = []
    ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    out = radius + gap / k
    split = extended and out > 2 * s + 1e-6
    arm = max(s, out) if extended and not split else s      # a small hole: the cross itself runs past the rim
    for dx, dy in ((ca, sa), (-sa, ca)):
        a = V(centre.x - dx * arm, centre.y - dy * arm, 0)
        b = V(centre.x + dx * arm, centre.y + dy * arm, 0)
        lines.append((a, b))
        if split:
            for sgn in (1, -1):         # past the gap, out beyond the circle
                a = V(centre.x + sgn * dx * 2 * s, centre.y + sgn * dy * 2 * s, 0)
                b = V(centre.x + sgn * dx * out, centre.y + sgn * dy * out, 0)
                lines.append((a, b))
    return lines


def relined(view, tags, lines):
    """A center mark's lines drawn again as lines (_mark_lines) says, each the line it was: it keeps its look, its layer
    and the dimensions on it, and Undo of an earlier step still finds it. The four past the circle come and go with
    the room for them. The tags in the order of lines, None when one of its lines is gone."""
    edges = [view.getCosmeticEdge(t) for t in tags]
    if len(tags) not in (2, 6) or len(lines) not in (2, 6) or None in edges:
        return None
    cross, now = ((0, len(n) // 2) for n in (tags, lines))
    keep = zip(range(len(tags)), range(len(lines))) if len(tags) == len(lines) else zip(cross, now)
    out = [None] * len(lines)
    with cosmeticsafe.editing(view):
        for i, j in keep:
            cosmeticsafe.set_ends(edges[i], *lines[j])
            out[j] = tags[i]
        for j in [j for j, t in enumerate(out) if t is None]:
            out[j] = view.makeCosmeticLine(*lines[j])
            view.getCosmeticEdge(out[j]).Format = dict(edges[cross[j // 3]].Format)
    gone = [t for t in tags if t not in out]
    cosmeticsafe.drop_edges(view, gone)
    _tags(view, "SWCenterMarks")
    view.SWCenterMarks = [t for t in view.SWCenterMarks if t not in gone] + [t for t in out if t not in tags]
    view.touch()
    return out


def _center_mark(view, centre, radius, size, extended, gap, angle, font):
    style = CENTER_STYLE if font else SOLID_STYLE
    tags = [_styled(view, view.makeCosmeticLine(a, b), style)
            for a, b in _mark_lines(view, cosmeticsafe.flat(view, centre), radius, size, extended, gap, angle)]
    _keep(view, "SWCenterMarks", tags)
    _remember_mark(view, tags, centre, radius, size, extended, gap, angle, font)
    return tags


_OLD_ROWS = {}      # (document, view) -> (SWCenterMarkAnchors as stored, the same from the view's own middle)


def mark_rows(view):
    """SWCenterMarkAnchors, [row]. FreeWorks 0.5.4 measured them from the middle of the model, though FreeCAD 26.3 draws a section
    or detail view around a middle of its own. Such rows get the model point that their mark is drawn on; the file keeps them as
    they are until a mark changes. (A drawing that FreeCAD 1.1 saved has the right points.)"""
    rows = list(getattr(view, "SWCenterMarkAnchors", []) or [])
    if not rows or hasattr(view, "SWMarksFromOrigin") or not DV.has_own_middle(view) or not view.getVisibleEdges():
        return rows                             # (not drawn yet: its model may still be on its way)
    saved = re.match(r"(\d+)\.(\d+)", view.Document.getProgramVersion() or "")
    if saved is None or (int(saved[1]), int(saved[2])) < (26, 3):
        return rows
    key = view.Document.Name, view.Name
    if _OLD_ROWS.get(key, (None,))[0] != rows:
        from . import drawviewbodies
        middle, (_d, x, y), out = _model_centre(view), D.view_frame(view), []
        lines = {line.Tag: line for line in list(view.CosmeticEdges) + list(getattr(view, drawviewbodies.AWAY, []) or [])}
        for row in rows:
            parts = row.split("|")
            line = lines.get(parts[0].split(",")[0])
            if line is not None:
                g = _as_parent(view, (line.Start + line.End) * 0.5, -1)
                p = middle + x * g.x + y * g.y
                parts[1] = "%.6g,%.6g,%.6g" % (p.x, p.y, p.z)
            out.append("|".join(parts))
        _OLD_ROWS[key] = rows, out
    return list(_OLD_ROWS[key][1])


def _set_mark_rows(view, rows):
    if "SWCenterMarkAnchors" not in view.PropertiesList:
        view.addProperty("App::PropertyStringList", "SWCenterMarkAnchors", "FreeCAD", "center marks' model points")
        view.setPropertyStatus("SWCenterMarkAnchors", ["Hidden"])
    if DV.has_own_middle(view) and not hasattr(view, "SWMarksFromOrigin"):
        view.addProperty("App::PropertyBool", "SWMarksFromOrigin", "FreeCAD", "center marks' points are from the view's own middle")
        view.setPropertyStatus("SWMarksFromOrigin", ["Hidden"])
    view.SWCenterMarkAnchors = rows


def _anchor(view, g):
    """The point of the model, as SWCenterMarkAnchors has it, behind g (view geometry)."""
    _d, x, y = D.view_frame(view)
    g = _as_parent(view, cosmeticsafe.flat(view, g), -1)
    return _model_centre(view) + x * g.x + y * g.y


def _remember_mark(view, tags, centre, radius, size, extended, gap, angle, font):
    """A center mark keeps the model point it marks (SWCenterMarkAnchors), so it follows its hole when the
    model changes (follow_center_marks)."""
    try:
        d, x, y = D.view_frame(view)
        centre = _as_parent(view, cosmeticsafe.flat(view, centre), -1)
        p = _model_centre(view) + x * centre.x + y * centre.y
        rows = mark_rows(view)
        rows.append("%s|%.9g,%.9g,%.9g|%.6g|%.6g|%d|%.6g|%.6g|%d" % (
            ",".join(tags), p.x, p.y, p.z, radius, size, bool(extended), gap, angle, bool(font)))
        _set_mark_rows(view, rows)
        from . import drawmarkscale, drawnames
        drawnames.remember_mark(view, rows[-1])
        drawmarkscale.remember_marks(view)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: center mark anchor: %s\n" % error)


def same_anchor(q, p):
    """A mark's remembered point q is p. It was written with six digits before 0.5.5: 0.0005 beside it at 100 mm."""
    return (q - p).Length < 1e-4 + 1e-5 * max(abs(p.x), abs(p.y), abs(p.z))


def has_center_mark(view, centre):
    """True when the circle at centre (view coordinates) already has a center mark (an auto one too): SolidWorks
    puts one mark on a hole, a second click does not add another (drawings-land281)."""
    try:
        d, x, y = D.view_frame(view)
        centre = _as_parent(view, cosmeticsafe.flat(view, centre), -1)
        p = _model_centre(view) + x * centre.x + y * centre.y
        live = set(getattr(view, "SWCenterMarks", []) or [])
        for row in mark_rows(view):
            parts = row.split("|")
            if len(parts) < 2 or not any(t in live for t in parts[0].split(",") if t):
                continue
            q = V(*[float(t) for t in parts[1].split(",")])
            if same_anchor(q, p):
                return True
    except Exception as _fw_err:
        _fw_log("drawannot.py:has_center_mark", _fw_err)
    return False


def drop_center_mark(view, centre):
    """Remove the center mark on the circle at centre (view coordinates), so the Center Mark PM can draw it again
    with its settings: SolidWorks' PM edits the mark a hole already has (an auto one too) instead of adding a
    second (drawings-land282). True when one was removed."""
    try:
        d, x, y = D.view_frame(view)
        centre = _as_parent(view, cosmeticsafe.flat(view, centre), -1)
        p = _model_centre(view) + x * centre.x + y * centre.y
        live = list(getattr(view, "SWCenterMarks", []) or [])
        rows = mark_rows(view)
        for row in rows:
            parts = row.split("|")
            tags = [t for t in parts[0].split(",") if t] if parts else []
            if len(parts) < 2 or not any(t in live for t in tags):
                continue
            if not same_anchor(V(*[float(t) for t in parts[1].split(",")]), p):
                continue
            cosmeticsafe.drop_edges(view, tags)
            view.SWCenterMarks = [t for t in live if t not in tags]
            _set_mark_rows(view, [r for r in rows if r is not row])
            return True
    except Exception as _fw_err:
        _fw_log("drawannot.py:drop_center_mark", _fw_err)
    return False


def follow_center_marks(view):
    """Center marks follow their holes after a model change (SolidWorks): each mark's model point is projected
    again, onto the circle of its radius nearest it; a mark that moved is drawn again there."""
    if not view.getVisibleEdges():       # while a drawing is opened its model is not there yet
        return False
    touched = "Touched" in view.State
    _BATCH[0] += 1                       # the model centre found once for all the marks (35 ms each on a big view)
    try:
        changed = _follow_center_marks(view)
        if changed:
            _measure_marks(view)
        return changed
    finally:
        if not touched:
            view.purgeTouched()
        _BATCH[0] -= 1
        if _BATCH[0] <= 0:
            _BATCH[0] = 0
            _CENTRES.clear()


def _measure_marks(view):
    """The dimensions on center marks measured again: FreeCAD does that when their view is worked out, and the marks went to
    their holes after it."""
    for dim in cosmeticsafe.dimensions_on(view, {t for row in mark_rows(view) for t in row.split("|")[0].split(",")}):
        dim.recompute()


def lost_lines(view):
    """The tags of the view's center marks and centerlines that are shown as lost."""
    lost = _lost_marks(view)
    out = {row.split("|")[0] for row in getattr(view, "SWLostLines", None) or ()}
    return out | {t for row in lost and mark_rows(view) for t in row.split("|")[0].split(",") if row.split("|")[1] in lost}


def _line_of_mark(view, tag):
    try:
        return view.getCosmeticEdge(tag) if tag else None
    except ValueError:                  # "edge ... not found"
        return None


def marks_drawn(view):
    """The lines of the view's center marks are in its picture. After opening a drawing FreeCAD draws the model first, and
    puts the added lines on it a moment later."""
    tags = [row.split("|")[0].split(",")[0] for row in getattr(view, "SWCenterMarkAnchors", None) or []]
    return all(_line_of_mark(view, t) is not None for t in tags if t)


def _middle_of_mark(view, tag):
    line = _line_of_mark(view, tag)
    return None if line is None else cosmeticsafe.shown(view, V((line.Start.x + line.End.x) / 2, (line.Start.y + line.End.y) / 2, 0))


def _new_circles(view, circs):
    """[(centre, radius)] of those circles that were not there before the last change of the model."""
    from . import drawmaint
    known = drawmaint._looked(view)
    if not known or known["prev"] is None:
        return []
    now, before = known["cur"].edges, known["prev"]
    return [(c, r) for i, c, r in circs if i < len(now) and now[i] not in before]


def _circle_of_mark(g, radius, circs, new, marked):
    """(centre, radius) of the circle that the center mark at g is on now, None when there is none. new: _new_circles, marked:
    where the view's marks are."""
    away = lambda c: math.dist((c.x, c.y), (g.x, g.y))
    same = [c for _i, c, r in circs if abs(r - radius) < 1e-3]
    near = min(same, key=away, default=None)
    if near is not None and away(near) < 1e-4:
        return near, radius
    unmarked = lambda c: all(math.dist((c.x, c.y), (m.x, m.y)) > 1e-3 for m in marked)
    free = [c for c, r in new if abs(r - radius) < 1e-3 and unmarked(c)]
    moved = min(free, key=away, default=None)
    if moved is not None and (away(moved) < 20.0 or all((c - moved).Length < 1e-3 for c in free)):
        return moved, radius                    # further than that when it can only be this one
    sizes = [r for c, r in new if away(c) < 1e-3] or [r for _i, c, r in circs if away(c) < 1e-4]    # (seen before, as after Undo)
    if sizes:
        return g, min(sizes, key=lambda r: abs(r - radius))     # the hole has another size
    near = min(filter(unmarked, same), key=away, default=None)
    return (near, radius) if near is not None and away(near) < 20.0 else None


def _places_of_marks(view, rows, hold):
    """{number of a row: where in the view its mark belongs}"""
    out = {}
    for i, row in enumerate(rows):
        try:
            tags, p = row.split("|")[:2]
            mid = _middle_of_mark(view, tags.split(",")[0])
            if mid is not None:
                out[i] = mid if hold else _project_own(view, V(*[float(v) for v in p.split(",")]))
        except Exception as error:
            App.Console.PrintLog("FreeCAD: center mark place: %s\n" % error)
    return out


def _circles_of_marks(view, rows, circs, new, marked, hold, lost, but=()):
    """{number of a row: its _circle_of_mark}. The mark that is nearest to a circle chooses first and one that has lost its own
    last, or the mark of a hole that is gone takes the hole of another one that has moved. A mark whose hole has a name of
    FreeCAD's (drawnames.py) goes by that."""
    from . import drawnames
    todo, out, by_number = [], {}, {i: (c, r) for i, c, r in circs}
    for i, row in enumerate(rows):
        if i in but:
            continue
        try:
            tags, p, radius = row.split("|")[:3]
            mid, radius = _middle_of_mark(view, tags.split(",")[0]), float(radius)
            if mid is None or radius <= 0:
                continue
            g = mid if hold else _project_own(view, V(*[float(v) for v in p.split(",")]))
            away = min((math.dist((c.x, c.y), (g.x, g.y)) for _i, c, r in circs if abs(r - radius) < 1e-3), default=1e9)
            there = drawnames.circle_of_mark(view, row)
            if there in by_number or there == drawnames.GONE and away > 1e-4:
                out[i] = by_number.get(there)
                if out[i] is not None:
                    marked.append(out[i][0])
                continue
            todo.append((p in lost, away, i, g, radius))
        except Exception as error:
            App.Console.PrintLog("FreeCAD: center mark follow: %s\n" % error)
    for _lost, _away, i, g, radius in sorted(todo, key=lambda t: t[:3]):
        out[i] = _circle_of_mark(g, radius, circs, new, marked)
        if out[i] is not None:
            marked.append(out[i][0])
    if any(hit is None for hit in out.values()):
        _whole_patterns(view, rows, circs, out, _places_of_marks(view, rows, hold))
    return out


def _whole_patterns(view, rows, circs, out, places):
    """FreeCAD gives the holes of a pattern one name. When all of them had a mark, and there are as many as before, the marks that
    found no hole by place and size belong to the holes that have none: the pattern moved and its holes got another size at once."""
    from . import drawnames
    of = lambda keys: frozenset((k.split("|")[0], k.split("|")[-1]) for k in keys)       # (feature, line of its sketch)
    same = lambda a, b: math.dist((a.x, a.y), (b.x, b.y)) < 1e-3
    marks, holes = {}, {}
    for i in out:
        marks.setdefault(of(drawnames.keys_of_mark(view, rows[i])), []).append(i)
    if not any(name and len(group) > 1 and any(out[i] is None for i in group) for name, group in marks.items()):
        return
    for n, c, r in circs:
        there = holes.setdefault(of(drawnames.keys_of_circle(view, n)), [])
        if not any(same(c, other) for other, _r in there):          # (the two circles of a countersink are one hole)
            there.append((c, r))
    for name, group in marks.items():
        there = holes.get(name, [])
        left = [i for i in group if out[i] is None]
        free = [h for h in there if not any(out[i] is not None and same(out[i][0], h[0]) for i in out)]
        if not name or not left or len(group) < 2 or len(group) != len(there) or len(left) != len(free):
            continue
        at = {i: places[i] for i in left}
        middle = lambda points: V(sum(p.x for p in points) / len(points), sum(p.y for p in points) / len(points), 0)
        shift = middle([c for c, _r in free]) - middle(list(at.values()))
        for _away, i, k in sorted((math.dist((at[i].x + shift.x, at[i].y + shift.y), (c.x, c.y)), i, k)
                                  for i in left for k, (c, _r) in enumerate(free)):
            if out[i] is None and free[k] is not None:
                out[i], free[k] = free[k], None


_ON_HOLE = set()        # (document, view, first line of the mark): center marks that were on their circle in this session


def _lost_marks(view):
    """{model point of a center mark, as in its row: the colour it had before its circle went away}"""
    return dict(row.split("|") for row in getattr(view, "SWLostMarks", []) or [])


def _show_lost(view, tags, point, lost, gone):
    """The mark at point in the colour of a lost dimension (gone), or in its own again."""
    from . import drawcosmeticfmt, drawmaint
    if gone == (point in lost):
        return False
    colour = drawmaint.dangling_color() if gone else tuple(float(c) for c in lost.pop(point).split(","))
    with cosmeticsafe.editing(view):
        for tag in tags:
            style, weight, own = drawcosmeticfmt.get_format(view, tag)
            if gone:
                lost.setdefault(point, "%g,%g,%g" % own)
            drawcosmeticfmt.set_format(view, tag, (style, weight, colour))
    return True


def _keep_lost(view, lost):
    rows = sorted("|".join(row) for row in lost.items())
    if rows != list(getattr(view, "SWLostMarks", []) or []):
        if "SWLostMarks" not in view.PropertiesList:
            view.addProperty("App::PropertyStringList", "SWLostMarks", "FreeCAD", "center marks whose circle is gone, and their colour")
            view.setPropertyStatus("SWLostMarks", ["Hidden"])
        view.SWLostMarks = rows


def _follow_center_marks(view):
    from . import drawmaint, drawnames, drawslotmark, drawstay
    rows = mark_rows(view)
    if not rows:
        return False
    circs = circles(view)
    new = _new_circles(view, circs)
    hold = drawstay.lines_hold(view)
    marked = [m for m in (_middle_of_mark(view, row.split(",")[0].split("|")[0]) for row in rows) if m is not None]
    out, changed, lost, names, went = [], False, _lost_marks(view), {}, {}
    with drawmaint.one_look():                  # (read before a mark is drawn anew: that takes the view's lines away for a moment)
        slots = drawslotmark.follow(view, rows, circs, _places_of_marks(view, rows, hold))
        turns = {i: drawslotmark.turned(view, rows[i], s) for i, s in slots.items()}
        hits = _circles_of_marks(view, rows, circs, new, marked, hold, lost, slots)
        hits.update({i: s and s[1:3] for i, s in slots.items()})
        for i, hit in hits.items():
            edge = slots[i][0][0] if slots.get(i) else next((n for n, c, r in circs if hit is not None and abs(r - hit[1]) < 1e-3 and
                         math.dist((c.x, c.y), (hit[0].x, hit[0].y)) < 1e-3), None)
            names[i] = edge is not None and drawnames.keys_of_circle(view, edge) or drawnames.keys_of_mark(view, rows[i])
        gone = {i for i, row in enumerate(rows) if hits.get(i) is None and drawnames.circle_of_mark(view, row) == drawnames.GONE}
    for i, row in enumerate(rows):
        try:
            tags, p, radius, size, ext, gap, angle, font = row.split("|")
            tags = [t for t in tags.split(",") if t]
            point, key = p, (view.Document.Name, view.Name, tags[0] if tags else "")
            p = V(*[float(v) for v in p.split(",")])
            radius = was = float(radius)
            turn = turns.get(i, 0.0)
            if turn:
                angle = "%.6g" % (float(angle) + turn)
                row = "|".join(row.split("|")[:6] + [angle, font])
            mid = _middle_of_mark(view, tags[0] if tags else "")
            if mid is None:
                out.append(row)
                continue
            stored = _project_own(view, p)
            g = mid if hold else stored
            hit = hits.get(i)
            if hit is not None:
                g, radius = hit
                _ON_HOLE.add(key)
            if hit is not None or key in _ON_HOLE or i in gone:
                changed |= _show_lost(view, tags, point, lost, hit is None)
            at = p + _anchor(view, g) - _anchor(view, stored)       # (how deep it lies counts when the view shows another side)
            if not same_anchor(p, at) or radius != was:
                row = "|".join([",".join(tags), "%.9g,%.9g,%.9g" % (at.x, at.y, at.z), "%.6g" % radius] + row.split("|")[3:])
                if point in lost:
                    lost[row.split("|")[1]] = lost.pop(point)
            if i in slots:
                went[i] = mid, V(g.x, g.y, 0)
            if (mid - g).Length < 1e-4 and radius == was and not turn:
                out.append(row)
                continue
            lines = _mark_lines(view, cosmeticsafe.flat(view, g), radius, float(size), bool(int(ext)), float(gap), float(angle))
            now = relined(view, tags, lines)
            if now is not None:
                out.append("|".join([",".join(now)] + row.split("|")[1:]))
                changed = True
                continue
            cosmeticsafe.drop_edges(view, tags)
            kept = [t for t in (getattr(view, "SWCenterMarks", []) or []) if t not in tags]
            view.SWCenterMarks = kept
            _set_mark_rows(view, out + rows[i + 1:])
            center_mark(view, V(g.x, g.y, 0), radius, float(size), bool(int(ext)), float(gap), float(angle), bool(int(font)))
            new_rows = list(view.SWCenterMarkAnchors)
            out.append(new_rows[-1])
            changed = True
        except Exception as error:
            App.Console.PrintLog("FreeCAD: center mark follow: %s\n" % error)
            out.append(row)
    if changed or out != rows:
        _set_mark_rows(view, out)
    for i, keys in names.items():
        drawnames.remember_mark(view, out[i], keys)
    drawslotmark.keep(view, {i: (rows[i], out[i]) for i in slots}, slots, went)
    _keep_lost(view, lost)
    drawstay.lines_are_right(view)
    return changed


def connection_line(view, a, b):
    tag = _styled(view, cosmeticsafe.line(view, V(a.x, a.y, 0), V(b.x, b.y, 0)))
    _keep(view, "SWCenterMarks", [tag])
    return tag


def pattern_circle(view, centres):
    """The circle through three or more centres (Circular center mark), else None."""
    if len(centres) < 3:
        return None
    found = _circle_through(centres)
    if found is None:
        return None
    tag = _styled(view, cosmeticsafe.circle(view, *found))
    _keep(view, "SWCenterMarks", [tag])
    return found


def _circle_through(centres):
    """(centre, radius) of the circle through the first three centres, else None."""
    from .fwsketch.geom import circumcenter
    a, b, c = [(pt.x, pt.y) for pt in centres[:3]]
    centre = circumcenter(a, b, c, min_det=1e-9)
    if centre is None:
        return None
    x, y = centre
    return V(x, y, 0), math.hypot(a[0] - x, a[1] - y)


def mark_picked(view, picked, circular=False):
    """Center marks on the circles [(index, centre, radius)] of view; circular: joined as the Circular set of the Center Mark
    page, with the circle through them, a radial line to each and a mark in the middle. False when they lie on no circle."""
    through = _circle_through([c for _i, c, _r in picked]) if circular else None
    if circular and through is None:
        return False
    for _i, centre, radius in picked:
        if not has_center_mark(view, centre):
            center_mark(view, centre, radius)
    if circular:
        pattern_circle(view, [c for _i, c, _r in picked])
        if not has_center_mark(view, through[0]):
            center_mark(view, through[0], 0.0, extended=False)
        for _i, centre, _r in picked:
            connection_line(view, through[0], centre)
    return True


def marked(view, centre):
    return any((c - centre).Length < 1e-6 for c in getattr(view, "_fw_marked", []))


class CenterMarkPanel(D._Panel):
    TITLE = "Center Mark"
    LAYER = True
    GROUP_ORDER = ("Auto Insert", "Manual Insert Options", "Display Attributes", "Angle", "Layer")   # as SolidWorks
    PIXMAP = "TechDraw_ExtensionCircleCenterLines"

    def build(self):
        self.say("Click circles or arcs in a view to put center marks on them.")
        box, lay = D._group("Manual Insert Options", self.form)
        row = QtWidgets.QHBoxLayout()
        self.kind = QtWidgets.QButtonGroup(box)
        for n, k in enumerate(("Single", "Linear", "Circular")):
            b = QtWidgets.QToolButton(box)
            b.setText(k)
            b.setCheckable(True)
            b.setObjectName("SWCenterMark" + k)
            b.setToolTip({"Single": "Single Center Mark", "Linear": "Linear Center Mark",
                          "Circular": "Circular Center Mark"}[k])
            self.kind.addButton(b, n)
            row.addWidget(b)
            b.setChecked(n == 0)
        lay.addLayout(row)
        self.connect = QtWidgets.QCheckBox("Connection lines", box)
        self.connect.setObjectName("SWCenterMarkConnect")
        self.connect.setChecked(True)
        lay.addWidget(self.connect)
        # SolidWorks' Circular center mark: Circular lines, Radial lines, Base center mark
        self.circ_lines = QtWidgets.QCheckBox("Circular lines", box)
        self.circ_lines.setObjectName("SWCenterMarkCircularLines")
        self.circ_lines.setChecked(True)
        self.radial = QtWidgets.QCheckBox("Radial lines", box)
        self.radial.setObjectName("SWCenterMarkRadialLines")
        self.radial.setChecked(True)
        self.base_mark = QtWidgets.QCheckBox("Base center mark", box)
        self.base_mark.setObjectName("SWCenterMarkBase")
        self.base_mark.setChecked(True)
        for w in (self.circ_lines, self.radial, self.base_mark):
            lay.addWidget(w)

        def shown(*_):
            kind = self.kind.checkedButton().text() if self.kind.checkedButton() else "Single"
            self.connect.setVisible(kind == "Linear")
            for w in (self.circ_lines, self.radial, self.base_mark):
                w.setVisible(kind == "Circular")
            self.chain = []
        self.kind.buttonClicked.connect(shown)
        shown()
        self.lay.addWidget(box)
        box, lay = D._group("Auto Insert", self.form)
        self.auto = QtWidgets.QCheckBox("For all holes", box)
        self.auto.setObjectName("SWCenterMarkAllHoles")
        self.auto.toggled.connect(self.all_holes)
        lay.addWidget(self.auto)
        self.auto_fillets = QtWidgets.QCheckBox("For all fillets", box)
        self.auto_fillets.setObjectName("SWCenterMarkAllFillets")
        self.auto_fillets.toggled.connect(lambda on: self.all_of("fillets", on))
        lay.addWidget(self.auto_fillets)
        self.auto_slots = QtWidgets.QCheckBox("For all slots", box)
        self.auto_slots.setObjectName("SWCenterMarkAllSlots")
        self.auto_slots.toggled.connect(lambda on: self.all_of("slots", on))
        lay.addWidget(self.auto_slots)
        self.lay.addWidget(box)
        box, lay = D._group("Display Attributes", self.form)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Mark size:", box))
        self.size = QtWidgets.QDoubleSpinBox(box)
        self.size.setObjectName("SWCenterMarkSize")
        self.size.setRange(0.1, 100)
        self.size.setValue(2.5)
        self.size.setSuffix("mm")
        row.addWidget(self.size)
        lay.addLayout(row)
        self.extended = QtWidgets.QCheckBox("Extended lines", box)
        self.extended.setObjectName("SWCenterMarkExtended")
        lay.addWidget(self.extended)
        self.font = QtWidgets.QCheckBox("Centerline font", box)
        self.font.setObjectName("SWCenterMarkFont")
        self.font.setChecked(True)
        lay.addWidget(self.font)
        # SolidWorks: Use document defaults (on) takes Mark size and Extended lines from Document Properties
        self.docdef = QtWidgets.QCheckBox("Use document defaults", box)
        self.docdef.setObjectName("SWCenterMarkDocDefaults")
        lay.insertWidget(0, self.docdef)
        try:
            from . import drawdocprops as DDP
            self._doc_size = float(DDP.row(self.doc, "Centerlines/Center Marks", "Size", self.size.value()))
            self._doc_ext = bool(DDP.row(self.doc, "Centerlines/Center Marks", "Extended lines", True))
        except Exception:
            self._doc_size, self._doc_ext = self.size.value(), True

        def docdef(on):
            # NO DEAD CONTROLS: Mark size / Extended lines stay live; using one turns Use document defaults off
            if on:
                self.size.setValue(self._doc_size)
                self.extended.setChecked(self._doc_ext)
        self.docdef.toggled.connect(docdef)
        self.docdef.setChecked(True)
        DL.sets(self.docdef, False, self.size, self.extended)
        self.lay.addWidget(box)
        box, lay = D._group("Angle", self.form)
        self.angle = QtWidgets.QDoubleSpinBox(box)
        self.angle.setObjectName("SWCenterMarkAngle")
        self.angle.setRange(-360, 360)
        self.angle.setDecimals(2)
        self.angle.setSuffix("°")                # as every other PM (drawings-land281)
        lay.addWidget(self.angle)
        self.lay.addWidget(box)
        self.chain = []         # (view, centre) of the Linear / Circular set so far

    def mark(self, view, centre, radius):
        done = getattr(view, "_fw_marked_tags", None)
        key = (view.Name, round(centre.x, 6), round(centre.y, 6))
        made = self.__dict__.setdefault("done", {})
        settings = (round(self.size.value(), 6), self.extended.isChecked(), round(self.angle.value(), 6),
                    self.font.isChecked())
        if made.get(key) == settings:
            return False            # already drawn with these settings on this page
        made[key] = settings        # a new Mark size / angle then a click again: the mark takes them (SolidWorks)
        if has_center_mark(view, centre):
            # SolidWorks: the PM's settings go to the mark the hole already has; never a second mark
            drop_center_mark(view, centre)
            self.say("Center mark updated.")
        center_mark(view, centre, radius, self.size.value(), self.extended.isChecked(),
                    angle=self.angle.value(), font=self.font.isChecked())
        return True

    def sheet_click(self, p):
        view, hit = circle_under(self.page, p, 2.0)
        if view is None:
            self.say("Click a circle or an arc inside a drawing view.")
            return True
        if hit is None:
            self.say("Click on a circle or an arc.")
            return True
        i, c, r = hit
        self.mark(view, c, r)
        kind = self.kind.checkedButton().text()
        if kind != "Single":
            self.chain = [(v, cc) for v, cc in self.chain if v is view]
            if self.chain and kind == "Linear" and self.connect.isChecked():
                connection_line(view, self.chain[-1][1], c)
            self.chain.append((view, c))
            if kind == "Circular":
                self.circular(view, c)
        self.doc.recompute()
        return True

    def circular(self, view, c):
        """The Circular set: from its third mark on, the pattern circle, a radial line to each mark and the
        base center mark at the pattern's centre."""
        centres = [cc for _, cc in self.chain]
        if len(centres) < 3:
            return
        done = self.__dict__.setdefault("circ_done", {})
        state = done.get(view.Name)
        if state is None:
            got = _circle_through(centres)
            if got is None:
                return
            mid, r = got
            if self.circ_lines.isChecked():
                tag = _styled(view, cosmeticsafe.circle(view, V(mid.x, mid.y, 0), r))
                _keep(view, "SWCenterMarks", [tag])
            if self.base_mark.isChecked():
                center_mark(view, mid, 0.0, self.size.value(), False, angle=self.angle.value(), font=self.font.isChecked())
            state = done[view.Name] = (mid, set())
            todo = centres
        else:
            todo = [c]
        mid, joined = state
        if self.radial.isChecked():
            for cc in todo:
                key = (round(cc.x, 6), round(cc.y, 6))
                if key not in joined:
                    joined.add(key)
                    connection_line(view, mid, cc)

    def all_holes(self, on):
        self.all_of("holes", on)

    def all_of(self, kind, on):
        if not on:
            return
        for view in DV.D.views_of(self.page):
            try:
                found = round_edges(view)[kind]
            except Exception:
                continue
            for item in found:
                if kind == "slots":
                    (i1, c1, r1), (i2, c2, r2) = item
                    self.mark(view, c1, r1)
                    self.mark(view, c2, r2)
                    joined = self.__dict__.setdefault("joined", set())
                    pair = (view.Name, round(c1.x, 6), round(c1.y, 6), round(c2.x, 6), round(c2.y, 6))
                    if pair not in joined:              # For all slots ticked again: not a second line
                        joined.add(pair)
                        connection_line(view, c1, c2)    # a slot's center marks joined, as SolidWorks
                else:
                    self.mark(view, item[1], item[2])
        self.doc.recompute()


# --------------------------------------------------------------------------- Centerline
CENTERLINE_OVER = [2.0]      # Document Properties > Centerlines/Center Marks > Centerlines extension


def centerline(view, a1, b1, a2, b2, over=None):
    """The centerline half-way between segments a1-b1 and a2-b2 (view geometry), over sheet mm past their ends."""
    over = CENTERLINE_OVER[0] if over is None else over
    k = DV.view_scale(view)
    d = V(b1.x - a1.x, b1.y - a1.y, 0)
    if d.Length < 1e-9:
        raise ValueError("the first edge has no length")
    d = d * (1.0 / d.Length)
    e2 = V(b2.x - a2.x, b2.y - a2.y, 0)
    if e2.Length < 1e-9 or abs(abs(d.dot(e2 * (1.0 / e2.Length))) - 1) > 1e-3:
        raise ValueError("the edges are not parallel")
    mid = (a1 + b1 + a2 + b2) * 0.25
    ts = [d.dot(p - mid) for p in (a1, b1, a2, b2)]
    t0, t1 = min(ts) - over / k, max(ts) + over / k
    tag = _styled(view, cosmeticsafe.line(view, mid + d * t0, mid + d * t1))
    drawlinefollow.picked(tag)
    _keep(view, "SWCenterlines", [tag])
    return tag


def auto_centerlines(view, over=None):
    with quiet_view(view):
        return _auto_centerlines(view, over)


def _auto_centerlines(view, over=None):
    """SolidWorks' Centerline Auto Insert (Select View): a centerline along the axis of every cylindrical or conical
    face that the view sees from the side (end-on ones get center marks instead), over sheet mm past the ends.
    Faces on one axis (a counterbore and its hole, a stepped shaft) share one centerline over all of them."""
    over = CENTERLINE_OVER[0] if over is None else over
    k = DV.view_scale(view)
    tags = []
    have = {(round(a.x, 3), round(a.y, 3), round(b.x, 3), round(b.y, 3)) for a, b in _centerline_ends(view)}
    axes = []          # [direction, point on it, lo, hi] of each axis line in the view
    for o in DV.source_shapes(view):
        try:
            faces = shown_shape(o).Faces
        except Exception:
            continue
        for f in faces:
            srf = f.Surface
            if type(srf).__name__ not in ("Cylinder", "Cone"):
                continue
            try:
                u0, u1, v0, v1 = f.ParameterRange
                a3 = f.valueAt((u0 + u1) / 2, v0)
                b3 = f.valueAt((u0 + u1) / 2, v1)
                ax = srf.Axis
                c = srf.Center if hasattr(srf, "Center") else srf.Apex
                a3 = c + ax * ax.dot(a3 - c)
                b3 = c + ax * ax.dot(b3 - c)
            except Exception:
                continue
            pa, pb = _project(view, a3), _project(view, b3)
            d = pb - pa
            if d.Length < 1e-6:
                continue
            d = d * (1.0 / d.Length)
            if d.x < -1e-9 or (abs(d.x) < 1e-9 and d.y < 0):
                d = d * -1.0
            for line in axes:
                n = V(-line[0].y, line[0].x, 0)
                if abs(abs(line[0].dot(d)) - 1) < 1e-6 and abs((pa - line[1]).dot(n)) < 1e-4:
                    ts = [(p - line[1]).dot(line[0]) for p in (pa, pb)]
                    line[4].append((min(ts), max(ts)))
                    break
            else:
                axes.append([d, pa, 0, 0, [tuple(sorted(((pa - pa).dot(d), (pb - pa).dot(d))))]])
    for d, p0, _lo, _hi, spans in axes:
        spans.sort()
        merged = []
        for lo, hi in spans:          # overlapping or touching spans on one axis make one centerline
            if merged and lo <= merged[-1][1] + 1e-6:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        for lo, hi in merged:
            within = _to_its_circle(view, p0, d, lo - over / k, hi + over / k)
            if within is None:
                continue
            a, b = (p0 + d * t for t in within)
            if (round(a.x, 3), round(a.y, 3), round(b.x, 3), round(b.y, 3)) in have or \
                    (round(b.x, 3), round(b.y, 3), round(a.x, 3), round(a.y, 3)) in have:
                continue
            tag = _styled(view, cosmeticsafe.line(view, a, b))
            _keep(view, "SWCenterlines", [tag])
            tags.append(tag)
    return tags


def _to_its_circle(view, p, d, lo, hi):
    """(from, to) of the line p + d * t that a detail view shows: up to its circle. None when it runs beside the circle. As it is
    in any other view."""
    if view.TypeId != "TechDraw::DrawViewDetail":
        return lo, hi
    middle = -(p.x * d.x + p.y * d.y)                   # (the view's zero is the middle of the circle)
    half = float(view.Radius) ** 2 - (p.x * d.y - p.y * d.x) ** 2
    if half <= 0:
        return None
    lo, hi = max(lo, middle - half ** 0.5), min(hi, middle + half ** 0.5)
    return (lo, hi) if hi - lo > 1e-3 else None


def _centerline_ends(view):
    out = []
    for t in list(getattr(view, "SWCenterlines", []) or []):
        try:
            ce = view.getCosmeticEdge(t)
            out.append((cosmeticsafe.shown(view, ce.Start), cosmeticsafe.shown(view, ce.End)))
        except Exception as _fw_err:
            _fw_log("drawannot.py:600", _fw_err)
    return out


class CenterlinePanel(D._Panel):
    TITLE = "Centerline"
    LAYER = True
    PIXMAP = "TechDraw_2LineCenterLine"

    def build(self):
        self.say("Click two edges of a view (the sides of a cylinder or a slot) to put a centerline between them.")
        box, lay = D._group("Auto Insert", self.form)
        self.auto = QtWidgets.QCheckBox("Select View", box)
        self.auto.setObjectName("SWCenterlineSelectView")
        self.auto.setToolTip("Click a view: centerlines on all its cylinders, cones and slots seen from the side.")
        self.auto.toggled.connect(lambda on: self.say("Click a view to put centerlines on all its cylindrical "
                                                      "faces." if on else "Click two edges of a view (the sides "
                                                      "of a cylinder or a slot) to put a centerline between them."))
        lay.addWidget(self.auto)
        self.lay.addWidget(box)
        self.first = None

    def sheet_click(self, p):
        view = DV.any_view_at(self.page, p)
        if view is not None and self.auto.isChecked():
            tags = auto_centerlines(view)
            self.doc.recompute()
            self.say("%d centerline%s added. Click another view, or OK." % (len(tags), "" if len(tags) == 1 else "s"))
            return True
        if view is None:
            self.say("Click an edge inside a drawing view.")
            return True
        k = DV.view_scale(view)
        hit = line_at(view, DV.to_geometry(view, p), 2.0 / k)
        if hit is None:
            self.say("Click on a straight edge.")
            return True
        if self.first is None or self.first[0] is not view:
            self.first = (view, hit)
            self.say("Click the second edge.")
            return True
        (_, (i1, a1, b1)), (i2, a2, b2) = self.first, hit
        self.first = None
        if i1 == i2:
            self.say("Click a second, different edge.")
            return True
        try:
            centerline(view, a1, b1, a2, b2)
        except ValueError as error:
            self.say("%s. Click two parallel edges." % str(error).capitalize())
            return True
        self.doc.recompute()
        self.say("Centerline added. Click two more edges, or OK.")
        return True


# --------------------------------------------------------------------------- dimensions
_SPEC = re.compile(r"%[-+ #0]*\d*(?:\.\d+)?[wWfeEgG]")


def set_text(dim, text):
    """dim's text. TechDraw draws an empty label for a text with no number format in it (FreeCAD 1.1): such a
    text (the Hole Wizard's callout, its values written out) is shown as it is (Arbitrary)."""
    plain = not _SPEC.search(text.replace("%%", ""))
    if plain:
        dim.Arbitrary = True        # first, then the text (TechDraw warns on a text without a format)
    dim.FormatSpec = text
    if not plain and dim.Arbitrary:
        dim.Arbitrary = False


def dimension(page, view, kind, refs, at=None, fmt=None, *, refs3d=()):
    """A TechDraw dimension of kind (Distance, DistanceX, DistanceY, Radius, Diameter) on view's refs."""
    doc = page.Document
    dim = doc.addObject("TechDraw::DrawViewDimension", "Dimension")
    dim.Type = kind
    dim.MeasureType = "Projected"
    if refs3d:
        dim.References3D = refs3d
    dim.References2D = [(view, r) for r in refs]
    if fmt:
        set_text(dim, fmt)
    page.addView(dim)
    if at is not None:
        dim.X, dim.Y = at
    return dim


def _project_own(view, p):
    """_project for a point as a source's own Shape has it, without the place of the group that stands in."""
    return cosmeticsafe.shown(view, _as_parent(view, view.projectPoint(p) - view.projectPoint(_model_centre(view))))


def _project0(view, p):
    return _project(view, p)


def _project(view, p):
    """A 3D point of the document -> view geometry (unscaled, centred, turned with the view as its edges are)."""
    from . import breakkeep
    q = view.projectPoint(p) - view.projectPoint(_shown_middle(view))
    return breakkeep.broken(view, cosmeticsafe.shown(view, _as_parent(view, q)))


def _vertex_near(view, q, verts, tol=1e-3):
    for i, p in verts:
        if abs(p.x - q.x) < tol and abs(p.y - q.y) < tol:
            return "Vertex%d" % i
    return None


def _vertex_in_line(q, verts, kind, tol=1e-3):
    """The view vertex nearest q with q's x (DistanceX) or y (DistanceY), else None."""
    best = None
    for i, p in verts:
        same = abs(p.x - q.x) < tol if kind == "DistanceX" else abs(p.y - q.y) < tol
        if same:
            dd = (p - q).Length
            if best is None or dd < best[0]:
                best = (dd, i)
    return "Vertex%d" % best[1] if best else None


def _circle_near(view, c, r, tol=1e-3):
    for i, cc, rr in circles(view):
        if abs(rr - r) < tol and (cc - c).Length < tol:
            return "Edge%d" % i
    return None


def _geo_point(sk, gi, pos):
    """Global point of sketch geometry gi at pos (1 start, 2 end, 3 centre)."""
    g = sk.Geometry[gi]
    if pos == 1:
        p = g.StartPoint
    elif pos == 2:
        p = g.EndPoint
    elif pos == 3:
        p = g.Center
    else:
        return None
    return sk.getGlobalPlacement().multVec(p)


def model_sketches(view, hidden=True):
    """The model's sketches; hidden=False leaves out the sketches of hidden features (SolidWorks' Include
    items from hidden features off)."""
    out = []
    for o in DV.source_shapes(view):
        doc = o.Document
        for s in doc.Objects:
            if s.TypeId != "Sketcher::SketchObject":
                continue
            if not hidden:
                users = [u for u in s.InList if u.TypeId.startswith("PartDesign::") and u.TypeId != "PartDesign::Body"]
                if users and all(not getattr(u, "Visibility", True) and getattr(u, "Suppressed", False) for u in users):
                    continue
                if any(getattr(u, "Suppressed", False) for u in users):
                    continue
            out.append(s)
        break
    return out


HOLE_OWNERS = []        # f(view, centre, radius) -> what another hole feature calls the hole behind that circle


def part_of_hole(view, c, r, others, *, measurements=None):
    """True for a circle that is the counterbore / countersink rim of a hole whose drill circle (a smaller
    circle on its centre, of the same hole feature) is among others: SolidWorks calls such a hole out once."""
    smaller = [rr for q, rr in others if abs(q.x - c.x) < 1e-6 and abs(q.y - c.y) < 1e-6 and rr < r - 1e-6]
    if not smaller:
        return False
    try:
        lookup = measurements.owner if measurements is not None else lambda c, r: wizard_hole(view, c, r)
        h = lookup(c, r)
        if h is None:
            for owner in HOLE_OWNERS:
                a = owner(view, c, r)
                if a is not None:
                    return any(owner(view, c, rr) == a for rr in smaller)
        if h is None:       # extapps109: the rim of a hole an assembly feature made
            from . import asmholecallout as AH
            line = measurements.line(c) if measurements is not None else _hole_axis(view, c)
            made = measurements.made() if measurements is not None else AH.Holes(view)
            a = AH.owner(view, *line, r, made)
            return a is not None and any(AH.owner(view, *line, rr, made) is a for rr in smaller)
        return h is not None and any(lookup(c, rr) is h for rr in smaller)
    except Exception as _fw_err:
        _fw_log("drawannot.py:754", _fw_err)
        return False


def hole_callouts(page, views, eliminate_duplicates=True):
    """Model Items' Hole callouts: a callout on each hole seen end on in a view (SolidWorks: once per kind of
    hole with Eliminate duplicates on; two holes of one drill with another head or depth are two kinds)."""
    made, seen = [], set()
    for view in views:
        k = DV.view_scale(view)
        done, found = [], HoleMeasurements(view)
        rims = hole_rims(view)
        every = [(c, r) for _i, c, r in rims]
        for i, c, r in rims:
            if part_of_hole(view, c, r, every, measurements=found):
                continue
            if any(abs(c.x - q.x) < 1e-6 and abs(c.y - q.y) < 1e-6 and abs(rr - r) < 1e-6 for q, rr in done):
                continue
            done.append((c, r))
            text = hole_text(view, c, r, measurements=found)
            key = (round(r, 4), re.sub(r"^\d+X ", "", text))
            if eliminate_duplicates and key in seen:
                continue
            if text == "\u2300%.2w" and not _is_hole_circle(view, c, r):
                continue
            if text == "\u2300%.2w" and _not_hole(view, c, r):
                continue                                # a boss or shaft seen end on: SolidWorks gives it no callout
            seen.add(key)
            same = sum(1 for q, rr in done if abs(rr - r) < 1e-6)
            text = callout_text(view, c, r, 2, True)    # "4X" in front, as the Hole Callout tool
            dim = dimension(page, view, "Diameter", ["Edge%d" % i],
                            (c.x * k + r * k + 8, c.y * k + r * k + 8), text)
            dim.addProperty("App::PropertyBool", "SWHoleCallout", "FreeCAD", "Hole callout")
            dim.SWHoleCallout = True
            mark_callout(dim, count=True)
            made.append(dim)
    return made


def _is_hole_circle(view, c, r):
    """A circle of the view that is the rim of a hole (an inner cylinder) rather than an outer round."""
    return hole_text(view, c, r) != "\u2300%.2w"


def _not_hole(view, c, r):
    """The circle is the rim of an outer cylinder (a boss or a shaft), not of a hole."""
    c3, d = _hole_axis(view, c)
    for o in DV.source_shapes(view):
        try:
            faces = shown_shape(o).Faces
        except Exception:
            continue
        for f in faces:
            s = f.Surface
            if type(s).__name__ != "Cylinder" or abs(s.Radius - r) > 1e-4:
                continue
            ax = D._unit(s.Axis)
            off = (s.Center - c3) - ax * (s.Center - c3).dot(ax)
            if abs(abs(ax.dot(d)) - 1) < 1e-4 and off.Length < 1e-3 and not _is_hole(f):
                return True
    return False


def origin_marks(page, views):
    """Model Items' Origins: the model's origin as a point in each view."""
    made = []
    for view in views:
        try:
            g = _project(view, V(0, 0, 0))
            tag = cosmeticsafe.point(view, V(g.x, g.y, 0))
            made.append((view, tag))
        except Exception:
            continue
    return made


def _model_objects(view):
    """Every object of the documents the view shows."""
    docs = []
    for o in DV.source_shapes(view):
        if o.Document not in docs:
            docs.append(o.Document)
    return [o for d in docs for o in d.Objects]


def _standard(page):
    """The drawing's drafting standard (Document Properties > Drafting Standard), ANSI until it is set."""
    std = getattr(page, "SWDraftStandard", "") or ""
    if not std:
        try:
            from . import drawdocprops as DDP
            std = DDP.stored(page.Document).get("standard", "") or ""
        except Exception as _fw_err:
            _fw_log("drawannot.py:_standard", _fw_err)
    return std or "ANSI"


# SolidWorks section views show a cosmetic thread as the cut leaves it: a thread the cut opens is drawn with solid
# thin lines (the hatch already stops at the modelled minor diameter), a thread wholly in the removed part is gone,
# and a hole thread wholly behind the cut, which is hidden, is not shown (section views show no hidden lines).
# Off: a section view draws its threads as any other view does.
SECTION_THREADS = True


def section_plane(view):
    """(origin, normal) of a plain section view's cutting plane (the kept material lies opposite the normal), or
    None for any other view (aligned and offset sections included). A detail view shows its parent's cut."""
    if getattr(view, "TypeId", "") == "TechDraw::DrawViewDetail":
        view = view.BaseView
    if getattr(view, "TypeId", "") != "TechDraw::DrawViewSection":
        return None
    try:
        n = D._unit(V(view.SectionNormal))
        o = V(view.SectionOrigin)
    except Exception:
        return None
    if n.Length < 1e-9:
        return None
    return o, n


def section_thread(view, c, ax, R, L, inside):
    """How the section view shows a cosmetic thread (start c, unit-free axis ax, outer radius R, length L):
    None when the view is no plain section (draw it as before), False when the section does not show it, or the
    line style to draw it with (1, solid)."""
    plane = section_plane(view)
    if plane is None:
        return None
    o, n = plane
    a = D._unit(V(ax))
    s0, s1 = (V(c) - o).dot(n), (V(c) + a * L - o).dot(n)
    rim = abs(R) * math.sqrt(max(0.0, 1.0 - a.dot(n) ** 2))
    lo, hi = min(s0, s1) - rim, max(s0, s1) + rim
    if lo > -1e-9:
        return False                            # all of it in the part the cut takes away
    if hi < 1e-9:
        return False if inside else 1           # behind the cut: a hole's thread is hidden, a shaft's is seen
    return 1                                    # the cut opens it


def thread_places(view):
    """{thread: the placements the view shows its body at} of the cosmetic threads of the view's model."""
    from . import asmthreads, drawviewbodies, holespec, holethreads
    bodies, cut, places, looked = {}, {}, {}, {}
    for source in DV.whole_shapes(view):
        if source.TypeId.startswith("PartDesign::"):
            body = source if source.TypeId == "PartDesign::Body" else source.getParentGeoFeatureGroup()
            if body is not None:
                bodies.setdefault(body, []).append(holespec._plane(drawviewbodies.whole(body)))
        else:
            whole, some, _assemblies = _shown_parts(source, view)
            for part, at in whole.items():
                bodies.setdefault(part, []).extend(at)
            for comp, at in some.items():
                cut.setdefault(comp, []).extend(at)
    for body, at in bodies.items():
        for o in holethreads.every(body.Group):
            places[o] = at if drawviewbodies.shows_thread(body, o, at) else []
    for comp, at in cut.items():        # a part that a hole of its assembly cuts: its own threads and those of that hole
        for _name, _line, o in asmthreads.in_component(comp, looked=looked):
            places[o] = places.get(o, []) + at
    if not bodies and not cut:
        # A shape made for the view (a cut, a slice): its model is the document it comes from.
        for o in holethreads.every(_model_objects(view)):
            body = o.getParentGeoFeatureGroup()
            places[o] = [holespec._plane(body) if body is not None else App.Placement()]
    return places


def shown_threads(view, only=None):
    """(cosmetic thread, its ThreadInfo) for each place the view shows it at, in the document's coordinates.
    (ThreadInfo itself is in its body's.)"""
    import json
    mirrors = DV.mirrors_of(view)
    for o, places in thread_places(view).items():
        if only is not None and o not in only:
            continue
        for at in places:
            try:
                t = json.loads(o.ThreadInfo)
                centre = at.multVec(V(*t["centre"]))
                end = DV.across(mirrors, centre + at.Rotation.multVec(V(*t["direction"])))
                centre = DV.across(mirrors, centre)
                t["centre"], t["direction"] = list(centre), list(end - centre)
            except Exception as _fw_err:
                _fw_log("drawannot.py:shown_threads", _fw_err)
                continue
            yield o, t


def _in_detail(view, a, b):
    """The part of the line from a to b (view geometry) that detail view view shows: inside its circle, None when nothing is."""
    r, way = float(view.Radius), b - a
    k, half = way.dot(way), way.dot(a)
    root = half * half - k * (a.dot(a) - r * r)
    if root <= 0 or k < 1e-12:
        return None
    t0, t1 = (max(0.0, min(1.0, (-half + s * math.sqrt(root)) / k)) for s in (-1, 1))
    return (a + way * t0, a + way * t1) if (t1 - t0) * math.sqrt(k) > 1e-6 else None


def cosmetic_threads(page, views, only=None):
    """Model Items' Cosmetic threads: each cosmetic thread of the model in the views. Seen end on, a thin circle
    at the thread's other diameter (minor on a shaft, major in a hole); seen from the side, the two thread lines
    along its length and the line where it ends (dashed for a hole, which is hidden)."""
    made = []
    for view in views:
        d, x, y = D.view_frame(view)
        middle = _shown_centre(view)
        sheet = lambda p: shown_point(view, p, middle)
        rings = set()              # taps from both sides of a hole are one circle end on
        detail = view.TypeId == "TechDraw::DrawViewDetail"
        for o, t in shown_threads(view, only):
            try:
                c = V(*t["centre"])
                ax = V(*t["direction"])
                ro, R, L = float(t["other"]), float(t["radius"]), float(t["length"])
                inside = bool(t.get("internal"))
            except Exception:
                continue
            tags = []
            style = 2 if inside else 1                   # TechDraw: 1 continuous, 2 dashed (hidden)
            if SECTION_THREADS:
                seen = section_thread(view, c, ax, R, L, inside)
                if seen is False:
                    continue
                if seen:
                    style = seen
            try:
                if abs(abs(ax.dot(d)) - 1) < 1e-6:
                    g = sheet(c)
                    ring = (round(g.x, 3), round(g.y, 3), round(ro, 3))
                    if ring in rings or detail and g.Length > float(view.Radius):
                        continue
                    rings.add(ring)
                    tag = None
                    if _standard(page) != "ANSI":
                        # ISO 6410, as SolidWorks draws it for ISO, DIN, JIS, BSI, GOST and GB: a thin 3/4 circle,
                        # its open quarter at the upper right (drawings-land275)
                        tag = cosmeticsafe.arc(view, g, ro, 90.0, 360.0)
                    if not tag:
                        tag = cosmeticsafe.circle(view, g, ro)
                    tags.append(_styled(view, tag, 1))
                elif abs(ax.dot(d)) < 1e-6:
                    side = d.cross(ax)
                    side.normalize()
                    far = c + ax * L
                    for a, b in ((c + side * ro, far + side * ro), (c - side * ro, far - side * ro),
                                 (far + side * R, far - side * R)):
                        ends = (sheet(a), sheet(b))
                        if detail:
                            ends = _in_detail(view, *ends)
                        if ends:
                            tags.append(_styled(view, cosmeticsafe.line(view, *ends), style))
            except Exception:
                continue
            if tags:
                _keep(view, "SWThreadLines", tags)
                made.append((view, tags))
    return made


def plane_traces(page, views):
    """Model Items' Planes: each datum plane of the model that a view sees edge-on, as a phantom line across the
    view (SolidWorks shows the plane as a line with its name)."""
    made = []
    for view in views:
        d, x, y = D.view_frame(view)
        a, b, c, e = DV.view_box(view)
        k = DV.view_scale(view)
        half = max(c - a, e - b) / k * 0.6 + 2.0
        for o in _model_objects(view):
            if o.TypeId not in ("PartDesign::Plane", "Part::DatumPlane"):
                continue
            pl = o.getGlobalPlacement() if hasattr(o, "getGlobalPlacement") else o.Placement
            n = pl.Rotation.multVec(V(0, 0, 1))
            if abs(n.dot(d)) > 1e-6:
                continue
            t = d.cross(n)
            g0, g1 = _project(view, pl.Base), _project(view, pl.Base + t)
            u = g1 - g0
            if u.Length < 1e-9:
                continue
            u = u * (1.0 / u.Length)
            try:
                tag = _styled(view, cosmeticsafe.line(view, g0 - u * half, g0 + u * half), PHANTOM_STYLE)
            except Exception:
                continue
            _keep(view, "SWPlaneTraces", [tag])
            made.append((view, tag))
    return made


def datum_points(page, views):
    """Model Items' Points: each datum point of the model as a small cross in the views."""
    made = []
    for view in views:
        for o in _model_objects(view):
            if o.TypeId not in ("PartDesign::Point", "Part::DatumPoint") or o.Name.startswith("HoleAnchor"):
                continue
            pl = o.getGlobalPlacement() if hasattr(o, "getGlobalPlacement") else o.Placement
            g = _project(view, pl.Base)
            made += [(view, t) for t in center_mark(view, g, 0.0, 1.5)]
    return made


def instance_counts(page, views):
    """Model Items' Instance/revolution counts: "nX" beside each pattern of the model, in the views."""
    made = []
    for view in views:
        x0, y0 = D.view_position(view)
        k = DV.view_scale(view)
        for o in _model_objects(view):
            own = getattr(o, "SWStyleKind", "") in ("LinearPattern", "CircularPattern", "CurveDrivenPattern")
            if not own and o.TypeId not in ("PartDesign::LinearPattern", "PartDesign::PolarPattern", "PartDesign::MultiTransform"):
                continue
            n = int(getattr(o, ("Count1" if hasattr(o, "Count1") else "Count") if own else "Occurrences", 0) or 0)
            if o.TypeId == "PartDesign::MultiTransform":
                n = 1
                for t in getattr(o, "Transformations", []) or []:
                    n *= max(1, int(getattr(t, "Occurrences", 1) or 1))
            if n < 2:
                continue
            src = (getattr(o, "Features" if own else "Originals", None) or [None])[0]
            try:
                bb = (src.AddSubShape if src is not None else o.Shape).BoundBox
                g = _project(view, _above(o).multVec(bb.Center))
            except Exception:
                g = V(0, 0, 0)
            at = (x0 + g.x * k + 6.0, y0 + g.y * k + 6.0)
            text = "%dX" % n
            body, reach = note_svg(text, at, doc=page.Document)
            s = svg_symbol(page, "Note", body, reach, at, "Note%d" % _count(page.Document, "Note"), "Note")
            s.addProperty("App::PropertyString", "SWText", "FreeCAD", "note text")
            s.SWText = text
            s.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
            s.SWModelItemKey = "count:%s:%s" % (o.Name, view.Name)
            made.append(s)
    return made


# --------------------------------------------------------------------------- Model Items from the part's own annotations
def _sheet(view, p3):
    """3D model point -> sheet point."""
    x0, y0 = D.view_position(view)
    k = DV.view_scale(view)
    g = _project(view, p3)
    return (x0 + g.x * k, y0 + g.y * k)


def _unique_objects(views):
    out = []
    for v in views:
        for o in _model_objects(v):
            if o not in out:
                out.append(o)
    return out


def _pmi_elements(o):
    out = []
    for obj, subs in getattr(o, "References", None) or []:
        for s in (subs if isinstance(subs, (list, tuple)) else [subs]):
            try:
                shape = shown_shape(obj)
                out.append(shape.getElement(s.split(".")[-1]) if s else shape)
            except Exception as _fw_err:
                _fw_log("drawannot.py:960", _fw_err)
    return out


def _pmi_anchor(o):
    pts = [e.CenterOfMass if hasattr(e, "CenterOfMass") else e.Point for e in _pmi_elements(o)]
    return sum(pts, V()) * (1.0 / len(pts)) if pts else V(o.TextPosition)


def _sees(view, o):
    """True when view shows o's face the way a drawing annotates it: a flat face edge-on, a round face end-on."""
    d, x, y = D.view_frame(view)
    for e in _pmi_elements(o):
        s = getattr(e, "Surface", None)
        if s is None:
            continue
        name = type(s).__name__
        if name == "Plane":
            return abs(s.Axis.dot(d)) < 1e-6
        if name == "Cylinder":
            return abs(abs(s.Axis.dot(d)) - 1) < 1e-6
    return False


PMI_DIMENSIONS = ("Size", "Location", "Angle", "BasicLocation", "BasicSize", "Pattern")


def _target_body(text, at, tip):
    r = 4.0
    body = ['<circle cx="0" cy="0" r="%g" fill="none" stroke="#000" stroke-width="%g"/>' % (r, STROKE),
            '<line x1="%g" y1="0" x2="%g" y2="0" stroke="#000" stroke-width="%g"/>' % (-r, r, STROKE),
            '<text x="0" y="%g" font-family="osifont, Arial" font-size="2.5" text-anchor="middle">%s</text>'
            % (r * 0.75, _esc(text))]
    if tip is not None:
        tx, ty = _rel(at, tip)
        L = math.hypot(tx, ty)
        if L > r:
            body.append(_arrow(tx, ty, tx * r / L, ty * r / L, "Dot"))
    return "".join(body), r + _reach(at, tip)


def _pmi_tolerance(dim, o, prefix=""):
    """The 3D dimension's tolerance and precision on the drawing dimension, as the Dimension PM writes them (kept
    on the dimension, so the drawing's Document Properties defaults leave them alone): Basic in its box, else
    symmetric or plus/minus."""
    from . import drawdimpm as DP
    plus, minus = float(getattr(o, "Plus", 0.0) or 0.0), float(getattr(o, "Minus", 0.0) or 0.0)
    if o.Kind.startswith("Basic"):
        tol = "Basic"
    elif abs(plus) < 1e-12 and abs(minus) < 1e-12:
        tol = "None"
    elif abs(plus + minus) < 1e-12:
        tol = "Symmetric"
    else:
        tol = "Bilateral"
    m = re.search(r"\d+\.(\d+)", o.Text or "")
    places = ".123456"[:len(m.group(1)) + 1] if m else ".12"
    DP.apply(dim, tol=tol, plus=plus, minus=minus, precision=places, tol_precision=places, text=prefix + DP.DIM)


def _round_on(view, face):
    """(edge index, centre in view geometry) of a hole or boss face seen end on in view, else None."""
    s = getattr(face, "Surface", None)
    if type(s).__name__ != "Cylinder":
        return None
    d = D.view_frame(view)[0]
    if abs(abs(s.Axis.dot(d)) - 1) > 1e-6:
        return None
    c = _project(view, s.Center)
    for i, cc, r in circles(view):
        if abs(cc.x - c.x) < 1e-3 and abs(cc.y - c.y) < 1e-3 and abs(r - s.Radius) < 1e-4:
            return i, cc
    return None


def _plane_on(view, face):
    """(view vertices on a flat face seen edge on, its normal in view geometry) or None."""
    s = getattr(face, "Surface", None)
    if type(s).__name__ != "Plane":
        return None
    d = D.view_frame(view)[0]
    if abs(s.Axis.dot(d)) > 1e-6:
        return None
    n = _project(view, face.CenterOfMass + s.Axis) - _project(view, face.CenterOfMass)
    verts = vertices(view)
    on = []
    for x in face.Vertexes:
        name = _vertex_near(view, _project(view, x.Point), verts)
        if name is not None and name not in on:
            on.append(name)
    return (on, n) if on else None


def pmi_dimension(page, view, o):
    """SolidWorks' Model Items > Tolerance dimensions: a part's own 3D size or location dimension as a drawing
    dimension with its tolerance (a Diameter on a hole seen end on, a horizontal or vertical distance from a face
    seen edge on to a hole centre or another face). None: this view cannot show it that way (it stays a note)."""
    els = _pmi_elements(o)
    k = DV.view_scale(view)
    if o.Kind in ("Size", "BasicSize", "Pattern"):
        hits = [h for h in (_round_on(view, e) for e in els) if h is not None]
        if not hits:
            return None
        i, c = min(hits, key=lambda h: (h[1].x, h[1].y))
        r = next(e.Surface.Radius for e in els if type(getattr(e, "Surface", None)).__name__ == "Cylinder")
        dim = dimension(page, view, "Diameter", ["Edge%d" % i], (c.x * k + r * k + 8, c.y * k + r * k + 8))
        m = re.match(r"\s*(\d+)X", o.Text or "")
        _pmi_tolerance(dim, o, ("%sX " % m.group(1) if o.Kind == "Pattern" and m else "") + "\u2300")
        return dim
    if o.Kind not in ("Location", "BasicLocation") or len(els) < 2:
        return None
    verts = dict(vertices(view))
    first = _plane_on(view, els[0])
    if first is None:
        return None
    names, n = first
    across = abs(n.x) >= abs(n.y)                 # the face's normal runs across the sheet: a horizontal distance
    kind = "DistanceX" if across else "DistanceY"
    targets = []
    for e in els[1:]:
        hole = _round_on(view, e)
        if hole is not None:
            v = _vertex_near(view, hole[1], list(verts.items()))
            if v is not None:
                targets.append(v)
            continue
        other = _plane_on(view, e)
        if other is not None:
            targets += other[0][:1]
    for t in targets:
        p = verts[int(t[6:])]
        for a in names:
            q = verts[int(a[6:])]
            run = abs((p.x - q.x) if across else (p.y - q.y))
            if abs(run - float(o.Value)) > 1e-3:
                continue
            mid = ((p.x + q.x) / 2 * k, (p.y + q.y) / 2 * k)
            lo = min(v.y for v in verts.values()) * k if across else min(v.x for v in verts.values()) * k
            at = (mid[0], lo - 10.0) if across else (lo - 10.0, mid[1])
            dim = dimension(page, view, kind, [a, t], at)
            _pmi_tolerance(dim, o)
            return dim
    return None


def pmi_items(page, views, kinds, eliminate_duplicates=True):
    """Model Items' Datums, Datum targets, Geometric tolerances and Tolerance dimensions: the part's own 3D
    annotations (its MBD ones), each brought into the view that best shows its face, once per drawing."""
    made, placed = [], []
    seen = {getattr(o, "SWModelItemKey", "") for o in page.Document.Objects if hasattr(o, "SWModelItemKey")} \
        if eliminate_duplicates else set()
    for o in _unique_objects(views):
        if getattr(o, "SWStyleKind", "") != "PMI" or o.Kind not in kinds:
            continue
        if o.Kind == "Note" and getattr(o, "SWAnnotation3D", "Note") not in ("", "Note"):
            continue                             # a 3D balloon, table or label is not a model note
        key = "pmi:%s" % o.Name
        if key in seen:
            continue
        shows = [v for v in views if o in _model_objects(v)]
        best = next((v for v in shows if _sees(v, o)), shows[0] if shows else None)
        if best is None:
            continue
        if o.Kind in PMI_DIMENSIONS:              # a drawing dimension with its tolerance, as SolidWorks inserts it
            dim = None
            for v in [best] + [v for v in shows if v is not best]:
                try:
                    dim = pmi_dimension(page, v, o)
                except Exception as _fw_err:
                    _fw_log("drawannot.py:pmi_dimension", _fw_err)
                    dim = None
                if dim is not None:
                    break
            if dim is not None:
                dim.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
                dim.SWModelItemKey = key
                seen.add(key)
                made.append(dim)
                continue
        tip = _sheet(best, _pmi_anchor(o))
        at = _sheet(best, V(o.TextPosition))
        if math.hypot(at[0] - tip[0], at[1] - tip[1]) < 6.0:
            at = (tip[0] + 10.0, tip[1] + 10.0)
        at = _clear_of(_off_view(best, at), [p for p in placed if p[0] is best])
        placed.append((best, at))
        kind, text = o.Kind, o.Text or ""
        if kind == "SurfaceFinish":
            # SolidWorks brings a model's surface finish in as the drawing's own symbol (editable in its PM)
            sym, value, f = _finish_of(o)
            body, reach = finish_svg(sym, value, at, tip, minimum=f.get("min", ""), method=f.get("method", ""),
                                     allowance=f.get("allowance", ""), sampling=f.get("sampling", ""),
                                     other=f.get("other", ""), spacing=f.get("spacing", ""))
            s = svg_symbol(page, "SurfaceFinish", body, reach, at, "Surface Finish%d" % (1 + len(
                [x for x in page.Document.Objects if getattr(x, "SWAnnotation", "") == "SurfaceFinish"])),
                "SurfaceFinish")
            s.addProperty("App::PropertyString", "SWFinish", "FreeCAD", "symbol and roughness")
            s.SWFinish = "%s %s" % (sym, value)
        elif kind == "Datum":
            body, reach = datum_svg(text, at, tip)
            s = svg_symbol(page, "DatumFeature", body, reach, at, "Datum Feature%s" % text, "DatumFeature")
            s.addProperty("App::PropertyString", "SWDatum", "FreeCAD", "datum letter")
            s.SWDatum = text
        elif kind == "DatumTarget":
            body, reach = _target_body(text, at, tip)
            s = svg_symbol(page, "DatumTarget", body, reach, at, "Datum Target%d" % _count(page.Document,
                                                                                         "DatumTarget"), "DatumTarget")
        elif kind == "GTol":
            cells = [c for c in text.strip("|").split("|") if c]
            body, reach = gtol_svg(cells, at, tip)
            s = svg_symbol(page, "GeometricTolerance", body, reach, at, "Geometric Tolerance%d" % _count(
                page.Document, "GeometricTolerance"), "GeometricTolerance")
            s.addProperty("App::PropertyStringList", "SWCells", "FreeCAD", "feature control frame cells")
            s.SWCells = cells
        else:
            body, reach = note_svg(text, at, tip, border="Box" if kind.startswith("Basic") else "None", doc=page.Document)
            s = svg_symbol(page, "Note", body, reach, at, "Note%d" % _count(page.Document, "Note"), "Note")
            s.addProperty("App::PropertyString", "SWText", "FreeCAD", "note text")
            s.SWText = text
        s.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
        s.SWModelItemKey = key
        seen.add(key)
        made.append(s)
    return made


def _off_view(view, at, margin=10.0):
    """An inserted annotation that would sit on the view's lines goes just above the view, its leader still on the
    face (SolidWorks places model annotations off the view)."""
    try:
        from . import drawviews as DV
        x0, y0, x1, y1 = DV.view_box(view)          # on the sheet
        if x0 < at[0] < x1 and y0 < at[1] < y1:
            top = y1                                 # and above the dimensions over the view
            vx, vy = D.view_position(view)
            for o in view.Document.Objects:
                if o.TypeId == "TechDraw::DrawViewDimension" and (getattr(o, "References2D", None) or [[None]])[0][0] \
                        is view and vy + float(o.Y) > top:
                    top = vy + float(o.Y) + 4.0
            return at[0], top + margin
    except Exception as _fw_err:
        _fw_log("drawannot.py:off_view", _fw_err)
    return at


def _clear_of(at, placed, gap=12.0):
    """at moved up until it is clear of the annotations already placed on that view (SolidWorks never puts two
    inserted annotations on top of each other)."""
    x, y = at
    for _ in range(40):
        if all(math.hypot(x - p[1][0], y - p[1][1]) >= gap for p in placed):
            break
        y += gap
    return x, y


def _finish_of(o):
    """(SolidWorks symbol name, maximum roughness, other Symbol Layout fields) of a model's surface finish."""
    names = {"Basic": "Basic", "Machining required": "Machining Required",
             "Machining prohibited": "Machining Prohibited"}
    sym = names.get(str(getattr(o, "SurfaceSymbol", "") or ""), "")
    text = o.Text or ""
    if not sym:
        glyphs = {"\u221a": "Basic", "\u2200": "Machining Required", "\u237b": "Machining Prohibited"}
        sym = next((v for g, v in glyphs.items() if g in text), "Basic")
    fields = dict(getattr(o, "SurfaceLayout", {}) or {})
    value = fields.pop("max", "")
    if not value:
        import re
        m = re.search(r"Ra\s*([0-9.,]+)", text) or re.search(r"([0-9]+(?:[.,][0-9]+)?)", text)
        value = m.group(1) if m else ""
    return sym, value, fields


def _note_source(o):
    """(text, 3D position) of a note in the model: a FreeCAD annotation, a Draft text or label."""
    if o.TypeId == "App::Annotation":
        return "\n".join(o.LabelText or []), V(o.Position)
    t = getattr(getattr(o, "Proxy", None), "Type", "")
    if t in ("Text", "Label") and hasattr(o, "Placement"):
        lines = getattr(o, "Text", None) or getattr(o, "CustomText", None) or []
        if isinstance(lines, str):
            lines = [lines]
        return "\n".join(lines), o.Placement.Base
    return None


def _drawing_option(text, default):
    """extapps83: Tools > Options > System Options > Drawings: that row's kept value."""
    try:
        from . import optionspages
        return optionspages.stored("Drawings", text, default)
    except Exception:
        return default


def model_notes(page, views, eliminate_duplicates=True):
    """Model Items' Notes: the notes put on the model, at their place in the first view."""
    made = []
    seen = {getattr(o, "SWModelItemKey", "") for o in page.Document.Objects if hasattr(o, "SWModelItemKey")} \
        if eliminate_duplicates else set()
    for o in _unique_objects(views):
        src = _note_source(o)
        key = "note:%s" % o.Name
        if src is None or not src[0] or key in seen:
            continue
        view = next(v for v in views if o in _model_objects(v))
        at = _sheet(view, src[1])
        body, reach = note_svg(src[0], at, doc=page.Document)
        s = svg_symbol(page, "Note", body, reach, at, "Note%d" % _count(page.Document, "Note"), "Note")
        s.addProperty("App::PropertyString", "SWText", "FreeCAD", "note text")
        s.SWText = src[0]
        s.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
        s.SWModelItemKey = key
        seen.add(key)
        made.append(s)
    return made


def model_weld_svg(bead, at, tip):
    """A weld bead's own weld symbol as SolidWorks draws it from Model Items: a reference line with the weld glyph,
    its size on the left and length-pitch on the right, the arrow side below the line, the other side above, and
    the leader from the line's nearer end to the bead (sheet metal run 11-27: it read "3 FILLET" as a plain note).
    ("", 0) when the bead's symbol cannot be read."""
    try:
        import json
        from . import weweld
        paths = json.loads(bead.Paths or "[]")
        if not paths:
            return "", 0
        sym = weweld.symbol_of(paths[0])
    except Exception as _fw_err:
        _fw_log("drawannot.py:model weld", _fw_err)
        return "", 0
    L = 18.0
    tx, ty = _rel(at, tip)
    x0 = -L / 2 if tx < 0 else L / 2
    body = ['<line x1="%g" y1="0" x2="%g" y2="0" stroke="#000" stroke-width="%g"/>' % (-L / 2, L / 2, STROKE),
            _arrow(tx, ty, x0, 0)]

    def glyph(kind, below):
        kind = str(kind or "None")
        names = [kind]
        if kind.endswith(" Groove"):
            names += [kind[:-7], kind[:-7] + "-groove"]
        for n in names:
            g = _weld_glyph(n, below)
            if g:
                return g
        return ""
    for key, below in (("arrow", True), ("other", False)):
        side = sym.get(key) or {}
        if side.get("symbol", "None") == "None":
            continue
        body.append(glyph(side["symbol"], below))
        y = 4 if below else -1.5
        if side.get("size"):
            body.append('<text x="-1" y="%g" font-family="osifont, Arial" font-size="2.5" text-anchor="end">%s</text>'
                        % (y, _esc(side["size"])))
        if side.get("lp"):
            body.append('<text x="3.8" y="%g" font-family="osifont, Arial" font-size="2.5">%s</text>'
                        % (y, _esc(side["lp"])))
    if sym.get("around"):
        body.append('<circle cx="%g" cy="0" r="1.2" fill="none" stroke="#000" stroke-width="%g"/>' % (x0, STROKE))
    if sym.get("field"):
        body.append('<path d="M%g 0 L%g -5 L%g -4 L%g -3 Z" fill="#000" stroke="#000" stroke-width="%g"/>'
                    % (x0, x0, x0 + 2.5, x0, STROKE))
    if sym.get("process"):
        far = L / 2 if x0 < 0 else -L / 2
        sg = 1.0 if far > 0 else -1.0
        body.append('<polyline points="%g,%g %g,0 %g,%g" fill="none" stroke="#000" stroke-width="%g"/>'
                    % (far + sg * 2.5, -2.5, far, far + sg * 2.5, 2.5, STROKE))
        body.append('<text x="%g" y="0.9" font-family="osifont, Arial" font-size="2.5" text-anchor="%s">%s</text>'
                    % (far + sg * 3.2, "start" if sg > 0 else "end", _esc(sym["process"])))
    return "".join(body), L / 2 + _reach(at, tip)


def model_welds(page, views, eliminate_duplicates=True):
    """Model Items' Welds: each weld bead of the model, its weld symbol text on a leader to the bead."""
    made = []
    seen = {getattr(o, "SWModelItemKey", "") for o in page.Document.Objects if hasattr(o, "SWModelItemKey")} \
        if eliminate_duplicates else set()
    for o in _unique_objects(views):
        if not (hasattr(o, "SymbolText") and hasattr(o, "Paths")):
            continue
        key = "weld:%s" % o.Name
        if key in seen:
            continue
        try:
            centre = shown_shape(o).BoundBox.Center if not o.Shape.isNull() else None
        except Exception:
            centre = None
        if centre is None:
            continue
        view = next(v for v in views if o in _model_objects(v))
        tip = _sheet(view, centre)
        at = (tip[0] + 14.0, tip[1] + 10.0)
        text = o.SymbolText or "Weld"
        body, reach = model_weld_svg(o, at, tip)
        if not body:
            body, reach = note_svg(text, at, tip, doc=page.Document)
        s = svg_symbol(page, "WeldSymbol", body, reach, at, "Weld Symbol%d" % _count(page.Document, "WeldSymbol"),
                       "WeldSymbol")
        s.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
        s.SWModelItemKey = key
        seen.add(key)
        made.append(s)
        if _doc_row(page.Document, "Weld Symbols", "Weld bead display", "Simplified", "weld_bead") == "Full":
            for v in views:
                if o in _model_objects(v):
                    b = bead_outline(page, v, o)
                    if b is not None:
                        made.append(b)
    return made


def drop_lost_weld_symbols(doc):
    """SolidWorks: a weld symbol that came from the model (Model Items > Welds) goes when its weld bead is deleted.
    Only when the bead's part is open whole (a closed part says nothing). Returns the symbols taken away."""
    from . import drawmodeldocs
    gone = []
    syms = [o for o in doc.Objects if str(getattr(o, "SWModelItemKey", "")).startswith("weld:")]
    if not syms:
        return gone
    docs = []
    for page in [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"]:
        for v in page.Views:
            if not v.isDerivedFrom("TechDraw::DrawViewPart"):
                continue
            try:
                for o in DV.source_shapes(v):
                    if o.Document not in docs and o.Document is not doc:
                        docs.append(o.Document)
            except Exception as _fw_err:
                _fw_log("drawannot.py:1142", _fw_err)
    if not docs or any(drawmodeldocs.in_part(d) for d in docs):
        return gone
    for s in syms:
        name = s.SWModelItemKey[len("weld:"):]
        if any(d.getObject(name) is not None for d in docs):
            continue
        gone.append(s.Name)
    for n in gone:
        try:
            doc.removeObject(n)
        except Exception as _fw_err:
            _fw_log("drawannot.py:1154", _fw_err)
    return gone


def bead_outline(page, view, bead):
    """Weld bead display Full: the bead's own edges drawn in the view (Simplified shows only its symbol)."""
    try:
        sh = bead.Shape
    except Exception:
        return None
    if sh is None or sh.isNull():
        return None
    x0, y0 = D.view_position(view)
    k = DV.view_scale(view)
    paths = []
    pts_all = []
    for e in sh.Edges:
        try:
            pts = e.discretize(24)
        except Exception:
            continue
        q = [_project(view, p) for p in pts]
        pts_all += q
        paths.append(q)
    if not pts_all:
        return None
    cx = sum(p.x for p in pts_all) / len(pts_all)
    cy = sum(p.y for p in pts_all) / len(pts_all)
    d = "".join("M" + " L".join("%g %g" % ((p.x - cx) * k, -(p.y - cy) * k) for p in q) for q in paths if len(q) > 1)
    reach = max(math.hypot((p.x - cx) * k, (p.y - cy) * k) for p in pts_all) + 1.0
    body = '<path d="%s" fill="none" stroke="#000" stroke-width="%g"/>' % (d, STROKE)
    s = svg_symbol(page, "WeldBead", body, reach, (x0 + cx * k, y0 + cy * k), "Weld Bead%d" % _count(page.Document,
                   "WeldBead"), "WeldBead")
    s.addProperty("App::PropertyString", "SWWeldBeadOf", "FreeCAD", "the model weld bead it draws")
    s.SWWeldBeadOf = "%s#%s" % (bead.Document.Name, bead.Name)
    return s


def _wizard_radii(view):
    out = []
    for o in _model_objects(view):
        if o.TypeId == "PartDesign::Hole":
            try:
                out.append(float(o.Diameter.Value if hasattr(o.Diameter, "Value") else o.Diameter) / 2.0)
            except Exception as _fw_err:
                _fw_log("drawannot.py:1199", _fw_err)
    try:        # extapps109: the holes of assembly features too
        from . import asmholecallout
        out += asmholecallout.radii(view)
    except Exception as _fw_err:
        _fw_log("drawannot.py:asmholes", _fw_err)
    return out


def _wizard_holes(view):
    """(edge index, centre, radius) of the Hole Wizard holes a view sees end on, one per centre."""
    radii = _wizard_radii(view)
    out = []
    for i, c, r in circles(view):
        if not any(abs(r - R) < 1e-4 for R in radii):
            continue
        if any((c - q).Length < 1e-6 for _, q, _ in out):
            continue
        out.append((i, c, r))
    return out


def hole_profiles(page, views, eliminate_duplicates=True):
    """Model Items' Hole Wizard Profile: the diameter of each Hole Wizard hole (once per size with Eliminate
    duplicates)."""
    made, sizes = [], set()
    for view in views:
        k = DV.view_scale(view)
        for i, c, r in _wizard_holes(view):
            if eliminate_duplicates and round(r, 4) in sizes:
                continue
            sizes.add(round(r, 4))
            dim = dimension(page, view, "Diameter", ["Edge%d" % i], (c.x * k + r * k + 6, c.y * k - r * k - 6))
            dim.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
            dim.SWModelItemKey = "hwprofile:%s:%d" % (view.Name, i)
            made.append(dim)
    return made


def hole_locations(page, views, eliminate_duplicates=True):
    """Model Items' Hole Wizard Locations: each Hole Wizard hole's centre located across and up from the view's
    lower left corner."""
    made = []
    seen = {getattr(o, "SWModelItemKey", "") for o in page.Document.Objects if hasattr(o, "SWModelItemKey")} \
        if eliminate_duplicates else set()
    for view in views:
        holes = _wizard_holes(view)
        if not holes:
            continue
        verts = vertices(view)
        centres = [c for _, c, _ in holes]
        corners = [(i, p) for i, p in verts if not any(abs(p.x - c.x) < 1e-6 and abs(p.y - c.y) < 1e-6
                                                       for c in centres)]
        # the corner of the holed part itself (not of other bodies the view also shows)
        own = []
        for o in _model_objects(view):
            if o.TypeId == "PartDesign::Hole":
                try:
                    own += [_project(view, x.Point) for x in shown_shape(o).Vertexes]
                except Exception as _fw_err:
                    _fw_log("drawannot.py:1254", _fw_err)
        if own:
            corners = [(i, p) for i, p in corners if any(abs(p.x - q.x) < 1e-4 and abs(p.y - q.y) < 1e-4 for q in own)]
        if not corners:
            continue
        ci, cp = min(corners, key=lambda t: (round(t[1].x + t[1].y, 6), t[0]))
        corner = "Vertex%d" % ci
        k = DV.view_scale(view)
        lo_x = min(p.x for _, p in verts)
        lo_y = min(p.y for _, p in verts)
        for n, (i, c, r) in enumerate(sorted(holes, key=lambda t: (t[1].x, t[1].y))):
            cv = _vertex_near(view, c, verts)
            key = "hwloc:%s:%d" % (view.Name, i)
            if cv is None or cv == corner or key in seen:
                continue
            step = 7.0 * (n + 1)
            dx = dimension(page, view, "DistanceX", [corner, cv], ((cp.x + c.x) / 2 * k, lo_y * k - step))
            dy = dimension(page, view, "DistanceY", [corner, cv], (lo_x * k - step, (cp.y + c.y) / 2 * k))
            for dim in (dx, dy):
                dim.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
                dim.SWModelItemKey = key
                made.append(dim)
            seen.add(key)
    return made


SKIP_CURVE_TYPES = ("Sketcher::SketchObject", "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point",
                    "PartDesign::CoordinateSystem", "Part::DatumPlane", "Part::DatumLine", "Part::DatumPoint",
                    "App::Origin", "App::Line", "App::Plane", "App::Point", "PartDesign::Body", "App::Part")


def _trace(view, shape, style=1):
    """Cosmetic lines along shape's edges, as the view sees them."""
    tags = []
    for e in shape.Edges:
        try:
            pts = e.discretize(2) if type(e.Curve).__name__ == "Line" else e.discretize(32)
        except Exception:
            continue
        g = [_project(view, p) for p in pts]
        for a, b in zip(g, g[1:]):
            if (b - a).Length > 1e-6:
                tags.append(_styled(view, cosmeticsafe.line(view, V(a.x, a.y, 0), V(b.x, b.y, 0)), style))
    return tags


def model_curves(page, views, kind="Curves"):
    """Model Items' Curves (the model's wires: helices, 3D curves, composite curves) or Surfaces (its surface
    bodies, by their edges), drawn in each view."""
    made = []
    for view in views:
        tags = []
        for o in _model_objects(view):
            if o.TypeId in SKIP_CURVE_TYPES or not getattr(o, "Visibility", True):
                continue
            try:
                shape = shown_shape(o)
            except Exception:
                continue
            if shape is None or shape.isNull():
                continue
            if kind == "Curves" and not shape.Faces and shape.Edges:
                tags += _trace(view, shape)
            elif kind == "Surfaces" and shape.Faces and not shape.Solids:
                tags += _trace(view, shape)
        if tags:
            _keep(view, "SWCurveLines" if kind == "Curves" else "SWSurfaceLines", tags)
            made.append((view, tags))
    return made


class _PlacedSketch:
    """A component's sketch seen from the assembly: its global placement goes through the component's link."""

    def __init__(self, sk, comp, pl):
        self._sk, self._comp, self._pl = sk, comp, pl
        self.Name = "%s~%s" % (comp.Name, sk.Name)
        self.Label = "%s@%s" % (sk.Label, comp.Label)

    def getGlobalPlacement(self):
        return self._pl.multiply(self._sk.getGlobalPlacement())

    def __getattr__(self, name):
        return getattr(self._sk, name)


def view_components(view):
    """[(component, placement into the assembly, its document)] of an assembly view (empty for a part)."""
    out = []
    for o in DV.source_shapes(view):
        if o.TypeId != "Assembly::AssemblyObject":
            continue
        try:
            from . import asmcore
            comps = asmcore.components(o)
        except Exception:
            comps = [c for c in o.Group if c.TypeId == "App::Link"]
        for c in comps:
            linked = getattr(c, "LinkedObject", None)
            if linked is None or linked is c:
                continue
            base = o.getGlobalPlacement() if hasattr(o, "getGlobalPlacement") else o.Placement
            pl = base.multiply(c.Placement)        # an App::Link has no getGlobalPlacement
            if not bool(getattr(c, "LinkTransform", False)) and hasattr(linked, "Placement"):
                pl = pl.multiply(linked.Placement.inverse())      # the link's placement stands in for the part's
            out.append((c, pl, linked.Document))
    return out


def component_at(view, g):
    """The assembly component drawn under view geometry point g (the smallest whose outline holds it)."""
    import Part
    best = None
    for c, _pl, _doc in view_components(view):
        try:
            bb = Part.getShape(c).BoundBox
        except Exception:
            continue
        pts = [_project(view, V(x, y, z)) for x in (bb.XMin, bb.XMax) for y in (bb.YMin, bb.YMax)
               for z in (bb.ZMin, bb.ZMax)]
        x0, x1 = min(p.x for p in pts), max(p.x for p in pts)
        y0, y1 = min(p.y for p in pts), max(p.y for p in pts)
        if x0 - 1e-6 <= g.x <= x1 + 1e-6 and y0 - 1e-6 <= g.y <= y1 + 1e-6:
            area = (x1 - x0) * (y1 - y0)
            if best is None or area < best[0]:
                best = (area, c)
    return best[1] if best else None


def component_sketches(view, comps, hidden=True):
    out = []
    for c, pl, doc in view_components(view):
        if comps is not None and c not in comps:
            continue
        for s in doc.Objects:
            if s.TypeId == "Sketcher::SketchObject":
                if not hidden and any(getattr(u, "Suppressed", False) for u in s.InList):
                    continue
                out.append(_PlacedSketch(s, c, pl))
    return out


def model_items(page, views=None, eliminate_duplicates=True, marked=True, not_marked=False, hidden=True,
                sketch_placement=False, source="Entire model", components=None):
    """Model Items: the model's sketch dimensions into the views square to their sketches. marked: driving
    dimensions (SolidWorks' Marked for drawing), not_marked: reference ones; hidden: from hidden features too;
    sketch_placement: where the sketch shows them. source (assembly views): "Entire model" also brings in the
    components' dimensions, "Only assembly" the assembly's own, "Selected component" those of components.
    Returns the dimensions."""
    sections = set()
    if not views:
        views = [v for v in D.views_of(page) if v.TypeId in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem")]
        # SolidWorks' Import items into all views: section views too, after the others, for what only they show
        # (an assembly's inner parts); what a view already has is not repeated there
        secs = [v for v in D.views_of(page) if v.TypeId == "TechDraw::DrawViewSection"]
        sections = {v.Name for v in secs}
        views = views + secs
    made, seen = [], set()
    # (part document, sketch, constraint): a part used twice shows its dimensions once, also over earlier runs
    once = _parts_shown(page) if eliminate_duplicates else set()
    if eliminate_duplicates:      # what the drawing already shows is not brought in again
        seen = {getattr(o, "SWModelItemKey", "") for o in page.Document.Objects if hasattr(o, "SWModelItemKey")}
    for view in views:
        d, x, y = D.view_frame(view)
        verts = vertices(view)
        sketches = [] if source == "Selected component" else model_sketches(view, hidden)
        if source in ("Entire model", "Selected component", "Selected feature"):
            sketches += component_sketches(view, components if source == "Selected component" else None, hidden)
        for sk in sketches:
            if not _sketch_ok(sk):
                continue
            n = sk.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
            if abs(abs(n.dot(d)) - 1) > 1e-6:
                continue
            unmarked = set(getattr(sk, "FWNotForDrawing", []) or [])
            for ci, c in enumerate(sk.Constraints):
                if c.Type not in ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter") or getattr(c, "InVirtualSpace", False):     # hidden: not a model item
                    continue
                # a driving dimension whose Mark For Drawing was unticked comes in as not marked (reviewer 11-19)
                is_marked = c.Driving and (c.Name or "#%d" % ci) not in unmarked
                if (is_marked and not marked) or (not is_marked and not not_marked):
                    continue
                key = "%s/%s:%d" % (view.Name, sk.Name, ci)
                if eliminate_duplicates and key in seen:
                    continue
                real = getattr(sk, "_sk", sk)
                same = (real.Document.Name, real.Name, ci)
                if eliminate_duplicates and same in once:
                    continue            # Eliminate duplicates: the second pin of the same part (drawings-land281)
                if view.Name in sections and any(k.endswith("/%s:%d" % (sk.Name, ci)) for k in seen):
                    continue
                try:
                    dim = _one_item(page, view, sk, c, verts, x, y)
                except Exception:
                    dim = None
                if dim is not None and sketch_placement:
                    _sketch_place(view, sk, c, dim)
                if dim is not None:
                    seen.add(key)
                    once.add(same)
                    _mark_part(dim, same)
                    dim.addProperty("App::PropertyString", "SWModelItem", "FreeCAD", "the model dimension it shows")
                    dim.SWModelItem = "%s.%s" % (sk.Label, c.Name or "Constraint%d" % (ci + 1))
                    dim.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "view/sketch:constraint")
                    dim.SWModelItemKey = key
                    try:
                        from . import drawdimlines      # the sketch's Hide Dimension Line comes along
                        if drawdimlines.sketch_hides_dim_line(sk, ci):
                            drawdimlines.set_hidden(dim, drawdimlines.DIM_LINE, True)
                    except Exception as _fw_err:
                        _fw_log("drawannot.py:1451", _fw_err)
                    _sketch_display(sk, ci, c, dim)
                    made.append(dim)
    if marked and source != "Selected component":
        made += _feature_items(page, views, seen, eliminate_duplicates, hidden, source != "Only assembly")
        made += _pattern_items(page, views, seen, eliminate_duplicates)
        made += _fillet_items(page, views, seen, eliminate_duplicates)
        made += _size_items(page, views, seen, eliminate_duplicates)
    page.Document.recompute()
    if made:
        try:
            if _stack_parallel(made):
                page.Document.recompute()
        except Exception as _fw_err:
            _fw_log("drawannot.py:model items stack", _fw_err)
        try:
            if tidy_round_items(made):
                page.Document.recompute()
        except Exception as _fw_err:
            _fw_log("drawannot.py:model items rows", _fw_err)
        try:                    # SolidWorks places the inserted texts clear of each other and of the view
            from . import drawdimtools
            if drawdimtools.spread_texts(made):
                page.Document.recompute()
        except Exception as _fw_err:
            _fw_log("drawannot.py:1463", _fw_err)
    return made


def tidy_round_items(made, margin=8.0, gap=6.0):
    """SolidWorks' Model Items puts diameter and radius texts in a tidy row off the view (above it for the holes
    in its upper half, below for the rest), each a little right of its hole, short leaders, the texts side by
    side, not on the view among the lines. Returns how many moved."""
    from . import drawdimtools as DT, drawdimlines as DL
    rows = {}
    for d in made:
        at = getattr(d, "SWRoundAt", None)
        if at is None or d.Type not in ("Radius", "Diameter"):
            continue
        v = DT.view_of(d)
        if v is None:
            continue
        rows.setdefault(v.Name, (v, []))[1].append(d)
    moved = 0
    for v, ds in rows.values():
        x0, y0, x1, y1 = DT.view_box(v)
        for side, group in ((1, [d for d in ds if d.SWRoundAt.y >= (y0 + y1) / 2.0]),
                            (-1, [d for d in ds if d.SWRoundAt.y < (y0 + y1) / 2.0])):
            row_y = (y1 + margin) if side > 0 else (y0 - margin)
            right = -1e9
            for d in sorted(group, key=lambda o: o.SWRoundAt.x):
                hw, _hh = DL.text_box(d)
                x = d.SWRoundAt.x + 0.5 * d.SWRoundAt.z
                x = max(x, right + gap + hw)
                DT.put(d, x=x, y=row_y)
                right = x + hw
                moved += 1
    return moved


def _sketch_display(sk, ci, c, dim):
    """The sketch dimension's Display Options > Show Parentheses and Show as Inspection come along to the
    drawing, as Hide Dimension Line does (they show nothing in the sketch; reviewer 11-19)."""
    flags = set(getattr(sk, "FWDimDisplay", []) or [])
    key = c.Name or "#%d" % ci
    try:
        if key + ":ShowParentheses" in flags:
            f = dim.FormatSpec or "%.2f"
            if not (f.startswith("(") and f.endswith(")")):
                from . import drawdimpm
                if drawdimpm.ours(dim):
                    drawdimpm.edit_options(dim, {"parens": True})
                else:
                    dim.FormatSpec = "(%s)" % f
        if key + ":ShowAsInspection" in flags:
            if not hasattr(dim, "FWInspection"):
                dim.addProperty("App::PropertyBool", "FWInspection", "FreeCAD", "Show as Inspection")
            dim.FWInspection = True
            dim.TheoreticalExact = True
    except Exception as _fw_err:
        _fw_log("drawannot.py:sketch_display", _fw_err)


DEPTH_FEATURES = ("PartDesign::Pad", "PartDesign::Pocket")

# Model Items, Source = Selected feature: the edge clicked in a view picks the model feature that made it, and only
# that feature's dimensions come into the view (its sketch's, its depth, its pattern spacing, its fillet radius), as
# SolidWorks does. Off: a click in a view brings in the whole model's dimensions there, as before.
FEATURE_PICK = True

_ONLY_FEATURES = []         # while a picked feature's items come in: [the set of features]


def _feature_ok(f):
    return not _ONLY_FEATURES or f in _ONLY_FEATURES[0]


def _sketch_ok(sk):
    """A sketch's dimensions come in when no feature is picked, or when a picked feature uses the sketch."""
    if not _ONLY_FEATURES:
        return True
    real = getattr(sk, "_sk", sk)
    return any(u in _ONLY_FEATURES[0] for u in (getattr(real, "InList", None) or ()))


def _seg_dist(g, a, b):
    """2D distance from point g to the segment a-b (x, y only)."""
    dx, dy = b.x - a.x, b.y - a.y
    L2 = dx * dx + dy * dy
    u = 0.0 if L2 <= 1e-18 else max(0.0, min(1.0, ((g.x - a.x) * dx + (g.y - a.y) * dy) / L2))
    px, py = a.x + u * dx - g.x, a.y + u * dy - g.y
    return (px * px + py * py) ** 0.5


def feature_edges(f):
    """The 3D edges the model feature f made, in global coordinates as lists of points: its added or cut shape
    (pad, pocket, hole, revolve, pattern), else the edges it rounds or bevels (fillet, chamfer)."""
    shapes = []
    sub = getattr(f, "AddSubShape", None)
    try:
        if sub is not None and not sub.isNull() and sub.Edges:
            shapes.append(sub)
    except Exception as _fw_err:
        _fw_log("drawannot.py:feature_edges sub", _fw_err)
    if not shapes:
        base = getattr(f, "Base", None)
        if isinstance(base, (tuple, list)) and len(base) == 2 and base[0] is not None:
            for n in base[1] or ():
                try:
                    shapes.append(base[0].Shape.getElement(n))
                except Exception:
                    continue
    pl = None
    for u in getattr(f, "InList", None) or ():
        if getattr(u, "TypeId", "") == "PartDesign::Body":
            try:
                pl = u.getGlobalPlacement()
            except Exception:
                pl = getattr(u, "Placement", None)
            break
    out = []
    for s in shapes:
        for e in s.Edges:
            try:
                pts = e.discretize(Number=16)
            except Exception:
                continue
            out.append([pl.multVec(p) if pl is not None else p for p in pts])
    return out


def feature_at(view, g, tol, project=None):
    """The model feature whose edge, drawn in view, is nearest view geometry point g within tol (a later feature
    wins a tie: its cut is the edge you see), else None. Part views only."""
    project = project or _project
    srcs = DV.source_shapes(view)
    if not srcs:
        return None
    best = None
    for i, f in enumerate(srcs[0].Document.Objects):
        try:
            if not f.isDerivedFrom("PartDesign::Feature") or getattr(f, "Suppressed", False):
                continue
        except Exception:
            continue
        for pts in feature_edges(f):
            q = [project(view, p) for p in pts]
            dist = min((_seg_dist(g, a, b) for a, b in zip(q, q[1:])), default=None) if len(q) > 1 else \
                (_seg_dist(g, q[0], q[0]) if q else None)
            if dist is None or dist > tol:
                continue
            if best is None or dist < best[0] - 1e-6 or (abs(dist - best[0]) <= 1e-6 and i > best[1]):
                best = (dist, i, f)
    return best[2] if best else None


def _parts_shown(page):
    """The part dimensions the drawing already shows, by part ((document, sketch or feature, constraint or
    property)), whichever instance of the part they were taken from (Eliminate duplicates)."""
    out = set()
    for o in page.Document.Objects:
        k = str(getattr(o, "SWModelItemPart", "") or "")
        if k.count("|") == 2:
            a, b, c = k.split("|")
            out.add((a, b, int(c) if c.isdigit() else c))
    return out


def _mark_part(dim, same):
    try:
        if "SWModelItemPart" not in dim.PropertiesList:
            dim.addProperty("App::PropertyString", "SWModelItemPart", "FreeCAD", "the part dimension it shows")
            dim.setPropertyStatus("SWModelItemPart", ["Hidden"])
        dim.SWModelItemPart = "|".join(str(x) for x in same)
    except Exception as _fw_err:
        _fw_log("drawannot.py:mark_part", _fw_err)


def _feature_items(page, views, seen, eliminate_duplicates, hidden, components=True):
    """Model Items' feature dimensions: an extrusion's depth (Pad / Pocket Length, Length2), once in the drawing, in
    the first view that shows it from the side (SolidWorks' D1@Boss-Extrude1); in an assembly view the components'
    too (D1@Boss-Extrude1@Base<1>)."""
    made, done = [], set()
    once = _parts_shown(page) if eliminate_duplicates else set()
    for view in views:
        d, x, y = D.view_frame(view)
        verts = vertices(view)
        sketches = list(model_sketches(view, hidden))
        if components:
            sketches += component_sketches(view, None, hidden)
        for sk in sketches:
            real = getattr(sk, "_sk", sk)
            comp = getattr(sk, "_comp", None)
            for f in real.InList:
                if not _feature_ok(f):
                    continue
                if f.TypeId not in DEPTH_FEATURES or getattr(f, "Profile", None) is None:
                    continue
                prof = f.Profile[0] if isinstance(f.Profile, (list, tuple)) else f.Profile
                if prof is not real:
                    continue
                for prop in ("Length", "Length2"):
                    try:
                        kind_ok = f.Type in ("Length", "TwoLengths") and (prop == "Length" or f.Type == "TwoLengths")
                        L = float(getattr(f, prop))
                    except Exception:
                        continue
                    key = "feature:%s%s.%s" % (comp.Name + "~" if comp is not None else "", f.Name, prop)
                    if not kind_ok or L <= 1e-9 or key in done or (eliminate_duplicates and key in seen):
                        continue
                    same = (f.Document.Name, f.Name, prop)
                    if eliminate_duplicates and same in once:
                        continue        # a part used twice: its depth once (drawings-land281)
                    dim = _depth_item(page, view, f, sk, L, prop == "Length2", verts, d, x, y)
                    if dim is None:
                        continue
                    done.add(key)
                    seen.add(key)
                    once.add(same)
                    _mark_part(dim, same)
                    dim.addProperty("App::PropertyString", "SWModelItem", "FreeCAD", "the model dimension it shows")
                    dim.SWModelItem = "%s%s.%s" % (f.Label, "@" + comp.Label if comp is not None else "", prop)
                    dim.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "feature dimension")
                    dim.SWModelItemKey = key
                    made.append(dim)
    return made


def _stack_parallel(dims):
    """Model Items' across (or up) dimensions on the same side of a view whose dimension lines fall on top of
    each other (a plate's 15 and a pin's 30 both left of the front view) stacked as SolidWorks places them: the
    shortest nearest the view, each next one the Offset between dimensions further out. Dimensions already
    clear of each other stay. Returns how many moved."""
    from . import drawdimtools as DT
    fm, bw = DT.offsets()
    groups = {}
    for d in dims:
        try:
            v, o = DT.view_of(d), DT.orientation(d)
        except Exception:
            continue
        if v is None or o not in ("h", "v"):
            continue
        x0, y0, x1, y1 = DT.view_box(v)
        if o == "h":
            side = "above" if float(d.Y) >= (y0 + y1) / 2 else "below"
        else:
            side = "right" if float(d.X) >= (x0 + x1) / 2 else "left"
        groups.setdefault((v.Name, o, side), (v, []))[1].append(d)
    moved = 0
    for (_vn, o, side), (v, ds) in groups.items():
        x0, y0, x1, y1 = DT.view_box(v)
        pos = [float(d.Y) if o == "h" else float(d.X) for d in ds]
        crowded = any(abs(a - b) < bw * 0.75 for i, a in enumerate(pos) for b in pos[i + 1:])
        lo, hi = (y0, y1) if o == "h" else (x0, x1)
        inside = any(lo < q < hi for q in pos)      # SolidWorks puts model items off the view, never across it
        if not crowded and not inside:
            continue
        ds.sort(key=lambda d: abs(DT.value(d)))
        for n, d in enumerate(ds):
            off = fm + n * bw
            if o == "h":
                DT.put(d, y=(y1 + off) if side == "above" else (y0 - off))
            else:
                DT.put(d, x=(x1 + off) if side == "right" else (x0 - off))
            moved += 1
    return moved


def _feature_sizes(doc):
    """(feature, key, value, prefix) of the feature sizes SolidWorks' Model Items brings in besides sketch
    dimensions: a shell's thickness and a circular-profile sweep's diameter (the mug's 3 and \u230010)."""
    out = []
    for f in doc.Objects:
        try:
            if getattr(f, "Suppressed", False):
                continue
            cls = getattr(f, "FreeWorksClass", "") or ""
            if "multishell" in cls and hasattr(f, "Value"):
                out.append((f, "feature:%s.Value" % f.Name, float(f.Value), ""))
            elif f.TypeId == "PartDesign::Thickness":
                out.append((f, "feature:%s.Value" % f.Name, float(f.Value), ""))
            elif getattr(f, "SWStyleKind", "") == "Sweep" and hasattr(f, "Diameter") and \
                    str(getattr(f, "ProfileType", "")).startswith("Circular"):
                out.append((f, "feature:%s.Diameter" % f.Name, float(f.Diameter), "\u2300"))
        except Exception as _fw_err:
            _fw_log("drawannot.py:feature sizes", _fw_err)
    return out


def _gap_points(view, value, tol=1e-3):
    """Two view points value apart across a wall: on concentric arcs whose radii differ by value, or on two
    parallel lines value apart that overlap. None when the view shows no such pair."""
    import Part
    rounds = [(i, e) for i, e in edges(view) if type(e.Curve).__name__ == "Circle"]
    for _i, a in rounds:
        for _j, b in rounds:
            ca, cb = a.Curve, b.Curve
            if (V(ca.Center.x, ca.Center.y, 0) - V(cb.Center.x, cb.Center.y, 0)).Length > tol or \
                    abs((cb.Radius - ca.Radius) - value) > tol:
                continue
            u = 0.5 * (a.FirstParameter + a.LastParameter)
            p = a.valueAt(u)
            c = V(ca.Center.x, ca.Center.y, 0)
            d = V(p.x, p.y, 0) - c
            if d.Length < 1e-9:
                continue
            d.normalize()
            q = c + d * cb.Radius
            try:
                if b.distToShape(Part.Vertex(V(q.x, q.y, b.Vertexes[0].Point.z if b.Vertexes else 0)))[0] > tol:
                    continue
            except Exception:
                continue
            return V(p.x, p.y, 0), q
    flat = [e for _i, e in edges(view) if type(e.Curve).__name__ in ("Line", "LineSegment") and len(e.Vertexes) == 2]
    for a in flat:
        pa, pb = a.Vertexes[0].Point, a.Vertexes[1].Point
        da = V(pb.x - pa.x, pb.y - pa.y, 0)
        if da.Length < 1e-9:
            continue
        da.normalize()
        n = V(-da.y, da.x, 0)
        for b in flat:
            if b is a:
                continue
            qa, qb = b.Vertexes[0].Point, b.Vertexes[1].Point
            db = V(qb.x - qa.x, qb.y - qa.y, 0)
            if db.Length < 1e-9 or abs(abs(db.normalize().dot(da)) - 1) > 1e-6:
                continue
            off = (V(qa.x, qa.y, 0) - V(pa.x, pa.y, 0)).dot(n)
            if abs(abs(off) - value) > tol:
                continue
            ta = sorted((0.0, (V(pb.x, pb.y, 0) - V(pa.x, pa.y, 0)).dot(da)))
            tb = sorted(((V(x.x, x.y, 0) - V(pa.x, pa.y, 0)).dot(da) for x in (qa, qb)))
            lo, hi = max(ta[0], tb[0]), min(ta[1], tb[1])
            if hi - lo < 4 * tol:
                continue
            m = V(pa.x, pa.y, 0) + da * (0.5 * (lo + hi))
            return m, m + n * off
    return None


def _size_items(page, views, seen, eliminate_duplicates):
    """Model Items' feature sizes (a shell's thickness, a sweep's profile diameter): a dimension across the
    wall in the first view that shows both of its sides, once per feature; skipped when no view shows it."""
    made = []
    for view in views:
        srcs = DV.source_shapes(view)
        if not srcs:
            continue
        k = DV.view_scale(view)
        for f, key, value, prefix in _feature_sizes(srcs[0].Document):
            if not _feature_ok(f):
                continue
            if value <= 0 or (key in seen):
                continue
            pts = _gap_points(view, value)
            if pts is None:
                continue
            a, b = pts
            tags = []
            dim = None
            try:
                for q in (a, b):
                    tags.append(cosmeticsafe.point(view, V(q.x, q.y, 0)))
                cosmeticsafe.redrawn(view)
                verts = vertices(view)
                ra, rb = _vertex_near(view, a, verts, 1e-4), _vertex_near(view, b, verts, 1e-4)
                if ra and rb and ra != rb:
                    m = (a + b) * 0.5
                    side = (b - a)
                    off = V(-side.y, side.x, 0)
                    if off.Length > 1e-9:
                        off.normalize()
                    dim = dimension(page, view, "Distance", [ra, rb], ((m.x + off.x * 8) * k + 4, (m.y + off.y * 8) * k + 4))
            except Exception as _fw_err:
                _fw_log("drawannot.py:size item", _fw_err)
                dim = None
            if dim is None:
                cosmeticsafe.drop_vertices(view, tags)
                continue
            if prefix:
                try:
                    from . import drawdimpm
                    drawdimpm.retext(dim, lambda text: prefix + text)
                except Exception as _fw_err:
                    _fw_log("drawannot.py:size prefix", _fw_err)
            seen.add(key)
            dim.addProperty("App::PropertyString", "SWModelItem", "FreeCAD", "the model dimension it shows")
            dim.SWModelItem = key.split(":", 1)[1].replace(f.Name, f.Label, 1)
            dim.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "feature dimension")
            dim.SWModelItemKey = key
            made.append(dim)
    return made


def _fillet_items(page, views, seen, eliminate_duplicates):
    """Model Items' fillet radius (SolidWorks' D1@Fillet1): an R dimension on one of the fillet's arcs, in the
    first view that shows one, once per fillet."""
    made, done = [], set()
    for view in views:
        srcs = DV.source_shapes(view)
        if not srcs:
            continue
        rounds = None
        k = DV.view_scale(view)
        for f in srcs[0].Document.Objects:
            if not _feature_ok(f):
                continue
            if f.TypeId != "PartDesign::Fillet" or f.Name in done:
                continue
            key = "feature:%s.Radius" % f.Name
            if eliminate_duplicates and key in seen:
                continue
            try:
                r = float(f.Radius)
            except Exception:
                continue
            if rounds is None:
                rounds = circles(view)
            hit = next(((i, c) for i, c, rr in rounds if abs(rr - r) < 1e-3), None)
            if hit is None:
                continue
            i, c = hit
            try:
                dim = dimension(page, view, "Radius", ["Edge%d" % i], (c.x * k + r * k + 6, c.y * k + r * k + 6))
            except Exception as _fw_err:
                _fw_log("drawannot.py:fillet item", _fw_err)
                continue
            if dim is None:
                continue
            done.add(f.Name)
            seen.add(key)
            dim.addProperty("App::PropertyString", "SWModelItem", "FreeCAD", "the model dimension it shows")
            dim.SWModelItem = "%s.Radius" % f.Label
            dim.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "feature dimension")
            dim.SWModelItemKey = key
            made.append(dim)
    return made


def pattern_spacing(f):
    """A linear pattern's spacing in direction 1 (SolidWorks' D1@LPattern1), else None."""
    try:
        if getattr(f, "SWStyleKind", "") == "LinearPattern":
            return float(f.Spacing1)
        if f.TypeId == "PartDesign::LinearPattern":
            n = int(f.Occurrences)
            if getattr(f, "Mode", "") == "Spacing" and hasattr(f, "Offset"):
                return float(f.Offset)
            return float(f.Length) / (n - 1) if n > 1 else None
    except Exception as _fw_err:
        _fw_log("drawannot.py:1523", _fw_err)
    return None


def _pattern_items(page, views, seen, eliminate_duplicates):
    """Model Items' pattern spacing: between the seed's hole and the next instance, in the first view that shows
    them end on."""
    made, done = [], set()
    for view in views:
        srcs = DV.source_shapes(view)
        if not srcs:
            continue
        verts = vertices(view)
        rounds = circles(view)
        k = DV.view_scale(view)
        for f in srcs[0].Document.Objects:
            if not _feature_ok(f):
                continue
            sp = pattern_spacing(f)
            key = "feature:%s.Spacing" % f.Name
            if sp is None or sp <= 1e-9 or key in done or (eliminate_duplicates and key in seen):
                continue
            seeds = list(getattr(f, "Originals", []) or getattr(f, "Features", []) or [])
            dim = None
            for seed in seeds:
                prof = getattr(seed, "Profile", None)
                sk = prof[0] if isinstance(prof, (list, tuple)) else prof
                if sk is None or sk.TypeId != "Sketcher::SketchObject":
                    continue
                for g in sk.Geometry:
                    if type(g).__name__ != "Circle":
                        continue
                    c0 = _project(view, sk.getGlobalPlacement().multVec(g.Center))
                    here = [cc for _i, cc, rr in rounds if abs(rr - g.Radius) < 1e-3]
                    if not any((cc - c0).Length < 1e-3 for cc in here):
                        continue                    # this view does not show the hole end on
                    nxt = [cc for cc in here if abs((cc - c0).Length - sp) < 1e-3]
                    if not nxt:
                        continue
                    c1 = nxt[0]
                    r1, r2 = _vertex_near(view, c0, verts), _vertex_near(view, c1, verts)
                    if r1 is None or r2 is None:
                        continue
                    kind = "DistanceX" if abs(c0.y - c1.y) < 1e-6 else "DistanceY" if abs(c0.x - c1.x) < 1e-6 \
                        else "Distance"
                    mx, my = (c0.x + c1.x) / 2 * k, (c0.y + c1.y) / 2 * k
                    at = (mx, my + 8.0) if kind == "DistanceX" else (mx + 8.0, my)
                    dim = dimension(page, view, kind, [r1, r2], at)
                    break
                if dim is not None:
                    break
            if dim is None:
                continue
            done.add(key)
            seen.add(key)
            dim.addProperty("App::PropertyString", "SWModelItem", "FreeCAD", "the model dimension it shows")
            dim.SWModelItem = "%s.Spacing" % f.Label
            dim.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "feature dimension")
            dim.SWModelItemKey = key
            made.append(dim)
    return made


def _depth_item(page, view, f, sk, L, second, verts, d, x, y):
    """The depth L of extrusion f of sketch sk between two of view's points, or None when the view does not show
    the extrusion from the side."""
    n = sk.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
    if abs(n.dot(d)) > 1e-6:
        return None                     # seen along the extrusion: no depth to show
    try:
        pts = [vx.Point for vx in shown_shape(getattr(sk, "_sk", sk)).Vertexes]
    except Exception:
        pts = []
    pl = getattr(sk, "_pl", None)
    if pl is not None:                  # a component's sketch: its points where the assembly has them
        pts = [pl.multVec(p) for p in pts]
    if not pts:
        return None
    mid = bool(getattr(f, "Midplane", False))
    k = DV.view_scale(view)
    for p1 in pts:
        base = p1 - n * (L / 2) if mid else p1
        for sign in ((1,) if mid else (1, -1)):
            p2 = base + n * (L * sign)
            if second:
                p2 = p1 - n * (L * sign)
            q1, q2 = _project(view, base), _project(view, p2)
            kind = "DistanceY" if abs(q1.x - q2.x) < 1e-6 else "DistanceX" if abs(q1.y - q2.y) < 1e-6 else "Distance"
            r1, r2 = _vertex_near(view, q1, verts), _vertex_near(view, q2, verts)
            if (r1 is None or r2 is None) and kind != "Distance":
                ax = "DistanceX" if kind == "DistanceX" else "DistanceY"
                r1, r2 = r1 or _vertex_in_line(q1, verts, ax), r2 or _vertex_in_line(q2, verts, ax)
            if r1 is None or r2 is None or r1 == r2:
                continue
            x0, y0, x1, y1 = DV.view_box(view)
            px, py = D.view_position(view)
            mx, my = (q1.x + q2.x) / 2 * k, (q1.y + q2.y) / 2 * k
            # off the view, on the side the depth is on (as SolidWorks places D1 of an extrusion)
            if kind == "DistanceY":
                at = ((x1 - px) + 8.0, my) if mx >= 0 else ((x0 - px) - 8.0, my)
            elif kind == "DistanceX":
                at = (mx, (y1 - py) + 8.0) if my >= 0 else (mx, (y0 - py) - 8.0)
            else:
                at = (mx + 8.0, my + 8.0)
            return dimension(page, view, kind, [r1, r2], at)
    return None


def _sketch_place(view, sk, c, dim):
    """Use dimension placement in sketch: the dimension sits off its edge by the sketch's label distance."""
    try:
        dist = float(getattr(c, "LabelDistance", 0.0) or 0.0)
        if abs(dist) < 1e-9:
            return
        k = DV.view_scale(view)
        dim.Y = float(dim.Y) + dist * k * (1 if dist > 0 else 1)
    except Exception as _fw_err:
        _fw_log("drawannot.py:1638", _fw_err)


def _one_item(page, view, sk, c, verts, x, y):
    x0, y0 = D.view_position(view)
    k = DV.view_scale(view)
    if c.Type in ("Radius", "Diameter"):
        g = sk.Geometry[c.First]
        if not hasattr(g, "Radius"):
            return None
        cg = _project(view, sk.getGlobalPlacement().multVec(g.Center))
        ref = _circle_near(view, cg, g.Radius)
        if ref is None:
            return None
        at = (cg.x * k + g.Radius * k + 6, cg.y * k + g.Radius * k + 6)
        dim = dimension(page, view, c.Type, [ref], at)
        try:
            if "SWRoundAt" not in dim.PropertiesList:
                dim.addProperty("App::PropertyVector", "SWRoundAt", "FreeCAD", "Model Items: the circle's center, radius")
                dim.setPropertyStatus("SWRoundAt", ["Hidden"])
            dim.SWRoundAt = V(cg.x * k, cg.y * k, g.Radius * k)
        except Exception as _fw_err:
            _fw_log("drawannot.py:round at", _fw_err)
        return dim
    # two points: Second given, else the First line's ends
    if c.Second >= 0 and c.Second != -2000:
        p1, p2 = _geo_point(sk, c.First, c.FirstPos), _geo_point(sk, c.Second, c.SecondPos)
    else:
        g = sk.Geometry[c.First]
        if not hasattr(g, "StartPoint"):
            return None
        if c.Type == "Distance" or c.FirstPos == 0:
            p1, p2 = _geo_point(sk, c.First, 1), _geo_point(sk, c.First, 2)
        else:
            p1 = _geo_point(sk, c.First, c.FirstPos)
            p2 = sk.getGlobalPlacement().Base       # DistanceX/Y of a point: from the sketch origin
    if p1 is None or p2 is None:
        return None
    q1, q2 = _project(view, p1), _project(view, p2)
    kind = "Distance"
    if c.Type in ("DistanceX", "DistanceY"):
        axis = sk.getGlobalPlacement().Rotation.multVec(V(1, 0, 0) if c.Type == "DistanceX" else V(0, 1, 0))
        kind = "DistanceX" if abs(axis.dot(x)) > abs(axis.dot(y)) else "DistanceY"
    elif abs(q1.x - q2.x) < 1e-6:
        kind = "DistanceY"
    elif abs(q1.y - q2.y) < 1e-6:
        kind = "DistanceX"
    r1, r2 = _vertex_near(view, q1, verts), _vertex_near(view, q2, verts)
    if (r1 is None or r2 is None) and kind in ("DistanceX", "DistanceY"):
        # the sketch point is gone from the model (a fillet or chamfer rounded the corner): SolidWorks still
        # shows the dimension; a horizontal / vertical one measures the same from any point in line with it
        r1 = r1 or _vertex_in_line(q1, verts, kind)
        r2 = r2 or _vertex_in_line(q2, verts, kind)
    tags = []
    if (r1 is None) != (r2 is None) and _on_revolve_axis(sk, p1 if r1 is None else p2):
        # a revolved part's sketch dimension from its axis (the mug's radius 40): the axis has no point in the
        # view, so a point of ours marks it there, as SolidWorks shows the dimension to the centreline
        q = q1 if r1 is None else q2
        try:
            tags.append(cosmeticsafe.point(view, V(q.x, q.y, 0)))
            cosmeticsafe.redrawn(view)
            ref = _vertex_near(view, q, vertices(view), 1e-4)
            r1, r2 = (ref, r2) if r1 is None else (r1, ref)
        except Exception as _fw_err:
            _fw_log("drawannot.py:axis point", _fw_err)
    if r1 is None or r2 is None or r1 == r2:
        cosmeticsafe.drop_vertices(view, tags)
        return None
    mx, my = (q1.x + q2.x) / 2 * k, (q1.y + q2.y) / 2 * k
    off = 8.0
    at = (mx, my + off) if kind == "DistanceX" else (mx + off, my) if kind == "DistanceY" else (mx + off, my + off)
    return dimension(page, view, kind, [r1, r2], at)


def _on_revolve_axis(sk, p):
    """True when sketch sk makes a revolve (or groove) and global point p lies on one of its own axes."""
    real = getattr(sk, "_sk", sk)
    try:
        if not any(f.TypeId in ("PartDesign::Revolution", "PartDesign::Groove", "Part::Revolution")
                   for f in real.InList):
            return False
        local = sk.getGlobalPlacement().inverse().multVec(p)
        return abs(local.x) < 1e-6 or abs(local.y) < 1e-6
    except Exception:
        return False


def move_dimension(dim, target, at=None, copy=False):
    """SolidWorks: Shift+drag moves a dimension into another view, Ctrl+drag copies it. A model dimension is
    made again from its part sketch in target; any other dimension when target shows the model the same way
    (its edges and points are the same there). at: sheet point for its text. Returns the new dimension or None."""
    from . import drawselect as DS
    refs = list(dim.References2D or [])
    if not refs:
        return None
    src = refs[0][0]
    if src is target:
        return None
    page = D.page_of(target) if hasattr(D, "page_of") else None
    if page is None:
        page = next((p for p in target.InList if p.TypeId == "TechDraw::DrawPage"), None)
    if page is None:
        return None
    new = None
    sk, ci = DS.model_sketch(dim)
    if sk is not None:
        d, x, y = D.view_frame(target)
        new = _one_item(page, target, sk, sk.Constraints[ci], vertices(target), x, y)
        if new is not None:
            new.addProperty("App::PropertyString", "SWModelItem", "FreeCAD", "the model dimension it shows")
            new.SWModelItem = getattr(dim, "SWModelItem", "")
            new.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "view/sketch:constraint")
            new.SWModelItemKey = "%s/%s:%d" % (target.Name, sk.Name, ci)
    else:
        same = all((App.Vector(a) - App.Vector(b)).Length < 1e-6 for a, b in
                   ((src.Direction, target.Direction), (src.XDirection, target.XDirection)))
        if same:
            new = dimension(page, target, dim.Type, [r for _v, r in refs])
            from . import breakkeep
            own = dict(zip(("FormatSpec", "Arbitrary"), breakkeep.own_text(dim)))
            for prop in ("FormatSpec", "Arbitrary", "OverTolerance", "UnderTolerance", "EqualTolerance"):
                try:
                    setattr(new, prop, own.get(prop, getattr(dim, prop)))
                except Exception as _fw_err:
                    _fw_log("drawannot.py:1726", _fw_err)
    if new is None:
        D._status("The dimension cannot go into that view: it does not show what the dimension measures.")
        return None
    if at is not None:
        x0, y0 = D.view_position(target)
        new.X, new.Y = (at[0] - x0), (at[1] - y0)
    if not copy:
        try:
            dim.Document.removeObject(dim.Name)
        except Exception as _fw_err:
            _fw_log("drawannot.py:1737", _fw_err)
    page.Document.recompute()
    return new


def _sheet_has_assembly(page):
    """True when a view of the sheet (or, with no views yet, the drawing's model) is of an assembly."""
    views = []
    try:
        views = [v for v in D.views_of(page) if v.isDerivedFrom("TechDraw::DrawViewPart")]
    except Exception as _fw_err:
        _fw_log("drawannot.py:1748", _fw_err)
    for v in views:
        try:
            if any(getattr(o, "TypeId", "") == "Assembly::AssemblyObject" for o in DV.source_shapes(v)):
                return True
        except Exception as _fw_err:
            _fw_log("drawannot.py:1754", _fw_err)
    if views:
        return False
    doc = model_document(page)
    return doc is not None and any(o.TypeId == "Assembly::AssemblyObject" for o in doc.Objects)


MODEL_ITEMS_PARAM = "User parameter:BaseApp/Preferences/Mod/SolidWorksStyle/Drawings/ModelItems"


class ModelItemsPanel(D._Panel):
    TITLE = "Model Items"
    LAYER = True
    PIXMAP = "TechDraw_Dimension"
    DIMENSIONS = (("Marked for drawing", "SWModelItemsMarked", True), ("Not marked for drawing", "SWModelItemsNotMarked", False),
                  ("Instance/revolution counts", "SWModelItemsInstanceCounts", False),
                  ("Tolerance dimensions", "SWModelItemsTolerance", False),
                  ("Hole Wizard Profile", "SWModelItemsHoleProfile", False),
                  ("Hole Wizard Locations", "SWModelItemsHoleLocations", False),
                  ("Hole callouts", "SWModelItemsHoleCallouts", False))
    # Surface finish: the part's MBD surface finish symbols (features' mbdtab)
    ANNOTATIONS = (("Notes", "SWModelItemsNotes"), ("Surface finish", "SWModelItemsSurfaceFinish"),
                   ("Geometric tolerances", "SWModelItemsGtol"),
                   ("Datums", "SWModelItemsDatums"), ("Datum targets", "SWModelItemsDatumTargets"),
                   ("Welds", "SWModelItemsWelds"), ("Caterpillar", "SWModelItemsCaterpillar"),
                   ("End treatment", "SWModelItemsEndTreatment"), ("Cosmetic threads", "SWModelItemsThreads"))
    REFERENCE = (("Planes", "SWModelItemsPlanes"), ("Axes", "SWModelItemsAxes"), ("Origins", "SWModelItemsOrigins"),
                 ("Points", "SWModelItemsPoints"), ("Surfaces", "SWModelItemsSurfaces"),
                 ("Curves", "SWModelItemsCurves"))

    def build(self):
        from . import drawmodeldocs
        drawmodeldocs.load_whole(self.doc)          # a reopened drawing has its parts without threads, beads, notes
        self.say("Please select the type of model item you want to insert from the Dimensions, Annotations, or "
                 "Reference Geometry group boxes. Then graphically select a feature in the drawing view you wish to "
                 "insert model items into.")
        box, lay = D._group("Source/Destination", self.form)
        self.source = QtWidgets.QComboBox(box)
        self.source.setObjectName("SWModelItemsSource")
        # SolidWorks lists Selected component and Only assembly on an assembly drawing only
        self.source.addItems(["Entire model", "Selected feature", "Selected component", "Only assembly"]
                             if _sheet_has_assembly(self.page) else ["Entire model", "Selected feature"])
        # SolidWorks starts a fresh install on Entire model, then remembers the last pick
        last = App.ParamGet(MODEL_ITEMS_PARAM).GetString("Source", "Entire model")
        self.source.setCurrentText(last if self.source.findText(last) >= 0 else "Entire model")
        self.source.currentTextChanged.connect(
            lambda t: App.ParamGet(MODEL_ITEMS_PARAM).SetString("Source", str(t)))
        lay.addWidget(self.source)
        self.dest = QtWidgets.QListWidget(box)                # Destination view(s)
        self.dest.setObjectName("SWModelItemsDestination")
        self.dest.setProperty("swpickbox", True)     # a selection box: its SolidWorks colour strip (every-PM pass)
        self.dest.setMaximumHeight(56)
        self.dest.setStyleSheet("QListWidget { background: #d6ecff; }")
        self.dest.setToolTip("Destination view(s): click views on the sheet")
        lay.addWidget(self.dest)
        self.dest_views = []
        self.all_views = QtWidgets.QCheckBox("Import items into all views", box)
        self.all_views.setObjectName("SWModelItemsAllViews")
        self.all_views.setChecked(True)
        lay.addWidget(self.all_views)
        self.all_views.toggled.connect(self._dest_shown)
        self.source.currentTextChanged.connect(self._dest_shown)
        self._dest_shown()
        self.lay.addWidget(box)
        box, lay = D._group("Dimensions", self.form)
        self.dim_boxes = {}
        for text, name, on in self.DIMENSIONS:
            b = QtWidgets.QCheckBox(text, box)
            b.setObjectName(name)
            b.setChecked(on)
            lay.addWidget(b)
            self.dim_boxes[name] = b
        self.dups = QtWidgets.QCheckBox("Eliminate duplicates", box)
        self.dups.setObjectName("SWModelItemsNoDuplicates")
        self.dups.setChecked(bool(_drawing_option("Eliminate duplicate model dimensions on insert", True)))
        lay.addWidget(self.dups)
        self.lay.addWidget(box)
        box, lay = D._group("Annotations", self.form)
        self.select_all = QtWidgets.QCheckBox("Select all", box)
        self.select_all.setObjectName("SWModelItemsSelectAll")
        lay.addWidget(self.select_all)
        self.ann_boxes = {}
        for text, name in self.ANNOTATIONS:
            b = QtWidgets.QCheckBox(text, box)
            b.setObjectName(name)
            lay.addWidget(b)
            self.ann_boxes[name] = b
        self.select_all.toggled.connect(lambda on: [b.setChecked(on) for b in self.ann_boxes.values()])
        self.lay.addWidget(box)
        box, lay = D._group("Reference Geometry", self.form)
        self.ref_all = QtWidgets.QCheckBox("Select all", box)
        self.ref_all.setObjectName("SWModelItemsRefSelectAll")
        lay.addWidget(self.ref_all)
        self.ref_boxes = {}
        for text, name in self.REFERENCE:
            b = QtWidgets.QCheckBox(text, box)
            b.setObjectName(name)
            lay.addWidget(b)
            self.ref_boxes[name] = b
        self.ref_all.toggled.connect(lambda on: [b.setChecked(on) for b in self.ref_boxes.values()])
        self.lay.addWidget(box)
        box, lay = D._group("Options", self.form)
        self.hidden = QtWidgets.QCheckBox("Include items from hidden features", box)
        self.hidden.setObjectName("SWModelItemsHidden")
        self.placement = QtWidgets.QCheckBox("Use dimension placement in sketch", box)
        self.placement.setObjectName("SWModelItemsSketchPlacement")
        self.placement.setChecked(True)
        lay.addWidget(self.hidden)
        lay.addWidget(self.placement)
        self.lay.addWidget(box)

    def _dest_shown(self, *_):
        """Destination view(s) shows for Entire model / Only assembly and is always live (NO DEAD CONTROLS): a view
        clicked while Import items into all views is on turns that off and starts the destination list."""
        DL.row(self.dest, self.source.currentText() in ("Entire model", "Only assembly"))

    def sheet_click(self, p):
        """Selected feature / Selected component: a click in a view brings that view's (component's) model items
        in at once (SolidWorks). Entire model with Import into all views off: a click adds a destination view."""
        src = self.source.currentText()
        v = DV.view_at(self.page, p)
        if v is None:
            return False
        if src in ("Entire model", "Only assembly"):
            if self.all_views.isChecked():
                self.all_views.setChecked(False)
            if v not in self.dest_views:
                self.dest_views.append(v)
                self.dest.addItem(v.Label)
            self.say("Destination: %s. Click more views, or OK." % ", ".join(x.Label for x in self.dest_views))
            return True
        comps = None
        if src == "Selected feature" and FEATURE_PICK:
            gx, gy = DV.to_geometry(v, p)[:2]
            f = feature_at(v, V(gx, gy, 0), 3.0 / max(float(DV.view_scale(v)), 1e-9))
            if f is None:
                self.say("Click an edge of a feature in a drawing view.")
                return True
            got = self.bring_in_feature(v, f)
            self.made += got
            self.picked_any = True
            self.say("%d items of %s inserted into %s. Select another feature, or OK." % (len(got), f.Label, v.Label))
            return True
        if src == "Selected component":
            gx, gy = DV.to_geometry(v, p)[:2]
            comp = component_at(v, V(gx, gy, 0))
            if comp is None:
                self.say("Click a component in an assembly view.")
                return True
            comps = [comp]
        self.made += self.bring_in([v], comps)
        self.picked_any = True
        self.say("%d items inserted into %s. Select another view, or OK." % (len(self.made), v.Label))
        return True

    def views(self):
        if self.all_views.isChecked():
            return None
        if self.dest_views:
            return list(self.dest_views)
        v, _ = D.picked_view_and_edge()
        return [v] if v is not None else None

    def accept(self):
        if self.source.currentText() in ("Selected feature", "Selected component") and not self.made:
            # nothing picked yet: the PM stays and says what to pick (OK used to close it with nothing inserted)
            self.say("Select a feature in a drawing view (or a component, for Selected component), or pick Entire "
                     "model under Source.")
            return False
        return D._Panel.accept(self)

    def finish(self):
        if self.source.currentText() in ("Selected feature", "Selected component"):
            return
        self.made = self.bring_in(self.views())

    def bring_in_feature(self, view, f):
        """FEATURE_PICK: the picked feature's dimensions into view (the Dimensions box's Marked / Not marked)."""
        b = self.dim_boxes
        if not (b["SWModelItemsMarked"].isChecked() or b["SWModelItemsNotMarked"].isChecked()):
            return []
        _ONLY_FEATURES[:] = [{f}]
        try:
            made = model_items(self.page, [view], self.dups.isChecked(), b["SWModelItemsMarked"].isChecked(),
                               b["SWModelItemsNotMarked"].isChecked(), self.hidden.isChecked(),
                               self.placement.isChecked(), "Selected feature", None)
        finally:
            _ONLY_FEATURES[:] = []
        part_styled(made)
        self.doc.recompute()
        return made

    def bring_in(self, views, components=None):
        made = []
        b = self.dim_boxes
        src = self.source.currentText()
        if b["SWModelItemsMarked"].isChecked() or b["SWModelItemsNotMarked"].isChecked():
            made += model_items(self.page, views, self.dups.isChecked(), b["SWModelItemsMarked"].isChecked(),
                                b["SWModelItemsNotMarked"].isChecked(), self.hidden.isChecked(),
                                self.placement.isChecked(), src, components)
        targets = views or [v for v in D.views_of(self.page)
                            if v.TypeId in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem")]
        if b["SWModelItemsHoleCallouts"].isChecked():
            made += hole_callouts(self.page, targets, self.dups.isChecked())
        if b["SWModelItemsInstanceCounts"].isChecked():
            made += instance_counts(self.page, targets)
        if self.ref_boxes["SWModelItemsOrigins"].isChecked():
            origin_marks(self.page, targets)
        if self.ref_boxes["SWModelItemsPlanes"].isChecked():
            plane_traces(self.page, targets)
        if self.ref_boxes["SWModelItemsPoints"].isChecked():
            datum_points(self.page, targets)
        if self.ref_boxes["SWModelItemsAxes"].isChecked():
            for v in targets:
                try:
                    for i, c, r in circles(v):
                        if _is_hole_circle(v, c, r):
                            center_mark(v, c, r)
                except Exception:
                    continue
        if self.ann_boxes["SWModelItemsThreads"].isChecked():
            cosmetic_threads(self.page, targets)
        dups = self.dups.isChecked()
        if b["SWModelItemsHoleProfile"].isChecked():
            made += hole_profiles(self.page, targets, dups)
        if b["SWModelItemsHoleLocations"].isChecked():
            made += hole_locations(self.page, targets, dups)
        kinds = [k for name, ks in (("SWModelItemsDatums", ("Datum",)), ("SWModelItemsDatumTargets", ("DatumTarget",)),
                                    ("SWModelItemsGtol", ("GTol",)))
                 if self.ann_boxes[name].isChecked() for k in ks]
        if b["SWModelItemsTolerance"].isChecked():
            kinds += list(PMI_DIMENSIONS)
        if self.ann_boxes["SWModelItemsSurfaceFinish"].isChecked():
            kinds.append("SurfaceFinish")
        if self.ann_boxes["SWModelItemsNotes"].isChecked():
            kinds.append("Note")                 # MBD notes (not 3D balloons or tables)
        if self.ann_boxes["SWModelItemsWelds"].isChecked():
            kinds.append("Weld")
        if kinds:
            made += pmi_items(self.page, targets, kinds, dups)
        if self.ann_boxes["SWModelItemsNotes"].isChecked():
            made += model_notes(self.page, targets,     # extapps83: System Options' notes row too
                                dups and bool(_drawing_option("Eliminate duplicate model notes on insert", True)))
        if self.ann_boxes["SWModelItemsWelds"].isChecked():
            made += model_welds(self.page, targets, dups)
        if self.ann_boxes["SWModelItemsCaterpillar"].isChecked():
            made += model_caterpillars(self.page, targets, dups)
        if self.ann_boxes["SWModelItemsEndTreatment"].isChecked():
            made += model_end_treatments(self.page, targets, dups)
        if self.ref_boxes["SWModelItemsCurves"].isChecked():
            model_curves(self.page, targets, "Curves")
        if self.ref_boxes["SWModelItemsSurfaces"].isChecked():
            model_curves(self.page, targets, "Surfaces")
        part_styled(made)
        self.doc.recompute()
        return made


def _model_doc(dim):
    """The part (or assembly) document behind a dimension's view."""
    refs = getattr(dim, "References2D", None) or []
    view = refs[0][0] if refs else None
    for s in _fw_xs(view) + list(getattr(view, "Source", []) or []):
        if s is not None and s.Document is not dim.Document:
            return s.Document
        if s is not None:
            return s.Document
    return None


def _places(n):
    return "None" if n <= 0 else "." + "123456"[:min(n, 6)]


def part_styled(made):
    """SolidWorks: model dimensions brought into a drawing start from the part's dimension style (its Document
    Properties > Dimensions precision and dual display, features' docstyle), when the part has one set."""
    try:
        from . import docstyle, drawdimpm
    except Exception:
        return 0
    n = 0
    for dim in made:
        if getattr(dim, "TypeId", "") != "TechDraw::DrawViewDimension":
            continue
        doc = _model_doc(dim)
        if doc is None or not any(docstyle._is_set(doc, "Dimensions", t) for t in
                                  ("Primary precision", "Dual dimensions display", "Dual precision")):
            continue
        st = docstyle.part_style(doc)
        opts = drawdimpm.options_of(dim)
        if not opts and (float(getattr(dim, "OverTolerance", 0) or 0) or float(getattr(dim, "UnderTolerance", 0) or 0)):
            continue                      # a toleranced model dimension keeps what it came with
        opts.update(precision=_places(st["precision"]), dual=st["dual"], dual_precision=_places(st["dual_precision"]),
                    dual_place="Below" if st["dual_position"] in ("Bottom", "Below") else "To right")
        try:
            drawdimpm.apply(dim, **opts)
            n += 1
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: part dimension style: %s\n" % error)
    return n


# --------------------------------------------------------------------------- Hole Callout
def shown_shape(o):
    """o's shape where a view shows it, in the document's coordinates.

    o.Shape is in the coordinates of the body or the group o stands in. TechDraw puts their placements on it too,
    but shows a link, a group or an assembly at its own placement only (_above)."""
    shape = o.Shape
    above = _above(o)
    if above.isIdentity(1e-12):
        return shape
    shape = shape.copy()
    shape.Placement = above.multiply(shape.Placement)
    return shape


def _above(o):
    """The placement of what o stands in (a body, groups), in the document, as far as TechDraw puts it on o's shape: a
    link and a group (App::Part, assembly) in another group are shown without the other one's."""
    from . import holespec
    from . import drawviewbodies
    if o.hasExtension("App::LinkBaseExtension") or \
            o.hasExtension("App::GeoFeatureGroupExtension") and not o.isDerivedFrom("Part::BodyBase"):
        return App.Placement()
    return holespec._plane(drawviewbodies.whole(o)).multiply(o.Placement.inverse())


MIDDLES = {}                    # {view: its _shown_centre} while drawthreadfollow draws many threads in it


def _shown_centre(view):
    """The model point at the middle of the view, in the document's coordinates.

    Not view.getGeometricCenter(): that is a new, looser box, 0.002 mm beside the one the view was drawn with on
    some parts, which is enough to miss a hole."""
    if view in MIDDLES:
        return MIDDLES[view]
    own = DV.own_middle(view, _shown_centre)
    if own is not None:
        return own
    sources = [o for o in DV.source_shapes(view) if hasattr(o, "Shape")]
    if all(_above(o).isIdentity(1e-12) for o in sources):
        return DV.model_centre(view)
    shapes = [shown_shape(o) for o in sources]
    if view.TypeId == "TechDraw::DrawViewSection":
        kept = DV._section_kept(view, shapes)       # FreeCAD before 26.3 centres a section on the half it keeps
        shapes = shapes if kept is None else [kept]
    return DV._tight_centre(view, shapes)


def _turned(view, p, way=1):
    """A point of the view as it shows once the view is turned on the sheet (Rotate View); way=-1: back again.
    FreeCAD gives a turned view's edges as they show, but takes cosmetic lines as they lie before the turn."""
    a = math.radians(float(getattr(view, "Rotation", 0.0) or 0.0)) * way
    c, s = math.cos(a), math.sin(a)
    return V(p.x * c - p.y * s, p.x * s + p.y * c, 0)


def _as_parent(view, p, way=1):
    """p (view geometry) as the view that detail view view is of is turned; any other view: p. way=-1: back again."""
    return _turned(view.BaseView, p, way) if view.TypeId == "TechDraw::DrawViewDetail" else p


def shown_turn(view):
    """How far a view's lines are turned on the sheet, in degrees: a detail view's also as the view it is of."""
    turn = float(getattr(view, "Rotation", 0.0) or 0.0)
    return turn + float(view.BaseView.Rotation) if view.TypeId == "TechDraw::DrawViewDetail" else turn


def turned_frame(view, turn):
    """drawings.view_frame of a view turned on the sheet by turn degrees: (direction to the viewer, sheet right, sheet up)."""
    d, x, y = D.view_frame(view)
    c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    return d, x * c - y * s, x * s + y * c


def shown_frame(view):
    """(direction to the viewer, sheet right, sheet up) of a part view in the document, its turn on the sheet
    included: the point behind an edge's centre g is _shown_centre(view) + right * g.x + up * g.y."""
    return turned_frame(view, shown_turn(view))


def shown_point(view, p, middle=None):
    """A point of the document -> view geometry as the view's edges have it (unscaled, centred, turned with the
    view). middle: _shown_centre(view), when known."""
    q = view.projectPoint(p) - view.projectPoint(_shown_centre(view) if middle is None else middle)
    return _turned(view, _as_parent(view, q))


def shown_sheet(view, p):
    """A point of the document -> sheet point."""
    x0, y0 = D.view_position(view)
    k = DV.view_scale(view)
    g = shown_point(view, p)
    return (x0 + g.x * k, y0 + g.y * k)


def _shown_bodies(source, view=None):
    """{body: the placements source shows it at}, as _shown_parts. A part that a hole of its assembly cuts too."""
    return _shown_parts(source, view, True)[0]


def _shown_parts(source, view=None, as_parts=False):
    """(bodies, cut, assemblies) a group, a link or an assembly (its view model too) shows, each {object: the
    placements it stands at} (none: it is hidden). A component stands where its link is, not where the body stands in
    its own file. cut: the components that a hole of their assembly cuts (as_parts: they count as their part's body).
    view: the view of the assembly; it can hide some of the components and show others where an exploded view has them."""
    from . import asmdrawing, asmfeature
    bodies, cut, assemblies = {}, {}, {}

    def stands(found, o, at, shown):
        found.setdefault(o, []).extend([at] if shown else [])

    def inside(o, base, shown):
        if o.TypeId == "PartDesign::Body":
            return stands(bodies, o, base, shown)
        assembly = o.TypeId.startswith("Assembly::")
        if assembly:
            stands(assemblies, getattr(o, "LinkedObject", None) or o, base, shown)
        for child in getattr(o, "Group", None) or ():
            if hasattr(child, "Placement"):
                walk(child, base, shown and (not assembly or child.Visibility))
        return None

    def walk(o, above, shown=True):
        base = above.multiply(o.Placement)
        if not o.hasExtension("App::LinkBaseExtension"):
            return inside(o, base, shown)
        target = o.getLinkedObject(True)
        if target is None or target is o or not hasattr(target, "Placement"):
            return None
        copies = [base]
        if getattr(o, "ElementCount", 0):
            copies = [base.multiply(p) for p in (list(getattr(o, "PlacementList", None) or [])
                                                 or [e.Placement for e in getattr(o, "ElementList", None) or []])]
        for at in copies:
            if not asmfeature.is_body(target):
                inside(target, at.multiply(target.Placement) if getattr(o, "LinkTransform", False) else at, shown)
            elif as_parts:
                inside(asmfeature.source(target), at, shown)
            else:
                stands(cut, o, at, shown)
        return None

    try:
        model = source if asmdrawing.is_model(source) else asmdrawing.model_of(view) if view is not None else None
        top = asmdrawing.assembly_of_model(model) if source is model else source
        if model is not None and top is not None and top is asmdrawing.assembly_of_model(model):
            base = _above(top).multiply(top.Placement)
            for comp, move in asmdrawing.moves(model).items():
                at = base if move is None else move.multiply(base)
                walk(comp, at, move is not None)
                if move is not None and not any(at.isSame(p, 1e-7) for p in assemblies.get(top, ())):
                    stands(assemblies, top, at, True)
        elif top is not None:
            walk(top, App.Placement() if top.hasExtension("App::LinkBaseExtension") else _above(top))
    except Exception as _fw_err:
        _fw_log("drawannot.py:shown_parts", _fw_err)
    return bodies, cut, assemblies


def _hole_features(view):
    """(source, feature, placements) of the material represented by the view, starting at its tip. placements: where
    the view shows the feature's body, in the document (a body can stand in an assembly more than once).

    Two bodies can have identical rims at the origin but different depths.
    The document's first matching feature need not even be on this sheet.
    """
    from . import drawviewbodies, holespec
    seen = set()
    for source in DV.source_shapes(view):
        if source.TypeId.startswith("PartDesign::"):
            body = drawviewbodies.whole(source) if source.TypeId == "PartDesign::Body" else source.getParentGeoFeatureGroup()
            at = [holespec._plane(body) if body is not None else App.Placement()]
            obj = source.Tip if source.TypeId == "PartDesign::Body" else source
            while obj is not None and obj not in seen:
                seen.add(obj)
                yield source, obj, at
                obj = getattr(obj, "BaseFeature", None)
        else:
            # A Boolean, group, link or compound can contain several bodies.
            bodies = _shown_bodies(source, view)
            for obj in (source, *getattr(source, "OutListRecursive", ())):
                if obj not in seen:
                    seen.add(obj)
                    if not obj.TypeId.startswith("PartDesign::"):
                        yield source, obj, []
                        continue
                    body = obj.getParentGeoFeatureGroup()
                    yield source, obj, bodies[body] if body in bodies else [
                        holespec._plane(body) if body is not None else App.Placement()]


def _hole_axis(view, centre):
    d, x, y = shown_frame(view)
    return _shown_centre(view) + x * centre.x + y * centre.y, d


def _in_body(frame, at, way):
    """A line of the document in the coordinates of the body that stands at frame."""
    back = frame.inverse()
    return back.multVec(at), back.Rotation.multVec(way)


def _hole_tool(obj):
    """What the hole obj cuts, in its body's coordinates."""
    tool = obj.AddSubShape
    # AddSubShape is in the feature's own coordinates, and a Hole takes its base feature's placement:
    # a body that starts on the Front or the Right Plane is turned.
    if not obj.Placement.isIdentity():
        tool = tool.copy()
        tool.transformShape(obj.Placement.toMatrix())
    return tool


def _bores(tool):
    """(radii, a point of the axis, the axis, a cone?) of the round walls of what a hole cuts."""
    found = []
    for f in tool.Faces:
        s = f.Surface
        kind = type(s).__name__
        if kind == "Cylinder":
            found.append(((s.Radius,), s.Center, D._unit(s.Axis), False))
        elif kind == "Cone":
            radii = tuple(e.Curve.Radius for e in f.Edges if type(e.Curve).__name__ == "Circle")
            found.append((radii, s.Apex, D._unit(s.Axis), True))
    return found


def _bore_on(bores, at, way, radius, cones=True):
    """True when one of the _bores is a cylinder of that radius on the line through at along way (or a cone with an
    end of that radius: a tapered tap's circle in the view is one end of its cone)."""
    for radii, centre, ax, cone in bores:
        if cone and not cones or not any(abs(r - radius) < 1e-4 for r in radii):
            continue
        off = (centre - at) - ax * (centre - at).dot(ax)
        if abs(abs(ax.dot(way)) - 1) < 1e-4 and off.Length < 1e-3:
            return True
    return False


def _holes(view):
    """(hole, the placements the view shows its body at, [(the matrix back from there to the hole, its _bores)]) of the Hole
    Wizard's and PartDesign's holes, each with its copies: SolidWorks calls them out with it, "2X"."""
    from . import patterns
    for source, o, frames in _hole_features(view):
        # PartDesign Holes, and the Hole Wizard's own features (slots, legacy holes) that keep its choices
        if o.TypeId != "PartDesign::Hole" and not getattr(o, "HoleWizardSpec", ""):
            continue
        yield o, frames, _hole_copies(source, o, patterns)


def _hole_copies(source, hole, patterns):
    """[(the matrix back to the hole, its _bores in its own place)] of a hole and its copies that are in source."""
    from . import drawviewbodies
    out, unknown = [], []
    try:
        tool = _hole_tool(hole)
        out.append((App.Matrix(), _bores(drawviewbodies.cut_in(source, tool))))
        for move in patterns.copies_of(hole, unknown):
            bores, back = out[0][1], move.inverse()
            if isinstance(source, drawviewbodies.Shown):        # only some of the bodies: is this copy in one of them?
                bores = _bores(drawviewbodies.cut_in(source, tool.transformed(move)))
                bores = [(radii, back.multVec(at), _way(back, ax), cone) for radii, at, ax, cone in bores]
            out.append((back, bores))
        for f in unknown:                                       # by the faces of this hole's sizes that the pattern made
            sizes = {round(r, 4) for radii, _at, _ax, _cone in out[0][1] for r in radii}
            made = _bores(drawviewbodies.cut_in(source, _pattern_new_faces(f)))
            out.append((App.Matrix(), [bore for bore in made if sizes.issuperset(round(r, 4) for r in bore[0])]))
    except Exception as _fw_err:
        _fw_log("drawannot.py:hole copies", _fw_err)
    return out


def _way(matrix, way):
    return matrix.multVec(way) - matrix.multVec(App.Vector())


def _hole_on(view, at, way, radius, cones=True, holes=None):
    """(hole, the line in its body's coordinates, for a copy where it is on the hole itself) of the hole of that radius on a
    line of the document, else None. holes: the view's _holes, when they are known."""
    for hole, frames, copies in _holes(view) if holes is None else holes:
        for frame in frames:
            at0, way0 = _in_body(frame, at, way)
            for back, bores in copies:
                line = back.multVec(at0), _way(back, way0)
                if _bore_on(bores, *line, radius, cones):
                    return hole, line
    return None


def _hole_behind(view, centre, radius):
    """_hole_on for a circle of the view."""
    return _hole_on(view, *_hole_axis(view, centre), radius)


def wizard_hole(view, centre, radius):
    """The PartDesign::Hole behind a view circle: its own cut (AddSubShape) has a cylinder of that radius on
    the circle's axis."""
    hit = _hole_behind(view, centre, radius)
    return hit[0] if hit else None


def _pattern_new_faces(o):
    """The faces a pattern feature made (in its shape, not in its base feature's): its hole copies."""
    base = getattr(o, "BaseFeature", None)
    old = [f for f in base.Shape.Faces] if base is not None else []
    new = [f for f in o.Shape.Faces if not any(f.isSame(g) or (abs(f.Area - g.Area) < 1e-6 and
                                                              (f.CenterOfMass - g.CenterOfMass).Length < 1e-6)
                                               for g in old)]
    import Part
    return Part.Compound(new)        # body coordinates


def hole_count(hole, spots):
    """How many holes the part has from hole: at spots (its positions, in the body's coordinates) and where patterns and
    mirrors, FreeCAD's and FreeWorks' own, copy them. Two at one place are one: a hole can lie on the mirror plane. One that
    hangs beside the part, or that a later cut took away, doesn't count."""
    from . import holesthere, patterns
    moves, unknown = [], []
    try:
        moves = patterns.copies_of(hole, unknown) if hasattr(hole, "TypeId") else []
    except Exception as _fw_err:
        _fw_log("drawannot.py:hole count", _fw_err)
    # the shift keeps round numbers off the edge between two roundings
    pairs = [(move, p) for move in [App.Matrix()] + moves for p in spots]
    try:
        if pairs:
            pairs = holesthere.places(hole, _hole_tool(hole), spots, [App.Matrix()] + moves)
    except Exception as _fw_err:
        _fw_log("drawannot.py:holes there", _fw_err)
    places = {tuple(round(x + 0.00012345, 3) for x in move.multVec(p)) for move, p in pairs}
    n = len(places) or 1 + len(moves)
    for f in unknown:
        n += max(1, len(spots)) * (max(1, int(getattr(f, "Occurrences", 1))) * max(1, int(getattr(f, "Occurrences2", 1) or 1)) - 1
                                   - len(getattr(f, "SuppressedIndices", ())))
    return n


def _drawing_factor(doc):
    """Millimetres per drawing unit. Projected radii are already independent of sheet scale."""
    from . import drawdocprops
    return {"mm": 1., "cm": 10., "m": 1000., "in": 25.4}[drawdocprops.units(doc)]


def _wizard_position(hole, line):
    """The number of the hole's position on a line in its body's coordinates (0 unless its positions have depths of
    their own)."""
    from . import holespec
    return holespec.position_at(hole, *line) if holespec.own_depths(hole) else 0


def _wizard_text(hole, view, digits, at=0):
    from . import holespec
    # Keep the model-space interface for callers such as older tables.
    options = {} if digits is None else dict(factor=_drawing_factor(view.Document), digits=digits)
    return (holespec.callout_text(hole, at=at, **options) or thread_callout(hole, **options)
            or legacy_callout(hole, **options))


def wizard_callout(view, centre, radius, digits=None, *, measurements=None):
    """The Hole Wizard's own callout ("4X ⌀6.60 THRU ALL", "⌴ ⌀11.00 ↧ 6.40", "M6x1 - 6H ↧ 12.00") from
    features' holespec, as dimension text; None for a hole the Hole Wizard did not make."""
    try:
        hit = measurements.behind(centre, radius) if measurements is not None else _hole_behind(view, centre, radius)
        if hit is None:         # extapps109: a hole an assembly feature made (Hole Wizard, Simple Hole, Hole Series)
            from . import asmholecallout
            if measurements is not None:
                return asmholecallout.callout(view, *measurements.line(centre), radius, digits, measurements.made())
            return asmholecallout.callout(view, *_hole_axis(view, centre), radius, digits)
        hole, line = hit
        if measurements is not None:
            return measurements.note(hole, digits, _wizard_position(hole, line))
        text = _wizard_text(hole, view, digits, _wizard_position(hole, line))
    except Exception as _fw_err:
        _fw_log("drawannot.py:wizard_callout", _fw_err)
        return None
    return text.replace("%", "%%") if text else None


def thread_callout(hole, *, factor=1., digits=2):
    """A PartDesign::Hole made outside the Hole Wizard, called out as SolidWorks does: the drill line
    "⌀5.00 THRU ALL" (or "↧ 12.00"), a thread "M6x1.0 - 6H THRU ALL", a counterbore "⌴ ⌀11.00 ↧ 6.40" or a
    countersink "⌵ ⌀12.00 X 90°". None for a plain hole (the model's own depth then)."""
    if getattr(hole, "TypeId", "") != "PartDesign::Hole":
        return None
    cut = str(getattr(hole, "HoleCutType", "None") or "None")
    if not getattr(hole, "Threaded", False) and cut == "None":
        return None
    val = lambda prop, f=0.0: float(getattr(getattr(hole, prop, f), "Value", getattr(hole, prop, f)))
    through = str(getattr(hole, "DepthType", "")).replace(" ", "").lower() == "throughall"
    from . import pmlength
    fmt = lambda v: pmlength._shown(v / factor, digits, converted=factor != 1.)
    first = "⌀%s %s" % (fmt(val("Diameter")), "THRU ALL" if through else "↧ %s" % fmt(val("Depth")))
    lines = [first]
    if getattr(hole, "Threaded", False):
        size = str(getattr(hole, "ThreadSize", "")).strip()
        if size and size.lower() != "none":
            cls = str(getattr(hole, "ThreadClass", "") or "").strip()
            tdepth = val("ThreadDepth", val("Depth"))
            full = str(getattr(hole, "ThreadDepthType", "")).lower() in ("hole depth", "")
            second = size + (" - " + cls if cls and cls.lower() != "none" else "")
            second += " THRU ALL" if through and full else " ↧ %s" % (fmt(val("Depth")) if full else fmt(tdepth))
            lines.append(second)
    if cut in ("Counterbore", "Counterdrill"):
        lines.append("⌴ ⌀%s ↧ %s" % (fmt(val("HoleCutDiameter")), fmt(val("HoleCutDepth"))))
    elif cut == "Countersink":
        lines.append("⌵ ⌀%s X %g°" % (fmt(val("HoleCutDiameter")), val("HoleCutCountersinkAngle", 90.0)))
    if len(lines) == 1 and cut == "None":
        return None
    try:
        from . import holespec
        count = holespec.instances(hole)
    except Exception:
        count = 1
    if count > 1:
        lines[0] = "%dX %s" % (count, lines[0])
    return "\n".join(lines)


def legacy_callout(hole, *, factor=1., digits=2):
    """A Legacy Hole's callout, as the Hole Wizard writes the others: "⌀10.00 ↧ 20.00" or "⌀10.00 THRU ALL",
    and the counterbore / countersink line under it."""
    if not hasattr(hole, "Diameter") or not hasattr(hole, "HoleType"):
        return None
    val = lambda prop: float(getattr(getattr(hole, prop), "Value", getattr(hole, prop)))
    from . import pmlength
    fmt = lambda v: pmlength._shown(v / factor, digits, converted=factor != 1.)
    first = "⌀%s %s" % (fmt(val("Diameter")), "THRU ALL" if getattr(hole, "ThroughAll", False)
                          else "↧ %s" % fmt(val("Depth")))
    lines = [first]
    kind = str(hole.HoleType)
    if kind in ("Counterbored", "Counterdrilled", "Counterbore"):
        lines.append("⌴ ⌀%s ↧ %s" % (fmt(val("HeadDiameter")), fmt(val("HeadDepth"))))
    elif kind in ("Countersunk", "Countersink"):
        lines.append("⌵ ⌀%s X %g°" % (fmt(val("HeadDiameter")), val("HeadAngle")))
    elif kind == "Tapered" and hasattr(hole, "TaperAngle"):
        lines[0] += " TAPER %g°" % val("TaperAngle")
    try:
        from . import holespec
        count = holespec.instances(hole)
    except Exception:
        count = 1
    if count > 1:
        lines[0] = "%dX %s" % (count, lines[0])
    return "\n".join(lines)


def hole_text(view, centre, radius, digits=None, *, measurements=None):
    """THRU or the depth of the hole behind a view circle (from the model's cylinder faces); a Hole Wizard
    hole's own callout first (Document Properties > Dimensions > Hole Callout: Use per standard; Show hole depth)."""
    doc = view.Document
    depth = bool(_doc_row(doc, "Hole Callout", "Show hole depth", True))
    wiz = None
    if _doc_row(doc, "Hole Callout", "Use per standard", True):
        wiz = wizard_callout(view, centre, radius, digits, measurements=measurements)
    if wiz:
        return wiz if depth else _no_depth(wiz)
    text = _hole_text(view, centre, radius, digits, measurements)
    return text if depth else _no_depth(text)


def _no_depth(text):
    """A callout without its depths (Show hole depth off): every "↧ value" left out."""
    # A depth tolerance must disappear with its nominal value. Leave
    # the comma and the angle of a following taper untouched.
    depth = r"\s*↧\s*[^,\s]+(?:\s+(?:±[0-9.]+|\+[0-9.]+/-[0-9.]+|MIN\b|MAX\b))?"
    lines = [re.sub(depth, "", ln).rstrip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln.strip())


class HoleMeasurements:
    """The geometry for one synchronous table read. Never retain shapes between updates."""

    def __init__(self, view):
        self.view = view
        self.faces = None
        self.origin = None
        self.holes = None
        self.spans = {}
        self.lengths = {}
        self.owners = {}
        self.notes = {}
        self.assembly = None

    def line(self, centre):
        """(point, direction) of the hole behind a circle of the view, in the document's coordinates."""
        return self._point(centre), self.d

    def made(self):
        """The holes that assemblies in the view make (asmholecallout.Holes)."""
        if self.assembly is None:
            from . import asmholecallout
            self.assembly = asmholecallout.Holes(self.view)
        return self.assembly

    def behind(self, centre, radius):
        key = (centre.x, centre.y, radius)
        if key not in self.owners:
            if self.holes is None:
                self.holes = list(_holes(self.view))
            self.owners[key] = _hole_on(self.view, self._point(centre), self.d, radius, holes=self.holes)
        return self.owners[key]

    def _point(self, centre):
        if self.origin is None:
            self.d, self.x, self.y = shown_frame(self.view)
            self.origin = _shown_centre(self.view)
        from . import breakkeep
        centre = breakkeep.whole(self.view, centre)
        return self.origin + self.x * centre.x + self.y * centre.y

    def owner(self, centre, radius):
        hit = self.behind(centre, radius)
        return hit[0] if hit else None

    def note(self, hole, digits, at=0):
        key = (hole, digits, at)
        if key not in self.notes:
            text = _wizard_text(hole, self.view, digits, at)
            self.notes[key] = text.replace("%", "%%") if text else None
        return self.notes[key]

    def _collect(self):
        self.faces = []
        for idx, obj in enumerate(DV.source_shapes(self.view)):
            try:
                shape = shown_shape(obj)
            except Exception:
                continue
            for f in shape.Faces:
                s = f.Surface
                if type(s).__name__ == "Cylinder":
                    ax = D._unit(s.Axis)
                    if abs(abs(ax.dot(self.d)) - 1) <= 1e-4:
                        self.faces.append((idx, shape, f, s, ax))

    def measure(self, centre, radius):
        key = (centre.x, centre.y, radius)
        if key in self.lengths:
            return self.lengths[key]
        c3 = self._point(centre)
        if self.faces is None:
            self._collect()
        best = None
        for idx, shape, f, s, ax in self.faces:
            if abs(s.Radius - radius) > 1e-4:
                continue
            off = (s.Center - c3) - ax * (s.Center - c3).dot(ax)
            if off.Length > 1e-3 or not _is_hole(f):
                continue
            ts = [ax.dot(v.Point) for v in f.Vertexes] or [0.0]
            length = max(ts) - min(ts)
            axis = (idx, ax.x, ax.y, ax.z)
            if axis not in self.spans:
                self.spans[axis] = [ax.dot(v.Point) for v in shape.Vertexes]
            span = self.spans[axis]
            through = length >= (max(span) - min(span)) - 1e-4
            if not through:
                # THRU: both ends of the hole open to air (a hole through a base under a taller boss). A drilled
                # hole's cone point is air too: the axis is looked along past it, 1.5 radii from each end
                base = s.Center - ax * s.Center.dot(ax)
                steps = [0.05] + [s.Radius * k / 4.0 for k in range(1, 7)]
                try:
                    ends = [base + ax * (min(ts) - e) for e in steps] + [base + ax * (max(ts) + e) for e in steps]
                    through = not any(shape.isInside(p, 1e-6, True) for p in ends)
                except Exception:
                    pass
            best = (through, length)
        self.lengths[key] = best
        return best


def _hole_text(view, centre, radius, digits=None, measurements=None):
    best = (measurements or HoleMeasurements(view)).measure(centre, radius)
    if best is None:
        return "⌀%.2w"
    through, length = best
    if through:
        return "⌀%.2w THRU"
    if digits is None:  # existing geometry API returns millimetres
        return "⌀%%.2w ↧ %g" % round(length, 4)
    return "⌀%.2w ↧ " + _depth_display(view, length, digits)


def _depth_display(view, length, digits):
    from . import pmlength
    factor = _drawing_factor(view.Document) if view is not None else 1.
    return pmlength._shown(length / factor, digits, converted=factor != 1.)


class SideHole:
    """A hole seen from its side (a section or side view, SolidWorks 2020: hole callouts in section views): the
    model's cylinder face behind two parallel silhouette lines of the view."""

    def __init__(self, face, shape, radius, edges):
        self.face, self.shape, self.radius, self.edges = face, shape, radius, edges

    def text(self, digits=2, view=None):
        # SolidWorks calls out a Hole Wizard hole in a section view as in the top view (its whole callout)
        wiz = self.wizard_text(view, digits) if view is not None else None
        if wiz:
            return wiz
        ax = D._unit(self.face.Surface.Axis)
        ts = [ax.dot(v.Point) for v in self.face.Vertexes] or [0.0]
        length = max(ts) - min(ts)
        span = [ax.dot(v.Point) for v in self.shape.Vertexes] or [0.0]
        w = "%%.%dw" % digits
        through = length >= (max(span) - min(span)) - 1e-4
        if not through:
            # THRU when both ends open to air: a drill under a counterbore / countersink is shorter than the part
            c = self.face.Surface.Center
            base = c - ax * c.dot(ax)
            steps = [0.05] + [self.radius * k / 4.0 for k in range(1, 7)]
            try:
                ends = [base + ax * (min(ts) - e) for e in steps] + [base + ax * (max(ts) + e) for e in steps]
                through = not any(self.shape.isInside(p, 1e-6, True) for p in ends)
            except Exception:
                pass
        if through:
            return "⌀%s THRU" % w
        return "⌀%s ↧ %s" % (w, _depth_display(view, length, digits))

    def wizard_text(self, view, digits=None):
        """The Hole Wizard callout of the hole this side face belongs to (its cut has a cylinder of the same
        radius on the same axis line), else None."""
        s0 = self.face.Surface
        at, way = s0.Center, D._unit(s0.Axis)
        hit = _hole_on(view, at, way, self.radius, cones=False)
        text = None
        if hit is not None:
            try:
                text = _wizard_text(hit[0], view, digits, _wizard_position(*hit))
            except Exception as _fw_err:
                _fw_log("drawannot.py:side_text", _fw_err)
        else:
            from . import asmholecallout
            for more in (*SIDE_CALLOUTS, asmholecallout.callout):
                text = text or more(view, at, way, self.radius, digits)
        return text.replace("%", "%%") if text else None


SIDE_CALLOUTS = []      # f(view, point, direction, radius, digits) -> text: other hole features' own callouts


def _is_hole(face):
    """A cylinder face that bounds a hole (its normal points to its axis), not a boss or a shaft."""
    try:
        u0, u1, v0, v1 = face.ParameterRange
        u, v = (u0 + u1) / 2, (v0 + v1) / 2
        pt, n = face.valueAt(u, v), face.normalAt(u, v)
        s = face.Surface
        ax = D._unit(s.Axis)
        rad = (pt - s.Center) - ax * (pt - s.Center).dot(ax)
        return n.dot(rad) < 0
    except Exception:
        return False


def side_hole_at(view, g, tol):
    """The hole whose side silhouette line is at geometry point g (within tol): a SideHole with the two lines'
    edge indices, else None. The hole's axis lies in the view plane; its two lines are parallel to the axis and
    one diameter apart. Lines of two holes can be that far apart too: a hole midway between the lines comes first
    (a section's centre may differ from the model's, so the spacing alone does when none is there)."""
    hit = line_at(view, g, tol)
    if hit is None:
        return None
    i, a, b = hit
    d, x, y = shown_frame(view)
    ux, uy = b.x - a.x, b.y - a.y
    L = math.hypot(ux, uy) or 1.0
    ux, uy = ux / L, uy / L
    lines = []
    for j, e in edges(view):
        if j == i or type(e.Curve).__name__ not in ("Line", "LineSegment") or len(e.Vertexes) < 2:
            continue
        p, q = e.Vertexes[0].Point, e.Vertexes[-1].Point
        vx, vy = q.x - p.x, q.y - p.y
        lv = math.hypot(vx, vy) or 1.0
        if abs(vx / lv * uy - vy / lv * ux) > 1e-3:
            continue                                   # not parallel
        gap = (p.x - a.x) * uy - (p.y - a.y) * ux
        t = sorted(((p.x - a.x) * ux + (p.y - a.y) * uy, (q.x - a.x) * ux + (q.y - a.y) * uy))
        if t[1] < -1e-6 or t[0] > L + 1e-6:
            continue                                   # side by side lines only
        lines.append((gap, j, lv))
    from . import drawviews as DV_
    try:
        k = float(DV_.view_scale(view)) or 1.0
    except Exception:
        k = 1.0
    try:
        middle = _shown_centre(view)
    except Exception as _fw_err:
        _fw_log("drawannot.py:side_middle", _fw_err)
        middle = None
    best = None
    for o in DV.source_shapes(view):
        try:
            shape = shown_shape(o)
        except Exception:
            continue
        for f in shape.Faces:
            srf = f.Surface
            if type(srf).__name__ != "Cylinder" or not _is_hole(f):
                continue
            ax = D._unit(srf.Axis)
            if abs(ax.dot(d)) > 1e-3:
                continue
            avx, avy = ax.dot(x), ax.dot(y)
            n = math.hypot(avx, avy) or 1.0
            if abs(ux * avy / n - uy * avx / n) > 1e-3:
                continue                               # not along the hole's axis
            ts = [ax.dot(v.Point) for v in f.Vertexes] or [0.0]
            room = (max(ts) - min(ts)) * k + max(tol, 1e-3)    # a hole's side lines are no longer than the hole
            if L > room:
                continue                               # (the outline of the part beside a hole is not one)
            aside = None                               # how far the hole's axis is from the picked line
            if middle is not None:
                at = shown_point(view, srf.Center, middle) * k
                aside = (at.x - a.x) * uy - (at.y - a.y) * ux
            for gap, j, lj in lines:
                err = abs(abs(gap) - 2 * srf.Radius * k)     # the view's lines are drawn at its scale
                if lj > room:
                    continue
                away = aside is None or abs(aside - gap / 2) > max(0.01, srf.Radius * k * 1e-2)
                if err < max(1e-3, srf.Radius * k * 1e-3) and (best is None or (away, err) < best[0]):
                    best = ((away, err), SideHole(f, shape, srf.Radius, (i, j)))
    return best[1] if best else None


TOLERANCE_TYPES = ("None", "Basic", "Bilateral", "Symmetric")
PRECISIONS = (".1", ".12", ".123", ".1234")


def apply_tolerance(dim, kind, upper=0.0, lower=0.0):
    """SolidWorks' Tolerance/Precision on a TechDraw dimension."""
    if "SWTolerance" not in dim.PropertiesList:
        dim.addProperty("App::PropertyString", "SWTolerance", "FreeCAD", "tolerance type")
    dim.SWTolerance = kind
    try:
        dim.TheoreticalExact = kind == "Basic"
        if kind == "Symmetric":
            dim.EqualTolerance = True
            dim.OverTolerance = abs(upper)
        elif kind == "Bilateral":
            dim.EqualTolerance = False
            dim.OverTolerance = upper
            dim.UnderTolerance = lower
        else:
            dim.EqualTolerance = True
            dim.OverTolerance = 0.0
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: tolerance: %s\n" % error)


def callout_text(view, centre, radius, digits=2, count=False):
    """A hole callout's text: the hole's own (hole_text) at digits decimals, "nX" in front for count."""
    measurements = HoleMeasurements(view)
    own = hole_text(view, centre, radius, digits, measurements=measurements)
    text = own.replace("%.2w", "%%.%dw" % digits)
    if "%.2w" in own:
        # a plain hole's depth at the callout's precision, as its diameter (SolidWorks: "⌀8.00 ↧ 10.00")
        text = re.sub(r"↧ (\d+(?:\.\d+)?)", lambda m: "↧ %.*f" % (digits, float(m.group(1))), text)
    if not count:
        return re.sub(r"^\d+X ", "", text)  # Wizard notes already include the pattern size
    if not re.match(r"\d+X ", text):
        same, once = [], set()
        for i, cc, rr in circles(view):
            if abs(rr - radius) < 1e-6 and not any((cc - q).Length < 1e-6 for q in same):
                # the same hole only: a counterbore's or a countersink's drill circle is not one of them
                if (cc - centre).Length < 1e-6 or \
                        hole_text(view, cc, rr, digits, measurements=measurements) == own:
                    # one hole through parts that an exploded view moved apart is one hole
                    which = measurements.made().which(*measurements.line(cc), rr)
                    if which is None or which not in once:
                        same.append(cc)
                        once.add(which)
        if len(same) > 1:
            text = "%dX %s" % (len(same), text)
    return text


def slot_note(text):
    """Recognize the generated straight or arc slot size in drawings predating the flag."""
    return bool(re.match(r"^(?:\d+X )?\d+(?:\.\d+)? X R?\d+(?:\.\d+)?(?:, | ↧ | THRU|$)", text or ""))


def saved_slot(dim):
    return getattr(dim, "SWSlotCallout", False) or slot_note(getattr(dim, "SWCalloutAuto", ""))


def mark_callout(dim, digits=2, count=False):
    """Remembers how a callout's text was made, so it follows the hole (refresh_hole_callouts)."""
    if (saved_slot(dim) or slot_note(dim.FormatSpec)) and "SWSlotCallout" not in dim.PropertiesList:
        dim.addProperty("App::PropertyBool", "SWSlotCallout", "FreeCAD", "Slot callout")
        dim.setPropertyStatus("SWSlotCallout", "Hidden")
        dim.SWSlotCallout = True
    for name, kind, value in (("SWCalloutAuto", "App::PropertyString", dim.FormatSpec),
                              ("SWCalloutDigits", "App::PropertyInteger", int(digits)),
                              ("SWCalloutCount", "App::PropertyBool", bool(count))):
        if name not in dim.PropertiesList:
            dim.addProperty(kind, name, "FreeCAD", "hole callout text as made")
            dim.setPropertyStatus(name, "Hidden")
        setattr(dim, name, value)
    try:
        vo = dim.ViewObject
        if dim.Type == "Diameter" and vo is not None and "RenderingExtent" in vo.PropertiesList and \
                vo.RenderingExtent not in ("Confined", "Minimal"):
            vo.RenderingExtent = "Confined"     # a callout's leader ends at its arrow on the hole (SolidWorks), not
    except Exception as _fw_err:                # on to the centre (Reduced) or across to a second arrow (Normal)
        _fw_log("drawannot.py:mark_callout", _fw_err)


# SolidWorks' Callout Variables: names in the callout text that stand for the hole's values
CALLOUT_VARIABLES = (("<NUM_INST>", "Number of instances (nX)"), ("<MOD-DIAM>", "Diameter symbol"),
                     ("<HOLE-DIAM>", "Hole diameter"), ("<MOD-DEPTH>", "Depth symbol"),
                     ("<HOLE-DEPTH>", "Hole depth"), ("<THRU>", "THRU (a through hole)"),
                     ("<CBORE-DIAM>", "Counterbore diameter"), ("<CBORE-DEPTH>", "Counterbore depth"),
                     ("<CSK-DIAM>", "Countersink diameter"), ("<CSK-ANGLE>", "Countersink angle"),
                     ("<THREAD>", "Thread (M6x1 - 6H)"), ("<HOLE-TEXT>", "The whole callout as made"))
_VAR = re.compile(r"<(NUM_INST|MOD-DIAM|HOLE-DIAM|MOD-DEPTH|HOLE-DEPTH|THRU|CBORE-DIAM|CBORE-DEPTH|CSK-DIAM|CSK-ANGLE|"
                  r"THREAD|HOLE-TEXT)>")


# <THREAD> of a hole callout: metric with or without a pitch (M6, M6x1.0, M6x1.0 - 6H) and inch UN / pipe threads
# (1/4-20 UNC-2B, #10-24 UNC, 1/8-27 NPT). Was metric with a pitch only.
THREAD_RE = (r"(\bM[\d.]+(?:\s*[x×X]\s*[\d.]+)?(?:\s*-\s*\w+)?"
             r"|(?:#\d+|\b\d+(?: +\d+)?/\d+|\b\d+(?:\.\d+)?)\s*-\s*\d+(?:\.\d+)?\s*"
             r"(?:UN(?:EF|C|F|S|J|R)?|NPTF?|NPSM?|BSP[PT]?)(?:\s*-\s*\d[AB])?)")


def callout_values(view, centre, radius, digits=2, count=True, *, use_slots=False):
    """{variable: value} of the hole behind a view circle, for the callout variables."""
    text = (callout_text(view, centre, radius, digits, True, use_slots=True) if use_slots
            else callout_text(view, centre, radius, digits, True))
    plain = text.replace("%%", "%")
    lines = plain.split("\n")
    m = re.match(r"(\d+)X ", plain)
    vals = {"<NUM_INST>": m.group(1) + "X" if m else "", "<MOD-DIAM>": "⌀", "<MOD-DEPTH>": "",
            "<HOLE-DIAM>": "%%.%dw" % digits, "<THRU>": "THRU" if "THRU" in plain else "", "<HOLE-TEXT>": text}
    if not count:  # explicit <NUM_INST> remains available independently
        vals["<HOLE-TEXT>"] = re.sub(r"^\d+X ", "", text)
    first = re.sub(r"^\d+X ", "", lines[0])
    # An outer rim selection measures the head. Use the actual drill
    # number for a wizard variable, retaining %w on geometric callouts.
    drill = re.match(r"⌀\s*\[?([0-9.]+)", first)
    if drill:
        vals["<HOLE-DIAM>"] = drill.group(1)
    d = re.search(r"↧\s*([\d.]+)", first)
    vals["<HOLE-DEPTH>"] = d.group(1) if d else ""
    vals["<MOD-DEPTH>"] = "↧" if d else ""          # the depth symbol goes with a depth
    t = re.search(THREAD_RE, plain)
    vals["<THREAD>"] = t.group(1) if t else ""
    for ln in lines[1:]:
        cb = re.search(r"⌴\s*⌀\s*([\d.]+)(?:\s*↧\s*([\d.]+))?", ln)
        if cb:
            vals["<CBORE-DIAM>"], vals["<CBORE-DEPTH>"] = cb.group(1), cb.group(2) or ""
        cs = re.search(r"⌵\s*⌀\s*([\d.]+)(?:\s*X\s*([\d.]+°?))?", ln)
        if cs:
            vals["<CSK-DIAM>"], vals["<CSK-ANGLE>"] = cs.group(1), cs.group(2) or ""
    for k, _t in CALLOUT_VARIABLES:
        vals.setdefault(k, "")
    return vals


def expand_callout(fmt, vals):
    """A callout text with variables -> the dimension's text (a variable with no value leaves no gap)."""
    out = _VAR.sub(lambda m: vals.get(m.group(0), ""), fmt)
    out = "\n".join(re.sub(r"  +", " ", ln).strip() for ln in out.split("\n"))
    return "\n".join(ln for ln in out.split("\n") if ln)


def has_variables(text):
    return bool(_VAR.search(text or ""))


def set_callout_format(dim, fmt):
    """The callout's text with variables: it follows the hole with the text the user wrote round them."""
    if "SWCalloutFormat" not in dim.PropertiesList:
        dim.addProperty("App::PropertyString", "SWCalloutFormat", "FreeCAD", "hole callout text with variables")
        dim.setPropertyStatus("SWCalloutFormat", "Hidden")
    dim.SWCalloutFormat = fmt or ""
    _CALLOUT_SIG.pop((dim.Document.Name, dim.Name), None)


class CalloutVariablesDialog(QtWidgets.QDialog):
    """Callout Variables: the variables and the hole's values; a double-click (or Insert) puts one in the text."""
    ASK = []           # checks: the variable picked at once

    def __init__(self, vals=None, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("SWCalloutVariables")
        self.setWindowTitle("Callout Variables")
        lay = QtWidgets.QVBoxLayout(self)
        self.list = QtWidgets.QTreeWidget(self)
        self.list.setObjectName("SWCalloutVariablesList")
        self.list.setHeaderLabels(["Variable", "Description", "Value"])
        for k, t in CALLOUT_VARIABLES:
            v = (vals or {}).get(k, "")
            QtWidgets.QTreeWidgetItem(self.list, [k, t, v.replace("%.2w", "(value)") if "%" in v else v])
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        lay.addWidget(self.list)
        bb = QtWidgets.QDialogButtonBox(self)
        bb.addButton("Insert", QtWidgets.QDialogButtonBox.AcceptRole)
        bb.addButton(QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def picked(self):
        it = self.list.currentItem()
        return it.text(0) if it is not None else None

    @classmethod
    def pick(cls, vals=None):
        if cls.ASK:
            return cls.ASK.pop(0)
        dlg = cls(vals)
        return dlg.picked() if dlg.exec_() == QtWidgets.QDialog.Accepted else None


_CALLOUT_SIG = {}


def refresh_hole_callouts(doc):
    """SolidWorks: a placed hole callout follows its hole (M8 made M10 updates the callout). A callout whose text
    the user typed over is left alone. Returns the callouts changed."""
    from . import drawmaint
    settings = None
    changed = []
    for dim in doc.Objects:
        if not getattr(dim, "SWHoleCallout", False) or dim.TypeId != "TechDraw::DrawViewDimension":
            continue
        try:
            if "SWCalloutAuto" not in dim.PropertiesList:          # made before callouts followed their holes
                m = re.search(r"%\.(\d)w", dim.FormatSpec or "")
                mark_callout(dim, int(m.group(1)) if m else 2, bool(re.match(r"\d+X ", dim.FormatSpec or "")))
            fmt = getattr(dim, "SWCalloutFormat", "") or ""
            if dim.FormatSpec != dim.SWCalloutAuto:
                continue                   # typed over: left alone
            view, sub = dim.References2D[0][0], dim.References2D[0][1][0] if isinstance(
                dim.References2D[0][1], (list, tuple)) else dim.References2D[0][1]
            e = view.getEdgeByIndex(int(sub[4:]))
            cv = e.Curve
            if type(cv).__name__ != "Circle":
                continue
            shapes = []
            for o in DV.source_shapes(view):
                try:
                    shapes.append(o.Shape.hashCode())
                except Exception as _fw_err:
                    _fw_log("drawannot.py:2485", _fw_err)
            if settings is None:
                settings = (_drawing_factor(doc), _doc_row(doc, "Hole Callout", "Show hole depth", True),
                            _doc_row(doc, "Hole Callout", "Use per standard", True))
            sig = (round(cv.Radius, 6), round(cv.Center.x, 6), round(cv.Center.y, 6), tuple(shapes),
                   settings, dim.SWCalloutDigits, dim.SWCalloutCount, fmt, view.Name, sub)
            key = (doc.Name, dim.Name)
            if _CALLOUT_SIG.get(key) == sig:
                continue
            if not drawmaint.on_its_line(dim):
                _CALLOUT_SIG.pop(key, None)     # its hole is gone: it keeps its text. The one it is on by number is another hole
                continue
            _CALLOUT_SIG[key] = sig
            c0 = V(cv.Center.x, cv.Center.y, 0)
            opts = {"use_slots": True} if saved_slot(dim) else {}
            args = view, c0, cv.Radius, dim.SWCalloutDigits, dim.SWCalloutCount
            text = expand_callout(fmt, callout_values(*args, **opts)) if fmt else callout_text(*args, **opts)
            if text != dim.FormatSpec:
                set_text(dim, text)
                dim.SWCalloutAuto = text
                changed.append(dim)
        except Exception:
            continue
    if changed:
        doc.recompute()
    return changed


class HoleCalloutPanel(D._Panel):
    TITLE = "Hole Callout"
    LAYER = True
    PIXMAP = "TechDraw_Balloon"

    def build(self):
        from . import drawpmparts as PP
        self.say("Click the edge of a hole in a view, then click where the callout goes.")
        PP.style_group(self)        # SolidWorks' hole callout PM is its Dimension PM: Style at the top
        box, lay = D._group("Tolerance/Precision", self.form)
        grid = QtWidgets.QGridLayout()
        self.tol_type = QtWidgets.QComboBox(box)
        self.tol_type.setObjectName("SWHoleTolType")
        self.tol_type.addItems(TOLERANCE_TYPES)
        self.tol_max = QtWidgets.QDoubleSpinBox(box)
        self.tol_max.setObjectName("SWHoleTolMax")
        self.tol_min = QtWidgets.QDoubleSpinBox(box)
        self.tol_min.setObjectName("SWHoleTolMin")
        for w in (self.tol_max, self.tol_min):
            w.setDecimals(4)
            w.setRange(-1000, 1000)
            w.setSuffix("mm")
        self.tol_max.setValue(0.1)
        self.tol_min.setValue(-0.1)
        self.precision = QtWidgets.QComboBox(box)
        self.precision.setObjectName("SWHolePrecision")
        self.precision.addItems(PRECISIONS)
        self.precision.setCurrentText(_doc_row(self.doc, "Hole Callout", "Primary precision", ".12",
                                               "pm:Hole Callout:SWHolePrecision"))
        for n, (lab, w) in enumerate((("Tolerance:", self.tol_type), ("Maximum variation:", self.tol_max),
                                      ("Minimum variation:", self.tol_min), ("Precision:", self.precision))):
            grid.addWidget(QtWidgets.QLabel(lab, box), n, 0)
            grid.addWidget(w, n, 1)
        lay.addLayout(grid)
        self.lay.addWidget(box)
        box, lay = D._group("Dimension Text", self.form)
        self.count = QtWidgets.QCheckBox("Instance count (2X)", box)
        self.count.setObjectName("SWHoleCount")
        self.count.setChecked(True)
        lay.addWidget(self.count)
        # SolidWorks: the callout's text, editable (text typed over it no longer follows the hole)
        self.text = QtWidgets.QPlainTextEdit(box)
        self.text.setObjectName("SWHoleText")
        self.text.setMaximumHeight(56)
        self.text.setPlaceholderText("The callout text (after the first callout is placed)")
        self.text.hide()                    # shown once a callout is placed (a greyed box is a dead control)
        lay.addWidget(self.text)
        row = QtWidgets.QHBoxLayout()
        self.variables = QtWidgets.QPushButton("Callout variables...", box)
        self.variables.setObjectName("SWHoleVariables")
        self.variables.setToolTip("Insert a variable (the hole's diameter, depth, count...) into the callout text: "
                                  "text with variables follows the hole")
        self.variables.hide()
        self.variables.clicked.connect(self.insert_variable)
        row.addWidget(self.variables)
        self.text_apply = QtWidgets.QPushButton("Apply text", box)
        self.text_apply.setObjectName("SWHoleTextApply")
        self.text_apply.hide()
        self.text_apply.clicked.connect(self.retext)
        row.addWidget(self.text_apply)
        lay.addLayout(row)
        self.lay.addWidget(box)
        for w in (self.tol_type, self.precision):
            w.currentTextChanged.connect(self.restyle)
        for w in (self.tol_max, self.tol_min):
            w.valueChanged.connect(self.restyle)
        self.count.toggled.connect(self.restyle)
        self._tol_rows = {}
        for n, w in ((1, self.tol_max), (2, self.tol_min)):
            item = grid.itemAtPosition(n, 0)
            self._tol_rows[w] = item.widget() if item is not None else None
        self.tol_type.currentTextChanged.connect(self.tol_shown)
        self.tol_shown(self.tol_type.currentText())
        self.hole = None
        self.dims = []
        self.refs = {}

    def tol_shown(self, kind):
        """SolidWorks shows the variations only for the tolerance types that use them: Bilateral both, Symmetric
        the one."""
        for w, on in ((self.tol_max, kind in ("Bilateral", "Symmetric")), (self.tol_min, kind == "Bilateral")):
            w.setVisible(on)
            if self._tol_rows.get(w) is not None:
                self._tol_rows[w].setVisible(on)

    def callout_text(self, view, c, r):
        if isinstance(c, SideHole):
            text = c.text(len(self.precision.currentText()) - 1, view)
            return text if self.count.isChecked() else re.sub(r"^\d+X ", "", text)
        return callout_text(view, c, r, len(self.precision.currentText()) - 1, self.count.isChecked())

    def restyle(self, *_):
        if not self.dims:
            return
        dim = self.dims[-1]
        view, c, r = self.refs[dim.Name]
        apply_tolerance(dim, self.tol_type.currentText(), self.tol_max.value(), self.tol_min.value())
        # Preserve both a typed replacement and an unsent edit in the PM.
        draft = self.text.toPlainText() != self._shown_text
        if dim.FormatSpec == dim.SWCalloutAuto:
            fmt = getattr(dim, "SWCalloutFormat", "")
            text = expand_callout(fmt, self.values()) if fmt else self.callout_text(view, c, r)
            set_text(dim, text)
            mark_callout(dim, len(self.precision.currentText()) - 1, self.count.isChecked())
        self.doc.recompute()
        if not draft:
            self.show_text(dim)

    def show_text(self, dim):
        self.text.blockSignals(True)
        fmt = getattr(dim, "SWCalloutFormat", "") if dim.FormatSpec == dim.SWCalloutAuto else ""
        self._shown_text = fmt or dim.FormatSpec
        self.text.setPlainText(self._shown_text)
        self.text.blockSignals(False)
        for w in (self.text, self.text_apply, self.variables):
            w.show()

    def values(self):
        dim = self.dims[-1]
        view, c, r = self.refs[dim.Name]
        if isinstance(c, SideHole):
            t = self.callout_text(view, c, r)
            return {"<NUM_INST>": "", "<MOD-DIAM>": "⌀", "<HOLE-DIAM>": "%%.%dw" % (len(self.precision.currentText()) - 1),
                    "<THRU>": "THRU" if "THRU" in t else "", "<HOLE-TEXT>": t, "<MOD-DEPTH>": "↧" if "↧" in t else "",
                    "<HOLE-DEPTH>": t.split("↧")[1].strip() if "↧" in t else "", "<THREAD>": "",
                    "<CBORE-DIAM>": "", "<CBORE-DEPTH>": "", "<CSK-DIAM>": "", "<CSK-ANGLE>": ""}
        return callout_values(view, c, r, len(self.precision.currentText()) - 1, self.count.isChecked())

    def insert_variable(self):
        if not self.dims:
            return None
        v = CalloutVariablesDialog.pick(self.values())
        if v:
            self.text.insertPlainText(v)
        return v

    def retext(self):
        """Apply text: text with variables follows the hole (the variables worked out now and at every change);
        plain text typed over the callout no longer does."""
        if not self.dims:
            return
        dim = self.dims[-1]
        t = self.text.toPlainText()
        if not t:
            return
        if has_variables(t):
            set_callout_format(dim, t)
            out = expand_callout(t, self.values())
            set_text(dim, out)
            mark_callout(dim, len(self.precision.currentText()) - 1, self.count.isChecked())
        elif t != dim.FormatSpec:
            set_callout_format(dim, "")
            set_text(dim, t)
        self._shown_text = t
        self.doc.recompute()

    def sheet_click(self, p):
        if self.hole is None:
            view, hit = circle_under(self.page, p, 2.0)
            if hit is not None:
                hit = hole_rim(view, hit)
            if view is None:
                self.say("Click the edge of a hole inside a drawing view.")
                return True
            k = DV.view_scale(view)
            if hit is None:
                side = side_hole_at(view, DV.to_geometry(view, p), 2.0 / k)
                if side is not None:              # a hole seen from its side: a section or side view
                    self.hole = (view, side)
                    self.say("Click where the callout goes.")
                    return True
                self.say("Click on a hole's edge.")
                return True
            self.hole = (view, hit)
            self.say("Click where the callout goes.")
            return True
        view, hole = self.hole
        self.hole = None
        x0, y0 = D.view_position(view)
        if isinstance(hole, SideHole):
            i, j = hole.edges
            a = view.getEdgeByIndex(i)
            p0, p1 = a.Vertexes[0].Point, a.Vertexes[-1].Point
            kind = "DistanceY" if abs(p1.x - p0.x) >= abs(p1.y - p0.y) else "DistanceX"
            c, r = hole, hole.radius
            dim = dimension(self.page, view, kind, ["Edge%d" % i, "Edge%d" % j], (p[0] - x0, p[1] - y0),
                            self.callout_text(view, c, r))
            dim.addProperty("App::PropertyBool", "SWSideCallout", "FreeCAD", "hole callout on a hole seen from its side")
            dim.SWSideCallout = True
        else:
            i, c, r = hole
            dim = dimension(self.page, view, "Diameter", ["Edge%d" % i], (p[0] - x0, p[1] - y0),
                            self.callout_text(view, c, r))
        dim.addProperty("App::PropertyBool", "SWHoleCallout", "FreeCAD", "Hole callout")
        dim.SWHoleCallout = True
        mark_callout(dim, len(self.precision.currentText()) - 1, self.count.isChecked())
        self.refs[dim.Name] = (view, c, r)
        apply_tolerance(dim, self.tol_type.currentText(), self.tol_max.value(), self.tol_min.value())
        self.dims.append(dim)
        self.made.append(dim)
        self.doc.recompute()
        self.show_text(dim)
        self.say("Hole callout added. Click another hole, or OK.")
        return True


# --------------------------------------------------------------------------- symbols drawn as SVG
TEXT_SIZE = 3.5          # mm, SolidWorks' ANSI note height
STROKE = 0.25


def _esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _arrow(x0, y0, x1, y1, end="Filled arrow"):
    """SVG of a leader from (x1, y1) to the arrow tip (x0, y0) (svg coordinates, y down)."""
    out = ['<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>' % (x1, y1, x0, y0, STROKE)]
    L = math.hypot(x1 - x0, y1 - y0)
    if L < 1e-9 or end == "None":
        return "".join(out)
    ux, uy = (x1 - x0) / L, (y1 - y0) / L
    a, w = 3.0, 1.0
    if end == "Dot":
        out.append('<circle cx="%g" cy="%g" r="0.75" fill="#000"/>' % (x0, y0))
    elif end in ("Filled triangle", "Empty triangle"):
        bx, by = x0 + ux * a * 0.9, y0 + uy * a * 0.9
        out.append('<polygon points="%g,%g %g,%g %g,%g" fill="%s" stroke="#000" stroke-width="%g"/>' % (
            x0 - uy * a * 0.6, y0 + ux * a * 0.6, x0 + uy * a * 0.6, y0 - ux * a * 0.6, bx, by,
            "#000" if end == "Filled triangle" else "none", STROKE))
    else:
        bx, by = x0 + ux * a, y0 + uy * a
        pts = "%g,%g %g,%g %g,%g" % (x0, y0, bx - uy * w, by + ux * w, bx + uy * w, by - ux * w)
        fill = "#000" if end == "Filled arrow" else "none"
        out.append('<polygon points="%s" fill="%s" stroke="#000" stroke-width="%g"/>' % (pts, fill, STROKE))
    return "".join(out)


_DOC_FONT = re.compile(r'font-family="(?:[^"]*?, )?osifont, Arial"')


def with_font(svg, font):
    """svg's text on the document font (Document Properties > Annotations > Font), osifont behind it for the
    characters it lacks; text with a font of its own is left as it is."""
    want = 'font-family="osifont, Arial"' if not font or font == "osifont" else \
        'font-family="%s, osifont, Arial"' % _esc(str(font)).replace('"', "")
    return symbolbox.one_font(_DOC_FONT.sub(want, symbolbox.font_lists(svg)))


def doc_font(doc):
    """The drawing's annotation font, once its Document Properties were set; else "" (osifont)."""
    try:
        from . import drawdocprops as DP
        return DP.prop(doc, "ann_font") if DP.stored(doc) else ""
    except Exception as _fw_err:
        _fw_log("drawannot.py:2772", _fw_err)
        return ""


def doc_datum_style(doc):
    try:
        from . import drawdocprops as DP
        return DP.prop(doc, "datum_frame") or "Square", DP.prop(doc, "datum_leader") or "Filled triangle"
    except Exception:
        return "Square", "Filled triangle"


def restyle_datum(sym, frame, leader):
    """A datum feature drawn again with another frame / leader style (its letter, text and leader point kept)."""
    tip = getattr(sym, "SWTip", None)
    if tip is None:
        return False
    if getattr(sym, "SWDatumStyle", "") == "%s|%s" % (frame, leader):
        return False
    at = (float(sym.X), float(sym.Y))
    body, reach = datum_svg(getattr(sym, "SWDatum", "A"), at, (tip.x, tip.y) if tip.z >= 0 else None, frame, leader,
                            getattr(sym, "SWDatumText", ""))
    R = max(5.0, reach + 5.0)
    sym.Symbol = with_font(symbolbox.square(body, R), doc_font(sym.Document))
    sym.SWDatumStyle = "%s|%s" % (frame, leader)
    return True


def svg_symbol(page, name, body, reach, at, label, kind, into=None):
    """A TechDraw symbol of SVG body, centred on sheet point at (TechDraw centres a symbol on its X, Y). into: a symbol
    that gets the new lines and place instead."""
    font = doc_font(page.Document)
    if font:
        body = with_font(body, font)
    svg = symbol_svg(body, reach)
    if into is not None:
        if symbolbox.whole(into.Symbol) != svg:         # (an older drawing's own is left as it is until it changes)
            into.Symbol = svg
        tied = [p for p, _text in into.ExpressionEngine]
        for prop, value in zip(("X", "Y"), at):
            if prop not in tied and abs(float(getattr(into, prop)) - value) > 1e-9:
                setattr(into, prop, value)
        if into.Label != label:
            into.Label = label
        return into
    doc = page.Document
    s = doc.addObject("TechDraw::DrawViewSymbol", name)
    s.Symbol = svg
    page.addView(s)
    s.X, s.Y = at
    s.Label = label
    s.addProperty("App::PropertyString", "SWAnnotation", "FreeCAD", "Annotation kind")
    s.SWAnnotation = kind
    if kind in ("Balloon", "StackedBalloon"):
        try:                    # the drawing's FeatureManager tree lists no balloons
            s.ViewObject.ShowInTree = False
        except Exception as _fw_err:
            _fw_log("drawannot.py:2784", _fw_err)
    return s


class _Reach(float):
    """A symbol's reach (its old square half size) that may also know its half width and half height (rx, ry)."""
    rx = ry = None


def symbol_half(reach):
    """(half width, half height) of a symbol's svg box: the note's own extent when known, else the square."""
    Rs = max(5.0, reach + 5.0)
    rx, ry = getattr(reach, "rx", None), getattr(reach, "ry", None)
    if rx is None or ry is None:
        return Rs, Rs
    return max(3.0, min(Rs, rx)), max(3.0, min(Rs, ry))


def symbol_svg(body, reach):
    hx, hy = symbol_half(reach)
    return symbolbox.whole('<svg xmlns="http://www.w3.org/2000/svg" width="%gmm" height="%gmm" viewBox="%g %g %g %g">%s</svg>'
                           % (2 * hx, 2 * hy, -hx, -hy, 2 * hx, 2 * hy, body))


def _reach(at, tip):
    return math.hypot(tip[0] - at[0], tip[1] - at[1]) if tip else 0.0


def _rel(at, tip):
    """sheet point tip relative to at, in svg coordinates (y down)."""
    return tip[0] - at[0], -(tip[1] - at[1])


def _text_width(text, size=TEXT_SIZE, font=None, look=""):
    """How wide the longest line of text is. font: the fonts it is drawn in, to measure it; else 0.6 of the height a letter."""
    if font:
        wide = [symbolbox.text_width(line, size, font, look) for line in text.split("\n")]
        if None not in wide:
            return max(wide)
    return 0.6 * size * max([len(line) for line in text.split("\n")] or [1])


FRAME_RUN = re.compile(r"\|(?:[^|\n]+\|)+")      # |⌖|0.1|A| typed or inserted in a note: frame cells
CELL_PAD = 1.2                                     # mm each side of a cell's text


def _pieces(line):
    """A note line cut into ("text", s) and ("frame", [cells]) pieces."""
    out, at = [], 0
    for m in FRAME_RUN.finditer(line):
        if m.start() > at:
            out.append(("text", line[at:m.start()]))
        out.append(("frame", m.group(0)[1:-1].split("|")))
        at = m.end()
    if at < len(line):
        out.append(("text", line[at:]))
    return out


def _cell_width(c, size, font=None, look=""):
    return max(size * 1.4, _text_width(c, size, font, look) + 2 * CELL_PAD)


def _line_width(line, size=TEXT_SIZE, font=None, look=""):
    """A note line's width with its frame cells (a Geometric Tolerance or Datum Feature inserted in the note)."""
    if "|" not in line:
        return _text_width(line, size, font, look)
    w = 0.0
    for kind, v in _pieces(line):
        w += sum(_cell_width(c, size, font, look) for c in v) if kind == "frame" else _text_width(v, size, font, look)
    return w


def _framed_line(line, x, y, size, font, look, drawn=None):
    """SVG of a note line starting at x (baseline y) with its |cell|cell| runs drawn as feature control frame /
    datum feature boxes, as SolidWorks draws a symbol inserted in a note."""
    out = []
    for kind, v in _pieces(line):
        if kind == "text":
            out.append('<text x="%g" y="%g" font-family="%s" font-size="%g"%s xml:space="preserve">%s</text>'
                       % (x, y, _esc(font), size, look, _esc(v)))
            x += _text_width(v, size, drawn, look)
            continue
        top, h = y - size * 1.05, size * 1.4
        for c in v:
            cw = _cell_width(c, size, drawn, look)
            out.append('<rect x="%g" y="%g" width="%g" height="%g" fill="none" stroke="#000" stroke-width="%g"/>'
                       % (x, top, cw, h, STROKE))
            out.append('<text x="%g" y="%g" font-family="%s" font-size="%g" text-anchor="middle"%s>%s</text>'
                       % (x + cw / 2, y, _esc(font), size, look, _esc(c)))
            x += cw
    return "".join(out)


NOTE_BORDERS = ("None", "Circular", "Box", "Triangle", "Hexagon", "Diamond")


def _frame(shape, w, h, pad=1.5):
    """An SVG outline round a w x h box centred on 0, 0 (note borders, balloon styles), pad mm clear of it."""
    r = max(w, h) / 2 + pad
    if shape == "Circular":
        return '<circle cx="0" cy="0" r="%g" fill="none" stroke="#000" stroke-width="%g"/>' % (r, STROKE)
    if shape in ("Box", "Square"):
        return ('<rect x="%g" y="%g" width="%g" height="%g" fill="none" stroke="#000" stroke-width="%g"/>'
                % (-w / 2 - pad, -h / 2 - pad, w + 2 * pad, h + 2 * pad, STROKE))
    if shape == "Triangle":
        return ('<polygon points="0,%g %g,%g %g,%g" fill="none" stroke="#000" stroke-width="%g"/>'
                % (-1.6 * r, 1.4 * r, 0.9 * r, -1.4 * r, 0.9 * r, STROKE))
    if shape == "Hexagon":
        pts = " ".join("%g,%g" % (r * 1.1 * math.cos(math.radians(a)), r * 1.1 * math.sin(math.radians(a)))
                       for a in range(0, 360, 60))
        return '<polygon points="%s" fill="none" stroke="#000" stroke-width="%g"/>' % (pts, STROKE)
    if shape == "Diamond":
        return ('<polygon points="0,%g %g,0 0,%g %g,0" fill="none" stroke="#000" stroke-width="%g"/>'
                % (-1.4 * r, 1.4 * r, 1.4 * r, -1.4 * r, STROKE))
    return ""


NOTE_SYMBOLS = (("Diameter", "\u2300"), ("Degree", "\u00b0"), ("Plus/Minus", "\u00b1"),
                ("Square", "\u25a1"), ("Counterbore", "\u2334"), ("Countersink", "\u2335"), ("Depth", "\u21a7"),
                ("Centerline", "\u2104"), ("Approximately", "\u2248"), ("Less or equal", "\u2264"),
                ("Greater or equal", "\u2265"), ("Spherical diameter", "S\u2300"), ("Radius", "R"),
                ("Arc length", "\u2322"), ("Slope", "\u2333"), ("Conical taper", "\u2332"),
                ("Copyright", "\u00a9"), ("Registered", "\u00ae"), ("Trademark", "\u2122"))
# The Symbol Library (Note > Add Symbol): categories as SolidWorks lists them, each symbol a name and its text
SYMBOL_LIBRARY = (
    ("Modifying Symbols", NOTE_SYMBOLS),
    ("Geometric Tolerance", (("Straightness", "\u23e4"), ("Flatness", "\u23e5"), ("Circularity", "\u25cb"),
                             ("Cylindricity", "\u232d"), ("Line profile", "\u2312"), ("Surface profile", "\u2313"),
                             ("Angularity", "\u2220"), ("Perpendicularity", "\u27c2"), ("Parallelism", "\u2225"),
                             ("Position", "\u2316"), ("Concentricity", "\u25ce"), ("Symmetry", "\u232f"),
                             ("Circular runout", "\u2197"), ("Total runout", "\u2330"),
                             ("Maximum material condition", "\u24c2"), ("Least material condition", "\u24c1"),
                             ("Regardless of feature size", "\u24c8"), ("Projected tolerance zone", "\u24c5"),
                             ("Free state", "\u24bb"), ("Tangent plane", "\u24c9"), ("Unequally disposed", "\u24ca"))),
    ("Hole Symbols", (("Diameter", "\u2300"), ("Counterbore", "\u2334"), ("Countersink", "\u2335"),
                      ("Depth", "\u21a7"), ("Spherical diameter", "S\u2300"), ("Square", "\u25a1"))),
    ("Flag Symbols", tuple(("Flag %d" % n, chr(0x2460 + n - 1)) for n in range(1, 21))),
    ("Text Symbols", (("Alpha", "\u03b1"), ("Beta", "\u03b2"), ("Gamma", "\u03b3"), ("Delta", "\u0394"),
                      ("Theta", "\u03b8"), ("Mu", "\u00b5"), ("Pi", "\u03c0"), ("Sigma", "\u03a3"),
                      ("Omega", "\u03a9"), ("Squared", "\u00b2"), ("Cubed", "\u00b3"), ("One half", "\u00bd"),
                      ("One quarter", "\u00bc"), ("Three quarters", "\u00be"), ("Multiply", "\u00d7"),
                      ("Not equal", "\u2260"), ("Infinity", "\u221e"))),
)


class SymbolLibraryDialog(QtWidgets.QDialog):
    """Note > Add Symbol: the Symbol Library: Categories, the category's symbols (a big preview of the one
    picked), OK puts it in the note at the cursor."""

    def __init__(self, parent=None, category=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("SWSymbolLibrary")
        self.setWindowTitle("Symbol Library")
        lay = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.category = QtWidgets.QComboBox(self)
        self.category.setObjectName("SWSymbolCategory")
        self.category.addItems([c for c, _ in SYMBOL_LIBRARY])
        form.addRow("Categories:", self.category)
        lay.addLayout(form)
        row_ = QtWidgets.QHBoxLayout()
        self.list = QtWidgets.QListWidget(self)
        self.list.setObjectName("SWSymbolList")
        row_.addWidget(self.list, 1)
        self.preview = QtWidgets.QLabel(self)
        self.preview.setObjectName("SWSymbolPreview")
        self.preview.setMinimumSize(90, 90)
        self.preview.setAlignment(QtCore.Qt.AlignCenter)
        f = self.preview.font()
        f.setPointSize(36)
        self.preview.setFont(f)
        self.preview.setFrameShape(QtWidgets.QFrame.Box)
        row_.addWidget(self.preview)
        lay.addLayout(row_)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.category.currentIndexChanged.connect(self.fill)
        self.list.currentRowChanged.connect(self.show_symbol)
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        if category:
            self.category.setCurrentText(category)
        self.fill()

    def symbols(self):
        return dict(SYMBOL_LIBRARY).get(self.category.currentText(), ())

    def fill(self, *_):
        self.list.clear()
        for name, ch in self.symbols():
            it = QtWidgets.QListWidgetItem("%s   %s" % (ch, name))
            it.setData(QtCore.Qt.UserRole, ch)
            self.list.addItem(it)
        if self.list.count():
            self.list.setCurrentRow(0)

    def show_symbol(self, row):
        it = self.list.item(row) if row >= 0 else None
        self.preview.setText(it.data(QtCore.Qt.UserRole) if it is not None else "")

    def symbol(self):
        it = self.list.currentItem()
        return it.data(QtCore.Qt.UserRole) if it is not None else ""


def library_symbol(name):
    """A symbol's text by its name (any category), else name itself."""
    for _cat, items in SYMBOL_LIBRARY:
        for n, ch in items:
            if n == name:
                return ch
    return name


BORDER_SIZES = ("Tight Fit", "1 Character", "2 Characters", "3 Characters", "4 Characters", "5 Characters",
                "User Defined")


def _wrap(text, width, size, font=None, look=""):
    import textwrap
    if not width:
        return text.split("\n") or [""]
    if font and symbolbox.text_width("0", size, font, look) is not None:
        return [row for line in text.split("\n") for row in _rows(line, width, size, font, look)]
    chars = max(1, int(width / (0.6 * size)))
    out = []
    for line in text.split("\n"):
        out.extend(textwrap.wrap(line, chars) or [""])
    return out


def _rows(line, width, size, font, look):
    """A line of a note broken between words where it gets wider than width, and in a word that is too long by itself."""
    out, row = [], ""
    for word in line.split():
        longer = row + " " + word if row else word
        if _text_width(longer, size, font, look) <= width:
            row = longer
            continue
        if row:
            out.append(row)
        while len(word) > 1 and _text_width(word, size, font, look) > width:
            n = next((n for n in range(len(word) - 1, 1, -1) if _text_width(word[:n], size, font, look) <= width), 1)
            out.append(word[:n])
            word = word[n:]
        row = word
    return out + [row] if row or not out else out


def _spline_leader(tx, ty, sx, sy, arrow="Filled arrow"):
    """Spline Leader: a smooth curve from the note (sx, sy) to the tip (tx, ty), its arrow along the curve's end."""
    c1 = (sx + (tx - sx) * 0.5, sy)
    c2 = (tx, sy + (ty - sy) * 0.5)

    def at(t):
        u = 1 - t
        return (u ** 3 * sx + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * tx,
                u ** 3 * sy + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * ty)
    out = ['<path d="M %g %g C %g %g %g %g %g %g" fill="none" stroke="#000" stroke-width="%g"/>'
           % (sx, sy, c1[0], c1[1], c2[0], c2[1], tx, ty, STROKE)]
    ex, ey = at(0.92)
    out.append(_arrow(tx, ty, ex, ey, arrow))
    return "".join(out)


NOTE_LEADERS = ("Auto Leader", "Leader", "Multi-jog Leader", "No Leader", "Spline Leader")


def drawn_font(font, doc):
    """The fonts a note's text is drawn in: its own, else those of the drawing's Document Properties."""
    its = doc_font(doc) if doc is not None and font == "osifont, Arial" else ""
    return _esc("%s, osifont, Arial" % its).replace('"', "") if its and its != "osifont" else font


def note_lines(text, size, wrap, align, drawn, look):
    """(lines, width) of a note's text, measured in the font it is drawn in."""
    lines = _wrap(text, wrap, size, drawn, look)
    w = max([_line_width(line, size, drawn, look) for line in lines] + [size * 0.6])
    return lines, (wrap if wrap and align == "Fit text" else w)


def frame_size(w, h, size, border, border_size, border_user):
    """What a note's border goes round: its text, or the size that was picked for it."""
    if border == "None" or border_size == "Tight Fit":
        return w, h
    side = border_user if border_size == "User Defined" else _text_width("0" * int(border_size[0]), size)
    return max(w, side), max(h, side if border in ("Circular", "Hexagon", "Diamond", "Triangle") else h)


def _spun(x, y, angle):
    """A point of a note with the note turned by angle (svg: y down)."""
    a = math.radians(angle or 0.0)
    return x * math.cos(a) + y * math.sin(a), y * math.cos(a) - x * math.sin(a)


def at_left(attach, tx, ty, angle):
    """Whether a leader to (tx, ty) begins at the note's left end, where its lines begin."""
    return attach == "Left" or attach == "Nearest" and _spun(tx, ty, -(angle or 0.0))[0] < 0


def _frame_side(shape, w, h, pad, y):
    """How far a border (_frame) is from the middle of the note at height y."""
    r = max(w, h) / 2 + pad
    if shape == "Circular":
        return math.sqrt(max(r * r - y * y, 0.0))
    if shape == "Triangle":
        return max(1.4 * (y + 1.6 * r) / 2.5, 0.0)
    if shape == "Hexagon":
        return max(1.1 * r - abs(y) / math.sqrt(3), 0.0)
    if shape == "Diamond":
        return max(1.4 * r - abs(y), 0.0)
    return w / 2 + pad


def leader_begin(left, w, h, size, angle, border, fw, fh, pad):
    """(where a leader begins, the end of its 3 mm shoulder): beside the note's first line, or on its border."""
    y, side = -h / 2 + size * 0.7, -1 if left else 1
    x = w / 2 + 1 if border == "None" else _frame_side(border, fw, fh, pad, y)
    return _spun(side * x, y, angle), _spun(side * (x + 3), y, angle)


_FIRST_LINE = re.compile(r'<(text|rect) x="(-?[\d.]+)" y="(-?[\d.]+)"[^>]*')


def _half_width(svg):
    """Half the width of the lines of a centered note's svg."""
    half = 0.0
    for m in re.finditer(r'<rect x="(-?[\d.]+)"[^>]*/>(?=<text)|<text x="(-?[\d.]+)"([^>]*)>([^<]*)', svg):     # (not its border)
        size, font = (re.search(r'\b%s="([^"]*)"' % name, m.group(3) or "") for name in ("font-size", "font-family"))
        if 'text-anchor="middle"' not in (m.group(3) or ""):               # a line with a frame in it: its first piece
            half = max(half, -float(m.group(1) or m.group(2)))
        elif size and font:
            half = max(half, _text_width(html.unescape(m.group(4)), float(size.group(1)), font.group(1), m.group(3)) / 2)
    return half


def _first_line(svg, align):
    """(start, end, top) of a note's text from the middle of the note, as it is drawn; None when that can't be told."""
    svg = symbolbox.plain(svg or "")
    m, size = _FIRST_LINE.search(svg), re.search(r'font-size="([\d.]+)"', svg)
    if m is None or size is None or align not in ("Left", "Center", "Right"):
        return None
    k, x, y = float(size.group(1)), float(m.group(2)), float(m.group(3))
    top = y - 0.05 * k if m.group(1) == "rect" else y - 1.1 * k           # (a cell of a frame begins above its text)
    if align == "Center":
        x = -_half_width(svg)
    elif 'text-anchor="' not in m.group(0):         # a frame in it: a right-aligned line begins with its first piece too
        ends = [float(v) for v in re.findall(r'<text x="(-?[\d.]+)"[^>]*text-anchor="end"', svg)]
        x = -abs(ends[0]) if ends else x
        align = "Left"
    return (-x, x, top) if align == "Right" else (x, -x, top)


def note_place(o, text, tip, f, was=None):
    """Where the middle of note o goes so that its text begins where it did when it gets another text or format: the side
    its leader is on stays, without one the side it is aligned to. (x, y). was: the note to count from, (its symbol, (x, y),
    how it was aligned), when that is not o as it is now."""
    align = f.get("align", "Left")
    svg, at, aligned = was or (o.Symbol, (float(o.X), float(o.Y)), aligned_as(o, align))
    first = _first_line(svg, aligned)
    now = _first_line(note_svg(text, at, None, **{k: v for k, v in f.items() if k not in ("tips", "jogs")})[0], align)
    if first is None or now is None or any(p in ("X", "Y") for p, _text in o.ExpressionEngine):
        return at
    side = {"Left": 0, "Right": 1}.get(align)
    if tip is not None and not align == aligned == "Center":
        side = 0 if at_left(f.get("attach", "Nearest"), *_rel(at, tip), f.get("angle")) else 1
    dx, dy = first[side] - now[side] if side is not None else 0.0, now[2] - first[2]
    a = math.radians(f.get("angle") or 0.0)
    return (at[0] + dx * math.cos(a) - dy * math.sin(a), at[1] + dx * math.sin(a) + dy * math.cos(a))


def aligned_as(o, align="Left"):
    """How the text of note o is aligned (Left, Center, Right, Fit text)."""
    return (getattr(o, "SWNoteFormat", "") or "").split("|")[0] or align


def note_svg(text, at, tip=None, arrow="Filled arrow", size=TEXT_SIZE, align="Left", angle=0.0, border="None",
             font="osifont, Arial", upper=False, wrap=0.0, leader_style="Bent", attach="Nearest", pad=1.5,
             border_size="Tight Fit", border_user=10.0, link=False, leader_dash="", leader_width=0.0, look="",
             jogs=(), doc=None):
    """A note: SolidWorks' Text Format (Left/Center/Right/Fit text, angle, font, All uppercase, Wordwrap width),
    Border (shape, size, padding), Leader (Straight/Bent/Underlined, attached left, right or nearest; line style
    and thickness) and a hyperlink look (blue, underlined). doc: the drawing it is for, whose font it gets."""
    if upper:
        try:
            from . import drawdocprops
            its = doc if doc is not None else App.ActiveDocument
            text = drawdocprops.upper_text(text, its if its is not None and drawdocprops.stored(its) else None)
        except Exception:
            text = text.upper()
    drawn = drawn_font(font, doc)
    lines, w = note_lines(text, size, wrap, align, drawn, "" if link else look or "")
    h = size * 1.4 * len(lines)
    x, anchor = {"Left": (-w / 2, "start"), "Center": (0, "middle"), "Right": (w / 2, "end")}.get(align, (-w / 2, "start"))
    look = (' fill="#0000ee" text-decoration="underline"' if link else "") + \
        ("" if link else (look or ""))        # Choose Font: style, space, Strikeout / Underline
    body = []
    for n, line in enumerate(lines):
        y = -h / 2 + size * (1.1 + 1.4 * n)
        if align == "Fit text":
            lw = max(_text_width(line, size, drawn, look), 1e-6)
            body.append('<g transform="translate(%g 0) scale(%g 1)"><text x="0" y="%g" font-family="%s" '
                        'font-size="%g"%s>%s</text></g>' % (-w / 2, w / lw, y, _esc(font), size, look, _esc(line)))
        elif FRAME_RUN.search(line):
            lw = _line_width(line, size, drawn, look)
            x0 = {"middle": x - lw / 2, "end": x - lw}.get(anchor, x)
            body.append(_framed_line(line, x0, y, size, font, look, drawn))
        else:
            body.append('<text x="%g" y="%g" font-family="%s" font-size="%g" text-anchor="%s"%s>%s</text>'
                        % (x, y, _esc(font), size, anchor, look, _esc(line)))
    fw, fh = frame_size(w, h, size, border, border_size, border_user)
    body.append(_frame(border, fw, fh, pad))
    inner = "".join(body)
    if angle:
        inner = '<g transform="rotate(%g)">%s</g>' % (-angle, inner)
    body = [inner]
    if tip is not None:
        tx, ty = _rel(at, tip)
        (sx, ly), shoulder = leader_begin(at_left(attach, tx, ty, angle), w, h, size, angle, border, fw, fh, pad)
        lead = []
        if jogs:
            # Multi-jog Leader: the arrow at the tip, then straight segments through each jog point to the note
            pts = [_rel(at, j) for j in jogs]
            lead.append(_arrow(tx, ty, pts[0][0], pts[0][1], arrow))
            end = shoulder if leader_style == "Bent" else (sx, ly)
            for (x1, y1), (x2, y2) in zip(pts, pts[1:] + [end]):
                lead.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                            % (x1, y1, x2, y2, STROKE))
            if leader_style == "Bent":
                lead.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                            % (sx, ly, end[0], end[1], STROKE))
        elif leader_style == "Straight":
            lead.append(_arrow(tx, ty, sx, ly, arrow))
        elif leader_style == "Spline":
            lead.append(_spline_leader(tx, ty, sx, ly, arrow))
        elif leader_style == "Underlined":
            ends = [_spun(x, h / 2 + 0.6, angle) for x in (-w / 2 - 1, w / 2 + 1)]
            lead.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>' % (ends[0] + ends[1] + (STROKE,)))
            lead.append(_arrow(tx, ty, *ends[0 if at_left(attach, tx, ty, angle) else 1], arrow))
        else:
            lead.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                        % (sx, ly, shoulder[0], shoulder[1], STROKE))
            lead.append(_arrow(tx, ty, shoulder[0], shoulder[1], arrow))
        lead = "".join(lead)
        if leader_width:
            lead = lead.replace('stroke-width="%g"' % STROKE, 'stroke-width="%g"' % leader_width)
        if leader_dash:
            lead = lead.replace("<line ", '<line stroke-dasharray="%s" ' % leader_dash)
            lead = lead.replace("<path ", '<path stroke-dasharray="%s" ' % leader_dash)
        body.append(lead)
    reach = _Reach(max(fw, fh) / 2 * (1.6 if border != "None" else 1.0) + pad + _reach(at, tip))
    # the note's own extent on each axis (look audit DW-3: the square of the leader's length made the hover and
    # selection frame a huge box running off the sheet; SolidWorks outlines the text and the leader)
    k = 1.6 if border != "None" else 1.0
    hx, hy = fw / 2 * k + pad, fh / 2 * k + pad
    if angle:
        hx = hy = math.hypot(hx, hy)
    pts = [(hx, hy)]
    if tip is not None:
        tx, ty = _rel(at, tip)
        pts.append((abs(tx) + 2.0, abs(ty) + 2.0))
        pts.append((w / 2 + 5.0, hy))
        for left in (True, False):
            pts += [(abs(x) + 1.0, abs(y) + 1.0) for x, y in leader_begin(left, w, h, size, angle, border, fw, fh, pad)]
        for j in jogs or ():
            jx, jy = _rel(at, j)
            pts.append((abs(jx) + 1.0, abs(jy) + 1.0))
    reach.rx = max(x for x, _y in pts) + 1.0
    reach.ry = max(y for _x, y in pts) + 1.0
    return "".join(body), reach


def attached_documents(page, tip):
    """(the model document of the view under tip, the document of the component under tip) for a note's
    Link to Property: SolidWorks' "Model in view to which the annotation is attached" and "Component to which
    the annotation is attached"."""
    if tip is None:
        return None, None
    view = DV.any_view_at(page, tip)
    if view is None:
        return None, None
    vdoc = None
    try:
        for o in DV.source_shapes(view):
            if o.Document is not page.Document:
                vdoc = o.Document
                break
    except Exception as _fw_err:
        _fw_log("drawannot.py:3054", _fw_err)
    cdoc = None
    try:
        comp = item_number(view, tip)[1]
        if comp is not None:
            base = getattr(comp, "LinkedObject", None) or comp
            cdoc = base.Document
    except Exception as _fw_err:
        _fw_log("drawannot.py:3062", _fw_err)
    return vdoc, cdoc or vdoc


LINK_SOURCES = {"Current document": "PRP", "Model in view": "PRPSHEET",
                "Model in view to which the annotation is attached": "PRPVIEW",
                "Component to which the annotation is attached": "PRPMODEL"}
LINK_KEYS = ["Label", "CreatedBy", "Company", "Comment", "LastModifiedBy", "CreationDate", "LastModifiedDate", "License"]


# The system properties as FreeWorks shows and inserts them (FW-...). Sheet formats and notes from elsewhere may name
# them $PRP:"SW-...": both read the same value.
SYSTEM_PROPS = ("FW-Author", "FW-Comments", "FW-Created Date", "FW-File Name", "FW-Folder Name", "FW-Keywords",
                "FW-Last Saved By", "FW-Last Saved Date", "FW-Long Date", "FW-Short Date", "FW-Subject", "FW-Title")
SHEET_PROPS = ("FW-Current Sheet", "FW-Sheet Name", "FW-Sheet Scale", "FW-Template Size", "FW-Total Sheets")


def _aliases(out):
    """Each "SW-x" value also under "FW-x" (the name FreeWorks lists)."""
    out.update({"FW-" + k[3:]: v for k, v in list(out.items()) if k.startswith("SW-")})
    return out


def _date(text, long=False):
    """FreeCAD's ISO date text (or now) as SolidWorks shows it: short 11/12/2026, long Thursday, November 12, 2026."""
    import datetime as _dt
    t = None
    if text:
        try:
            t = _dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        except ValueError:
            t = None
    t = t or _dt.datetime.now()
    if long:
        return "%s, %s %d, %d" % (t.strftime("%A"), t.strftime("%B"), t.day, t.year)
    return "%d/%d/%d" % (t.month, t.day, t.year)


SAVING_AS = {}          # document name -> the file a Save As is about to write


def name_and_title(doc):
    """(file, title) as a document's title block and notes show them: during a Save As those it is about to get."""
    path = SAVING_AS.get(doc.Name)
    if path:
        import os as _os
        return path, _os.path.splitext(_os.path.basename(path))[0]
    return getattr(doc, "FileName", "") or "", doc.Label


def system_properties(doc):
    """SolidWorks' system properties of a document ($PRP:"SW-Author" ...): File > Properties' Summary, the file's
    name and folder, its dates, and today's date (SW-Short Date / SW-Long Date)."""
    import os as _os
    if doc is None:
        return {}
    try:
        from . import fileprops
        sm = fileprops.summary(doc)
    except Exception:
        sm = {"Author": getattr(doc, "CreatedBy", ""), "Comments": getattr(doc, "Comment", ""),
              "Created": getattr(doc, "CreationDate", ""), "Last saved": getattr(doc, "LastModifiedDate", ""),
              "Last saved by": getattr(doc, "LastModifiedBy", "")}
    fn, title = name_and_title(doc)
    out = {"SW-Author": str(sm.get("Author", "") or ""), "SW-Comments": str(sm.get("Comments", "") or ""),
           "SW-Keywords": str(sm.get("Keywords", "") or ""), "SW-Subject": str(sm.get("Subject", "") or ""),
           "SW-Title": str(sm.get("Title", "") or "") or title,
           "SW-File Name": _os.path.splitext(_os.path.basename(fn))[0] if fn else title,
           "SW-Folder Name": (_os.path.dirname(fn).replace("/", _os.sep) + _os.sep) if fn else "",
           "SW-Created Date": _date(sm.get("Created")) if sm.get("Created") else "",
           "SW-Last Saved Date": _date(sm.get("Last saved")) if sm.get("Last saved") else "",
           "SW-Last Saved By": str(sm.get("Last saved by", "") or ""),
           "SW-Short Date": _date(None), "SW-Long Date": _date(None, True)}
    return _aliases(out)


def property_names(doc, sheet=False):
    """The names the Link to Property box lists: the document's properties, its custom properties, then
    SolidWorks' system properties (and the sheet's, for the drawing itself)."""
    names = list(LINK_KEYS)
    if doc is None:
        return names
    try:
        names += [str(k) for k in dict(doc.Meta) if ":" not in str(k)]
    except Exception as _fw_err:
        _fw_log("drawannot.py:3135", _fw_err)
    try:
        from . import customprops
        names += [n for n, _k, _v in customprops.read(doc)]
        from . import fileprops             # and the configurations' own properties
        for c in fileprops.configurations(doc):
            names += [n for n, _k, _v in fileprops.read_config(doc, c)]
    except Exception as _fw_err:
        _fw_log("drawannot.py:3140", _fw_err)
    names += list(SYSTEM_PROPS) + (list(SHEET_PROPS) if sheet else [])
    out = []
    for n in names:
        if n not in out:
            out.append(n)
    return out


class LinkPropertyDialog(QtWidgets.QDialog):
    """SolidWorks' Link to Property: Use custom properties from Current document / Model found here (the view
    specified in Sheet Properties, or the view the annotation is attached to) / Component to which the annotation
    is attached; Property name."""

    def __init__(self, page, tip=None, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.page, self.tip = page, tip
        self.setObjectName("SWLinkProperty")
        self.setWindowTitle("Link to Property")
        lay = QtWidgets.QVBoxLayout(self)
        box = QtWidgets.QGroupBox("Use custom properties from", self)
        bl = QtWidgets.QVBoxLayout(box)
        self.current = QtWidgets.QRadioButton("Current document", box)
        self.current.setObjectName("SWLinkCurrent")
        self.model = QtWidgets.QRadioButton("Model found here", box)
        self.model.setObjectName("SWLinkModel")
        self.where = QtWidgets.QComboBox(box)
        self.where.setObjectName("SWLinkModelWhere")
        self.where.addItems(["Drawing view specified in sheet properties",
                             "Model in view to which the annotation is attached"])
        self.comp = QtWidgets.QRadioButton("Component to which the annotation is attached", box)
        self.comp.setObjectName("SWLinkComponent")
        for w in (self.current, self.model, self.where, self.comp):
            bl.addWidget(w)
        self.current.setChecked(True)
        lay.addWidget(box)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Property name:", self))
        self.name = QtWidgets.QComboBox(self)
        self.name.setObjectName("SWLinkName")
        self.name.setEditable(True)
        row.addWidget(self.name, 1)
        lay.addLayout(row)
        # SolidWorks 2024: the box can stay open to link one property after another (Keep Visible pushpin)
        self.on_pick = None
        self.keep = QtWidgets.QToolButton(self)
        self.keep.setObjectName("SWLinkKeepVisible")
        self.keep.setText("Keep Visible")
        self.keep.setToolTip("Keep Visible: the box stays open after OK, to link more properties")
        self.keep.setCheckable(True)
        self.keep.setChecked(_link_keep_open())
        self.keep.toggled.connect(_set_link_keep_open)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        brow = QtWidgets.QHBoxLayout()
        brow.addWidget(self.keep)
        brow.addStretch(1)
        brow.addWidget(bb)
        lay.addLayout(brow)
        for w in (self.current, self.model, self.comp):
            w.toggled.connect(self.refill)
        self.where.currentIndexChanged.connect(self.refill)
        self.refill()

    def source(self):
        if self.comp.isChecked():
            return "Component to which the annotation is attached"
        if self.model.isChecked():
            return "Model in view" if self.where.currentIndex() == 0 else \
                "Model in view to which the annotation is attached"
        return "Current document"

    def refill(self, *_):
        if not getattr(self.where, "_fw_live", False):    # a pick in the list chooses Model found here
            self.where._fw_live = True
            DL.sets(self.model, True, self.where)
        src = self.source()
        if src == "Current document":
            doc = self.page.Document
        elif src == "Model in view":
            doc = model_document(self.page)
        else:
            vdoc, cdoc = attached_documents(self.page, self.tip)
            doc = (cdoc if src.startswith("Component") else vdoc) or model_document(self.page)
        keep = self.name.currentText()
        self.name.clear()
        self.name.addItems(property_names(doc, sheet=src == "Current document"))
        if keep:
            self.name.setCurrentText(keep)

    def choice(self):
        return "%s  %s" % (self.source(), self.name.currentText().strip())

    def accept(self):
        """OK: with Keep Visible on (and a note to put it in), the link goes in and the box stays open."""
        if self.keep.isChecked() and self.on_pick is not None:
            if self.name.currentText().strip():
                self.on_pick(self.choice())
                self.picked_count = getattr(self, "picked_count", 0) + 1
            return
        super().accept()


def _link_keep_open():
    try:
        from . import paths
        return paths.params().GetBool("LinkPropertyKeepVisible", False)    # off: OK closes, as before
    except Exception:
        return False


def _set_link_keep_open(on):
    try:
        from . import paths
        paths.params().SetBool("LinkPropertyKeepVisible", bool(on))
    except Exception as _fw_err:
        _fw_log("drawannot.py:3255", _fw_err)


def resolve_properties(page, text, tip=None):
    """$PRP:"name" (the drawing's property), $PRPSHEET:"name" (the model in the sheet's first view), and for a
    note attached at tip, $PRPVIEW:"name" (the model of the view it is attached to) and $PRPMODEL:"name" (the
    component it is attached to)."""
    import re as _re
    if "$PRP" not in text:
        return text

    def props(doc, config=None):
        out = {}
        if doc is None:
            return out
        for k in ("Label", "CreatedBy", "Company", "Comment", "LastModifiedBy", "CreationDate", "LastModifiedDate",
                  "License", "Id"):
            try:
                out[k] = str(getattr(doc, k, "") or "")
            except Exception as _fw_err:
                _fw_log("drawannot.py:3275", _fw_err)
        try:
            out.update({str(k): str(v) for k, v in dict(doc.Meta).items()})
        except Exception as _fw_err:
            _fw_log("drawannot.py:3279", _fw_err)
        try:
            from . import customprops          # File > Properties' custom properties, by their names
            for n, kind, v in customprops.read(doc):
                out[n] = str(customprops.evaluate(doc, kind, v, config))   # the view's configuration's mass, dimensions
            # SolidWorks' part template links Material to "SW-Material@Part": a part with no Material property of
            # its own shows its material (or Material <not specified>); a Material the user typed stays
            if not any(str(k).lower() == "material" for k in out) and any(
                    o.TypeId == "PartDesign::Body" or getattr(getattr(o, "Proxy", None), "Type", None) ==
                    "SWStyle::Material" for o in doc.Objects):
                out["Material"] = str(customprops.evaluate(doc, "Text", '$PRP:"Material"', config) or
                                      "Material <not specified>")
        except Exception as _fw_err:
            _fw_log("drawannot.py:3285", _fw_err)
        try:
            out.update(system_properties(doc))  # SW-Author, SW-File Name, SW-Short Date ...
        except Exception as _fw_err:
            _fw_log("drawannot.py:3289", _fw_err)
        return out
    mine = props(page.Document)
    mine.update(sheet_properties(page))
    mdoc, mconfig = model_configuration(page)
    model = props(mdoc, mconfig)
    try:
        from . import fileprops             # SolidWorks: the view's configuration's own properties win
        model.update(fileprops.config_values(mdoc, mconfig))
    except Exception as _fw_err:
        _fw_log("drawannot.py:prpsheet-config", _fw_err)
    tz = str(_doc_row(page.Document, "Dimensions", "Trailing zeroes, properties", "Smart"))

    def zeros(v):
        """Document Properties > Dimensions > Trailing zeroes, properties: Smart / Remove trim a number's zeroes."""
        if tz in ("Smart", "Remove") and _re.fullmatch(r"[-+]?\d+\.\d*0", v.strip()):
            return v.strip().rstrip("0").rstrip(".")
        return v
    def get(d, name):
        """SolidWorks' property names are not case sensitive ($PRPSHEET:"description" reads Description)."""
        if name in d:
            return d[name]
        low = name.lower()
        return next((v for k, v in d.items() if str(k).lower() == low), "")
    text = _re.sub(r'\$PRPSHEET:"([^"]*)"', lambda m: zeros(get(model, m.group(1))), text)
    if "$PRPVIEW" in text or "$PRPMODEL" in text:
        vdoc, cdoc = attached_documents(page, tip)
        vp, cp = props(vdoc or model_document(page)), props(cdoc or vdoc or model_document(page))
        text = _re.sub(r'\$PRPVIEW:"([^"]*)"', lambda m: zeros(get(vp, m.group(1))), text)
        text = _re.sub(r'\$PRPMODEL:"([^"]*)"', lambda m: zeros(get(cp, m.group(1))), text)
    return _re.sub(r'\$PRP:"([^"]*)"', lambda m: zeros(get(mine, m.group(1))), text)


def sheet_properties(page):
    """SolidWorks' sheet properties for title blocks: SW-Sheet Name, SW-Sheet Scale, SW-Current Sheet,
    SW-Total Sheets, SW-File Name, SW-Title."""
    out = {}
    try:
        from . import drawsheet
        pages = drawsheet.pages(page.Document)
        out["SW-Current Sheet"] = str(pages.index(page) + 1 if page in pages else 1)
        out["SW-Total Sheets"] = str(len(pages) or 1)
    except Exception:
        out["SW-Current Sheet"], out["SW-Total Sheets"] = "1", "1"
    out["SW-Sheet Name"] = page.Label
    try:
        out["SW-Sheet Scale"] = D.scale_text(float(page.Scale))
    except Exception:
        out["SW-Sheet Scale"] = "%g" % float(page.Scale)
    import os as _os
    fn, title = name_and_title(page.Document)
    out["SW-File Name"] = _os.path.splitext(_os.path.basename(fn))[0] if fn else title
    out["SW-Title"] = title
    try:
        out["SW-Title"] = system_properties(page.Document)["SW-Title"]
    except Exception as _fw_err:
        _fw_log("drawannot.py:3333", _fw_err)
    try:                                        # SolidWorks: the sheet format's size name (or W x H)
        from . import drawsheet
        name = drawsheet.describe(drawsheet.page_template_path(page))
        if not name or name.lower().endswith(".svg"):
            w, h = drawsheet._sheet_size(page)
            name = "%g x %g mm" % (round(w, 1), round(h, 1))
        out["SW-Template Size"] = name
    except Exception:
        out["SW-Template Size"] = ""
    return _aliases(out)


def model_configuration(page):
    """(the model document the sheet's $PRPSHEET fields read, the configuration its view shows or None)."""
    try:
        from . import drawsheet
        pv = drawsheet.property_view(page)
    except Exception:
        pv = None
    try:
        from . import drawpartcfg
        for v in ([pv] if pv is not None else []) + list(page.Views):
            try:
                d, c = drawpartcfg.view_configuration(v)
            except Exception:
                continue
            if d is not None and d is not page.Document:
                return d, (c or None)
    except Exception as _fw_err:
        _fw_log("drawannot.py:model_configuration", _fw_err)
    return model_document(page), None


def model_document(page):
    try:
        from . import drawsheet
        pv = drawsheet.property_view(page)
    except Exception:
        pv = None
    try:
        from . import drawpartcfg            # a view showing a configuration draws a copy in the drawing
        for v in ([pv] if pv is not None else []) + list(page.Views):
            try:
                d = drawpartcfg.view_configuration(v)[0]
            except Exception:
                continue
            if d is not None and d is not page.Document:
                return d
    except Exception as _fw_err:
        _fw_log("drawannot.py:model_document", _fw_err)
    if pv is not None:
        try:
            for s in _fw_xs(pv) + list(getattr(pv, "Source", []) or []):
                if s.Document is not page.Document:
                    return s.Document
        except Exception as _fw_err:
            _fw_log("drawannot.py:3358", _fw_err)
    for v in page.Views:
        try:
            for s in _fw_xs(v) + list(getattr(v, "Source", []) or []):
                if s.Document is not page.Document:
                    return s.Document
        except Exception as _fw_err:
            _fw_log("drawannot.py:3365", _fw_err)
    try:
        from . import asmdrawing        # an assembly view drawn from its view model (exploded, configuration...)
        for v in ([pv] if pv is not None else []) + list(page.Views):
            asm = asmdrawing.behind(v)[1]
            if asm is not None and asm.Document is not page.Document:
                return asm.Document
    except Exception as _fw_err:
        _fw_log("drawannot.py:3373", _fw_err)
    return None


# SolidWorks' balloon Style list, in its order (live read tables296 §6); "Flag" (older drawings) is Flag - Five Sided
BALLOON_SHAPES = ("None", "Circular", "Triangle", "Hexagon", "Box", "Diamond", "Pentagon", "Circular Split Line",
                  "Flag - Five Sided", "Flag - Triangle", "Underline", "Square", "Square Circle", "Inspection")
BALLOON_SIZES = ("Tight Fit", "1 Character", "2 Characters", "3 Characters", "4 Characters", "5 Characters",
                 "User Defined")
QTY_DENOTATIONS = ("X", "x", " X", "PLCS", "PLACES")


def _qty_text(n, denote):
    return "%s%s" % (n, denote) if denote in ("X", "x", " X") else "%s %s" % (n, denote)


def balloon_svg(text, at, tip, shape="Circular", size=TEXT_SIZE, fit="2 Characters", lower="", pad=1.5,
                user=10.0, qty="", qty_place="Right"):
    """A balloon: SolidWorks' style, size (characters, Tight Fit or User Defined diameter), padding, split lower
    text, and the Quantity group's text beside it (left, right, top or bottom)."""
    chars = int(fit[0]) if fit[:1].isdigit() else len(text) or 1
    r = max(2.5, _text_width("0" * max(chars, 1), size) / 2 + pad)
    if fit == "Tight Fit":
        r = _text_width(text or "0", size) / 2 + max(pad - 0.3, 0.2)
    elif fit == "User Defined":
        r = max(1.0, user / 2.0)
    body = []
    if shape == "Circular Split Line":
        body.append('<circle cx="0" cy="0" r="%g" fill="none" stroke="#000" stroke-width="%g"/>' % (r, STROKE))
        body.append('<line x1="%g" y1="0" x2="%g" y2="0" stroke="#000" stroke-width="%g"/>' % (-r, r, STROKE))
        body.append('<text x="0" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="middle">%s</text>'
                    % (-size * 0.25, size * 0.8, _esc(text)))
        body.append('<text x="0" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="middle">%s</text>'
                    % (size * 0.95, size * 0.8, _esc(lower)))
    else:
        if shape in ("Flag", "Flag - Five Sided"):
            body.append('<polygon points="%g,%g %g,%g %g,0 %g,%g" fill="none" stroke="#000" stroke-width="%g"/>'
                        % (-r, -r * 0.8, r * 0.6, -r * 0.8, r * 1.3, r * 0.6, r * 0.8, STROKE))
            body.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                        % (-r, -r * 0.8, -r, r * 0.8, STROKE))
            body.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                        % (-r, r * 0.8, r * 0.6, r * 0.8, STROKE))
        elif shape == "Flag - Triangle":
            # a triangular flag: the upright side at the left, its point to the right
            body.append('<polygon points="%g,%g %g,0 %g,%g" fill="none" stroke="#000" stroke-width="%g"/>'
                        % (-r * 0.9, -r * 1.2, r * 1.5, -r * 0.9, r * 1.2, STROKE))
        elif shape == "Pentagon":
            pts = " ".join("%g,%g" % (r * 1.15 * math.sin(math.radians(a)), -r * 1.15 * math.cos(math.radians(a)))
                           for a in range(0, 360, 72))
            body.append('<polygon points="%s" fill="none" stroke="#000" stroke-width="%g"/>' % (pts, STROKE))
        elif shape == "Square Circle":
            # the circle inside a square
            body.append('<rect x="%g" y="%g" width="%g" height="%g" fill="none" stroke="#000" stroke-width="%g"/>'
                        % (-r, -r, 2 * r, 2 * r, STROKE))
            body.append('<circle cx="0" cy="0" r="%g" fill="none" stroke="#000" stroke-width="%g"/>'
                        % (r * 0.85, STROKE))
        elif shape == "Inspection":
            # the inspection balloon: an oval with round ends round the text
            w = max(2 * r, _text_width(text or "0", size) + 2 * r * 0.8)
            body.append('<rect x="%g" y="%g" width="%g" height="%g" rx="%g" ry="%g" fill="none" stroke="#000" '
                        'stroke-width="%g"/>' % (-w / 2, -r * 0.8, w, r * 1.6, r * 0.8, r * 0.8, STROKE))
        elif shape == "Box":
            # a box as wide as the text needs, as high as the text (Square stays square)
            w = max(2 * r - 3, _text_width(text or "0", size) + 1.0)
            body.append(_frame("Box", w, size * 1.1))
        elif shape == "Underline":
            body.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                        % (-r, size * 0.6, r, size * 0.6, STROKE))
        elif shape:
            body.append(_frame(shape, 2 * r - 3, 2 * r - 3))
        body.append('<text x="0" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="middle">%s</text>'
                    % (size * 0.35, size, _esc(text)))
    if tip is not None:
        tx, ty = _rel(at, tip)
        L = math.hypot(tx, ty)
        if L > r:
            body.append(_arrow(tx, ty, tx * r / L, ty * r / L, "Dot" if shape else "Filled arrow"))
    if qty:
        qw = _text_width(qty, size)
        qx, qy, anchor = {"Left": (-r - 1.0, size * 0.35, "end"), "Top": (0, -r - 1.0, "middle"),
                          "Bottom": (0, r + 1.0 + size, "middle")}.get(qty_place, (r + 1.0, size * 0.35, "start"))
        body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="%s">%s</text>'
                    % (qx, qy, size, anchor, _esc(qty)))
        r = r + qw + 1.0
    return "".join(body), r * 1.5 + _reach(at, tip)


ROUGH_SYMBOLS = ("Basic", "Machining Required", "Machining Prohibited")


LAYS = [("None", ""), ("Circular", "C"), ("Crossed", "X"), ("Multi-Directional", "M"), ("Parallel", "="),
        ("Perpendicular", "\u27c2"), ("Radial", "R"), ("Particulate", "P")]      # SolidWorks' list order


FINISH_STANDARDS = ("ISO 1302", "ISO 21920-1")
ISO21920_PARAMS = ("Ra", "Rq", "Rz", "Rp", "Rv", "Rt", "Rsk", "Rku", "Rdq", "Rmr", "Rdc", "Pa", "Pt", "Pz", "Wa", "Wt", "Wz")
ISO21920_TOLERANCE = (("Upper limit (U)", "U"), ("Lower limit (L)", "L"), ("Upper and lower", "UL"), ("None", ""))
ISO21920_RULES = ("16% rule", "max rule")


def iso21920_lines(req, upper, lower):
    """ISO 21920-1 requirement text (position a, and b for the lower limit): tolerance type, transmission band
    (Ls-Lc nesting indices), parameter with its evaluation length, the comparison rule (max written, 16% the
    default and left out) and the limit value, e.g. "U 0,0025-0,8/Ra max 1,6"."""
    tol = dict(ISO21920_TOLERANCE).get(req.get("tolerance", ""), req.get("tolerance", ""))
    band = "-".join(x for x in (req.get("ls", ""), req.get("lc", "")) if x)
    par = req.get("parameter", "Ra") + (req.get("ln", "") or "")
    rule = "max " if req.get("rule", "").startswith("max") else ""

    def one(t, v):
        if not v:
            return ""
        head = (t + " ") if t else ""
        return "%s%s%s %s%s" % (head, (band + "/") if band else "", par, rule, v)
    if tol == "UL":
        return [x for x in (one("U", upper), one("L", lower)) if x]
    if tol == "L":
        return [x for x in (one("L", lower or upper),) if x]
    return [x for x in (one(tol, upper),) if x]


def finish_svg(kind, value, at, tip=None, minimum="", method="", allowance="", sampling="", lay="None",
               around=False, angle=0.0, other="", spacing="", arrow="Filled arrow", leader="Leader", iso21920=None,
               jogs=()):
    """Surface finish: the check-mark symbol (a bar for machining required, a circle for prohibited) with Ra, and
    SolidWorks' other fields: minimum roughness, production method, machining allowance, sampling length, lay."""
    h = 6.0
    s = TEXT_SIZE * 0.8
    long_bar = bool(method or sampling)
    if iso21920 is not None:       # ISO 21920-1: the requirement lines under the long bar, b the lower limit
        lines = iso21920_lines(iso21920, value, minimum)
        value, minimum = (lines + ["", ""])[:2]
        sampling, other, spacing = "", "", ""
        long_bar = True
    per2002, anchor = True, "Closest"
    try:     # Document Properties > Annotations > Surface Finishes
        per2002 = bool(_doc_row(App.ActiveDocument, "Surface Finishes", "Display symbols per 2002", True))
        anchor = _doc_row(App.ActiveDocument, "Surface Finishes", "Leader anchor", "Closest")
    except Exception as _fw_err:
        _fw_log("drawannot.py:3485", _fw_err)
    if per2002 or long_bar:
        body = ['<polyline points="%g,%g %g,%g %g,%g %g,%g" fill="none" stroke="#000" stroke-width="%g"/>'
                % (-h * 0.6, -h * 0.35, 0, h * 0.5, h * 0.9, -h, h * (3.6 if long_bar else 2.4), -h, STROKE)]
    else:
        # the symbol before ISO 1302:2002: no bar on the long leg, the value over the V
        body = ['<polyline points="%g,%g %g,%g %g,%g" fill="none" stroke="#000" stroke-width="%g"/>'
                % (-h * 0.6, -h * 0.35, 0, h * 0.5, h * 0.9, -h, STROKE)]
    if kind == "Machining Required":
        body.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                    % (-h * 0.6, -h * 0.35, h * 0.55, -h * 0.35, STROKE))
    elif kind == "Machining Prohibited":
        body.append('<circle cx="0" cy="%g" r="%g" fill="none" stroke="#000" stroke-width="%g"/>'
                    % (-h * 0.05, h * 0.3, STROKE))
    if around:
        body.append('<circle cx="%g" cy="%g" r="%g" fill="none" stroke="#000" stroke-width="%g"/>'
                    % (h * 0.9, -h, h * 0.18, STROKE))

    def text(x, y, v, anchor="start"):
        if v:
            body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="%s">%s</text>'
                        % (x, y, s, anchor, _esc(v)))
    vx, vy = (h * 1.0, -h * 1.15) if (per2002 or long_bar) else (h * 0.2, -h * 0.7)
    text(vx, vy, value)
    text(h * 1.0, -h * 1.15 + s * 1.2, minimum)
    text(h * 1.0, -h * 1.15 - s * 1.3, method)
    text(-h * 0.7, h * 0.1, allowance, "end")
    text(h * 2.6, -h * 1.15, sampling)
    text(h * 0.9, h * 0.55, dict(LAYS).get(lay, ""))
    text(h * 1.0, -h * 1.15 + s * 2.4, other)
    text(h * (3.8 if long_bar else 2.6), -h * 1.15 + s * 1.2, spacing)
    inner = "".join(body)
    if angle:
        inner = '<g transform="rotate(%g)">%s</g>' % (-angle, inner)
    body = [inner]
    if tip is not None:
        tx, ty = _rel(at, tip)
        pts = [_rel(at, j) for j in (jogs or ())]
        if leader == "Bent Leader":
            # the shoulder runs from the symbol's point toward the side the leader goes
            side = (pts[-1][0] if pts else tx) < 0
            body.append(symbol_leader(tx, ty, -1e-9 if side else 0.0, h * 0.5, arrow, True, pts))
        else:
            ax = {"Left": -h * 0.6, "Right": h * 0.9}.get(anchor, 0)
            ay = {"Left": -h * 0.35, "Right": -h}.get(anchor, h * 0.5)
            body.append(symbol_leader(tx, ty, ax, ay, arrow, False, pts))
    return "".join(body), h * 3.7 + max([_reach(at, tip)] + [_reach(at, j) for j in (jogs or ())])


def _restroke(svg, dash="", width=0.0, tags=("line", "path")):
    """SVG lines (tags) drawn with a line style (dash pattern) and thickness (mm) other than the default."""
    if width:
        svg = svg.replace('stroke-width="%g"' % STROKE, 'stroke-width="%g"' % width)
    if dash:
        for t in tags:
            svg = svg.replace("<%s " % t, '<%s stroke-dasharray="%s" ' % (t, dash))
    return svg


def symbol_leader(tx, ty, sx, sy, arrow="Filled arrow", bent=False, jogs=()):
    """A symbol's leader (Surface Finish, Geometric Tolerance), from where it leaves the symbol (sx, sy) to the tip
    (tx, ty): bent, with a short horizontal shoulder first; jogs, the Multi-jog Leader's bend points in order from
    the tip (all svg coordinates relative to the symbol)."""
    out = []
    if bent:
        bx = sx + (-3.0 if sx < 0 else 3.0)
        out.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>' % (sx, sy, bx, sy, STROKE))
        sx = bx
    pts = [tuple(j) for j in (jogs or ())]
    if pts:
        out.append(_arrow(tx, ty, pts[0][0], pts[0][1], arrow))
        for (x1, y1), (x2, y2) in zip(pts, pts[1:] + [(sx, sy)]):
            out.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                       % (x1, y1, x2, y2, STROKE))
    else:
        out.append(_arrow(tx, ty, sx, sy, arrow))
    return "".join(out)


# SolidWorks' order (its Tolerance popup's symbol grid, row by row)
GTOL = [("Straightness", "⏤"), ("Flatness", "⏥"), ("Circularity", "○"), ("Cylindricity", "⌭"),
        ("Profile of a line", "⌒"), ("Profile of a surface", "⌓"), ("Parallelism", "∥"),
        ("Perpendicularity", "⟂"), ("Angularity", "∠"), ("Circular runout", "↗"),
        ("Total runout", "⌰"), ("Position", "⌖"), ("Concentricity", "◎"), ("Symmetry", "⌯")]
MATERIAL = [("None", ""), ("Maximum material", "Ⓜ"), ("Least material", "Ⓛ"),
            ("Regardless of feature size", "Ⓢ"), ("Statistical", "⟨ST⟩")]


def gtol_cells(symbol, diameter, tol, material, datums, tol2="", diameter2=False, material2="None",
               projected=None, free=False, tangent=False):
    sym = dict(GTOL).get(symbol, symbol)
    first = ("\u2300" if diameter else "") + (tol or "") + (dict(MATERIAL).get(material, "") or "")
    if projected is not None:
        first += "\u24c5" + projected
    if free:
        first += "\u24bb"
    if tangent:
        first += "\u24c9"
    cells = [sym, first]
    if tol2:
        cells.append(("\u2300" if diameter2 else "") + tol2 + (dict(MATERIAL).get(material2, "") or ""))
    cells += [d for d in datums if d]
    return cells


def gtol_svg(cells, at, tip=None, second=None, angle=0.0, leader="Leader", arrow="Filled arrow", jogs=(),
             leader_dash="", leader_width=0.0, frame_dash="", frame_width=0.0):
    """A feature control frame; second, a composite frame's lower row (sharing the symbol cell). angle turns the
    frame (SolidWorks' Angle); leader "Bent Leader" leaves the frame with a short horizontal shoulder; jogs, the
    Multi-jog Leader's points (sheet mm). leader_* and frame_*: the PM's Leader Style and Frame Style (line
    style dash pattern, thickness in mm) when Use document display is off."""
    size = TEXT_SIZE
    h = size * 2.0
    frame, anchor = STROKE, "Closest"
    try:      # Document Properties > Annotations > Geometric Tolerances: Frame thickness, Leader anchor
        doc = App.ActiveDocument
        t = _doc_row(doc, "Geometric Tolerances", "Frame thickness", "Thin")
        if t != "Thin":
            from . import drawdocprops
            frame = drawdocprops.thickness_mm(t, STROKE)
        anchor = _doc_row(doc, "Geometric Tolerances", "Leader anchor", "Closest")
    except Exception as _fw_err:
        _fw_log("drawannot.py:3574", _fw_err)
    if frame_width:
        frame = frame_width
    rows = [cells] + ([second] if second else [])
    widths = [max(h, _text_width(c, size) + 2.5) for c in cells]
    total = max(sum(max(h, _text_width(c, size) + 2.5) for c in r) for r in rows)
    H = h * len(rows)
    body = []
    for ri, row in enumerate(rows):
        x = -total / 2
        y = -H / 2 + ri * h
        for ci, c in enumerate(row):
            w = max(h, _text_width(c, size) + 2.5) if ri == 0 else (widths[0] if ci == 0 else
                                                                    max(h, _text_width(c, size) + 2.5))
            if ri > 0 and ci == 0:
                x += w                       # the symbol cell spans both rows
                continue
            body.append('<rect x="%g" y="%g" width="%g" height="%g" fill="none" stroke="#000" stroke-width="%g"/>'
                        % (x, y, w, h, frame))
            body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="middle">%s</text>'
                        % (x + w / 2, y + h / 2 + size * 0.35, size, _esc(c)))
            x += w
    if second:
        body.append('<rect x="%g" y="%g" width="%g" height="%g" fill="none" stroke="#000" stroke-width="%g"/>'
                    % (-total / 2, -H / 2 + h, widths[0], h, frame))
    if frame_dash:
        body = [_restroke(b, frame_dash, 0.0, ("rect",)) for b in body]
    if angle:
        body = ['<g transform="rotate(%g)">%s</g>' % (-angle, "".join(body))]
    if tip is not None:
        tx, ty = _rel(at, tip)
        sx = -total / 2 if (anchor == "Left" or anchor not in ("Left", "Right") and tx < 0) else total / 2
        if angle:
            ca, sa = math.cos(math.radians(-angle)), math.sin(math.radians(-angle))
            sx, sy = sx * ca, sx * sa
        else:
            sy = 0.0
        pts = [_rel(at, j) for j in (jogs or ())]
        body.append(_restroke(symbol_leader(tx, ty, sx, sy, arrow, leader == "Bent Leader", pts),
                              leader_dash, leader_width))
        reach = max([_reach(at, tip)] + [_reach(at, j) for j in (jogs or ())])
        return "".join(body), max(total, H) / 2 + reach + (3.0 if leader == "Bent Leader" else 0.0)
    return "".join(body), max(total, H) / 2


DATUM_FRAMES = ("Square", "Round")
DATUM_LEADERS = ("Filled triangle", "Filled triangle with shoulder", "Empty triangle", "Empty triangle with shoulder")


def datum_svg(letter, at, tip, frame="Square", leader="Filled triangle", text=""):
    """A datum feature: the letter in a square (or round, GB) frame, its leader ending in a filled or empty
    triangle on the edge, with or without a shoulder (a short straight stem off the triangle)."""
    size = TEXT_SIZE
    s = size * 2.0
    if frame == "Round":
        box = '<circle cx="0" cy="0" r="%g" fill="none" stroke="#000" stroke-width="%g"/>' % (s / 2, STROKE)
    else:
        box = '<rect x="%g" y="%g" width="%g" height="%g" fill="none" stroke="#000" stroke-width="%g"/>' % (
            -s / 2, -s / 2, s, s, STROKE)
    body = [box, '<text x="0" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="middle">%s</text>'
            % (size * 0.35, size, _esc(letter))]
    for n, line in enumerate((text or "").splitlines()):     # the PM's Text: under the frame
        body.append('<text x="0" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="middle">%s</text>'
                    % (s / 2 + size * (1.2 + 1.4 * n), size * 0.8, _esc(line)))
    if tip is not None:
        tx, ty = _rel(at, tip)
        L = math.hypot(tx, ty)
        end = "Empty triangle" if leader.startswith("Empty") else "Filled triangle"
        if L > s / 2:
            sx, sy = tx * (s / 2) / L, ty * (s / 2) / L
            if leader.endswith("shoulder") and L > s / 2 + 3.5:
                # the shoulder: a 2.5 mm straight stem off the triangle, then the leader on to the frame
                stem = 2.5 + 2.7
                kx, ky = tx - tx / L * stem, ty - ty / L * stem
                body.append(_arrow(tx, ty, kx, ky, end))
                body.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                            % (kx, ky, sx, sy, STROKE))
            else:
                body.append(_arrow(tx, ty, sx, sy, end))
    return "".join(body), s + _reach(at, tip)


def next_datum(page):
    from . import drawviews as DVv
    cur = getattr(page, "FreeWorksNextDatumLabel", "") if hasattr(page, "FreeWorksNextDatumLabel") else ""
    cur = cur or "A"
    used = {getattr(o, "SWDatum", "") for o in page.Document.Objects}
    while cur in used:
        cur = DVv._next_letter(cur)
    if not hasattr(page, "FreeWorksNextDatumLabel"):
        page.addProperty("App::PropertyString", "FreeWorksNextDatumLabel", "FreeCAD", "Next datum label")
    page.FreeWorksNextDatumLabel = DVv._next_letter(cur)
    return cur


def peek_datum(page):
    cur = getattr(page, "FreeWorksNextDatumLabel", "") if hasattr(page, "FreeWorksNextDatumLabel") else ""
    if not cur:
        try:     # Document Properties > Annotations > Datums > Next label
            cur = str(_doc_row(page.Document, "Datums", "Next label", "A") or "")
        except Exception:
            cur = ""
    return cur or "A"


_COMPS = {}     # assembly -> [(component, item key, shape, box)]: cleared whenever a model object changes


class _CompsObserver:
    def _clear(self, *_):
        _COMPS.clear()

    def slotChangedObject(self, obj, prop):
        try:
            if not obj.isDerivedFrom("TechDraw::DrawView") and not obj.isDerivedFrom("TechDraw::DrawPage") \
                    and not obj.isDerivedFrom("TechDraw::DrawTemplate"):
                _COMPS.clear()
        except Exception:
            _COMPS.clear()

    slotCreatedObject = slotDeletedObject = slotRecomputedDocument = slotDeletedDocument = slotUndoDocument = \
        slotRedoDocument = slotCreatedDocument = _clear


_COMPS_OBS = []


def _components(o):
    """The assembly's solid components in order, with their shapes and boxes (kept until the model changes)."""
    if not _COMPS_OBS:
        _COMPS_OBS.append(_CompsObserver())
        App.addDocumentObserver(_COMPS_OBS[0])
    key = (o.Document.Name, o.Name)
    got = _COMPS.get(key)
    if got is not None:
        return got
    got, seen = [], set()
    for c in o.OutList:
        if c.Name in seen:
            continue
        try:
            sh = c.Shape
            if sh.Volume > 1e-9:
                seen.add(c.Name)
                k = getattr(c, "LinkedObject", None) or c
                got.append((c, getattr(k, "Name", c.Name), sh, sh.BoundBox))
        except Exception as _fw_err:
            _fw_log("drawannot.py:3718", _fw_err)
    _COMPS[key] = got
    return got


def _ray_box(q, d, box):
    """A lower bound of the distance from the line q + t*d (d unit) to the box."""
    c = box.Center
    w = c - q
    off = w - d * w.dot(d)
    r = 0.5 * math.sqrt(box.XLength ** 2 + box.YLength ** 2 + box.ZLength ** 2)
    return max(0.0, off.Length - r)


def front_most(d, q, shapes, tol=1e-6):
    """Index of the shape the line of sight through model point q meets first (d: the view direction, toward
    the viewer), else None: a part inside another (a rod in its tube) is under the click only where it shows."""
    import Part
    dn = App.Vector(d)
    if dn.Length > 1e-12:
        dn.normalize()
    ray = Part.makeLine(q - dn * 1e5, q + dn * 1e5)
    hits = []
    for i, sh in enumerate(shapes):
        try:
            hits.append((sh.distToShape(ray)[0], i, sh))
        except Exception:
            continue
    return _front_of(dn, q, ray, hits, tol)


def _front_of(dn, q, ray, hits, tol=1e-6):
    """hits: (distance to the line of sight, index, shape). The nearest; of those the line passes through, the
    one it enters nearest the viewer."""
    if not hits:
        return None
    low = min(h[0] for h in hits)
    tied = [h for h in hits if h[0] - low <= tol]
    if len(tied) == 1 or low > tol:
        return min(tied, key=lambda h: (h[0], h[1]))[1]
    best = None
    for _dist, i, sh in tied:
        depth = -1e30
        try:
            pts = [v.Point for v in sh.section(ray).Vertexes]
            if pts:
                depth = max(p.dot(dn) for p in pts)
        except Exception as _fw_err:
            _fw_log("drawannot.py:3766", _fw_err)
        if best is None or depth > best[0] + 1e-9:
            best = (depth, i)
    return best[1]


def item_number(view, p):
    """The balloon's item number: 1 for a part; for an assembly the component under the click, in order."""
    shapes = DV.source_shapes(view)
    comps = []
    seen = set()
    for o in shapes:
        if o.TypeId == "Assembly::AssemblyObject":
            for row in _components(o):
                if row[0].Name not in seen:
                    seen.add(row[0].Name)
                    comps.append(row)
    if not comps:
        return "1", None
    import Part
    d = D.view_frame(view)[0]
    q = DV.to_model(view, p)
    ray = Part.makeLine(q - d * 1e5, q + d * 1e5)
    names = []
    order = {}
    for c, key, sh, box in comps:
        if key not in order:
            names.append(key)
            order[key] = len(names)
    # nearest first by box, and stop once no box can be nearer than the best shape found
    dn = App.Vector(d)
    if dn.Length > 1e-12:
        dn.normalize()
    ranked = sorted(((_ray_box(q, dn, box), i) for i, (c, key, sh, box) in enumerate(comps)), key=lambda t: t[0])
    hits = []
    for low, i in ranked:
        if hits and low > min(h[0] for h in hits) + 1e-6:
            break
        try:
            hits.append((comps[i][2].distToShape(ray)[0], i))
        except Exception as _fw_err:
            _fw_log("drawannot.py:3845", _fw_err)
            continue
    j = _front_of(dn, q, ray, [(dist, i, comps[i][2]) for dist, i in hits])
    best = None
    if j is not None:
        c, key, sh, box = comps[j]
        best = (0.0, order[key], c, j)
    return (str(best[1]), best[2]) if best else ("1", None)


class _AnnotPanel(D._Panel):
    """Clicks: an optional leader point on a view first (when Leader is on), then where the annotation goes."""
    LEADER = True

    def leader_group(self, default=True, arrows=True):
        box, lay = D._group("Leader", self.form)
        self.leader = QtWidgets.QCheckBox("Leader", box)
        self.leader.setObjectName("SWAnnotLeader")
        self.leader.setChecked(default)
        lay.addWidget(self.leader)
        if arrows:
            self.arrow = QtWidgets.QComboBox(box)
            self.arrow.setObjectName("SWAnnotArrow")
            self.arrow.addItems(["Filled arrow", "Open arrow", "Dot", "Filled triangle", "None"])
            lay.addWidget(self.arrow)
        self.lay.addWidget(box)
        self.tip = None

    SYMBOL_LEADERS = ("Leader", "Multi-jog Leader", "No Leader", "Auto Leader")

    def symbol_leaders(self, prefix, shapes=("Straight", "Bent")):
        """SolidWorks' Leader group of a symbol PM (Surface Finish, Geometric Tolerance): Leader, Multi-jog Leader,
        No Leader (picked), Auto Leader; then Straight or Bent; then the arrow style. Picking Straight or Bent
        while there is no leader turns Leader on. Buttons are named prefix + Leader, MultijogLeader, NoLeader,
        AutoLeader, StraightLeader, BentLeader."""
        self.leader_group(default=False, arrows=True)
        lbox = self.lay.itemAt(self.lay.count() - 1).widget()
        ll = lbox.layout()
        row = QtWidgets.QGridLayout()           # two a row: one row of four made the pane wider than 300 px
        self.leader_kind = QtWidgets.QButtonGroup(lbox)
        for n, name in enumerate(self.SYMBOL_LEADERS):
            b = QtWidgets.QToolButton(lbox)
            b.setText(name)
            b.setToolTip(name)
            b.setCheckable(True)
            b.setObjectName(prefix + name.replace(" ", "").replace("-", ""))
            b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            self.leader_kind.addButton(b, n)
            row.addWidget(b, n // 2, n % 2)
            b.setChecked(name == "No Leader")
        ll.insertLayout(0, row)
        row = QtWidgets.QHBoxLayout()
        self.leader_shape = QtWidgets.QButtonGroup(lbox)
        for n, name in enumerate(shapes):
            b = QtWidgets.QToolButton(lbox)
            b.setText(name)
            b.setToolTip(name + " Leader")
            b.setCheckable(True)
            b.setObjectName(prefix + name + "Leader")
            self.leader_shape.addButton(b, n)
            row.addWidget(b)
            b.setChecked(name == "Straight")
        row.addStretch(1)
        ll.insertLayout(1, row)
        self.leader_kind.buttonClicked.connect(lambda b: self._kind_picked())
        self.leader_kind.buttonClicked.connect(lambda b: self._shapes_shown())
        self.leader_shape.buttonClicked.connect(lambda b: self._shape_picked())
        self.leader.toggled.connect(self._leader_box)
        self.leader.hide()          # the leader type buttons are the Leader control, as SolidWorks (no extra box)
        self._shapes_shown()

    def leader_type(self):
        b = self.leader_kind.checkedButton()
        return b.text() if b else ("Leader" if self.leader.isChecked() else "No Leader")

    def leader_kind_text(self):
        """The leader as the symbol drawers take it: "Bent Leader" or "Leader"."""
        b = self.leader_shape.checkedButton()
        return "Bent Leader" if b is not None and b.text() == "Bent" else "Leader"

    def _shapes_shown(self):
        """SolidWorks greys Straight / Bent and the arrow style while No Leader is pressed: here they hide."""
        on = self.leader_type() != "No Leader"
        for b in self.leader_shape.buttons():
            b.setVisible(on)
        if getattr(self, "arrow", None) is not None:
            self.arrow.setVisible(on)

    def perpendicular_jog(self, tip, p):
        """Perpendicular Leader: the bend point that makes the leader's last run meet the model edge at the tip
        square (sheet coordinates), or None off an edge."""
        b = self.leader_shape.checkedButton()
        if b is None or b.text() != "Perpendicular" or tip is None:
            return None
        view = DV.any_view_at(self.page, tip)
        if view is None:
            return None
        hit = edge_at(view, DV.to_geometry(view, tip), 2.0 / DV.view_scale(view))
        if hit is None:
            return None
        e = hit[1]
        try:
            g = DV.to_geometry(view, tip)
            t = e.tangentAt(e.Curve.parameter(V(g[0], g[1], 0)))
        except Exception:
            t = e.Vertexes[-1].Point - e.Vertexes[0].Point
        n = math.hypot(t.x, t.y)
        if n < 1e-9:
            return None
        nx, ny = -t.y / n, t.x / n
        d = (p[0] - tip[0]) * nx + (p[1] - tip[1]) * ny
        j = (tip[0] + nx * d, tip[1] + ny * d)
        if abs(d) < 0.5 or math.hypot(p[0] - j[0], p[1] - j[1]) < 0.5:
            return None
        return j

    def _kind_picked(self):
        self.leader.blockSignals(True)
        self.leader.setChecked(self.leader_type() != "No Leader")
        self.leader.blockSignals(False)
        self._jog_clicks = []
        self.tip = None

    def _shape_picked(self):
        if self.leader_type() == "No Leader":
            self.leader_kind.button(0).setChecked(True)
            self._kind_picked()

    def _leader_box(self, on):
        if (self.leader_type() != "No Leader") != on:
            self.leader_kind.button(0 if on else 2).setChecked(True)
            self._kind_picked()
            self._shapes_shown()

    def jog_click(self, p):
        """Multi-jog Leader: click the tip, click each jog, then click the last point again where the symbol goes
        (SolidWorks: double-click). Returns True when the click was taken."""
        if getattr(self, "leader_kind", None) is None or self.leader_type() != "Multi-jog Leader":
            self._jogs = []
            return False
        pts = self.__dict__.setdefault("_jog_clicks", [])
        if pts and len(pts) >= 2 and math.hypot(p[0] - pts[-1][0], p[1] - pts[-1][1]) < 1.5:
            tip, jogs = pts[0], pts[1:-1]
            self._jog_clicks = []
            self._jogs = [tuple(j) for j in jogs]
            obj = self.place(pts[-1], tip)
            self._jogs = []
            if obj is not None:
                self.made.append(obj)
                self.doc.recompute()
            self.say(self.AGAIN)
            return True
        pts.append(tuple(p))
        self.say("Click the next jog point, or click the same point again to place it there."
                 if len(pts) > 1 else "Click the first jog point.")
        return True

    def sheet_click(self, p):
        if self.jog_click(p):
            return True
        if self.leader.isChecked() and self.tip is None:
            self.tip = p
            self.say("Click where it goes.")
            return True
        tip, self.tip = (self.tip if self.leader.isChecked() else None), None
        obj = self.place(p, tip)
        if obj is not None:
            self.made.append(obj)
            if getattr(self, "layer", None) is not None and not getattr(obj, "SWLayer", ""):
                from . import drawpmparts as PP
                if PP.layer_of(self) != PP.NONE_LAYER:
                    PP.apply_layer(obj, PP.layer_of(self))
            self.doc.recompute()
        self.say(self.AGAIN)
        return True


# --------------------------------------------------------------------------- DW-2: the note on the pointer
def _svg_image(svg, w, h):
    """svg drawn into a w x h image with a clear background (no renderer kept: nothing shared to outlive)."""
    for mod in ("PySide6.QtSvg", "PySide2.QtSvg", "PySide.QtSvg"):
        try:
            m = __import__(mod, fromlist=["QSvgRenderer"])
            break
        except Exception:
            m = None
    if m is None:
        return None
    r = m.QSvgRenderer(QtCore.QByteArray(svg.encode("utf-8")))
    if not r.isValid():
        return None
    img = QtGui.QImage(max(1, int(w)), max(1, int(h)), QtGui.QImage.Format_ARGB32_Premultiplied)
    img.fill(QtCore.Qt.transparent)
    pa = QtGui.QPainter(img)
    try:
        pa.setRenderHint(QtGui.QPainter.Antialiasing, True)
        r.render(pa)
    finally:
        pa.end()
    return img


def note_ghost(panel, p):
    """SolidWorks carries the note on the pointer while it is placed: the note as it will be (text, border,
    and the leader from its tip once the tip is clicked), drawn faint where it would go. p None: it goes."""
    clicks = getattr(panel, "clicks", None)
    view = getattr(clicks, "view", None)
    scene = view.scene() if view is not None else None
    item = getattr(panel, "_note_ghost", None)
    if scene is None:
        return None
    if p is None:
        if item is not None:
            item.setVisible(False)
        return None
    tip = panel.tip if getattr(panel, "leader", None) is not None and panel.leader.isChecked() else None
    jogs = getattr(panel, "_jog_clicks", None) or []
    if tip is None and jogs:
        tip = jogs[0]
    f = panel.fmt()
    f["jogs"] = [list(j) for j in jogs[1:]]
    panel._attach_tip = tip
    body, reach = note_svg(panel.note_text(), p, tip, panel.arrow.currentText(), doc=panel.page.Document, **f)
    font = doc_font(panel.page.Document)
    if font:
        body = with_font(body, font)
    svg = symbol_svg(body, reach)
    hx, hy = symbol_half(reach)
    if item is None:
        item = QtWidgets.QGraphicsPixmapItem()
        item.setOpacity(0.55)
        item.setZValue(1e6)
        item.setAcceptedMouseButtons(QtCore.Qt.NoButton)
        item.setTransformationMode(QtCore.Qt.SmoothTransformation)
        scene.addItem(item)
        panel._note_ghost = item
        panel._note_ghost_svg = None
        olds = getattr(clicks, "_ghost", None)
        if not olds:                       # the PM's own clean-up (SheetClicks.stop) takes it away too
            clicks._ghost = [item]
    zoom = max(0.05, abs(view.transform().m11()))
    k = min(zoom, 4000.0 / max(1.0, 2 * hx * D.REZ), 4000.0 / max(1.0, 2 * hy * D.REZ))   # screen pixels, capped
    key = (svg, round(k, 4))
    if key != getattr(panel, "_note_ghost_svg", None):
        img = _svg_image(svg, 2 * hx * D.REZ * k, 2 * hy * D.REZ * k)
        if img is None:
            item.setVisible(False)
            return None
        item.setPixmap(QtGui.QPixmap.fromImage(img))
        panel._note_ghost_svg = key
    pm = item.pixmap()
    if pm.width() <= 0 or pm.height() <= 0:
        return None
    item.setTransform(QtGui.QTransform.fromScale(2 * hx * D.REZ / pm.width(), 2 * hy * D.REZ / pm.height()))
    item.setPos(D.to_scene(p[0] - hx, p[1] + hy))
    item.setVisible(True)
    return item


# --------------------------------------------------------------------------- the note text box's right-click menu
NUMBER = re.compile(r"^(\s*)(\d+)\.\s")


def _block_range(edit):
    """(first, last) block numbers the cursor's selection covers."""
    c = edit.textCursor()
    doc = edit.document()
    a = doc.findBlock(c.selectionStart()).blockNumber()
    b = doc.findBlock(c.selectionEnd()).blockNumber()
    return a, b


def _lines(edit):
    return edit.toPlainText().split("\n")


def _set_lines(edit, lines, keep):
    edit.setPlainText("\n".join(lines))
    c = edit.textCursor()
    blk = edit.document().findBlockByNumber(min(keep, len(lines) - 1))
    c.setPosition(blk.position() + blk.length() - 1)
    edit.setTextCursor(c)


def _number_from(lines, i):
    """The number line i continues with: one more than the numbered line above it, else 1."""
    j = i - 1
    while j >= 0:
        m = NUMBER.match(lines[j])
        if m:
            return int(m.group(2)) + 1
        if lines[j].strip():
            return 1
        j -= 1
    return 1


def note_numbering(edit, how="toggle"):
    """SolidWorks' note Numbering: the picked lines numbered 1. 2. 3. (again: numbering taken off);
    Restart Numbering: from 1 at the cursor's line on; Continue Numbering: on from the numbered lines above."""
    lines = _lines(edit)
    a, b = _block_range(edit)
    if how == "toggle":
        if all(NUMBER.match(lines[i]) for i in range(a, b + 1)):
            for i in range(a, b + 1):
                lines[i] = NUMBER.sub(r"\1", lines[i], count=1)
        else:
            n = _number_from(lines, a)
            for i in range(a, b + 1):
                lines[i] = "%d. %s" % (n, NUMBER.sub(r"\1", lines[i], count=1))
                n += 1
    else:
        n = 1 if how == "restart" else _number_from(lines, a)
        i = a
        while i < len(lines) and (i <= b or NUMBER.match(lines[i])):
            lines[i] = "%d. %s" % (n, NUMBER.sub(r"\1", lines[i], count=1))
            n += 1
            i += 1
    _set_lines(edit, lines, b)
    return lines


class ParagraphDialog(QtWidgets.QDialog):
    """Paragraph Properties: the note's alignment and its first-line indent (spaces)."""

    def __init__(self, panel):
        super().__init__(Gui.getMainWindow())
        self.setObjectName("SWNoteParagraph")
        self.setWindowTitle("Paragraph Properties")
        lay = QtWidgets.QFormLayout(self)
        self.align = QtWidgets.QComboBox(self)
        self.align.setObjectName("SWNoteParagraphAlign")
        self.align.addItems(["Left", "Center", "Right"])
        b = panel.align.checkedButton() if getattr(panel, "align", None) is not None else None
        if b is not None and b.text() in ("Left", "Center", "Right"):
            self.align.setCurrentText(b.text())
        lay.addRow("Alignment:", self.align)
        self.indent = QtWidgets.QSpinBox(self)
        self.indent.setObjectName("SWNoteParagraphIndent")
        self.indent.setRange(0, 20)
        indent_label = QtWidgets.QLabel("Indent:")
        indent_label.setToolTip("Indent, in characters")
        self.indent.setToolTip("Indent, in characters")
        lay.addRow(indent_label, self.indent)
        box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addRow(box)


def paragraph_apply(panel, edit, align, indent):
    for btn in panel.align.buttons():
        if btn.text() == align:
            btn.setChecked(True)
    if indent:
        lines = _lines(edit)
        a, b = _block_range(edit)
        for i in range(a, b + 1):
            lines[i] = " " * indent + lines[i].lstrip(" ")
        _set_lines(edit, lines, b)
    try:
        panel.retext()
    except Exception as _fw_err:
        _fw_log("drawannot.py:3953", _fw_err)


def note_menu(panel, edit):
    """The right-click menu of the note text box, as SolidWorks': Undo / Cut, Copy, Paste, Delete / Restart
    Numbering, Continue Numbering, Numbering / Font..., Paragraph Properties / Select All / Right to left reading
    order."""
    m = QtWidgets.QMenu(edit)
    m.setObjectName("SWNoteTextMenu")
    has_sel = edit.textCursor().hasSelection()

    def add(text, fn, on=True, name=None):
        a = m.addAction(text)
        a.setEnabled(bool(on))
        a.triggered.connect(fn)
        if name:
            a.setObjectName(name)
        return a
    add("Undo", edit.undo, edit.document().isUndoAvailable())
    m.addSeparator()
    add("Cut", edit.cut, has_sel)
    add("Copy", edit.copy, has_sel)
    add("Paste", edit.paste, edit.canPaste())
    add("Delete", lambda: edit.textCursor().removeSelectedText(), has_sel)
    m.addSeparator()
    add("Restart Numbering", lambda: note_numbering(edit, "restart"))
    add("Continue Numbering", lambda: note_numbering(edit, "continue"))
    add("Numbering", lambda: note_numbering(edit, "toggle"))
    m.addSeparator()

    def font():
        if getattr(panel, "doc_font", None) is not None:
            panel.doc_font.setChecked(False)
            from . import drawpmparts as PP
            PP._pick_font(panel)
    add("Font...", font, getattr(panel, "doc_font", None) is not None)

    def paragraph():
        dlg = ParagraphDialog(panel)
        if dlg.exec_():
            paragraph_apply(panel, edit, dlg.align.currentText(), dlg.indent.value())
    add("Paragraph Properties", paragraph, getattr(panel, "align", None) is not None)
    m.addSeparator()
    add("Select All", edit.selectAll, bool(edit.toPlainText()))
    m.addSeparator()
    rtl = add("Right to left reading order", lambda on: right_to_left(panel, edit, on))
    rtl.setCheckable(True)
    rtl.setChecked(edit.layoutDirection() == QtCore.Qt.RightToLeft)
    return m


def right_to_left(panel, edit, on):
    """Right to left reading order: the text box reads right to left and the note is right aligned."""
    edit.setLayoutDirection(QtCore.Qt.RightToLeft if on else QtCore.Qt.LeftToRight)
    o = edit.document().defaultTextOption()
    o.setTextDirection(QtCore.Qt.RightToLeft if on else QtCore.Qt.LeftToRight)
    edit.document().setDefaultTextOption(o)
    if getattr(panel, "align", None) is not None:
        for btn in panel.align.buttons():
            if btn.text() == ("Right" if on else "Left"):
                btn.setChecked(True)
        try:
            panel.retext()
        except Exception as _fw_err:
            _fw_log("drawannot.py:4017", _fw_err)


def hook_note_menu(panel, edit):
    edit.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
    def show(pos):
        m = note_menu(panel, edit)
        m.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
        edit._sw_menu = m
        m.popup(edit.viewport().mapToGlobal(pos))
    edit.customContextMenuRequested.connect(show)


class NotePanel(_AnnotPanel):
    TITLE = "Note"
    PIXMAP = "TechDraw_Annotation"
    AGAIN = "Note placed. Click to place another, or OK."

    def _tool(self, box, name, text, tip, checkable=False, icon=None):
        b = QtWidgets.QToolButton(box)
        b.setObjectName(name)
        b.setText(text)
        b.setToolTip(tip)
        b.setCheckable(checkable)
        if icon:
            try:
                ic = QtGui.QIcon(D.pixmap(icon))
                if not ic.isNull():
                    b.setIcon(ic)
            except Exception as _fw_err:
                _fw_log("drawannot.py:4047", _fw_err)
        return b

    def build(self):
        from . import drawpmparts as PP
        self.say("Type the note, then click where the leader points and where the note goes.")
        self._style_skip = {"SWNoteX", "SWNoteY", "SWNoteLock"}
        PP.style_group(self)
        box, lay = D._group("Text", self.form)
        self.text = QtWidgets.QPlainTextEdit(box)
        self.text.setObjectName("SWNoteText")
        self.text.setMaximumHeight(80)
        self.text.textChanged.connect(self.retext)
        hook_note_menu(self, self.text)
        lay.addWidget(self.text)
        self.lay.addWidget(box)
        box, lay = D._group("Text Format", self.form)
        row = QtWidgets.QGridLayout()           # two a row: the four in one row made the pane 315 px wide
        self.align = QtWidgets.QButtonGroup(box)
        for n, name in enumerate(("Left", "Center", "Right", "Fit text")):
            b = QtWidgets.QToolButton(box)
            b.setText(name)
            b.setCheckable(True)
            b.setObjectName("SWNoteAlign" + name.replace(" ", ""))
            b.setToolTip({"Left": "Left Align", "Center": "Center Align", "Right": "Right Align"}.get(name, "Fit Text"))
            b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            self.align.addButton(b, n)
            row.addWidget(b, n // 2, n % 2)
            if name == "Left":
                b.setChecked(True)
        self.align.buttonClicked.connect(lambda *_: self.retext())
        lay.addLayout(row)
        grid = QtWidgets.QGridLayout()
        self.angle = QtWidgets.QDoubleSpinBox(box)
        self.angle.setObjectName("SWNoteAngle")
        self.angle.setRange(-360, 360)
        self.angle.setSuffix("°")
        self.font_size = QtWidgets.QDoubleSpinBox(box)
        self.font_size.setObjectName("SWNoteFontSize")
        self.font_size.setRange(0.5, 100)
        self.font_size.setValue(TEXT_SIZE)
        self.font_size.setSuffix("mm")
        grid.addWidget(QtWidgets.QLabel("Angle:", box), 0, 0)
        grid.addWidget(self.angle, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Font height:", box), 1, 0)
        grid.addWidget(self.font_size, 1, 1)
        self.angle.valueChanged.connect(lambda *_: self.retext())
        self.font_size.valueChanged.connect(lambda *_: self.retext())
        lay.addLayout(grid)
        row = QtWidgets.QHBoxLayout()
        self.link_button = self._tool(box, "SWNoteHyperlink", "Link", "Insert Hyperlink", icon="Std_Hyperlink")
        self.prop_button = self._tool(box, "SWNoteLinkProperty", "Prop", "Link to Property",
                                      icon="Std_DlgParameter")
        self.symbol_button = self._tool(box, "SWNoteAddSymbol", "Sym", "Add Symbol")      # not a second "⌀" next to Hole Callout
        self.lock = self._tool(box, "SWNoteLock", "Lock", "Lock/Unlock Note", checkable=True, icon="Std_ToggleFreeze")
        self.link_button.clicked.connect(self.insert_hyperlink)
        self.prop_button.clicked.connect(self.link_property)
        self.symbol_button.clicked.connect(self.add_symbol)
        self.lock.toggled.connect(self.relock)
        self.gtol_button = self._tool(box, "SWNoteInsertGtol", "\u2316", "Insert Geometric Tolerance",
                                      icon="TechDraw_GeometricHatch")
        self.finish_button = self._tool(box, "SWNoteInsertFinish", "\u221a", "Insert Surface Finish Symbol",
                                        icon="TechDraw_SurfaceFinishSymbols")
        self.datum_button = self._tool(box, "SWNoteInsertDatum", "A", "Insert Datum Feature",
                                       icon="TechDraw_Annotation")
        self.datum_button.clicked.connect(self.insert_datum)
        self.hole_button = self._tool(box, "SWNoteInsertHole", "\u2300", "Insert Hole Callout", checkable=True,
                                      icon="TechDraw_HoleCircle")
        self.painter = self._tool(box, "SWNoteFormatPainter", "Paint", "Format Painter", checkable=True)
        self.gtol_button.clicked.connect(self.insert_gtol)
        self.finish_button.clicked.connect(self.insert_finish)
        self.hole_button.toggled.connect(lambda on: on and (self.painter.setChecked(False), self.say(
            "Click the edge of a hole in a view: its callout goes into the note.")))
        self.painter.toggled.connect(lambda on: on and (self.hole_button.setChecked(False), self.say(
            "Click a note on the sheet: its format is copied to this note.")))
        # SolidWorks' rows: Insert Hyperlink, Link to Property, Add Symbol, Lock/Unlock Note; then Insert Geometric
        # Tolerance, Insert Surface Finish Symbol, Insert Datum Feature (FreeCAD keeps Hole Callout, Format Painter)
        for b in (self.link_button, self.prop_button, self.symbol_button, self.lock):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        for b in (self.gtol_button, self.finish_button, self.datum_button, self.hole_button, self.painter):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        PP.format_group(self, box=box, lay=lay)
        self.upper = QtWidgets.QCheckBox("All uppercase", box)
        self.upper.setObjectName("SWNoteUpper")
        self.upper.toggled.connect(lambda *_: self.retext())
        lay.addWidget(self.upper)
        self.lay.addWidget(box)
        self.leader_group(default=False)
        lbox = self.lay.itemAt(self.lay.count() - 1).widget()
        ll = lbox.layout()
        row = QtWidgets.QGridLayout()           # two a row: one row of five made the pane 557 px wide
        self.leader_kind = QtWidgets.QButtonGroup(lbox)
        for n, name in enumerate(NOTE_LEADERS):
            b = QtWidgets.QToolButton(lbox)
            b.setText(name)
            b.setToolTip(name)
            b.setCheckable(True)
            b.setObjectName("SWNote" + name.replace(" ", ""))
            b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            self.leader_kind.addButton(b, n)
            row.addWidget(b, n // 2, n % 2)
            b.setChecked(name == "Auto Leader")     # SolidWorks: a note started on the model gets a leader
        self.leader.setChecked(True)                # (Auto Leader); one started on the empty sheet has none
        self.leader_kind.buttonClicked.connect(self.pick_leader)
        self.leader.toggled.connect(self._leader_toggled)
        self.leader.hide()          # the leader type buttons are the Leader control, as SolidWorks (no extra box)
        ll.insertLayout(0, row)
        row = QtWidgets.QHBoxLayout()
        self.leader_style = QtWidgets.QButtonGroup(lbox)
        for n, name in enumerate(("Straight", "Bent", "Underlined")):
            b = QtWidgets.QToolButton(lbox)
            b.setText(name)
            b.setToolTip(name + " Leader")
            b.setCheckable(True)
            b.setObjectName("SWNoteLeader" + name)
            self.leader_style.addButton(b, n)
            row.addWidget(b)
            b.setChecked(name == "Bent")
        self.leader_style.buttonClicked.connect(lambda *_: self.retext())
        ll.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.attach = QtWidgets.QButtonGroup(lbox)
        for n, name in enumerate(("Left", "Nearest", "Right")):
            b = QtWidgets.QToolButton(lbox)
            b.setText(name)
            b.setToolTip("Leader " + name)
            b.setCheckable(True)
            b.setObjectName("SWNoteAttach" + name)
            self.attach.addButton(b, n)
            row.addWidget(b)
            b.setChecked(name == "Nearest")
        self.attach.buttonClicked.connect(lambda *_: self.retext())
        ll.addLayout(row)
        self.arrow.currentTextChanged.connect(lambda *_: self.retext())
        box, lay = D._group("Leader Style", self.form)
        self.leader_doc = QtWidgets.QCheckBox("Use document display", box)
        self.leader_doc.setObjectName("SWNoteLeaderDoc")
        self.leader_doc.setChecked(True)
        from . import drawpmparts as PP2
        self.leader_line = QtWidgets.QComboBox(box)
        self.leader_line.setObjectName("SWNoteLeaderLine")
        self.leader_line.addItems(PP2.LINE_STYLES)
        self.leader_thick = QtWidgets.QComboBox(box)
        self.leader_thick.setObjectName("SWNoteLeaderThickness")
        self.leader_thick.addItems(PP2.THICKNESSES)
        for w in (self.leader_line, self.leader_thick):
            w.currentTextChanged.connect(lambda *_: self.retext())
        DL.sets(self.leader_doc, False, self.leader_line, self.leader_thick)   # a pick turns Use document display off
        self.leader_doc.toggled.connect(lambda *_: self.retext())
        for w in (self.leader_doc, self.leader_line, self.leader_thick):
            lay.addWidget(w)
        self.lay.addWidget(box)
        box, lay = D._group("Border", self.form)
        self.border = QtWidgets.QComboBox(box)
        self.border.setObjectName("SWNoteBorder")
        self.border.addItems(NOTE_BORDERS)
        self.border.currentTextChanged.connect(lambda *_: self.retext())
        lay.addWidget(self.border)
        self.border_size = QtWidgets.QComboBox(box)
        self.border_size.setObjectName("SWNoteBorderSize")
        self.border_size.addItems(BORDER_SIZES)
        self.pad = QtWidgets.QDoubleSpinBox(box)
        self.pad.setObjectName("SWNoteBorderPadding")
        self.pad.setRange(0, 50)
        self.pad.setValue(1.5)
        self.pad.setPrefix("Padding: ")
        self.pad.setSuffix("mm")
        self.border_user = QtWidgets.QDoubleSpinBox(box)
        self.border_user.setObjectName("SWNoteBorderUser")
        self.border_user.setRange(1, 500)
        self.border_user.setValue(10.0)
        self.border_user.setPrefix("User defined: ")
        self.border_user.setSuffix("mm")
        for w in (self.border_size, self.pad, self.border_user):
            lay.addWidget(w)
            sig = w.currentTextChanged if isinstance(w, QtWidgets.QComboBox) else w.valueChanged
            sig.connect(lambda *_: (self.reborder(), self.retext()))
        self.border.currentTextChanged.connect(lambda *_: self.reborder())
        self.lay.addWidget(box)
        self.reborder()
        self.wrap = QtWidgets.QGroupBox("Wordwrap", self.form)
        self.wrap.setObjectName("SWNoteWordwrap")
        self.wrap.setCheckable(True)
        self.wrap.setChecked(False)
        wl = QtWidgets.QVBoxLayout(self.wrap)
        self.wrap_width = QtWidgets.QDoubleSpinBox(self.wrap)
        self.wrap_width.setObjectName("SWNoteWrapWidth")
        self.wrap_width.setRange(2, 1000)
        self.wrap_width.setValue(50.0)
        self.wrap_width.setSuffix("mm")
        wl.addWidget(self.wrap_width)
        self.wrap.toggled.connect(lambda *_: self.retext())
        self.wrap_width.valueChanged.connect(lambda *_: self.retext())
        self.lay.addWidget(self.wrap)
        DL.fold(self.wrap)
        box, lay = D._group("Parameters", self.form)
        grid = QtWidgets.QGridLayout()
        self.px = QtWidgets.QDoubleSpinBox(box)
        self.px.setObjectName("SWNoteX")
        self.py = QtWidgets.QDoubleSpinBox(box)
        self.py.setObjectName("SWNoteY")
        for n, (lab, w) in enumerate((("X:", self.px), ("Y:", self.py))):
            w.setRange(-10000, 10000)
            w.setDecimals(2)
            w.setSuffix("mm")
            w.valueChanged.connect(self.reposition)
            grid.addWidget(QtWidgets.QLabel(lab, box), n, 0)
            grid.addWidget(w, n, 1)
        lay.addLayout(grid)
        self.lay.addWidget(box)
        self.xy_box = box
        box.hide()                     # X / Y show once there is a note to move
        PP.layer_group(self)
        self.last = None
        self.hyperlink = ""

    def reborder(self):
        on = self.border.currentText() != "None"
        DL.row(self.border_size, on)
        DL.row(self.pad, on)
        DL.row(self.border_user, on and self.border_size.currentText() == "User Defined")

    def fmt(self):
        from . import drawpmparts as PP
        b = self.align.checkedButton()
        ls = self.leader_style.checkedButton()
        at = self.attach.checkedButton()
        custom = not self.leader_doc.isChecked()
        th = self.leader_thick.currentText()
        return dict(size=self.font_size.value(), align=b.text() if b else "Left", angle=self.angle.value(),
                    border=self.border.currentText(), font=PP.font_of(self), upper=self.upper.isChecked(),
                    wrap=self.wrap_width.value() if self.wrap.isChecked() else 0.0,
                    leader_style="Spline" if self.leader_type() == "Spline Leader" else (ls.text() if ls else "Bent"),
                    attach=at.text() if at else "Nearest",
                    pad=self.pad.value(), border_size=self.border_size.currentText(),
                    border_user=self.border_user.value(), link=bool(self.hyperlink),
                    leader_dash=PP.DASHES.get(self.leader_line.currentText(), "") if custom else "",
                    leader_width=float(th[:-2]) if custom and th != "Default" else 0.0, look=PP.font_look(self),
                    jogs=[list(j) for j in (getattr(self, "_jogs", None) or [])])

    def note_text(self):
        return resolve_properties(self.page, self.text.toPlainText() or "Note", getattr(self, "_attach_tip", None))

    # Leader: Auto Leader, Leader, No Leader, Spline Leader
    def leader_type(self):
        b = self.leader_kind.checkedButton()
        return b.text() if b else ("Leader" if self.leader.isChecked() else "No Leader")

    def pick_leader(self, *_):
        kind = self.leader_type()
        self.leader.blockSignals(True)
        self.leader.setChecked(kind != "No Leader")
        self.leader.blockSignals(False)
        for b in self.leader_style.buttons():
            DL.row(b, kind in ("Leader", "Auto Leader", "Multi-jog Leader"))
        self.retext()

    def _leader_toggled(self, on):
        want = "Leader" if on else "No Leader"
        if on and self.leader_type() != "No Leader":
            return
        for b in self.leader_kind.buttons():
            if b.text() == want:
                b.setChecked(True)
        self.pick_leader()

    def sheet_click(self, p):
        if getattr(self, "editing", None) is not None:
            return False                     # editing a picked note: clicks go on to the sheet
        if self.hole_button.isChecked():
            return self._pick_hole(p)
        if self.painter.isChecked():
            return self._pick_format(p)
        if self.leader_type() == "Multi-jog Leader":
            # SolidWorks: click the leader's tip, click each jog, double-click (here: click the last point
            # again) where the note goes
            pts = self.__dict__.setdefault("_jog_clicks", [])
            if pts and math.hypot(p[0] - pts[-1][0], p[1] - pts[-1][1]) < 1.5 and len(pts) >= 2:
                tip, jogs = pts[0], pts[1:-1]
                self.__dict__["_jog_clicks"] = []
                self._jogs = [tuple(j) for j in jogs]
                obj = self.place(pts[-1], tip)
                if obj is not None:
                    self.made.append(obj)
                    self.doc.recompute()
                self._jogs = [tuple(j) for j in jogs]
                self.say(self.AGAIN)
                return True
            pts.append(tuple(p))
            self.say("Click the next jog point, or click the same point again to place the note there."
                     if len(pts) > 1 else "Click the first jog point.")
            return True
        self._jogs = []
        if self.leader_type() == "Auto Leader" and self.tip is None:
            # Auto Leader: a leader when the note is started on the model (a view), none on the empty sheet
            if DV.any_view_at(self.page, p) is None:
                obj = self.place(p, None)
                if obj is not None:
                    self.made.append(obj)
                    self.doc.recompute()
                self.say(self.AGAIN)
                return True
        return _AnnotPanel.sheet_click(self, p)

    # Text Format: Insert Geometric Tolerance, Insert Surface Finish, Insert Hole Callout, Format Painter
    def insert_gtol(self):
        """The geometric tolerance frame typed into the note, cell by cell: |symbol|tolerance|datums|."""
        from . import drawpmparts as PP
        spec = PP.ASK.pop("gtol", None)
        if spec is None:
            spec = self._gtol_dialog()
            if spec is None:
                return
        symbol, diameter, tol, material, datums = spec
        cells = gtol_cells(symbol, diameter, tol, material, list(datums))
        self.text.insertPlainText("|" + "|".join(cells) + "|")

    def _gtol_dialog(self):
        dlg = QtWidgets.QDialog(Gui.getMainWindow())
        dlg.setObjectName("SWNoteGtolDialog")
        dlg.setWindowTitle("Geometric Tolerance")
        g = QtWidgets.QGridLayout(dlg)
        sym = QtWidgets.QComboBox(dlg)
        sym.setObjectName("SWNoteGtolSymbol")
        for name, ch in GTOL:
            sym.addItem("%s  %s" % (ch, name), name)
        dia = QtWidgets.QCheckBox("\u2300", dlg)
        dia.setObjectName("SWNoteGtolDiameter")
        tol = QtWidgets.QLineEdit("0.05", dlg)
        tol.setObjectName("SWNoteGtolTolerance")
        mat = QtWidgets.QComboBox(dlg)
        mat.setObjectName("SWNoteGtolMaterial")
        mat.addItems([m for m, _ in MATERIAL])
        datums = []
        for n, lab in enumerate(("Primary:", "Secondary:", "Tertiary:")):
            e = QtWidgets.QLineEdit(dlg)
            e.setObjectName("SWNoteGtolDatum%d" % (n + 1))
            e.setMaxLength(3)
            datums.append(e)
            g.addWidget(QtWidgets.QLabel(lab, dlg), 3 + n, 0)
            g.addWidget(e, 3 + n, 1)
        g.addWidget(QtWidgets.QLabel("Symbol:", dlg), 0, 0)
        g.addWidget(sym, 0, 1)
        g.addWidget(dia, 1, 0)
        g.addWidget(tol, 1, 1)
        g.addWidget(QtWidgets.QLabel("Material condition:", dlg), 2, 0)
        g.addWidget(mat, 2, 1)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, dlg)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        g.addWidget(bb, 6, 0, 1, 2)
        if not dlg.exec_():
            return None
        return (sym.currentData(), dia.isChecked(), tol.text().strip(), mat.currentText(),
                [e.text().strip().upper() for e in datums])

    def insert_datum(self):
        """Insert Datum Feature: the datum letter in its frame, in the note (the sheet's next datum label unless
        another is typed; the label is not used up)."""
        from . import drawpmparts as PP
        letter = PP.ASK.pop("datum", None)
        if letter is None:
            letter, ok = QtWidgets.QInputDialog.getText(Gui.getMainWindow(), "Datum Feature", "Label:",
                                                        QtWidgets.QLineEdit.Normal, peek_datum(self.page))
            if not ok:
                return
        letter = str(letter).strip().upper()
        if letter:
            self.text.insertPlainText("|%s|" % letter)

    def insert_finish(self):
        """The surface finish symbol and its roughness typed into the note."""
        from . import drawpmparts as PP
        spec = PP.ASK.pop("finish", None)
        if spec is None:
            dlg = QtWidgets.QDialog(Gui.getMainWindow())
            dlg.setObjectName("SWNoteFinishDialog")
            dlg.setWindowTitle("Surface Finish")
            g = QtWidgets.QGridLayout(dlg)
            kind = QtWidgets.QComboBox(dlg)
            kind.setObjectName("SWNoteFinishSymbol")
            kind.addItems(ROUGH_SYMBOLS)
            val = QtWidgets.QLineEdit("3.2", dlg)
            val.setObjectName("SWNoteFinishRoughness")
            lay = QtWidgets.QComboBox(dlg)
            lay.setObjectName("SWNoteFinishLay")
            lay.addItems([n for n, _ in LAYS])
            for n, (lab, w) in enumerate((("Symbol:", kind), ("Maximum roughness:", val), ("Lay direction:", lay))):
                g.addWidget(QtWidgets.QLabel(lab, dlg), n, 0)
                g.addWidget(w, n, 1)
            bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, dlg)
            bb.accepted.connect(dlg.accept)
            bb.rejected.connect(dlg.reject)
            g.addWidget(bb, 3, 0, 1, 2)
            if not dlg.exec_():
                return
            spec = (kind.currentText(), val.text().strip(), lay.currentText())
        kind, value, lay = (tuple(spec) + ("None",))[:3]
        mark = {"Basic": "\u221a", "Machining Required": "\u2207", "Machining Prohibited": "\u221a\u25cb"}.get(kind, "\u221a")
        text = mark + (value or "") + (dict(LAYS).get(lay, "") or "")
        self.text.insertPlainText(text)

    def _pick_hole(self, p):
        """Insert Hole Callout: the clicked hole's callout text into the note."""
        view, hit = circle_under(self.page, p, 2.0)
        if view is None:
            self.say("Click the edge of a hole inside a drawing view.")
            return True
        k = DV.view_scale(view)
        if hit is None:
            self.say("Click on a hole's edge.")
            return True
        _i, c, r = hit
        text = hole_text(view, c, r)
        text = re.sub(r"%\.(\d)w", lambda m: ("%%.%df" % int(m.group(1))) % (2 * r), text)
        text = text.replace("%w", "%g" % (2 * r))
        self.text.insertPlainText(text)
        self.hole_button.setChecked(False)
        self.say("Hole callout added to the note. Type more, or click where the note goes.")
        return True

    def _pick_format(self, p):
        """Format Painter: the clicked note's format (text, border, leader) copied to this note."""
        import json
        best, near = None, 1e9
        for o in self.page.Views:
            if getattr(o, "SWAnnotation", "") != "Note" or "SWNoteOptions" not in o.PropertiesList:
                continue
            if o is self.last:
                continue
            dd = math.hypot(float(o.X) - p[0], float(o.Y) - p[1])
            if dd < near:
                best, near = o, dd
        if best is None or near > 30:
            self.say("Click a note on the sheet.")
            return True
        try:
            f = json.loads(best.SWNoteOptions)
        except Exception:
            f = {}
        self.load_format(f)
        self.painter.setChecked(False)
        self.say("Format copied from %s." % best.Label)
        return True

    def load_format(self, f):
        def pick(group, text):
            for b in group.buttons():
                if b.text() == text:
                    b.setChecked(True)
        if "size" in f:
            self.font_size.setValue(float(f["size"]))
        if "angle" in f:
            self.angle.setValue(float(f["angle"]))
        if "align" in f:
            pick(self.align, f["align"])
        if "border" in f:
            self.border.setCurrentText(f["border"])
        if "border_size" in f:
            self.border_size.setCurrentText(f["border_size"])
        if "pad" in f:
            self.pad.setValue(float(f["pad"]))
        if "upper" in f:
            self.upper.setChecked(bool(f["upper"]))
        if f.get("wrap"):
            self.wrap.setChecked(True)
            self.wrap_width.setValue(float(f["wrap"]))
        if f.get("leader_style") in ("Straight", "Bent", "Underlined"):
            pick(self.leader_style, f["leader_style"])
        if f.get("leader_style") == "Spline":
            pick(self.leader_kind, "Spline Leader")
            self.pick_leader()
        if "attach" in f:
            pick(self.attach, f["attach"])
        if f.get("font") and f["font"] != "osifont, Arial" and getattr(self, "doc_font", None) is not None:
            self.doc_font.setChecked(False)         # the picked font (Choose Font) comes along
            self.font_family.setText(f["font"])
            look = f.get("look", "") or ""
            m = re.search(r'letter-spacing="([\d.]+)"', look)
            self.font_more = dict(style=("Bold " if "bold" in look else "") + ("Italic" if "italic" in look else "")
                                  or "Regular", space=float(m.group(1)) if m else 0.0,
                                  strike="line-through" in look, underline='underline' in look)
            self.font_more["style"] = self.font_more["style"].strip()
        self.retext()

    def sheet_move(self, p):
        try:
            busy = getattr(self, "editing", None) is not None or self.hole_button.isChecked() \
                or self.painter.isChecked()
            note_ghost(self, None if busy else p)
        except Exception as _fw_err:
            _fw_log("drawannot.py:note ghost", _fw_err)

    def place(self, p, tip):
        try:
            note_ghost(self, None)             # the placed note takes the ghost's place
        except Exception as _fw_err:
            _fw_log("drawannot.py:note ghost off", _fw_err)
        self._attach_tip = tip
        text = self.note_text()
        body, reach = note_svg(text, p, tip, self.arrow.currentText(), doc=self.doc, **self.fmt())
        s = svg_symbol(self.page, "Note", body, reach, p, "Note%d" % (1 + len(
            [o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "Note"])), "Note")
        s.addProperty("App::PropertyString", "SWText", "FreeCAD", "note text")
        s.SWText = self.text.toPlainText() or "Note"
        s.addProperty("App::PropertyVector", "SWTip", "FreeCAD", "leader point")
        s.SWTip = V(tip[0], tip[1], 0) if tip else V(0, 0, -1)
        s.addProperty("App::PropertyString", "SWNoteFormat", "FreeCAD", "alignment, angle, height, border")
        self._store(s)
        if self.hyperlink:
            s.addProperty("App::PropertyString", "SWHyperlink", "FreeCAD", "hyperlink")
            s.SWHyperlink = self.hyperlink
        try:
            s.LockPosition = self.lock.isChecked()
        except Exception as _fw_err:
            _fw_log("drawannot.py:4525", _fw_err)
        from . import drawpmparts as PP
        if PP.layer_of(self) != PP.NONE_LAYER:
            PP.apply_layer(s, PP.layer_of(self))
        self.last = s
        self._show_xy()
        self._empty[s.Name] = not self.text.toPlainText().strip()
        # SolidWorks: the click opens the note for typing; here the keys go to the Text box, which writes the note
        QtCore.QTimer.singleShot(0, self._type_here)
        return s

    def _type_here(self):
        try:
            self.text.setFocus(QtCore.Qt.OtherFocusReason)
            self.text.selectAll()
        except RuntimeError as _fw_err:
            _fw_log("drawannot.py:note focus", _fw_err)

    @property
    def _empty(self):
        return self.__dict__.setdefault("_empty_notes", {})

    def _store(self, s):
        import json
        f = self.fmt()
        s.SWNoteFormat = "%s|%g|%g|%s" % (f["align"], f["angle"], f["size"], f["border"])
        if "SWNoteOptions" not in s.PropertiesList:
            s.addProperty("App::PropertyString", "SWNoteOptions", "FreeCAD", "the Note PM's other options")
        s.SWNoteOptions = json.dumps(f)

    def _show_xy(self):
        s = self.last
        for w, v in ((self.px, float(s.X)), (self.py, float(s.Y))):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        if getattr(self, "xy_box", None) is not None:
            self.xy_box.show()

    def reposition(self, *_):
        s = self.last
        if s is None:
            return
        dx, dy = self.px.value() - float(s.X), self.py.value() - float(s.Y)
        s.X, s.Y = self.px.value(), self.py.value()
        if s.SWTip.z >= 0 and drawleaderstay.enabled():
            return self.retext()                # SolidWorks: the text goes there, its leader's end stays
        if s.SWTip.z >= 0:
            s.SWTip = V(s.SWTip.x + dx, s.SWTip.y + dy, 0)
        self.doc.recompute()

    def relock(self, on):
        for s in self.made:
            try:
                s.LockPosition = bool(on)
            except Exception as _fw_err:
                _fw_log("drawannot.py:4564", _fw_err)

    def insert_hyperlink(self):
        from . import drawpmparts as PP
        url = PP.ASK.pop("hyperlink", None)
        if url is None:
            url, ok = QtWidgets.QInputDialog.getText(Gui.getMainWindow(), "Insert Hyperlink", "Address:",
                                                     text=self.hyperlink)
            if not ok:
                return
        self.hyperlink = url.strip()
        if self.last is not None:
            if "SWHyperlink" not in self.last.PropertiesList:
                self.last.addProperty("App::PropertyString", "SWHyperlink", "FreeCAD", "hyperlink")
            self.last.SWHyperlink = self.hyperlink
        if not self.text.toPlainText().strip():
            self.text.setPlainText(self.hyperlink)
        self.retext()

    def link_property(self):
        """Link to Property (SolidWorks' dialog): the property of the current document, of the model found in the
        sheet's view or in the view the note is attached to, or of the component it is attached to."""
        from . import drawpmparts as PP
        pick = PP.ASK.pop("property", None)
        if pick is None:
            dlg = LinkPropertyDialog(self.page, getattr(self, "tip", None))
            dlg.on_pick = self._insert_link              # Keep Visible: each OK links one more
            self.link_dialog = dlg
            if dlg.exec() != QtWidgets.QDialog.Accepted:
                return
            pick = dlg.choice()
        self._insert_link(pick)

    def _insert_link(self, pick):
        where, _, key = pick.partition("  ")
        token = '$%s:"%s"' % (LINK_SOURCES.get(where, "PRP"), key.strip())
        self.text.insertPlainText(token)

    def add_symbol(self):
        from . import drawpmparts as PP
        pick = PP.ASK.pop("symbol", None)
        if pick is None:
            dlg = SymbolLibraryDialog()
            if dlg.exec() != QtWidgets.QDialog.Accepted:
                return
            ch = dlg.symbol()
        else:
            ch = pick.split("  ")[0] if "  " in pick else library_symbol(pick)
        if ch:
            self.text.insertPlainText(ch)

    def retext(self):
        s = self.last
        if s is None:
            return
        tip = (s.SWTip.x, s.SWTip.y) if s.SWTip.z >= 0 else None
        self._attach_tip = tip
        text, f = self.note_text(), dict(self.fmt(), doc=self.doc)
        # counted from the note as it was when the page got it (or as it was moved to since): letter by letter, a shorter
        # text would bring its middle to the other side of the leader's tip, and the note would go on from there
        if getattr(self, "_put_at", None) != (s.Name, float(s.X), float(s.Y)):
            self._was = (s.Symbol, (float(s.X), float(s.Y)), aligned_as(s, f["align"]))
        at = note_place(s, text, tip, f, self._was)
        body, reach = note_svg(text, at, tip, self.arrow.currentText(), **f)
        self._store(s)
        s.Symbol = with_font(symbol_svg(body, reach), doc_font(self.doc))
        _put_note(s, at)
        self._put_at = (s.Name, float(s.X), float(s.Y))
        self._show_xy()
        s.SWText = self.text.toPlainText() or "Note"
        if self.text.toPlainText().strip():
            self._empty[s.Name] = False
        if getattr(s, "SWLayer", ""):
            from . import drawpmparts as PP
            PP.apply_layer(s)
        self.doc.recompute()

    def finish(self):
        from . import drawpmparts as PP
        # a note clicked in but never typed is left out, as SolidWorks drops an empty note
        for name, empty in list(self._empty.items()):
            o = self.doc.getObject(name)
            if empty and o is not None:
                try:
                    if o in self.made:
                        self.made.remove(o)
                    self.doc.removeObject(name)
                except Exception as _fw_err:
                    _fw_log("drawannot.py:empty note", _fw_err)
        PP.finish_layers(self)


NOTE_EDIT = []      # the Note PM opened on a picked note


def edit_note(s, page=None):
    """SolidWorks: picking a note on the sheet opens the Note PM on it (text, format, Parameters X / Y)."""
    import json
    if page is None:
        page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = NotePanel(page)
    pn.editing = s                  # pn.last stays None until the page shows the note: nothing is drawn again
    pn.text.blockSignals(True)
    pn.text.setPlainText(str(getattr(s, "SWText", "") or ""))
    pn.text.blockSignals(False)
    try:
        f = json.loads(s.SWNoteOptions) if "SWNoteOptions" in s.PropertiesList else {}
    except Exception:
        f = {}
    if f:
        pn.load_format(f)
    pn.last = s
    pn._show_xy()
    pn.say("Edit the note's text and options, then OK.")
    D.show_picked(pn, s)
    NOTE_EDIT[:] = [pn]
    return pn


class BalloonPanel(_AnnotPanel):
    TITLE = "Balloon"
    PIXMAP = "TechDraw_Balloon"
    AGAIN = "Balloon placed. Click an edge for the next one, or OK."
    SHAPES = BALLOON_SHAPES     # SolidWorks' list order (Circular picked)

    def build(self):
        from . import drawpmparts as PP
        self.say("If you need to order balloons sequentially, a Bill of Materials is required.\n"
                 "To insert flag notes in balloons, select Flag Note Bank.\n"
                 "Click on the part in a view, then where the balloon goes.")
        # SolidWorks: Flag Note Bank (folded group, first): the balloon shows a flag note of the sheet's bank
        self.flag_box = QtWidgets.QGroupBox("Flag Note Bank", self.form)
        self.flag_box.setObjectName("SWBalloonFlagBank")
        self.flag_box.setCheckable(True)
        self.flag_box.setChecked(False)
        fl = QtWidgets.QVBoxLayout(self.flag_box)
        self.flag_note = QtWidgets.QComboBox(self.flag_box)
        self.flag_note.setObjectName("SWBalloonFlagNote")
        fl.addWidget(self.flag_note)
        self.flag_none = QtWidgets.QLabel("The sheet has no flag note bank: add one with Annotations > Flag Note.",
                                          self.flag_box)
        self.flag_none.setWordWrap(True)
        fl.addWidget(self.flag_none)
        self.lay.addWidget(self.flag_box)
        self.fill_flags()
        DL.fold(self.flag_box)
        self.flag_box.toggled.connect(lambda on: on and self.fill_flags())
        PP.style_group(self)
        box, lay = D._group("Settings", self.form)
        self.shape = QtWidgets.QComboBox(box)
        self.shape.setObjectName("SWBalloonStyle")
        self.shape.addItems(self.SHAPES)
        self.shape.setCurrentText("Circular")
        lay.addWidget(self.shape)
        self.kind = QtWidgets.QComboBox(box)
        self.kind.setObjectName("SWBalloonText")
        # SolidWorks' Balloon text list (Component Reference and Spool reference have no source here)
        self.kind.addItems(["Text", "Item Number", "Quantity", "Custom Properties", "Part Number (BOM)", "File Name"])
        self.kind.setCurrentText("Item Number")
        self.fit = QtWidgets.QComboBox(box)
        self.fit.setObjectName("SWBalloonSize")
        self.fit.addItems(BALLOON_SIZES)
        self.fit.setCurrentText("2 Characters")
        lay.addWidget(self.fit)
        self.pad = QtWidgets.QDoubleSpinBox(box)
        self.pad.setObjectName("SWBalloonPadding")
        self.pad.setRange(0, 50)
        self.pad.setValue(1.5)
        self.pad.setPrefix("Padding: ")
        self.pad.setSuffix("mm")
        self.user = QtWidgets.QDoubleSpinBox(box)
        self.user.setObjectName("SWBalloonUser")
        self.user.setRange(1, 200)
        self.user.setValue(10.0)
        self.user.setPrefix("User defined: ")
        self.user.setSuffix("mm")
        self.fit.currentTextChanged.connect(lambda t: DL.row(self.user, t == "User Defined"))
        lay.addWidget(self.pad)
        lay.addWidget(self.user)
        lay.addWidget(QtWidgets.QLabel("Balloon text:", box))
        lay.addWidget(self.kind)
        self.custom = QtWidgets.QLineEdit(box)
        self.custom.setObjectName("SWBalloonCustom")
        lay.addWidget(self.custom)
        lay.addWidget(QtWidgets.QLabel("Lower text:", box))
        self.lower_kind = QtWidgets.QComboBox(box)
        self.lower_kind.setObjectName("SWBalloonLowerText")
        self.lower_kind.addItems(["Text", "Item Number", "Quantity", "Custom Properties", "Part Number (BOM)",
                                  "File Name"])
        self.lower_kind.setCurrentText("Quantity")
        self.lower_custom = QtWidgets.QLineEdit(box)
        self.lower_custom.setObjectName("SWBalloonLowerCustom")
        lay.addWidget(self.lower_kind)
        lay.addWidget(self.lower_custom)
        self.lay.addWidget(box)
        self.lower_label = lay.itemAt(lay.indexOf(self.lower_kind) - 1).widget()

        def reshow(*_):
            # only what the settings use shows (SolidWorks): the text or property name for Text / Custom Property,
            # the lower text for a split balloon
            split = self.shape.currentText() == "Circular Split Line"
            self.custom.setVisible(self.kind.currentText() in ("Text", "Custom Property", "Custom Properties"))
            for w in (self.lower_label, self.lower_kind):
                w.setVisible(split)
            self.lower_custom.setVisible(split and self.lower_kind.currentText() in ("Text", "Custom Property",
                                                                                       "Custom Properties"))
        for w in (self.shape, self.kind, self.lower_kind):
            w.currentTextChanged.connect(reshow)
        reshow()
        DL.row(self.user, self.fit.currentText() == "User Defined")
        self.qty = QtWidgets.QGroupBox("Quantity", self.form)
        self.qty.setObjectName("SWBalloonQuantity")
        self.qty.setCheckable(True)
        self.qty.setChecked(False)
        ql = QtWidgets.QVBoxLayout(self.qty)
        row = QtWidgets.QHBoxLayout()
        self.qty_place = QtWidgets.QButtonGroup(self.qty)
        for n, name in enumerate(("Left", "Right", "Top", "Bottom")):
            b = QtWidgets.QToolButton(self.qty)
            b.setText(name)
            b.setToolTip("Quantity " + name)
            b.setCheckable(True)
            b.setObjectName("SWBalloonQty" + name)
            b.setChecked(name == "Right")
            self.qty_place.addButton(b, n)
            row.addWidget(b)
        ql.addLayout(row)
        ql.addWidget(QtWidgets.QLabel("Quantity denotation:", self.qty))
        self.qty_denote = QtWidgets.QComboBox(self.qty)
        self.qty_denote.setObjectName("SWBalloonQtyDenote")
        self.qty_denote.addItems(QTY_DENOTATIONS)
        ql.addWidget(self.qty_denote)
        self.qty_override = QtWidgets.QCheckBox("Override value:", self.qty)
        self.qty_override.setObjectName("SWBalloonQtyOverride")
        self.qty_value = QtWidgets.QLineEdit(self.qty)
        self.qty_value.setObjectName("SWBalloonQtyValue")
        DL.sets(self.qty_override, True, self.qty_value)     # typing a value turns Override value on
        ql.addWidget(self.qty_override)
        ql.addWidget(self.qty_value)
        self.lay.addWidget(self.qty)
        DL.fold(self.qty)
        PP.layer_group(self)
        self.leader = QtWidgets.QCheckBox("Leader", self.form)
        self.leader.setChecked(True)
        self.leader.hide()
        self.tip = None

    def fill_flags(self):
        cur = self.flag_note.currentText()
        self.flag_note.clear()
        self._flags = _balloon_flags(self.doc)
        for lab, _b, _n in self._flags:
            self.flag_note.addItem(lab)
        if cur:
            self.flag_note.setCurrentText(cur)
        self.flag_note.setVisible(bool(self._flags))
        self.flag_none.setVisible(not self._flags)

    def flag_pick(self):
        """(bank, index) of the flag note picked in Flag Note Bank, else None."""
        if not self.flag_box.isChecked():
            return None
        i = self.flag_note.currentIndex()
        flags = getattr(self, "_flags", [])
        return (flags[i][1], flags[i][2]) if 0 <= i < len(flags) else None

    def sheet_click(self, p):
        if self.tip is None:
            view = DV.any_view_at(self.page, p)
            if view is None:
                self.say("Click on the part inside a drawing view.")
                return True
            self.tip = (p, view)
            self.say("Click where the balloon goes.")
            return True
        (tip, view), self.tip = self.tip, None
        flag = self.flag_pick()
        if flag is not None:
            from . import drawflagnotes as FN
            b = FN.place_flag(self.page, flag[0], flag[1], p, tip)
            if b is not None:
                self.made.append(b)
                self.doc.recompute()
            self.say(self.AGAIN)
            return True
        qty = None
        if self.qty.isChecked():
            qty = (self.qty_place.checkedButton().text(), self.qty_denote.currentText(),
                   self.qty_value.text().strip() if self.qty_override.isChecked() else "")
        b = make_balloon(self.page, view, tip, p, self.shape.currentText(), None, self.fit.currentText(),
                         self.kind.currentText(), self.custom.text(), self.lower_kind.currentText(),
                         self.lower_custom.text(), self.pad.value(), self.user.value(), qty)
        self.made.append(b)
        from . import drawpmparts as PP
        if PP.layer_of(self) != PP.NONE_LAYER:
            PP.apply_layer(b, PP.layer_of(self))
        self.doc.recompute()
        self.say(self.AGAIN)
        return True


def _balloon_flags(doc):
    """[(label, bank, index)] of every flag note of doc's flag note banks."""
    out = []
    try:
        from . import drawflagnotes as FN
        banks = FN.banks(doc)
        for bank in banks:
            for n, e in enumerate(FN.entries(bank)):
                lab = "%d  %s" % (n + 1, e.get("text", ""))
                out.append(((bank.Label + ": " + lab) if len(banks) > 1 else lab, bank, n))
    except Exception as _fw_err:
        _fw_log("drawannot.py:balloon flags", _fw_err)
    return out


def quantity(view, item):
    """How many of balloon item number item the view's assembly has (the BOM's QTY.), or its weldment (the cut list's)."""
    try:
        from . import drawmemberballoon, drawtables
        members = drawmemberballoon.count(view, item)
        if members:
            return members
        for row in drawtables.bom_rows(view)[1:]:
            if str(row[0]) == str(item):
                return str(row[3])
    except Exception as _fw_err:
        _fw_log("drawannot.py:4764", _fw_err)
    return "1"


def _component_object(view, comp):
    """The assembly component comp (an object, or its name in the view's assembly), else None."""
    if comp is None or not isinstance(comp, str):
        return comp
    try:
        from . import asmdrawing as AD
        asm = AD.behind(view)[1]
        return asm.Document.getObject(comp) if asm is not None else None
    except Exception as _fw_err:
        _fw_log("drawannot.py:_component_object", _fw_err)
        return None


def bom_part_number(view, item):
    """Part Number (BOM): the PART NUMBER cell of the sheet's Bill of Materials row with this ITEM NO."""
    try:
        from . import drawtables as DT
        page = next((o for o in view.InList if o.TypeId == "TechDraw::DrawPage"), None)
        boms = [o for o in (page.Views if page is not None else []) if getattr(o, "SWTable", "") == "BOM"]
        for t in boms:
            rows = DT.rows_of(t)
            head = [str(c).strip().upper() for c in (rows[0] if rows else [])]
            if "ITEM NO." not in head or "PART NUMBER" not in head:
                continue
            i, j = head.index("ITEM NO."), head.index("PART NUMBER")
            for r in rows[1:]:
                if len(r) > max(i, j) and str(r[i]).strip() == str(item).strip():
                    return str(r[j])
    except Exception as e:
        _fw_log("bom_part_number", e)
    return ""


def _balloon_text(view, item, kind, custom, comp=None):
    if kind == "Quantity":
        return quantity(view, item)
    if kind == "Text":
        return custom
    if kind == "Part Number (BOM)":
        return bom_part_number(view, item)
    if kind == "Custom Properties":
        kind = "Custom Property"
    if kind in ("Custom Property", "File Name"):
        # the model's property (custom: its name) or its file name, as the BOM's PART NUMBER; on an assembly
        # the ballooned component's own (SolidWorks), not the assembly's
        src = DV.source_shapes(view)
        doc = src[0].Document if src else None
        base = _component_object(view, comp)
        base = (getattr(base, "LinkedObject", None) or base) if base is not None else None
        if base is not None:
            if base.Document is not doc:
                doc = base.Document
            elif kind == "File Name":
                return base.Label
        if doc is None:
            return ""
        if kind == "File Name":
            import os
            return os.path.splitext(os.path.basename(doc.FileName or ""))[0] or doc.Label
        try:
            meta = dict(doc.Meta)
        except Exception:
            meta = {}
        return str(meta.get(custom, "") or getattr(doc, custom, "") or "")
    return item


def cut_list_number(page, view, p):
    """SolidWorks' cut list balloon: on a weldment view with a Weldment Cut List table, the balloon shows the
    ITEM NO. of the body under the click (identical bodies share one), else None."""
    shapes = DV.source_shapes(view)
    tables = [o for o in page.Document.Objects if getattr(o, "SWTable", "") == "CutList"]
    if not tables:
        return None
    if not any(getattr(o, "SWTableView", "") == view.Name for o in tables):
        # another view of the same weldment (a cut-list-item view): the sheet's cut list numbers it too
        others = [page.Document.getObject(getattr(o, "SWTableView", "") or "") for o in tables]
        docs = {s.Document.Name for v in others if v is not None for s in DV.source_shapes(v)}
        if not shapes or shapes[0].Document.Name not in docs:
            return None
    if not shapes:
        return None
    try:
        from . import drawmemberballoon
        rows = drawmemberballoon.members(view)      # (kept while the shapes are the same: working them out takes long)
        return drawmemberballoon._at(view, p, rows)[0][1] if rows else None
    except Exception as _fw_err:
        _fw_log("drawannot.py:4848", _fw_err)
        return None


def make_balloon(page, view, tip, at, shape="Circular", text=None, fit="2 Characters", kind="Item Number",
                 custom="", lower_kind="Quantity", lower_custom="", pad=1.5, user=10.0, qty=None, component=None,
                 cut_item=None):
    """qty: None, or (placement, denotation, override value or "") for the Quantity group. component: the
    assembly component's name the balloon is for (Auto Balloon): it keeps that component's item number, as
    SolidWorks' balloons stay attached to their component, wherever its leader ends."""
    own = item_of_component(view, component) if component else None
    by_hand = component is None and text is None
    if own:
        item, comp = own, component
    else:
        item, comp = item_number(view, tip)
    if comp is None:
        cl = cut_item or cut_list_number(page, view, tip)     # cut_item: Auto Balloon's own cut list item
        if cl:
            item = cl
    text = text or _balloon_text(view, item, kind, custom, comp) or item
    lower = _balloon_text(view, item, lower_kind, lower_custom, comp) if shape == "Circular Split Line" else ""
    at, line = magnetic_snap(page, at)
    qtext, place = "", "Right"
    if qty:
        place, denote, value = qty
        qtext = _qty_text(value or quantity(view, item), denote)
    body, reach = balloon_svg(text, at, tip, "" if shape == "None" else shape, fit=fit, lower=lower, pad=pad,
                              user=user, qty=qtext, qty_place=place)
    b = svg_symbol(page, "Balloon", body, reach, at, "Balloon%d" % (1 + len(
        [o for o in page.Document.Objects if getattr(o, "SWAnnotation", "") == "Balloon"])), "Balloon")
    b.addProperty("App::PropertyString", "SWItem", "FreeCAD", "balloon text (item number)")
    b.SWItem = text
    b.addProperty("App::PropertyString", "SWView", "FreeCAD", "the view it points into")
    b.SWView = view.Name
    b.addProperty("App::PropertyString", "SWBalloonLower", "FreeCAD", "split balloon lower text")
    b.SWBalloonLower = lower
    b.addProperty("App::PropertyString", "SWBalloonShape", "FreeCAD", "balloon style")
    b.SWBalloonShape = shape
    b.addProperty("App::PropertyString", "SWBalloonTip", "FreeCAD", "where its leader ends (sheet mm)")
    b.SWBalloonTip = "%.3f,%.3f,%.3f,%.3f" % (float(tip[0]), float(tip[1]), float(at[0]), float(at[1]))
    b.addProperty("App::PropertyString", "SWBalloonKind", "FreeCAD", "balloon text kind")
    b.SWBalloonKind = kind if text == item else "Text"
    if component:
        b.addProperty("App::PropertyString", "SWBalloonComponent", "FreeCAD", "the component it is attached to")
        b.SWBalloonComponent = component
    if qtext:
        b.addProperty("App::PropertyString", "SWBalloonQuantity", "FreeCAD", "quantity text beside it")
        b.SWBalloonQuantity = qtext
    if BALLOON_TEXT_REFRESH:
        # what each text shows, so refresh_balloon_texts can make it again when the BOM changes
        for prop, value in (("SWBalloonTextKind", kind if text == item or text == _balloon_text(
                                view, item, kind, custom, comp) else "Text"),
                            ("SWBalloonTextCustom", custom),
                            ("SWBalloonLowerKind", lower_kind if shape == "Circular Split Line" else ""),
                            ("SWBalloonLowerCustom", lower_custom if shape == "Circular Split Line" else ""),
                            ("SWBalloonQtyDenote", qty[1] if qty else ""),
                            ("SWBalloonQtyValue", (qty[2] or "") if qty else "")):
            b.addProperty("App::PropertyString", prop, "FreeCAD", "balloon text source")
            b.setPropertyStatus(prop, ["Hidden"])
            setattr(b, prop, str(value))
    join_magnetic(line, b)
    drawballoonfollow.made(b, comp if by_hand else None, tip)
    return b


# Balloon texts that come from the BOM (upper or split-line lower text: Quantity, Part Number (BOM), Custom
# Property, File Name; the quantity beside the balloon) made again when the BOM or the assembly changes, as
# SOLIDWORKS keeps them. Off: only Item Number balloons follow (refresh_balloons).
BALLOON_TEXT_REFRESH = True
_TEXT_RE = re.compile(r"(<text\b[^>]*>)(.*?)(</text>)", re.S)
LIVE_KINDS = ("Item Number", "Quantity", "Part Number (BOM)", "Custom Property", "Custom Properties", "File Name")


def balloon_text_slots(symbol, shape, has_qty):
    """{"upper"/"lower"/"qty": index of its <text> in the balloon's svg}, else None when the svg is not laid out
    as balloon_svg makes it."""
    n = len(_TEXT_RE.findall(symbol or ""))
    want = (2 if shape == "Circular Split Line" else 1) + (1 if has_qty else 0)
    if n != want:
        return None
    slots = {"upper": 0}
    if shape == "Circular Split Line":
        slots["lower"] = 1
    if has_qty:
        slots["qty"] = n - 1
    return slots


def set_balloon_texts(symbol, texts):
    """symbol with its <text> number i holding texts[i] (escaped), the others as they are."""
    count = [-1]

    def one(m):
        count[0] += 1
        if count[0] in texts:
            return m.group(1) + _esc(texts[count[0]]) + m.group(3)
        return m.group(0)
    return _TEXT_RE.sub(one, symbol)


def balloon_text_changes(b, item, text_of, qty_of):
    """{text index: new text} of balloon b for BOM item number item (text_of(kind, custom) gives a kind's text,
    qty_of() the item's quantity), and the property values to keep with them; ({}, {}) when nothing changed."""
    upper_kind, lower_kind = getattr(b, "SWBalloonTextKind", ""), getattr(b, "SWBalloonLowerKind", "")
    denote, fixed = getattr(b, "SWBalloonQtyDenote", ""), getattr(b, "SWBalloonQtyValue", "")
    qty_now = getattr(b, "SWBalloonQuantity", "") or ""
    slots = balloon_text_slots(b.Symbol, getattr(b, "SWBalloonShape", ""), bool(qty_now))
    if slots is None:
        return {}, {}
    shown = [m.group(2) for m in _TEXT_RE.finditer(b.Symbol)]

    def mine(slot, prop):
        """The text in that slot is still the one kept in prop (not edited some other way)."""
        return shown[slots[slot]] == _esc(getattr(b, prop, "") or "")
    new, props = {}, {}
    if upper_kind in LIVE_KINDS and upper_kind != "Item Number":      # Item Number: refresh_balloons' own job
        text = text_of(upper_kind, getattr(b, "SWBalloonTextCustom", ""))
        if text and text != getattr(b, "SWItem", "") and mine("upper", "SWItem"):
            new[slots["upper"]], props["SWItem"] = text, text
    if "lower" in slots and lower_kind in LIVE_KINDS:
        lower = item if lower_kind == "Item Number" else text_of(lower_kind, getattr(b, "SWBalloonLowerCustom", ""))
        if lower is not None and lower != getattr(b, "SWBalloonLower", "") and mine("lower", "SWBalloonLower"):
            new[slots["lower"]], props["SWBalloonLower"] = lower, lower
    if "qty" in slots and denote and not fixed:
        qtext = _qty_text(qty_of(), denote)
        if qtext != qty_now and mine("qty", "SWBalloonQuantity"):
            new[slots["qty"]], props["SWBalloonQuantity"] = qtext, qtext
    return new, props


def refresh_balloon_texts(doc, page=None):
    """The balloons whose texts come from the BOM, their texts made again (only those that changed). Returns the
    balloons changed."""
    changed = []
    if not BALLOON_TEXT_REFRESH:
        return changed
    for b in list(doc.Objects):
        if getattr(b, "SWAnnotation", "") != "Balloon" or "SWBalloonTextKind" not in b.PropertiesList:
            continue
        if page is not None and b not in page.Views:
            continue
        view = doc.getObject(getattr(b, "SWView", "") or "")
        tip = balloon_tip(b)
        if view is None or tip is None:
            continue
        cname = drawballoonfollow.named(b, view)
        if cname and _component_gone(view, cname):
            continue                        # drawmaint paints it; its texts stay as they were
        try:
            own = item_of_component(view, cname)
            item, comp = (own, cname) if own else item_number(view, tip)
            if not item or comp is None:
                continue
            new, props = balloon_text_changes(
                b, item, lambda kind, custom: _balloon_text(view, item, kind, custom, comp),
                lambda: quantity(view, item))
        except Exception as _fw_err:
            _fw_log("drawannot.py:refresh_balloon_texts", _fw_err)
            continue
        if not new:
            continue
        b.Symbol = set_balloon_texts(b.Symbol, new)
        for k, v in props.items():
            setattr(b, k, v)
        changed.append(b)
    return changed


def balloon_tip(b):
    """Where the balloon's leader ends now (sheet mm): its tip as made, moved with the balloon."""
    try:
        v = [float(x) for x in (getattr(b, "SWBalloonTip", "") or "").split(",")]
    except ValueError:
        return None
    if len(v) == 2:
        return v[0], v[1]
    if len(v) == 4:
        return v[0] + float(b.X) - v[2], v[1] + float(b.Y) - v[3]
    return None


def item_of_component(view, name):
    """The item number of the assembly component called name in view (as the BOM numbers it), else None."""
    if not name:
        return None
    try:
        from . import asmdrawing as AD
        asm = AD.behind(view)[1]
        if asm is not None:
            comp = asm.Document.getObject(name)
            if comp is None:
                return None
            pn = AD.part_number(comp, asm)
            own = getattr(view, "SWBalloonNumbers", "") or ""
            if own and _view_bom(view) is None:        # Auto Balloon's Item Numbers, no BOM yet
                import json
                got = json.loads(own).get(pn)
                if got:
                    return str(got)
            nums = AD.bom_numbers(view)
            if pn in nums:
                return str(nums[pn])
            order = []
            for c in AD.ac.components(asm):
                n = AD.part_number(c, asm)
                if n not in order:
                    order.append(n)
            return str(order.index(pn) + 1) if pn in order else None
    except Exception as _fw_err:
        _fw_log("drawannot.py:4913", _fw_err)
    order = []
    for o in DV.source_shapes(view):
        if getattr(o, "TypeId", "") != "Assembly::AssemblyObject":
            continue
        for c, key, _sh, _box in _components(o):
            if key not in order:
                order.append(key)
            if c.Name == name:
                return str(order.index(key) + 1)
    return None


def _component_gone(view, name):
    """True when view shows assemblies and none of them has the component name any more."""
    asms = [o for o in DV.source_shapes(view) if o.TypeId == "Assembly::AssemblyObject"]
    if not asms:
        return False
    for a in asms:
        c = a.Document.getObject(name)
        if c is not None and c in a.OutList:
            return False
    return True


def refresh_balloons(doc, page=None):
    """SolidWorks' balloons follow the BOM: an Item Number balloon whose part now has another item number
    (Sort..., renumbered, item number edited) shows the new one. Returns the balloons changed."""
    changed, gone = [], []
    for b in list(doc.Objects):
        if getattr(b, "SWAnnotation", "") != "Balloon" or getattr(b, "SWBalloonKind", "") != "Item Number":
            continue
        if page is not None and b not in page.Views:
            continue
        view = doc.getObject(getattr(b, "SWView", "") or "")
        tip = balloon_tip(b)
        if view is None or tip is None:
            continue
        cname = drawballoonfollow.named(b, view)
        if cname and _component_gone(view, cname):
            gone.append(cname)              # SolidWorks: a deleted component's balloon dangles with its item
            continue                        # number (drawmaint paints it); it never takes another part's
        try:
            own = item_of_component(view, cname)
            if own:                         # attached to its component: no pick needed
                item, comp = own, cname
            else:
                item, comp = item_number(view, tip)
        except Exception as _fw_err:
            _fw_log("drawannot.py:5004", _fw_err)
            continue
        old = getattr(b, "SWItem", "")
        if comp is None or not item or item == old:
            continue
        key = ">%s</text>" % _esc(old)
        if key in b.Symbol:
            b.Symbol = b.Symbol.replace(key, ">%s</text>" % _esc(item), 1)
            b.SWItem = item
            changed.append(b)
    try:
        changed += [b for b in refresh_balloon_texts(doc, page) if b not in changed]
    except Exception as _fw_err:
        _fw_log("drawannot.py:refresh texts", _fw_err)
    if changed:
        doc.recompute()
    return changed


def auto_balloon(page, view, layout="Square", shape="Circular", ignore_multiple=True, magnetic=False,
                 fit="2 Characters", kind="Item Number", attach="Faces", custom="", lower_kind="Quantity",
                 lower_custom="", user=10.0, start=None, step=None, sequential=False):
    """Auto Balloon: one balloon per part (per component of an assembly) of view, laid out round it.
    start / step / sequential (Item Numbers: Start at, Increment, Order sequentially): see number_items.
    attach (Leader attachment): Faces, the leader ends inside the part; Edges, on the part's edge nearest its
    middle."""
    shapes = DV.source_shapes(view)
    comps = []
    for o in shapes:
        if o.TypeId == "Assembly::AssemblyObject":
            comps += [c for c in o.OutList if hasattr(c, "Shape") and c.Shape.Volume > 1e-9]
    in_assembly = bool(comps)
    weld, wkeys = {}, []
    if not comps and len(shapes) > 1:
        # a weldment view: one balloon per cut list item (SolidWorks), the bodies keyed as the cut list groups them
        try:
            from . import wecutlist
            for key, _props, body in wecutlist.entries(shapes[0].Document):
                weld[body.Name] = repr(key)
                if repr(key) not in wkeys:
                    wkeys.append(repr(key))        # ITEM NO. order, as cut_list_number counts them
        except Exception:
            weld = {}
        if weld:
            comps = [o for o in shapes if o.Name in weld and hasattr(o, "Shape") and o.Shape.Volume > 1e-9]
    if not comps:
        comps = [o for o in shapes[:1] if hasattr(o, "Shape")]   # rcmenus pkg270: an empty assembly: no balloons
        if not comps:
            return []
    d, x, y = D.view_frame(view)
    x0, y0 = D.view_position(view)
    k = DV.view_scale(view)
    a, b, c, e = DV.view_box(view)
    seen, tips, owners, cut_items = set(), [], [], []
    # the view is centred on what it draws: where the source has no shape of its own (an assembly seen as its
    # components) the components' box gives that centre
    centre = None
    if not any(hasattr(o, "Shape") for o in shapes):
        box = None
        for comp in comps:
            try:
                cb = comp.Shape.BoundBox
            except Exception:
                continue
            if box is None:
                box = App.BoundBox(cb)
            else:
                box.add(cb)
        centre = box.Center if box is not None else None

    def _project(view, p):
        if centre is None:
            return _project0(view, p)
        q = view.projectPoint(p) - view.projectPoint(centre)
        return V(q.x, q.y, 0)
    # SolidWorks: Auto Balloon again on a ballooned view adds balloons only for the items that have none
    have = [o for o in page.Document.Objects if getattr(o, "SWAnnotation", "") == "Balloon" and
            getattr(o, "SWView", "") == view.Name]
    have_items = {str(getattr(o, "SWItem", "")) for o in have} - {""}
    for comp in comps:
        if have and not in_assembly and not weld:
            break
        if have_items and in_assembly:
            try:
                if str(item_of_component(view, comp.Name) or "") in have_items:
                    continue
            except Exception as _fw_err:
                _fw_log("drawannot.py:5038", _fw_err)
        lo = getattr(comp, "LinkedObject", None)
        # the part (its document too: two parts' bodies are both "Body"), so only real instances are one item
        key = (getattr(getattr(lo, "Document", None), "Name", ""), getattr(lo, "Name", comp.Name))
        if comp.Name in weld:
            key = weld[comp.Name]
        if ignore_multiple and key in seen:
            continue
        seen.add(key)
        drawn = shown_shape(comp)               # not "shape": that is the balloons' (Circular...)
        q = _project(view, drawn.BoundBox.Center)
        if attach == "Edges":
            best = None
            for ed in drawn.Edges:
                try:
                    m = _project(view, ed.valueAt((ed.FirstParameter + ed.LastParameter) / 2))
                except Exception as _fw_err:
                    _fw_log("drawannot.py:5099", _fw_err)
                    continue
                dd = math.hypot(m.x - q.x, m.y - q.y)
                if best is None or dd < best[0]:
                    best = (dd, m)
            if best is not None:
                q = best[1]
        tip = (x0 + q.x * k, y0 + q.y * k)
        if in_assembly and attach != "Edges":
            pts = sorted(_tip_points(comp), key=lambda pt: -pt.dot(d))[:4]      # nearest the viewer first (a few: cost)
            tip = _visible_tip(view, comp, tip, [(x0 + m.x * k, y0 + m.y * k) for m in
                                                 (_project(view, pt) for pt in pts)])
        own = None
        if comp.Name in weld:
            # SolidWorks balloons each cut list item once, with its own number: the leader ends on a point of
            # this body that shows (its box centre can sit behind another member, whose number a pick there gives)
            own = str(wkeys.index(weld[comp.Name]) + 1)
            got = cut_list_number(page, view, tip)
            if got is None:
                own = None                  # no Weldment Cut List table: balloons number as without one
            elif got != own or not _meets(view, drawn, tip):        # (the middle of a bent member is beside it)
                for pt in sorted(_tip_points(comp), key=lambda pt: -pt.dot(d))[:12]:
                    m = _project(view, pt)
                    t2 = (x0 + m.x * k, y0 + m.y * k)
                    if cut_list_number(page, view, t2) == own and _meets(view, drawn, t2):
                        tip = t2
                        break
        tips.append(tip)
        owners.append(comp.Name if in_assembly else None)
        cut_items.append(own)
    made = []
    n = len(tips)
    places = balloon_places(tips, layout, (a, b, c, e))
    for i, tip in enumerate(tips):
        at = places[i]
        made.append(make_balloon(page, view, tip, at, shape, fit=fit, kind=kind, component=owners[i],
                                 cut_item=cut_items[i], custom=custom, lower_kind=lower_kind,
                                 lower_custom=lower_custom, user=user))
    page.Document.recompute()
    if in_assembly and made and (sequential or start is not None or step is not None):
        # once this call is over: an exploded / configured view's look-up stands in for the view's model meanwhile
        args = (page.Document.Name, page.Name, view.Name, [o.Name for o in made], list(places), layout, start, step,
                sequential)
        QtCore.QTimer.singleShot(0, lambda: _number_later(*args))
    if magnetic and made:
        # Insert magnetic line(s): one through each straight row of balloons
        xs = [p[0] for p in places] or [a, c]
        ys = [p[1] for p in places] or [b, e]
        lx, hx = min(a, min(xs)) - 6, max(c, max(xs)) + 6      # the row as laid out (it can be wider than the view)
        ly, hy = min(b, min(ys)) - 6, max(e, max(ys)) + 6
        sides = {"Top": [((lx, e + 12), (hx, e + 12))], "Bottom": [((lx, b - 12), (hx, b - 12))],
                 "Left": [((a - 12, ly), (a - 12, hy))], "Right": [((c + 12, ly), (c + 12, hy))]}
        if layout == "Square":
            lines = [((a - 12, e + 12), (c + 12, e + 12)), ((a - 12, b - 12), (c + 12, b - 12)),
                     ((a - 12, b - 12), (a - 12, e + 12)), ((c + 12, b - 12), (c + 12, e + 12))]
            lines = [ln for ln in lines if any(_on_line(o, ln) for o in made)]
        else:
            lines = sides.get(layout, [])
        for ln in lines:
            made.append(magnetic_line(page, ln[0], ln[1], equal=False, catch=0.5))
        page.Document.recompute()
    # the item numbers again once any assembly look-up made for this call is over (as the BOM numbers them)
    dname = page.Document.Name
    QtCore.QTimer.singleShot(0, lambda: _refresh_later(dname))
    return made


def _view_bom(view):
    """The BOM table the view's balloons are numbered by (as asmdrawing.bom_numbers picks it), else None."""
    try:
        from . import asmdrawing as AD
        asm = AD.behind(view)[1]
        page = AD._page_of(view)
        if asm is None or page is None:
            return None
        mine = []
        for t in AD._bom_tables(page):
            src = view.Document.getObject(getattr(t, "SWBomView", "") or "")
            if src is not None and AD.behind(src)[1] is asm:
                mine.append((src is view or view in AD._family(src), t))
        mine.sort(key=lambda it: not it[0])
        return mine[0][1] if mine else None
    except Exception as _fw_err:
        _fw_log("drawannot.py:view bom", _fw_err)
        return None


def _num(text):
    try:
        return float(str(text).split(".")[0])
    except Exception:
        return 1e9


def _number_later(dname, pname, vname, names, places, layout, start, step, sequential):
    try:
        doc = App.getDocument(dname)
    except Exception:
        return
    page, view = doc.getObject(pname), doc.getObject(vname)
    if page is None or view is None:
        return
    kept = [(doc.getObject(n), at) for n, at in zip(names, places) if doc.getObject(n) is not None]
    try:
        number_items(page, view, [b for b, _at in kept], [at for _b, at in kept], layout, start, step, sequential)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Auto Balloon item numbers: %s\n" % error)


def number_items(page, view, balloons, places, layout, start=None, step=None, sequential=False):
    """Auto Balloon's Item Numbers. Start at / Increment: the item numbers start there and go up by that;
    Order sequentially: they run in the order the balloons are laid out (left to right for Top / Bottom, top to
    bottom for Left / Right, clockwise from the top for Square / Circular), else (Do not change item numbers)
    they keep their order. With a BOM those are the BOM's numbers (renumbered, its rows sorted by them, then kept
    as typed); without one the view keeps them (SWBalloonNumbers). Returns {part number: item number}."""
    import json
    from . import asmdrawing as AD
    from . import drawtables as DT
    asm = AD.behind(view)[1]
    if asm is None or not balloons:
        return {}
    doc = page.Document
    bom = _view_bom(view)
    if start is None:
        start = int(getattr(bom, "SWBomStart", 1) or 1) if bom is not None else 1
    if step is None:
        step = int(getattr(bom, "SWBomStep", 1) or 1) if bom is not None else 1
    start, step = int(start), max(1, int(step))
    if bom is not None and not sequential:
        bom.SWBomStart, bom.SWBomStep = start, step
        DT.update_table(bom)
        doc.recompute()
        refresh_balloons(doc, page)
        return AD.bom_numbers(view)
    a, b, c, e = DV.view_box(view)
    cx, cy = (a + c) / 2.0, (b + e) / 2.0

    def key(p):
        if layout in ("Top", "Bottom"):
            return p[0]
        if layout in ("Left", "Right"):
            return -p[1]
        return math.atan2(p[0] - cx, p[1] - cy) % (2.0 * math.pi)
    current = AD.bom_numbers(view)
    everyone = sorted(current, key=lambda pn: _num(current[pn])) if current else list(AD._part_order(asm))
    pairs = []
    for bl, at in zip(balloons, places):
        comp = asm.Document.getObject(getattr(bl, "SWBalloonComponent", "") or "")
        if comp is not None:
            pairs.append((key(at), AD.part_number(comp, asm)))
    order = []
    if sequential:
        for _k, pn in sorted(pairs, key=lambda t: t[0]):
            if pn not in order:
                order.append(pn)
    for pn in everyone:
        if pn not in order:
            order.append(pn)
    new = {pn: str(start + i * step) for i, pn in enumerate(order)}
    if bom is None:
        if "SWBalloonNumbers" not in view.PropertiesList:
            view.addProperty("App::PropertyString", "SWBalloonNumbers", "FreeCAD",
                             "Auto Balloon Item Numbers: {part number: item number} without a BOM")
        view.SWBalloonNumbers = json.dumps(new)
    else:
        omap = {str(current[pn]): new[pn] for pn in new if pn in current}
        rs = DT.rows_of(bom)
        cols = DT.columns_of(bom) if getattr(bom, "SWBomColumns", "") else None
        item = DT._col_index(cols, "Item No.") if cols else 0
        if item is not None:
            for r in rs[1:]:
                if item < len(r) and DT.unstrike(r[item]) in omap:
                    r[item] = omap[DT.unstrike(r[item])]
            DT.set_rows(bom, rs)
        ident = {k: omap.get(str(v), v) for k, v in DT.bom_ident(bom).items()}
        if "SWBomIdent" in bom.PropertiesList:
            bom.SWBomIdent = json.dumps(ident)
        bom.SWBomStart, bom.SWBomStep = start, step
        bom.SWBomFixedNumbers = True            # SolidWorks: the order picked here stays
        if item is not None:
            from . import drawtableedit as DTE
            DTE.sort_table(bom, [(rs[0][item], True)], keep_numbers=True)
            doc.recompute()
        DT.update_table(bom)
    doc.recompute()
    refresh_balloons(doc, page)
    return new


def _spread_row(want, lo, hi, pitch):
    """Positions on a line for wanted positions want (in order): at least pitch apart, as near their wants as can
    be, kept in order; the row widens past lo..hi (centred) when they do not fit."""
    n = len(want)
    if n == 0:
        return []
    if (hi - lo) < pitch * (n - 1):
        mid = (lo + hi) / 2.0
        lo, hi = mid - pitch * (n - 1) / 2.0, mid + pitch * (n - 1) / 2.0
    out = [min(max(w, lo), hi) for w in want]
    for i in range(1, n):
        out[i] = max(out[i], out[i - 1] + pitch)
    over = out[-1] - hi
    if over > 0:
        out[-1] -= over
        for i in range(n - 2, -1, -1):
            out[i] = min(out[i], out[i + 1] - pitch)
    return out


def balloon_places(tips, layout, box, off=12.0, pitch=10.0):
    """Auto Balloon: where each balloon goes for its leader tip (sheet mm), as SolidWorks lays them out. Top /
    Bottom: a row above / below the view, the balloons in the left-to-right order of their parts (no leaders
    crossing); Left / Right: a column, bottom to top; Square: on a box round the view, each out from the view's
    centre through its part, slid along its side to stay a balloon apart; Circular: on a circle, likewise kept
    apart round it."""
    a, b, c, e = box
    n = len(tips)
    at = [None] * n
    if layout in ("Top", "Bottom", "Left", "Right"):
        horiz = layout in ("Top", "Bottom")
        idx = sorted(range(n), key=lambda i: tips[i][0] if horiz else tips[i][1])
        lo, hi = (a, c) if horiz else (b, e)
        even = [lo + (hi - lo) * (j + 1) / (n + 1) for j in range(n)]
        pos = _spread_row(even, lo, hi, pitch)
        fixed = {"Top": e + off, "Bottom": b - off, "Left": a - off, "Right": c + off}[layout]
        for j, i in enumerate(idx):
            at[i] = (pos[j], fixed) if horiz else (fixed, pos[j])
        return _uncross(tips, at)
    cx, cy = (a + c) / 2.0, (b + e) / 2.0
    dirs = []
    for i, tip in enumerate(tips):
        dx, dy = tip[0] - cx, tip[1] - cy
        if math.hypot(dx, dy) < 1e-6:
            ang = 2 * math.pi * i / max(1, n) + math.pi / 4
            dx, dy = math.cos(ang), math.sin(ang)
        dirs.append((dx, dy))
    if layout == "Circular":
        rr = max(c - a, e - b) / 2.0 + off
        angs = [math.atan2(dy, dx) for dx, dy in dirs]
        idx = sorted(range(n), key=lambda i: angs[i])
        if n > 1:               # start the round at its widest gap, so neighbours across +-180 degrees stay neighbours
            gaps = [(angs[idx[(j + 1) % n]] - angs[idx[j]]) % (2 * math.pi) for j in range(n)]
            j0 = (gaps.index(max(gaps)) + 1) % n
            idx = idx[j0:] + idx[:j0]
            base = angs[idx[0]]
            angs = list(angs)
            for i in idx:
                while angs[i] < base - 1e-12:
                    angs[i] += 2 * math.pi
        step = min(pitch / rr, 2 * math.pi / max(1, n))
        want = [angs[i] for i in idx]
        got = _spread_row(want, min(want) if want else 0.0, max(want) if want else 0.0, step)
        for j, i in enumerate(idx):
            at[i] = (cx + rr * math.cos(got[j]), cy + rr * math.sin(got[j]))
        return _uncross(tips, at)
    sx, sy = (c - a) / 2.0 + off, (e - b) / 2.0 + off
    sides = {"T": [], "B": [], "L": [], "R": []}  # noqa: the Square layout
    for i, (dx, dy) in enumerate(dirs):
        t = min(sx / abs(dx) if abs(dx) > 1e-9 else 1e9, sy / abs(dy) if abs(dy) > 1e-9 else 1e9)
        px, py = cx + dx * t, cy + dy * t
        if abs(abs(px - cx) - sx) < 1e-6:
            sides["R" if px > cx else "L"].append((i, py))
        else:
            sides["T" if py > cy else "B"].append((i, px))
        at[i] = (px, py)
    for side, items in sides.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda t: t[1])
        horiz = side in ("T", "B")
        lo, hi = ((cx - sx, cx + sx) if horiz else (cy - sy, cy + sy))
        pos = _spread_row([w for _i, w in items], lo, hi, pitch)
        for (i, _w), p in zip(items, pos):
            at[i] = (p, at[i][1]) if horiz else (at[i][0], p)
    return _uncross(tips, at)


def _crosses(p1, q1, p2, q2):
    def ccw(A, B, C):
        return (C[1] - A[1]) * (B[0] - A[0]) - (B[1] - A[1]) * (C[0] - A[0])
    return (ccw(p1, p2, q2) > 0) != (ccw(q1, p2, q2) > 0) and (ccw(p1, q1, p2) > 0) != (ccw(p1, q1, q2) > 0)


def _uncross(tips, at):
    """Swap the places of two balloons whose leaders cross (each swap shortens the leaders, so it ends)."""
    at = list(at)
    n = len(at)
    for _round in range(n * n):
        hit = False
        for i in range(n):
            for j in range(i + 1, n):
                if _crosses(tips[i], at[i], tips[j], at[j]):
                    at[i], at[j] = at[j], at[i]
                    hit = True
        if not hit:
            break
    return at


def _tip_points(comp, most=48):
    """Model points on a component to end its balloon leader at: its faces' middles, then its edges' middles."""
    pts = []
    try:
        for f in comp.Shape.Faces:
            u0, u1, v0, v1 = f.ParameterRange
            pts.append(f.valueAt((u0 + u1) / 2, (v0 + v1) / 2))
            if len(pts) >= most // 2:
                break
        for ed in comp.Shape.Edges:
            pts.append(ed.valueAt((ed.FirstParameter + ed.LastParameter) / 2))
            if len(pts) >= most:
                break
    except Exception as _fw_err:
        _fw_log("drawannot.py:5128", _fw_err)
    return pts


def _meets(view, shape, tip):
    """The line of sight through sheet point tip goes through shape, not past it."""
    from . import drawballoonfollow
    return shape.distToShape(drawballoonfollow._sight(view, tip)[0])[0] < 1e-6


def _visible_tip(view, comp, tip, others):
    """Where the balloon of comp ends: its own tip when a pick there gives comp, else the first point of comp
    that is seen in the view (a part inside another, an excavator's cylinder rod in its tube: SolidWorks attaches
    to a face of that component that shows). The balloon then reads comp's item number."""
    want = getattr(getattr(comp, "LinkedObject", None), "Name", None) or comp.Name

    def gives(p):
        try:
            _item, c = item_number(view, p)
        except Exception as _fw_err:
            _fw_log("drawannot.py:5205", _fw_err)
            return False
        return c is not None and (c.Name == comp.Name or
                                  (getattr(getattr(c, "LinkedObject", None), "Name", None) or c.Name) == want)
    if gives(tip):
        return tip
    for p in others:
        if gives(p):
            return p
    return tip


def _refresh_later(dname):
    try:
        refresh_balloons(App.getDocument(dname))
    except Exception as _fw_err:
        _fw_log("drawannot.py:5157", _fw_err)


def _on_line(o, ln):
    (ax, ay), (bx, by) = ln
    x, y = float(o.X), float(o.Y)
    L = math.hypot(bx - ax, by - ay)
    return L > 0 and abs((x - ax) * (by - ay) - (y - ay) * (bx - ax)) / L < 0.5


class AutoBalloonPanel(D._Panel):
    TITLE = "Auto Balloon"
    LAYER = True
    PIXMAP = "TechDraw_Balloon"
    LAYOUTS = ("Top", "Bottom", "Left", "Right", "Square", "Circular")       # SolidWorks' button order
    # SolidWorks' Auto Balloon order (live read tables296 §5): Item Numbers above Balloon Layout and Settings
    GROUP_ORDER = ("Item Numbers", "Balloon Layout", "Balloon Settings")

    def build(self):
        self.say("Select drawing sheet/view(s) to insert balloons.")       # SolidWorks' message
        box, lay = D._group("Balloon Layout", self.form)
        self.layout = QtWidgets.QComboBox(box)
        self.layout.setObjectName("SWAutoBalloonLayout")
        self.layout.addItems(self.LAYOUTS)
        self.layout.setCurrentText(_doc_row(self.doc, "Balloons", "Auto balloon layout", "Square",
                                            "pm:Auto Balloon:SWAutoBalloonLayout"))
        lay.addWidget(self.layout)
        # SolidWorks shows the six layouts as a row of buttons; the list stays behind them (Document Properties)
        self.layout.hide()
        row = QtWidgets.QGridLayout()           # three by two: six in one row made the pane wider than 300 px
        self.layout_buttons = QtWidgets.QButtonGroup(box)
        for n, name in enumerate(self.LAYOUTS):
            b = QtWidgets.QToolButton(box)
            b.setObjectName("SWAutoBalloonLayout" + name)
            b.setText(name)
            b.setToolTip({"Square": "Layout Balloons to Square", "Circular": "Layout Balloons to Circular"}.get(
                name, "Layout Balloons to " + name))
            b.setCheckable(True)
            b.setChecked(name == self.layout.currentText())
            self.layout_buttons.addButton(b, n)
            b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            row.addWidget(b, n // 3, n % 3)
        lay.addLayout(row)
        self.layout_buttons.buttonClicked.connect(lambda b: self.layout.setCurrentText(b.text()))
        self.layout.currentTextChanged.connect(lambda t: [b.setChecked(b.text() == t)
                                                          for b in self.layout_buttons.buttons()])
        self.ignore = QtWidgets.QCheckBox("Ignore multiple instances", box)
        self.ignore.setObjectName("SWAutoBalloonIgnore")
        self.ignore.setChecked(True)
        lay.addWidget(self.ignore)
        self.magnetic = QtWidgets.QCheckBox("Insert magnetic line(s)", box)
        self.magnetic.setObjectName("SWAutoBalloonMagnetic")
        self.magnetic.setChecked(True)
        lay.addWidget(self.magnetic)
        self.layout.currentTextChanged.connect(lambda t: DL.row(self.magnetic, t != "Circular"))
        lay.addWidget(QtWidgets.QLabel("Leader attachment:", box))
        self.attach = QtWidgets.QButtonGroup(box)
        for n, k in enumerate(("Faces", "Edges")):
            b = QtWidgets.QRadioButton(k, box)
            b.setObjectName("SWAutoBalloonAttach" + k)
            b.setChecked(k == "Edges")              # SolidWorks 2024: Edges
            self.attach.addButton(b, n)
            lay.addWidget(b)
        self.lay.addWidget(box)
        box, lay = D._group("Balloon Settings", self.form)
        self.shape = QtWidgets.QComboBox(box)
        self.shape.setObjectName("SWBalloonStyle")
        self.shape.addItems(BalloonPanel.SHAPES)
        self.shape.setCurrentText("Circular")
        lay.addWidget(self.shape)
        self.size = QtWidgets.QComboBox(box)
        self.size.setObjectName("SWBalloonSize")
        self.size.addItems(BALLOON_SIZES)
        self.size.setCurrentText("2 Characters")
        lay.addWidget(self.size)
        self.user = QtWidgets.QDoubleSpinBox(box)
        self.user.setObjectName("SWBalloonUser")
        self.user.setRange(1, 200)
        self.user.setValue(10.0)
        self.user.setPrefix("User defined: ")
        self.user.setSuffix("mm")
        lay.addWidget(self.user)
        lay.addWidget(QtWidgets.QLabel("Balloon text:", box))
        self.text = QtWidgets.QComboBox(box)
        self.text.setObjectName("SWBalloonText")
        self.text.addItems(["Item Number", "Quantity", "Custom Properties", "Part Number (BOM)", "File Name"])
        lay.addWidget(self.text)
        self.custom = QtWidgets.QLineEdit(box)
        self.custom.setObjectName("SWBalloonCustom")
        self.custom.setPlaceholderText("property name, e.g. Description")
        lay.addWidget(self.custom)
        self.lower_label = QtWidgets.QLabel("Lower text:", box)
        lay.addWidget(self.lower_label)
        self.lower_kind = QtWidgets.QComboBox(box)
        self.lower_kind.setObjectName("SWBalloonLowerText")
        self.lower_kind.addItems(["Quantity", "Item Number", "Custom Properties", "Part Number (BOM)", "File Name"])
        lay.addWidget(self.lower_kind)
        self.lower_custom = QtWidgets.QLineEdit(box)
        self.lower_custom.setObjectName("SWBalloonLowerCustom")
        self.lower_custom.setPlaceholderText("property name")
        lay.addWidget(self.lower_custom)
        self.lay.addWidget(box)
        # Item Numbers (SolidWorks' Auto Balloon; ALPHA2 live check: names and order of these rows)
        box, lay = D._group("Item Numbers", self.form)
        grid = QtWidgets.QGridLayout()
        grid.addWidget(QtWidgets.QLabel("Start at:", box), 0, 0)
        self.start = QtWidgets.QSpinBox(box)
        self.start.setObjectName("SWAutoBalloonStart")
        self.start.setRange(0, 9999)
        self.start.setValue(1)
        grid.addWidget(self.start, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Increment:", box), 1, 0)
        self.step = QtWidgets.QSpinBox(box)
        self.step.setObjectName("SWAutoBalloonIncrement")
        self.step.setRange(1, 999)
        self.step.setValue(1)
        grid.addWidget(self.step, 1, 1)
        lay.addLayout(grid)
        self.numbers = QtWidgets.QButtonGroup(box)
        self.keep_numbers = QtWidgets.QRadioButton("Do not change item numbers", box)
        self.keep_numbers.setObjectName("SWAutoBalloonKeepNumbers")
        self.sequential = QtWidgets.QRadioButton("Order sequentially", box)
        self.sequential.setObjectName("SWAutoBalloonSequential")
        self.sequential.setToolTip("Renumber the items so the balloons read 1, 2, 3... round the view")
        for n, w in enumerate((self.keep_numbers, self.sequential)):
            self.numbers.addButton(w, n)
            lay.addWidget(w)
        self.keep_numbers.setChecked(True)
        self.numbers_set = False                # Start at / Increment only change the numbers once touched
        for w in (self.start, self.step):
            w.valueChanged.connect(lambda *_: setattr(self, "numbers_set", True))
        self.lay.addWidget(box)
        for w in (self.shape, self.size, self.text, self.lower_kind):
            w.currentTextChanged.connect(lambda *_: self.reshow())
        self.reshow()
        self.done = set()
        pre = D.preselected_view(self.page)          # SolidWorks balloons a view picked beforehand at once
        if pre is not None:
            QtCore.QTimer.singleShot(0, lambda v=pre: self.balloon(v))

    def reshow(self):
        """Only what the chosen settings use shows (SolidWorks): the size box for User Defined, the property
        name for Custom Property, the lower text for a split balloon."""
        split = self.shape.currentText() == "Circular Split Line"
        self.user.setVisible(self.size.currentText() == "User Defined")
        self.custom.setVisible(self.text.currentText() in ("Custom Property", "Custom Properties"))
        for w in (self.lower_label, self.lower_kind):
            w.setVisible(split)
        self.lower_custom.setVisible(split and self.lower_kind.currentText() in ("Custom Property", "Custom Properties"))

    def sheet_click(self, p):
        view = DV.view_at(self.page, p)
        if view is None or view.Name in self.done:
            return True
        self.balloon(view)
        return True

    def balloon(self, view):
        if view.Name in self.done:
            return
        self.done.add(view.Name)
        self.made += auto_balloon(self.page, view, self.layout.currentText(), self.shape.currentText(),
                                  self.ignore.isChecked(),
                                  self.magnetic.isEnabled() and self.magnetic.isChecked(),
                                  self.size.currentText(), self.text.currentText(),
                                  attach=self.attach.checkedButton().text(), custom=self.custom.text().strip(),
                                  lower_kind=self.lower_kind.currentText(),
                                  lower_custom=self.lower_custom.text().strip(), user=self.user.value(),
                                  start=self.start.value() if self.numbers_set else None,
                                  step=self.step.value() if self.numbers_set else None,
                                  sequential=self.sequential.isChecked())
        self.say("Ballooned %s. Click another view, or OK." % view.Label)
        return True


def finish_standard(doc):
    """The surface finish standard a new symbol starts on: Document Properties > Surface Finishes
    "Display symbols per ISO 21920-1" when that row is there and on, else ISO 1302."""
    try:
        if _doc_row(doc, "Surface Finishes", "Display symbols per ISO 21920-1", False):
            return "ISO 21920-1"
    except Exception as _fw_err:
        _fw_log("drawannot.py:5247", _fw_err)
    return "ISO 1302"


def _tipped(w, tip):
    w.setToolTip(tip)
    return w


def _narrow_edits(form):
    """The PM's text boxes and its wrapped message take the pane's width instead of setting it: at their own
    width (131 px each, beside their labels) the Surface Finish and Geometric Tolerance panes passed 300 px."""
    for e in form.findChildren(QtWidgets.QLineEdit):
        if isinstance(e.parent(), QtWidgets.QAbstractSpinBox) or isinstance(e.parent(), QtWidgets.QComboBox):
            continue
        e.setMinimumWidth(48)
        e.setSizePolicy(QtWidgets.QSizePolicy.Ignored, e.sizePolicy().verticalPolicy())
    for cb in form.findChildren(QtWidgets.QComboBox):
        if cb.sizeAdjustPolicy() == QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon:
            continue                    # already sized (the Geometric Tolerance lists)
        cb.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(4)
        try:
            cb.view().setMinimumWidth(cb.view().sizeHintForColumn(0) + 24)     # the open list shows whole names
        except Exception as _fw_err:
            _fw_log("drawannot.py:narrow lists", _fw_err)
    m = form.findChild(QtWidgets.QLabel, "SWDrawMessage")
    if m is not None:
        m.setSizePolicy(QtWidgets.QSizePolicy.Ignored, m.sizePolicy().verticalPolicy())
        m.setMinimumWidth(120)


class _ButtonChoice(QtWidgets.QWidget):
    """A row of SolidWorks-style picture buttons of which one is picked (named prefix + the choice without
    spaces), read like a combo box: currentText(), setCurrentText(), currentTextChanged."""
    currentTextChanged = QtCore.Signal(str)

    def __init__(self, parent, prefix, names, current, tips=None):
        super().__init__(parent)
        # a grid, two a row when the names are long: one row of long names made the pane wider than 300 px
        cols = len(names) if sum(len(n) for n in names) <= 24 else 2 if max(len(n) for n in names) <= 14 else 1
        row = QtWidgets.QGridLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setHorizontalSpacing(2)
        row.setVerticalSpacing(2)
        self.group = QtWidgets.QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = {}
        for n, name in enumerate(names):
            b = QtWidgets.QToolButton(self)
            b.setText(name)
            b.setToolTip((tips or {}).get(name, name))
            b.setCheckable(True)
            b.setObjectName(prefix + re.sub(r"[^A-Za-z0-9]", "", name))
            b.setChecked(name == current)
            b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            b.setMinimumWidth(0)
            self.group.addButton(b, n)
            self.buttons[name] = b
            row.addWidget(b, n // cols, n % cols)
        self.group.buttonClicked.connect(lambda b: self.currentTextChanged.emit(b.text()))

    def currentText(self):
        b = self.group.checkedButton()
        return b.text() if b is not None else ""

    def setCurrentText(self, name):
        b = self.buttons.get(name)
        if b is not None and not b.isChecked():
            b.setChecked(True)
            self.currentTextChanged.emit(name)


class SurfaceFinishPanel(_AnnotPanel):
    TITLE = "Surface Finish"
    PIXMAP = "TechDraw_SurfaceFinishSymbols"
    AGAIN = "Symbol placed. Click to place another, or OK."

    def build(self):
        from . import drawpmparts as PP
        self.say("Pick the symbol and roughness, then click where it points and where it goes.")
        PP.style_group(self)
        box, lay = D._group("Symbol", self.form)
        # SolidWorks: the symbols as buttons, then Local / All Around
        self.kind = _ButtonChoice(box, "SWFinish", ROUGH_SYMBOLS, "Basic")
        self.kind.setObjectName("SWFinishSymbol")
        lay.addWidget(self.kind)
        self.where = _ButtonChoice(box, "SWFinish", ("Local", "All Around"), "Local")
        self.where.setObjectName("SWFinishWhere")
        lay.addWidget(self.where)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Standard:", box))
        self.standard = QtWidgets.QComboBox(box)
        self.standard.setObjectName("SWFinishStandard")
        self.standard.addItems(FINISH_STANDARDS)
        self.standard.setCurrentText(finish_standard(self.doc))
        row.addWidget(self.standard)
        lay.addLayout(row)
        self.lay.addWidget(box)
        box, lay = D._group("Symbol Layout", self.form)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Maximum roughness:", box))
        self.value = QtWidgets.QLineEdit("3.2", box)
        self.value.setObjectName("SWFinishRoughness")
        row.addWidget(self.value)
        lay.addLayout(row)
        grid = QtWidgets.QGridLayout()
        self.fields = {}
        for n, (key, lab) in enumerate((("minimum", "Minimum roughness:"), ("method", "Production method:"),
                                        ("allowance", "Machining allowance:"), ("sampling", "Sampling length:"),
                                        ("other", "Other roughness value:"), ("spacing", "Roughness spacing:"))):
            e = QtWidgets.QLineEdit("", box)
            e.setObjectName("SWFinish" + key.capitalize())
            grid.addWidget(QtWidgets.QLabel(lab, box), n, 0)
            grid.addWidget(e, n, 1)
            self.fields[key] = e
        self.lay_dir = QtWidgets.QComboBox(box)
        self.lay_dir.setObjectName("SWFinishLay")
        self.lay_dir.addItems([n for n, _ in LAYS])
        grid.addWidget(QtWidgets.QLabel("Lay direction:", box), 6, 0)
        grid.addWidget(self.lay_dir, 6, 1)
        lay.addLayout(grid)
        self.iso_box = QtWidgets.QWidget(box)
        self.iso_box.setObjectName("SWFinishIso21920")
        ig = QtWidgets.QGridLayout(self.iso_box)
        ig.setContentsMargins(0, 0, 0, 0)
        self.iso = {}
        for n, (key, lab, items) in enumerate((
                ("tolerance", "Tolerance type:", [t for t, _ in ISO21920_TOLERANCE]),
                ("parameter", "Parameter:", ISO21920_PARAMS), ("ls", "Short filter (Ls):", None),
                ("lc", "Long filter (Lc):", None), ("ln", "Evaluation length:", None),
                ("rule", "Comparison rule:", ISO21920_RULES))):
            if items is None:
                w = QtWidgets.QLineEdit("", self.iso_box)
            else:
                w = QtWidgets.QComboBox(self.iso_box)
                w.addItems(list(items))
            w.setObjectName("SWFinish21920" + key.capitalize())
            ig.addWidget(QtWidgets.QLabel(lab, self.iso_box), n, 0)
            ig.addWidget(w, n, 1)
            self.iso[key] = w
        lay.addWidget(self.iso_box)
        self.standard.currentTextChanged.connect(self._standard_changed)
        self._standard_changed(self.standard.currentText())
        self.lay.addWidget(box)
        box, lay = D._group("Angle", self.form)
        self.angle = QtWidgets.QDoubleSpinBox(box)
        self.angle.setObjectName("SWFinishAngle")
        self.angle.setRange(-360, 360)
        self.angle.setSuffix("\u00b0")
        lay.addWidget(self.angle)
        row = QtWidgets.QGridLayout()           # two a row: one row of four made the pane 450 px wide
        row.setHorizontalSpacing(2)
        row.setVerticalSpacing(2)
        self.turn = QtWidgets.QButtonGroup(box)
        for n, (name, a, short) in enumerate((("Upright", 0.0, "Upright"), ("Rotated 90", 90.0, "Rotated 90"),
                                              ("Perpendicular", None, "Perpendicular"),
                                              ("Perpendicular (Reverse)", None, "Perp. (Reverse)"))):
            b = QtWidgets.QToolButton(box)
            b.setText(short)
            b.setToolTip(name)
            b.setCheckable(True)
            b.setObjectName("SWFinish" + re.sub(r"[^A-Za-z0-9]", "", name))
            b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            if a is not None:
                b.clicked.connect(lambda *_, a=a: self.angle.setValue(a))
            self.turn.addButton(b, n)
            row.addWidget(b, n // 2, n % 2)
            b.setChecked(n == 0)
        lay.addLayout(row)
        self.lay.addWidget(box)
        self.symbol_leaders("SWFinish")
        _narrow_edits(self.form)
        PP.format_group(self, title="Format")       # SolidWorks: Use document font / Font...
        PP.layer_group(self)

    def sheet_click(self, p):
        b = self.leader_kind.checkedButton()
        if b is not None and b.text() == "Auto Leader" and self.tip is None and DV.any_view_at(self.page, p) is None:
            obj = self.place(p, None)            # Auto Leader: no leader when placed on the empty sheet
            if obj is not None:
                self.made.append(obj)
                self.doc.recompute()
            self.say(self.AGAIN)
            return True
        return _AnnotPanel.sheet_click(self, p)

    def all_around(self):
        return self.where.currentText() == "All Around"

    def _standard_changed(self, text):
        """ISO 21920-1: tolerance type, parameter, filters, evaluation length and comparison rule; the
        sampling length and roughness spacing of ISO 1302 go (21920 writes them in the requirement)."""
        on = text == "ISO 21920-1"
        self.iso_box.setVisible(on)
        for key in ("sampling", "other", "spacing"):
            e = self.fields.get(key)
            if e is not None:
                DL.row(e, not on)
        self.say("Pick the symbol and the ISO 21920-1 requirement, then click where it points and where it goes."
                 if on else "Pick the symbol and roughness, then click where it points and where it goes.")

    def iso_values(self):
        if self.standard.currentText() != "ISO 21920-1":
            return None
        return {k: (w.currentText() if isinstance(w, QtWidgets.QComboBox) else w.text()) for k, w in self.iso.items()}

    def edge_angle(self, tip):
        """Perpendicular: the symbol stood on the model edge at the leader point."""
        view = DV.any_view_at(self.page, tip)
        if view is None:
            return None
        k = DV.view_scale(view)
        hit = edge_at(view, DV.to_geometry(view, tip), 2.0 / k)
        if hit is None:
            return None
        e = hit[1]
        try:
            prm = e.Curve.parameter(V(*DV.to_geometry(view, tip), 0))
            t = e.tangentAt(prm)
        except Exception:
            t = e.Vertexes[-1].Point - e.Vertexes[0].Point
        a = math.degrees(math.atan2(-t.y, t.x))
        while a > 90:
            a -= 180
        while a <= -90:
            a += 180
        return a

    def place(self, p, tip):
        f = {k: e.text() for k, e in self.fields.items()}
        turn = self.turn.checkedButton().toolTip() if self.turn.checkedButton() else "Upright"
        if turn.startswith("Perpendicular") and tip is not None:
            a = self.edge_angle(tip)
            if a is not None:
                self.angle.setValue(a + (180.0 if "Reverse" in turn else 0.0))
        body, reach = finish_svg(self.kind.currentText(), self.value.text(), p, tip, lay=self.lay_dir.currentText(),
                                 around=self.all_around(), angle=self.angle.value(),
                                 arrow=self.arrow.currentText(), leader=self.leader_kind_text(),
                                 iso21920=self.iso_values(), jogs=getattr(self, "_jogs", None) or (), **f)
        s = svg_symbol(self.page, "SurfaceFinish", body, reach, p, "Surface Finish%d" % (1 + len(
            [o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "SurfaceFinish"])), "SurfaceFinish")
        s.addProperty("App::PropertyString", "SWFinish", "FreeCAD", "symbol and roughness")
        s.SWFinish = "%s %s" % (self.kind.currentText(), self.value.text())
        s.addProperty("App::PropertyStringList", "SWFinishFields", "FreeCAD", "minimum, method, allowance, "
                      "sampling, lay, all around, angle")
        s.SWFinishFields = [f["minimum"], f["method"], f["allowance"], f["sampling"], self.lay_dir.currentText(),
                            str(self.all_around()), "%g" % self.angle.value(), f["other"], f["spacing"]]
        iso = self.iso_values()
        if iso is not None:
            s.addProperty("App::PropertyMap", "SWFinish21920", "FreeCAD", "ISO 21920-1 requirement")
            s.SWFinish21920 = iso
        return s


class GeometricTolerancePanel(_AnnotPanel):
    TITLE = "Geometric Tolerance"
    PIXMAP = "TechDraw_Annotation"
    AGAIN = "Tolerance placed. Click to place another, or OK."

    def build(self):
        from . import drawpmparts as PP
        self.say("Build the feature control frame, then click where it points and where it goes.")
        PP.style_group(self)
        box, lay = D._group("Properties", self.form)
        grid = QtWidgets.QGridLayout()
        self.symbol = QtWidgets.QComboBox(box)
        self.symbol.setObjectName("SWGtolSymbol")
        self.symbol.addItems([n for n, _ in GTOL])
        self.symbol.setCurrentText("Position")
        self.dia = QtWidgets.QCheckBox("Diameter", box)
        self.dia.setObjectName("SWGtolDiameter")
        self.tol = QtWidgets.QLineEdit("0.1", box)
        self.tol.setObjectName("SWGtolTolerance1")
        self.mat = QtWidgets.QComboBox(box)
        self.mat.setObjectName("SWGtolMaterial")
        self.mat.addItems([n for n, _ in MATERIAL])
        self.datums = []
        grid.addWidget(QtWidgets.QLabel("Symbol:", box), 0, 0)
        grid.addWidget(self.symbol, 0, 1)
        grid.addWidget(self.dia, 1, 0)
        grid.addWidget(self.tol, 1, 1)
        grid.addWidget(_tipped(QtWidgets.QLabel("Condition:", box), "Material condition"), 2, 0)
        grid.addWidget(self.mat, 2, 1)
        self.datum_mats = []
        for n, name in enumerate(("Primary", "Secondary", "Tertiary")):
            e = QtWidgets.QLineEdit(box)
            e.setObjectName("SWGtol" + name)
            grid.addWidget(QtWidgets.QLabel(name + ":", box), 3 + n, 0)
            cell = QtWidgets.QHBoxLayout()      # the datum and its material condition share a cell (pane <= 300 px)
            cell.setSpacing(2)
            cell.addWidget(e, 3)
            grid.addLayout(cell, 3 + n, 1)
            self.datums.append(e)
            m = QtWidgets.QComboBox(box)            # SolidWorks: a material condition on each datum reference
            m.setObjectName("SWGtol%sMaterial" % name)
            m.addItems([k for k, _ in MATERIAL])
            m.setToolTip("%s datum material condition" % name)
            cell.addWidget(m, 2)
            self.datum_mats.append(m)
        self.dia2 = QtWidgets.QCheckBox("Diameter 2", box)
        self.dia2.setObjectName("SWGtolDiameter2")
        self.tol2 = QtWidgets.QLineEdit("", box)
        self.tol2.setObjectName("SWGtolTolerance2")
        self.mat2 = QtWidgets.QComboBox(box)
        self.mat2.setObjectName("SWGtolMaterial2")
        self.mat2.addItems([n for n, _ in MATERIAL])
        grid.addWidget(self.dia2, 6, 0)
        grid.addWidget(self.tol2, 6, 1)
        grid.addWidget(_tipped(QtWidgets.QLabel("Condition 2:", box), "Material condition 2"), 7, 0)
        grid.addWidget(self.mat2, 7, 1)
        lay.addLayout(grid)
        # the lists size to a short text (their open list shows the whole names): sized to their longest entry
        # they made the pane 550 px wide at 1366 x 768
        for cb in [self.symbol, self.mat, self.mat2] + self.datum_mats:
            cb.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(4)
            cb.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            try:
                cb.view().setMinimumWidth(cb.view().sizeHintForColumn(0) + 24)
            except Exception as _fw_err:
                _fw_log("drawannot.py:gtol lists", _fw_err)
        self.lay.addWidget(box)
        box, lay = D._group("Modifiers", self.form)
        row = QtWidgets.QHBoxLayout()
        self.projected = QtWidgets.QCheckBox("Projected tolerance zone", box)
        self.projected.setObjectName("SWGtolProjected")
        self.projected_h = QtWidgets.QLineEdit("", box)
        self.projected_h.setObjectName("SWGtolProjectedHeight")
        row.addWidget(self.projected)
        row.addWidget(self.projected_h)
        lay.addLayout(row)
        self.free = QtWidgets.QCheckBox("Free state", box)
        self.free.setObjectName("SWGtolFreeState")
        self.tangent = QtWidgets.QCheckBox("Tangent plane", box)
        self.tangent.setObjectName("SWGtolTangentPlane")
        lay.addWidget(self.free)
        lay.addWidget(self.tangent)
        self.lay.addWidget(box)
        box, lay = D._group("Composite Frame", self.form)
        self.composite = QtWidgets.QCheckBox("Composite frame", box)
        self.composite.setObjectName("SWGtolComposite")
        grid = QtWidgets.QGridLayout()
        self.ctol = QtWidgets.QLineEdit("", box)
        self.ctol.setObjectName("SWGtolCompositeTolerance")
        self.cdatum = QtWidgets.QLineEdit("", box)
        self.cdatum.setObjectName("SWGtolCompositePrimary")
        grid.addWidget(QtWidgets.QLabel("Tolerance:", box), 0, 0)
        grid.addWidget(self.ctol, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Primary:", box), 1, 0)
        grid.addWidget(self.cdatum, 1, 1)
        lay.addWidget(self.composite)
        lay.addLayout(grid)
        self.lay.addWidget(box)
        box, lay = D._group("Text", self.form)
        grid = QtWidgets.QGridLayout()
        self.above = QtWidgets.QLineEdit("", box)
        self.above.setObjectName("SWGtolAbove")
        self.below = QtWidgets.QLineEdit("", box)
        self.below.setObjectName("SWGtolBelow")
        grid.addWidget(QtWidgets.QLabel("Above frame:", box), 0, 0)
        grid.addWidget(self.above, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Below frame:", box), 1, 0)
        grid.addWidget(self.below, 1, 1)
        lay.addLayout(grid)
        self.lay.addWidget(box)
        box, lay = D._group("Angle", self.form)
        self.angle = QtWidgets.QDoubleSpinBox(box)
        self.angle.setObjectName("SWGtolAngle")
        self.angle.setRange(-360, 360)
        self.angle.setSuffix("\u00b0")
        lay.addWidget(self.angle)
        row = QtWidgets.QHBoxLayout()
        self.set_dir = QtWidgets.QButtonGroup(box)          # SolidWorks: Set Horizontal (pressed) / Set Vertical
        for n, (name, a) in enumerate((("Set Horizontal", 0.0), ("Set Vertical", 90.0))):
            b = QtWidgets.QToolButton(box)
            b.setText(name)
            b.setToolTip(name)
            b.setCheckable(True)
            b.setObjectName("SWGtol" + name.replace(" ", ""))
            b.setChecked(n == 0)
            b.clicked.connect(lambda *_, a=a: self.angle.setValue(a))
            self.set_dir.addButton(b, n)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.angle.valueChanged.connect(self._dir_shown)
        self.lay.addWidget(box)
        self.symbol_leaders("SWGtol", ("Straight", "Bent", "Perpendicular"))
        _narrow_edits(self.form)
        self.leader_kind.button(3).setChecked(True)          # SolidWorks: Auto Leader is pressed
        self._kind_picked()
        self._shapes_shown()
        self.leader_look = self._line_look("Leader Style", "SWGtolLeader")
        self.frame_look = self._line_look("Frame Style", "SWGtolFrame")
        ab = self.angle.parentWidget()          # SolidWorks: Angle comes after Leader, Leader Style, Frame Style
        self.lay.removeWidget(ab)
        self.lay.addWidget(ab)
        PP.format_group(self, title="Format")       # SolidWorks: Use document font / Font...
        PP.layer_group(self)

    def sheet_click(self, p):
        b = self.leader_kind.checkedButton()
        if b is not None and b.text() == "Auto Leader" and self.tip is None and DV.any_view_at(self.page, p) is None:
            obj = self.place(p, None)            # Auto Leader: no leader when placed on the empty sheet
            if obj is not None:
                self.made.append(obj)
                self.doc.recompute()
            self.say(self.AGAIN)
            return True
        return _AnnotPanel.sheet_click(self, p)

    def _dir_shown(self, a):
        for n, want in ((0, 0.0), (1, 90.0)):
            b = self.set_dir.button(n)
            b.setChecked(abs(((a - want + 180.0) % 360.0) - 180.0) < 1e-6)
        if not any(b.isChecked() for b in self.set_dir.buttons()):
            self.set_dir.setExclusive(False)
            for b in self.set_dir.buttons():
                b.setChecked(False)
            self.set_dir.setExclusive(True)

    LINES = ("Solid", "Dashed", "Phantom", "Chain", "Center", "Stitch", "Chain thick")      # SolidWorks' list
    THICK = ("0.18mm", "0.25mm", "0.35mm", "0.5mm", "0.7mm", "1mm", "1.4mm", "2mm", "Custom Size")

    def _line_look(self, title, prefix):
        """SolidWorks' Leader Style / Frame Style group: Use document display (on), a line style and a thickness;
        picking either turns Use document display off."""
        from . import drawpmparts as PP
        box, lay = D._group(title, self.form)
        use = QtWidgets.QCheckBox("Use document display", box)
        use.setObjectName(prefix + "Doc")
        use.setChecked(True)
        line = QtWidgets.QComboBox(box)
        line.setObjectName(prefix + "Line")
        line.addItems(list(PP.LINE_STYLES) + [n for n in self.LINES if n not in PP.LINE_STYLES])
        thick = QtWidgets.QComboBox(box)
        thick.setObjectName(prefix + "Thickness")
        thick.addItems(self.THICK)
        custom = QtWidgets.QDoubleSpinBox(box)           # Custom Size: the thickness typed
        custom.setObjectName(prefix + "CustomThickness")
        custom.setRange(0.01, 10.0)
        custom.setDecimals(2)
        custom.setValue(0.18)
        custom.setSuffix(" mm")
        custom.setVisible(False)
        thick.currentTextChanged.connect(lambda t: custom.setVisible(t == "Custom Size"))
        DL.sets(use, False, line, thick, custom)
        for w in (use, line, thick, custom):
            lay.addWidget(w)
        self.lay.addWidget(box)
        return use, line, thick, custom

    @staticmethod
    def _look(group):
        """(dash pattern, thickness mm) of a Leader Style / Frame Style group; ("", 0) on the document display."""
        from . import drawpmparts as PP
        use, line, thick, custom = group
        if use.isChecked():
            return "", 0.0
        th = thick.currentText()
        dash = PP.DASHES.get(line.currentText(), PP.DASHES.get("Chain", "") if line.currentText() == "Chain thick" else "")
        if th == "Custom Size":
            return dash, float(custom.value())
        return dash, (float(th[:-2]) if th.endswith("mm") else 0.0)

    def second_row(self):
        if not self.composite.isChecked():
            return None
        sym = dict(GTOL).get(self.symbol.currentText(), self.symbol.currentText())
        cells = [sym, ("\u2300" if self.dia.isChecked() else "") + self.ctol.text()]
        if self.cdatum.text().strip():
            cells.append(self.cdatum.text().strip())
        return cells

    def cells(self):
        return gtol_cells(self.symbol.currentText(), self.dia.isChecked(), self.tol.text(), self.mat.currentText(),
                          [e.text().strip() + (dict(MATERIAL).get(m.currentText(), "") if e.text().strip() else "")
                           for e, m in zip(self.datums, self.datum_mats)], self.tol2.text().strip(), self.dia2.isChecked(),
                          self.mat2.currentText(), self.projected_h.text().strip() if self.projected.isChecked()
                          else None, self.free.isChecked(), self.tangent.isChecked())

    def place(self, p, tip):
        cells = self.cells()
        second = self.second_row()
        ld, lw = self._look(self.leader_look)
        fd, fw = self._look(self.frame_look)
        jogs = getattr(self, "_jogs", None) or ()
        if not jogs:
            j = self.perpendicular_jog(tip, p)
            jogs = (j,) if j is not None else ()
        body, reach = gtol_svg(cells, p, tip, second, angle=self.angle.value(), leader=self.leader_kind_text(),
                               arrow=self.arrow.currentText(), jogs=jogs,
                               leader_dash=ld, leader_width=lw, frame_dash=fd, frame_width=fw)
        half = TEXT_SIZE * (2 if second else 1)            # half the frame's height
        for text, y in ((self.above.text(), -half - 1.0), (self.below.text(), half + TEXT_SIZE + 0.5)):
            if text:
                body += ('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g">%s</text>'
                         % (-sum(max(TEXT_SIZE * 2, _text_width(c, TEXT_SIZE) + 2.5) for c in cells) / 2, y,
                            TEXT_SIZE, _esc(text)))
                reach = max(reach, half + TEXT_SIZE * 2)
        s = svg_symbol(self.page, "GeometricTolerance", body, reach, p, "Geometric Tolerance%d" % (1 + len(
            [o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "GeometricTolerance"])),
            "GeometricTolerance")
        s.addProperty("App::PropertyStringList", "SWCells", "FreeCAD", "feature control frame cells")
        s.SWCells = cells
        s.addProperty("App::PropertyStringList", "SWCells2", "FreeCAD", "composite frame lower row")
        s.SWCells2 = second or []
        s.addProperty("App::PropertyStringList", "SWGtolText", "FreeCAD", "text above and below the frame")
        s.SWGtolText = [self.above.text(), self.below.text()]
        return s


class DatumFeaturePanel(D._Panel):
    TITLE = "Datum Feature"
    LAYER = True
    PIXMAP = "TechDraw_Annotation"

    def build(self):
        from . import drawpmparts as PP
        self.say("Click the edge the datum goes on, then where its label goes.")
        PP.style_group(self)
        box, lay = D._group("Label Settings", self.form)
        self.label = QtWidgets.QLineEdit(peek_datum(self.page), box)
        self.label.setObjectName("SWDatumLabel")
        lay.addWidget(self.label)
        self.doc_style = QtWidgets.QCheckBox("Use document style", box)
        self.doc_style.setObjectName("SWDatumDocStyle")
        self.doc_style.setChecked(True)
        lay.addWidget(self.doc_style)
        # SolidWorks: Square / Round (GB) show once Use document style is off; then the four leader ends
        self.frame = _ButtonChoice(box, "SWDatumFrame", DATUM_FRAMES, DATUM_FRAMES[0],
                                   {"Square": "Square", "Round": "Round (GB)"})
        self.frame.setObjectName("SWDatumFrame")
        self.leader_style = _ButtonChoice(box, "SWDatumEnd", DATUM_LEADERS, DATUM_LEADERS[0],
                                          {n: n.title() for n in DATUM_LEADERS})
        self.leader_style.setObjectName("SWDatumLeaderStyle")
        lay.addWidget(self.frame)
        lay.addWidget(self.leader_style)
        try:
            f0, l0 = doc_datum_style(self.doc)          # start on the document's style, as it draws
            self.frame.setCurrentText(f0)
            self.leader_style.setCurrentText(l0)
        except Exception as e:
            _fw_log("datum style", e)
        self.leader_style.currentTextChanged.connect(lambda *_: self.doc_style.setChecked(False))
        self.doc_style.toggled.connect(lambda on: self.frame.setVisible(not on))
        self.frame.setVisible(not self.doc_style.isChecked())
        self.lay.addWidget(box)
        box, lay = D._group("Text", self.form)
        self.text = QtWidgets.QPlainTextEdit(box)
        self.text.setObjectName("SWDatumText")
        self.text.setMaximumHeight(50)
        lay.addWidget(self.text)
        self.lay.addWidget(box)
        PP.format_group(self, title="Format")       # SolidWorks: Use document font / Font...
        self.tip = None

    def sheet_click(self, p):
        if self.tip is None:
            self.tip = p
            self.say("Click where the datum label goes.")
            return True
        tip, self.tip = self.tip, None
        letter = self.label.text().strip()
        letter = next_datum(self.page) if not letter or letter == peek_datum(self.page) else letter
        if self.doc_style.isChecked():
            frame, leader = doc_datum_style(self.doc)         # Document Properties > Annotations > Datums
        else:
            frame, leader = self.frame.currentText(), self.leader_style.currentText()
        body, reach = datum_svg(letter, p, tip, frame, leader, self.text.toPlainText())
        s = svg_symbol(self.page, "DatumFeature", body, reach, p, "Datum Feature%s" % letter, "DatumFeature")
        if self.text.toPlainText():
            s.addProperty("App::PropertyString", "SWDatumText", "FreeCAD", "text under the datum frame")
            s.SWDatumText = self.text.toPlainText()
        s.addProperty("App::PropertyString", "SWDatumStyle", "FreeCAD", "datum frame and leader style")
        s.SWDatumStyle = "%s|%s" % (frame, leader)
        s.addProperty("App::PropertyString", "SWDatum", "FreeCAD", "datum letter")
        s.SWDatum = letter
        s.addProperty("App::PropertyVector", "SWTip", "FreeCAD", "leader point")
        s.SWTip = V(tip[0], tip[1], 0)
        s.addProperty("App::PropertyBool", "SWDatumDoc", "FreeCAD", "on the document's datum style")
        s.SWDatumDoc = bool(self.doc_style.isChecked())
        self.made.append(s)
        self.doc.recompute()
        self.label.setText(peek_datum(self.page))
        self.say("Datum %s placed. Click for the next one, or OK." % letter)
        return True


# --------------------------------------------------------------------------- more annotations
class DatumTargetPanel(_AnnotPanel):
    TITLE = "Datum Target"
    LAYER = True
    PIXMAP = "TechDraw_Annotation"
    AGAIN = "Datum target placed. Click for the next one, or OK."

    def build(self):
        self.say("Click the target point on the part, then where the symbol goes.")
        box, lay = D._group("Settings", self.form)
        grid = QtWidgets.QGridLayout()
        self.area = QtWidgets.QComboBox(box)
        self.area.setObjectName("SWDatumTargetArea")
        self.area.addItems(["Point", "Circle", "Rectangle", "None"])
        self.size = QtWidgets.QLineEdit("", box)
        self.size.setObjectName("SWDatumTargetSize")
        self.height = QtWidgets.QLineEdit("", box)
        self.height.setObjectName("SWDatumTargetHeight")
        self.ref = QtWidgets.QLineEdit("A1", box)
        self.ref.setObjectName("SWDatumTargetRef")
        self.refs = [self.ref]
        refrow = QtWidgets.QHBoxLayout()
        refrow.addWidget(self.ref)
        for k in (2, 3):              # SolidWorks has three datum reference boxes (A1, then B1, C1 ...)
            e = QtWidgets.QLineEdit("", box)
            e.setObjectName("SWDatumTargetRef%d" % k)
            self.refs.append(e)
            refrow.addWidget(e)
        self.height_label = QtWidgets.QLabel("Height:", box)
        for n, (lab, w) in enumerate((("Target area:", self.area), ("Target area size:", self.size),
                                      (self.height_label, self.height))):
            grid.addWidget(lab if isinstance(lab, QtWidgets.QLabel) else QtWidgets.QLabel(lab, box), n, 0)
            grid.addWidget(w, n, 1)
        grid.addWidget(QtWidgets.QLabel("Datum references:", box), 3, 0, 1, 2)
        grid.addLayout(refrow, 4, 0, 1, 2)       # under its label: beside it made the pane 331 px wide
        lay.addLayout(grid)
        self.symbol = QtWidgets.QCheckBox("Target symbol", box)
        self.symbol.setObjectName("SWDatumTargetShowSymbol")
        self.symbol.setChecked(True)
        lay.addWidget(self.symbol)
        self.outside = QtWidgets.QCheckBox("Display size outside the\nsymbol", box)
        self.outside.setObjectName("SWDatumTargetOutside")
        lay.addWidget(self.outside)

        def area(t):
            DL.row(self.size, t not in ("Point", "None"))
            DL.row(self.height, t == "Rectangle")
        self.area.currentTextChanged.connect(area)
        area(self.area.currentText())
        self.lay.addWidget(box)
        lbox, llay = D._group("Leader", self.form)
        self.bent = QtWidgets.QCheckBox("Bent leader", lbox)
        self.bent.setObjectName("SWDatumTargetBent")
        llay.addWidget(self.bent)
        self.lay.addWidget(lbox)
        self.leader = QtWidgets.QCheckBox("Leader", self.form)
        self.leader.setChecked(True)
        self.leader.hide()
        self.tip = None

    def place(self, p, tip):
        r = 5.0
        kind = self.area.currentText()
        size = self.size.text().strip() if kind != "Point" else ""
        if size and kind == "Circle" and not size.startswith("⌀"):
            size = "⌀" + size
        if size and kind == "Rectangle" and self.height.text().strip():
            size = "%s X %s" % (size, self.height.text().strip())
        if kind == "None":
            size = ""
        refs = ",".join(e.text().strip() for e in self.refs if e.text().strip())
        body = ['<circle cx="0" cy="0" r="%g" fill="none" stroke="#000" stroke-width="%g"/>' % (r, STROKE),
                '<line x1="%g" y1="0" x2="%g" y2="0" stroke="#000" stroke-width="%g"/>' % (-r, r, STROKE),
                '<text x="0" y="%g" font-family="osifont, Arial" font-size="2.5" text-anchor="middle">%s</text>'
                % (3.4, _esc(refs))]
        if not self.symbol.isChecked():
            body = []                  # target area only: the leader starts at the click
        elif self.outside.isChecked():
            body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="2.5">%s</text>'
                        % (r + 1, -r * 0.6, _esc(size)))
        else:
            body.append('<text x="0" y="%g" font-family="osifont, Arial" font-size="2.5" text-anchor="middle">%s</text>'
                        % (-1.2, _esc(size)))
        if tip is not None:
            tx, ty = _rel(p, tip)
            L = math.hypot(tx, ty)
            r0 = r if self.symbol.isChecked() else 0.0
            if self.bent.isChecked() and abs(tx) > r0 + 4:
                sx = (r0 + 4) * (1 if tx > 0 else -1)      # bent leader: a short shoulder level with the symbol
                body.append('<path d="M%g 0 L%g 0 L%g %g" fill="none" stroke="#000" stroke-width="%g"/>'
                            % (r0 * (1 if tx > 0 else -1), sx, tx, ty, STROKE))
            elif L > r0:
                body.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                            % (tx * r0 / L, ty * r0 / L, tx, ty, STROKE))
            a = 1.5
            if self.area.currentText() == "Point":
                body.append('<path d="M%g %g L%g %g M%g %g L%g %g" stroke="#000" stroke-width="%g"/>'
                            % (tx - a, ty - a, tx + a, ty + a, tx - a, ty + a, tx + a, ty - a, STROKE * 2))
            else:
                # the target area on the part, at the view's scale, in phantom line
                k = 1.0
                v = DV.any_view_at(self.page, tip)
                if v is not None:
                    k = DV.view_scale(v)

                def num(t):
                    try:
                        return float(t.strip().lstrip("⌀"))
                    except Exception:
                        return 0.0
                w = num(self.size.text()) * k
                h = (num(self.height.text()) or num(self.size.text())) * k
                ph = 'fill="none" stroke="#000" stroke-width="%g" stroke-dasharray="3,0.8,0.6,0.8"' % STROKE
                if kind == "Circle" and w > 0:
                    body.append('<circle cx="%g" cy="%g" r="%g" %s/>' % (tx, ty, w / 2, ph))
                elif kind == "Rectangle" and w > 0:
                    body.append('<rect x="%g" y="%g" width="%g" height="%g" %s/>' % (tx - w / 2, ty - h / 2, w, h, ph))
                elif kind == "None":
                    pass
                else:
                    body.append('<circle cx="%g" cy="%g" r="0.6" fill="#000"/>' % (tx, ty))
        s = svg_symbol(self.page, "DatumTarget", "".join(body), r + _reach(p, tip) + 20, p,
                       "Datum Target %s" % (refs or self.ref.text()), "DatumTarget")
        s.addProperty("App::PropertyString", "SWTarget", "FreeCAD", "datum target")
        s.SWTarget = "%s %s %s" % (self.area.currentText(), size, refs)
        s.addProperty("App::PropertyStringList", "SWTargetRefs", "FreeCAD", "datum references")
        s.SWTargetRefs = [e.text().strip() for e in self.refs]
        s.addProperty("App::PropertyBool", "SWTargetSymbol", "FreeCAD", "target symbol shown")
        s.SWTargetSymbol = self.symbol.isChecked()
        s.addProperty("App::PropertyBool", "SWTargetBent", "FreeCAD", "bent leader")
        s.SWTargetBent = self.bent.isChecked()
        return s


WELDS = ("None", "Fillet", "Square", "V-groove", "Bevel", "U-groove", "J-groove", "Flare-V", "Flare-bevel", "Plug",
         "Spot", "Seam", "Backing", "Surfacing", "Edge", "Corner flange", "Stud", "Melt-thru", "Slot")
WELD_CONTOURS = ("None", "Flat", "Convex", "Concave")
WELD_FINISHES = ("None", "C", "G", "H", "M", "R", "U")     # SolidWorks' finishing method letters (chip, grind...)


def _weld_glyph(kind, below):
    """SVG of a weld symbol on the reference line (y 0), below for the arrow side, above for the other side."""
    s = 1.0 if below else -1.0
    h = 3.0
    if kind == "Fillet":
        return '<polygon points="0,0 0,%g %g,0" fill="none" stroke="#000" stroke-width="%g"/>' % (s * h, h, STROKE)
    if kind == "Square":
        return '<path d="M0 0 L0 %g M%g 0 L%g %g" stroke="#000" stroke-width="%g"/>' % (s * h, h * 0.6, h * 0.6, s * h, STROKE)
    if kind == "V-groove":
        return '<polyline points="%g,%g 0,0 %g,%g" fill="none" stroke="#000" stroke-width="%g"/>' % (-h * 0.6, s * h, h * 0.6, s * h, STROKE)
    if kind == "Bevel":
        return '<polyline points="0,%g 0,0 %g,%g" fill="none" stroke="#000" stroke-width="%g"/>' % (s * h, h * 0.8, s * h, STROKE)
    if kind in ("Plug", "Slot"):
        return '<rect x="%g" y="%g" width="%g" height="%g" fill="none" stroke="#000" stroke-width="%g"/>' % (
            -h * 0.6, 0 if below else -h * 0.8, h * 1.2, h * 0.8, STROKE)
    st = 'fill="none" stroke="#000" stroke-width="%g"' % STROKE
    if kind == "U-groove":
        r = h * 0.45
        return '<path d="M0 0 L0 %g M%g %g A%g %g 0 0 %d %g %g" %s/>' % (
            s * (h - r), -r, s * h, r, r, 1 if below else 0, r, s * h, st)
    if kind == "J-groove":
        r = h * 0.5
        return '<path d="M0 %g L0 0 M0 %g Q%g %g %g %g" %s/>' % (s * h, s * (h - r), r * 0.2, s * (h - r), r, s * h, st)
    if kind == "Flare-V":
        return '<path d="M%g %g Q%g %g %g 0 M%g %g Q%g %g %g 0" %s/>' % (
            -h * 0.8, s * h, -h * 0.15, s * h * 0.9, -h * 0.15, h * 0.8, s * h, h * 0.15, s * h * 0.9, h * 0.15, st)
    if kind == "Flare-bevel":
        return '<path d="M0 %g L0 0 M%g %g Q%g %g %g 0" %s/>' % (s * h, h * 0.9, s * h, h * 0.25, s * h * 0.9, h * 0.25, st)
    if kind == "Spot":
        return '<circle cx="0" cy="%g" r="%g" %s/>' % (s * h * 0.45, h * 0.45, st)
    if kind == "Seam":
        r = h * 0.45
        return ('<circle cx="0" cy="%g" r="%g" %s/>' % (s * r, r, st) +
                '<path d="M%g %g L%g %g M%g %g L%g %g" %s/>' % (-r * 1.6, s * r * 0.6, r * 1.6, s * r * 0.6,
                                                               -r * 1.6, s * r * 1.4, r * 1.6, s * r * 1.4, st))
    if kind == "Backing":
        r = h * 0.45
        return '<path d="M%g 0 A%g %g 0 0 %d %g 0" %s/>' % (-r, r, r, 0 if below else 1, r, st)
    if kind == "Surfacing":
        r = h * 0.3
        return '<path d="M%g 0 A%g %g 0 0 %d 0 0 A%g %g 0 0 %d %g 0" %s/>' % (
            -2 * r, r, r, 0 if below else 1, r, r, 0 if below else 1, 2 * r, st)
    if kind == "Edge":
        return '<path d="M%g %g L%g %g L%g 0 M%g %g L%g %g L%g 0" %s/>' % (
            -h * 0.6, s * h, -h * 0.2, s * h * 0.4, -h * 0.2, h * 0.6, s * h, h * 0.2, s * h * 0.4, h * 0.2, st)
    if kind == "Corner flange":
        return '<path d="M0 %g L0 0 M%g %g L%g %g L%g 0" %s/>' % (
            s * h, h * 0.8, s * h, h * 0.4, s * h * 0.4, h * 0.4, st)
    if kind == "Stud":
        r = h * 0.45
        q = r * 0.7
        return ('<circle cx="0" cy="%g" r="%g" %s/>' % (s * r, r, st) +
                '<path d="M%g %g L%g %g M%g %g L%g %g" %s/>' % (-q, s * r - q, q, s * r + q, -q, s * r + q, q,
                                                               s * r - q, st))
    if kind == "Melt-thru":
        r = h * 0.45
        return '<path d="M%g 0 A%g %g 0 0 %d %g 0 Z" fill="#000" stroke="#000" stroke-width="%g"/>' % (
            -r, r, r, 0 if not below else 1, r, STROKE)
    return ""


# SolidWorks 2024's "ISO Weld Symbols" popup, in its order, as the weld kinds drawn here
ISO_WELDS = (("Square Butt", "Square"), ("Single V Butt", "V-groove"), ("Single Bevel Butt", "Bevel"),
             ("Single U Butt", "U-groove"), ("Single J Butt", "J-groove"), ("Backing Run", "Backing"),
             ("Fillet", "Fillet"), ("Plug or Slot", "Plug"), ("Spot", "Spot"), ("Seam", "Seam"))


class WeldSymbolsPopup(QtWidgets.QDialog):
    """The Weld symbol... popup: the standard's weld symbols as buttons (tooltips their names), and none."""

    def __init__(self, parent, iso=True):
        super().__init__(parent)
        self.setObjectName("SWWeldSymbolsPopup")
        self.setWindowTitle("ISO Weld Symbols" if iso else "ANSI Weld Symbols")
        grid = QtWidgets.QGridLayout(self)
        self.picked = None
        items = [("None", "None")] + (list(ISO_WELDS) if iso else [(k, k) for k in WELDS if k != "None"])
        for n, (name, kind) in enumerate(items):
            b = QtWidgets.QToolButton(self)
            b.setText(name)
            b.setToolTip(name)
            b.setObjectName("SWWeldPick" + re.sub(r"[^A-Za-z0-9]", "", name))
            b.clicked.connect(lambda *_, k=kind: self._pick(k))
            grid.addWidget(b, n // 4, n % 4)

    def _pick(self, kind):
        self.picked = kind
        self.accept()


class WeldPropertiesDialog(QtWidgets.QDialog):
    """SolidWorks' floating Properties box of the Weld Symbol command: one tab, "ISO Weld Symbol" (or ANSI), with
    the arrow side above, the reference line's options, the other side below; OK and Cancel end the command."""

    def __init__(self, panel, iso=True):
        super().__init__(Gui.getMainWindow())
        self.panel = panel
        self.setObjectName("SWWeldProperties")
        self.setWindowTitle("Properties")
        self.setModal(False)
        lay = QtWidgets.QVBoxLayout(self)
        self.tabs = QtWidgets.QTabWidget(self)
        # the tab scrolls when the box is taller than the screen (1366 x 768: it was 793 px high, its OK off screen)
        self.scroll = QtWidgets.QScrollArea(self.tabs)
        self.scroll.setObjectName("SWWeldPropertiesScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        page = QtWidgets.QWidget(self.scroll)
        self.page = page
        cols = QtWidgets.QHBoxLayout(page)       # SolidWorks' box is wide: the symbol on the left, font/layer/style right
        self.body = QtWidgets.QVBoxLayout()
        self.side = QtWidgets.QVBoxLayout()
        cols.addLayout(self.body, 3)
        cols.addLayout(self.side, 2)
        self.scroll.setWidget(page)
        self.tabs.addTab(self.scroll, "ISO Weld Symbol" if iso else "ANSI Weld Symbol")
        lay.addWidget(self.tabs)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        bb.setObjectName("SWWeldPropertiesButtons")
        bb.accepted.connect(lambda: self.panel.accept())
        bb.rejected.connect(lambda: self.panel.reject())
        lay.addWidget(bb)
        self._closing = False

    def place_beside(self):
        """To the right of the main window's graphics area, clear of the sheet's left part, kept on the screen."""
        mw = Gui.getMainWindow()
        try:
            g = mw.geometry()
            self.adjustSize()
            scr = (mw.screen() or QtWidgets.QApplication.primaryScreen()).availableGeometry()
            hint = self.page.sizeHint()
            chrome = self.sizeHint().height() - self.scroll.sizeHint().height()
            frame = max(0, self.frameGeometry().height() - self.height()) or 32     # the title bar
            want_w = max(self.width(), hint.width() + self.scroll.verticalScrollBar().sizeHint().width() + 30)
            want_h = min(hint.height() + chrome + 30, scr.height() - frame - 20)
            self.resize(min(want_w, scr.width() - 20), want_h)
            x = min(g.right() - self.width() - 40, scr.right() - self.width() - 10)
            y = min(g.top() + 120, scr.bottom() - self.height() - 10)
            self.move(max(scr.left(), x), max(scr.top(), y))
        except Exception as _fw_err:
            _fw_log("drawannot.py:weld properties place", _fw_err)

    def closeEvent(self, ev):
        if not self._closing:                # the box's own close button: the command ends, as Cancel
            self._closing = True
            try:
                self.panel.reject()
            except Exception as _fw_err:
                _fw_log("drawannot.py:weld properties close", _fw_err)
        super().closeEvent(ev)


class WeldSymbolPanel(_AnnotPanel):
    TITLE = "Weld Symbol"
    LAYER = True
    PIXMAP = "TechDraw_WeldSymbol"
    AGAIN = "Weld symbol placed. Click for the next one, or OK."
    LINES = ("Solid", "Dashed", "Phantom", "Chain", "Center", "Stitch", "Chain thick")
    THICK = ("0.18mm", "0.25mm", "0.35mm", "0.5mm", "0.7mm", "1mm", "1.4mm", "2mm", "Custom Size")
    # the Properties box, top to bottom (SolidWorks 2024 ISO Weld Symbol tab)
    BOX_GROUPS = ("Arrow Side", "Options", "Other Side", "Format", "Layer", "Style")

    def __init__(self, page):
        super().__init__(page)
        iso = "ISO" in str(_standard(page)).upper() or "DIN" in str(_standard(page)).upper() or \
            "BSI" in str(_standard(page)).upper() or "GOST" in str(_standard(page)).upper() or \
            "GB" in str(_standard(page)).upper()
        self.iso = iso
        self.props = WeldPropertiesDialog(self, iso)
        boxes = {}
        for i in range(self.lay.count()):
            wdg = self.lay.itemAt(i).widget()
            if isinstance(wdg, QtWidgets.QGroupBox) and wdg.title() in self.BOX_GROUPS:
                boxes[wdg.title()] = wdg
        for title in self.BOX_GROUPS:
            b = boxes.get(title)
            if b is not None:
                self.lay.removeWidget(b)
                b.setParent(None)
                (self.props.side if title in ("Format", "Layer", "Style") else self.props.body).addWidget(b)
        self.props.body.addStretch(1)
        self.props.side.addStretch(1)
        self.props.show()
        self.props.place_beside()
        # the box goes with the command however it ends (another command closing the task pane too)
        self._watch = QtCore.QTimer(self.props)
        self._watch.setInterval(500)
        self._watch.timeout.connect(lambda: None if Gui.Control.activeDialog() or D.page_is_open(self) else
                                    self._close_props())
        self._watch.start()

    def _close_props(self):
        p = getattr(self, "props", None)
        if p is not None and not p._closing:
            p._closing = True
            p.close()

    def accept(self):
        self._close_props()
        return _AnnotPanel.accept(self)

    def reject(self):
        self._close_props()
        return _AnnotPanel.reject(self)

    def _symbol_button(self, box, lay, side, combo):
        """Weld symbol...: the standard's popup of weld symbols; the kind list stays behind it."""
        b = QtWidgets.QPushButton("Weld symbol...", box)
        b.setObjectName("SWWeld%sSymbolButton" % side)
        b.setToolTip("Weld symbol")

        def show(*_):
            names = dict((k, n) for n, k in ISO_WELDS) if getattr(self, "iso", True) else {}
            k = combo.currentText()
            b.setText("Weld symbol..." if k == "None" else names.get(k, k))

        def pick():
            pop = WeldSymbolsPopup(b, getattr(self, "iso", True))
            if pop.exec_() and pop.picked is not None:
                combo.setCurrentText(pop.picked)
        b.clicked.connect(pick)
        combo.currentTextChanged.connect(show)
        combo.hide()
        lay.addWidget(b)
        show()
        return b

    def build(self):
        from . import drawpmparts as PP
        self.say("Select a face, edge or sketch segment for Weld Symbol insertion.")
        self.leader_look = GeometricTolerancePanel._line_look(self, "Leader Style", "SWWeldLeader")
        PP.style_group(self)
        box, lay = D._group("Arrow Side", self.form)
        self.arrow_kind = QtWidgets.QComboBox(box)
        self.arrow_kind.setObjectName("SWWeldArrowSymbol")
        self.arrow_kind.addItems(WELDS)
        self.arrow_kind.setCurrentText("Fillet")
        self.arrow_size = QtWidgets.QLineEdit("", box)
        self.arrow_size.setObjectName("SWWeldArrowSize")
        lay.addWidget(self.arrow_kind)
        self._symbol_button(box, lay, "Arrow", self.arrow_kind)
        lay.addWidget(self.arrow_size)
        self.arrow_length, self.arrow_contour = self._side_fields(box, lay, "Arrow")
        self.lay.addWidget(box)
        box, lay = D._group("Other Side", self.form)
        self.other_kind = QtWidgets.QComboBox(box)
        self.other_kind.setObjectName("SWWeldOtherSymbol")
        self.other_kind.addItems(WELDS)
        self.other_size = QtWidgets.QLineEdit("", box)
        self.other_size.setObjectName("SWWeldOtherSize")
        lay.addWidget(self.other_kind)
        self._symbol_button(box, lay, "Other", self.other_kind)
        lay.addWidget(self.other_size)
        self.other_length, self.other_contour = self._side_fields(box, lay, "Other")
        self.lay.addWidget(box)
        box, lay = D._group("Options", self.form)
        self.field = QtWidgets.QCheckBox("Field/Site", box)
        self.field.setObjectName("SWWeldField")
        self.around = QtWidgets.QCheckBox("All around", box)
        self.around.setObjectName("SWWeldAllAround")
        lay.addWidget(self.field)
        lay.addWidget(self.around)
        self.stagger = QtWidgets.QCheckBox("Stagger", box)
        self.stagger.setObjectName("SWWeldStagger")
        lay.addWidget(self.stagger)
        self.symmetric = QtWidgets.QCheckBox("Symmetric", box)
        self.symmetric.setObjectName("SWWeldSymmetric")
        self.symmetric.toggled.connect(self._symmetric)
        lay.addWidget(self.symmetric)
        self.anchor = QtWidgets.QComboBox(box)
        self.anchor.setObjectName("SWWeldLeaderAnchor")
        self.anchor.addItems(["Closest", "Left", "Right", "None"])        # SolidWorks' Leader anchor list
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Leader anchor:", box))
        row.addWidget(self.anchor)
        lay.addLayout(row)
        grid = QtWidgets.QGridLayout()
        self.ident = QtWidgets.QComboBox(box)
        self.ident.setObjectName("SWWeldIdentLine")
        self.ident.addItems(["None", "Above", "Below"])
        self.process = QtWidgets.QLineEdit("", box)
        self.process.setObjectName("SWWeldProcess")
        grid.addWidget(QtWidgets.QLabel("Identification line:", box), 0, 0)
        grid.addWidget(self.ident, 0, 1)
        process_label = QtWidgets.QLabel("Process:", box)
        process_label.setToolTip("The welding process, written in the symbol's tail")
        grid.addWidget(process_label, 1, 0)
        grid.addWidget(self.process, 1, 1)
        lay.addLayout(grid)
        self.in_table = QtWidgets.QCheckBox("Include this symbol in weld table", box)
        self.in_table.setObjectName("SWWeldInTable")
        self.in_table.setChecked(True)
        lay.addWidget(self.in_table)
        self.lay.addWidget(box)
        PP.format_group(self, title="Format")       # SolidWorks: Use document font / Font...
        self.leader = QtWidgets.QCheckBox("Leader", self.form)
        self.leader.setChecked(True)
        self.leader.hide()
        self.tip = None

    def _side_fields(self, box, lay, side):
        grid = QtWidgets.QGridLayout()
        length = QtWidgets.QLineEdit("", box)
        length.setObjectName("SWWeld%sLength" % side)
        length.setPlaceholderText("length-pitch")
        contour = QtWidgets.QComboBox(box)
        contour.setObjectName("SWWeld%sContour" % side)
        contour.addItems(WELD_CONTOURS)
        angle = QtWidgets.QLineEdit("", box)
        angle.setObjectName("SWWeld%sGrooveAngle" % side)
        root = QtWidgets.QLineEdit("", box)
        root.setObjectName("SWWeld%sRootOpening" % side)
        grid.addWidget(QtWidgets.QLabel("Length:", box), 0, 0)
        grid.addWidget(length, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Contour:", box), 1, 0)
        grid.addWidget(contour, 1, 1)
        grid.addWidget(QtWidgets.QLabel("Groove angle:", box), 2, 0)
        grid.addWidget(angle, 2, 1)
        grid.addWidget(QtWidgets.QLabel("Root opening:", box), 3, 0)
        grid.addWidget(root, 3, 1)
        finish = QtWidgets.QComboBox(box)
        finish.setObjectName("SWWeld%sFinish" % side)
        finish.addItems(WELD_FINISHES)
        finish.setToolTip("Finishing method: C chipping, G grinding, H hammering, M machining, R rolling, U unspecified")
        grid.addWidget(QtWidgets.QLabel("Finish method:", box), 4, 0)
        grid.addWidget(finish, 4, 1)
        lay.addLayout(grid)
        setattr(self, side.lower() + "_angle", angle)
        setattr(self, side.lower() + "_root", root)
        setattr(self, side.lower() + "_finish", finish)
        return length, contour

    def _symmetric(self, on):
        """Symmetric: the other side the same as the arrow side."""
        pairs = ((self.arrow_kind, self.other_kind), (self.arrow_size, self.other_size),
                 (self.arrow_length, self.other_length), (self.arrow_contour, self.other_contour),
                 (self.arrow_angle, self.other_angle), (self.arrow_root, self.other_root),
                 (self.arrow_finish, self.other_finish))
        for a, b in pairs:
            if on:
                if isinstance(a, QtWidgets.QComboBox):
                    b.setCurrentText(a.currentText())
                else:
                    b.setText(a.text())
            if not getattr(b, "_fw_live", False):         # NO DEAD CONTROLS: typing the other side turns Symmetric off
                b._fw_live = True
                DL.sets(self.symmetric, False, b)

    def place(self, p, tip):
        L = 18.0
        tx, ty = _rel(p, tip) if tip else (-12.0, 8.0)
        f = weld_scale(self.doc)
        tx, ty = tx / f, ty / f                      # the leader still ends on the weld once the symbol is scaled
        if self.symmetric.isChecked():
            self._symmetric(True)
        x0 = -L / 2 if tx < 0 else L / 2          # the leader leaves the reference line's end nearer the weld
        if self.anchor.currentText() != "Closest":
            x0 = -L / 2 if self.anchor.currentText() == "Left" else L / 2
        ld, lw = GeometricTolerancePanel._look(self.leader_look) if getattr(self, "leader_look", None) else ("", 0.0)
        lead = "" if self.anchor.currentText() == "None" else _restroke(_arrow(tx, ty, x0, 0), ld, lw)
        body = ['<line x1="%g" y1="0" x2="%g" y2="0" stroke="#000" stroke-width="%g"/>' % (-L / 2, L / 2, STROKE), lead]
        gx = 0.0
        body.append('<g transform="translate(%g 0)">%s</g>' % (gx, _weld_glyph(self.arrow_kind.currentText(), True)))
        ox = 2.5 if self.stagger.isChecked() else 0.0          # Stagger: the other side's weld moved along
        body.append('<g transform="translate(%g 0)">%s</g>' % (gx + ox, _weld_glyph(self.other_kind.currentText(), False)))
        if self.arrow_size.text():
            body.append('<text x="%g" y="4" font-family="osifont, Arial" font-size="2.5" text-anchor="end">%s</text>'
                        % (gx - 1, _esc(self.arrow_size.text())))
        if self.other_size.text():
            body.append('<text x="%g" y="-1.5" font-family="osifont, Arial" font-size="2.5" text-anchor="end">%s</text>'
                        % (gx - 1, _esc(self.other_size.text())))
        for below, length, contour, kind in ((True, self.arrow_length, self.arrow_contour, self.arrow_kind),
                                             (False, self.other_length, self.other_contour, self.other_kind)):
            sgn = 1.0 if below else -1.0
            dx = 0.0 if below else ox
            if length.text():
                body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="2.5">%s</text>'
                            % (gx + dx + 3.8, 4 if below else -1.5, _esc(length.text())))
            ga = (self.arrow_angle if below else self.other_angle).text()
            ro = (self.arrow_root if below else self.other_root).text()
            if ga:
                body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="2.2" text-anchor="middle">'
                            '%s\u00b0</text>' % (gx + dx + 1.5, 7.6 if below else -5.2, _esc(ga.rstrip("\u00b0"))))
            if ro:
                body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="2.2" text-anchor="middle">'
                            '%s</text>' % (gx + dx + 1.5, 2.6 if below else -0.6, _esc(ro)))
            c = contour.currentText()
            fin = (self.arrow_finish if below else self.other_finish).currentText()
            if fin != "None" and kind.currentText() != "None":       # the finish letter beyond the contour
                body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="2.2" text-anchor="middle">%s</text>'
                            % (gx + dx + 1.5, sgn * 7.2 + (0.8 if below else 0.0), _esc(fin)))
            if c != "None" and kind.currentText() != "None":
                yy = sgn * 4.2
                if c == "Flat":
                    body.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>'
                                % (gx + dx - 0.5, yy, gx + dx + 3.5, yy, STROKE))
                else:
                    bulge = (1.0 if c == "Convex" else -1.0) * sgn
                    body.append('<path d="M%g %g Q%g %g %g %g" fill="none" stroke="#000" stroke-width="%g"/>'
                                % (gx + dx - 0.5, yy, gx + dx + 1.5, yy + bulge * 1.2, gx + dx + 3.5, yy, STROKE))
        if self.ident.currentText() != "None":
            yy = 1.2 if self.ident.currentText() == "Below" else -1.2      # ISO's dashed identification line
            body.append('<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g" stroke-dasharray="1.2,0.8"/>'
                        % (-L / 2, yy, L / 2, yy, STROKE))
        far = L / 2 if x0 < 0 else -L / 2
        if self.process.text():
            sg = 1.0 if far > 0 else -1.0
            body.append('<polyline points="%g,%g %g,0 %g,%g" fill="none" stroke="#000" stroke-width="%g"/>'
                        % (far + sg * 2.5, -2.5, far, far + sg * 2.5, 2.5, STROKE))
            body.append('<text x="%g" y="0.9" font-family="osifont, Arial" font-size="2.5" text-anchor="%s">%s</text>'
                        % (far + sg * 3.2, "start" if sg > 0 else "end", _esc(self.process.text())))
        if self.around.isChecked():
            body.append('<circle cx="%g" cy="0" r="1.2" fill="none" stroke="#000" stroke-width="%g"/>' % (x0, STROKE))
        if self.field.isChecked():
            body.append('<path d="M%g 0 L%g -5 L%g -4 L%g -3 Z" fill="#000" stroke="#000" stroke-width="%g"/>'
                        % (x0, x0, x0 + 2.5, x0, STROKE))
        try:
            from . import drawpmparts as PP
            font = PP.font_of(self)
            if font and font != "osifont, Arial":
                body = [b.replace('font-family="osifont, Arial"', 'font-family="%s"' % _esc(font)) for b in body]
        except Exception as _fw_err:
            _fw_log("drawannot.py:6083", _fw_err)
        if f != 1.0:
            body = ['<g transform="scale(%g)">%s</g>' % (f, "".join(body))]
        s = svg_symbol(self.page, "WeldSymbol", "".join(body), (L / 2) * f + _reach(p, tip), p, "Weld Symbol%d" % (1 + len(
            [o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "WeldSymbol"])), "WeldSymbol")
        s.addProperty("App::PropertyString", "SWWeld", "FreeCAD", "weld symbol")
        s.SWWeld = "%s|%s|%s|%s|%s|%s" % (self.arrow_kind.currentText(), self.arrow_size.text(),
                                          self.other_kind.currentText(), self.other_size.text(),
                                          self.field.isChecked(), self.around.isChecked())
        s.addProperty("App::PropertyStringList", "SWWeldMore", "FreeCAD", "arrow length, arrow contour, other "
                      "length, other contour, stagger, identification line, process")
        s.SWWeldMore = [self.arrow_length.text(), self.arrow_contour.currentText(), self.other_length.text(),
                        self.other_contour.currentText(), str(self.stagger.isChecked()), self.ident.currentText(),
                        self.process.text(), self.arrow_angle.text(), self.arrow_root.text(), self.other_angle.text(),
                        self.other_root.text(), str(self.symmetric.isChecked()), self.anchor.currentText(),
                        self.arrow_finish.currentText(), self.other_finish.currentText()]
        s.addProperty("App::PropertyBool", "SWWeldInTable", "FreeCAD", "Include this symbol in weld table")
        s.SWWeldInTable = bool(self.in_table.isChecked())
        from . import drawweldedit
        s.addProperty("App::PropertyStringList", "SWWeldLook", "FreeCAD", "leader style and text font, as picked")
        s.SWWeldLook = drawweldedit.look_of(self)
        return s


STACK_SHAPES = ("Circular", "Triangle", "Hexagon", "Square", "Diamond")


def _stack_outline(shape, cx, cy, r):
    st = 'fill="none" stroke="#000" stroke-width="%g"' % STROKE
    if shape == "Square":
        return '<rect x="%g" y="%g" width="%g" height="%g" %s/>' % (cx - r, cy - r, 2 * r, 2 * r, st)
    sides = {"Triangle": (3, -90.0), "Hexagon": (6, 0.0), "Diamond": (4, 0.0)}.get(shape)
    if sides is None:
        return '<circle cx="%g" cy="%g" r="%g" %s/>' % (cx, cy, r, st)
    n, a0 = sides
    rr = r * (1.6 if n == 3 else 1.25 if n == 4 else 1.08)
    pts = " ".join("%g,%g" % (cx + rr * math.cos(math.radians(a0 + 360.0 * i / n)),
                              cy + rr * math.sin(math.radians(a0 + 360.0 * i / n))) for i in range(n))
    return '<polygon points="%s" %s/>' % (pts, st)


class StackedBalloonPanel(D._Panel):
    """SolidWorks' Stacked Balloon: click a component (the leader and the first balloon, its BOM item number),
    click where the stack goes, then click more components to add their balloons to the stack; OK ends."""
    TITLE = "Stacked Balloon"
    LAYER = True
    PIXMAP = "TechDraw_Balloon"

    def build(self):
        self.say("Click a component for the first balloon, then where the stack goes. Then click more components "
                 "to add them to the stack.")
        box, lay = D._group("Settings", self.form)
        self.items = QtWidgets.QLineEdit("", box)
        self.items.setObjectName("SWStackedItems")
        self.items.setPlaceholderText("Item numbers (from the components picked)")
        self.items.editingFinished.connect(self.retype)
        lay.addWidget(self.items)
        self.direction = QtWidgets.QComboBox(box)
        self.direction.setObjectName("SWStackDirection")
        self.direction.addItems(["Up", "Down", "Left", "Right"])
        self.direction.setCurrentText("Right")
        self.direction.currentIndexChanged.connect(lambda *_: self.rebuild())
        lay.addWidget(self.direction)
        self.lay.addWidget(box)
        # SolidWorks: Balloon Settings (style, size) and Quantity (placement, denotation)
        box, lay = D._group("Balloon Settings", self.form)
        self.shape = QtWidgets.QComboBox(box)
        self.shape.setObjectName("SWStackStyle")
        self.shape.addItems(list(STACK_SHAPES))
        self.size = QtWidgets.QComboBox(box)
        self.size.setObjectName("SWStackSize")
        self.size.addItems(["Tight Fit", "1 Character", "2 Characters", "3 Characters", "4 Characters", "5 Characters"])
        self.size.setCurrentText("2 Characters")
        for lab, w in (("Style:", self.shape), ("Size:", self.size)):
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel(lab, box))
            row.addWidget(w)
            lay.addLayout(row)
            w.currentIndexChanged.connect(lambda *_: self.rebuild())
        self.lay.addWidget(box)
        box, lay = D._group("Quantity", self.form)
        box.setCheckable(True)
        box.setChecked(False)
        box.setObjectName("SWStackQuantity")
        self.qty_box = box
        self.qty_where = QtWidgets.QComboBox(box)
        self.qty_where.setObjectName("SWStackQtyPlacement")
        self.qty_where.addItems(["Right", "Left", "Top", "Bottom"])
        self.qty_denote = QtWidgets.QComboBox(box)
        self.qty_denote.setObjectName("SWStackQtyDenote")
        self.qty_denote.addItems(["X", "x", " X", "PLCS", "PLACES"])
        for lab, w in (("Placement:", self.qty_where), ("Denotation:", self.qty_denote)):
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel(lab, box))
            row.addWidget(w)
            lay.addLayout(row)
            w.currentIndexChanged.connect(lambda *_: self.rebuild())
        box.toggled.connect(lambda *_: self.rebuild())
        self.lay.addWidget(box)
        self.tip = None
        self.view = None
        self.stack = None          # the stack being built: (symbol, tip, at, items)

    def typed(self):
        return [s.strip() for s in self.items.text().replace(";", ",").split(",") if s.strip()]

    def _number(self, view, p):
        try:
            return str(item_number(view, p)[0])
        except Exception:
            return "1"

    def sheet_click(self, p):
        view = DV.any_view_at(self.page, p)
        if self.stack is not None and self.tip is None and view is not None:
            sym, tip, at, items = self.stack
            n = self._number(view, p)
            if n not in items:
                items.append(n)
            self.stack = (sym, tip, at, items)
            self.rebuild()
            self.say("Balloon %s added to the stack. Click more components, or OK." % n)
            return True
        if self.tip is None:
            if view is None:
                self.say("Click a component inside a drawing view.")
                return True
            self.tip = p
            self.view = view
            self.first = self.typed() or [self._number(view, p)]
            self.say("Click where the stack goes.")
            return True
        tip, self.tip = self.tip, None
        p = magnetic_snap(self.page, p)[0]
        self.stack = (None, tip, p, list(self.first))
        self.rebuild()
        self.say("Stack placed. Click more components to add balloons to it, or OK.")
        return True

    def retype(self):
        if self.stack is not None and self.typed():
            sym, tip, at, _items = self.stack
            self.stack = (sym, tip, at, self.typed())
            self.rebuild()

    def rebuild(self):
        """The stack's symbol drawn again with its items (one symbol: SolidWorks' stack moves as one)."""
        if self.stack is None:
            return
        sym, tip, p, items = self.stack
        fit = self.size.currentText()
        chars = max([len(str(i)) for i in items] + [1]) if fit == "Tight Fit" else int(fit.split()[0])
        r = max(2.0, TEXT_SIZE * (0.45 * chars + 0.75))
        step = {"Up": (0, -2 * r), "Down": (0, 2 * r), "Left": (-2 * r, 0), "Right": (2 * r, 0)}[
            self.direction.currentText()]
        body = []
        shape = self.shape.currentText()
        for n, it in enumerate(items):
            cx, cy = step[0] * n, step[1] * n
            body.append(_stack_outline(shape, cx, cy, r))
            body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="middle">%s</text>'
                        % (cx, cy + TEXT_SIZE * 0.35, TEXT_SIZE, _esc(it)))
            if self.qty_box.isChecked() and self.view is not None:
                try:
                    q = quantity(self.view, it)
                except Exception:
                    q = ""
                if q:
                    t = "%s%s" % (q, self.qty_denote.currentText()) if self.qty_denote.currentText() in ("X", "x", " X") \
                        else "%s %s" % (q, self.qty_denote.currentText())
                    where = self.qty_where.currentText()
                    qx, qy, anchor = {"Right": (cx + r + 0.8, cy + TEXT_SIZE * 0.35, "start"),
                                      "Left": (cx - r - 0.8, cy + TEXT_SIZE * 0.35, "end"),
                                      "Top": (cx, cy - r - 0.8, "middle"),
                                      "Bottom": (cx, cy + r + TEXT_SIZE + 0.4, "middle")}[where]
                    body.append('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="%s">%s</text>'
                                % (qx, qy, TEXT_SIZE, anchor, _esc(t)))
        tx, ty = _rel(p, tip)
        L = math.hypot(tx, ty)
        if L > r:
            body.append(_arrow(tx, ty, tx * r / L, ty * r / L, "Dot"))
        reach = max(abs(step[0]), abs(step[1])) * len(items) + r + _reach(p, tip)
        if sym is not None:
            try:
                self.doc.removeObject(sym.Name)
            except Exception as _fw_err:
                _fw_log("drawannot.py:6263", _fw_err)
            if sym in self.made:
                self.made.remove(sym)
        s = svg_symbol(self.page, "StackedBalloon", "".join(body), reach, p, "Stacked Balloon%d" % (1 + len(
            [o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "StackedBalloon"])), "StackedBalloon")
        s.addProperty("App::PropertyStringList", "SWItems", "FreeCAD", "stacked item numbers")
        s.SWItems = list(items)
        line = magnetic_snap(self.page, p, 0.01)[1]
        join_magnetic(line, s)
        self.made.append(s)
        self.stack = (s, tip, p, list(items))
        self.items.blockSignals(True)
        self.items.setText(", ".join(items))
        self.items.blockSignals(False)
        self.doc.recompute()
        return s


def _doc_row(doc, page, text, default, key=None):
    from . import drawdocprops
    return drawdocprops.row(doc, page, text, default, key)


CLOUD_DASHES = {"Solid": "", "Dashed": "2,1", "Phantom": "6,1,1,1,1,1"}


def cloud_dash(doc):
    """Document Properties > Revision Clouds > Line style as the cloud's stroke."""
    d = CLOUD_DASHES.get(str(_doc_row(doc, "Revision Clouds", "Line style", "Solid", "cloud_line")), "")
    return ' stroke-dasharray="%s"' % d if d else ""


def cloud_width(doc):
    """Document Properties > Revision Clouds > Line thickness as the cloud's stroke width."""
    from . import drawdocprops
    name = _doc_row(doc, "Revision Clouds", "Line thickness", "Thick")
    return drawdocprops.thickness_mm(name, 0.35, doc)


def weld_scale(doc):
    """Fixed size weld symbols (on: SolidWorks' fixed size); off: the symbol grows with the annotation font."""
    if _doc_row(doc, "Weld Symbols", "Fixed size weld symbols", True, "weld_fixed"):
        return 1.0
    return max(0.4, float(TEXT_SIZE) / 2.5)


def cloud_path(points, arc):
    """A revision cloud: scallops of about arc mm along the closed polygon points (svg coordinates)."""
    d = []
    n = len(points)
    for i in range(n):
        (x0, y0), (x1, y1) = points[i], points[(i + 1) % n]
        L = math.hypot(x1 - x0, y1 - y0)
        k = max(1, int(round(L / arc)))
        for j in range(k):
            ax, ay = x0 + (x1 - x0) * j / k, y0 + (y1 - y0) * j / k
            bx, by = x0 + (x1 - x0) * (j + 1) / k, y0 + (y1 - y0) * (j + 1) / k
            if not d:
                d.append("M%g %g" % (ax, ay))
            r = math.hypot(bx - ax, by - ay) / 2
            d.append("A%g %g 0 0 1 %g %g" % (r, r, bx, by))
    return " ".join(d) + " Z"


class RevisionCloudPanel(D._Panel):
    TITLE = "Revision Cloud"
    LAYER = True
    PIXMAP = "TechDraw_Annotation"

    def build(self):
        self.say("Click two opposite corners of the cloud.")
        box, lay = D._group("Cloud Shape", self.form)
        self.shape = QtWidgets.QComboBox(box)
        self.shape.setObjectName("SWCloudShape")
        self.shape.addItems(["Rectangle", "Ellipse", "Irregular polygon", "Freehand"])
        self.shape.currentTextChanged.connect(self._shape_changed)
        lay.addWidget(self.shape)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Maximum arc radius:", box))
        self.arc = QtWidgets.QDoubleSpinBox(box)
        self.arc.setObjectName("SWCloudArc")
        self.arc.setRange(0.5, 100)
        self.arc.setValue(float(_doc_row(self.doc, "Revision Clouds", "Maximum arc radius", 3.0,
                                         "pm:Revision Cloud:SWCloudArc")))
        self.arc.setSuffix("mm")
        row.addWidget(self.arc)
        lay.addLayout(row)
        self.lay.addWidget(box)
        self.first = None
        self.points = []

    def _shape_changed(self, name):
        self.first, self.points = None, []
        self.drawing = False
        self.say("Click the corners of the cloud; click the first corner again (or OK) to close it."
                 if name == "Irregular polygon" else
                 "Click where the cloud starts, move the pointer around the area, then click to close it."
                 if name == "Freehand" else "Click two opposite corners of the cloud.")

    def sheet_move(self, p):
        """Freehand: the pointer's path, a point every arc or so."""
        if self.shape.currentText() != "Freehand" or not getattr(self, "drawing", False):
            return
        last = self.points[-1]
        if math.hypot(p[0] - last[0], p[1] - last[1]) >= max(1.0, self.arc.value()):
            self.points.append(p)

    def _polygon(self):
        pts, self.points = self.points, []
        if len(pts) < 3:
            return None
        cx = sum(q[0] for q in pts) / len(pts)
        cy = sum(q[1] for q in pts) / len(pts)
        rel = [(q[0] - cx, -(q[1] - cy)) for q in pts]
        body = '<path d="%s" fill="none" stroke="#000" stroke-width="%g"%s/>' % (cloud_path(rel, 2 * self.arc.value()),
                                                                                 cloud_width(self.doc), cloud_dash(self.doc))
        reach = max(math.hypot(x, y) for x, y in rel) + self.arc.value()
        s = svg_symbol(self.page, "RevisionCloud", body, reach, (cx, cy), "Revision Cloud%d" % (1 + len(
            [o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "RevisionCloud"])), "RevisionCloud")
        s.addProperty("App::PropertyString", "SWCloud", "FreeCAD", "cloud shape")
        s.SWCloud = "%s %d" % (self.shape.currentText(), len(pts))
        self.made.append(s)
        self.doc.recompute()
        return s

    def finish(self):
        self.drawing = False
        if self.points:
            self._polygon()

    def sheet_click(self, p):
        if self.shape.currentText() == "Freehand":
            if not getattr(self, "drawing", False):
                self.drawing, self.points = True, [p]
                self.say("Move the pointer around the area, then click to close the cloud.")
                return True
            self.drawing = False
            self.points.append(p)
            if self._polygon() is None:
                self.say("Move further around the area before closing. Click where the cloud starts.")
            else:
                self.say("Cloud placed. Click to start another, or OK.")
            return True
        if self.shape.currentText() == "Irregular polygon":
            if len(self.points) >= 3 and math.hypot(p[0] - self.points[0][0], p[1] - self.points[0][1]) < 2.0:
                self._polygon()
                self.say("Cloud placed. Click the corners of another, or OK.")
                return True
            self.points.append(p)
            self.say("Corner %d. Click the next corner; click the first corner again (or OK) to close it."
                     % len(self.points))
            return True
        if self.first is None:
            self.first = p
            self.say("Click the opposite corner.")
            return True
        a, self.first = self.first, None
        cx, cy = (a[0] + p[0]) / 2, (a[1] + p[1]) / 2
        w, h = abs(p[0] - a[0]) / 2, abs(p[1] - a[1]) / 2
        if w < 1 or h < 1:
            self.say("The cloud needs a size. Click a first corner again.")
            return True
        if self.shape.currentText() == "Ellipse":
            m = max(12, int(2 * math.pi * max(w, h) / (2 * self.arc.value())))
            pts = [(w * math.cos(2 * math.pi * i / m), h * math.sin(2 * math.pi * i / m)) for i in range(m)]
        else:
            pts = [(-w, -h), (w, -h), (w, h), (-w, h)]
        body = '<path d="%s" fill="none" stroke="#000" stroke-width="%g"%s/>' % (cloud_path(pts, 2 * self.arc.value()),
                                                                                 cloud_width(self.doc), cloud_dash(self.doc))
        s = svg_symbol(self.page, "RevisionCloud", body, max(w, h) + self.arc.value(), (cx, cy), "Revision Cloud%d" % (1 + len(
            [o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "RevisionCloud"])), "RevisionCloud")
        s.addProperty("App::PropertyString", "SWCloud", "FreeCAD", "cloud shape")
        s.SWCloud = "%s %g x %g" % (self.shape.currentText(), 2 * w, 2 * h)
        self.made.append(s)
        self.doc.recompute()
        self.say("Cloud placed. Click two corners for another, or OK.")
        return True


class MultiJogLeaderPanel(D._Panel):
    TITLE = "Multi-jog Leader"
    LAYER = True
    PIXMAP = "TechDraw_LeaderLine"

    def build(self):
        self.say("Click where the arrow points, then each bend; OK ends the leader.")
        box, lay = D._group("Arrow", self.form)
        self.arrow = QtWidgets.QComboBox(box)
        self.arrow.setObjectName("SWAnnotArrow")
        self.arrow.addItems(["Filled arrow", "Open arrow", "Dot", "Filled triangle", "None"])
        lay.addWidget(self.arrow)
        self.lay.addWidget(box)
        self.points = []
        self.symbol = None

    def sheet_click(self, p):
        self.points.append(p)
        if len(self.points) >= 2:
            self.redraw()
        return True

    def redraw(self):
        pts = self.points
        cx = sum(x for x, _ in pts) / len(pts)
        cy = sum(y for _, y in pts) / len(pts)
        rel = [(x - cx, -(y - cy)) for x, y in pts]
        body = ['<polyline points="%s" fill="none" stroke="#000" stroke-width="%g"/>'
                % (" ".join("%g,%g" % q for q in rel[1:]), STROKE), _arrow(rel[0][0], rel[0][1], rel[1][0], rel[1][1],
                                                                           self.arrow.currentText())]
        reach = max(math.hypot(x, y) for x, y in rel)
        R = max(5.0, reach + 5.0)
        svg = symbolbox.square("".join(body), R)
        if self.symbol is None:
            self.symbol = svg_symbol(self.page, "MultiJogLeader", "".join(body), reach, (cx, cy), "Multi-jog Leader%d" % (
                1 + len([o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "MultiJogLeader"])),
                "MultiJogLeader")
            self.symbol.addProperty("App::PropertyInteger", "SWJogs", "FreeCAD", "leader points")
            self.made.append(self.symbol)
        else:
            self.symbol.Symbol = svg
            self.symbol.X, self.symbol.Y = cx, cy
        self.symbol.SWJogs = len(pts)
        self.doc.recompute()


# --------------------------------------------------------------------------- Area Hatch/Fill
def before_turn(view, shape):
    """A copy of a shape of view geometry as it lies before the view is turned on the sheet: a hatch is drawn on that and turned
    with the view."""
    out = shape.copy()
    if float(getattr(view, "Rotation", 0.0) or 0.0):
        out.rotate(V(0, 0, 0), V(0, 0, 1), -float(view.Rotation))
    return out


def closed_areas(view):
    """([closed area of the view's lines, as a Part face with its islands cut out], {hash: [(edge, number of the line of the view that
    it is a piece of)]}). They lie as before the view is turned. A plane over the view is split by every visible line, but not by
    center marks and centerlines: the piece outside the part is left out."""
    import Part
    es, numbers = [], []
    notes = {t for row in mark_rows(view) for t in row.split("|")[0].split(",")} | set(getattr(view, "SWCenterlines", None) or ())
    for i, e in edges(view):
        try:
            if notes and cosmeticsafe.tag_of(view, "Edge%d" % i) in notes:
                continue
            es.append(before_turn(view, e))
            numbers.append(i)
        except Exception as _fw_err:
            _fw_log("drawannot.py:6497", _fw_err)
    if not es:
        return [], {}
    bb = Part.Compound(es).BoundBox
    m = 1.0 + 0.1 * max(bb.XLength, bb.YLength)
    plane = Part.makePlane(bb.XLength + 2 * m, bb.YLength + 2 * m, V(bb.XMin - m, bb.YMin - m, 0))
    try:
        res, pieces = plane.generalFuse(es, 1e-5)
    except Exception:
        return [], {}
    made = {}
    for i, those in zip(numbers, pieces[1:]):
        for piece in those:
            for e in piece.Edges:
                made.setdefault(e.hashCode(), []).append((e, i))
    out = lambda b: b.XMin <= bb.XMin - m / 2 or b.YMin <= bb.YMin - m / 2      # it reaches the plane's own border
    return [f for f in res.Faces if not out(f.BoundBox)], made


def own_face(face):
    """A copy of a piece of a fuse, with every edge given a 3D curve: discretizing its bare edge crashed OpenCASCADE."""
    face = face.copy()
    try:
        face.fix(1e-7, 1e-7, 1e-7)
    except Exception as _fw_err:
        _fw_log("drawannot.py:region fix", _fw_err)
    return face


def region_at(view, g):
    """The closed area of the view's lines around geometry point g, as a Part face (islands cut out), else None. Both lie as
    before the view is turned."""
    pt = V(g[0], g[1], 0)
    inside = [f for f in closed_areas(view)[0] if f.isInside(pt, 1e-6, True)]
    return own_face(min(inside, key=lambda f: f.Area)) if inside else None


HATCHES = ("ANSI31 (Iron BrickStone)", "ANSI32 (Steel)", "ANSI33 (Bronze Brass)", "ANSI34 (Plastic Rubber)",
           "ANSI35 (Fire Brick)", "ANSI36 (Marble)", "ANSI37 (Lead Zinc)", "ANSI38 (Aluminum)", "Concrete", "Earth",
           "Wood", "Solid")
DOUBLE = ("ANSI32", "ANSI33", "ANSI34", "ANSI35")       # a second, closer line beside each line
CROSS = ("ANSI36", "ANSI37", "ANSI38", "Earth")          # lines across too
WIDE = ("ANSI37", "ANSI38", "Concrete", "Earth", "Wood")  # twice the spacing


def hatch_defaults():
    """System Options > Drawings > Area Hatch/Fill: (fill, pattern, scale, angle) new hatches start with."""
    fill = str(D.system_option("Area Hatch/Fill", "Hatch", "Hatch"))
    pattern = str(D.system_option("Area Hatch/Fill", "Pattern", HATCHES[0]))
    try:
        scale = float(str(D.system_option("Area Hatch/Fill", "Scale", "1")).split()[0])
    except ValueError:
        scale = 1.0
    try:
        angle = float(str(D.system_option("Area Hatch/Fill", "Angle", "0.00deg")).replace("deg", "").replace("°", ""))
    except ValueError:
        angle = 0.0
    return (fill if fill in ("Hatch", "Solid", "None") else "Hatch",
            pattern if pattern in HATCHES else HATCHES[0], scale, angle)


def _wire_points(w, deflection=0.02):
    """The points along a closed wire, edge by edge and chained end to start. Discretizing the whole wire of a
    fuse piece by deflection crashed OpenCASCADE (a segfault no try can catch); each edge on its own is safe."""
    pts = []
    try:
        edges = w.OrderedEdges
    except Exception:
        edges = w.Edges
    for e in edges:
        try:
            q = e.discretize(Deflection=deflection) if type(e.Curve).__name__ != "Line" else \
                [e.Vertexes[0].Point, e.Vertexes[-1].Point]
        except Exception as _fw_err:
            _fw_log("drawannot.py:hatch edge", _fw_err)
            continue
        if len(q) < 2:
            continue
        if pts:
            last = pts[-1]
            if (q[-1] - last).Length < (q[0] - last).Length:
                q = list(reversed(q))
            q = q[1:]
        elif len(edges) > 1:            # the first edge runs towards the second
            n = edges[1].Vertexes
            ends = [v.Point for v in n]
            if min((q[0] - x).Length for x in ends) < min((q[-1] - x).Length for x in ends):
                q = list(reversed(q))
        pts.extend(q)
    return pts


def hatch_svg(face, view, spacing=2.5, angle=45.0, pattern="ANSI31 (Iron BrickStone)", color="#000000"):
    """SVG of face (view geometry) hatched, on the sheet at the view's scale, centred on the face's box."""
    k = DV.view_scale(view)
    bb = face.BoundBox
    cx, cy = (bb.XMin + bb.XMax) / 2, (bb.YMin + bb.YMax) / 2
    paths, polys = [], []
    for w in face.Wires:
        pts = _wire_points(w)
        paths.append("M" + " L".join("%g %g" % ((q.x - cx) * k, -(q.y - cy) * k) for q in pts) + " Z")
        polys.append([((q.x - cx) * k, (q.y - cy) * k) for q in pts])
    d = " ".join(paths)
    R = max(bb.XLength, bb.YLength) * k / 2 * 1.5 + 1
    cid = "fwclip%d" % (abs(hash(d)) % 100000)
    lines = []
    if pattern == "Solid":
        fill = '<path d="%s" fill="%s" fill-rule="evenodd" stroke="none"/>' % (d, color)
    else:
        gap = spacing * (2 if pattern.startswith(WIDE) else 1)
        a = math.radians(angle)
        ux, uy = math.cos(a), -math.sin(a)
        nx, ny = -uy, ux
        n = int(2 * R / gap) + 1
        for j in range(-n, n + 1):
            ox, oy = nx * j * gap, ny * j * gap
            lines.append("M%g %g L%g %g" % (ox - ux * 2 * R, oy - uy * 2 * R, ox + ux * 2 * R, oy + uy * 2 * R))
            if pattern.startswith(DOUBLE):
                ox2, oy2 = ox + nx * gap * 0.25, oy + ny * gap * 0.25
                lines.append("M%g %g L%g %g" % (ox2 - ux * 2 * R, oy2 - uy * 2 * R, ox2 + ux * 2 * R, oy2 + uy * 2 * R))
            if pattern.startswith(CROSS):
                lines.append("M%g %g L%g %g" % (ox - nx * 2 * R, oy - ny * 2 * R, ox + nx * 2 * R, oy + ny * 2 * R))
        # SVG Tiny (TechDraw's symbols) draws no clipPath: the lines are cut to the face here
        segs = DV.hatch_segments(polys, angle, gap)
        if pattern.startswith(DOUBLE):
            segs += DV.hatch_segments(polys, angle, gap, shift=0.25)
        if pattern.startswith(CROSS):
            segs += DV.hatch_segments(polys, angle + 90.0, gap)
        fill = '<path d="%s" stroke="%s" stroke-width="0.18" fill="none"/>' % (" ".join(
            "M%g %g L%g %g" % (a0[0], -a0[1], a1[0], -a1[1]) for a0, a1 in segs), color)
    return fill, R, on_sheet(view, (cx * k, cy * k))


def on_sheet(view, p):
    """Sheet place of p (sheet mm from the view's centre, before the view is turned)."""
    from .drawrotfollow import turn
    x0, y0 = D.view_position(view)
    return turn((x0 + p[0], y0 + p[1]), (x0, y0), float(getattr(view, "Rotation", 0.0)))


class AreaHatchPanel(D._Panel):
    TITLE = "Area Hatch/Fill"
    LAYER = True
    PIXMAP = "TechDraw_Hatch"

    def build(self):
        self.say("Click inside a closed area of a view to hatch it.")
        # SolidWorks: Area to Hatch: Region (click inside) or Boundary (pick the edges that close it)
        box, lay = D._group("Area to Hatch", self.form)
        row = QtWidgets.QHBoxLayout()
        self.area_kind = []
        for name in ("Region", "Boundary"):
            b = QtWidgets.QRadioButton(name, box)
            b.setObjectName("SWHatchArea" + name)
            b.setChecked(name == "Region")
            row.addWidget(b)
            self.area_kind.append(b)
        lay.addLayout(row)
        self.area_kind[1].toggled.connect(lambda on: (self.boundary.clear(), self.say(
            "Click the edges that bound the area; it is hatched when they close." if on else
            "Click inside a closed area of a view to hatch it.")))
        self.boundary = []          # (view, edge index, edge) picked for Boundary
        self.lay.addWidget(box)
        box, lay = D._group("Properties", self.form)
        row = QtWidgets.QHBoxLayout()
        self.fill = []
        for name in ("Hatch", "Solid", "None"):
            b = QtWidgets.QRadioButton(name, box)
            b.setObjectName("SWHatchFill" + name)
            b.setChecked(name == "Hatch")
            row.addWidget(b)
            self.fill.append(b)
        lay.addLayout(row)
        self.color = QtGui.QColor("#000000")
        self.color_button = QtWidgets.QPushButton("Color...", box)
        self.color_button.setObjectName("SWHatchColor")
        self.color_button.setVisible(False)

        def pick_color():
            c = QtWidgets.QColorDialog.getColor(self.color, self.form, "Color")
            if c.isValid():
                self.color = c
        self.color_button.clicked.connect(pick_color)
        lay.addWidget(self.color_button)
        self.pattern = QtWidgets.QComboBox(box)
        self.pattern.setObjectName("SWHatchPattern")
        self.pattern.addItems(HATCHES)
        lay.addWidget(self.pattern)
        grid = QtWidgets.QGridLayout()
        self.scale = QtWidgets.QDoubleSpinBox(box)
        self.scale.setObjectName("SWHatchScale")
        self.scale.setRange(0.1, 100)
        self.scale.setValue(1.0)
        self.angle = QtWidgets.QDoubleSpinBox(box)
        self.angle.setObjectName("SWHatchAngle")
        self.angle.setRange(-360, 360)
        self.angle.setValue(0.0)
        self.angle.setSuffix("°")
        grid.addWidget(QtWidgets.QLabel("Pattern scale:", box), 0, 0)
        grid.addWidget(self.scale, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Pattern angle:", box), 1, 0)
        grid.addWidget(self.angle, 1, 1)
        lay.addLayout(grid)
        self.lay.addWidget(box)

        def kind(*a):
            k = self.fill_kind()
            self.color_button.setVisible(k == "Solid")       # what does not apply is hidden, never greyed
            for x in (self.pattern, self.scale, self.angle):
                DL.row(x, k == "Hatch")
        fill, pattern, scale, angle = hatch_defaults()
        for b in self.fill:
            b.setChecked(b.text() == fill)
        self.pattern.setCurrentText(pattern)
        self.scale.setValue(scale)
        self.angle.setValue(angle)
        for b in self.fill:
            b.toggled.connect(kind)
        kind()

    def fill_kind(self):
        return next((b.text() for b in self.fill if b.isChecked()), "Hatch")

    def boundary_click(self, view, p):
        import Part
        k = DV.view_scale(view)
        hit = edge_at(view, DV.to_geometry(view, p), 2.0 / k)
        if hit is None:
            self.say("Click an edge of the boundary.")
            return True
        self.boundary = [b for b in self.boundary if b[0] is view]
        if any(i == hit[0] for _v, i, _e in self.boundary):
            self.boundary = [b for b in self.boundary if b[1] != hit[0]]       # a second click takes it off
            self.say("Edge taken off the boundary (%d picked)." % len(self.boundary))
            return True
        self.boundary.append((view, hit[0], hit[1]))
        es = [e.copy() for _v, _i, e in self.boundary]
        face = None
        try:
            for group in Part.sortEdges(es):
                w = Part.Wire(group)
                if w.isClosed():
                    face = Part.Face(w)
                    break
        except Exception:
            face = None
        if face is None or face.Area < 1e-9:
            self.say("%d edges picked. Click the next edge of the boundary." % len(self.boundary))
            return True
        self.boundary = []
        return self.hatch(view, before_turn(view, face))

    def sheet_click(self, p):
        view = DV.any_view_at(self.page, p)
        if view is None:
            self.say("Click inside a closed area of a drawing view.")
            return True
        if self.area_kind[1].isChecked():
            return self.boundary_click(view, p)
        try:            # extapps85: inside a closed drawing sketch entity, that sketch profile is hatched
            from . import drawsketchopts
            face = drawsketchopts.sketch_region(view, DV.to_geometry(view, p))
        except Exception as _fw_err:
            _fw_log("drawannot.py:sketch-hatch", _fw_err)
            face = None
        if face is not None:
            self.sketch_area = True
            try:                # extapps88: the flag never outlives this hatch
                return self.hatch(view, before_turn(view, face))
            finally:
                self.sketch_area = False
        face = region_at(view, cosmeticsafe.flat(view, V(*DV.to_geometry(view, p), 0)))
        if face is None:
            self.say("That is not inside a closed area. Click inside one.")
            return True
        return self.hatch(view, face)

    def hatch(self, view, face):
        k = self.fill_kind()
        # an area hatched before: None takes it off, Hatch / Solid put the new one in its place
        c = face.BoundBox.Center
        old = [o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "AreaHatch" and o in self.page.Views
               and abs(getattr(o, "SWHatchArea", -1) - face.Area) < 1e-6 and getattr(o, "SWHatchView", "") == view.Name
               and getattr(o, "SWHatchCentre", None) is not None and (o.SWHatchCentre - c).Length < 1e-6]
        for o in old:
            self.doc.removeObject(o.Name)
        if k == "None":
            self.doc.recompute()
            self.say("Hatch taken off. Click another area, or OK." if old else "That area has no hatch. Click a "
                     "hatched area, or OK.")
            return True
        if k == "Solid":
            body, R, at = hatch_svg(face, view, pattern="Solid", color=self.color.name())
        else:
            body, R, at = hatch_svg(face, view, 2.5 * self.scale.value(), 45.0 + self.angle.value(),
                                    self.pattern.currentText())
        s = svg_symbol(self.page, "AreaHatch", body, R, at, "Area Hatch%d" % (1 + len(
            [o for o in self.doc.Objects if getattr(o, "SWAnnotation", "") == "AreaHatch"])), "AreaHatch")
        s.addProperty("App::PropertyFloat", "SWHatchArea", "FreeCAD", "hatched area (model units)")
        s.SWHatchArea = face.Area
        s.addProperty("App::PropertyString", "SWHatchPattern", "FreeCAD", "hatch pattern")
        s.SWHatchPattern = "Solid" if k == "Solid" else self.pattern.currentText()
        s.addProperty("App::PropertyString", "SWHatchView", "FreeCAD", "the hatched view")
        s.SWHatchView = view.Name
        if float(view.Rotation):
            s.Rotation = view.Rotation          # a turned view: the hatch lies in it as its lines do
        s.addProperty("App::PropertyVector", "SWHatchCentre", "FreeCAD", "the hatched area's center (view geometry)")
        s.SWHatchCentre = c
        if getattr(self, "sketch_area", False):        # extapps85: a sketch hatch, behind or over the view's lines
            self.sketch_area = False
            try:
                from . import drawsketchopts
                drawsketchopts.mark_hatch(s, view)
            except Exception as _fw_err:
                _fw_log("drawannot.py:sketch-hatch-mark", _fw_err)
        self.made.append(s)
        self.doc.recompute()
        self.say("Area hatched. Click another area, or OK.")
        return True


# --------------------------------------------------------------------------- land11: more annotations
def _count(doc, kind):
    return 1 + len([o for o in doc.Objects if getattr(o, "SWAnnotation", "") == kind])


def edge_at(view, g, tol):
    """The visible edge of view nearest geometry point g within tol: (index, edge), else None."""
    import Part
    best = None
    pt = Part.Vertex(V(g[0], g[1], 0))
    for i, e in edges(view):
        try:
            dist = e.distToShape(pt)[0]
        except Exception:
            continue
        if dist <= tol and (best is None or dist < best[0]):
            best = (dist, i, e)
    return best[1:] if best else None


class MagneticLinePanel(D._Panel):
    """Two clicks draw the line; balloons, notes, revision symbols, geometric tolerances, weld and surface finish
    symbols near it snap onto it, evenly spaced (SolidWorks' magnetic line, 2026)."""
    TITLE = "Magnetic Line"
    LAYER = True
    PIXMAP = "TechDraw_LeaderLine"
    CATCH = 10.0           # mm: annotations this near the line are pulled onto it

    def build(self):
        self.say("Click the start and the end of the magnetic line.")
        box, lay = D._group("Spacing", self.form)
        self.equal = QtWidgets.QRadioButton("Equal spacing", box)
        self.equal.setObjectName("SWMagEqual")
        self.equal.setChecked(True)
        self.free = QtWidgets.QRadioButton("Free drag", box)
        self.free.setObjectName("SWMagFree")
        lay.addWidget(self.equal)
        lay.addWidget(self.free)
        self.lay.addWidget(box)
        self.first = None

    def sheet_click(self, p):
        if self.first is None:
            self.first = p
            self.say("Click the end of the line.")
            return True
        a, self.first = self.first, None
        L = math.hypot(p[0] - a[0], p[1] - a[1])
        if L < 2:
            self.say("The line needs a length. Click a start point again.")
            return True
        line = magnetic_line(self.page, a, p, self.equal.isChecked(), self.CATCH)
        self.made.append(line)
        self.doc.recompute()
        self.say("Magnetic line placed with %d annotation(s). Click for another, or OK." % len(line.SWMembers))
        return True


# SolidWorks 2026: magnetic lines take notes, revision symbols, geometric tolerances, weld and surface finish symbols
# as well as balloons
MAGNETIC_KINDS = ("Balloon", "StackedBalloon", "Note", "RevisionSymbol", "GeometricTolerance", "WeldSymbol",
                  "SurfaceFinish")


def redraw_note(o, text=None):
    """A note drawn again where it is now, with its own format and its leader still ending where it was attached.
    text: what it shows (default: its text with its $PRP links read)."""
    import inspect
    import json
    page = next((p for p in o.InList if p.TypeId == "TechDraw::DrawPage"), None)
    raw = getattr(o, "SWText", "") or ""
    tip = getattr(o, "SWTip", None)
    tip = (tip.x, tip.y) if tip is not None and tip.z >= 0 else None
    try:
        f = json.loads(getattr(o, "SWNoteOptions", "") or "{}")
    except Exception:
        f = {}
    if not f:
        fmt = (getattr(o, "SWNoteFormat", "") or "").split("|")
        if len(fmt) == 4:
            f = dict(align=fmt[0], angle=float(fmt[1]), size=float(fmt[2]), border=fmt[3])
    names = set(inspect.signature(note_svg).parameters)
    f = {k: v for k, v in f.items() if k in names and k not in ("text", "at", "tip")}
    f["doc"] = o.Document
    if text is None:
        text = resolve_properties(page, raw, tip) if page is not None and "$PRP" in raw else raw
    at = note_place(o, text or " ", tip, f)
    body, reach = note_svg(text or " ", at, tip, **f)
    o.Symbol = with_font(symbol_svg(body, reach), doc_font(o.Document))
    _put_note(o, at)
    return True


def _put_note(o, at):
    """The middle of note o on the sheet, written when it is another one."""
    for prop, value in zip(("X", "Y"), at):
        if abs(float(getattr(o, prop)) - value) > 1e-6:
            setattr(o, prop, value)


def magnetic_line(page, a, b, equal=True, catch=10.0):
    doc = page.Document
    cx, cy = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    ux, uy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(ux, uy)
    ux, uy = ux / L, uy / L
    found = []
    for o in doc.Objects:
        if getattr(o, "SWAnnotation", "") not in MAGNETIC_KINDS or o not in page.Views:
            continue
        x, y = float(o.X), float(o.Y)
        t = (x - a[0]) * ux + (y - a[1]) * uy
        d = abs((x - a[0]) * uy - (y - a[1]) * ux)
        if -catch <= t <= L + catch and d <= catch:
            found.append((t, o))
    found.sort(key=lambda q: q[0])
    n = len(found)
    for k, (t, o) in enumerate(found):
        if equal:
            t = L * (k + 1) / (n + 1)
        t = max(0.0, min(L, t))
        o.X, o.Y = a[0] + ux * t, a[1] + uy * t
        if getattr(o, "SWAnnotation", "") == "Note" and getattr(o, "SWTip", None) is not None and o.SWTip.z >= 0:
            try:
                redraw_note(o)          # the note moves onto the line; its leader stays on what it points at
            except Exception as error:
                App.Console.PrintLog("FreeCAD: magnetic line note: %s\n" % error)
    body = '<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>' % (
        a[0] - cx, -(a[1] - cy), b[0] - cx, -(b[1] - cy), STROKE)
    s = svg_symbol(page, "MagneticLine", body, L / 2, (cx, cy), "Magnetic Line%d" % _count(doc, "MagneticLine"),
                   "MagneticLine")
    s.addProperty("App::PropertyStringList", "SWMembers", "FreeCAD", "annotations on the line")
    s.SWMembers = [o.Name for _, o in found]
    s.addProperty("App::PropertyString", "SWLineEnds", "FreeCAD", "start and end on the sheet (mm)")
    s.SWLineEnds = "%.4f,%.4f,%.4f,%.4f" % (a[0], a[1], b[0], b[1])
    return s


def _line_ends(line):
    """A magnetic line's start and end on the sheet: as stored, or read from its drawn line (older lines)."""
    try:
        v = [float(x) for x in (getattr(line, "SWLineEnds", "") or "").split(",")]
        if len(v) == 4:
            return (v[0], v[1]), (v[2], v[3])
    except ValueError:
        pass
    import re
    m = re.search(r'x1="([-\d.e]+)" y1="([-\d.e]+)" x2="([-\d.e]+)" y2="([-\d.e]+)"', getattr(line, "Symbol", "") or "")
    if not m:
        return None
    x1, y1, x2, y2 = [float(g) for g in m.groups()]
    cx, cy = float(line.X), float(line.Y)
    return (cx + x1, cy - y1), (cx + x2, cy - y2)


def magnetic_snap(page, at, catch=5.0):
    """SolidWorks: a balloon (or stack) placed near a magnetic line snaps onto it and joins it.
    Returns (point on the line, line) or (at, None)."""
    best = None
    for line in page.Views:
        if getattr(line, "SWAnnotation", "") != "MagneticLine":
            continue
        ends = _line_ends(line)
        if not ends:
            continue
        (ax, ay), (bx, by) = ends
        L = math.hypot(bx - ax, by - ay)
        if L < 1e-9:
            continue
        ux, uy = (bx - ax) / L, (by - ay) / L
        t = (at[0] - ax) * ux + (at[1] - ay) * uy
        d = abs((at[0] - ax) * uy - (at[1] - ay) * ux)
        if -catch <= t <= L + catch and d <= catch and (best is None or d < best[0]):
            t = max(0.0, min(L, t))
            best = (d, (ax + ux * t, ay + uy * t), line)
    return (best[1], best[2]) if best else (at, None)


def join_magnetic(line, obj):
    if line is not None and obj is not None and obj.Name not in list(line.SWMembers):
        line.SWMembers = list(line.SWMembers) + [obj.Name]


def _along(edge, k, step):
    """Points along a view edge (geometry coordinates) about step apart, with the unit normal at each."""
    L = edge.Length
    n = max(1, int(L / step))
    out = []
    for j in range(n + 1):
        u = edge.getParameterByLength(min(L, L * j / n))
        q = edge.valueAt(u)
        tg = edge.tangentAt(u)
        out.append((q, V(-tg.y, tg.x, 0)))
    return out


def make_caterpillar(page, view, i, e, radius=1.5, spacing=1.5, flip=False):
    """Caterpillar: weld bead arcs along view edge e (index i)."""
    k = DV.view_scale(view)
    x0, y0 = D.view_position(view)
    pts = _along(e, k, spacing / k)
    bb = e.BoundBox
    cx, cy = (bb.XMin + bb.XMax) / 2, (bb.YMin + bb.YMax) / 2
    r = radius
    s = -1.0 if flip else 1.0
    arcs = []
    for q, nrm in pts:
        sx, sy = (q.x - cx) * k, -(q.y - cy) * k
        mx, my = sx + s * nrm.x * r, sy - s * nrm.y * r
        arcs.append('<circle cx="%g" cy="%g" r="%g" fill="none" stroke="#000" stroke-width="%g"/>'
                    % ((sx + mx) / 2, (sy + my) / 2, r / 2, STROKE))
    reach = max(bb.XLength, bb.YLength) * k / 2 + r
    obj = svg_symbol(page, "Caterpillar", "".join(arcs), reach, (x0 + cx * k, y0 + cy * k),
                     "Caterpillar%d" % _count(page.Document, "Caterpillar"), "Caterpillar")
    obj.addProperty("App::PropertyInteger", "SWBeads", "FreeCAD", "beads drawn")
    obj.SWBeads = len(pts)
    obj.addProperty("App::PropertyString", "SWEdge", "FreeCAD", "view and edge")
    obj.SWEdge = "%s Edge%d" % (view.Name, i)
    return obj


def make_end_treatment(page, view, end, other, side, kind="Filled", w=3.0):
    """End Treatment at view geometry point end of a weld edge running to other, on the side of point side."""
    k = DV.view_scale(view)
    d = other - end
    if d.Length < 1e-9:
        return None
    d.normalize()
    nrm = V(-d.y, d.x, 0)
    if nrm.x * (side[0] - end.x) + nrm.y * (side[1] - end.y) < 0:
        nrm = -nrm
    x0, y0 = D.view_position(view)
    at = (x0 + end.x * k, y0 + end.y * k)
    p1 = (d.x * w, -d.y * w)                       # svg coordinates (y down) relative to the edge end
    p2 = (nrm.x * w, -nrm.y * w)
    if kind == "Filled":
        shape = '<polygon points="0,0 %g,%g %g,%g" fill="#000" stroke="#000" stroke-width="%g"/>' % (
            p1[0], p1[1], p2[0], p2[1], STROKE)
    else:
        sweep = 1 if kind == "Concave" else 0
        shape = ('<path d="M0 0 L%g %g A%g %g 0 0 %d %g %g Z" fill="#000" stroke="#000" stroke-width="%g"/>'
                 % (p1[0], p1[1], w, w, sweep, p2[0], p2[1], STROKE))
    obj = svg_symbol(page, "EndTreatment", shape, w, at, "End Treatment%d" % _count(page.Document, "EndTreatment"),
                     "EndTreatment")
    obj.addProperty("App::PropertyString", "SWEndTreatment", "FreeCAD", "type and size")
    obj.SWEndTreatment = "%s %g" % (kind, w)
    return obj


def _beads(views):
    return [o for o in _unique_objects(views) if hasattr(o, "SymbolText") and hasattr(o, "Paths")]


def _bead_size(bead):
    import json
    try:
        return max(float(p.get("size", 3.0)) for p in json.loads(bead.Paths or "[]")) or 3.0
    except Exception:
        return 3.0


def bead_edges(view, bead, tol=1.0):
    """The visible edges of view along weld bead (inside the bead's outline in the view, the longest first)."""
    try:
        sh = shown_shape(bead)
        if sh.isNull():
            return []
        pts = [_project(view, q.Point) for q in sh.Vertexes]
    except Exception:
        return []
    if not pts:
        return []
    xs, ys = [p.x for p in pts], [p.y for p in pts]
    t = tol / max(DV.view_scale(view), 1e-9)
    x0, x1, y0, y1 = min(xs) - t, max(xs) + t, min(ys) - t, max(ys) + t
    out = []
    for i, e in edges(view):
        bb = e.BoundBox
        if bb.XMin >= x0 and bb.XMax <= x1 and bb.YMin >= y0 and bb.YMax <= y1 and e.Length > 1e-6:
            out.append((i, e))
    out.sort(key=lambda ie: -ie[1].Length)
    return out


def model_caterpillars(page, views, eliminate_duplicates=True):
    """Model Items' Caterpillar: weld bead arcs along each weld bead's edge in each view."""
    made = []
    seen = {getattr(o, "SWModelItemKey", "") for o in page.Document.Objects if hasattr(o, "SWModelItemKey")} \
        if eliminate_duplicates else set()
    for bead in _beads(views):
        for v in views:
            if bead not in _model_objects(v):
                continue
            key = "caterpillar:%s/%s" % (v.Name, bead.Name)
            es = bead_edges(v, bead)
            if key in seen or not es:
                continue
            i, e = es[0]
            o = make_caterpillar(page, v, i, e, radius=max(0.5, min(_bead_size(bead) / 2.0, 3.0)))
            o.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
            o.SWModelItemKey = key
            seen.add(key)
            made.append(o)
    return made


def model_end_treatments(page, views, eliminate_duplicates=True):
    """Model Items' End treatment: a filled weld end at both ends of each weld bead's edge in each view."""
    made = []
    seen = {getattr(o, "SWModelItemKey", "") for o in page.Document.Objects if hasattr(o, "SWModelItemKey")} \
        if eliminate_duplicates else set()
    for bead in _beads(views):
        for v in views:
            if bead not in _model_objects(v):
                continue
            key = "endtreatment:%s/%s" % (v.Name, bead.Name)
            es = bead_edges(v, bead)
            if key in seen or not es or len(es[0][1].Vertexes) < 2:
                continue
            e = es[0][1]
            a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
            try:
                c = _project(v, shown_shape(bead).BoundBox.Center)
                side = (c.x, c.y)
            except Exception:
                side = ((a.x + b.x) / 2 + 1, (a.y + b.y) / 2 + 1)
            w = _bead_size(bead)
            for end, other in ((a, b), (b, a)):
                o = make_end_treatment(page, v, end, other, side, "Filled", w)
                if o is None:
                    continue
                o.addProperty("App::PropertyString", "SWModelItemKey", "FreeCAD", "model item it came from")
                o.SWModelItemKey = key
                made.append(o)
            seen.add(key)
    return made


class CaterpillarPanel(D._Panel):
    """Click an edge of a view: weld bead arcs are drawn along it."""
    TITLE = "Caterpillar"
    LAYER = True
    PIXMAP = "TechDraw_WeldSymbol"

    def build(self):
        self.say("Click the weld edge in a view.")
        box, lay = D._group("Parameters", self.form)
        grid = QtWidgets.QGridLayout()
        self.radius = QtWidgets.QDoubleSpinBox(box)
        self.radius.setObjectName("SWCaterpillarRadius")
        self.radius.setRange(0.2, 50)
        self.radius.setValue(1.5)
        self.radius.setSuffix("mm")
        self.spacing = QtWidgets.QDoubleSpinBox(box)
        self.spacing.setObjectName("SWCaterpillarSpacing")
        self.spacing.setRange(0.2, 50)
        self.spacing.setValue(1.5)
        self.spacing.setSuffix("mm")
        self.flip = QtWidgets.QCheckBox("Reverse direction", box)
        self.flip.setObjectName("SWCaterpillarFlip")
        grid.addWidget(QtWidgets.QLabel("Bead radius:", box), 0, 0)
        grid.addWidget(self.radius, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Spacing:", box), 1, 0)
        grid.addWidget(self.spacing, 1, 1)
        lay.addLayout(grid)
        lay.addWidget(self.flip)
        self.lay.addWidget(box)

    def sheet_click(self, p):
        view = DV.any_view_at(self.page, p)
        if view is None:
            self.say("Click an edge inside a drawing view.")
            return True
        k = DV.view_scale(view)
        hit = edge_at(view, DV.to_geometry(view, p), 3.0 / k)
        if hit is None:
            self.say("Click right on an edge.")
            return True
        i, e = hit
        obj = make_caterpillar(self.page, view, i, e, self.radius.value(), self.spacing.value(),
                               self.flip.isChecked())
        self.made.append(obj)
        self.doc.recompute()
        self.say("Caterpillar placed. Click another edge, or OK.")
        return True


class EndTreatmentPanel(D._Panel):
    """Click near the end of a weld edge: a filled weld end (fillet leg triangle) is drawn there."""
    TITLE = "End Treatment"
    LAYER = True
    PIXMAP = "TechDraw_WeldSymbol"

    def build(self):
        self.say("Click near the end of the weld edge in a view.")
        box, lay = D._group("Parameters", self.form)
        self.kind = QtWidgets.QComboBox(box)
        self.kind.setObjectName("SWEndTreatmentType")
        self.kind.addItems(["Filled", "Concave", "Convex"])
        lay.addWidget(self.kind)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Weld size:", box))
        self.size = QtWidgets.QDoubleSpinBox(box)
        self.size.setObjectName("SWEndTreatmentSize")
        self.size.setRange(0.2, 50)
        self.size.setValue(3.0)
        self.size.setSuffix("mm")
        row.addWidget(self.size)
        lay.addLayout(row)
        self.lay.addWidget(box)

    def sheet_click(self, p):
        view = DV.any_view_at(self.page, p)
        if view is None:
            self.say("Click a weld edge inside a drawing view.")
            return True
        k = DV.view_scale(view)
        g = DV.to_geometry(view, p)
        hit = edge_at(view, g, 3.0 / k)
        if hit is None or len(hit[1].Vertexes) < 2:
            self.say("Click right on an edge, near its end.")
            return True
        e = hit[1]
        a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
        end, other = (a, b) if math.hypot(g[0] - a.x, g[1] - a.y) <= math.hypot(g[0] - b.x, g[1] - b.y) else (b, a)
        obj = make_end_treatment(self.page, view, end, other, g, self.kind.currentText(), self.size.value())
        if obj is None:
            return True
        self.made.append(obj)
        self.doc.recompute()
        self.say("End treatment placed. Click another weld end, or OK.")
        return True


class DowelPinPanel(D._Panel):
    """Click a circle in a view: SolidWorks' dowel pin symbol (opposite quarters filled) goes on it."""
    TITLE = "Dowel Pin Symbol"
    LAYER = True
    PIXMAP = "TechDraw_ExtensionCircleCenterLines"

    def build(self):
        self.say("Click a circular edge in a view.")
        box, lay = D._group("Display", self.form)
        self.flip = QtWidgets.QCheckBox("Flip symbol", box)
        self.flip.setObjectName("SWDowelFlip")
        lay.addWidget(self.flip)
        self.lay.addWidget(box)

    def sheet_click(self, p):
        view, hit = circle_under(self.page, p, 3.0)
        if view is None:
            self.say("Click a circle inside a drawing view.")
            return True
        k = DV.view_scale(view)
        if hit is None:
            self.say("Click right on a circle.")
            return True
        i, c, r = hit
        R = r * k
        x0, y0 = D.view_position(view)
        q = (0, 2) if not self.flip.isChecked() else (1, 3)
        body = ['<circle cx="0" cy="0" r="%g" fill="none" stroke="#000" stroke-width="%g"/>' % (R, STROKE)]
        for j in q:
            a0, a1 = math.radians(90 * j), math.radians(90 * (j + 1))
            body.append('<path d="M0 0 L%g %g A%g %g 0 0 0 %g %g Z" fill="#000" stroke="none"/>'
                        % (R * math.cos(a0), -R * math.sin(a0), R, R, R * math.cos(a1), -R * math.sin(a1)))
        body.append('<path d="M%g 0 L%g 0 M0 %g L0 %g" stroke="#000" stroke-width="%g"/>' % (-R, R, -R, R, STROKE))
        obj = svg_symbol(self.page, "DowelPin", "".join(body), R, (x0 + c.x * k, y0 + c.y * k),
                         "Dowel Pin%d" % _count(self.doc, "DowelPin"), "DowelPin")
        obj.addProperty("App::PropertyFloat", "SWDiameter", "FreeCAD", "pin diameter (model units)")
        obj.SWDiameter = 2 * r
        self.made.append(obj)
        self.doc.recompute()
        self.say("Dowel pin symbol placed. Click another circle, or OK.")
        return True


def sheet_zone(page, x, y):
    """The sheet's grid zone at sheet point x, y: rows A.. from the bottom, columns 1.. from the right (Sheet
    Properties' Zone Parameters)."""
    try:
        from . import drawsheet
        return drawsheet.zone_at(page, x, y)
    except Exception as _fw_err:
        _fw_log("drawannot.py:7176", _fw_err)
    try:
        W, H = float(page.Template.Width), float(page.Template.Height)
    except Exception:
        W, H = 279.4, 215.9
    cols = max(2, int(round(W / 50.0)))
    rows = max(2, int(round(H / 50.0)))
    c = min(cols, max(1, cols - int(x / (W / cols))))
    r = min(rows - 1, max(0, int(y / (H / rows))))
    letters = "ABCDEFGHJKLMNPRSTUVWXYZ"
    return "%s%d" % (letters[r], c)


def location_text(view):
    """'SECTION A-A' / 'DETAIL B' + scale + where the cut or the detail circle is on the sheet."""
    page = None
    for o in view.InList:
        if o.TypeId == "TechDraw::DrawPage":
            page = o
    k = DV.view_scale(view)
    scale = "SCALE %g : 1" % round(k, 4) if k >= 1 else "SCALE 1 : %g" % round(1 / k, 4)
    if view.TypeId == "TechDraw::DrawViewSection":
        name = "SECTION %s-%s" % (view.SectionSymbol, view.SectionSymbol)
        base = view.BaseView
    elif view.TypeId == "TechDraw::DrawViewDetail":
        name = "DETAIL %s" % view.Reference
        base = view.BaseView
    else:
        name, base = view.Label.upper(), None
    lines = [name, scale]
    if base is not None and page is not None:
        bx, by = D.view_position(base)
        if view.TypeId == "TechDraw::DrawViewDetail":
            bx, by = DV.detail_circle_on_sheet(view)[0]
        lines.append("LOCATION %s" % sheet_zone(page, bx, by))
    return lines


class LocationLabelPanel(D._Panel):
    TITLE = "Location Label"
    LAYER = True
    PIXMAP = "TechDraw_Annotation"

    def build(self):
        self.say("Click a section or detail view: its label (with where it is cut) goes under it.")

    def sheet_click(self, p):
        view = None
        for v in D.views_of(self.page):
            if v.TypeId not in ("TechDraw::DrawViewSection", "TechDraw::DrawViewDetail"):
                continue
            a, b, c, d = DV.view_box(v) if v.TypeId != "TechDraw::DrawViewDetail" else _detail_box(v)
            if a - 3 <= p[0] <= c + 3 and b - 3 <= p[1] <= d + 3:
                view = v
        if view is None:
            self.say("Click a section view or a detail view.")
            return True
        a, b, c, d = DV.view_box(view) if view.TypeId != "TechDraw::DrawViewDetail" else _detail_box(view)
        if location_label_sw():
            return self._bubble(view, ((a + c) / 2, b - 8))
        lines = location_text(view)
        at = ((a + c) / 2, b - 8)
        body = "".join('<text x="0" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="middle">%s</text>'
                       % (j * TEXT_SIZE * 1.4, TEXT_SIZE, _esc(s)) for j, s in enumerate(lines))
        obj = svg_symbol(self.page, "LocationLabel", body, _text_width(max(lines, key=len)) / 2 + 5, at,
                         "Location Label%d" % _count(self.doc, "LocationLabel"), "LocationLabel")
        obj.addProperty("App::PropertyStringList", "SWLines", "FreeCAD", "label lines")
        obj.SWLines = lines
        obj.addProperty("App::PropertyString", "SWView", "FreeCAD", "labeled view")
        obj.SWView = view.Name
        self.made.append(obj)
        self.doc.recompute()
        self.say("Label placed. Click another view, or OK.")
        return True


    def _bubble(self, view, at):
        """loclabel r1: SOLIDWORKS' Location Label, a Circular Split Line bubble: the sheet number above and the
        zone below of where the view's section line or detail circle is (Document Properties > Location Label)."""
        upper, lower = location_bubble_texts(view)
        from . import drawdocprops as DP
        size = str(DP.prop(self.doc, "loc_size") or "2 Characters")
        body, reach = balloon_svg(upper, at, None, "Circular Split Line", fit=size, lower=lower)
        obj = svg_symbol(self.page, "LocationLabel", body, reach, at,
                         "Location Label%d" % _count(self.doc, "LocationLabel"), "LocationLabel")
        obj.addProperty("App::PropertyStringList", "SWLines", "FreeCAD", "label lines")
        obj.SWLines = [upper, lower]
        obj.addProperty("App::PropertyString", "SWView", "FreeCAD", "labeled view")
        obj.SWView = view.Name
        self.made.append(obj)
        self.doc.recompute()
        self.say("Label placed. Click another view, or OK.")
        return True


def location_label_sw():
    """Mod/FreeWorks LocationLabelSW (default on): the Location Label is SOLIDWORKS' split bubble (sheet number
    and zone); off: the older text label (SECTION A-A / SCALE / LOCATION)."""
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("LocationLabelSW", True)


def _sheets(doc):
    return [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"]


def _page_of(view):
    for o in view.InList:
        if o.TypeId == "TechDraw::DrawPage":
            return o
        if o.TypeId == "TechDraw::DrawProjGroup":
            for q in o.InList:
                if q.TypeId == "TechDraw::DrawPage":
                    return q
    return None


def location_bubble_texts(view):
    """(upper, lower) of a Location Label on section or detail view `view`: the sheet number and the zone of
    its counterpart (the section line or detail circle on the parent view), as Document Properties >
    Location Label sets them (Upper Sheet, Lower Zone, Don't add same sheet number)."""
    from . import drawdocprops as DP
    doc = view.Document
    base = getattr(view, "BaseView", None)
    page, bpage = _page_of(view), (_page_of(base) if base is not None else None)
    zone, sheet = "", ""
    if base is not None and bpage is not None:
        bx, by = D.view_position(base)
        if view.TypeId == "TechDraw::DrawViewDetail":
            bx, by = DV.detail_circle_on_sheet(view)[0]
        zone = sheet_zone(bpage, bx, by)
        sheets = _sheets(doc)
        sheet = str(sheets.index(bpage) + 1) if bpage in sheets else ""
        if bpage is page and bool(DP.prop(doc, "loc_same")):
            sheet = ""          # Don't add same sheet number
    val = {"Sheet": sheet, "Zone": zone, "None": ""}
    return val.get(str(DP.prop(doc, "loc_upper") or "Sheet"), sheet), val.get(str(DP.prop(doc, "loc_lower") or "Zone"), zone)


def _detail_box(v):
    x, y = D.view_position(v)
    r = float(v.Radius) * DV.view_scale(v)
    return x - r, y - r, x + r, y + r


NOTE_KINDS = ("Note", "Balloon", "SurfaceFinish", "GeometricTolerance", "DatumFeature", "WeldSymbol", "DatumTarget")


def nearest_note(page, p, tol=12.0):
    best = None
    for o in page.Views:
        if getattr(o, "SWAnnotation", "") not in NOTE_KINDS:
            continue
        dist = math.hypot(float(o.X) - p[0], float(o.Y) - p[1])
        if dist <= tol and (best is None or dist < best[0]):
            best = (dist, o)
    return best[1] if best else None


def copy_note(page, src, x, y):
    s = svg_symbol(page, src.Name.rstrip("0123456789") or "Note", "", 0, (x, y), src.Label, src.SWAnnotation)
    s.Symbol = src.Symbol
    for name in src.PropertiesList:
        if name.startswith("SW") and name != "SWAnnotation":
            try:
                if name not in s.PropertiesList:
                    s.addProperty(src.getTypeIdOfProperty(name), name, "FreeCAD", "")
                setattr(s, name, getattr(src, name))
            except Exception as _fw_err:
                _fw_log("drawannot.py:7281", _fw_err)
    s.addProperty("App::PropertyString", "SWPatternOf", "FreeCAD", "seed annotation")
    s.SWPatternOf = src.Name
    return s


class LinearNotePatternPanel(D._Panel):
    TITLE = "Linear Note Pattern"
    PIXMAP = "TechDraw_Annotation"

    def build(self):
        self.say("Click the note to pattern.")
        box, lay = D._group("Direction 1", self.form)
        grid = QtWidgets.QGridLayout()
        self.spacing = QtWidgets.QDoubleSpinBox(box)
        self.spacing.setObjectName("SWNotePatSpacing")
        self.spacing.setRange(-1000, 1000)
        self.spacing.setValue(10.0)
        self.spacing.setSuffix("mm")
        self.count = QtWidgets.QSpinBox(box)
        self.count.setObjectName("SWNotePatCount")
        self.count.setRange(2, 200)
        self.count.setValue(3)
        self.angle = QtWidgets.QDoubleSpinBox(box)
        self.angle.setObjectName("SWNotePatAngle")
        self.angle.setRange(-360, 360)
        self.angle.setSuffix("°")
        for n, (lab, w) in enumerate((("Spacing:", self.spacing), ("Instances:", self.count), ("Angle:", self.angle))):
            grid.addWidget(QtWidgets.QLabel(lab, box), n, 0)
            grid.addWidget(w, n, 1)
        lay.addLayout(grid)
        self.lay.addWidget(box)

    def sheet_click(self, p):
        src = nearest_note(self.page, p)
        if src is None:
            self.say("Click on a note, balloon or symbol.")
            return True
        a = math.radians(self.angle.value())
        dx, dy = math.cos(a) * self.spacing.value(), math.sin(a) * self.spacing.value()
        x, y = float(src.X), float(src.Y)
        for j in range(1, self.count.value()):
            self.made.append(copy_note(self.page, src, x + dx * j, y + dy * j))
        self.doc.recompute()
        self.say("Pattern made. Click another note, or OK.")
        return True


class CircularNotePatternPanel(D._Panel):
    TITLE = "Circular Note Pattern"
    PIXMAP = "TechDraw_Annotation"

    def build(self):
        self.say("Click the pattern center, then the note to pattern.")
        box, lay = D._group("Parameters", self.form)
        grid = QtWidgets.QGridLayout()
        self.count = QtWidgets.QSpinBox(box)
        self.count.setObjectName("SWNotePatCount")
        self.count.setRange(2, 200)
        self.count.setValue(4)
        self.total = QtWidgets.QDoubleSpinBox(box)
        self.total.setObjectName("SWNotePatTotal")
        self.total.setRange(-360, 360)
        self.total.setValue(360)
        self.total.setSuffix("°")
        self.equal = QtWidgets.QCheckBox("Equal spacing", box)
        self.equal.setObjectName("SWNotePatEqual")
        self.equal.setChecked(True)
        grid.addWidget(QtWidgets.QLabel("Instances:", box), 0, 0)
        grid.addWidget(self.count, 0, 1)
        grid.addWidget(QtWidgets.QLabel("Angle:", box), 1, 0)
        grid.addWidget(self.total, 1, 1)
        lay.addLayout(grid)
        lay.addWidget(self.equal)
        self.lay.addWidget(box)
        self.centre = None

    def sheet_click(self, p):
        if self.centre is None:
            self.centre = p
            self.say("Click the note to pattern.")
            return True
        src = nearest_note(self.page, p)
        if src is None:
            self.say("Click on a note, balloon or symbol.")
            return True
        cx, cy = self.centre
        x, y = float(src.X) - cx, float(src.Y) - cy
        n = self.count.value()
        tot = self.total.value()
        step = tot / n if (self.equal.isChecked() and abs(abs(tot) - 360) < 1e-6) else \
            (tot / (n - 1) if self.equal.isChecked() else tot)
        for j in range(1, n):
            a = math.radians(step * j)
            self.made.append(copy_note(self.page, src, cx + x * math.cos(a) - y * math.sin(a),
                                       cy + x * math.sin(a) + y * math.cos(a)))
        self.centre = None
        self.doc.recompute()
        self.say("Pattern made. Click a center for another, or OK.")
        return True


# --------------------------------------------------------------------------- commands
COMMANDS = {
    "FreeWorks_DrawCenterMark": ("Center Mark", "TechDraw_ExtensionCircleCenterLines",
                                 "Adds a center mark to circles or arcs."),
    "FreeWorks_DrawCenterline": ("Centerline", "TechDraw_2LineCenterLine",
                                 "Adds a centerline between two edges of a view."),
    "FreeWorks_DrawModelItems": ("Model Items", "TechDraw_Dimension",
                                 "Brings dimensions from the model into the drawing views."),
    "FreeWorks_DrawHoleCallout": ("Hole Callout", "TechDraw_Balloon",
                                  "Adds a hole callout to a hole in a view."),
    "FreeWorks_DrawNote": ("Note", "TechDraw_Annotation", "Adds a note, with or without a leader."),
    "FreeWorks_DrawBalloon": ("Balloon", "TechDraw_Balloon", "Adds a balloon that points at a part."),
    "FreeWorks_DrawAutoBalloon": ("Auto Balloon", "TechDraw_Balloon", "Adds balloons for all the parts of a view."),
    "FreeWorks_DrawSurfaceFinish": ("Surface Finish", "TechDraw_SurfaceFinishSymbols",
                                    "Adds a surface finish symbol."),
    "FreeWorks_DrawGeometricTolerance": ("Geometric Tolerance", "TechDraw_Annotation",
                                         "Adds a geometric tolerance (feature control frame)."),
    "FreeWorks_DrawDatumFeature": ("Datum Feature", "TechDraw_Annotation", "Adds a datum feature symbol."),
    "FreeWorks_DrawDatumTarget": ("Datum Target", "TechDraw_Annotation", "Adds a datum target symbol."),
    "FreeWorks_DrawWeldSymbol": ("Weld Symbol", "TechDraw_WeldSymbol", "Adds a weld symbol."),
    "FreeWorks_DrawStackedBalloon": ("Stacked Balloon", "TechDraw_Balloon",
                                     "Adds a stack of balloons with one leader."),
    "FreeWorks_DrawRevisionCloud": ("Revision Cloud", "TechDraw_Annotation", "Adds a revision cloud."),
    "FreeWorks_DrawMultiJogLeader": ("Multi-jog Leader", "TechDraw_LeaderLine", "Adds a leader with bends."),
    "FreeWorks_DrawAreaHatch": ("Area Hatch/Fill", "TechDraw_Hatch", "Hatches or fills a closed area of a view."),
    "FreeWorks_DrawMagneticLine": ("Magnetic Line", "TechDraw_LeaderLine", "Lines up balloons, notes, revision symbols, geometric tolerances, weld and surface finish symbols along a line."),
    "FreeWorks_DrawCaterpillar": ("Caterpillar", "TechDraw_WeldSymbol", "Shows a weld bead along an edge."),
    "FreeWorks_DrawEndTreatment": ("End Treatment", "TechDraw_WeldSymbol", "Shows the end of a weld bead."),
    "FreeWorks_DrawDowelPin": ("Dowel Pin Symbol", "TechDraw_ExtensionCircleCenterLines",
                               "Adds a dowel pin symbol to a circle."),
    "FreeWorks_DrawLocationLabel": ("Location Label", "TechDraw_Annotation",
                                    "Labels a section or detail view with where it is cut."),
    "FreeWorks_DrawLinearNotePattern": ("Linear Note Pattern", "TechDraw_Annotation", "Copies a note in a row."),
    "FreeWorks_DrawCircularNotePattern": ("Circular Note Pattern", "TechDraw_Annotation",
                                          "Copies a note around a center."),
}
PANELS = {"FreeWorks_DrawCenterMark": CenterMarkPanel, "FreeWorks_DrawCenterline": CenterlinePanel,
          "FreeWorks_DrawModelItems": ModelItemsPanel, "FreeWorks_DrawHoleCallout": HoleCalloutPanel,
          "FreeWorks_DrawNote": NotePanel, "FreeWorks_DrawBalloon": BalloonPanel,
          "FreeWorks_DrawAutoBalloon": AutoBalloonPanel, "FreeWorks_DrawSurfaceFinish": SurfaceFinishPanel,
          "FreeWorks_DrawGeometricTolerance": GeometricTolerancePanel,
          "FreeWorks_DrawDatumFeature": DatumFeaturePanel, "FreeWorks_DrawDatumTarget": DatumTargetPanel,
          "FreeWorks_DrawWeldSymbol": WeldSymbolPanel, "FreeWorks_DrawStackedBalloon": StackedBalloonPanel,
          "FreeWorks_DrawRevisionCloud": RevisionCloudPanel, "FreeWorks_DrawMultiJogLeader": MultiJogLeaderPanel,
          "FreeWorks_DrawAreaHatch": AreaHatchPanel, "FreeWorks_DrawMagneticLine": MagneticLinePanel,
          "FreeWorks_DrawCaterpillar": CaterpillarPanel, "FreeWorks_DrawEndTreatment": EndTreatmentPanel,
          "FreeWorks_DrawDowelPin": DowelPinPanel, "FreeWorks_DrawLocationLabel": LocationLabelPanel,
          "FreeWorks_DrawLinearNotePattern": LinearNotePatternPanel,
          "FreeWorks_DrawCircularNotePattern": CircularNotePatternPanel}



def _model3d():
    """drawmbd when a part or assembly window is active (the 3D, MBD versions of the commands)."""
    try:
        from . import drawmbd
    except Exception:
        return None
    return drawmbd if drawmbd.model_doc() is not None else None

class _Command:
    def __init__(self, name):
        self.name = name
        self.text, self.pixmap, self.tip = COMMANDS[name]

    def GetResources(self):
        return {"MenuText": self.text, "ToolTip": self.tip, "Pixmap": D.pixmap(self.pixmap)}

    def IsActive(self):
        model = _model3d()
        if model is not None:
            return model.active(self.name)     # in a part or assembly: the 3D (MBD) annotation
        page = D.active_page()
        if page is None or D.busy() or not D.sheet_shown(page):
            return False
        try:
            from . import drawsheet
            if drawsheet.greyed_on_format(page, self.name):
                return False                    # SolidWorks greys it while the sheet format is edited
        except Exception as _fw_err:
            _fw_log("drawannot.py:7463", _fw_err)
        if self.name in ("FreeWorks_DrawNote", "FreeWorks_DrawSurfaceFinish", "FreeWorks_DrawGeometricTolerance",
                         "FreeWorks_DrawWeldSymbol", "FreeWorks_DrawRevisionCloud", "FreeWorks_DrawMultiJogLeader",
                         "FreeWorks_DrawDatumTarget", "FreeWorks_DrawMagneticLine"):
            return True            # these go anywhere on the sheet
        if self.name in ("FreeWorks_DrawLinearNotePattern", "FreeWorks_DrawCircularNotePattern"):
            return any(getattr(v, "SWAnnotation", "") in NOTE_KINDS for v in page.Views)
        return True                # SolidWorks starts the tool and its PM waits for a pick (a view, an edge...)

    def Activated(self):
        model = _model3d()
        if model is not None:
            model.run(self.name)
            return
        page = D.active_page()
        if page is not None:
            D._show(PANELS[self.name](page))


def register():
    for name in COMMANDS:
        if name not in Gui.listCommands():
            Gui.addCommand(name, _Command(name))


# SolidWorks: a picked surface finish, tolerance or weld symbol opens its PM on it (drawannotedit, on by default); the panels
# keep their settings on what they place so that PM can show them
try:
    from . import drawannotedit as _fw_annotedit
    _fw_annotedit.install(SurfaceFinishPanel, GeometricTolerancePanel, WeldSymbolPanel, DatumTargetPanel)
    from . import drawcloudedit as _fw_cloudedit           # a revision cloud keeps its outline for its pick PM
    _fw_cloudedit.install(RevisionCloudPanel)
except Exception as _fw_err:
    _fw_log("drawannot.py:annotedit install", _fw_err)
try:
    from . import drawhatchedit as _fw_hatchedit
    _fw_hatchedit.install(AreaHatchPanel)
except Exception as _fw_err:
    _fw_log("drawannot.py:hatchedit install", _fw_err)
try:    # SolidWorks: the Auto Balloon PM's settings act on the views already ballooned (drawautoballoonlive, on by default)
    from . import drawautoballoonlive as _fw_balloonlive
    _fw_balloonlive.install(AutoBalloonPanel)
except Exception as _fw_err:
    _fw_log("drawannot.py:balloonlive install", _fw_err)
try:    # SolidWorks: the Auxiliary View follows the pointer in line with its parent (drawauxghost, on by default)
    from . import drawauxghost as _fw_auxghost
    _fw_auxghost.install(D.AuxiliaryViewPanel)
except Exception as _fw_err:
    _fw_log("drawannot.py:auxghost install", _fw_err)
try:    # SolidWorks: the Layer toolbar acts on a picked center mark or centerline, not its whole view (drawlayerpick, on by default)
    from . import drawlayerpick as _fw_layerpick, drawpmparts as _fw_pp
    _fw_layerpick.install(_fw_pp)
except Exception as _fw_err:
    _fw_log("drawannot.py:layerpick install", _fw_err)
try:    # SolidWorks: Hide/Show Edges keeps hidden edges faint on the sheet, a click shows one again (drawhidetoggle, on by default)
    from . import drawhidetoggle as _fw_hidetoggle, drawviewcmds as _fw_vc
    _fw_hidetoggle.install(_fw_vc.HideShowEdgesPanel)
except Exception as _fw_err:
    _fw_log("drawannot.py:hidetoggle install", _fw_err)
try:    # SolidWorks: Shift+click a circle in Smart Dimension gives its Min / Max (drawdimshift, on by default)
    from . import drawdimshift as _fw_dimshift, drawdimtools as _fw_dt
    _fw_dimshift.install(_fw_dt)
except Exception as _fw_err:
    _fw_log("drawannot.py:dimshift install", _fw_err)
try:    # SolidWorks: Ctrl+click in the Note PM gives a note more leaders (drawnoteleaders, on by default)
    from . import drawnoteleaders as _fw_noteleaders
    import sys as _fw_sys
    _fw_noteleaders.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:noteleaders install", _fw_err)
try:    # SolidWorks: the Centerline PM takes a single cylindrical or conical face (drawclface, on by default)
    from . import drawclface as _fw_clface
    _fw_clface.install(CenterlinePanel)
except Exception as _fw_err:
    _fw_log("drawannot.py:clface install", _fw_err)
try:    # SolidWorks: the note Formatting toolbar and the full note Border list (drawnoteformat, on by default)
    from . import drawnoteformat as _fw_noteformat
    import sys as _fw_sys
    _fw_noteformat.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:noteformat install", _fw_err)
try:    # SolidWorks: the feature control frame's full composite / stacked second row (drawgtoledit, on by default)
    from . import drawgtoledit as _fw_gtoledit
    import sys as _fw_sys
    _fw_gtoledit.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:gtoledit install", _fw_err)
def _install_with_tables(install):
    # When drawtables imports this module first, its panel and row
    # provider do not exist until this module has returned.
    import sys
    tables = sys.modules.get(__package__ + ".drawtables")
    pending = getattr(tables, "_pending_annotation_hooks", None)
    if pending is not None:
        pending.append(install)
    else:
        install(sys.modules[__name__])


try:    # SolidWorks: a picked revision symbol or stacked balloon opens its PM; one weld edit path (drawsymedit, off)
    from . import drawsymedit as _fw_symedit
    _install_with_tables(_fw_symedit.install)
except Exception as _fw_err:
    _fw_log("drawannot.py:symedit install", _fw_err)
try:    # SolidWorks: a picked caterpillar or end treatment opens its PM to edit it (drawbeadedit, on by default)
    from . import drawbeadedit as _fw_beadedit
    import sys as _fw_sys
    _fw_beadedit.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:beadedit install", _fw_err)
try:    # SolidWorks: Model Items' Cosmetic thread callouts (drawthreadcallout, on by default)
    from . import drawthreadcallout as _fw_threadcallout
    import sys as _fw_sys
    _fw_threadcallout.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:threadcallout install", _fw_err)
try:    # SolidWorks: a picked chamfer dimension opens its PM to edit it (drawchamferedit, on by default)
    from . import drawchamferedit as _fw_chamferedit
    import sys as _fw_sys
    _fw_chamferedit.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:chamferedit install", _fw_err)
try:    # SolidWorks: a picked arc length or angular running dimension opens its PM (drawarcrunedit, on by default)
    from . import drawarcrunedit as _fw_arcrunedit
    import sys as _fw_sys
    _fw_arcrunedit.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:arcrunedit install", _fw_err)
try:    # SolidWorks: a picked ordinate dimension set opens its PM (drawordedit, on by default)
    from . import drawordedit as _fw_ordedit
    import sys as _fw_sys
    _fw_ordedit.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:ordedit install", _fw_err)
try:    # SolidWorks: Center Mark PM's slot center marks, at the ends or the slot centre (drawslotmark, on by default)
    from . import drawslotmark as _fw_slotmark
    import sys as _fw_sys
    _fw_slotmark.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:slotmark install", _fw_err)
try:    # SolidWorks: cosmetic thread lines in views follow their threads (drawthreadfollow, on by default)
    from . import drawthreadfollow as _fw_threadfollow
    import sys as _fw_sys
    _fw_threadfollow.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:threadfollow install", _fw_err)
try:    # SolidWorks: a surface finish or weld symbol on a model edge stays on it (drawedgefollow, on by default)
    from . import drawedgefollow as _fw_edgefollow
    import sys as _fw_sys
    _fw_edgefollow.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:edgefollow install", _fw_err)
try:    # SolidWorks: datum feature square on its edge; datum symbols stay on their edge (drawdatumedge, on by default)
    from . import drawdatumedge as _fw_datumedge
    import sys as _fw_sys
    _fw_datumedge.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:datumedge install", _fw_err)
try:    # SolidWorks: a note's leader attached to a model edge stays on it (drawnotefollow, on by default)
    from . import drawnotefollow as _fw_notefollow
    import sys as _fw_sys
    _fw_notefollow.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:notefollow install", _fw_err)
try:    # SolidWorks: an annotation whose edge is gone goes dangling, and can be attached again (drawedgedangle, on by default)
    from . import drawedgedangle as _fw_edgedangle
    import sys as _fw_sys
    _fw_edgedangle.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:edgedangle install", _fw_err)
try:    # SolidWorks: drag a note's leader end on the sheet; dropped on an edge it attaches (drawleaderdrag, on by default)
    from . import drawleaderdrag as _fw_leaderdrag
    import sys as _fw_sys
    _fw_leaderdrag.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:leaderdrag install", _fw_err)
try:    # SolidWorks: a stacked balloon's balloons follow the BOM (drawstackfollow, on by default)
    from . import drawstackfollow as _fw_stackfollow
    import sys as _fw_sys
    _fw_stackfollow.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:stackfollow install", _fw_err)
try:    # SolidWorks: dimensions stay linked to their Style; updating the style updates them (drawstylelink, on by default)
    from . import drawstylelink as _fw_stylelink
    import sys as _fw_sys
    _fw_stylelink.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:stylelink install", _fw_err)
try:    # SolidWorks: the Dimension PM's DimXpert mode dimensions a picked feature (drawdimxpert, on by default)
    from . import drawdimxpert as _fw_dimxpert
    import sys as _fw_sys
    _fw_dimxpert.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:dimxpert install", _fw_err)
try:    # SolidWorks: a revision cloud in a view follows the view's scale (drawcloudscale, on by default)
    from . import drawcloudscale as _fw_cloudscale
    import sys as _fw_sys
    _fw_cloudscale.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:cloudscale install", _fw_err)
try:    # SolidWorks: center marks and centerlines keep their sheet size when the view's scale changes (drawmarkscale, on by default)
    from . import drawmarkscale as _fw_markscale
    import sys as _fw_sys
    _fw_markscale.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:markscale install", _fw_err)
try:    # SolidWorks: annotations attached to a view turn with it when the view is rotated (drawrotfollow, on by default)
    from . import drawrotfollow as _fw_rotfollow
    import sys as _fw_sys
    _fw_rotfollow.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:rotfollow install", _fw_err)
try:    # SolidWorks: ordinate sets, angular running and dimensions stay right after Rotate View or a scale change (drawdimfollow, on by default)
    from . import drawdimfollow as _fw_dimfollow
    import sys as _fw_sys
    _fw_dimfollow.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:dimfollow install", _fw_err)
try:    # SolidWorks: a hole callout on a plain hole with a cosmetic thread calls out the thread too (drawholethread, on by default)
    from . import drawholethread as _fw_holethread
    import sys as _fw_sys
    _fw_holethread.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:holethread install", _fw_err)
try:    # SolidWorks: a feature control frame attached to a dimension, under its text (drawgtoldim, on by default)
    from . import drawgtoldim as _fw_gtoldim
    import sys as _fw_sys
    _fw_gtoldim.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:gtoldim install", _fw_err)
try:    # SolidWorks: the feature control frame's All around / All over, Between and Unequally disposed (drawgtolmods, on by default)
    from . import drawgtolmods as _fw_gtolmods
    import sys as _fw_sys
    _fw_gtolmods.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:gtolmods install", _fw_err)
try:    # SolidWorks: a weld symbol from the model stays linked to its weld bead (drawweldfollow, on by default)
    from . import drawweldfollow as _fw_weldfollow
    import sys as _fw_sys
    _fw_weldfollow.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:weldfollow install", _fw_err)
try:    # SolidWorks: far-side datum targets get a dashed leader; target areas keep to the view's scale (drawtargetside, on by default)
    from . import drawtargetside as _fw_targetside
    import sys as _fw_sys
    _fw_targetside.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:targetside install", _fw_err)
try:    # SolidWorks: bold / italic / underlined words in a note (drawnoterich, on by default)
    from . import drawnoterich as _fw_noterich
    import sys as _fw_sys
    _fw_noterich.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:noterich install", _fw_err)
try:    # SolidWorks: Model Items brings in the sketches' angles (drawmiangle, on by default)
    from . import drawmiangle as _fw_miangle
    import sys as _fw_sys
    _fw_miangle.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:miangle install", _fw_err)
try:    # SolidWorks: Hole Tables list holes and slots, not fillets (drawholeslots, on by default)
    from . import drawholeslots as _fw_holeslots
    _install_with_tables(_fw_holeslots.install)
except Exception as _fw_err:
    _fw_log("drawannot.py:holeslots install", _fw_err)
try:    # SolidWorks: the revision table's ZONE follows the revision symbols (drawrevzone, on by default)
    from . import drawrevzone as _fw_revzone
    import sys as _fw_sys
    _fw_revzone.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:revzone install", _fw_err)
try:    # SolidWorks: equations in table cells (drawtableeq, on by default)
    from . import drawtableeq as _fw_tableeq
    import sys as _fw_sys
    _fw_tableeq.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:tableeq install", _fw_err)
try:    # SolidWorks: table cells linked to properties (drawtablelink, on by default)
    from . import drawtablelink as _fw_tablelink
    import sys as _fw_sys
    _fw_tablelink.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:tablelink install", _fw_err)
try:    # SolidWorks: Child component display when used as subassembly (drawbomchild, on by default)
    from . import drawbomchild as _fw_bomchild
    _install_with_tables(_fw_bomchild.install)
except Exception as _fw_err:
    _fw_log("drawannot.py:bomchild install", _fw_err)
try:    # SolidWorks: table equations and links follow Insert / Delete / Move / Sort (drawtableshift, on by default)
    from . import drawtableshift as _fw_tableshift
    import sys as _fw_sys
    _fw_tableshift.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:tableshift install", _fw_err)
try:    # SolidWorks: a hole callout on a slot (drawslotcallout, on by default)
    from . import drawslotcallout as _fw_slotcallout
    import sys as _fw_sys
    _fw_slotcallout.install(_fw_sys.modules[__name__])
except Exception as _fw_err:
    _fw_log("drawannot.py:slotcallout install", _fw_err)
try:    # SolidWorks: an Equation column in a Bill of Materials (drawbomeqcol, on by default)
    from . import drawbomeqcol as _fw_bomeqcol
    _install_with_tables(_fw_bomeqcol.install)
except Exception as _fw_err:
    _fw_log("drawannot.py:bomeqcol install", _fw_err)
