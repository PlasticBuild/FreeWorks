# SPDX-License-Identifier: LGPL-2.1-or-later
"""What the next click gives, in blue on the sheet, while a section, detail or removed section view is being placed: the
cutting line or the detail circle as it follows the pointer, and once it is set, the outline of the new view.

The section is drawn where the click puts it: in line with its parent along its arrows. These lines lie above everything
else on the sheet (z 1e6) and are left out of prints, exports and copies (drawprint.only_drawing)."""
import math

import FreeCAD as App
from PySide import QtCore, QtGui, QtWidgets

from . import drawings as D

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "SectionDetailPreview"          # on by default

PAST = 10.0                             # sheet mm a cutting line runs past the view, as TechDraw draws it
HALF_PAST = 4.0                         # and that of a half section (drawviews.half_profile)
STEM, HEAD, LETTER = 9.0, 3.5, 7.0      # sheet mm: arrow, its head, the letter
CLOSE = 2.0                             # sheet mm: this near its first corner a click closes a profile

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)


class Sketch:
    """The blue lines of one page of the PropertyManager: a chain line, dashed lines and filled arrows."""

    def __init__(self, sheet):
        self.sheet = sheet              # the sheet's QGraphicsView
        self.items = None
        self.shown = None               # what is drawn now, for the checks

    def _make(self):
        colour = QtGui.QColor(D.GHOST_COLOR)
        out = {}
        for name, style in (("chain", QtCore.Qt.DashDotLine), ("dash", QtCore.Qt.DashLine), ("solid", QtCore.Qt.SolidLine)):
            pen = QtGui.QPen(colour, 1.0, style)
            pen.setCosmetic(True)
            it = QtWidgets.QGraphicsPathItem()
            it.setPen(pen)
            it.setBrush(QtGui.QBrush(colour) if name == "solid" else QtGui.QBrush(QtCore.Qt.NoBrush))
            it.setZValue(1e6)
            it.setAcceptedMouseButtons(QtCore.Qt.NoButton)
            self.sheet.scene().addItem(it)
            out[name] = it
        return out

    def draw(self, line=(), circle=None, box=None, new=None, guide=None, arrows=(), letter="", marks=()):
        """line: the cutting line or profile (sheet points); circle: (centre, radius) of the detail circle; box: (centre, size)
        and new: (centre, radius), the outline of the new view; guide: the two ends of the line it slides on; arrows:
        [(tip, the way back from it)] with letter; marks: points already clicked."""
        self.shown = dict(line=list(line), circle=circle, box=box, new=new, guide=guide, arrows=list(arrows), marks=list(marks))
        chain, dash, solid = QtGui.QPainterPath(), QtGui.QPainterPath(), QtGui.QPainterPath()
        for pts, path in ((line, chain), (guide or (), chain)):
            for i, q in enumerate(pts):
                (path.lineTo if i else path.moveTo)(D.to_scene(*q))
        for round_, path in ((circle, chain), (new, dash)):
            if round_ is not None:
                path.addEllipse(D.to_scene(*round_[0]), round_[1] * D.REZ, round_[1] * D.REZ)
        if box is not None:
            (x, y), (w, h) = box
            dash.addRect(QtCore.QRectF(D.to_scene(x - w / 2, y + h / 2), D.to_scene(x + w / 2, y - h / 2)))
        for x, y in marks:
            for dx, dy in ((1.0, 0.0), (0.0, 1.0)):
                solid.moveTo(D.to_scene(x - dx, y - dy))
                solid.lineTo(D.to_scene(x + dx, y + dy))
        font = QtGui.QFont(App.ParamGet("User parameter:BaseApp/Preferences/Mod/TechDraw/Labels").GetString("LabelFont", "osifont"))
        font.setPixelSize(int(LETTER * D.REZ))
        for (x, y), (ux, uy) in arrows:
            solid.moveTo(D.to_scene(x, y))
            solid.lineTo(D.to_scene(x + ux * STEM, y + uy * STEM))
            nx, ny = x + ux * HEAD, y + uy * HEAD
            solid.addPolygon(QtGui.QPolygonF([D.to_scene(x, y), D.to_scene(nx - uy * HEAD / 7, ny + ux * HEAD / 7),
                                              D.to_scene(nx + uy * HEAD / 7, ny - ux * HEAD / 7), D.to_scene(x, y)]))
            if letter:
                text = QtGui.QPainterPath()
                text.addText(0, 0, font, letter)
                far = STEM + 3.5
                solid.addPath(text.translated(D.to_scene(x + ux * far, y + uy * far) - text.boundingRect().center()))
        if self.items is None:
            self.items = self._make()
        for name, path in (("chain", chain), ("dash", dash), ("solid", solid)):
            self.items[name].setPath(path)

    def clear(self):
        self.shown = None
        items, self.items = self.items, None
        for it in (items or {}).values():
            try:
                it.scene().removeItem(it)
            except (RuntimeError, AttributeError) as err:          # the sheet was closed: its scene took them along
                _fw_log("drawplacing.py:clear", err)


def _sketch(panel):
    clicks = getattr(panel, "clicks", None)
    if clicks is None or clicks.view is None or clicks.owner is None:
        return None
    if clicks.sketch is None:
        clicks.sketch = Sketch(clicks.view)
    return clicks.sketch


def _show(panel, p, parts):
    """Draws what parts(panel, p) gives; nothing, when that is None."""
    sketch = _sketch(panel)
    if sketch is None:
        return
    base = getattr(panel, "base", None)
    try:
        want = parts(panel, p) if enabled() and (base is None or base.isAttachedToDocument()) else None
    except Exception as error:                  # no preview is better than a page that takes no click
        _fw_log("drawplacing.py:" + parts.__name__, error)
        want = None
    if want:
        sketch.draw(**want)
    else:
        sketch.clear()


# --------------------------------------------------------------------------- lines on the sheet
def _unit(a, b):
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    return ((b[0] - a[0]) / L, (b[1] - a[1]) / L) if L > 1e-9 else None


def _reach(box, at, way):
    """How far the box (xmin, ymin, xmax, ymax) reaches from at along way: (least, most)."""
    ts = [(x - at[0]) * way[0] + (y - at[1]) * way[1] for x in box[::2] for y in box[1::2]]
    return min(ts), max(ts)


def across(box, at, way, past=PAST):
    """The line through at along way, across the whole box."""
    lo, hi = _reach(box, at, way)
    return [(at[0] + way[0] * t, at[1] + way[1] * t) for t in (lo - past, hi + past)]


def _leaves(box, at, way):
    """How far from at, in the box, a line along way leaves the box."""
    return min((box[2 * (w > 0) + i] - at[i]) / w for i, w in enumerate(way) if abs(w) > 1e-9)


def _legs(box, line, way):
    """How long the two legs of a bent line are together: each as far as it goes in the box, or as the corners of the box
    behind it reach along it. way: the way to the viewer, from the last leg."""
    at, last = line[1], _unit(line[1], line[2])
    left = last[0] * way[1] - last[1] * way[0] > 0
    corners = [(box[i] - at[0], box[j] - at[1]) for i in (0, 2) for j in (1, 3)]
    total = 0.0
    for q, turn in ((line[0], not left), (line[2], left)):      # the first leg is walked the other way round
        u = _unit(at, q)
        behind = [x * u[0] + y * u[1] for x, y in corners if (u[0] * y - u[1] * x) * (-1 if turn else 1) > 0]
        total += max([0.0, _leaves(box, at, u)] + behind)
    return total


def to_ends(pts, box, past=PAST):
    """The cutting line pts with both ends past mm out of the view's box, along its first and last leg. A stepped line is
    as long as the whole view (what lies behind it is seen too), a bent one ends where it leaves the view."""
    pts = [tuple(q) for q in pts]
    ways = _unit(pts[1], pts[0]), _unit(pts[-2], pts[-1])
    if None in ways:
        return pts
    bent = abs(ways[0][0] * ways[1][1] - ways[0][1] * ways[1][0]) > 1e-6
    for end, other, way in ((0, 1, ways[0]), (-1, -2, ways[1])):
        t = max(0.0, _leaves(box, pts[other], way) if bent else _reach(box, pts[other], way)[1]) + past
        pts[end] = (pts[other][0] + way[0] * t, pts[other][1] + way[1] * t)
    return pts


def cut_way(kind, line):
    """The way a Vertical, Horizontal or Auxiliary cutting line runs."""
    return {"Vertical": (0.0, 1.0), "Horizontal": (1.0, 0.0)}.get(kind) or _unit(*line)


def _seen(base, nd):
    """The way on the sheet from base to a view that looks along nd at it."""
    _d, x, y = D.shown_frame(base)
    return _unit((0.0, 0.0), (nd.dot(x), nd.dot(y)))


def _arrows(pts, way):
    """An arrow at each end of the cutting line, square to its last leg, on the side of way."""
    out = []
    for end, other in ((pts[0], pts[1]), (pts[-1], pts[-2])):
        ex, ey = _unit(other, end) or (1.0, 0.0)
        s = 1.0 if -ey * way[0] + ex * way[1] >= 0 else -1.0
        out.append((end, (-ey * s, ex * s)))
    return out


def _once(panel, fn, *args):
    """fn(*args), worked out once for an open page: reading the model takes too long for every move of the pointer."""
    known = panel.__dict__.setdefault("_placing", {})
    key = (fn.__name__,) + tuple(a.Name if hasattr(a, "Name") else tuple(round(c, 6) for c in a) if a is not None else a for a in args)
    if key not in known:
        known[key] = fn(*args)
    return known[key]


def _box(panel, v):
    """drawviews.view_box, read once while the view stands still: for a view with thousands of lines that takes too long too."""
    from . import drawready, drawviews as DV
    known = panel.__dict__.setdefault("_placing", {})
    key = "box", v.Name, D.view_position(v), DV.view_scale(v)
    if key not in known:
        box = DV.view_box(v)
        if not drawready.idle():                # its lines are still being worked out
            return box
        known[key] = box
    return known[key]


def _view_at(panel, p):
    """drawviews.view_at."""
    from . import drawviews as DV
    hold = []
    for v in D.views_of(panel.page):
        if v.TypeId != "TechDraw::DrawViewDetail":
            a, b, c, d = _box(panel, v)
            if a - 3.0 <= p[0] <= c + 3.0 and b - 3.0 <= p[1] <= d + 3.0:
                hold.append(v)
    return hold[0] if len(hold) == 1 else DV.view_at(panel.page, p) if hold else None


def _edges(base):
    """[(number, edge, its box)] of base's edges."""
    from . import drawannot
    return [(i, e, e.BoundBox) for i, e in drawannot.edges(base)]


def _edge_at(panel, base, p):
    """The edge a click at p takes on the Removed Section page (drawannot.edge_at)."""
    import Part
    from . import drawviews as DV
    x, y = DV.to_geometry(base, p)
    reach, at, near = 3.0 / DV.view_scale(base), Part.Vertex(App.Vector(x, y, 0)), []
    for i, e, b in _once(panel, _edges, base):
        if b.XMin - reach <= x <= b.XMax + reach and b.YMin - reach <= y <= b.YMax + reach:
            near.append((e.distToShape(at)[0], i, e))
    near.sort(key=lambda q: q[:2])
    return near[0][1:] if near and near[0][0] <= reach else None


def _boxes(base):
    """The boxes of the solids that base shows."""
    from . import drawviews as DV
    shapes = [DV.placed_shape(o) if hasattr(o, "Shape") else o for o in DV.source_shapes(base)]
    return [q.BoundBox for s in shapes if s is not None and not s.isNull() for q in s.Solids or [s]]


def _behind(corners, nd, cut):
    """The corners of a box (in the order of _outline) that a plane through cut leaves, looking along nd, and those it makes."""
    off = [(c - cut).dot(nd) for c in corners]
    out = [c for c, t in zip(corners, off) if t < 1e-6]
    for i in range(8):
        for j in (i ^ 1, i ^ 2, i ^ 4):
            if off[i] < -1e-6 and off[j] > 1e-6:
                out.append(corners[i] + (corners[j] - corners[i]) * (off[i] / (off[i] - off[j])))
    return out if min(off) < -1e-6 else []


def _outline(panel, base, nd, xdir, cut=None):
    """(width, height, middle) of base's model seen along nd, in the model's size, or None when nothing is left. cut: a point
    of the section's plane; what lies between it and the viewer is gone."""
    def outline(base, nd, xdir, cut):
        axes, lo, hi = (xdir, nd.cross(xdir), nd), [1e99] * 3, [-1e99] * 3
        for b in _once(panel, _boxes, base):
            corners = [App.Vector(x, y, z) for x in (b.XMin, b.XMax) for y in (b.YMin, b.YMax) for z in (b.ZMin, b.ZMax)]
            if cut is not None:
                corners = _behind(corners, nd, cut)
            if corners:
                spans = [(min(q), max(q)) for q in ([c.dot(a) for c in corners] for a in axes)]
                lo, hi = [min(a, q[0]) for a, q in zip(lo, spans)], [max(a, q[1]) for a, q in zip(hi, spans)]
        if lo[0] > hi[0]:
            return None
        return hi[0] - lo[0], hi[1] - lo[1], sum((a * ((x + y) / 2) for a, x, y in zip(axes, lo, hi)), App.Vector())
    return _once(panel, outline, base, nd, xdir, cut)


# --------------------------------------------------------------------------- Section View
def _section_line(panel, p):
    """(the view being cut, its cutting line so far with the pointer at p, points clicked), None without one."""
    from . import drawviews as DV
    half, kind = panel.tabs.currentIndex() == 1, panel.kind_name()
    if panel.line is None:
        begun = panel.points or ([panel.first] if panel.first is not None else [])
        base = panel.base if begun else _view_at(panel, p) if p is not None else None
        if base is None or p is None:
            return None
        if half:
            return base, DV.half_profile(base, p, panel.half.currentText()), []
        if kind == "Aligned":
            if not begun:
                return None
            return base, [begun[0], p] if len(begun) == 1 else to_ends([begun[1], begun[0], p], _box(panel, base)), begun
        if kind == "Auxiliary" and not begun:
            return None
        way = cut_way(kind, (begun[0], p) if begun else None)
        if way is None:
            return None
        at = ((begun[0][0] + p[0]) / 2, (begun[0][1] + p[1]) / 2) if begun else p
        return base, across(_box(panel, base), at, way), begun
    base = panel.base
    if isinstance(panel.line, list):
        return base, panel.line, []
    offsets, marks = list(panel.offsets), list(panel.offset_clicks)
    if p is not None and len(marks) == (2 if panel.offset_mode == "Notch" else 1):
        offsets.append(tuple([panel.offset_mode] + marks + [p]))
    if offsets:
        return base, to_ends(DV.offset_line(base, kind, panel.line, offsets), _box(panel, base)), marks
    a, b = panel.line
    return base, across(_box(panel, base), ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), cut_way(kind, panel.line)), marks


def _in_line(panel, base, way, p):
    """Where the pointer p puts a view that slides along way, in line with base: (the middle of base, the view's middle)."""
    from . import drawviews as DV
    a, b, c, d = _box(panel, base)
    m = (a + c) / 2, (b + d) / 2
    t = (p[0] - m[0]) * way[0] + (p[1] - m[1]) * way[1]
    return m, (m[0] + way[0] * t, m[1] + way[1] * t)


def _new_section(panel, base, p):
    """(the way to the viewer on the sheet, box, guide) of the section that a click at p makes, as drawviews makes it."""
    from . import drawviews as DV
    line, half, own = panel.line, panel.tabs.currentIndex() == 1, DV.view_scale(base)
    mode, factor = D.view_scale_choice(panel, base)
    k = {"Parent": own, "Sheet": float(panel.page.Scale)}.get(mode, factor)
    if half:
        nd = D._unit(_once(panel, DV.to_model, base, line[0]) - _once(panel, DV.to_model, base, line[1]))
        seen = _outline(panel, base, nd, D._unit(D.view_frame(base)[0].cross(nd)))
        return _seen(base, nd), seen and (p, (seen[0] * k, seen[1] * k)), None      # a half section is free
    kind, side, cut = panel.kind_name(), panel.fixed_side(), None
    if isinstance(line, list):
        kind, leg, mid = "Auxiliary", line[-2:], ((line[1][0] + line[2][0]) / 2, (line[1][1] + line[2][1]) / 2)
    elif panel.offsets:
        pts = DV.offset_line(base, kind, line, panel.offsets)
        way = cut_way(kind, pts[:2])
        leg, mid = (pts[0], (pts[0][0] + way[0], pts[0][1] + way[1])), (sum(q[0] for q in pts) / len(pts), sum(q[1] for q in pts) / len(pts))
    else:
        leg, mid = line, ((line[0][0] + line[1][0]) / 2, (line[0][1] + line[1][1]) / 2)
        cut = _once(panel, DV.to_model, base, mid)
    nd, xdir, _normal = DV.section_frame(base, kind, leg, side or (p[0] - mid[0], p[1] - mid[1]), D.third_angle(panel.page))
    way = _seen(base, nd)
    m, at = _in_line(panel, base, way, p)
    seen = _outline(panel, base, nd, xdir, cut)
    if seen is None:
        return way, None, None
    w, h, middle = seen
    if isinstance(line, list):                  # unfolded: as long as its two legs with what is seen behind them
        w = _legs(_box(panel, base), line, way) / own
    elif kind != "Auxiliary":                   # in line by the model's origin, unless it is seen the other way round
        _d, x, y = D.shown_frame(base)
        axis, i = (y, 1) if kind == "Vertical" else (x, 0)
        if (nd.cross(xdir) if i else xdir).dot(axis) > 0:
            at = list(at)
            at[i] = D.view_position(base)[i] + (middle - _once(panel, DV.placed_centre, base)).dot(axis) * own
            at = tuple(at)
    return way, (at, (w * k, h * k)), (m, at)


def _section(panel, p):
    if panel.section is not None:
        return None
    got = _section_line(panel, p)
    if got is None:
        return None
    base, pts, marks = got
    out = dict(line=pts, marks=marks)
    if panel.line is None or panel.offset_mode is not None or p is None:
        return out
    from . import drawviews as DV
    a, b, c, d = _box(panel, base)
    over = a - PAST <= p[0] <= c + PAST and b - PAST <= p[1] <= d + PAST
    if panel.page_no == 2 or not over:          # the next click places the section (over the view, more of the line may come)
        way, box, guide = _new_section(panel, base, p)
        half = panel.tabs.currentIndex() == 1
        out.update(box=box, guide=guide, letter=panel.label.text().strip(),
                   arrows=[(pts[0], way), (pts[-1], way)] if half else _arrows(pts, way))
    return out


def section(panel, p=None):
    _show(panel, p, _section)


# --------------------------------------------------------------------------- Detail View
def _detail(panel, p):
    if panel.detail is not None:
        return None
    from . import drawviews as DV
    if panel.radius is None:
        if panel.as_profile.isChecked():
            if not panel.profile:
                return None
            shut = p is not None and len(panel.profile) >= 3 and math.dist(p, panel.profile[0]) < CLOSE
            return dict(line=panel.profile + ([panel.profile[0]] if shut else [p] if p is not None else []), marks=panel.profile[:1])
        if panel.centre is None or p is None:
            return None
        return dict(circle=(panel.centre, max(0.5, math.dist(p, panel.centre))), marks=[panel.centre])
    out = dict(line=panel.profile + panel.profile[:1]) if panel.as_profile.isChecked() else dict(circle=(panel.centre, panel.radius))
    if p is not None:
        out["new"] = p, panel.radius * panel.chosen_scale() / DV.view_scale(panel.base)
    return out


def detail(panel, p=None):
    _show(panel, p, _detail)


def _circle(panel, p):
    if panel.centre is None or p is None:
        return None
    return dict(circle=(panel.centre, math.dist(p, panel.centre)), marks=[panel.centre])


def circle(panel, p=None):
    """Edit Detail Circle: the new centre is set, the circle goes through the pointer."""
    _show(panel, p, _circle)


# --------------------------------------------------------------------------- Removed Section
def _removed(panel, p):
    if panel.view is not None or not panel.points:
        return None
    from . import drawviews as DV
    base = panel.base
    if len(panel.points) == 1:
        if p is None:
            return None
        line = [panel.points[0], p]
        if panel.auto.isChecked():
            hit = _edge_at(panel, base, p)
            line = hit and panel.auto_line(hit) or line
        return dict(line=line, marks=panel.points[:1])
    a, b = panel.points
    if p is None:
        return dict(line=[a, b])
    mid = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    nd, xdir, _normal = DV.section_frame(base, "Auxiliary", (a, b), (p[0] - mid[0], p[1] - mid[1]), D.third_angle(panel.page))
    way = _seen(base, nd)
    k, seen = DV.view_scale(base), _outline(panel, base, nd, xdir)
    line = across((min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])), mid, _unit(a, b), 3.0)
    return dict(line=line, box=seen and (p, (seen[0] * k, seen[1] * k)), letter=panel.label.text().strip(), arrows=_arrows(line, way))


def removed(panel, p=None):
    _show(panel, p, _removed)
