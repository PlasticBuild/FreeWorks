# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a balloon on a weldment stays on its member, and shows that member's number in the cut list.

A balloon on a weldment got its number when it was made and kept it: when two members became alike, or one was added, the cut list
was numbered anew and balloon 3 stood for an item that was not there any more. Its leader ended at a place on the sheet, so it
could end beside its member, or on another one, after the frame was changed.

SWBalloonMember holds the member, told by its line in the path, so that it is the same one when it is trimmed or others are added,
and the place on it: how far along it, and how far off its middle. The sheet's look (drawballoonfollow.follow) compares it with
the weldment; the leader's end dropped somewhere else (drawballoonfollow.drop) tells it anew. A member that is deleted leaves its
balloon dangling, with the number it had. A balloon made before this has no such note: it belongs to the member its leader ends on,
and that is written into the drawing with the next save."""

import json
import math
import re

import FreeCAD as App

from . import drawballoonfollow as BF

MEMBER = "SWBalloonMember"
GONE = "SWMemberGone"       # the colour it was painted in while its member is gone
_OLDER = {}                 # (document, balloon's ID) -> its spot, for one that has none in the file yet
_SEEN = {}                  # (document, balloon's ID) -> what it was drawn for
_LISTS = {}                 # part document -> (the shapes it was made from, its members)


# --------------------------------------------------------------------------- the members
def _parent(view):
    from . import drawnames
    return drawnames._parent(view) or view


def members(view):
    """[(name, number in the cut list, shape, (start, end) of a straight one or None, its object's name)] of the weldment that view
    shows, [] when it shows none, None while its part is still being opened."""
    from . import drawannot as DA, drawviews, wecutlist, wemember
    shown = [o for o in drawviews.source_shapes(view) if hasattr(o, "Shape")]
    frames = [o for o in shown[0].Document.Objects if hasattr(o, "Bodies")] if shown else []
    if not frames:
        return []
    if wemember.refreshing() or any(getattr(o, "Proxy", o) is None for o in frames + shown):
        return None
    doc = shown[0].Document
    made = tuple((o.Name, o.Shape.hashCode()) for o in shown)
    if doc.Name in _LISTS and _LISTS[doc.Name][0] == made:
        return _LISTS[doc.Name][1]
    names, keys, rows, pieces = _names(doc), [], [], {}
    for key, _props, o in wecutlist.entries(doc):
        if key not in keys:
            keys.append(key)
        n = pieces[o.Name] = pieces.get(o.Name, -1) + 1
        rows.append((names.get(o.Name, o.Name), n, str(keys.index(key) + 1), o))
    out, there = [], {o.Name for o in shown}
    for name, n, item, o in rows:
        shape = DA.shown_shape(o)
        cap = _cap(o, n, pieces[o.Name] + 1, names)
        if pieces[o.Name]:                      # (several plates in one body, an item each)
            shape, name = shape.Solids[n], "%s/solid%d" % (name, n)
        if cap:
            name = cap
        out.append((name, item, shape, _line(o, shape), o.Name))
    out = [m for m in out if m[4] in there] or out
    _LISTS[doc.Name] = made, out
    return out


def _cap(o, n, many, names):
    """One of the caps of an End Cap feature, told by the member and the end it is on, "" for anything else."""
    from . import wetrim
    used = json.loads(getattr(o, "Used", "") or "[]") if hasattr(o, "Caps") else []
    if len(used) != many:
        return ""
    ref, end = used[n]
    tip = wetrim.current_tip(o.Document, ref)
    return "%s/%s at %s" % (o.Name, names.get(tip.Name, ref) if tip is not None else ref, end)


def _names(doc):
    """{the object that shows a member now: the name that stays}."""
    from . import wemember, wetrim
    out = {}
    for sm in wemember.structural_members(doc):
        for ref in wetrim.refs_of(sm):
            tip = wetrim.current_tip(doc, ref)
            if tip is not None:
                out[tip.Name] = _on_path(tip, sm, ref) or ref
    return out


def _on_path(tip, sm, ref):
    """The member told by its line in the path, which stays the same when others are added to the member or taken out."""
    try:
        body = tip
        while not hasattr(body, "Target") and not hasattr(body, "Path"):        # (a bent one has its arc as Path)
            body = body.Parts[0] if getattr(body, "Merged", False) else body.TrimmedBody
        path, subs = getattr(body, "Target", None) or body.Path
        line = path.Shape.getElementMappedName(subs[0])
        return "/".join(["%s:%s.%s" % (sm.Name, path.Name, line)] + ref.split("/")[1:])
    except Exception:
        return ""


def _line(o, shape):
    """Where a straight member starts and ends on its path's line."""
    from . import wecutlist, wetrim
    try:
        a, b = wetrim.line_at(o)
        along = (b - a).normalize()
        low, high = wecutlist.reach(shape, along)
        at = along * a.dot(along)
        return a - at + along * low, a - at + along * high
    except Exception:
        return None                             # bent, merged, a plate: told by its box


def _frame(member):
    _name, _item, shape, line, _object = member
    if line is not None:
        return line
    box = shape.BoundBox
    return App.Vector(box.XMin, box.YMin, box.ZMin), App.Vector(box.XMax, box.YMax, box.ZMax)


def _told(member, p):
    a, b = _frame(member)
    if member[3] is None:
        return {"m": member[0], "box": [round((p[i] - a[i]) / (b[i] - a[i]), 6) if b[i] - a[i] > 1e-6 else 0.0 for i in range(3)]}
    along = b - a
    part = (p - a).dot(along) / along.dot(along)
    return {"m": member[0], "along": round(part, 6), "off": [round(x, 6) for x in p - a - along * part]}


def _point(member, spot):
    a, b = _frame(member)
    if "box" in spot:
        return App.Vector(*(a[i] + (b[i] - a[i]) * spot["box"][i] for i in range(3)))
    if member[3] is None:
        return a + (b - a) * 0.5
    return a + (b - a) * spot["along"] + App.Vector(*spot["off"])


def _at(view, tip, rows):
    """(the member that shows at sheet point tip, how far it is from there in sheet mm)."""
    from . import drawannot as DA, drawviews
    ray, towards = BF._sight(view, tip)
    q = BF._to_model(view, tip)
    hits = {}
    for low, i in sorted((DA._ray_box(q, towards, m[2].BoundBox), i) for i, m in enumerate(rows)):
        if hits and low > min(h[0] for h in hits.values()) + 1e-6:
            break                               # its box is farther off than a member that was found
        hits[i] = rows[i][2].distToShape(ray)[0], i, rows[i][2]
    i = DA._front_of(towards, q, ray, list(hits.values()))
    return rows[i], hits[i][0] * drawviews.view_scale(view)


# --------------------------------------------------------------------------- the balloon
def _spot(b):
    try:
        text = getattr(b, MEMBER, "")
        return json.loads(text) if text else _OLDER.get(BF._key(b), {})
    except ValueError:
        return {}


def _tell(view, tip, rows):
    """The spot of a leader that ends at tip, {} when that is not on a member."""
    member, off = _at(view, tip, rows)
    return _told(member, BF._on_component(view, member[2], tip)) if off <= BF.HIT_MM else {}


def _beside(b, view, tip, rows):
    """The spot of a balloon from before whose leader ends beside every member (Auto Balloon put it in the middle of a bent or merged
    one): the nearest member, when that has the balloon's number."""
    member, _off = _at(view, tip, rows)
    if b.SWBalloonKind != "Item Number" or member[1] != b.SWItem:
        return {}
    return _told(member, BF._on_component(view, member[2], tip))


def _property(b):
    if MEMBER not in b.PropertiesList:
        b.addProperty("App::PropertyString", MEMBER, "FreeCAD", "the weldment's member it is attached to")
        b.setPropertyStatus(MEMBER, "Hidden")


def dropped(b, view, tip):
    """The leader's end of b was put at tip by hand."""
    rows = members(view)
    if rows:
        _property(b)
        setattr(b, MEMBER, json.dumps(_tell(view, tip, rows) or {"m": ""}))
        _OLDER.pop(BF._key(b), None)


def _end(view, member, spot, tip, rows):
    """Where the leader ends on its member; the nearest place where that shows, when something else is in front of it."""
    from types import SimpleNamespace
    import Part
    from . import drawannot as DA
    p, shape = _point(member, spot), member[2]
    want = BF._on_sheet(view, p)
    there = shape.distToShape(Part.Vertex(p))[0] < BF.ON

    def shows(t):
        found, off = _at(view, t, rows)
        return found is member and off < 1e-6
    whole = BF._whole(_parent(view))
    if there and (not whole or shows(want)):
        return want
    near = sorted((BF._on_sheet(view, q) for q in DA._tip_points(SimpleNamespace(Shape=shape))), key=lambda t: math.dist(t, want))
    return (next((t for t in near if shows(t)), None) if whole else None) or (want if there or not near else near[0])


def _numbered(b, view):
    """The sheet has the cut list that b's number is from."""
    from . import drawings, drawviews
    page = drawings.page_of(b)
    lists = [t for t in page.Views if getattr(t, "SWTable", "") == "CutList"] if page is not None else []
    if any(getattr(t, "SWTableView", "") == view.Name for t in lists):
        return True
    mine = {o.Document.Name for o in drawviews.source_shapes(view)[:1]}
    others = [b.Document.getObject(getattr(t, "SWTableView", "") or "-") for t in lists]
    return any(o.Document.Name in mine for v in others if v is not None for o in drawviews.source_shapes(v)[:1])


def _number(b, item):
    from . import drawannot as DA
    if b.SWBalloonKind != "Item Number" or item == b.SWItem or ">%s</text>" % DA._esc(b.SWItem) not in b.Symbol:
        return False
    b.Symbol = DA.set_balloon_texts(b.Symbol, {0: item})
    b.SWItem = item
    return True


def count(view, item):
    """The cut list's QTY. of its item number item, "" when view doesn't show a weldment, or the sheet lists it as a BOM."""
    from . import drawings
    page = drawings.page_of(view)
    lists = {getattr(t, "SWTable", "") for t in page.Views} if page is not None else set()
    rows = members(view) if "BOM" not in lists or "CutList" in lists else []
    n = sum(m[1] == str(item) for m in rows or ())
    return str(n) if n else ""


def _texts(b, view, item):
    """The other texts of b, a quantity for one, are made again for this item. True when one changed."""
    from . import drawannot as DA
    if "SWBalloonTextKind" not in b.PropertiesList:
        return False
    new, props = DA.balloon_text_changes(b, item, lambda kind, custom: DA._balloon_text(view, item, kind, custom),
                                         lambda: DA.quantity(view, item))
    if new:
        b.Symbol = DA.set_balloon_texts(b.Symbol, new)
        for prop, value in props.items():
            setattr(b, prop, value)
    return bool(new)


def _paint(b, gone):
    """b dangles, or doesn't any more."""
    from . import drawmaint
    was = getattr(b, GONE, "")
    if bool(was) == gone:
        return False
    now = "#%02x%02x%02x" % tuple(int(c * 255) for c in drawmaint.dangling_color()) if gone else ""
    if GONE not in b.PropertiesList:
        b.addProperty("App::PropertyString", GONE, "FreeCAD", "its member is gone")
        b.setPropertyStatus(GONE, "Hidden")
    old = "#(?:000|000000)" if gone else re.escape(was)
    b.Symbol = re.sub(r'(stroke|fill)="%s"' % old, r'\1="%s"' % (now or "#000000"), b.Symbol)
    setattr(b, GONE, now)
    return True


def follow(b, view):
    """b, on a view of a weldment, ends on its member and shows its number. True when it was drawn again."""
    rows, tip = BF._once("members", view, members), BF._tip(b)
    if BF._is_stack(b) or tip is None or not rows:
        return False
    stands = [BF._once("place", view, BF._place), float(b.X), float(b.Y), _numbered(b, view), getattr(b, MEMBER, ""), tip]
    seen = _SEEN.get(BF._key(b))
    if seen is not None and seen[0] is rows and seen[1] == stands or not BF._once("settled", view, BF._settled):
        return False
    spot = _spot(b)
    if not spot:
        spot = _OLDER[BF._key(b)] = _tell(view, tip, rows) or _beside(b, view, tip, rows)
    changed = False
    if spot.get("m"):
        member = next((m for m in rows if m[0] == spot["m"]), None)
        changed = _paint(b, member is None)
        if member is not None:
            if stands[3]:
                changed = _number(b, member[1]) | _texts(b, view, member[1]) or changed
            end = _end(view, member, spot, tip, rows)
            changed = math.dist(end, tip) > BF.NEAR and BF.draw_to(b, end) or changed
    stands[-1] = BF._tip(b)
    _SEEN[BF._key(b)] = rows, stands
    return changed


def takes(o, view):
    """o, attached to an edge in view, points at a member of a weldment: it goes with the member. (FreeCAD has no names for the
    edges of members; told by their place, another member's edge could be taken for it, or none.)"""
    from . import drawfacefollow, drawleaderdrag
    return bool(view is not None and BF._once("members", view, members) != [] and drawfacefollow._mine(o)
                and drawleaderdrag.tip_of(o) is not None)


def end_of(view, spot, tip):
    """Where another leader (drawfacefollow) with this spot ends now; tip when its member is gone."""
    rows = BF._once("members", view, members) or []
    member = next((m for m in rows if m[0] == spot["m"]), None)
    return _end(view, member, spot, tip, rows) if member is not None else tip


def store_at_save(doc):
    from . import savenote
    for b in doc.findObjects("TechDraw::DrawViewSymbol") if _OLDER else ():
        spot = _OLDER.pop(BF._key(b), None)
        if spot:
            clean = "Touched" not in b.State
            _property(b)
            if clean:
                b.purgeTouched()
            savenote.note(b, MEMBER, json.dumps(spot))


def forget(name):
    _LISTS.pop(name, None)
    for kept in (_OLDER, _SEEN):
        for k in [k for k in kept if k[0] == name]:
            del kept[k]
