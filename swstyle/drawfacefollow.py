# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a leader that ends on a face stays on that face's component.

In SolidWorks the leader of a note, a flag note, a datum or a surface finish, weld, tolerance or datum target symbol can end on a
face; it is attached there. Move that component in the assembly and the leader's end goes with it: a note's text stays where it was
put, a symbol goes along as a whole. Move or resize a boss of the part and the leader still ends on its face. A leader that ends on
an edge does that here already (drawedgefollow, drawnotefollow). One on a face ended at a place on the sheet: after the change, the
note pointed at another component or face, or at nothing.

SWFaceSpots holds for each leader of the annotation the view and, in an assembly's, the component and the point on it, as
drawballoonfollow keeps them for a balloon; in a part's, the point on the face, and the edges that reach farthest to each side of it
by the names that drawnames has for them: the point keeps its place between them. They are told at the sheet's look (drawmaint) from
where the leader ends, again whenever it was moved by hand, and written into the drawing with its next save.
A part's face is told in a view of the whole part or a detail of one, not in a section or a broken view."""

import json
import math

import FreeCAD as App
import Part

from . import drawballoonfollow as BF, drawmemberballoon, drawnoteleaders

SPOTS = "SWFaceSpots"
TEXT_STAYS = ("Note", "FlagNote", "DatumFeature")
GOES_ALONG = ("SurfaceFinish", "WeldSymbol", "GeometricTolerance", "DatumTarget")
OWN = ("SWTagAt", "SWDrawnFor", "SWGtolDim")        # what these belong to takes them along
MOST = 20                   # how many edges are asked for their name for one side of a face
_KNOWN = {}                 # (document, annotation's ID) -> [spots, where the leaders end, what the views show, where they are]


def _log(where, error):
    from .drawmaint import _fw_log
    _fw_log("drawfacefollow.py:" + where, error)


def _mine(o):
    return (getattr(o, "SWAnnotation", "") in TEXT_STAYS + GOES_ALONG and not any(getattr(o, p, "") for p in OWN)
            and not getattr(o, "SWModelItemKey", "").startswith("weld:"))


def _ends(o):
    """Where the leaders of o end (sheet mm). A leader on an edge is drawedgefollow's: None."""
    from . import drawedgefollow, drawleaderdrag
    if o.SWAnnotation == "FlagNote":
        t = getattr(o, "SWTip", None)
        first = (t.x, t.y) if t is not None and t.z >= 0 else None
    else:
        first = drawleaderdrag.tip_of(o)
    if drawedgefollow.link_of(o):
        first = None
    return [first] + ([tuple(t[:2]) for t in drawnoteleaders.tips_of(o)] if o.SWAnnotation == "Note" else [])


def _put(o, ends):
    from . import drawannot as DA, drawedgefollow, drawflagnotes, drawleaderdrag, drawpmparts
    was = _ends(o)
    first = ends[0]
    if o.SWAnnotation in GOES_ALONG:
        drawedgefollow._shift(o, first[0] - was[0][0], first[1] - was[0][1])
        return
    if ends[1:] != was[1:]:
        drawnoteleaders.set_tips(o, [list(t) for t in ends[1:]])
    if first is not None:
        o.SWTip = App.Vector(first[0], first[1], 0)
    if o.SWAnnotation == "FlagNote":
        o.Symbol = drawflagnotes.flag_svg(o)
    else:
        drawleaderdrag.redraw(DA, o)
    if getattr(o, "SWLayer", ""):
        drawpmparts.apply_layer(o)


def _view_at(o, page, tip):
    """The view that the leader's end is on: the one o is attached to when that is there."""
    from . import drawattach, drawviews
    own = drawattach.attached_to(o)
    if own is not None and own.isDerivedFrom("TechDraw::DrawViewPart"):
        x0, y0, x1, y1 = drawviews.view_box(own)
        if x0 <= tip[0] <= x1 and y0 <= tip[1] <= y1:
            return own
    return drawviews.any_view_at(page, tip, 0.0)


# --------------------------------------------------------------------------- a part's face
def _face_at(view, tip):
    """(path, feature part, [(name, edge)] of its edges, the point) of the face that is in front at sheet point tip, None when there
    is none."""
    from . import drawnames
    ray, towards = BF._sight(view, tip)
    front = None
    for o, m, path in (drawnames._places(view) or [()])[0]:
        back = m.inverse()
        a, b = (back.multVec(v.Point) for v in ray.Vertexes)
        line = Part.makeLine(a, b)
        for f in o.Shape.Faces:
            if not f.BoundBox.intersect(a, b - a):
                continue
            far, pairs, _info = f.distToShape(line)
            p = max((p for p, _q in pairs), key=lambda p: m.multVec(p).dot(towards))
            depth = m.multVec(p).dot(towards)
            if far < 1e-6 and (front is None or depth > front[0] + 1e-6):
                front = depth, path, o, f, p
    if front is None:
        return None
    _depth, path, o, f, p = front
    mine = {}
    for e in f.Edges:
        mine.setdefault(e.hashCode(), []).append(e)
    edges = [("Edge%d" % i, e) for i, e in enumerate(o.Shape.Edges, 1) if any(e.isSame(x) for x in mine.get(e.hashCode(), ()))]
    return path, o, edges, p


def _sides(edge):
    """How far the edge reaches: [least x, y, z, greatest x, y, z]."""
    b = edge.BoundBox
    return [b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax]


def _tell_face(view, tip):
    from . import drawnames
    if not BF._whole(drawnames._parent(view) or view):
        return {}
    if not BF._once("settled", view, BF._settled):
        return None
    face = _face_at(view, tip)
    if face is None:
        return {}
    path, o, edges, p = face
    edges, ends = [(n, _sides(e)) for n, e in edges], []
    for i in range(6):
        # (names cost time: only those of the edges on the outside, until one has a name)
        for n, sides in sorted(edges, key=lambda e: e[1][i], reverse=i > 2)[:MOST]:
            key = drawnames.key(o, n)
            if key:
                ends.append([key, round(sides[i], 6)])
                break
        else:
            return {}                           # FreeCAD has no name for them
    return {"v": view.Name, "o": [path, o.Name], "s": ends, "p": [round(x, 6) for x in p]}


def _named(o):
    """{key: [edge]} of the part."""
    from . import drawnames
    out = {}
    for i, e in enumerate(o.Shape.Edges, 1):
        key = drawnames.key(o, "Edge%d" % i)
        if key:
            out.setdefault(key, []).append(e)
    return out


def _face_end(view, spot, tip):
    """Where on the sheet the point between the sides of the face is now; tip when one of them can't be told."""
    from . import drawnames
    row = next(((o, m) for o, m, path in (drawnames._places(view) or [()])[0] if [path, o.Name] == spot["o"]), None)
    if row is None:
        return tip
    o, m = row
    named = _once_of(o)
    at = []
    for i, (key, was) in enumerate(spot["s"]):
        # (the copies in a pattern have one name: the nearest)
        there = [_sides(e)[i] for e in named.get(key, ())]
        at.append(min(there, key=lambda x: abs(x - was)) if there else None)
    p = []
    for i, x in enumerate(spot["p"]):
        low, high = spot["s"][i][1], spot["s"][i + 3][1]
        if at[i] is not None and at[i + 3] is not None and high - low > 1e-6:
            x = at[i] + (x - low) / (high - low) * (at[i + 3] - at[i])
        elif at[i] is not None or at[i + 3] is not None:
            x += at[i] - low if at[i] is not None else at[i + 3] - high
        else:
            return tip
        p.append(x)
    return BF._on_sheet(view, m.multVec(App.Vector(*p)))


def _once_of(o):
    """_named(o), worked out once in a look at the sheet."""
    known = BF._PASS[0] if BF._PASS else {}
    at = "named", o.Document.Name, o.Name
    if at not in known:
        known[at] = _named(o)
    return known[at]


# --------------------------------------------------------------------------- what a leader ends on
def _tell(o, page, tip):
    """The spot of a leader that ends at tip, {} when that is not on a component; None: it can't be told yet."""
    if tip is None:
        return {}
    view = _view_at(o, page, tip)
    if view is None or not view.isDerivedFrom("TechDraw::DrawViewPart"):
        return {}
    if not BF._components(view):
        frame = BF._once("members", view, drawmemberballoon.members)
        if frame and BF._once("settled", view, BF._settled):
            spot = drawmemberballoon._tell(view, tip, frame)
            return dict(spot, v=view.Name) if spot else {}
        return _tell_face(view, tip) if frame == [] else None
    if not BF._once("settled", view, BF._settled):
        return None
    comp = BF._at(view, tip)
    shape = BF._shape_of(view, comp.Name) if comp is not None else None
    return dict(BF._told(view, shape, comp.Name, tip), v=view.Name) if shape is not None else {}


def _stored(o, page):
    """What the file says, None for a copy of an annotation: it has the spots of the first one, on the first one's view."""
    from . import drawings
    try:
        name, spots = json.loads(getattr(o, SPOTS, "") or "[null, null]")
    except (TypeError, ValueError):
        return None
    if name != o.Name:
        return None
    return spots if all(v is None or drawings.page_of(v) is page for v in _views(o, spots)) else None


def _views(o, spots):
    """The views that the leaders end on, None for a leader that isn't on one."""
    views = [o.Document.getObject(s["v"]) if s else None for s in spots]
    return [v if v is not None and v.isDerivedFrom("TechDraw::DrawViewPart") else None for v in views]


def _stands(views):
    from . import drawmaint
    there = [v for v in views if v is not None]
    return ([BF._components(v) or drawmaint.prints_now(v) if v is not None else None for v in views] +
            [BF._once("members", v, drawmemberballoon.members) or None for v in there],
            [BF._once("place", v, BF._place) if v is not None else None for v in views] + [_model_at(v) for v in there])


def _model_at(view):
    """The middle of what view shows: when that is elsewhere, the leaders on it are moved with it (drawstay), not by hand."""
    from . import drawstay
    at = BF._once("model at", view, drawstay.middle)
    return at and tuple(round(x, 4) for x in at[:3])


def follow(o, page):
    """The leaders of o end on their components. True when it was drawn again."""
    ends, key = _ends(o), (o.Document.Name, o.ID)
    known = _KNOWN.get(key)
    if known is None:
        spots = _stored(o, page)
        if spots is not None and len(spots) == len(ends):
            known = [spots, None, None, None]
    if known is None or len(known[0]) != len(ends):
        spots = [_tell(o, page, t) for t in ends]
        if None not in spots:
            _KNOWN[key] = [spots, ends, *_stands(_views(o, spots))]
        return False
    views = _views(o, known[0])
    shown, places = _stands(views)
    same = known[2] is not None and all(a is b for a, b in zip(shown, known[2])) and places == known[3]
    if same and ends == known[1]:
        return False
    new = list(ends)
    for i, (spot, view, tip) in enumerate(zip(known[0], views, ends)):
        by_hand = same and tip != known[1][i] or tip is None or not spot and known[1] is not None and tip != known[1][i]
        if by_hand:                             # the view shows what it did, only the leader's end is elsewhere
            told = _tell(o, page, tip)
            if told is None:
                return False
            known[0][i] = told
        elif spot and view is not None:
            if not BF._once("settled", view, BF._settled):
                return False
            find = BF.end_of if "c" in spot else drawmemberballoon.end_of if "m" in spot else _face_end
            end = find(view, spot, tip)
            if end is not None and math.dist(end, tip) > BF.NEAR:
                new[i] = end
    moved = new != ends
    if moved:
        _put(o, new)
    _KNOWN[key] = [known[0], _ends(o), *_stands(_views(o, known[0]))]
    return moved


def _went_along(o):
    """o has moved and turned with the view it is attached to (drawattach)."""
    from . import drawattach, drawings, drawrotfollow
    view = drawattach.attached_to(o)
    return view is None or math.dist(drawings.view_position(view), o.SWAttachAt[:2]) < 1e-6 and not drawrotfollow.pending(o)


def follow_all(doc):
    """The sheet's look, after what is on the views went with them."""
    from . import drawattach
    out = []
    mine = [(o, page) for page in doc.findObjects("TechDraw::DrawPage") for o in page.Views
            if o.TypeId == "TechDraw::DrawViewSymbol" and _mine(o)]
    if not all(_went_along(o) for o, _page in mine):
        drawattach.follow(doc)
    BF._PASS[:] = [{}]
    for o, page in mine:
        try:
            if follow(o, page):
                out.append(o)
        except Exception as error:
            _log("follow", error)
    BF._PASS.clear()
    if out:
        doc.recompute(out)
    return out


def store_at_save(doc):
    from . import savenote
    for o in doc.findObjects("TechDraw::DrawViewSymbol"):
        known = _KNOWN.get((doc.Name, o.ID))
        if known is None or not any(known[0]) and SPOTS not in o.PropertiesList:
            continue
        text = json.dumps([o.Name, known[0]])
        if getattr(o, SPOTS, "") == text:
            continue
        if SPOTS not in o.PropertiesList:
            clean = "Touched" not in o.State
            o.addProperty("App::PropertyString", SPOTS, "FreeCAD", "the places on components where its leaders end")
            o.setPropertyStatus(SPOTS, "Hidden")
            if clean:
                o.purgeTouched()
        savenote.note(o, SPOTS, text)


def forget(name):
    for k in [k for k in _KNOWN if k[0] == name]:
        del _KNOWN[k]
