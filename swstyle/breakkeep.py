# SPDX-License-Identifier: LGPL-2.1-or-later
"""What is on a view stays on its part when the view is broken, shown whole again, or gets another gap.

TechDraw makes a new view for Break View and knows nothing of what was on the old one, so its dimensions, center marks and
lines went out of sight with it, and notes and symbols stayed where the part had been. Here each of them is noted by its
place on the part before the change and put on that place afterwards:
    noted = note(view); ...the change...; put(noted, the view that shows the part now)
A dimension goes to the same lines and points of the new view. When the break cuts its line in two, it goes to the line's
ends. It is only moved when it measures the same as before."""
import contextlib
import itertools
import math
import re

import FreeCAD as App

from . import cosmeticsafe
from . import drawings as D

V = App.Vector
NEAR = 1e-3
OWN = "SWBreakValue"            # on a dimension whose text is its true length across the break
TEXT = "SWBreakText"            # that text
NUMBER = re.compile(r"%[-+0# ]*\d*(?:\.\d+)?[wfgWFG]")
LOOKS = "LineWidth", "HiddenWidth", "IsoWidth", "ExtraWidth"
SHOWS = "SmoothVisible", "SeamVisible", "IsoVisible", "SmoothHidden", "SeamHidden", "IsoHidden", "IsoCount", "CoarseView"
CARRIED = "TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon"

_FW_SEEN = set()


def _fw_log(site, err):
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


class Plan:
    """Where view shows the points of its part, breaks and all. It stays what it was when the view is changed later."""

    def __init__(self, view):
        from . import drawviews as DV
        _d, self.x, self.y = D.view_frame(view)
        self.o = DV.placed_centre(view)
        self.turn = float(getattr(view, "Rotation", 0.0) or 0.0)
        self.steps = [(0.0, 0.0)], [(0.0, 0.0)]         # along x and y: (from the middle of the part, in the view)
        if not DV.is_broken_view(view) or not view.Breaks:
            return
        found = [], []
        for cut in view.Breaks:
            lines = [g for g in getattr(cut, "Geometry", []) if hasattr(g, "StartPoint")][:2]
            for g in lines if len(lines) == 2 else ():
                p, q = (cut.Placement.multVec(e) for e in (g.StartPoint, g.EndPoint))
                n = 0 if abs((q - p).dot(self.y)) > abs((q - p).dot(self.x)) else 1
                m = (p + q) * 0.5
                found[n].append(((m - self.o).dot((self.x, self.y)[n]), view.mapPoint3dToView(m)[n]))
        middle = view.mapPoint3dToView(self.o)
        self.steps = tuple(sorted(f) or [(0.0, middle[n])] for n, f in enumerate(found))

    def _go(self, n, t, a, b):
        """t from the scale a (0: on the part, 1: in the view) to b."""
        steps = self.steps[n]
        if t <= steps[0][a]:
            return steps[0][b] + t - steps[0][a]
        for p, q in zip(steps, steps[1:]):
            if t <= q[a]:
                return p[b] + (t - p[a]) * (q[b] - p[b]) / (q[a] - p[a]) if q[a] - p[a] > 1e-9 else q[b]
        return steps[-1][b] + t - steps[-1][a]

    def _turned(self, p, way):
        a = math.radians(self.turn * way)
        c, s = math.cos(a), math.sin(a)
        return V(p.x * c - p.y * s, p.x * s + p.y * c, 0)

    def on_part(self, p):
        """The point of the part that the view shows at p (turned with the view, not scaled)."""
        p = self._turned(p, -1)
        return self.o + self.x * self._go(0, p.x, 1, 0) + self.y * self._go(1, p.y, 1, 0)

    def in_view(self, p):
        """Where the view shows the point p of the part."""
        p = p - self.o
        return self._turned(V(self._go(0, p.dot(self.x), 0, 1), self._go(1, p.dot(self.y), 0, 1), 0), 1)

    def whole(self, p):
        """Where the view would show it without its breaks what it shows at p."""
        p = self._turned(p, -1)
        return self._turned(V(self._go(0, p.x, 1, 0), self._go(1, p.y, 1, 0), 0), 1)


# --------------------------------------------------------------------------- what a dimension measures
def _reach(kind, rows):
    """The value of a dimension of this kind on rows (_line)."""
    import Part
    points = [p for what, places, _r in rows for p in places[:1 if what == "point" else 2]]
    if kind == "Angle3Pt":
        a, m, b = (rows[i][1][0] for i in range(3))
        return math.degrees((a - m).getAngle(b - m))
    if len(rows) == 2 and any(what != "point" for what, _p, _r in rows):
        shapes = [Part.Vertex(places[0]) if what == "point" else Part.makeLine(*places[:2]) if what != "circle" else
                  Part.makeCircle(r, places[0]) for what, places, r in rows]
        points = shapes[0].distToShape(shapes[1])[1][0]
    way = points[1] - points[0]
    if [what for what, _p, _r in rows] == ["line", "line"]:      # pieces of parallel lines need not face each other
        (a, b), (c, d) = (places[:2] for _w, places, _r in rows)
        along = (b - a).normalize()
        if (d - c).normalize().cross(along).Length < 1e-6:
            square = (c - a) - along * (c - a).dot(along)
            if kind == "Distance" or abs(square.y if kind == "DistanceX" else square.x) < 1e-6:
                way = square
    return _along(kind, way)


def _along(kind, way):
    return abs(way.x) if kind == "DistanceX" else abs(way.y) if kind == "DistanceY" else way.Length


def _moved(what, places, f):
    """places of a line (_line) where f puts them. A circle's middle can lie in what the break hides: it goes with a point of
    the circle that is in sight."""
    if what != "circle":
        return [f(p) for p in places]
    return [f(places[1]) + places[0] - places[1], f(places[1])]


def _drawn_reach(kind, view, refs):
    """What TechDraw measures between two lines or circles of view: the nearest points of what is drawn of them, set apart by
    the break as far as it knows it."""
    a, b = (view.getEdgeBySelection(n) if n.startswith("Edge") else view.getVertexBySelection(n) for _v, n in refs)
    p, q = a.distToShape(b)[1][0]
    return [_along(kind, f(q) - f(p)) for f in (V, view.mapPoint2dFromView)]


def true_value(d):
    """What the part measures where TechDraw shows the shortened length of a broken view, else None. It knows the gap only
    between two points of a view that is not turned on the sheet by 90 degrees."""
    real, known = _true(d)
    return real if known else None


def _true(d):
    """(what the part measures if TechDraw shows something else, whether it is clear what TechDraw measured)"""
    from . import drawviews as DV
    refs = cosmeticsafe.references(d)
    if d.Type not in ("Distance", "DistanceX", "DistanceY", "Angle3Pt") or not refs or d.References3D:
        return None, True
    view = refs[0][0]
    if any(v is not view or not n for v, n in refs) or not DV.is_broken_view(view) or not view.Breaks:
        return None, True
    try:
        rows = [_line(view, n) for _v, n in refs]
        if len(rows) != (3 if d.Type == "Angle3Pt" else 2) and not (len(rows) == 1 and rows[0][0] == "line"):
            return None, True
        raw = d.getRawValue()
        plan = Plan(view)
        real = _reach(d.Type, [(what, _moved(what, places, plan.whole), r) for what, places, r in rows])
        if any(what not in ("point", "line") for what, _p, _r in rows) or len({what for what, _p, _r in rows}) > 1 or \
                len(rows) == 2 and rows[0][0] == "line":
            known = any(abs(value - raw) < 1e-4 for value in _drawn_reach(d.Type, view, refs))      # as understood here
        else:
            known = True
        return (real if abs(real - raw) > 1e-4 else None), known
    except Exception as error:
        _fw_log("breakkeep value", error)
        return None, True


def on_break(d):
    """d is measured to where the break cuts a line off, not to a corner of the part (that went into what is hidden)."""
    from . import drawannot as DA, drawdimfollow, drawviews as DV
    refs = cosmeticsafe.references(d)
    if not refs or not DV.is_broken_view(refs[0][0]) or not refs[0][0].Breaks:
        return False
    if not _true(d)[1]:                         # to the end of what is left of a circle
        return True
    view, data = refs[0][0], drawdimfollow.axis_data(d)     # (that: turned, one of its points is only a help)
    names = [n for n in data.get("refs", ()) or [n for _v, n in refs] if n.startswith("Vertex")]
    plan, lines, kind = Plan(view), None, data.get("type", d.Type)
    a = math.radians(plan.turn - data["a0"] if data else 0.0)
    along = {"DistanceX": V(math.cos(a), math.sin(a), 0), "DistanceY": V(-math.sin(a), math.cos(a), 0)}.get(kind)

    def cut(p):
        """The break lines that p is on."""
        p = plan._turned(p, -1)
        return {(n, s) for n, steps in enumerate(plan.steps) for _t, s in steps if abs((p.x, p.y)[n] - s) < NEAR}
    for name in names:
        point = view.getVertexBySelection(name)
        if point is None or not cut(point.Point):
            continue
        if lines is None:
            lines = [ends for ends in ([q.Point for q in e.Vertexes] for _i, e in DA.edges(view)) if len(ends) == 2]
        at = [ends for ends in lines if any((q - point.Point).Length < NEAR for q in ends)]
        here = [ends for ends in at if not cut(ends[0]) & cut(ends[1])]     # the view draws a line along the cut itself, too
        if at and (not here or len(here) == 1 and (along is None or abs((here[0][1] - here[0][0]).dot(along)) > NEAR)):
            return True                         # (a horizontal length is the same all along a vertical line)
    return False


def measured(d):
    real = true_value(d)
    return d.getRawValue() if real is None else real


def release(d):
    """d has its own text again where show_true wrote its true length: before that text is read or changed."""
    if not getattr(d, OWN, False):
        return
    if getattr(d, "SWFrozen", False):
        d.FormatSpec, d.Arbitrary, d.SWFrozen = d.SWFrozenSpec, False, False
    setattr(d, OWN, False)


def own_text(d):
    """(FormatSpec, Arbitrary) of d without the true length that show_true wrote."""
    mine = getattr(d, OWN, False) and getattr(d, "SWFrozen", False)
    return (d.SWFrozenSpec, False) if mine else (d.FormatSpec, d.Arbitrary)


def _take_edit(d):
    """d's text was changed while it was its true length: the change goes to its own text."""
    said, now = getattr(d, TEXT, ""), d.FormatSpec
    typed = getattr(d, "SWOverride", "") not in ("", None)
    if not said or now == said and d.Arbitrary and not typed:
        return
    if not typed and now != said and not NUMBER.search(now):
        form = NUMBER.search(d.SWFrozenSpec)
        value = re.escape(said[form.start():len(said) - len(d.SWFrozenSpec) + form.end()]) if form else ""
        around = re.split(r"(?<![\d.])%s(?![\d.])" % value, now) if value else []
        typed = len(around) != 2                # words of the user's own
        if not typed:
            now = form.group(0).join(around)
    if typed:
        d.SWFrozen = False
        setattr(d, OWN, False)
        return
    release(d)
    if now != said:
        d.FormatSpec = now


def show_true(d, lost):
    """d shows its true length as text while TechDraw gives another one. False: it shows what TechDraw gives, or is lost."""
    from . import drawmaint
    if not getattr(d, "SWFrozen", False) and TEXT in d.PropertiesList and not getattr(d, "SWOverride", "") and \
            _was_true_text(d):
        d.Arbitrary = True
        d.SWFrozen = True                       # (Undo or Redo gave the text back, not that it was written here)
        setattr(d, OWN, True)
        setattr(d, TEXT, d.FormatSpec)
    if getattr(d, OWN, False) and getattr(d, "SWFrozen", False):
        _take_edit(d)
    frozen, mine = getattr(d, "SWFrozen", False), getattr(d, OWN, False)
    real = None if lost or d.Arbitrary and not frozen else true_value(d)
    if real is None:
        if mine:
            setattr(d, OWN, False)
        return False
    if mine and frozen and abs(d.SWLastValue - real) < 1e-6 and d.FormatSpec == _true_text(d):
        return True
    drawmaint.show_dangling(d, False, False)
    for p, kind in ((OWN, "App::PropertyBool"), ("SWLastValue", "App::PropertyFloat"), (TEXT, "App::PropertyString")):
        if p not in d.PropertiesList:
            d.addProperty(kind, p, "FreeCAD", "the length on the part")
            d.setPropertyStatus(p, "Hidden")
    d.SWLastValue = real
    drawmaint._keep_value(d, True)
    if not d.SWFrozen:                          # no number in its text
        return False
    setattr(d, OWN, True)
    setattr(d, TEXT, d.FormatSpec)
    d.recompute()
    return True


def _true_text(d):
    """The text of d with SWLastValue in the units and the decimals of now."""
    from . import drawmaint
    form = NUMBER.search(d.SWFrozenSpec)
    if not form:
        return d.FormatSpec
    places = re.search(r"\.(\d+)", form.group(0))
    value = drawmaint._last_text(d, int(places.group(1)) if places else 2, "w" in form.group(0).lower())
    return d.SWFrozenSpec[:form.start()] + value + d.SWFrozenSpec[form.end():]


def _was_true_text(d):
    """d's text is its own one with a number put in, as _true_text makes it (also from before the units were changed)."""
    from . import drawdimpm
    o = drawdimpm.options_of(d)
    if o.get("dual") or o.get("units", "Document") in drawdimpm.UNITS:
        return False                            # its own page writes a number, too
    form = NUMBER.search(getattr(d, "SWFrozenSpec", ""))
    return bool(form) and re.fullmatch(r"%s-?[0-9.][^%%A-Za-z]*[a-z]*%s" % tuple(re.escape(part) for part in (
        d.SWFrozenSpec[:form.start()], d.SWFrozenSpec[form.end():])), d.FormatSpec) is not None


def look(d):
    """The text of d after what it measures was changed: its true length, or its own text."""
    from . import drawmaint, drawviews as DV
    refs = cosmeticsafe.references(d)
    if refs and DV.is_broken_view(refs[0][0]) and not drawmaint._shown_lost(d) and not show_true(d, False):
        drawmaint.show_dangling(d, False, False)


def whole(view, p):
    """p as view shows it -> where the view would show it without its breaks."""
    from . import drawviews as DV
    return Plan(view).whole(p) if DV.is_broken_view(view) and view.Breaks else p


def broken(view, p):
    """Where a broken view shows what it would show at p without its breaks."""
    return mover(view)(p)


def mover(view):
    """broken() for many points of one view."""
    from . import drawviews as DV
    if not DV.is_broken_view(view) or not view.Breaks:
        return lambda p: p
    plan = Plan(view)

    def moved(p):
        p = plan._turned(p, -1)
        return plan._turned(V(plan._go(0, p.x, 0, 1), plan._go(1, p.y, 0, 1), 0), 1)
    return moved


# --------------------------------------------------------------------------- what is on the view
def _line(view, name):
    """What a dimension's "Edge4" or "Vertex2" is: (kind, its points as the view shows them, radius)."""
    if name.startswith("Vertex"):
        return "point", [V(view.getVertexBySelection(name).Point)], 0.0
    e = view.getEdgeBySelection(name)
    if type(e.Curve).__name__ == "Circle":
        return "circle", [V(e.Curve.Center), e.valueAt(sum(e.ParameterRange) / 2)], e.Curve.Radius
    a, b = e.ParameterRange
    kind = "line" if type(e.Curve).__name__ in ("Line", "LineSegment") else "curve"
    return kind, [e.valueAt(a), e.valueAt(b)] + ([e.valueAt((a + b) / 2)] if kind == "curve" else []), 0.0


def _on_part(plan, kind, pts):
    if kind != "circle":
        return [plan.on_part(p) for p in pts]
    middle, seen = pts
    off = plan._turned(middle - seen, -1)
    return [plan.on_part(seen) + plan.x * off.x + plan.y * off.y, plan.on_part(seen)]


def _symbols(view):
    return [o for o in view.Document.findObjects("TechDraw::DrawViewSymbol")
            if getattr(o, "SWAttachedTo", "") == view.Name and "SWTagAt" not in o.PropertiesList]


def note(view):
    """What is on view now, by its place on the part."""
    from . import drawdimfollow, drawmaint, drawready, drawviews as DV
    drawready.settle()
    plan, doc = Plan(view), view.Document

    def placed(name):
        kind, pts, r = _line(view, name)
        return name, cosmeticsafe.tag_of(view, name), kind, _on_part(plan, kind, pts), r
    k = DV.view_scale(view) or 1.0
    x0, y0 = D.view_position(view)
    dims, lost = [], 0
    for d in doc.findObjects("TechDraw::DrawViewDimension"):
        refs = cosmeticsafe.references(d)
        if not refs or any(v is not view for v, _name in refs):
            continue
        if d.References3D or drawmaint._shown_lost(d):
            lost += 1
            continue
        try:
            lines = [placed(name) for _v, name in refs]
            across = [placed(name) for name in drawdimfollow.axis_data(d).get("refs", ())]      # see _turned_axis
        except Exception as error:
            _fw_log("breakkeep dimension", error)
            lost += 1
            continue
        dims.append((d, measured(d), lines, across))
    symbols = []
    for o in _symbols(view):
        tip = getattr(o, "SWTip", None)
        at = (tip.x, tip.y) if tip is not None and tip.z >= 0 else (float(o.X), float(o.Y))
        g = V((at[0] - x0) / k, (at[1] - y0) / k, 0)
        symbols.append((o, g, plan.on_part(g)))
    balloons = [(o, plan.on_part(cosmeticsafe.shown(view, V(o.OriginX, o.OriginY, 0))))
                for o in doc.findObjects("TechDraw::DrawViewBalloon") if o.SourceView is view]
    return {"view": view, "name": view.Name, "plan": plan, "dims": dims, "lost": lost, "symbols": symbols, "balloons": balloons}


# --------------------------------------------------------------------------- on the view that shows the part now
def _find(view, plan, edges, points, line):
    """The view's name for the line or point (kind, places on the part, radius). Two names: the ends of a line that the
    break cuts in two."""
    kind, places, r = line
    if kind == "circle":                        # the longest piece of it
        hit = sorted((-e.Length, i) for i, e in edges if type(e.Curve).__name__ == "Circle" and abs(e.Curve.Radius - r) < NEAR and
                     (_on_part(plan, *_line(view, "Edge%d" % i)[:2])[0] - places[0]).Length < NEAR)
        return ["Edge%d" % hit[0][1]] if hit else []
    at = [plan.in_view(p) for p in places]
    if kind == "point":
        hit = [i for i, p in points if (p - at[0]).Length < NEAR]
        return ["Vertex%d" % hit[0]] if hit else []
    for i, e in edges:
        a, b = e.ParameterRange
        ends = e.valueAt(a), e.valueAt(b)
        if any((p - at[0]).Length < NEAR and (q - at[1]).Length < NEAR for p, q in (ends, ends[::-1])) and (
                kind == "line" or (e.valueAt((a + b) / 2) - at[2]).Length < NEAR):
            return ["Edge%d" % i]
    if kind == "line":
        ends = [i for p in at for i in [next((i for i, q in points if (p - q).Length < NEAR), None)]]
        if None not in ends:
            return ["Vertex%d" % i for i in ends]
    return []


def _parts_of(view, edges, plan, line):
    """The pieces of a line that the break cuts in two, or the line that a piece was cut from: one is enough for a distance
    to it or an angle with it."""
    from . import drawannot as DA
    start, end = line[1][:2]
    along = (end - start).normalize()

    def on_it(ends):
        at = sorted((p - start).dot(along) for p in ends)
        return all((p - start).cross(along).Length < NEAR for p in ends) and \
            min(at[1], (end - start).Length) - max(at[0], 0.0) > NEAR
    pieces = sorted(edges, key=lambda row: -row[1].Length)          # the longest one faces the other line of a distance
    return ["Edge%d" % i for i, e in pieces
            if type(e.Curve).__name__ in ("Line", "LineSegment") and len(e.Vertexes) == 2 and not DA._drawn_edge(view, i) and
            on_it([plan.on_part(v.Point) for v in e.Vertexes])]


def _lost(d, value):
    """d stays on the view, whose lines are others now, as a lost dimension with the value it had."""
    from . import drawmaint
    drawmaint.show_dangling(d, False, False)
    if "SWLastValue" in d.PropertiesList:
        d.SWLastValue = value
    drawmaint.show_dangling(d, True, drawmaint.hide_dangling(d.Document))


def _turned_axis(view, plan, edges, points, d, across):
    """A horizontal or vertical dimension on a view that is turned by another angle than 90 degrees goes to a point that
    drawdimfollow made beside its own second one. That note names the points of this view now. False: one is not shown."""
    from . import drawdimfollow
    data = drawdimfollow.axis_data(d)
    if not data:
        return True
    found = [_find(view, plan, edges, points, line) for _name, _tag, *line in across]
    if any(len(f) != 1 for f in found):
        return False
    data["refs"] = [f[0] for f in found]
    if data.get("cv"):
        at = cosmeticsafe.shown(view, view.getCosmeticVertex(data["cv"]).Point)
        data["at"] = [at.x, at.y]
    drawdimfollow._look(view, data)
    drawdimfollow.set_axis_data(d, data)
    return True


def _starts_anew(d):
    """What was kept about the lines d was on is about other lines now."""
    from . import drawmaint
    for p in ("SWRefPrints", drawmaint.COPIES):
        if p in d.PropertiesList:
            setattr(d, p, [])
    drawmaint.keep_references(d)                # noted at once: it can be saved now, and the part changed while it is closed
    if not show_true(d, False):
        drawmaint.show_dangling(d, False, False)


def _dimension(view, plan, edges, points, row, was):
    """The dimension measures the same on view as it did. False when it can't, then it is left as it was."""
    d, value, lines, across = row
    drawn = {tag: name for tag, name in cosmeticsafe.names(view).items()} if any(tag for _n, tag, *_l in lines) else {}
    found = [[drawn[tag]] if drawn.get(tag) else _find(view, plan, edges, points, line) for _name, tag, *line in lines]
    tries = [sum(found, [])] if all(found) and (len(found) == 1 or all(len(f) == 1 for f in found)) else []
    if len(found) > 1:
        tries += itertools.product(*(f if len(f) == 1 else _parts_of(view, edges, plan, line) if line[0] == "line" else []
                                     for f, (_name, _tag, *line) in zip(found, lines)))
    before, place = d.References2D, (float(d.X), float(d.Y))
    from . import drawviews as DV
    k = DV.view_scale(view) or 1.0
    middle = [sum((f(p) for _n, _t, _k, places, _r in lines for p in places[:1]), V()) * (1.0 / len(lines))
              for f in (was.in_view, plan.in_view)]
    for names in tries:
        d.References2D = [(view, n) for n in names]
        d.recompute()
        if abs(measured(d) - value) < NEAR and _turned_axis(view, plan, edges, points, d, across):
            _starts_anew(d)
            off = (middle[1] - middle[0]) * k
            d.X, d.Y = place[0] + off.x, place[1] + off.y
            d.recompute()
            return True
    if tries:
        d.References2D = before
        d.recompute()
    return False


def places(doc):
    """{name: [its row for _dimension, the look of its view, whether that was changed since]} of the dimensions of doc on views of parts in other files."""
    from . import drawdimfollow, drawmaint
    plans, found = {}, {}
    for d in doc.findObjects("TechDraw::DrawViewDimension"):
        refs = cosmeticsafe.references(d)
        view = refs[0][0] if refs else None
        if view is None or d.References3D or any(v is not view for v, _n in refs) or drawmaint._shown_lost(d):
            continue
        if view.Name not in plans:
            shown = list(getattr(view, "Source", ())) + list(getattr(view, "XSource", ()))
            plans[view.Name] = Plan(view) if shown and all(o.Document is not doc for o in shown) else None
        plan = plans[view.Name]
        if plan is None:
            continue

        def placed(name):
            kind, pts, r = _line(view, name)
            return name, cosmeticsafe.tag_of(view, name), kind, _on_part(plan, kind, pts), r
        try:
            row = d, measured(d), [placed(n) for _v, n in refs], [placed(n) for n in drawdimfollow.axis_data(d).get("refs", ())]
            found[d.Name] = [row, look_of(doc, d.Name), False]
        except Exception as error:
            _fw_log("breakkeep places", error)
    return found


def look_of(doc, name):
    """Which view the dimension is on, how that is turned and broken."""
    d = doc.getObject(name)
    refs = cosmeticsafe.references(d) if d is not None else ()
    view = refs[0][0] if refs else None
    return view and (view.Name, float(view.Rotation), [b.Name for b in getattr(view, "Breaks", ())], str(getattr(view, "Gap", "")))


def _across_again(view, plan, edges, points, row, _was):
    """_dimension after Undo for one that drawdimfollow keeps horizontal or vertical on a turned view, or did before: its own
    lines are found, the point beside them is made anew."""
    from . import drawdimfollow, drawdimtools as DT
    d, value, lines, across = row
    drawn = {tag: name for tag, name in cosmeticsafe.names(view).items()}
    found = [[drawn[tag]] if drawn.get(tag) else _find(view, plan, edges, points, line) for _name, tag, *line in across or lines]
    if not all(found):
        return False
    names, data = sum(found, []), drawdimfollow.axis_data(d)
    if data:
        data["refs"] = names
        data.pop("lost", None)
        if not drawdimfollow.aligned(DT, view, d, data, drawdimfollow._norm(float(view.Rotation) - data["a0"])):
            return False
    else:
        d.References2D = [(view, n) for n in names]
        d.recompute()
    if abs(measured(d) - value) > NEAR:
        return False
    _starts_anew(d)
    return True


def put_back(doc, noted):
    """The dimensions that places noted to the same places of the part, on the views as they are drawn now. Their names."""
    from . import drawannot as DA, drawdimfollow, drawmaint
    views, done = {}, []
    with drawmaint.one_look():
        for name, (row, _look, changed) in noted.items():
            d = doc.getObject(name) if changed else None
            refs = cosmeticsafe.references(d) if d is not None else ()
            view = refs[0][0] if refs else None
            if view is None:
                continue
            if view.Name not in views:
                views[view.Name] = Plan(view), DA.edges(view), DA.vertices(view)
            plan, edges, points = views[view.Name]
            try:
                row = (d,) + row[1:]
                across = drawdimfollow.axis_data(d) or row[3]
                given = d.References2D              # by Undo: they stand when they measure the same
                if not (_across_again if across else _dimension)(view, plan, edges, points, row, plan):
                    d.References2D = given
                    d.recompute()
                    if abs(measured(d) - row[1]) < NEAR and not on_break(d):
                        _starts_anew(d)
                    else:
                        _lost(d, row[1])
                done.append(name)
            except Exception as error:
                _fw_log("breakkeep put back", error)
    for name in views:
        drawmaint.not_the_model(doc.getObject(name))
    return done


def _rename(o, old, new):
    """Texts of o that name the view old name the view new."""
    from . import drawattach
    for p in o.PropertiesList:
        if not p.startswith("SW") or p in ("SWBrokenLineOf", "SWDepthLineOf") or o.getTypeIdOfProperty(p) != "App::PropertyString":
            continue
        value = getattr(o, p)
        if old not in value:
            continue
        if p == "SWTagHole":
            now = re.sub(r"^%s\|" % re.escape(old), new + "|", value)
        elif p in drawattach.NAMES or p.endswith(("Of", "View")):
            now = new if value == old else value
        else:
            now = value.replace('"view": "%s"' % old, '"view": "%s"' % new)
        if now != value:
            setattr(o, p, now)


def _retagged(text, tags):
    for old, new in tags.items():
        text = text.replace(old, new)
    return text


def _lines(old, new):
    """The old view's lines and points on the new one, with what FreeWorks keeps about them. {tag: the new line's}."""
    drawn, tags = cosmeticsafe.names(old), {}
    for c in old.CosmeticEdges:                 # made anew: a list set on another view shares its lines with it
        at = cosmeticsafe.places(c)
        if "Center" in at:
            edge = old.getEdgeByIndex(int(drawn[c.Tag][4:])) if c.Tag in drawn else None
            if edge is not None and not edge.isClosed():
                centre = cosmeticsafe.flat(old, V(edge.Curve.Center))
                tag = new.makeCosmeticCircleArc(centre, c.Radius, *cosmeticsafe.arc_turns(old, edge))
            else:
                tag = new.makeCosmeticCircle(at["Center"], c.Radius)
        else:
            tag = new.makeCosmeticLine(at["Start"], at["End"])
        new.getCosmeticEdge(tag).Format = dict(c.Format)
        tags[c.Tag] = tag
    for c in old.CosmeticVertexes:
        tag = new.makeCosmeticVertex(V(c.Point))
        made = new.getCosmeticVertex(tag)
        for look in ("Color", "Size", "Style", "Show"):
            setattr(made, look, getattr(c, look))
        tags[c.Tag] = tag
    if not tags:
        return {}
    for p in old.PropertiesList:
        kind = old.getTypeIdOfProperty(p)
        if p.startswith("SW") and kind in ("App::PropertyString", "App::PropertyStringList"):
            value = getattr(old, p)
            text = value if isinstance(value, str) else "\n".join(value)
            if any(t in text for t in tags):
                value = [_retagged(t, tags) for t in value] if isinstance(value, list) else _retagged(value, tags)
                if p not in new.PropertiesList:
                    new.addProperty(kind, p, old.getGroupOfProperty(p), old.getDocumentationOfProperty(p))
                    new.setPropertyStatus(p, [s for s in old.getPropertyStatus(p) if isinstance(s, str)])
                setattr(new, p, value)
    cosmeticsafe.refresh(new)
    return tags


def looks_as(old, new):
    """The new view is drawn as the old one: its line widths and the kinds of edges it shows."""
    for a, b, props in ((old, new, SHOWS), (old.ViewObject, new.ViewObject, LOOKS)):
        for p in props:
            if a is not None and b is not None and p in a.PropertiesList and p in b.PropertiesList and \
                    getattr(a, p) != getattr(b, p):
                setattr(b, p, getattr(a, p))


def put(noted, view):
    """Everything on its place on the part, on view. How many dimensions could not go there."""
    from . import drawannot as DA, drawedgefollow, drawleaderstay, drawmaint, drawready, drawviews as DV
    old, was, doc = noted["view"], noted["plan"], view.Document
    tags = {}
    if old is not view:
        drawready.settle()                      # TechDraw takes no line for a view that it has not drawn yet
        tags = _lines(old, view)
        for o in doc.Objects:
            if o is not old and o is not view:
                _rename(o, noted["name"], view.Name)
                for p in o.PropertiesList if tags else ():
                    text = getattr(o, p) if p.startswith("SW") and o.getTypeIdOfProperty(p) == "App::PropertyString" else ""
                    if _retagged(text, tags) != text:
                        setattr(o, p, _retagged(text, tags))
    drawready.settle()
    plan = Plan(view)

    def there(p):
        return cosmeticsafe.flat(view, plan.in_view(was.on_part(cosmeticsafe.shown(view, p))))
    whole = {}                                  # a center mark goes with its middle, also when it reaches over the break line
    for row in getattr(view, "SWCenterMarkAnchors", None) or ():
        mark = [t for t in row.split("|")[0].split(",") if t]
        line = next((c for c in view.CosmeticEdges if mark and c.Tag == mark[0]), None)
        if line is not None:
            middle = (line.Start + line.End) * 0.5
            whole.update(dict.fromkeys(mark, there(middle) - middle))

    def moved(tag, p):
        return p + whole[tag] if tag in whole else there(p)
    own = set(getattr(view, "SWBreakLines", ()) or ())
    if view.CosmeticEdges or view.CosmeticVertexes:
        cosmeticsafe.move(view, lambda tag, p: None if tag in own else moved(tag, p))
        view.requestPaint()
    k = DV.view_scale(view) or 1.0
    for o, g, place in noted["symbols"]:
        off = (plan.in_view(place) - g) * k
        if off.Length > 1e-6:
            o.X, o.Y = float(o.X) + off.x, float(o.Y) + off.y
            tip = getattr(o, "SWTip", None)
            if tip is not None and tip.z >= 0:
                o.SWTip = V(tip.x + off.x, tip.y + off.y, 0)
            drawleaderstay.carry(o, off.x, off.y)
            centre = getattr(o, "SWHatchCentre", None)
            if centre is not None:
                o.SWHatchCentre = V(centre.x + off.x / k, centre.y + off.y / k, 0)
    for o, place in noted["balloons"]:
        o.SourceView = view
        at = cosmeticsafe.flat(view, plan.in_view(place))
        off = (at.x - float(o.OriginX), at.y - float(o.OriginY))
        o.OriginX, o.OriginY = at.x, at.y
        o.X, o.Y = float(o.X) + off[0], float(o.Y) + off[1]
    edges, points = DA.edges(view), DA.vertices(view)
    left = 0
    with drawmaint.one_look():
        for row in noted["dims"]:
            try:
                d, value, lines, across = row
                lines = [(name, tags.get(tag, tag), *line) for name, tag, *line in lines]
                if not _dimension(view, plan, edges, points, (d, value, lines, across), was):
                    left += 1
                    if old is view:
                        _lost(d, value)
            except Exception as error:
                _fw_log("breakkeep dimension put", error)
                left += 1
    drawmaint.not_the_model(view)
    return left + (noted["lost"] if old is not view else 0)


@contextlib.contextmanager
def kept(view):
    """with kept(view): its breaks or their gap change, and what is on it stays on the part."""
    noted = note(view)
    yield
    view.Document.recompute()
    put(noted, view)
    link_symbols(noted, view)


def link_symbols(noted, view):
    """Symbols that were attached to a line of the old view are attached to that line of view (the old one is gone)."""
    from . import drawannot as DA, drawedgefollow
    page = D.page_of(view)
    for o, _g, _place in noted["symbols"]:
        if getattr(o, drawedgefollow.LINK, "") and page is not None:
            tip = getattr(o, "SWTip", None)
            drawedgefollow.link(o, DA, page, (float(o.X), float(o.Y)), (tip.x, tip.y) if tip is not None and tip.z >= 0 else None)


def left_on(old, view):
    """How many dimensions are still on the view that was broken into view."""
    if old is view or view.Document.getObject(old.Name or "-") is None:
        return 0
    return sum(any(v is old for v, _n in cosmeticsafe.references(d))
               for d in view.Document.findObjects("TechDraw::DrawViewDimension"))


# --------------------------------------------------------------------------- break lines and Undo
class _Observer:
    """The break lines are drawn again after the user's step, when the view is seen to be another one. A step that writes the
    lines of the view gets the list of its break lines too, or Undo gives the lines back and the list names none of them."""

    def slotChangedObject(self, obj, prop):
        if prop != "CosmeticEdges" or obj.TypeId != "TechDraw::DrawBrokenView" or not getattr(obj, "SWBreakLines", None):
            return
        doc = obj.Document
        if doc.HasPendingTransaction and not doc.Transacting and not doc.Restoring:
            from . import drawcut, userstep
            userstep.keep_together(obj, ("SWBreakLines", drawcut.DRAWN_FOR))


_INSTALLED = []


def install():
    if not _INSTALLED:
        _INSTALLED.append(_Observer())
        App.addDocumentObserver(_INSTALLED[0])
