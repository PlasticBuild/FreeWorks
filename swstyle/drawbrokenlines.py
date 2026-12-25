# SPDX-License-Identifier: LGPL-2.1-or-later
"""The cutting lines and detail circles on a view that gets a break.

TechDraw makes a new view for Break View. The old one stays, hidden, when sections or details were made from it, and its cutting
lines and detail circles went out of sight with it. The broken view knows here for which view it stands (SWBreakOf), and the
cutting lines and circles of that view are drawn on it by symbols, where the points of the part are now. drawcut draws them
again when the part, a break, the scale or the letter changes. A view that was broken in an older version gets them at the next
Break View or Un-Break View on it (adopt)."""
import FreeCAD as App

from . import drawcut, drawings as D, drawviews as DV

V = App.Vector
OF = "SWBreakOf"                # on a broken view: the hidden view it stands for
LINE_OF = "SWBrokenLineOf"      # on a cutting line or circle on it: its section or detail
PAST = 10.0                     # sheet mm a cutting line runs past the part, as TechDraw's


def stand_in(base):
    """The broken view that the sheet shows in place of base, None when it shows base itself."""
    if base is None or base.ViewObject is None or base.ViewObject.Visibility:
        return None
    views = {}
    for o in base.Document.findObjects("TechDraw::DrawBrokenView"):
        views.setdefault(getattr(o, OF, ""), o)
    view, seen = views.get(base.Name), {base.Name}
    # a new break on a view after Un-Break View makes another one, and the first one is hidden behind it
    while view is not None and not view.ViewObject.Visibility and view.Name in views and view.Name not in seen:
        seen.add(view.Name)
        view = views[view.Name]
    return view


def base_of(v):
    """The view a section or detail was made from (not the hidden twin of one with a depth)."""
    base = getattr(v, "BaseView", None)
    if getattr(base, "SWDepthTwinOf", ""):
        base = v.Document.getObject(base.SWDepthTwinOf)
    return base


def is_section(v):
    return v.isDerivedFrom("TechDraw::DrawViewSection")


def lines_of(v):
    return [o for o in v.Document.findObjects("TechDraw::DrawViewSymbol") if getattr(o, LINE_OF, "") == v.Name]


class Place:
    """Where the broken view shows the points of the part: sheet mm from its centre, before it is turned."""

    def __init__(self, view):
        from .breakkeep import Plan
        self.plan, self.k = Plan(view), DV.view_scale(view)

    def __call__(self, p):
        q, go = V(p) - self.plan.o, self.plan._go
        return V(go(0, q.dot(self.plan.x), 0, 1) * self.k, go(1, q.dot(self.plan.y), 0, 1) * self.k, 0)

    def way(self, p, q):
        """The points of the view from p to q of the part: a slanted line is put off by each break it runs across."""
        cuts = {0.0, 1.0}
        for axis, steps in zip((self.plan.x, self.plan.y), self.plan.steps):
            a, b = (p - self.plan.o).dot(axis), (q - self.plan.o).dot(axis)
            if abs(b - a) > 1e-9:
                cuts.update(t for t in ((step[0] - a) / (b - a) for step in steps) if 0.0 < t < 1.0)
        pts = [self(p + (q - p) * t) for t in sorted(cuts)]
        out = pts[:1]
        for r, after in zip(pts[1:], pts[2:] + [None]):
            straight = after is not None and abs((r - out[-1]).cross(after - r).z) < 1e-6 * max(1.0, (after - out[-1]).Length)
            if not straight and (r - out[-1]).Length > 1e-6:
                out.append(r)
        return out


def _corners(s):
    """The corners of the cutting line of an offset or aligned section on the part, None for a straight one."""
    wire = getattr(s, "CuttingToolWireObject", None)
    if wire is None or not getattr(wire, "Shape", None) or not wire.Shape.Wires:
        return None
    from . import drawcutends
    return drawcutends.corners(wire)


def path(s, view):
    """The cutting line of section s on view, the broken one: its points, which of them are its corners, and the ways from its
    two ends to the viewer. Sheet mm from the view's centre, before the view is turned."""
    from . import drawhalfcut
    base, place = base_of(s), Place(view)
    n, d = D._unit(V(s.SectionNormal)), D._unit(V(base.Direction))
    model = _corners(s)
    if model is None:
        along, o = D._unit(n.cross(d)), V(s.SectionOrigin)
        shapes = [DV.placed_shape(q) for q in DV.source_shapes(base) if hasattr(q, "Shape")]
        past = PAST / place.k
        model = [o - along * (drawhalfcut._far(shapes, along * -1.0, o) + past), o + along * (drawhalfcut._far(shapes, along, o) + past)]
    pts, corners = [place(model[0])], []
    for p, q in zip(model, model[1:]):
        more = place.way(p, q)[1:]
        if more:
            pts += more
            corners.append(pts[-1])
    if len(pts) < 2:
        return [], [], []
    look = V(n.dot(place.plan.x), n.dot(place.plan.y), 0)
    left = [V(-(q - p).y, (q - p).x, 0) for p, q in zip(pts, pts[1:])]
    side = 1.0 if sum(w.dot(look) for w in left) >= 0 else -1.0         # one looks from the same side all along the line
    return pts, corners[:-1], [D._unit(left[0]) * side, D._unit(left[-1]) * side]


def signature(v, view):
    base = base_of(v)
    parts = [DV.placed_centre(view), view.Direction, view.XDirection, DV.view_scale(view), Place(view).plan.steps,
             float(view.Rotation)]
    if is_section(v):
        parts += [v.SectionOrigin, v.SectionNormal, v.SectionSymbol, _corners(v) or ()]
    else:
        from . import drawdetailcircle
        parts += [drawdetailcircle.signature(v)]
    return drawcut.signature(DV.source_shapes(base), *parts)


def draw(page, v, view, old=None, sig="", props=None):
    """The cutting line of section v, or the circle of detail v, on view, the broken one its parent view stands behind. old, sig,
    props: of a line that is known by another property."""
    if props is None:
        old, sig, props = lines_of(v), signature(v, view), {LINE_OF: ("App::PropertyString", v.Name, "its section or detail view")}
    if is_section(v):
        from . import drawhalfcut
        pts, corners, ways = path(v, view)
        return drawhalfcut.symbol(page, view, pts, corners, ways, v.SectionSymbol, old, sig, props, True) if pts else []
    from . import drawdetailcircle
    x0, y0 = D.view_position(view)
    x, y = _circle_at(v, view)
    made = drawdetailcircle.symbol(page, v, view, (x - x0, y - y0), old, sig, props)
    for o in v.Document.findObjects("TechDraw::DrawViewSymbol"):
        if getattr(o, "SWDetailLeaderOf", "") == v.Name:
            DV.detail_leader(page, v, v.SWDetailStyle, o)
    return made


def geometry(base, p):
    """Sheet point p, clicked on the view that the sheet shows for base, in the geometry of base without its breaks."""
    from . import drawdetailcircle
    from .breakkeep import Plan
    view = stand_in(base) or base
    if not DV.is_broken_view(view):
        return DV.to_geometry(base, p)
    q = Plan(view).on_part(V(*DV.to_geometry(view, p), 0)) - DV.placed_centre(base)
    _d, x, y = drawdetailcircle.shown_axes(base)        # (the broken view may be turned, and base behind it not)
    return q.dot(x), q.dot(y)


def _circle_at(dt, view):
    """Sheet place of the middle of detail dt's circle on view."""
    from . import drawdetailcircle
    from .drawannot import on_sheet
    _d, x, y = drawdetailcircle.shown_axes(base_of(dt))
    p, q = drawdetailcircle.place(dt)
    return on_sheet(view, Place(view)(DV.placed_centre(base_of(dt)) + x * p + y * q))


def cutting_line(s):
    """The two ends of the cutting line of s on the sheet, None when its parent view is not behind a broken one."""
    from .drawannot import on_sheet
    view = stand_in(base_of(s))
    pts = path(s, view)[0] if view is not None else []
    return (on_sheet(view, pts[0]), on_sheet(view, pts[-1])) if pts else None


def circle(dt):
    """(place, radius) of the circle of dt on the sheet, None when its parent view is not behind a broken one."""
    view = stand_in(base_of(dt))
    return (_circle_at(dt, view), float(dt.Radius) * DV.view_scale(view)) if view is not None else None


def shown(v):
    """The line or circle of v on the broken view is to be seen."""
    return any(o.ViewObject.Visibility for o in lines_of(v))


def toggle(v):
    """Hide Cutting Line, and back: the line is to be seen now. None when v's parent view is not behind a broken one."""
    view = stand_in(base_of(v))
    if view is None:
        return None
    on, lines = not shown(v), lines_of(v)
    if on and not lines:
        lines = draw(D.page_of(v), v, view)
    for o in lines:
        o.ViewObject.Visibility = on
    return on


def pasted(page, pairs):
    """pairs: (a view that was copied, its copy). A copied section or detail has its line on the copy of the broken view, as the
    first one has it (in the paste's undo step)."""
    for o, c in pairs:
        view = stand_in(base_of(c)) if base_of(c) is not None else None
        if view is not None and D.page_of(view) is page and (o is c or lines_of(o)) and not lines_of(c):
            draw(page, c, view)


def _shown(v, base):
    """The user sees the cutting line of v, or its circle, on base."""
    if is_section(v):
        return bool(getattr(base.ViewObject, "ShowSectionLine", True))
    from . import drawdetailcircle
    return bool(v.ShowHighlight) or bool(drawdetailcircle.circles_of(v))


def made_from(base):
    """The sections and details made from base."""
    return [v for v in base.Document.findObjects("TechDraw::DrawViewPart")
            if v.TypeId in ("TechDraw::DrawViewSection", "TechDraw::DrawComplexSection", "TechDraw::DrawViewDetail") and base_of(v) is base]


def begin(page, base, view, left):
    """view, the broken one, stands for base from now on: it gets base's cutting lines and circles (in the caller's undo step). left:
    base is still there."""
    from . import drawhalfcut
    for v in view.Document.findObjects("TechDraw::DrawViewPart"):       # the lines that go by the view's name are on view now
        if is_section(v) and DV.cutting_lines_of(v) and base_of(v) is view:
            DV.cutting_line(v)
        elif drawhalfcut.cut_of(v) is not None and drawhalfcut.lines_of(v) and drawhalfcut.parent_of(v) is view:
            drawhalfcut.line(page, v)
    if not left:
        return
    if OF not in view.PropertiesList:
        view.addProperty("App::PropertyString", OF, "FreeCAD", "the hidden view that this broken view stands for")
        view.setPropertyStatus(OF, ["Hidden"])
    setattr(view, OF, base.Name)
    behind, done = base.Document.getObject(getattr(base, OF, "") or ""), [base]
    while behind is not None and behind not in done:        # base stood for another view itself
        done.append(behind)
        for v in made_from(behind):
            if shown(v):
                draw(page, v, view)
        behind = base.Document.getObject(getattr(behind, OF, "") or "")
    for v in made_from(base):
        if _shown(v, base):
            draw(page, v, view)
            if not is_section(v):               # FreeWorks' own circle on the hidden view is not needed beside this one
                from . import drawdetailcircle
                for o in drawdetailcircle.circles_of(v):
                    v.Document.removeObject(o.Name)


def adopt(view):
    """A view that was broken in an older version, about to be changed by the user: it learns which hidden view it stands for."""
    page = D.page_of(view)
    if OF in view.PropertiesList or page is None:
        return
    for o in page.Views:
        if (o.TypeId == "TechDraw::DrawViewPart" and not o.ViewObject.Visibility and o.Label + " (broken)" == view.Label
                and (V(o.Direction) - V(view.Direction)).Length < 1e-6 and stand_in(o) is None and made_from(o)):
            begin(page, o, view, True)
            return


def jobs(page, v):
    """drawcut's list for a section or detail whose parent view is behind a broken one."""
    if v.TypeId not in ("TechDraw::DrawViewSection", "TechDraw::DrawComplexSection", "TechDraw::DrawViewDetail") or not lines_of(v):
        return []
    view = stand_in(base_of(v))
    if view is None:
        return []
    return [("line on the broken view", lines_of(v), signature(v, view), lambda: draw(page, v, view))]
