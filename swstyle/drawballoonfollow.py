# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a balloon stays on its component.

In SolidWorks a balloon is attached to the component its leader ends on. Move that component, make it smaller, take an
exploded view apart, and the leader's end goes with it; the balloon has that component's item number whatever else comes to lie
at that place; drag the balloon and only its text moves, drag the leader's end onto another component and it gets that one's
number. Here the leader ended at a place on the sheet: after a component was moved, balloon 2 could point at component 1.

SWBalloonComponent names the component, SWBalloonSpot is the point on it, in the component's own coordinates. At the sheet's
look (drawmaint) the leader is drawn again when that point is somewhere else in the view. When it is no longer on the component, or
something else lies in front of it, the leader ends at the nearest place where the component shows. That is worked out from the same
point each time, so the leader is back where it was when the component is.
A stacked balloon's leader ends on the component of its first balloon, and follows that one.
A balloon made before this has no such point: it is told from where its leader ends while the view shows its model as it is, and
written into the drawing with the next save."""

import json
import math
import re

import FreeCAD as App

from . import symbolbox

SPOT = "SWBalloonSpot"
NEAR = 0.01                 # sheet mm: the leader ends there already
ON = 1e-3                   # mm: on the component
HIT_MM = 1.5                # sheet mm: how near to a component the leader's end is dropped on it
_OLDER = {}                 # (document, balloon's ID) -> its spot, for one that has none in the file yet
_SEEN = {}                  # (document, balloon's ID) -> what it was drawn for
_HELD = {}                  # (document, balloon's ID) -> its leader's end before it is moved by hand

_PASS = []                  # one dict while the sheet is looked at: what was found out about its views

_ATTR = r'(?:\s[\w-]+="[^"]*")*'
_LEADER = re.compile(r'(?P<shoulder><line x1="(?P<sx>[^"]+)" y1="0" x2="[^"]+" y2="0"%s/>)?'
                     r'<line x1="(?P<x1>[^"]+)" y1="(?P<y1>[^"]+)" x2="(?P<x2>[^"]+)" y2="(?P<y2>[^"]+)"%s/>'
                     r'(?P<end><(?:circle|polygon)%s/>)?' % (_ATTR, _ATTR, _ATTR))
_HEAD = re.compile(r'width="[^"]*mm" height="[^"]*mm" viewBox="(\S+) (\S+) (\S+) (\S+)"')


def _log(where, error):
    from .drawmaint import _fw_log
    _fw_log("drawballoonfollow.py:" + where, error)


def _is(b):
    return getattr(b, "SWAnnotation", "") == "Balloon" and b.TypeId == "TechDraw::DrawViewSymbol" and bool(getattr(b, "SWView", ""))


def _is_stack(b):
    return bool(getattr(b, "SWStackComponents", None) and getattr(b, "SWStackOptions", "") and getattr(b, "SWView", ""))


def _tip(b):
    """Where the leader of b ends (sheet mm), None without one."""
    from . import drawannot, drawstackfollow
    return drawstackfollow.stack_tip(drawstackfollow._options(b)) if _is_stack(b) else drawannot.balloon_tip(b)


def _draw(b, tip):
    if not _is_stack(b):
        return draw_to(b, tip)
    from . import drawannot, drawpmparts, drawstackfollow
    b.SWStackOptions = json.dumps(dict(drawstackfollow._options(b), tip=[float(tip[0]), float(tip[1])]))
    drawstackfollow.redraw(drawannot, b)
    if getattr(b, "SWLayer", ""):
        drawpmparts.apply_layer(b)
    return True


def _view(b):
    return b.Document.getObject(getattr(b, "SWView", "") or "-")


def _key(b):
    return b.Document.Name, b.ID


# --------------------------------------------------------------------------- the leader in the balloon's drawing
def _style(m, tip):
    """(arrow end, bent, the balloon's radius) of the leader that _LEADER found."""
    end = m.group("end") or ""
    first = re.search(r'points="([^,]+),(\S+) ', end)
    if not end:
        kind = "None"
    elif end.startswith("<circle"):
        kind = "Dot"
    elif first and math.hypot(float(first.group(1)) - tip[0], float(first.group(2)) - tip[1]) > 0.01:
        kind = "Filled triangle"
    else:
        kind = "Open arrow" if 'fill="none"' in end else "Filled arrow"
    bent = m.group("shoulder") is not None
    return kind, bent, abs(float(m.group("sx"))) if bent else math.hypot(float(m.group("x1")), float(m.group("y1")))


def _leader(svg, tip):
    """The leader in svg that ends at tip (svg coordinates), else None."""
    for m in _LEADER.finditer(svg):
        if math.hypot(float(m.group("x2")) - tip[0], float(m.group("y2")) - tip[1]) < 0.01:
            return m
    return None


def draw_to(b, tip):
    """The balloon b with its leader's end at sheet point tip; its text, its place and its look stay. False when its drawing is
    not one that is known here."""
    from . import drawannot as DA, drawballoonedit, drawballoonpm, drawpmparts
    old = DA.balloon_tip(b)
    at = float(b.X), float(b.Y)
    if old is None:
        return False
    layer = getattr(b, "SWLayer", "")
    svg = symbolbox.plain(drawpmparts._plain(b) if layer else b.Symbol)
    was, now = DA._rel(at, old), DA._rel(at, tip)
    head, m = _HEAD.search(svg), _leader(svg, was)
    if head is None or "</svg>" not in svg:
        return False
    if m is not None:
        kind, bent, r = _style(m, was)
        ink = re.search(r'stroke="([^"]*)"', m.group()).group(1)
        start, stop = m.span()
    else:                                       # its end was inside the balloon: no leader was drawn
        o = drawballoonedit.options(b)
        ring = re.search(r'<circle cx="0" cy="0" r="([\d.]+)"', svg)
        kind, bent, r = o["arrow"], o["bent"], float(ring.group(1)) if ring else 5.0
        if math.hypot(*was) > r + 0.01:
            return False
        kind = kind if kind != "Default" else "Dot" if o["shape"] != "None" else "Filled arrow"
        ink = "#000"
        start = stop = svg.index("</svg>")
    length = math.hypot(*now)
    line = ""
    if length > r:
        line = drawballoonpm.leader_arrow(DA._arrow, kind, bent)(now[0], now[1], now[0] * r / length, now[1] * r / length)
        line = line.replace('"#000"', '"%s"' % ink)
    svg = svg[:start] + line + svg[stop:]
    half = float(head.group(3)) / 2
    half = max(10.0, math.floor(half - math.hypot(*was) + 1e-6) + length)
    svg = _HEAD.sub('width="%gmm" height="%gmm" viewBox="%g %g %g %g"' % (2 * half, 2 * half, -half, -half, 2 * half, 2 * half), svg, 1)
    b.Symbol = symbolbox.whole(svg)
    b.SWBalloonTip = "%.3f,%.3f,%.3f,%.3f" % (float(tip[0]), float(tip[1]), at[0], at[1])
    if layer:
        drawpmparts.apply_layer(b)
    return True


# --------------------------------------------------------------------------- the component and the point on it
def _once(what, view, find):
    """find(view), worked out once in a look at the sheet."""
    if not _PASS:
        return find(view)
    known = _PASS[0]
    if (what, view.Name) not in known:
        known[what, view.Name] = find(view)
    return known[what, view.Name]


def _components(view):
    from . import asmdrawing
    return _once("components", view, asmdrawing._cached_components)


def _on_sheet(view, p):
    """drawannot.shown_sheet: a point of the document -> sheet point."""
    from . import drawannot as DA, drawings, drawviews
    (x0, y0), k = drawings.view_position(view), drawviews.view_scale(view)
    g = DA.shown_point(view, p, _once("middle", view, DA._shown_centre))
    return x0 + g.x * k, y0 + g.y * k


def _to_model(view, tip):
    """drawviews.to_model: a sheet point -> the point of the document that it is over."""
    from . import drawannot as DA, drawings, drawviews
    if drawviews.is_broken_view(view):
        return drawviews.to_model(view, tip)
    u, w = drawviews.to_geometry(view, tip)
    _d, x, y = drawings.shown_frame(view)
    return _once("middle", view, DA._shown_centre) + x * u + y * w


def _at(view, tip):
    from . import asmdrawing
    return asmdrawing.component_at(view, tip, _to_model(view, tip))


def _shape_of(view, name):
    return next((s for c, s, _m, _r in _components(view) if c.Name == name), None)


def spot_of(b):
    """{"c": its component, "p": the point in the component's coordinates}, {} when it has none."""
    try:
        text = getattr(b, SPOT, "")
        return json.loads(text) if text else _OLDER.get(_key(b), {})
    except ValueError:
        return {}


def component_of(b):
    """The name of the component that b is attached to, "" for none."""
    if _is_stack(b):
        return b.SWStackComponents[0]
    return getattr(b, "SWBalloonComponent", "") or spot_of(b).get("c", "")


def _sight(view, tip):
    """(the line of sight through sheet point tip, the direction towards the viewer)."""
    import Part
    from . import drawings
    towards = App.Vector(drawings.view_frame(view)[0]).normalize()
    q = _to_model(view, tip)
    return Part.makeLine(q - towards * 1e5, q + towards * 1e5), towards


def _on_component(view, shape, tip):
    """The point of the shape under sheet point tip that is nearest to the viewer; where the shape isn't, the point of it nearest
    to that line of sight."""
    ray, towards = _sight(view, tip)
    points = [pair[0] for pair in shape.distToShape(ray)[1]]
    return max(points, key=lambda p: p.dot(towards))


def _told(view, shape, name, tip):
    p = shape.Placement.inverse().multVec(_on_component(view, shape, tip))
    return {"c": name, "p": [round(x, 6) for x in p]}


def attach(b, name, tip):
    """b is attached to the component called name, where its leader ends."""
    view = _view(b)
    shape = _shape_of(view, name)
    if shape is None:
        return
    for prop, what in (("SWBalloonComponent", "the component it is attached to"), (SPOT, "the place on its component")):
        if prop not in b.PropertiesList:
            b.addProperty("App::PropertyString", prop, "FreeCAD", what)
    b.setPropertyStatus(SPOT, "Hidden")
    b.SWBalloonComponent = name
    setattr(b, SPOT, json.dumps(_told(view, shape, name, tip)))
    _OLDER.pop(_key(b), None)


def made(b, component, tip):
    """A balloon was put on component by hand (None: not on one). Auto Balloon's are told at the sheet's next look: while it works,
    the view stands for something else (asmdrawing)."""
    try:
        if component is not None and tip is not None:
            attach(b, component.Name, tip)
    except Exception as error:
        _log("made", error)


# --------------------------------------------------------------------------- following
def _settled(view):
    """The view is drawn, and what is on it stands where the model is now."""
    from . import drawmaint, drawstay
    if not view.getVisibleEdges() and not view.getHiddenEdges() or drawstay._held(view) or drawmaint.is_out_of_date(view):
        return False
    known, now = drawstay._AT.get(drawstay._key(view)), drawstay.middle(view)
    if now is None:
        return True
    return known is not None and drawstay._same(known["last"], now) and all(
        drawstay._same(known["places"].get(o.ID, {}).get(place, now), now) for o, place in drawstay._places(view))


def named(b, view):
    """The name of the component that b is attached to, "" for none. A balloon that was never told its component: the one its leader
    ends on when that has the item it shows, else (the assembly was changed while the drawing was closed) the nearest that has it."""
    from . import drawannot as DA
    name, tip = component_of(b), _tip(b)
    if name or tip is None or _is_stack(b) or getattr(b, "SWBalloonKind", "") == "Text":
        return name
    comp = _at(view, tip)
    if comp is None or getattr(b, "SWBalloonKind", "") != "Item Number" or DA.item_of_component(view, comp.Name) == b.SWItem:
        return comp.Name if comp is not None else ""
    ray = _sight(view, tip)[0]
    near = [(s.distToShape(ray)[0], c.Name) for c, s, _m, _r in _components(view) if DA.item_of_component(view, c.Name) == b.SWItem]
    return min(near)[1] if near else ""


def _tell(b, view):
    """The spot of a balloon from before, told from where its leader ends."""
    tip, name = _tip(b), named(b, view)
    shape = _shape_of(view, name) if name else None
    if tip is None or shape is None:
        return {}
    _OLDER[_key(b)] = got = _told(view, shape, name, tip)
    return got


def _shows(view, name, tip):
    comp = _at(view, tip)
    return comp is not None and comp.Name == name


def _whole(view):
    """What the view shows is not cut or broken: what lies in front of a component can be told from the model."""
    from . import drawviews
    return view.TypeId in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem") and not drawviews.is_broken_view(view)


def end_of(view, spot, tip):
    """Where on the sheet the leader ends of a balloon with this spot that ends at tip now, None when its component isn't shown."""
    import Part
    from types import SimpleNamespace
    from . import drawannot as DA
    shape = _shape_of(view, spot["c"])
    if shape is None:
        return None
    p = shape.Placement.multVec(App.Vector(*spot["p"]))
    want = _on_sheet(view, p)
    there = shape.distToShape(Part.Vertex(p))[0] < ON
    if there and (not _whole(view) or _shows(view, spot["c"], want)):
        return want
    near = sorted((_on_sheet(view, q) for q in DA._tip_points(SimpleNamespace(Shape=shape))), key=lambda t: math.dist(t, want))
    if _whole(view):
        return next((t for t in near if _shows(view, spot["c"], t)), want if there else near[0] if near else tip)
    return want if there or not near else near[0]


def _place(view):
    from . import drawings, drawviews
    return (drawings.view_position(view), drawviews.view_scale(view), float(view.Rotation), tuple(view.Direction),
            tuple(view.XDirection))


def follow(b):
    """The leader of b ends on its component. True when it was drawn again."""
    view = _view(b)
    if view is None or not view.isDerivedFrom("TechDraw::DrawViewPart"):
        return False
    shown = _components(view)
    if not shown:
        from . import drawmemberballoon
        return drawmemberballoon.follow(b, view)        # a weldment: its members
    stands = [_once("place", view, _place), float(b.X), float(b.Y), getattr(b, SPOT, ""), _tip(b)]
    seen = _SEEN.get(_key(b))
    if seen is not None and seen[0] is shown and seen[1] == stands or not _once("settled", view, _settled):
        return False
    spot, tip = spot_of(b) or _tell(b, view), stands[-1]
    end = end_of(view, spot, tip) if spot and tip is not None else None
    moved = end is not None and math.dist(end, tip) > NEAR and _draw(b, end)
    if moved:
        stands[-1] = _tip(b)
    _SEEN[_key(b)] = shown, stands
    return moved


def follow_all(doc):
    """The sheet's look, after what is on the views went with them."""
    out = []
    _PASS[:] = [{}]
    for b in doc.findObjects("TechDraw::DrawViewSymbol"):
        try:
            if (_is(b) or _is_stack(b)) and follow(b):
                out.append(b)
        except Exception as error:
            _log("follow", error)
    _PASS.clear()
    if out:
        doc.recompute(out)
    return out


def store_at_save(doc):
    from . import drawmemberballoon, savenote
    drawmemberballoon.store_at_save(doc)
    for b in doc.findObjects("TechDraw::DrawViewSymbol") if _OLDER else ():
        spot = _OLDER.pop(_key(b), None)
        if spot is None:
            continue
        for prop, value in (("SWBalloonComponent", spot["c"]), (SPOT, json.dumps(spot)))[1 if _is_stack(b) else 0:]:
            if prop not in b.PropertiesList:
                clean = "Touched" not in b.State
                b.addProperty("App::PropertyString", prop, "FreeCAD", "the component it is attached to")
                if clean:
                    b.purgeTouched()
            savenote.note(b, prop, value)
        b.setPropertyStatus(SPOT, "Hidden")


def forget(name):
    from . import drawmemberballoon
    drawmemberballoon.forget(name)
    for kept in (_OLDER, _SEEN, _HELD):
        for k in [k for k in kept if k[0] == name]:
            del kept[k]


# --------------------------------------------------------------------------- by hand
def hold(b):
    """b is about to be moved on the sheet: its leader's end stays. False when it has none."""
    from . import drawannot as DA
    tip = DA.balloon_tip(b) if _is(b) else None
    if tip is None:
        return False
    _HELD[_key(b)] = tip
    return True


def put(b):
    tip = _HELD.pop(_key(b), None)
    if tip is not None:
        draw_to(b, tip)


def drop(b, tip):
    """The leader's end of b was dragged to tip: it is attached to the component there and gets its item number (a weldment: the
    number of the member there). False when there is none in the balloon's view."""
    from . import drawannot as DA, drawings, drawviews
    view, page = _view(b), drawings.page_of(b)
    if view is None or view not in drawviews.views_at(page, tip):
        return False
    if not _components(view):
        item = DA.cut_list_number(page, view, tip)
        if item and getattr(b, "SWBalloonKind", "") == "Item Number":
            b.Symbol = DA.set_balloon_texts(b.Symbol, {0: item})
            b.SWItem = item
        from . import drawmemberballoon
        drawmemberballoon.dropped(b, view, tip)
        return draw_to(b, tip)
    comp = _at(view, tip)
    if comp is None:
        return False
    far = _shape_of(view, comp.Name).distToShape(_sight(view, tip)[0])[0]
    if far * drawviews.view_scale(view) > HIT_MM or not draw_to(b, tip):
        return False
    attach(b, comp.Name, tip)
    DA.refresh_balloons(b.Document, page)
    return True
