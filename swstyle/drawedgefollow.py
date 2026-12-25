# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a surface finish or weld symbol placed on a model edge stays on that edge when the model changes.

In SolidWorks a surface finish or weld symbol whose leader ends on an edge (or that sits on the edge, no leader)
is attached to that edge: change the part (a longer block, a moved face, a bigger hole) and the symbol goes where
the edge went, or the view's scale and it keeps to the edge. Here the symbols already move with their view
(drawattach); their leader point was where the edge used to be, so after a model change it pointed at nothing.

On, when one of the two is placed with its leader end (or, no leader, the symbol itself) within reach of a view
edge, the edge is kept with it (SWEdgeLink: the view, the edge's line or circle in view geometry, where along it,
the view scale, and what a dimension keeps of its line: its number, its place on the part and FreeCAD's own names for
it). The sheet's refresh finds the edge again as it finds a dimension's (drawmaint.follow_name) and, when the
point on it moved, the whole symbol moves by as much (its leader, jogs and text go with it, as when it is dragged).
An edge that is gone leaves the symbol where it is.
A symbol attached before 0.5.5 has the edge's place in the view only, and that is another one when the part grows at one
end: it goes to the nearest edge like it (a line: the parallel line nearest the old one; a circle or arc: the one nearest
the old centre and radius; nothing within 25 mm: gone) until its edge has been told once.

On by default. Switch: Preferences parameter "SymbolEdgeFollow" (Mod/FreeWorks/Drawings) =
True, read live (off: no link is kept and nothing follows). install() (drawannot calls it when it loads) wraps
SurfaceFinishPanel.place and WeldSymbolPanel.place, and adds a document observer.
"""

import json
import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "SymbolEdgeFollow"
LINK = "SWEdgeLink"
KINDS = ("SurfaceFinish", "WeldSymbol", "GeometricTolerance")
REACH_MM = 2.0             # sheet mm: how near an edge the leader end must be
LOST = 25.0                # view geometry units: no edge like the old one this near: it is gone
_OLDER = {}                # (document, symbol) -> (its link from before 0.5.5, the same with what is kept since)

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


# --------------------------------------------------------------------------- edges, in view geometry
def describe(e, g):
    """The edge e (a Part edge of the view) and where geometry point g lies on it, as kept in the link."""
    c = e.Curve
    if type(c).__name__ in ("Circle", "ArcOfCircle"):
        ctr = c.Center
        return {"kind": "circle", "c": [ctr.x, ctr.y], "r": float(c.Radius),
                "ang": math.atan2(g[1] - ctr.y, g[0] - ctr.x)}
    a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
    dx, dy = b.x - a.x, b.y - a.y
    n2 = dx * dx + dy * dy
    t = ((g[0] - a.x) * dx + (g[1] - a.y) * dy) / n2 if n2 > 1e-18 else 0.0
    return {"kind": "line", "a": [a.x, a.y], "b": [b.x, b.y], "t": max(0.0, min(1.0, t))}


def point_of(d):
    """The point the link describes on its edge."""
    if d["kind"] == "circle":
        return (d["c"][0] + d["r"] * math.cos(d["ang"]), d["c"][1] + d["r"] * math.sin(d["ang"]))
    a, b, t = d["a"], d["b"], d["t"]
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _unit(dx, dy):
    n = math.hypot(dx, dy)
    return (dx / n, dy / n) if n > 1e-12 else (0.0, 0.0)


def match(d, edges):
    """The edge (as a new description, same place along it) most like d among edges [(index, Part edge)], else
    None. A line: a parallel line, nearest the old point; a circle: nearest the old centre and radius."""
    best = None
    if d["kind"] == "line":
        u = _unit(d["b"][0] - d["a"][0], d["b"][1] - d["a"][1])
        p = point_of(d)
        for _i, e in edges:
            if type(e.Curve).__name__ not in ("Line", "LineSegment") or len(e.Vertexes) < 2:
                continue
            a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
            v = _unit(b.x - a.x, b.y - a.y)
            cross = u[0] * v[1] - u[1] * v[0]
            if abs(cross) > 1e-3 or v == (0.0, 0.0):
                continue
            if u[0] * v[0] + u[1] * v[1] < 0:            # the same edge drawn the other way: keep the old sense
                a, b = b, a
            nd = {"kind": "line", "a": [a.x, a.y], "b": [b.x, b.y], "t": d["t"]}
            q = point_of(nd)
            off = abs((p[0] - a.x) * -u[1] + (p[1] - a.y) * u[0])       # how far the line moved square to it
            old_len = math.hypot(d["b"][0] - d["a"][0], d["b"][1] - d["a"][1])
            new_len = math.hypot(b.x - a.x, b.y - a.y)
            score = off + math.hypot(q[0] - p[0], q[1] - p[1]) * 0.1 + abs(new_len - old_len) * 0.1
            if best is None or score < best[0]:
                best = (score, nd)
    else:
        for _i, e in edges:
            c = e.Curve
            if type(c).__name__ not in ("Circle", "ArcOfCircle"):
                continue
            score = math.hypot(c.Center.x - d["c"][0], c.Center.y - d["c"][1]) + abs(c.Radius - d["r"])
            if best is None or score < best[0]:
                best = (score, {"kind": "circle", "c": [c.Center.x, c.Center.y], "r": float(c.Radius),
                                "ang": d["ang"]})
    if best is None or best[0] > LOST:
        return None
    return best[1]


def line_of(view, sub):
    """What a dimension keeps of the line it is on."""
    from . import drawmaint, drawnames
    pr = drawmaint._print(view, sub)
    return {"sub": sub, "pr": pr, "keys": drawnames.keys_at(view, pr) or [], "turn": drawmaint._rotation(view),
            "facing": drawmaint._facing(view)} if pr else {}


def link_of(s):
    try:
        text = getattr(s, LINK, "") or "{}"
        older = _OLDER.get((s.Document.Name, s.Name))
        d = dict(older[1]) if older and older[0] == text else json.loads(text)
        from . import drawmemberballoon
        return {} if d and drawmemberballoon.takes(s, s.Document.getObject(d.get("view", "") or "-")) else d
    except ValueError:
        return {}


def sub_now(view, d, lost):
    """(the name now of the view's edge that d (line_of) was kept of, None when it is gone; how the view was turned since, as
    drawmaint.turn_between tells it). lost: it was gone at the last look."""
    from . import drawmaint
    if drawmaint._PASS.get("on") or (view.Document.Name, view.Name) not in drawmaint._VIEWS:
        drawmaint._before(view)                 # the view's lines as they are now, for the next change
    facing = drawmaint._facing(view)
    place = drawmaint.turn_between(d.get("facing") or [d["turn"]] + facing[1:], facing)
    if place is None:                           # the view shows another side of the part
        sub = drawmaint._by_name(view, d["sub"], d["pr"], d["keys"]) or None
    else:
        pr = drawmaint._after_turn(view, d["sub"], d["pr"], place) if place else d["pr"]
        sub = drawmaint.follow_name(view, d["sub"], pr, lost, d["keys"])
    return sub, place


def now_on(DA, view, d, s):
    """d, the edge that s is attached to, as it is now, None when it is gone."""
    if not d.get("pr"):
        return match(d, DA.edges(view))
    sub, place = sub_now(view, d, "SWDangleSymbol" in s.PropertiesList or getattr(s, "SWHiddenDangling", False))
    if sub is None:
        return None
    new = describe(view.getEdgeByIndex(int(sub[4:])), point_of(d))
    if new["kind"] != d["kind"]:
        return None
    if new["kind"] == "circle":
        new["ang"] = d["ang"]
    else:                                       # the same way along it, also when it is drawn the other way now
        a, b = (place(*d[end]) for end in "ab") if place else (d["a"], d["b"])
        u, v = ((b[0] - a[0], b[1] - a[1]), (new["b"][0] - new["a"][0], new["b"][1] - new["a"][1]))
        if u[0] * v[0] + u[1] * v[1] < 0:
            new["a"], new["b"] = new["b"], new["a"]
        new["t"] = d["t"]
    line = line_of(view, sub)
    line["keys"] = line["keys"] or d["keys"]
    new.update(line)
    return new


# --------------------------------------------------------------------------- the link
def link(s, DA, page, p, tip):
    """On a symbol just placed: the edge under its leader end (or under it), kept with it. True when linked."""
    from . import drawviews as DV
    pt = tip if tip is not None else p
    view = DV.any_view_at(page, pt, 3.0)
    if view is None:
        return False
    k = DV.view_scale(view) or 1.0
    g = DV.to_geometry(view, pt)
    hit = DA.edge_at(view, g, REACH_MM / k)
    if hit is None:
        return False
    d = describe(hit[1], g)
    d.update({"view": view.Name, "k": k})
    d.update(line_of(view, "Edge%d" % hit[0]))
    if LINK not in s.PropertiesList:
        s.addProperty("App::PropertyString", LINK, "FreeCAD", "the model edge the symbol is attached to")
        try:
            s.setPropertyStatus(LINK, "Hidden")
        except Exception as error:
            _fw_log("drawedgefollow hide", error)
    setattr(s, LINK, json.dumps(d))
    return True


def _shift(s, dx, dy):
    """The symbol moved on the sheet by (dx, dy), its leader point and kept settings with it."""
    s.X, s.Y = float(s.X) + dx, float(s.Y) + dy
    tip = getattr(s, "SWTip", None)
    if tip is not None and getattr(tip, "z", 0) >= 0:
        s.SWTip = App.Vector(tip.x + dx, tip.y + dy, 0)
    raw = getattr(s, "SWPMSettings", "") or ""
    if raw:
        try:
            data = json.loads(raw)
            if data.get("tip"):
                data["tip"] = [data["tip"][0] + dx, data["tip"][1] + dy]
            if data.get("at"):
                data["at"] = [data["at"][0] + dx, data["at"][1] + dy]
            data["jogs"] = [[j[0] + dx, j[1] + dy] for j in data.get("jogs") or []]
            s.SWPMSettings = json.dumps(data)
        except Exception as error:
            _fw_log("drawedgefollow settings", error)


def follow(DA, s):
    """s back on its edge. True when it moved."""
    from . import drawviews as DV
    d = link_of(s)
    view = s.Document.getObject(d.get("view", ""))
    if view is None or not d.get("kind"):
        return False
    nd = now_on(DA, view, d, s)
    if nd is None:
        return False
    k = DV.view_scale(view) or 1.0
    k0 = float(d.get("k", k))
    p0, p1 = point_of(d), point_of(nd)
    dx, dy = p1[0] * k - p0[0] * k0, p1[1] * k - p0[1] * k0
    nd.update({"view": view.Name, "k": k})
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        keep(s, d, nd)
        return False
    _shift(s, dx, dy)
    setattr(s, LINK, json.dumps(nd))
    return True


def keep(s, d, nd):
    """s has not moved; nd is its link d as it is now. (Only looking at a drawing doesn't change it.)"""
    if d != nd:
        setattr(s, LINK, json.dumps(nd))


def follow_all(DA, doc):
    """The sheet's refresh, after drawmaint has looked at the views' lines."""
    moved = []
    for s in doc.findObjects("TechDraw::DrawViewSymbol") if enabled() else ():
        try:
            d = link_of(s) if getattr(s, LINK, "") and getattr(s, "SWAnnotation", "") in KINDS else {}
            view = doc.getObject(d.get("view", ""))
            if view is None or not view.getVisibleEdges():
                continue
            if not d.get("pr"):
                _tell(DA, s, view, d)
            if follow(DA, s):
                moved.append(s)
        except Exception as error:
            _fw_log("drawedgefollow all", error)
    if moved:
        doc.recompute(moved)


def _tell(DA, s, view, d):
    """The link of a symbol attached before 0.5.5, with what is kept since, when its edge is still where it was."""
    p = point_of(d)
    for i, e in DA.edges(view):
        new = describe(e, p)
        if new["kind"] == d["kind"] and all(math.dist(new[q], d[q]) < 1e-3 for q in ("a", "b", "c") if q in d) \
                and abs(new.get("r", 0.0) - d.get("r", 0.0)) < 1e-3:
            _OLDER[s.Document.Name, s.Name] = (getattr(s, LINK), {**d, **line_of(view, "Edge%d" % i)})
            return


def store_at_save(doc):
    from . import savenote
    for (name, sname), (text, d) in list(_OLDER.items()):
        s = doc.getObject(sname) if name == doc.Name else None
        if s is not None and getattr(s, LINK, "") == text:
            savenote.note(s, LINK, json.dumps(d))


def _older(s):
    """Attached before 0.5.5, and not told yet: found by its place in the view, as then."""
    return LINK in getattr(s, "PropertiesList", ()) and getattr(s, "SWAnnotation", "") in KINDS and not link_of(s).get("pr")


class _Observer:
    """After a recompute: the linked symbols back on their edges. TechDraw may still be working out a view's lines
    then (it does that in the background), so a recomputed view is looked at again a few times after."""
    busy = False

    def slotDeletedDocument(self, doc):
        for k in [k for k in _OLDER if k[0] == doc.Name]:
            del _OLDER[k]

    def __init__(self, DA):
        self.DA = DA

    def slotRecomputedObject(self, obj):
        try:
            if not enabled() or obj.TypeId not in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem"):
                return
            if not any(LINK in getattr(o, "PropertiesList", ()) and obj.Name in (getattr(o, LINK, "") or "")
                       for o in obj.Document.Objects):
                return
            from PySide import QtCore
            key = (obj.Document.Name, obj.Name)
            QtCore.QTimer.singleShot(400, lambda: self.later(key, 6))
        except Exception as error:
            _fw_log("drawedgefollow view", error)

    def later(self, key, tries):
        try:
            doc = App.getDocument(key[0])
            moved = False
            for s in list(doc.Objects):
                if _older(s) and link_of(s).get("view") == key[1]:
                    moved = follow(self.DA, s) or moved
            if moved:
                doc.recompute()
            elif tries > 0:
                from PySide import QtCore
                QtCore.QTimer.singleShot(400, lambda: self.later(key, tries - 1))
        except Exception as error:
            _fw_log("drawedgefollow later", error)

    def slotRecomputedDocument(self, doc):
        if _Observer.busy or not enabled():
            return
        _Observer.busy = True
        try:
            for d in list(App.listDocuments().values()):
                hit = False
                for s in list(d.Objects):
                    if _older(s):
                        try:
                            hit = follow(self.DA, s) or hit
                        except Exception as error:
                            _fw_log("drawedgefollow follow", error)
                if hit:
                    d.recompute()
        except Exception as error:
            _fw_log("drawedgefollow observer", error)
        finally:
            _Observer.busy = False


_OBSERVER = []


def install(DA):
    if getattr(DA, "_fw_edge_follow", False):
        return
    for cls in (DA.SurfaceFinishPanel, DA.WeldSymbolPanel, DA.GeometricTolerancePanel):
        place0 = cls.place

        def place(self, p, tip, _place0=place0):
            s = _place0(self, p, tip)
            if s is not None and getattr(self, "editing", None) is None and enabled():
                try:
                    link(getattr(s, "_o", s), DA, self.page, p, tip)
                except Exception as error:
                    _fw_log("drawedgefollow link", error)
            return s
        cls.place = place
    DA._fw_edge_follow = True
    if not _OBSERVER:
        try:
            _OBSERVER.append(_Observer(DA))
            App.addDocumentObserver(_OBSERVER[0])
        except Exception as error:
            _fw_log("drawedgefollow observer add", error)
