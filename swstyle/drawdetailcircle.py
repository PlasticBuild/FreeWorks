# SPDX-License-Identifier: LGPL-2.1-or-later
"""The circle of a detail view, drawn by FreeWorks where TechDraw's own doesn't do.

TechDraw draws the circle and its letter with the parent view, all circles of a view in the view's one line style: a broken
circle can't be had there, nor a profile without the circle beside it. And FreeCAD 26.3 shows in the detail what lies beside
the circle when the parent view stands at a slant (turned, or with an X direction of its own): it takes the middle of the
part from the box along the view's standard directions, while the parent view has it from the box along its own. For a part
that is not the same on all sides the two are some mm apart.

For such a detail AnchorPoint is put off by as much, so that the detail shows what is in the circle, and the circle is a
symbol tied to the parent view. Where the circle is, SWCircleAt knows then: ask place() for it, not AnchorPoint. On a broken
parent view FreeCAD draws the circle as if nothing was cut out: that one is FreeWorks' own too, place() is on the whole part
there and at() says where the view shows it. Details
that TechDraw shows right keep its circle, and so do those of older drawings until their circle or view is changed."""
import math

import FreeCAD as App

from . import drawcut, drawings as D, drawviews as DV, userstep

V = App.Vector
AT = "SWCircleAt"               # on the detail: the circle's centre on the parent view (mm of the model), z 1: in use
OF = "SWDetailCircleOf"         # on the symbol: its detail
LETTER = 7.0                    # sheet mm, as the letters of a cutting line (drawhalfcut)
GAP = math.radians(17)          # half of the opening of a broken circle, round its letter
UP = math.radians(35)           # where the letter of a broken circle sits
SOLID = ("Visible", "Section", "Dimension", "Extension", "Leader", "Break1", "Break2", "NoLine")
_FITTING = [False]


# --------------------------------------------------------------------------- where the circle is
def own(dt):
    """The circle of detail dt is FreeWorks' own."""
    return AT in dt.PropertiesList and getattr(dt, AT).z > 0.5


def place(dt):
    """(x, y) of the circle's centre on the parent view, mm of the model from the view's middle, as the view shows. A broken view:
    as it would show without its breaks."""
    at = getattr(dt, AT) if own(dt) else dt.AnchorPoint
    return at.x, at.y


def at(dt):
    """place() on the view as it is, breaks and all."""
    x, y = place(dt)
    if not own(dt) or not DV.is_broken_view(dt.BaseView):
        return x, y
    from .breakkeep import Plan
    _d, right, up = shown_axes(dt.BaseView)
    p = Plan(dt.BaseView).in_view(DV.placed_centre(dt.BaseView) + right * x + up * y)
    return p.x, p.y


def standard_x(direction):
    """The X direction that FreeCAD gives a detail of a view with this direction."""
    x = V(0, 0, 1).cross(direction)
    return x if x.Length > 1e-7 else V(1, 0, 0)


def slanted(base):
    """FreeCAD's details of this view show what lies beside their circle, unless the part is even."""
    if base is None or not base.isDerivedFrom("TechDraw::DrawViewPart") or DV.has_own_middle(base) or \
            tuple(map(int, App.Version()[:2])) < (26, 3):
        return False
    _d, x, y = D.view_frame(base)
    s = standard_x(D._unit(base.Direction))
    ours = math.degrees(math.atan2(x.dot(s), y.dot(s)))         # the box of the view stands like this to the standard one
    return any(abs((a + 45.0) % 90.0 - 45.0) > 1e-4 for a in (ours, float(base.Rotation)))


def _turned_by(degrees, p, q):
    a = math.radians(degrees)
    return p * math.cos(a) - q * math.sin(a), q * math.cos(a) + p * math.sin(a)


def shown_axes(view):
    """(towards the viewer, to the right, up) of the view as it stands on the sheet, turned with it: directions in the model."""
    d, x, y = D.view_frame(view)
    return (d,) + _turned_by(float(view.Rotation), x, y)


def off(base):
    """(x, y): from the middle of the view to the middle that FreeCAD takes for its details, as the view shows."""
    if not slanted(base):
        return 0.0, 0.0
    d, x, _y = D.view_frame(base)
    s = D._unit(standard_x(d))
    shapes = [DV.placed_shape(o) for o in DV.source_shapes(base) if hasattr(o, "Shape")]
    p = DV.box_middle(d, x, shapes) - DV.box_middle(d, _turned_by(float(base.Rotation), s, d.cross(s))[0], shapes)
    _d, x, y = shown_axes(base)
    return p.dot(x), p.dot(y)


# --------------------------------------------------------------------------- putting it there
def wanted(dt):
    """The circle has to be FreeWorks' own."""
    return DV.is_broken_view(dt.BaseView) or slanted(dt.BaseView) or getattr(dt, "SWDetailStyle", "") == "Broken" or bool(getattr(dt, "SWDetailProfile", ""))


def put(dt, x, y, as_it_is=False):
    """The circle of dt goes to x, y (as place() has it), and dt shows what is there. as_it_is: one that has been TechDraw's
    until now stays so, also where it can't be right (an older drawing whose part has changed)."""
    if as_it_is and AT not in dt.PropertiesList:
        dt.AnchorPoint = V(x, y, 0)
    else:
        _put(dt, x, y)
    if getattr(dt, "SWGraphicBodies", False):
        DV.sync_graphic(dt)


def _put(dt, x, y):
    if AT not in dt.PropertiesList:
        if not wanted(dt):
            dt.AnchorPoint = V(x, y, 0)
            return
        dt.addProperty("App::PropertyVector", AT, "FreeCAD", "where the detail circle is on the parent view")
        dt.setPropertyStatus(AT, ["Hidden"])
    was, mine = _FITTING[0], wanted(dt)
    _FITTING[0] = True
    try:
        setattr(dt, AT, V(x, y, 1 if mine else 0))
        aim(dt)
        if not mine:
            dt.AnchorPoint = V(x, y, 0)
    finally:
        _FITTING[0] = was


def aim(dt):
    """AnchorPoint for the part as it is now. True when it is another one."""
    if not own(dt):
        return False
    (x, y), (dx, dy) = place(dt), off(dt.BaseView)
    if math.hypot(dt.AnchorPoint.x - x - dx, dt.AnchorPoint.y - y - dy) < 1e-6:
        return False
    was, _FITTING[0] = _FITTING[0], True
    try:
        dt.AnchorPoint = V(x + dx, y + dy, 0)
    finally:
        _FITTING[0] = was
    return True


def fit(dt, centre=None):
    """dt shows what is in its circle, and the circle is drawn by the one that can. centre: a new place for it, as place()
    has it. In the caller's Undo step."""
    put(dt, *(centre or place(dt)))
    symbols = circles_of(dt)
    shown = dt.ShowHighlight or bool(symbols)       # else somebody has hidden it
    if dt.ShowHighlight != (shown and not own(dt)):
        dt.ShowHighlight = not dt.ShowHighlight
        dt.BaseView.requestPaint()
    if own(dt) and shown:
        draw(D.page_of(dt), dt)
    elif not own(dt):
        for o in symbols:
            dt.Document.removeObject(o.Name)


def pasted(page, pairs):
    """pairs: (a view that was copied, its copy). A copied detail has a circle on its parent view as the first one has; so does
    one that was cut out and made again (in the paste's undo step)."""
    for o, c in pairs:
        if c.TypeId == "TechDraw::DrawViewDetail" and own(c) and (o is c or circles_of(o)) and not circles_of(c):
            draw(page, c)


# --------------------------------------------------------------------------- drawing it
def circles_of(dt):
    return [o for o in dt.Document.findObjects("TechDraw::DrawViewSymbol") if getattr(o, OF, "") == dt.Name]


def signature(dt):
    base = dt.BaseView
    vo = base.ViewObject
    breaks = ()
    if DV.is_broken_view(base):
        from .breakkeep import Plan
        breaks = (Plan(base).steps,)
    return drawcut.signature(DV.source_shapes(base), base.Direction, base.XDirection, base.Rotation, DV.view_scale(base), place(dt),
                             dt.Radius, dt.Reference, getattr(dt, "SWDetailStyle", ""), bool(getattr(dt, "SWDetailProfile", "")),
                             str(vo.HighlightLineStyle), vo.IsoWidth, [round(q, 3) for q in vo.HighlightLineColor], *breaks)


def draw(page, dt):
    """The circle and its letter on the parent view, drawn again for the part and the view as they are now."""
    if aim(dt):
        dt.Document.recompute([dt])
    k = DV.view_scale(dt.BaseView)
    return symbol(page, dt, dt.BaseView, [q * k for q in at(dt)], circles_of(dt), signature(dt),
                  {OF: ("App::PropertyString", dt.Name, "its detail view")})


def symbol(page, dt, on, at, old, sig, props):
    """The circle of dt with its letter on the view on, at sheet mm from that view's centre. old, sig, props: as drawcut.Redraw
    has them."""
    from xml.sax.saxutils import escape
    base = dt.BaseView
    k, vo = DV.view_scale(base), base.ViewObject
    r = float(dt.Radius) * k
    wide, colour = float(vo.IsoWidth), "#%02x%02x%02x" % tuple(int(round(q * 255)) for q in vo.HighlightLineColor[:3])
    line = 'fill="none" stroke="%s" stroke-width="%g"' % (colour, wide)
    if str(vo.HighlightLineStyle) not in SOLID:
        line += ' stroke-dasharray="%s"' % ("6.1 0.95" if str(vo.HighlightLineStyle) == "Hidden" else "6 1 1 1")
    broken = getattr(dt, "SWDetailStyle", "") == "Broken"
    left, base_line, anchor = r + 1.0, -(r - 1.4 - LETTER * 0.72), "start"
    if getattr(dt, "SWDetailProfile", ""):
        body = ""                                   # the profile itself is another symbol
    elif broken:
        gap = max(GAP, math.asin(min(1.0, LETTER * 0.62 / r)))
        a, b = ((r * math.cos(t), -r * math.sin(t)) for t in (UP + gap, UP - gap))
        body = '<path d="M%g %g A%g %g 0 1 0 %g %g" %s/>' % (a + (r, r) + b + (line,))
        left, base_line, anchor = r * math.cos(UP), -r * math.sin(UP) + LETTER * 0.36, "middle"
    else:
        body = '<circle cx="0" cy="0" r="%g" %s/>' % (r, line)
    font = App.ParamGet("User parameter:BaseApp/Preferences/Mod/TechDraw/Labels").GetString("LabelFont", "osifont")
    # the symbol turns with the view, the letter stays upright
    turn = float(base.Rotation)
    letter = '<text x="%g" y="%g" font-family="%s" font-size="%g" text-anchor="%s" fill="%s">%s</text>' % (
        left, base_line, font, LETTER, anchor, colour, escape(dt.Reference))
    body = '<g transform="rotate(%g)">%s%s</g>' % (turn, body, letter)
    again = drawcut.Redraw(page, old, sig)
    x0, y0 = D.view_position(on)
    reach = math.ceil(r + wide + 1.4 * LETTER)          # FreeCAD draws a symbol at whole mm of its size
    again.put("DetailCircle", body, reach, (x0 + at[0], y0 + at[1]), "Detail Circle %s" % dt.Reference, "DetailCircle",
              props, on, tied=True)
    return again.done()


def jobs(page, dt):
    """drawcut's list for a detail: its own circle, drawn again when the part or the view is another one."""
    if dt.TypeId != "TechDraw::DrawViewDetail" or not own(dt) or dt.BaseView is None:
        return []
    return [("detail circle", circles_of(dt), signature(dt), lambda: draw(page, dt))]


# --------------------------------------------------------------------------- the parent view is turned
def _turned(doc, names):
    for v in filter(None, map(doc.getObject, names)):
        for dt in v.InList:
            if dt.TypeId == "TechDraw::DrawViewDetail" and dt.BaseView == v:
                fit(dt)
                doc.recompute([dt] + circles_of(dt))


class Watch:
    """A detail goes with its parent view when that is turned or looks from another side, in the Undo step that does it."""

    def __init__(self):
        self.follow = userstep.Follow(_turned)
        self.before = {}

    def slotBeforeChangeObject(self, obj, prop):
        if prop == "AnchorPoint" and not _FITTING[0] and AT in obj.PropertiesList:
            self.before[(obj.Document.Name, obj.ID)] = V(obj.AnchorPoint)

    def slotChangedObject(self, obj, prop):
        if prop in ("Rotation", "XDirection", "Direction") and obj.isDerivedFrom("TechDraw::DrawViewPart"):
            if any(d.TypeId == "TechDraw::DrawViewDetail" for d in obj.InList):
                self.follow.add(obj.Document, obj.Name)
        elif prop == "AnchorPoint" and AT in obj.PropertiesList:
            was = self.before.pop((obj.Document.Name, obj.ID), None)
            if was is not None and not (obj.Document.Transacting or obj.Document.Restoring):      # typed into the Data tab
                now = V(obj.AnchorPoint)
                setattr(obj, AT, getattr(obj, AT) + now - was if own(obj) else V(now.x, now.y, 0))
