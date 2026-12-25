# SPDX-License-Identifier: LGPL-2.1-or-later
"""The marks a Hole, Bend or Punch Table puts on the sheet: a tag beside each hole, bend or punch, and the Hole Table's
origin indicator.

SolidWorks ties each mark to what it marks: a view that is moved, turned or scaled takes its marks along, a tag the user
dragged keeps its distance, and a model change moves, adds, renames or takes away tags.

Places are kept on the view's plan: the model seen along the view's direction, not turned, not scaled, measured from the
model's own origin. A part that grows on one side moves its view's middle; places on the plan stay what they were.

Each tag keeps its table (SWTagOf), what it marks (SWTagHole: view|x|y|radius, on the plan) and where it would go by
itself at its last look (SWTagAt, on the sheet): what that place moves by, the tag moves by.

The sheet refresh works outside the user's Undo steps, where a symbol that is deleted makes a step of its own. There a
tag with nothing to mark is emptied, and used again for the next one.
"""

import math

import FreeCAD as App

from . import breakkeep, cosmeticsafe
from . import drawings as D

V = App.Vector
KINDS = {"Hole": "HoleTag", "Bend": "BendTag", "Punch": "PunchTag"}
TEXT = {"Hole": "SWHoleTag", "Bend": "SWTag", "Punch": "SWTag"}
AT = "SWTagAt"
SPARE = "SWTagSpare"
EMPTY = '<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="1mm" height="1mm" viewBox="0 0 1 1"></svg>'

_FW_SEEN = set()


def _fw_log(site, err):
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


# --------------------------------------------------------------------------- places
def plan_origin(view):
    """The view's middle on its plan."""
    from . import drawannot as DA
    return view.projectPoint(DA._model_centre(view))


def to_plan(view, p, middle=None):
    """A point as the view shows it (turned, unscaled) on the view's plan."""
    return cosmeticsafe.flat(view, breakkeep.whole(view, p)) + (middle or plan_origin(view))


def shown(view, q, middle=None):
    """A point of the view's plan as the view shows it (turned, unscaled)."""
    q = V(q) - (middle or plan_origin(view))
    return breakkeep.broken(view, cosmeticsafe.shown(view, V(q.x, q.y, 0)))


def on_sheet(view, p):
    """The sheet place of a point as the view shows it."""
    from . import drawviews as DV
    x0, y0 = D.view_position(view)
    k = DV.view_scale(view)
    return x0 + p.x * k, y0 + p.y * k


def axes(view, axis=0.0):
    """The table's X and Y directions as the view shows them; axis: degrees from the plan's X."""
    a = math.radians(float(getattr(view, "Rotation", 0.0) or 0.0) + axis)
    return (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))


def location(view, origin, p, axis=0.0):
    """X LOC and Y LOC of p from origin, both as the view shows them."""
    x, y = axes(view, axis)
    p, origin = breakkeep.whole(view, p), breakkeep.whole(view, origin)
    dx, dy = p.x - origin.x, p.y - origin.y
    return dx * x[0] + dy * x[1], dx * y[0] + dy * y[1]


def _beside(kind, doc, radius):
    """How far from its hole, bend or punch a tag goes on the sheet; radius: the hole's, at sheet size."""
    if kind == "Hole":
        return radius * 0.8 + 3, radius * 0.8 + 2       # up and right of the hole
    if kind == "Punch":
        from . import drawtables as DT
        pp = DT._punch_props(doc)
        if pp is not None:                              # Tag angle / offset from profile center
            return pp[3] * math.cos(math.radians(pp[2])), pp[3] * math.sin(math.radians(pp[2]))
    return 3.0, 3.0


# --------------------------------------------------------------------------- one tag
def svg(text):
    from . import drawannot as DA
    return '<text x="0" y="1.2" font-family="osifont, Arial" font-size="3.5" text-anchor="middle">%s</text>' % DA._esc(text)


def _set(o, prop, kind, value, note):
    if prop not in o.PropertiesList:
        o.addProperty(kind, prop, "FreeCAD", note)
        o.setPropertyStatus(prop, ["Hidden"])
    if getattr(o, prop) != value:
        setattr(o, prop, value)


def _mark(o):
    """(view name, x, y, radius) of what tag o marks, None when it does not know."""
    try:
        name, x, y, r = str(getattr(o, "SWTagHole", "") or "").split("|")
        return name, float(x), float(y), float(r)
    except ValueError:
        return None


def is_spare(o):
    return bool(getattr(o, SPARE, False))


def place(o, view, kind, q, r, middle=None):
    """Tag o goes where its hole, bend or punch q (on the plan) went since the last look. True when it moved."""
    from . import drawviews as DV
    x, y = on_sheet(view, shown(view, q, middle))
    dx, dy = _beside(kind, o.Document, r * DV.view_scale(view))
    now = V(x + dx, y + dy, 0)
    was = V(getattr(o, AT)) if AT in o.PropertiesList else now
    moved = (now - was).Length > 1e-6
    if moved:
        o.X, o.Y = float(o.X) + now.x - was.x, float(o.Y) + now.y - was.y
    if moved or AT not in o.PropertiesList:
        _set(o, AT, "App::PropertyVector", now, "where the tag would go by itself")
    return moved


def _write(o, kind, text):
    from . import drawannot as DA, drawtables as DT
    prop = TEXT[kind]
    if str(getattr(o, prop, "") or "") == text and not is_spare(o):
        return False
    o.Symbol = DA.symbol_svg(DA.with_font(svg(text), DA.doc_font(o.Document)) if DA.doc_font(o.Document) else svg(text), 3) \
        if is_spare(o) else DT.retag_svg(str(o.Symbol or ""), text)
    if is_spare(o):
        setattr(o, SPARE, False)
        o.ViewObject.Visibility = True
    _set(o, prop, "App::PropertyString", text, "table tag")
    o.Label = _label(kind, text)
    return True


def _label(kind, text):
    return "%s Tag %s" % (kind, text)


def _new(page, kind, text):
    from . import drawannot as DA
    o = DA.svg_symbol(page, KINDS[kind], svg(text), 3, (0.0, 0.0), _label(kind, text), KINDS[kind])
    _set(o, TEXT[kind], "App::PropertyString", text, "table tag")
    _set(o, SPARE, "App::PropertyBool", False, "marks nothing now")
    return o


def _empty(o, kind):
    """Tag o marks nothing any more: deleted in the user's step, else emptied and kept for the next one."""
    if o.Document.HasPendingTransaction:
        o.Document.removeObject(o.Name)
        return
    if not is_spare(o):
        _set(o, SPARE, "App::PropertyBool", True, "marks nothing now")
        o.Symbol = EMPTY
        o.ViewObject.Visibility = False
        o.Label = "%s Tag" % kind


# --------------------------------------------------------------------------- a table's tags
def sync(t, page, places):
    """Table t's tags made to follow. places: [(view, text, shown point, radius)], one for each tag wanted."""
    from . import drawtables as DT
    kind = t.SWTable
    middles = {}

    def plan(v, p):
        if v.Name not in middles:
            middles[v.Name] = plan_origin(v)
        return to_plan(v, p, middles[v.Name])
    want = [(v, str(text), plan(v, p), float(r)) for v, text, p, r in places]
    mine = tags_of(t, page)
    olds = [(o, _mark(o), str(getattr(o, TEXT[kind], "") or "")) for o in mine if not is_spare(o)]
    pairs, gone = DT.match_hole_tags(olds, want)
    spare = [o for o in mine if is_spare(o)]
    for o, (v, text, q, r) in pairs:
        made = o is None
        if made:                    # one that marked this very hole before goes back where the user had it
            o = next((s for s in spare if (_mark(s) or ("",))[0] == v.Name and
                      math.dist(_mark(s)[1:], (q.x, q.y, r)) < 1e-5), None)
            made = o is None
            if made:
                o = spare[0] if spare else _new(page, kind, text)
            if o in spare:
                spare.remove(o)
        _write(o, kind, text)
        _set(o, "SWTagOf", "App::PropertyString", t.Name, "the table this tag belongs to")
        _set(o, "SWTagHole", "App::PropertyString", "%s|%r|%r|%r" % (v.Name, round(q.x, 6) + 0.0, round(q.y, 6) + 0.0, r), "what it marks: view|x|y|radius")
        if made:
            at = on_sheet(v, shown(v, q, middles[v.Name]))
            _set(o, AT, "App::PropertyVector", V(at[0], at[1], 0), "where the tag would go by itself")
            o.X, o.Y = at
        place(o, v, kind, q, r, middles[v.Name])
    for o in gone + (spare if t.Document.HasPendingTransaction else []):
        _empty(o, kind)


def marks_of(t):
    """The tags and the origin indicator that go with table t."""
    if not getattr(t, "SWTable", ""):
        return []
    return [o for o in t.Document.Objects if t.Name in (getattr(o, "SWTagOf", ""), getattr(o, "SWHoleOriginOf", ""))]


def tags_of(t, page):
    """Table t's tags. Tags made before they knew their table are taken when this is the sheet's one table of the kind."""
    kind = KINDS[t.SWTable]
    tags = [o for o in t.Document.Objects if getattr(o, "SWAnnotation", "") == kind]
    mine = [o for o in tags if getattr(o, "SWTagOf", "") == t.Name]
    if not any(getattr(o, "SWTable", "") == t.SWTable and o != t for o in page.Views):
        mine += [o for o in tags if not getattr(o, "SWTagOf", "") and o in page.Views]
    return mine


# --------------------------------------------------------------------------- the sheet refresh
def follow(doc):
    """Tags and origin indicators go with their views; one that Undo left on no sheet goes back on its table's. Those of
    a view whose part is missing stay: without the part nothing says where they go."""
    from . import drawmodeldocs, drawtables as DT
    for t in doc.findObjects("TechDraw::DrawViewSpreadsheet"):
        kind = getattr(t, "SWTable", "")
        if kind not in KINDS:
            continue
        page = D.page_of(t)
        if page is None:
            continue
        try:
            middles = {}
            for o in [o for o in doc.Objects if getattr(o, "SWTagOf", "") == t.Name]:
                if D.page_of(o) is None:
                    page.addView(o)
                mark = _mark(o)
                view = doc.getObject(mark[0]) if mark and not is_spare(o) else None
                if view is not None and not drawmodeldocs.lost(view):
                    if view.Name not in middles:
                        middles[view.Name] = plan_origin(view)
                    place(o, view, kind, V(mark[1], mark[2], 0), mark[3], middles[view.Name])
            if kind == "Hole" and DT.HOLE_ORIGIN_DRAG and DT.origin_indicators(t):
                view = doc.getObject(t.SWHoleView)
                if view is not None and not drawmodeldocs.lost(view):
                    DT.follow_origin_indicator(t, view)
        except Exception as error:
            _fw_log("drawtabletags follow", error)
