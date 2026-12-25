# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: keeping a drawing up to date as SolidWorks does.
- Dangling dimensions: a dimension whose model edge or point is gone (or is no longer a circle for a diameter)
  is drawn in the dangling colour (olive) until it is attached again (Attach Dimensions, or the model coming
  back); checked from the sheet's 1 s tick.
- Detached drawing (Save As > Detached Drawing): a copy that opens without its models. Each view keeps a copy of
  its model's shape in the drawing file; Replace Model links a view to a model file again."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import contextlib
import os

import FreeCAD as App
import FreeCADGui as Gui

from . import breakkeep, drawballoonfollow, drawedgefollow, drawedgelooks, drawfacefollow, drawhatchfollow, drawlinefollow, drawnames, drawnothingleft, drawstay, drawunfold, savenote

DANGLING = (0.5, 0.5, 0.0)          # SolidWorks' dangling dimension colour (olive)
DETACHED_META = "FreeWorksDetached"


# --------------------------------------------------------------------------- dangling dimensions
def _ref_ok(dim, view, sub):
    try:
        if sub.startswith("Edge"):
            e = view.getEdgeByIndex(int(sub[4:]))
            if e is None:
                return False
            if dim.Type in ("Diameter", "Radius"):
                return type(e.Curve).__name__ == "Circle"
            return e.Length > 1e-9
        if sub.startswith("Vertex"):
            return view.getVertexByIndex(int(sub[6:])) is not None
    except Exception:
        return False
    return True


def _awaits_point(dim):
    from . import drawdimfollow
    return drawdimfollow.awaits_point(dim)


def is_dangling(dim):
    if getattr(dim, "SWLinearMissing", False) and getattr(dim, "SWLinearOf", ""):
        return True
    if _awaits_point(dim):
        return False
    refs = list(getattr(dim, "References2D", []) or [])
    if not refs:
        return False                    # a 3D (model) dimension or one still being made
    for view, subs in refs:
        if view is None:
            return True
        try:
            if not view.getVisibleEdges() and not view.getHiddenEdges():
                return False            # the view is not drawn yet: nothing to judge
        except Exception:
            return False
        for sub in (subs if isinstance(subs, (list, tuple)) else (subs,)):
            if sub and (not _ref_ok(dim, view, sub) or _on_lost_line(view, sub)):
                return True
    return False


def _on_lost_line(view, sub):
    """sub is a line of a center mark, or a centerline, that lost its hole: it stays where it was, and so would the value."""
    if not (getattr(view, "SWLostMarks", None) or getattr(view, "SWLostLines", None)):
        return False
    from . import cosmeticsafe, drawannot
    return cosmeticsafe.tag_of(view, sub) in drawannot.lost_lines(view)


# --------------------------------------------------------------------------- keeping dimensions on their geometry
# TechDraw names a view's edges and points by index, and the indices move when the model changes (a component
# suppressed, a feature added, hidden lines turned on): a dimension would then measure some other edge. SolidWorks
# keeps it on its own edge, or shows it dangling. Each reference keeps a print of its geometry; when the geometry
# at the index is no longer it, the same geometry is looked for elsewhere in the view and the dimension moved there.
def _steady(x):
    """x to 3 decimals, the same every time the view is drawn: a line at 0 came back as 0.0 or -0.0, and one at 4.7625
    (3/16 inch) as 4.762 or 4.763. Its print then looked like another line's, and the dimension went by its old number."""
    return round(x - 1e-7, 3) + 0.0


def _alike(now, pr, near=0.0011):
    """now is the print pr, also one that an older drawing kept with the rounding of then (up to 0.001 beside it)."""
    if now == pr:
        return True
    if not now or not pr or _kind(now) != _kind(pr) or abs(float(now.split("|")[1]) - float(pr.split("|")[1])) > 0.0011:
        return False
    import re
    a, b = ([float(n) for n in re.findall(r"-?[0-9.]+(?:e-?[0-9]+)?", text.split("|", 1)[1])] for text in (now, pr))
    swapped = b[:1] + b[3:5] + b[1:3] if len(b) == 5 else b         # a line's two ends
    return len(a) == len(b) and any(all(abs(x - y) < near for x, y in zip(a, c)) for c in (b, swapped))


def _print(view, sub, o=None):
    """1099: a print is in model terms: view coordinates plus where the view's centre is (o, see _origin), so a
    view that recentres (the plate 120 -> 160 moves its box centre) does not look like every edge moved."""
    if o is None:
        o = _origin(view)
    ox, oy = o
    try:
        if sub.startswith("Edge"):
            e = view.getEdgeByIndex(int(sub[4:]))
            if e is None:
                return None
            c = type(e.Curve).__name__
            a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
            if c == "Circle":
                k = (_steady(e.Curve.Center.x + ox), _steady(e.Curve.Center.y + oy), _steady(e.Curve.Radius))
            else:
                k = tuple(sorted([(_steady(a.x + ox), _steady(a.y + oy)), (_steady(b.x + ox), _steady(b.y + oy))]))
            return "%s|%s|%s" % (c, _steady(e.Length), k)
        if sub.startswith("Vertex"):
            v = view.getVertexByIndex(int(sub[6:]))
            if v is None:
                return None
            return "Vertex|%s|%s" % (_steady(v.Point.x + ox), _steady(v.Point.y + oy))
    except Exception:
        return None
    return None


# 1099: TechDraw draws a view centred on the box of what it shows, so when that box changes (a plate made longer)
# every edge of the view moves, and a print in view coordinates no longer matched: the Ø dimension of hole A took
# hole B, which now sat where A had been in the view. Prints add the view's centre in model terms. A view whose
# drawing is not yet redone (its edges computed in the background) keeps the centre it was drawn with.
_ORIG = {}          # (document, view) -> {"o": (x, y) the drawn edges are centred on, "g": what was drawn, "r": its _facing}


def _drawn_sig(view):
    try:
        es = list(view.getVisibleEdges() or []) + list(view.getHiddenEdges() or [])
    except Exception:
        return None
    if not es:
        return None
    try:
        xs, ys, sums = [], [], [0.0] * 6
        for e in es:
            bb = e.BoundBox
            xs += [bb.XMin, bb.XMax]
            ys += [bb.YMin, bb.YMax]
            x, y, size = (bb.XMin + bb.XMax) / 2, (bb.YMin + bb.YMax) / 2, bb.DiagonalLength
            for i, a in enumerate((x, y, size * x, size * y, size * size * x, size * size * y)):
                sums[i] += a            # (a part turned by half a turn has the same box, and its holes on the other side)
        return (len(es), round(min(xs), 3), round(max(xs), 3), round(min(ys), 3), round(max(ys), 3)), sums
    except Exception:
        return (len(es),), []


def _same_picture(a, b):
    """Two of _drawn_sig are the same but for rounding."""
    return a == b or a is not None and b is not None and a[0] == b[0] and len(a[1]) == len(b[1]) and \
        all(abs(x - y) < 1e-3 + 1e-6 * abs(x) for x, y in zip(a[1], b[1]))


def _rotation(view):
    """How far (degrees) the lines of view are turned: a detail view shows those of its parent view as they are turned there."""
    if view is None:
        return 0.0
    turn = float(getattr(view, "Rotation", 0.0) or 0.0)
    if view.TypeId == "TechDraw::DrawViewDetail" and view.BaseView is not None:
        turn += _rotation(view.BaseView)
    return round(turn, 6)


def _turn(x, y, degrees):
    import math
    r = math.radians(degrees)
    return (x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r)) if abs(degrees) > 1e-9 else (x, y)


def _own_middle(view):
    """FreeCAD 26.3 draws this view around another point than the middle of the model: a section around its SectionOrigin, a
    detail view around its circle. (An aligned section has a middle of its own, which it doesn't tell.)"""
    return tuple(map(int, App.Version()[:2])) >= (26, 3) and (
        view.TypeId in ("TechDraw::DrawViewSection", "TechDraw::DrawViewDetail")
        or view.TypeId == "TechDraw::DrawComplexSection" and view.ProjectionStrategy == "Offset")


_MIDDLES = {}       # (document, view's ID) -> (drawstay.CHANGED[0], the middle of its model)


def _drawn_middle(view):
    """The middle of what the view shows, as it is drawn around. Not view.getGeometricCenter(): on round shapes that is up to
    0.03 mm beside it, not always as far, and then every line of the view looked moved."""
    from . import drawviews
    try:
        return drawviews.placed_centre(view)
    except Exception:
        return view.getGeometricCenter()


def _model_middle(view, old=False):
    """_drawn_middle, once until something changes: 0.1 s for 50 balls. old: as before 0.5.5 (FreeCAD needs a second for
    that of a mirrored plate with 80 holes)."""
    work = view.getGeometricCenter if old else lambda: _drawn_middle(view)
    if not drawstay._OBSERVER:
        return work()                           # nobody counts the changes (drawmaint used without the window)
    key, now = (view.Document.Name, view.ID, old), drawstay.CHANGED[0]
    if key not in _MIDDLES or _MIDDLES[key][0] != now:
        _MIDDLES[key] = now, work()
    return _MIDDLES[key][1]


def _live_origin(view, of_model=False, old=False):
    """Where the middle of the drawn lines is in print terms (see _print). of_model: the middle of the model, which was
    taken for it in every view before 0.5.5. old: as it was worked out then."""
    try:
        own = not of_model and _own_middle(view)
        if own and view.TypeId == "TechDraw::DrawViewDetail":
            from . import drawdetailcircle
            (x, y), at = _live_origin(view.BaseView), drawdetailcircle.place(view)
            return _turn(x + at[0], y + at[1], float(view.Rotation))
        p = view.projectPoint(view.SectionOrigin if own else _model_middle(view, old), False)
        return _turn(p.x, p.y, float(getattr(view, "Rotation", 0) or 0))
    except Exception:
        return None


def _drawn_at_save(view):
    """Where the middle of view's lines is in print terms when these are still the ones of the last save (SEEN), else None. The part
    may have been changed since: until TechDraw has drawn it, its middle is a new one and the lines are the old ones."""
    import math
    seen = _unpacked(getattr(view, SEEN, ""), view)
    if not seen or not seen.edges:
        return None
    now = [_print(view, "Edge%d" % i, (0.0, 0.0)) or "" for i in range(len(seen.edges))]
    k = next((i for i, p in enumerate(now) if p), None)
    if k is None or not seen.edges[k]:
        return None
    middle = lambda p: [sum(c) / len(_ends(p)) for c in zip(*_ends(p))]
    o = [a - b for a, b in zip(middle(seen.edges[k]), middle(now[k]))]
    same = all(_alike(_to_model(p, o), q, 0.0035) if p else not q for p, q in zip(now, seen.edges))
    return tuple(o) if same and math.isfinite(sum(o)) else None


def _origin(view):
    try:
        key = (view.Document.Name, view.Name)
    except Exception:
        return (0.0, 0.0)
    pk = ("origin",) + key
    if _PASS.get("on") and pk in _PASS:
        return _PASS[pk]
    live = _live_origin(view)
    rec = _ORIG.get(key)
    if live is None:
        o = rec["o"] if rec else (0.0, 0.0)
    else:
        sig = _drawn_sig(view)
        rot = _facing(view)
        if rec is None and sig is not None:     # the first look since the drawing was opened
            o = _drawn_at_save(view)
            if o and (abs(live[0] - o[0]) > 0.005 or abs(live[1] - o[1]) > 0.005):
                rec = _ORIG[key] = {"o": o, "g": sig, "r": rot}
        moved = rec is not None and (abs(live[0] - rec["o"][0]) > 1e-6 or abs(live[1] - rec["o"][1]) > 1e-6)
        if moved and sig is not None and _same_picture(sig, rec["g"]) and (rot == rec["r"] or not _drawn_so(view)):
            o = rec["o"]                # the box changed but the view is not drawn again yet: as it was drawn
        else:                           # (a square turned by a quarter has the same box, and so has a mirrored part)
            o = live
            if rec is not None or sig is not None:              # (no lines yet since the drawing was opened: at the next look)
                _ORIG[key] = {"o": live, "g": sig, "r": rot}
    if _PASS.get("on"):
        _PASS[pk] = o
    return o


# 1099: prints in model terms are stored with a leading "@". Prints without it come from an older FreeWorks
# (view coordinates); they are read in model terms with the view centre at the first look of this session, and
# kept as read (_OLDPRINTS), not written back: opening and closing an older drawing does not make it modified.
# "@" was written up to 0.5.5's test builds, with the middle that getGeometricCenter() gives; "@@" is of the middle the
# view is drawn around.
_OLDPRINTS = {}     # (document, dimension) -> (stored prints, the same in model terms)


def _encoded(prints, names):
    """prints as they are stored, names: [(view, "Edge3")] they are of."""
    return [("@@" if v is not None else "@") + p if p else "" for (v, _s), p in zip(names, prints)]


def _of_the_model_before(view, now, was):
    """The part was changed and the view is not drawn again yet: was, FreeCAD's middle of its lines, is that of the model before,
    now that of the model as it is. Of one model they are a thousandth of its size apart at most."""
    import math
    sig = _drawn_sig(view)
    box = (sig or ((),))[0]
    size = math.hypot(box[2] - box[1], box[4] - box[3]) / max(float(view.Scale), 1e-6) if len(box) == 5 else 0.0
    return bool(size) and math.dist(now, was) > 0.002 + 0.0015 * size


def _from_old(view, sub, pr):
    """The print pr that an older drawing has of the edge sub, as it is made now. The middle of then was a little beside the
    drawn one (a thousandth of the view's size), and not as far once the model has changed: then it is the only line of the
    same size that is as near as that. And whether that line is in the view: it may not be drawn yet."""
    import math
    now, there = _live_origin(view), prints_now(view)
    if not now or not there:
        return pr, False
    was, then = _live_origin(view, True, True) or now, _live_origin(view, True) or now
    if not _own_middle(view) and _of_the_model_before(view, now, was):
        return pr, False                        # the lines are those of the save: as stored, until the view is drawn
    same = _to_model(pr, (now[0] - was[0], now[1] - was[1]))
    if there.name_of(same):
        return same, True                       # the model is as it was
    pr = _to_model(pr, (now[0] - then[0], now[1] - then[1]))
    box = ((_ORIG.get((view.Document.Name, view.Name)) or {}).get("g") or ((),))[0]
    near = 0.002 + 0.0015 * math.hypot(box[2] - box[1], box[4] - box[3]) if len(box) == 5 else 0.002
    here = _print(view, sub)
    if _alike(here, pr, near):
        return here, True
    alike = {q for q in there if _alike(q, pr, near)}
    return (alike.pop(), True) if len(alike) == 1 else (same, False)


def _decoded(dim, raw, names):
    own = [v is not None for v, _s in names] if len(raw) == len(names) else [False] * len(raw)
    if all(not p or p.startswith("@@" if o else "@") for p, o in zip(raw, own)):
        return [p.lstrip("@") for p in raw]
    try:
        key = (dim.Document.Name, dim.Name)
    except Exception:
        key = None
    got = _OLDPRINTS.get(key)
    if got is not None and got[0] == tuple(raw):
        return list(got[1])
    if len(raw) != len(names):
        return raw
    out = []
    for (v, sub), p, o in zip(names, raw, own):
        if p.startswith("@"):
            p, found = _from_old(v, sub, p[1:]) if o and p[1] != "@" else (p.lstrip("@"), True)
            out.append(p)
            if not found:
                key = None                      # looked for again at the next look
        elif p and v is not None:
            out.append(_to_model(p, _origin(v)))
        else:
            out.append(p)
    if key is not None:
        _OLDPRINTS[key] = (tuple(raw), tuple(out))
    return out


def _to_model(pr, o):
    """A print of an older FreeCAD (view coordinates) in model terms, taking the view centre as it is now."""
    try:
        import ast
        kind, length, rest = pr.split("|", 2)
        ox, oy = o
        if kind == "Vertex":
            return "Vertex|%s|%s" % (_steady(float(length) + ox), _steady(float(rest) + oy))
        k = ast.literal_eval(rest)
        if kind == "Circle":
            k = (_steady(k[0] + ox), _steady(k[1] + oy), k[2])
        else:
            k = tuple(sorted([(_steady(a + ox), _steady(b + oy)) for a, b in k]))
        return "%s|%s|%s" % (kind, length, k)
    except Exception:
        return pr


def _kind(pr):
    return pr.split("|")[0] if pr else ""



# 1096: an edge under a dimension's old index that was ALREADY in the view before the edit (under another
# index) is another edge (hole B's circle after hole A was deleted), not the picked edge changed by a model
# edit: the dimension goes dangling, as in SolidWorks. A changed edge (hole moved or bigger, plate longer) is
# new to the view and still counts as the same edge, as before. Each view keeps the prints of its edges as
# they were at the last look (cur) and at the look before it changed (prev). The last look before a save is kept in
# the file (SEEN): the part may be changed while the drawing is closed.
_VIEWS = {}         # (document, view) -> {"cur": frozenset of prints, "prev": frozenset or None, "opened": bool,
                    # "followed": the dimensions have followed the change from prev to cur}
SEEN = "SWSeenEdges"
_PASS = {}          # view key -> prints, while one dangling() pass runs (each view read once per pass)


class _Prints(frozenset):
    """The prints of a view's edges and points. edges, points: the same in the order of their numbers, without the center
    marks and other lines added to the view, which come last."""

    def __new__(cls, edges, points, own):
        out = super().__new__(cls, [p for p in edges + points if p])
        out.all, out.edges, out.points = (edges, points, own), edges[:own[0]], points[:own[1]]
        out.ranks, out.sought = None, {}
        return out

    def name_of(self, pr):
        """"Edge3" or "Vertex3" for the print pr, None when there is none."""
        if pr not in self.sought:
            kind, those = ("Vertex", self.all[1]) if _kind(pr) == "Vertex" else ("Edge", self.all[0])
            i = those.index(pr) if pr in self else next((i for i, p in enumerate(those) if _alike(p, pr)), None)
            self.sought[pr] = None if i is None else "%s%d" % (kind, i)
        return self.sought[pr]

    def by_role(self):
        """{role: edges}: the edges that look alike in all that an edit of sizes leaves alone, in the order of their numbers:
        whole circles, arcs, lines of one direction that end at the same sides of the view."""
        if self.ranks is None:
            rim = [e for p in self.edges if _kind(p) == "Line" for e in _ends(p)]
            for p in self.edges:
                if _role(p) == "circle":
                    (x, y), radius = _ends(p)[0], _size(p)
                    rim += [(x - radius, y - radius), (x + radius, y + radius)]
            box = [(min(c), max(c)) for c in zip(*rim)]
            self.ranks = {}
            for p in dict.fromkeys(self.edges):
                self.ranks.setdefault(_role(p, box), []).append(p)
        return self.ranks


def _role(pr, box=None):
    """See _Prints.by_role."""
    import math
    kind = _kind(pr)
    if kind == "Circle":
        return "circle" if abs(float(pr.split("|", 2)[1]) - 2 * math.pi * _size(pr)) < 0.01 else "arc"
    if kind != "Line" or box is None:
        return kind
    ends = _ends(pr)
    dx, dy = (b - a for a, b in zip(*ends))
    side = lambda x, low, high: -1 if x - low < 2e-3 else 1 if high - x < 2e-3 else 0
    return (abs(dx) > 2e-3, abs(dy) > 2e-3, dx * dy > 0) + tuple(side(c, *b) for end in ends for c, b in zip(end, box))


def _all_prints(view):
    o = _origin(view)
    found = []
    for kind, get in (("Edge", view.getEdgeByIndex), ("Vertex", view.getVertexByIndex)):
        out = []
        while len(out) < 100000:
            try:
                ok = get(len(out)) is not None
            except Exception:
                ok = False
            if not ok:
                break
            out.append(_print(view, "%s%d" % (kind, len(out)), o) or "")
        found.append(out)
    added = [sum(len(getattr(view, k, None) or []) for k in kinds) for kinds in (("CosmeticEdges", "CenterLines"), ("CosmeticVertexes",))]
    return _Prints(*found, [max(0, len(f) - n) for f, n in zip(found, added)])


def _packed(prints):
    import base64
    import zlib
    edges, points, own = prints.all
    lines = ["%d %d %d 2" % (len(edges), *own)] + edges + points        # 2: of the drawn middle, see _OLDPRINTS
    return base64.b64encode(zlib.compress("\n".join(lines).encode(), 6)).decode()


def _unpacked(text, view):
    """The prints of view that _packed made text of, None when there are none."""
    import base64
    import zlib
    try:
        if not text:
            return None
        first, *lines = zlib.decompressobj().decompress(base64.b64decode(text), 1 << 26).decode().split("\n")
        n, *own = (int(x) for x in first.split())
        was, now = (_live_origin(view, True, True), _live_origin(view)) if len(own) < 3 and not _own_middle(view) else (None, None)
        if was and now and not _of_the_model_before(view, now, was):
            lines = [_to_model(p, (now[0] - was[0], now[1] - was[1])) if p else p for p in lines]
        return _Prints(lines[:n], lines[n:], own[:2])
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_unpacked", _fw_err)
        return None


def store_seen_at_save(doc):
    """The edges of each view with dimensions as its dimensions know them, into the file."""
    for (dn, name), rec in list(_VIEWS.items()):
        view = doc.getObject(name) if dn == doc.Name else None
        if view is None:
            continue
        try:
            text = _packed(rec["cur"] if rec["followed"] or rec["prev"] is None else rec["prev"])
            if SEEN not in view.PropertiesList:
                view.addProperty("App::PropertyString", SEEN, "FreeCAD", "the edges at the last look before the save")
                view.setPropertyStatus(SEEN, ["Hidden"])
            if getattr(view, SEEN) != text:
                savenote.note(view, SEEN, text)
        except Exception as _fw_err:
            _fw_log("drawmaint.py:store_seen", _fw_err)


def _looked(view):
    """The view's record in _VIEWS, brought up to date. None while the view has no lines."""
    try:
        key = (view.Document.Name, view.Name)
    except Exception:
        return None
    now = _PASS.get(key)
    if now is None:
        now = _all_prints(view)
        if _PASS.get("on"):
            _PASS[key] = now
    if not now:
        return None
    rec = _VIEWS.get(key)
    if rec is None:
        rec = _VIEWS[key] = {"cur": now, "prev": _unpacked(getattr(view, SEEN, ""), view), "opened": True, "followed": False}
    if rec["cur"] != now:
        if rec["followed"] or rec["prev"] is None:
            rec.update(prev=rec["cur"], opened=False, followed=False)
            rec.pop("told", None)
            rec.pop("since", None)
        rec["cur"] = now
    if rec["cur"].all != now.all:
        rec["cur"] = now                        # the same lines with other numbers
    return rec


def _before(view):
    """The view's prints before its last change (first look since opening: at the save), or None when not known."""
    rec = _looked(view)
    return rec["prev"] if rec else None


def not_the_model(view):
    """view shows other lines now, though its model is the same (a break): a line that is hidden is gone, and the one that has
    its number now is not that line, changed by an edit."""
    rec = _looked(view)
    if rec:
        rec["prev"] = rec["cur"]


def prints_now(view):
    """The view's prints as they are now, None while it has no lines."""
    rec = _looked(view)
    return rec["cur"] if rec else None


def _numbers_hold(view, sub):
    """The last change of the model left the view's edges (its points, for a point's sub) their numbers: as many as before, of
    the same kinds, and each one that did not change has the number it had. Then an edge that did change is known by it."""
    prev = _before(view)
    if prev is None:
        return True                             # not known: a file of an older FreeWorks
    cur = _VIEWS[view.Document.Name, view.Name]["cur"]
    was, now = (p.points if sub.startswith("Vertex") else p.edges for p in (prev, cur))
    return len(was) == len(now) and all(p == q or _kind(p) == _kind(q) and p not in cur and q not in prev for p, q in zip(was, now))


def _just_opened(view):
    """No change of the view was seen yet since its drawing was opened."""
    _before(view)
    return _VIEWS.get((view.Document.Name, view.Name), {}).get("opened", True)


def _shown_lost(dim):
    """dim is drawn as a dangling dimension."""
    return "SWDangleColor" in dim.PropertiesList or getattr(dim, "SWHiddenDangling", False) or (
        getattr(dim, "SWFrozen", False) and not getattr(dim, breakkeep.OWN, False))


def on_its_line(dim):
    """dim isn't lost, and its references are the lines that it was last found on: not another line that got the number of one of
    them in a rebuild, which dangling() has yet to look at."""
    if _shown_lost(dim):
        return False
    names = [(view, sub) for view, subs in dim.References2D or []
             for sub in (subs if isinstance(subs, (list, tuple)) else (subs,))]
    old = _decoded(dim, list(getattr(dim, "SWRefPrints", None) or []), names)
    return len(old) != len(names) or all(not pr or view is None or _alike(_print(view, sub), pr)
                                         for (view, sub), pr in zip(names, old))


def _gone_before(view, pr):
    """The edge with print pr was not in the view any more at the look before its last change (or that is not known): what
    has its number now is another one, however that one was changed since."""
    prev = _before(view)
    return prev is None or pr not in prev and not any(_alike(q, pr) for q in prev)


def _new_and_lost(view, kind):
    """The prints of that kind that came to the view with its last change, and the ones that went."""
    prev, now = _before(view) or frozenset(), _VIEWS.get((view.Document.Name, view.Name), {}).get("cur", frozenset())
    return [p for p in now - prev if _kind(p) == kind], [p for p in prev - now if _kind(p) == kind]


def _two_minds(view, pr, now):
    """now, a line told by its number or by its rank to be the one with print pr, has another length and lies elsewhere, while a new
    line just like pr lies elsewhere too (a block got lower than the plate behind it: the plate's edge came in sight, with the
    rank of the block's). Either can be it."""
    if _kind(pr) != "Line" or _kind(now) != "Line" or abs(_size(now) - _size(pr)) <= 2e-3 or _before(view) is None or _in_place(pr, now):
        return False
    return _moved_edge(view, pr) is not None


def _same_edited(view, sub, pr, now, gone):
    """now, the print under the number of the edge with print pr, is that edge after an edit of the model. gone: it was lost
    before the edit, then it comes back only where it was (a hole unsuppressed with another size)."""
    if _kind(now) != _kind(pr) or _seen_before(view, now, pr) or _two_minds(view, pr, now):
        return False
    if gone:
        new, lost = _new_and_lost(view, _kind(pr))
        return len(new) > len(lost) and _in_place(pr, now)
    if _before(view) is None:                   # not known what the view had: a line of another direction is another one
        return _in_place(pr, now) or _kind(pr) != "Line" or _parallel(pr, now)
    return _in_place(pr, now) or _numbers_hold(view, sub) or _twin(view, pr) == now


def _part_hidden(view, sub, pr, keys=()):
    """The line that sub is now is only a piece of the edge with print pr: the part has that edge as before, and something has
    come in front of it. The length of the piece is not the edge's. An edge with a name (keys, see _by_name) was all in sight
    when its dimension was made: it may have got another length as well."""
    now = _print(view, sub) if sub and _kind(pr) == "Line" else None
    if keys and now and not _alike(now, pr) and _kind(now) == "Line":
        return drawnames.goes_on(view, now)
    if not now or _alike(now, pr) or _kind(now) != "Line" or _size(now) > _size(pr) - 2e-3 or _shared(pr, now) < _size(now) - 6e-3:
        return False
    return drawnames.still_there(view, pr) and drawnames.goes_on(view, now)


def _twin(view, pr):
    """The print that the edge with print pr has now, told by its rank among the edges like it (_Prints.by_role), when none of
    these came or went. By number and by place it must be the same one."""
    prev, cur = _before(view), _VIEWS[view.Document.Name, view.Name]["cur"]
    pr = pr if pr in prev else next((q for q in prev if _alike(q, pr)), None)
    role, was = next(((k, v) for k, v in prev.by_role().items() if pr in v), (None, []))
    now = cur.by_role().get(role, [])
    if not was or len(was) != len(now) or not all(p == q or p not in cur and q not in prev for p, q in zip(was, now)):
        return None
    got = now[was.index(pr)]

    def place(p):
        (ax, ay), (bx, by) = (_ends(p) * 2)[:2]
        return (ay, ax, by, bx) if abs(ay - by) < 2e-3 else (ax, ay, bx, by, _size(p))
    return got if sorted(was, key=place).index(pr) == sorted(now, key=place).index(got) else None


def _moved_edge(view, pr):
    """1096: the edge that is new since the edit (not there before) and has the kind and size of the one with print pr: that one
    moved (a hole moved 10 mm; the hole next to it took its number). Of several the nearest, when it is nearer than half the
    way to any other of them, before or after the edit. None when there is none, or it can't be told. An edge that lies where
    another one was that is gone too is that one with a new size."""
    import math
    kind = _kind(pr)
    if kind == "Vertex":
        return None                             # a point has no size to tell it by
    new, lost = _new_and_lost(view, kind)
    others = [q for q in lost if not _alike(q, pr)]
    alike = [p for p in new if abs(_size(p) - _size(pr)) < 0.0011 and not any(_in_place(q, p) for q in others)
             and (kind != "Line" or _parallel(pr, p))]
    if len(alike) < 2 or kind != "Line":
        return alike[0] if len(alike) == 1 and not (kind == "Line" and _another_way(view, pr, alike[0], new, lost)) else None
    far = lambda p: max(math.dist(a, b) for a, b in zip(_ends(pr), _ends(p)))
    near, second = sorted(alike, key=far)[:2]
    rest = [far(q) for q in others if abs(_size(q) - _size(pr)) < 0.0011 and _parallel(pr, q)]
    return near if 2 * far(near) < min([far(second)] + rest) else None


def _another_way(view, pr, far, new, lost):
    """The line with print pr may as well have a new size where it is, and far, the only new line with the old size, be another
    one: a new line lies on it, and nothing else that was there went the way to far. (A plate gets higher and a notch at the same
    time: its lower edge gets shorter, and only the upper one is as long as it was.)"""
    import math
    a, b = _ends(pr)
    size = math.dist(a, b)
    u = (b[0] - a[0]) / size, (b[1] - a[1]) / size
    at = lambda p: ((p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1], (p[0] - a[0]) * u[1] - (p[1] - a[1]) * u[0])
    beside = lambda p: abs(at(_ends(p)[0])[1])
    along = lambda p: min(size, max(at(q)[0] for q in _ends(p))) - max(0.0, min(at(q)[0] for q in _ends(p)))
    if beside(far) < 2e-3 or not any(p != far and _parallel(pr, p) and beside(p) < 2e-3 and along(p) > size / 2 for p in new):
        return False
    x, y = min(((p[0] - a[0], p[1] - a[1]) for p in _ends(far)), key=lambda s: math.hypot(*s))
    near = lambda p, q: all(min(math.dist((s[0] + x, s[1] + y), t) for t in _ends(q)) < 2e-3 for s in _ends(p))
    for before, after in ((lost, new), _new_and_lost(view, "Circle")[::-1]):
        if any(q != pr and p != far and abs(_size(p) - _size(q)) < 2e-3 and near(q, p) for q in before for p in after):
            return False
    return True


def _changed_edge(view, pr, sub):
    """The name of the edge that the one with print pr is now, told by its rank or by its size."""
    if not pr or _before(view) is None:
        return None
    now = _twin(view, pr)
    if _two_minds(view, pr, now) or _numbers_hold(view, sub) and _two_minds(view, pr, _print(view, sub)):
        return None
    now = now or _moved_edge(view, pr)
    return _find(view, now, sub) if now else None


def _followed(dim, names):
    """dim is on its lines as its views show them now: a line of another place is not looked for again before the next change."""
    for view in {id(v): v for v, _s in names if v is not None}.values():
        rec = _looked(view)
        if rec:
            rec.setdefault("told", {})[dim.Name] = rec["cur"]


def _since_its_look(dim, names):
    """[(key in _VIEWS, a record for it)] of the views of dim that changed once more after it had followed: its center marks came to
    their places a moment after the part did, and other dimensions still waited for these. What the lines were before counts
    from the last look at dim then, or it goes along with the part a second time."""
    out = []
    for view in {id(v): v for v, _s in names if v is not None}.values():
        rec = _looked(view)
        base = rec.get("told", {}).get(dim.Name) if rec else None
        if base is not None and base is not rec["cur"] and base is not rec["prev"]:
            mine = rec.get("since", {}).get(id(base))
            if mine is None or mine["cur"] is not rec["cur"]:
                mine = {"cur": rec["cur"], "prev": base, "opened": False, "followed": False, "told": rec["told"]}
                rec.setdefault("since", {})[id(base)] = mine
            out.append(((view.Document.Name, view.Name), mine))
    return out


def _moved_along(dim, view, pr):
    """The print that a line has now, when its part was moved as a whole and another line of the part, just like it, came to its
    old place: a hole of a row, moved by the distance between two holes. "" when that row was changed as well and it can't be
    told which one is its own. None when nothing like that happened."""
    ways, rec = _ways(view) or _outline_way(view), _looked(view)
    if ways is None or rec.get("told", {}).get(dim.Name) is rec["cur"]:
        return None
    found = {_with_its_row(view, ways, pr, i) for i in range(len(ways[0]))} - {None}
    told = found - {False}
    return (told.pop() if len(told) == 1 else "") if found else None


def _by_outline(dim, view, pr):
    """The print that a line or point of a solid without a history has now, told by how the lines hang together (drawoutline.py).
    None when that can't tell, or when dim went along with this change already."""
    from . import drawoutline
    rec = _looked(view)
    if not rec or rec.get("told", {}).get(dim.Name) is rec["cur"]:
        return None
    return drawoutline.now_at(rec, pr)


def _with_its_row(view, ways, pr, i):
    """Where a line of a row (holes at one distance, the like sides of slots) is now, when a part went the way number i, and that
    is just the distance in the row. None when the row is where it was (something else went that way, another part of the view)
    or there is no row. "" when this line is not there any more, False when nothing of that can be told."""
    rec = _looked(view)
    if rec.get("rows", (None,))[0] is not ways:
        rec["rows"] = ways, _by_place(rec["prev"]), _by_place(rec["cur"]), {}
    _w, before, now, steps = rec["rows"]
    (dx, dy), line = ways[0][i], _at_place(before, pr)
    if line is None or max(abs(dx), abs(dy)) < 0.01:
        return None
    if (line, i) not in steps:
        _row_went(view, before, now, line, (dx, dy), i, steps)
    n = steps[line, i]
    return False if n is None else _at_place(now, _to_model(line, (n * dx, n * dy))) or "" if n else None


def _row_went(view, before, now, line, way, i, steps):
    """steps[line, i] for the line and all others of its row: how many places the row went on, told by how many of its lines are
    there then. 0: it stayed, None: that can't be told."""
    at = lambda n: _to_model(line, (n * way[0], n * way[1]))
    first = last = 0
    while first > -1000 and _at_place(before, at(first - 1)):
        first -= 1
    while last < 1000 and _at_place(before, at(last + 1)):
        last += 1
    size, there = last - first + 1, [bool(_at_place(now, at(n))) for n in range(first, last + 3)]
    found = [sum(there[k:k + size]) for k in range(3)]
    most = max(found)
    best = [k for k in range(3) if found[k] == most]
    if size == 1:
        step = 0
    elif most < max(2, 0.6 * size):
        step = None
    elif len(best) == 1:
        step = best[0]
    else:                                       # a line of it came or went as well: with one part in the view, that one moved
        step = 1 if 1 in best and _one_went(view, way) else None
    for n in range(first, last + 1):
        steps[_at_place(before, at(n)), i] = step


def _one_went(view, way):
    """The view shows one part, and its outline went that way."""
    import Part
    from . import drawviews
    whole = _outline_way(view)
    try:
        return whole is not None and max(abs(a - b) for a, b in zip(whole[0][0], way)) < 4e-3 and \
            sum(len(Part.getShape(o).Solids) for o in drawviews.source_shapes(view)) == 1
    except Exception as error:
        _fw_log("drawmaint.py:_one_went", error)
        return False


def _outline_way(view):
    """As _ways, when the lines went no common way (a plate of holes, their distance changed as well): the way of the outline of
    all that the view shows, when that one went as a whole."""
    rec = _looked(view)
    if not rec or rec["prev"] is None or rec["prev"] == rec["cur"]:
        return None
    if rec.get("outline", (None,))[0] is not rec["cur"]:
        (ax, ay, bx, by), (cx, cy, dx, dy) = _outline(rec["prev"]), _outline(rec["cur"])
        whole = abs((cx - ax) - (dx - bx)) < 4e-3 and abs((cy - ay) - (dy - by)) < 4e-3
        rec["outline"] = rec["cur"], ([(cx - ax, cy - ay)],) if whole else None
    return rec["outline"][1]


def _outline(prints):
    xs, ys = [0.0], [0.0]
    for p in prints:
        if _kind(p) != "Vertex":
            r = _size(p) if _role(p) == "circle" else 0
            for x, y in _ends(p):
                xs += [x - r, x + r]
                ys += [y - r, y + r]
    return (min(xs[1:] or xs), min(ys[1:] or ys), max(xs[1:] or xs), max(ys[1:] or ys))


def _middle(pr):
    ends = _ends(pr)
    return tuple(round(sum(c) / len(ends) * 100) for c in zip(*ends))


def _by_place(prints):
    """{(kind, x, y): the prints that have their middle there}, for _at_place."""
    found = {}
    for p in prints:
        found.setdefault((_kind(p),) + _middle(p), []).append(p)
    return found


def _at_place(those, pr):
    """The one of those (_by_place) that is the print pr, None when there is none."""
    kind, (x, y) = _kind(pr), _middle(pr)
    return next((p for a in (x, x - 1, x + 1) for b in (y, y - 1, y + 1) for p in those.get((kind, a, b), ()) if _alike(p, pr, 4e-3)), None)


_PUT_AWAY = {}      # {(document, dimension, index of the reference): (its print, the part's edges in the view when it was last right)}


def _put_away(dim, i, view, pr):
    """The print to keep for a line whose place another one has taken now: at no place that the view shows, so that this other
    one is never taken for it. _brought_back gives the right one again when the edit is undone."""
    _PUT_AWAY[dim.Document.Name, dim.Name, i] = pr, frozenset(_looked(view)["prev"].edges)
    return _to_model(pr, (1e6, 1e6))


def _brought_back(dim, i, view, pr):
    """The print that was put away, when the view shows again just what it showed then. Else None."""
    was = _PUT_AWAY.get((dim.Document.Name, dim.Name, i)) if pr and view is not None else None
    if was is None or not _alike(_to_model(was[0], (1e6, 1e6)), pr):
        return None
    rec = _looked(view)
    if not rec or was[1] != frozenset(rec["cur"].edges):
        return None
    del _PUT_AWAY[dim.Document.Name, dim.Name, i]
    return was[0]


def _moved_whole(view, pr):
    """The print that the line or point with print pr has now, when the part it belongs to was moved as a whole (and changed
    too). "" when it is not there any more, None when nothing was moved."""
    found = _ways(view)
    if found is None or not any(_alike(q, pr) for q in _looked(view)["prev"]):
        return None
    ways, lost, new, rest = found
    cur = _looked(view)["cur"]
    at = lambda those, way, n: next((q for q in those if _alike(q, _to_model(pr, (n * way[0], n * way[1])), 4e-3)), None)
    in_row = None
    for i, way in enumerate(ways):
        there = at(new, way, 1) or _with_its_row(view, found, pr, i)
        if there:
            return there
        if there is not None:
            in_row = ""
            break
    # it was changed as well: longer, another radius
    there = {p for way in ways + [(0, 0)] for p in rest if _in_place(_to_model(pr, way), p)}
    if there:
        return there.pop() if len(there) == 1 else ""
    if _kind(pr) == "Vertex" or in_row == "":
        return ""
    # or it went a way of its own, a hole or the side of a part that got wider: the only one like it that is left, before and now
    like = lambda those: [p for p in those if _kind(p) == _kind(pr) and abs(_size(p) - _size(pr)) < 0.0011 and (_kind(p) != "Line" or _parallel(pr, p))]
    here = like(rest)
    if len(here) != 1 or len(like(lost)) != 1 or _kind(pr) == "Line" and not any(_beside(_to_model(pr, way), here[0]) for way in ways + [(0, 0)]):
        return ""
    return here[0]


def _beside(pr, now):
    """now is the line pr, moved square to itself."""
    ((ax, ay), (bx, by)), ((cx, cy), (dx, dy)) = _ends(pr), _ends(now)
    if (bx - ax) * (dx - cx) + (by - ay) * (dy - cy) < 0:
        (cx, cy), (dx, dy) = (dx, dy), (cx, cy)
    return abs((cx - ax) * (bx - ax) + (cy - ay) * (by - ay)) <= 4e-3 * _size(pr)


def _ways(view):
    """([(dx, dy)], the lines that went, the prints that came, those of them that no way explains): the ways that the parts of
    the view, or the two ends of a part that got longer, were moved in its last change. The first one is that of most lines.
    None when the lines went no common way."""
    rec = _looked(view)
    if not rec or rec["prev"] is None or rec["prev"] == rec["cur"]:
        return None
    if rec.get("way", (None,))[0] is not rec["cur"]:
        rec["way"] = rec["cur"], _find_ways(rec["prev"], rec["cur"])
    return rec["way"][1]


def _find_ways(prev, cur):
    lost, new = [p for p in prev if p not in cur], [p for p in cur if p not in prev]
    stayed = [p for p in prev if p in cur and _kind(p) != "Vertex"]
    left, rest, ways = lost, new, []
    while len(ways) < 6:
        way = _find_way(left, rest, ways, stayed)
        if way is None:
            break
        ways.append(way[0])
        left, rest = ([p for p in those if p not in gone] for those, gone in ((left, way[1]), (rest, way[2])))
    return (ways, left, new, rest) if ways else None


def _is_outline(lines, others):
    """lines hold a rectangle, the outline of a plate, with some of others in it."""
    sides = [_ends(p) for p in lines if _kind(p) == "Line"]
    if len(sides) < 4:
        return False
    x0, y0, x1, y1 = _outline([p for p in lines if _kind(p) == "Line"])
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    near = lambda p, q: abs(p[0] - q[0]) < 4e-3 and abs(p[1] - q[1]) < 4e-3
    if not all(any(near(a, e[0]) and near(b, e[1]) or near(a, e[1]) and near(b, e[0]) for e in sides)
               for a, b in zip(corners, corners[1:] + corners[:1])):
        return False
    return any(all(x0 + 4e-3 < x < x1 - 4e-3 and y0 + 4e-3 < y < y1 - 4e-3 for x, y in _ends(p)) for p in others)


def _find_way(lost, new, others, stayed=()):
    """((dx, dy), the lines that went that way, what they are now): most of the lines of lost are in new at that distance. With
    others found before, a part of the lines is enough. stayed: the lines that are where they were."""
    alike, seen, near = {}, [], {}              # seen: [[dx, dy, {line that went: what it is now}, {sizes of them}]]
    for i, those in enumerate((lost, new)):
        for p in those:
            if _kind(p) != "Vertex":
                alike.setdefault((_kind(p), round(_size(p), 2)), ([], []))[i].append(p)
    for size, (gone, came) in alike.items():
        if len(gone) * len(came) > 4000:        # a row of 60 holes tells no more than the other lines do
            continue
        ends = {p: _ends(p) for p in gone + came}
        for p in gone:
            for q in came:
                far = [(y[0] - x[0], y[1] - x[1]) for x, y in zip(ends[p], ends[q])]
                dx, dy = far[0]
                if any(abs(x - dx) > 3e-3 or abs(y - dy) > 3e-3 for x, y in far):
                    continue                    # another direction
                i, j = round(dx * 100), round(dy * 100)
                way = next((w for a in (i, i - 1, i + 1) for b in (j, j - 1, j + 1) for w in near.get((a, b), ())
                            if abs(w[0] - dx) < 4e-3 and abs(w[1] - dy) < 4e-3), None)
                if way is None:
                    way = [dx, dy, {}, set()]
                    seen.append(way)
                    near.setdefault((i, j), []).append(way)
                way[2].setdefault(p, q)
                way[3].add(size)
    seen.sort(key=lambda w: -len(w[2]))
    # a plate moved by the distance between its holes: few of its lines are at a new place, and most holes seem to have stayed
    plates = [w for w in seen[:40] if _is_outline(w[2], stayed)]
    if len(plates) == 1:
        return tuple(plates[0][:2]), set(plates[0][2]), set(plates[0][2].values())
    # holes of a row whose pitch was changed can come to the places of others: they are all of a few sizes
    if not seen or not others and len(seen[0][2]) < 0.6 * sum(len(gone) for gone, _came in alike.values()) or \
            len(seen[0][3]) < (2 if others else 3) or len(seen) > 1 and len(seen[0][2]) < 2 * len(seen[1][2]):
        return None
    return tuple(seen[0][:2]), set(seen[0][2]), set(seen[0][2].values())


def _in_place(pr, now):
    """(F12 L2) First look at a view since the drawing opened (no earlier edges to compare with), on an edge of a
    pattern copy (_on_copy): the part may have been edited while the drawing was closed, and the edge under the
    dimension's index may be another copy's (copies are numbered: a removed copy's number goes to the next one).
    Only a change in place is taken as the same edge edited: a circle or arc with the same centre (another
    radius), a line on the same carrier (made longer or shorter). Anything else goes dangling (visible; the user
    picks again) instead of measuring another copy. (L2 r2) Edges that are not on a pattern copy keep the 1099
    rule: a plate made wider or longer while the drawing was closed is followed as before."""
    try:
        kind = _kind(pr)
        if kind != _kind(now):
            return False
        import ast
        a = ast.literal_eval(pr.split("|", 2)[2])     # tuples of numbers (a print is read from the drawing file)
        b = ast.literal_eval(now.split("|", 2)[2])
        if kind == "Circle":
            return abs(a[0] - b[0]) <= 2e-3 and abs(a[1] - b[1]) <= 2e-3
        if kind == "Vertex":
            return False
        (ax, ay), (bx, by) = a
        (cx, cy), (dx, dy) = b
        ux, uy = bx - ax, by - ay
        n = (ux * ux + uy * uy) ** 0.5
        if n < 1e-9:
            return False
        ux, uy = ux / n, uy / n
        # both ends of the new edge on the old edge's line, and the same direction
        off = max(abs((cx - ax) * uy - (cy - ay) * ux), abs((dx - ax) * uy - (dy - ay) * ux))
        # and the two overlap along the carrier (a copy further along the same line is another edge)
        t0, t1 = sorted(((cx - ax) * ux + (cy - ay) * uy, (dx - ax) * ux + (dy - ay) * uy))
        return kind == "Line" and off <= 2e-3 and t1 >= -2e-3 and t0 <= n + 2e-3
    except Exception:
        return False


def _model_xy(view, p):
    """A model point in print terms (see _print/_live_origin): the view's projection, turned with the view."""
    q = view.projectPoint(p, False)
    return _turn(q.x, q.y, _rotation(view))


def _on_copy(view, sub, now):
    """(F12 L2 r2) True when the model element behind the view's edge (or point) sub, as it is now, is on a pattern
    copy (persistrefs.copy_info: its family has 2 or more members; r3: with the source as owner, so copies are
    also seen after a later feature, in the pattern features' own shapes). Found by projecting the source shapes' elements of the same kind onto the view and matching the print now (circle centre and radius, line ends,
    point). Unknown (no match, no element map): False, the 1099 rule stands."""
    try:
        import ast
        from . import drawviews, persistrefs
        kind = _kind(now)
        k = ast.literal_eval(now.split("|", 2)[2]) if kind != "Vertex" else tuple(float(x) for x in now.split("|")[1:3])
        tol = 2e-3
        for owner in drawviews.source_shapes(view):
            try:
                shape = owner.Shape
            except Exception:
                continue
            if shape is None or shape.isNull():
                continue
            cache = {}
            if kind == "Vertex":
                for i, w in enumerate(shape.Vertexes, 1):
                    x, y = _model_xy(view, w.Point)
                    if abs(x - k[0]) <= tol and abs(y - k[1]) <= tol and \
                            persistrefs.copy_info(shape, "Vertex%d" % i, cache, owner) is not None:
                        return True
                continue
            for i, e in enumerate(shape.Edges, 1):
                if e.Degenerated:       # the pole of a ball-shaped corner: no length and no curve
                    continue
                c = type(e.Curve).__name__
                if kind == "Circle":
                    if c != "Circle" or abs(e.Curve.Radius - k[2]) > tol:
                        continue
                    x, y = _model_xy(view, e.Curve.Center)
                    hit = abs(x - k[0]) <= tol and abs(y - k[1]) <= tol
                else:
                    if len(e.Vertexes) < 2:
                        continue
                    ends = sorted([_model_xy(view, e.Vertexes[0].Point), _model_xy(view, e.Vertexes[-1].Point)])
                    hit = all(abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol for a, b in zip(ends, k))
                if hit and persistrefs.copy_info(shape, "Edge%d" % i, cache, owner) is not None:
                    return True
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_on_copy", _fw_err)
    return False


# (0.5.5, limits 1 and 2) A dimension on a pattern copy keeps that copy, as in SOLIDWORKS: the copy's numbers in its
# pattern (persistrefs.copy_digits) are saved with the dimension (SWRefCopies, so also across a closed drawing);
# when a count changes, the dimension goes to the same copy's edge, or dangles when that copy is gone.
COPIES = "SWRefCopies"


def _copies_pass(view):
    from . import drawviewbodies
    return _PASS.setdefault(("copies",) + drawviewbodies.holders(view), {}) if _PASS.get("on") else {}


def _copy_rec(view, sub, pr):
    """The saved form of what the reference is in the model when it is on a pattern copy (drawcopyrefs.record), or "" """
    try:
        from . import drawcopyrefs
        return drawcopyrefs.record(view, sub, pr, _copies_pass(view)) if pr else ""
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_copy_rec", _fw_err)
        return ""


def _copy_follow(view, sub, pr, text):
    """(0.5.5) The view's edge (or point) of the same pattern copy after a change of the model: its sub name, "gone",
    "wait", or None (nothing changed, or not known: the older rules decide)."""
    try:
        from . import drawcopyrefs
        return drawcopyrefs.follow(view, sub, pr, text, _copies_pass(view))
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_copy_follow", _fw_err)
        return None


_CREC = {}      # (document, dimension) -> records not yet in the file (written at save: no "modified" on open)


def _copies_of(dim):
    if COPIES in dim.PropertiesList:
        return list(getattr(dim, COPIES) or [])
    return list(_CREC.get((dim.Document.Name, dim.Name), []))


def _store_copies(dim, recs, write=False):
    if COPIES not in dim.PropertiesList and not write:
        _CREC[(dim.Document.Name, dim.Name)] = list(recs)
        return
    if COPIES not in dim.PropertiesList:
        if not any(recs):
            return
        dim.addProperty("App::PropertyStringList", COPIES, "FreeCAD", "the pattern copy each reference is on")
        dim.setPropertyStatus(COPIES, "Hidden")
    if list(getattr(dim, COPIES)) != list(recs):
        setattr(dim, COPIES, list(recs))


def store_copies_at_save(doc):
    """(0.5.5) Saving a drawing: the copy records of its dimensions go into the file (limit 2: a pattern changed
    while the drawing is closed)."""
    for (dn, name), recs in list(_CREC.items()):
        if dn != doc.Name:
            continue
        dim = doc.getObject(name)
        if dim is not None and any(recs):
            try:
                _store_copies(dim, recs, write=True)
            except Exception as _fw_err:
                _fw_log("drawmaint.py:store_copies", _fw_err)
        _CREC.pop((dn, name), None)


def follow_on():
    try:
        from . import persistrefs
        return persistrefs.follow_on()
    except Exception:
        return False


def _was_copy_size(view, pr):
    """(F12 r8, K1; review prototype _was_copy_size) First look after open: could the SAVED print have been on a pattern copy? True when the print's
    kind and size (circle radius, line length) is that of an element of what a pattern feature in the view's
    sources repeats (its Originals' added/removed tool shapes). The old copy may be gone (3 -> 1 leaves no copy
    to see), and an element of another feature can have taken its number: then the dimension dangles instead of
    following it. A same-size element that is not patterned and moved while the drawing was closed dangles too
    (visible; the user picks again)."""
    try:
        kind = _kind(pr)
        if kind not in ("Circle", "Line"):
            return False
        import ast
        k = ast.literal_eval(pr.split("|", 2)[2])
        size = float(k[2]) if kind == "Circle" else float(pr.split("|", 2)[1])
        tol = max(abs(size) * 1e-6, 2e-3)
        from . import drawviews
        for o in drawviews.source_shapes(view):
            body = o if getattr(o, "TypeId", "") == "PartDesign::Body" else next(
                (b for b in getattr(o, "InList", []) if b.TypeId == "PartDesign::Body"), None)
            if body is None:
                continue
            for f in body.Group:
                try:
                    if not f.isDerivedFrom("PartDesign::Transformed"):
                        continue
                    for orig in list(getattr(f, "Originals", []) or []):
                        tool = getattr(orig, "AddSubShape", None)
                        if tool is None or tool.isNull():
                            continue
                        for e in tool.Edges:
                            c = type(e.Curve).__name__
                            if kind == "Circle" and c == "Circle" and abs(e.Curve.Radius - size) <= tol:
                                return True
                            if kind == "Line" and c == "Line" and abs(e.Length - size) <= tol:
                                return True
                except Exception:
                    continue
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_was_copy_size", _fw_err)
    return False


def _seen_before(view, now, pr):
    """now (the print under the dimension's index) was already another edge of the view before the edit."""
    prev = _before(view)
    return prev is not None and now != pr and now in prev


def _direction(view, sub):
    try:
        e = view.getEdgeByIndex(int(sub[4:]))
        d = e.Vertexes[-1].Point - e.Vertexes[0].Point
        return (round(abs(d.x) / d.Length, 3), round(abs(d.y) / d.Length, 3)) if d.Length > 1e-9 else None
    except Exception:
        return None


def _find(view, pr, sub):
    """The index name of the view's edge (or point) whose print is pr, else None."""
    now = prints_now(view) if pr else None
    return now.name_of(pr) if now else None


def _sources(names):
    """The shapes the referenced views draw (their Source names), to tell a model edit from a shape swap."""
    out = []
    for view, _s in names:
        try:
            out += [o.Name for o in list(view.Source or []) + list(getattr(view, "XSource", []) or [])]
        except Exception as _fw_err:
            _fw_log("drawmaint.py:sources", _fw_err)
    return ",".join(sorted(set(out)))


def _shows_same(was, names):
    """The referenced views show what they did (was: SWRefSource). The body that the first feature made around an imported
    solid is the same part after an edit (drawviews.follow_imported_bodies puts a view on it)."""
    if was == _sources(names):
        return True
    now = set()
    for view, _s in names:
        for o in (list(view.Source or []) + list(getattr(view, "XSource", None) or [])) if view is not None else []:
            solid = getattr(o, "BaseFeature", None) if o.TypeId == "PartDesign::Body" else None
            now.add((solid if solid is not None and solid.TypeId == "Part::Feature" else o).Name)
    return was == ",".join(sorted(now))


def shape_swapped(view):
    """view is about to draw another shape (a broken-out section on, or off again): its dimensions must not take
    whatever edge now has their index as an edit of their own (a 120 edge became a 15.25 piece); they find their
    geometry again, else show dangling, as SolidWorks does."""
    for dim in view.Document.Objects:
        if dim.TypeId != "TechDraw::DrawViewDimension" or "SWRefSource" not in dim.PropertiesList:
            continue
        if any(v is view for v, _s in (dim.References2D or [])):
            dim.SWRefSource = ""


def measured_anew(dim):
    """The dimension was put on other lines or points on purpose: what they are is remembered at the next look (else
    keep_references would take it back to the ones before)."""
    if list(getattr(dim, "SWRefPrints", None) or []):
        dim.SWRefPrints = []


_TURNS = {}         # (document, dimension) -> how the views it measures were turned (_facing), at its last look
_DRAWN = {}         # (document, view) -> its _facing at its last rebuild
_ON_THEIR_WAY = {}  # (document, dimension) -> looks in vain at a view whose added lines were still being moved
_WAITS = {}         # (document, dimension) -> looks in vain at a turned view that was not drawn yet
OTHER_SIDE = "SWRefFacing"      # the same in the file, for a dimension lost because its view shows another side of the part


def _facing(view):
    """[Rotation of view, its Direction, its XDirection, [[a point, the normal] of each plane that Mirror View mirrors its part
    in]]: which side of the part it shows, and how that is turned."""
    if view is None:
        return [0.0, [0.0, 0.0, 1.0], [1.0, 0.0, 0.0], []]
    from . import drawviews
    text = lambda *ds: [[round(x, 6) for x in d] for d in ds]
    return [_rotation(view), *text(view.Direction, view.XDirection), [text(m.Origin, m.Normal) for m in drawviews.mirrors_of(view)]]


def _drawn_so(view):
    """The lines of view are those of the side of the part that it shows now, turned as it is now. (FreeCAD leaves some views
    touched after their rebuild, and doesn't touch a view whose Rotation is changed: it draws that one at the next rebuild.)"""
    drawn = _DRAWN.get((view.Document.Name, view.Name))
    return (drawn == _facing(view) if drawn else "Touched" not in view.State) and _all_drawn()


_FACED = {}         # (document, dimension) -> {its prints: how the views were turned that they were made on}


def _prints_of(dim):
    return tuple(getattr(dim, "SWRefPrints", None) or ())


def _note_facing(dim):
    key = (dim.Document.Name, dim.Name)
    if key in _TURNS:
        faced, prints = _FACED.setdefault(key, {}), _prints_of(dim)
        faced.pop(prints, None)
        faced[prints] = _TURNS[key]
        while len(faced) > 100:
            del faced[next(iter(faced))]


def _turned(dim, names):
    """How each view it measures was turned (Rotate View, another orientation, Mirror View) since the last look, see
    turn_between. None while a turned view is not drawn yet."""
    import json
    key = (dim.Document.Name, dim.Name)
    now = [_facing(v) for v, _s in names]
    # (Undo and Redo give the prints back: those of the side and the turn that they were made on)
    was = _FACED.get(key, {}).get(_prints_of(dim)) or _TURNS.get(key) or json.loads(getattr(dim, OTHER_SIDE, "") or "[]")
    if len(was) != len(now):
        was = now
    _TURNS[key] = was
    for (v, _s), facing in zip(names, now):
        if v is not None and was == now and "Touched" not in v.State:
            _DRAWN.setdefault((v.Document.Name, v.Name), facing)        # a drawing that was opened: as its lines are
    if was != now and not all(map(_drawn_so, {v.Name: v for v, _s in names if v is not None}.values())):
        return None
    _WAITS.pop(key, None)
    turns = [turn_between(a, b) for a, b in zip(was, now)]
    _TURNS[key] = was if None in turns else now
    return turns


def turn_between(was, now):
    """A function (x, y) -> (x, y): where a place on the view (as prints have it) is since its _facing was is now. False when that
    is the same, None when the view shows another side of the part."""
    if was == now:
        return False
    if was[1:] == now[1:]:
        return lambda x, y: _turn(x, y, now[0] - was[0])
    look, before, right = (App.Vector(*d) for d in (now[1], was[2], now[2]))
    planes = [[App.Vector(*d) for d in plane] for plane in was[3][::-1] + now[3]] if was[3] != now[3] else []
    if look.Length < 1e-9 or look.getAngle(App.Vector(*was[1])) > 1e-5 or any(abs(look.dot(n)) > 1e-5 for _o, n in planes):
        return None
    look.normalize()

    def place(x, y):
        x, y = _turn(x, y, -was[0])
        p = before * x + look.cross(before) * y
        for origin, normal in planes:
            p = p - normal * (2 * normal.dot(p - origin) / normal.dot(normal))
        return _turn(p.dot(right), p.dot(look.cross(right)), now[0])
    return place


def _not_followed(names):
    """A dimension on names could not follow its views yet in this pass."""
    if _PASS.get("on"):
        _PASS.setdefault("later", set()).update((v.Document.Name, v.Name) for v, _s in names if v is not None)


def _lines_on_their_way(view):
    """What was added to view (center marks, centerlines) is not on its place yet after a change of the part: drawstay and
    the marks move it, and FreeCAD draws the view again then."""
    if not any(getattr(view, k, None) for k in ("CosmeticEdges", "CenterLines", "CosmeticVertexes")):
        return False
    return not view_drawn(view) or any(k[0] == view.Document.Name and k[2] == view.Name for k in _MARKS_PENDING)


def _look_later(dim):
    """The sheets are looked at again a second from now, though nothing changes. (A view on a sheet that does not update by
    itself may never be drawn.)"""
    from . import drawsheet
    key = (dim.Document.Name, dim.Name)
    _WAITS[key] = _WAITS.get(key, 0) + 1
    if _WAITS[key] <= 30:
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, lambda: drawsheet.CHANGES.__setitem__(0, drawsheet.CHANGES[0] + 1))


def _on_other_side(dim, names, old, swapped):
    """The view shows another side of the part: the names of the references there, None when one of them isn't known by the
    name of its edge."""
    found = [_by_name(v, s, p, drawnames.keys_of(dim, i, p)) if p and v is not None and not swapped else None
             for i, ((v, s), p) in enumerate(zip(names, old))]
    return found if all(found) else None


def _keep_facing(dim, text):
    if getattr(dim, OTHER_SIDE, "") != text:
        if OTHER_SIDE not in dim.PropertiesList:
            dim.addProperty("App::PropertyString", OTHER_SIDE, "FreeCAD", "the side of the part that the dimension was made on")
            dim.setPropertyStatus(OTHER_SIDE, "Hidden")
        setattr(dim, OTHER_SIDE, text)


def _all_drawn():
    """TechDraw has worked out all lines. Asking puts new lines in the views: in a look at all dimensions it is asked once, at
    the start, or the numbers read before are other lines' afterwards."""
    from . import tdclose
    if not _PASS.get("on"):
        return tdclose.finish(50)
    if "drawn" not in _PASS:
        _PASS["drawn"] = tdclose.finish(50)
    return _PASS["drawn"]


def view_drawn(*views):
    """False while a view waits for its rebuild or TechDraw still works out its lines."""
    return not any("Touched" in v.State for v in views if v is not None) and _all_drawn()


def _after_turn(view, sub, pr, place):
    """The print now of the line or point with print pr before its view was turned (place: see turn_between). Another line often lies
    where it was then (a square plate turned by a quarter), and FreeCAD 26.3 itself puts the dimension on that one
    for a moment."""
    import ast
    import math
    kind, size, rest = pr.split("|", 2)
    k = (float(size), float(rest)) if kind == "Vertex" else ast.literal_eval(rest)
    ends = [k[:2]] if kind in ("Vertex", "Circle") else list(k)
    ends = [place(x, y) for x, y in ends]

    def text(points):
        points = sorted((_steady(x), _steady(y)) for x, y in points)
        return "Vertex|%s|%s" % points[0] if kind == "Vertex" else \
            "%s|%s|%s" % (kind, size, points[0] + (k[2],) if kind == "Circle" else tuple(points))

    def same(got):
        if not got or _kind(got) != kind:
            return False
        if kind == "Vertex":
            at = [tuple(float(x) for x in got.split("|")[1:])]
        else:
            _kind_, long, where = got.split("|", 2)
            at = ast.literal_eval(where)
            if abs(float(long) - float(size)) > 2e-3 or (kind == "Circle" and abs(at[2] - k[2]) > 2e-3):
                return False
            at = [at[:2]] if kind == "Circle" else list(at)
        return any(all(math.dist(a, b) <= 2e-3 for a, b in zip(ends, order)) for order in (at, at[::-1]))
    o = _origin(view)
    got = _print(view, sub, o)
    if same(got):
        return got
    return next((p for p in _all_prints(view) if same(p)), text(ends))


def _shared(pr, now):
    """The length that two lines on the same carrier have in common, from their prints."""
    import ast
    if not _in_place(pr, now):
        return 0.0
    a, b = (ast.literal_eval(p.split("|", 2)[2]) for p in (pr, now))
    k = 0 if abs(a[1][0] - a[0][0]) > abs(a[1][1] - a[0][1]) else 1
    (p, q), (r, s) = (sorted(end[k] for end in line) for line in (a, b))
    return (min(q, s) - max(p, r)) * _size(pr) / max(q - p, 1e-9)       # (measured along the line, a slanted one too)


def _size(pr):
    return float(pr.rsplit(",", 1)[-1].strip(" )")) if _kind(pr) == "Circle" else float(pr.split("|", 2)[1])


def _parallel(pr, now):
    import ast
    ((ax, ay), (bx, by)), ((cx, cy), (dx, dy)) = (ast.literal_eval(p.split("|", 2)[2]) for p in (pr, now))
    return abs((bx - ax) * (dy - cy) - (by - ay) * (dx - cx)) <= 1e-3 * _size(pr) * _size(now)


def _ends(pr):
    """The ends of a line, the middle of a circle, the point itself."""
    import ast
    if _kind(pr) == "Vertex":
        return [tuple(float(x) for x in pr.split("|")[1:])]
    k = ast.literal_eval(pr.split("|", 2)[2])
    return [k[:2]] if _kind(pr) == "Circle" else list(k)


def _in_its_place(view, pr):
    """([the edges that came with the last change of the model and lie where the one with print pr was], the length of a line
    that the best of them has in common with it)."""
    new = _new_and_lost(view, _kind(pr))[0]
    if _kind(pr) == "Circle":
        return [p for p in new if _in_place(pr, p)], 0.0
    share = {p: _shared(pr, p) for p in new}
    most = max(share.values(), default=0.0)
    return [p for p, long in share.items() if long > 2e-3 and long > most - 2e-3], most


def _where_it_was(view, sub, pr, now):
    """The edge that the last change of the model left where the one with print pr was (sub was its number, now is the print
    under that number). None when there is none, then the number counts; "" when it can't be told which one it is.
    A cut gives the edges new numbers, so the place counts. With the numbers as before they are the same edges, moved: a
    row of slots further apart, one of which now lies where its neighbour was."""
    kind = _kind(pr)
    if _before(view) is None or kind == "Circle" and _in_place(pr, now or ""):
        return None
    if kind == "Vertex":
        return None if _numbers_hold(view, sub) else "" if drawnames.still_there(view, pr) else _point_now(view, pr)
    if kind not in ("Line", "Circle"):
        return None
    there, most = _in_its_place(view, pr)
    if not there:
        return None
    same = _size_elsewhere(view, pr, there)
    if same:
        return sub if same == [now] and _numbers_hold(view, sub) else ""
    if now in there:
        return sub
    if now in _new_and_lost(view, kind)[0] and (kind == "Circle" or _parallel(pr, now)):
        if _numbers_hold(view, sub):
            return None
        if len(_before(view).edges) == len(prints_now(view).edges) or abs(_size(now) - _size(there[0] if kind == "Circle" else pr)) <= 2e-3:
            return ""                           # the number says another one than the place
    if len(there) > 1 or kind == "Line" and (most <= _size(pr) / 2 or _grown_together(view, pr, there[0], most)):
        return ""
    return _find(view, there[0], sub) or ""


def _size_elsewhere(view, pr, there):
    """What lies there now, in the place of the edge with print pr, has another size, and these of its size came elsewhere: the
    part was moved, and another hole lies where this one was, or this one was made larger."""
    same = [p for p in _new_and_lost(view, _kind(pr))[0] if abs(_size(p) - _size(pr)) < 0.0011]
    return same if not any(p in there for p in same) and (_kind(pr) == "Circle" or any(_parallel(pr, p) for p in same)) else []


def _grown_together(view, pr, now, long):
    """The line now took the place of several (a notch between them is gone), and the one with print pr was a small part."""
    return 2 * long <= _size(now) and any(_shared(q, now) > 2e-3 for q in _new_and_lost(view, "Line")[1] if not _alike(q, pr))


def _edge_now(view, pr):
    """The print that the edge with print pr has after the last change of the model, told by its place or its size."""
    if pr in _VIEWS[view.Document.Name, view.Name]["cur"]:
        return pr
    there, _most = _in_its_place(view, pr)
    return (there[0] if len(there) == 1 else None) if there else _twin(view, pr) or _moved_edge(view, pr)


def _point_now(view, pr):
    """The name of the point with print pr after a change that gave the points other numbers: the end of its lines, the middle
    of its circle. "" when it is gone, or when its lines ended up apart: a corner that was cut off."""
    import math
    (x, y), found = _ends(pr)[0], []
    for edge in _before(view).edges:
        if _kind(edge) not in ("Line", "Circle"):
            continue
        ends = _ends(edge)
        near = min(ends, key=lambda p: math.dist(p, (x, y)))
        now = _edge_now(view, edge) if math.dist(near, (x, y)) < 2e-3 else None
        if now is not None:
            far = ends[0] if near is ends[-1] else ends[-1]
            found.append(max(_ends(now), key=lambda p: (p[0] - x) * (near[0] - far[0]) + (p[1] - y) * (near[1] - far[1])))
    if not found or any(math.dist(p, found[0]) > 2e-3 for p in found):
        return ""
    points = _VIEWS[view.Document.Name, view.Name]["cur"].points
    return next(("Vertex%d" % i for i, p in enumerate(points) if p and math.dist(_ends(p)[0], found[0]) < 2e-3), "")


def _by_name(view, sub, pr, keys):
    """The name of the edge or point that has FreeCAD's own names keys (drawnames.py). "" when it is gone, None when these
    can't tell."""
    there = drawnames.where(view, keys, _kind(pr)) if keys else None
    if there is None and drawnames.gone(view, keys):
        return ""                               # (the view isn't looked at by name just now, but its line is taken away)
    return "" if there == drawnames.GONE else _find(view, there, sub) if there else None


def follow_name(view, sub, pr, lost=False, keys=()):
    """The name now of the view's edge or point that was sub with print pr, None when it is gone. lost: its dimension
    dangles already. keys: see _by_name."""
    now = _print(view, sub)
    if not pr or _alike(now, pr):
        return sub
    there = _find(view, pr, sub)
    if there is not None:
        return there
    there = _by_name(view, sub, pr, keys)
    if there is not None:
        return there or None
    there = _by_shape(view, sub, pr, now, lost)
    return None if there and keys and drawnames.of_another_part(view, _print(view, there), keys) else there


def _by_shape(view, sub, pr, now, lost):
    """follow_name for an edge whose own name can't tell."""
    moved = _moved_whole(view, pr)
    if moved is not None:
        return _find(view, moved, sub)
    gone = lost and _gone_before(view, pr)
    there = None if gone else _where_it_was(view, sub, pr, now)
    if there is not None:
        return there or None
    if now and _same_edited(view, sub, pr, now, gone):
        return sub                              # the model edited: the same one moved
    return None if gone else _changed_edge(view, pr, sub)


def lost_reference(dim):
    """The index of the reference whose line or point is gone while another one has its number, else 0."""
    from . import cosmeticsafe
    names = cosmeticsafe.references(dim)
    prints = _decoded(dim, list(getattr(dim, "SWRefPrints", None) or []), names)
    if len(prints) == len(names):
        for i, ((view, sub), pr) in enumerate(zip(names, prints)):
            keys = drawnames.keys_of(dim, i, pr)
            now = follow_name(view, sub, pr, _shown_lost(dim), keys)
            if now is None or _by_length(dim, names) and _part_hidden(view, now, pr, keys):
                return i
    return 0


def keep_references(dim):
    """Keeps dim on the geometry it was put on (see above). Returns "ok", "moved", "dangling", or "later":
    the view is not ready yet, and what dim measures now may be another line.
    Only its own bookkeeping (SWRefPrints, SWRefSource) changed: the dimension is left as untouched as it was,
    so a rebuilt drawing does not ask "rebuild before saving?" at every Ctrl+S (it ran after each recompute)."""
    was = "Touched" in (dim.State or [])
    state = _keep_references(dim)
    _note_facing(dim)
    if state != "moved" and not was and "Touched" in (dim.State or []):
        try:
            dim.purgeTouched()
        except Exception as _fw_err:
            _fw_log("drawmaint.py:keep_references purge", _fw_err)
    return state


def _anothers_point(dim, view, name):
    """name is the point that drawdimfollow made for another dimension of the view, beside or on a point of the part."""
    from . import cosmeticsafe, drawdimfollow
    tag = cosmeticsafe.tag_of(view, name) if name.startswith("Vertex") else None
    return bool(tag) and any(d.TypeId == "TechDraw::DrawViewDimension" and d is not dim and
                             drawdimfollow.axis_data(d).get("cv") == tag for d in view.InList)


def _by_length(dim, names):
    """dim measures the length of one line, not from one line or point to another."""
    return len(names) == 1 and names[0][1].startswith("Edge") and dim.Type in ("Distance", "DistanceX", "DistanceY")


def _keep_references(dim):
    from . import cosmeticsafe
    since = [] if _shown_lost(dim) else _since_its_look(dim, cosmeticsafe.references(dim))
    whole = {key: _VIEWS[key] for key, _mine in since}
    _VIEWS.update(since)
    try:
        return _keep_on_lines(dim)
    finally:
        _VIEWS.update(whole)


def _keep_on_lines(dim):
    import json
    from . import drawcopyrefs
    refs = list(getattr(dim, "References2D", []) or [])
    if not refs:
        return "ok"
    if "SWRefPrints" not in dim.PropertiesList:
        dim.addProperty("App::PropertyStringList", "SWRefPrints", "FreeCAD", "the geometry each reference is on")
        dim.setPropertyStatus("SWRefPrints", "Hidden")
    raw = list(dim.SWRefPrints or [])
    names = []
    for view, subs in refs:
        for sub in (subs if isinstance(subs, (list, tuple)) else (subs,)):
            names.append((view, sub))
    src = _sources(names)
    if "SWRefSource" not in dim.PropertiesList:
        dim.addProperty("App::PropertyString", "SWRefSource", "FreeCAD", "what the referenced views show")
        dim.setPropertyStatus("SWRefSource", "Hidden")
        dim.SWRefSource = src
    swapped = not _shows_same(dim.SWRefSource, names)      # another shape in the view (a broken-out section): no model edit
    for v in {id(v): v for v, _s in names if v is not None}.values():
        # 1096: the view's edges as they are now, for the next edit (once per dangling() pass; a single
        # call outside a pass reads the view only when it has no record yet, or in the fallback below)
        if _PASS.get("on") or (v.Document.Name, v.Name) not in _VIEWS:
            _before(v)
    turned = _turned(dim, names)
    if turned is None:                          # the view is not drawn yet: at a later look
        _not_followed(names)
        _look_later(dim)
        return "dangling" if _shown_lost(dim) else "later"
    old = _decoded(dim, raw, names)
    before = list(old)
    other_side = None in turned and len(old) == len(names)
    if other_side:
        there = _on_other_side(dim, names, old, swapped)
        if there is None:
            _keep_facing(dim, json.dumps(_TURNS[dim.Document.Name, dim.Name]))
            return "dangling"
        _TURNS[dim.Document.Name, dim.Name] = [_facing(v) for v, _s in names]
        old = [_print(v, s) or "" for (v, _s), s in zip(names, there)]
        turned = [False] * len(names)
    _keep_facing(dim, "")
    if any(turned) and len(old) == len(names):
        old = [_after_turn(v, s, p, place) if p and place and v is not None else p for (v, s), p, place in zip(names, old, turned)]
    if len(old) != len(names):                  # first look (or references changed): remember what they are on
        drawcopyrefs.before_rebuild(dim, names)
        first = [_print(v, s) or "" for v, s in names]
        _followed(dim, names)
        dim.SWRefPrints = _encoded(first, names)
        dim.SWRefSource = src
        if follow_on():
            _store_copies(dim, [_copy_rec(v, s, p) if v is not None else "" for (v, s), p in zip(names, first)],
                          write=True)
        return "ok"
    crecs = _copies_of(dim) if follow_on() else []
    if follow_on() and len(crecs) != len(names) and all(
            v is not None and (_alike(_print(v, s), p) if p else not _print(v, s)) for (v, s), p in zip(names, old)):
        # (0.5.5) an older dimension, unchanged: what copies it is on, learned now (kept until saved)
        crecs = [_copy_rec(v, s, p) if p else "" for (v, s), p in zip(names, old)]
        _store_copies(dim, crecs)
    crecs = crecs if len(crecs) == len(names) else [""] * len(names)
    kept_crecs = crecs
    actual = names                              # FreeCAD changes references by itself in a rebuild: as before it
    names = drawcopyrefs.before_rebuild(dim, names)
    if other_side:
        names = [(v, s) for (v, _s), s in zip(names, there)]
        crecs = kept_crecs = [_copy_rec(v, s, p) if follow_on() else "" for (v, s), p in zip(names, old)]
    # a reference someone put on something else: its record is made anew
    anew = [bool(r) and json.loads(r)[2] not in (a[1], n[1]) for r, a, n in zip(crecs, actual, names)]
    crecs = ["" if new else r for r, new in zip(crecs, anew)]
    if before != list(old):                     # turned: the copy records name the prints as they are now
        crecs = [json.dumps(json.loads(r)[:3] + [now] + json.loads(r)[4:]) if r and json.loads(r)[3] == was else r
                 for r, was, now in zip(crecs, before, old)]
    new_crecs = list(crecs)
    new_names, prints, state = [], [], "ok"
    waits = dim.Document.Name, dim.Name
    for i_, ((view, sub), pr) in enumerate(zip(names, old)):
        back = _brought_back(dim, i_, view, pr)
        if back:                                # the edit that took its place is undone
            new_names.append(_find(view, back, sub) or sub)
            prints.append(back)
            continue
        if follow_on() and crecs[i_] and view is not None and not swapped:
            fol = _copy_follow(view, sub, pr, crecs[i_])
            if fol == "wait":                   # the view is not drawn yet: at the next look
                _not_followed(names)
                drawcopyrefs.look_again(dim, names)
                return "dangling" if _shown_lost(dim) else "later"
            d = json.loads(crecs[i_])
            if fol == "gone":                   # its pattern copy is gone: dangling, as SOLIDWORKS
                new_names.append(actual[i_][1])
                prints.append(pr)
                new_crecs[i_] = json.dumps([d[0], d[1], actual[i_][1], pr] + d[4:])
                state = "dangling"
                continue
            if fol is not None:                 # the same pattern copy, wherever it is now
                np_ = _print(view, fol) or pr
                new_names.append(fol)
                prints.append(np_)
                new_crecs[i_] = json.dumps([d[0], d[1], fol, np_] + d[4:])     # the digits stay the picked copy's
                continue
        now = _print(view, sub) if view is not None and sub else None
        there = None if swapped or view is None or not pr else drawnames.elsewhere(dim, i_, view, pr)
        if there is None and not swapped and view is not None and pr and not drawnames.keys_of(dim, i_, pr):
            if not _alike(now, pr) and _find(view, pr, sub) is None and drawnames.only_hidden(view, pr):
                new_names.append(sub)           # its solid is as it was: something came in front of it
                prints.append(pr)
                state = "dangling"
                continue
            there = _by_outline(dim, view, pr) or _moved_along(dim, view, pr)
        if there == "":                         # and its row was changed as well: any number would be a guess
            new_names.append(sub)
            prints.append(_put_away(dim, i_, view, pr))
            state = "dangling"
            continue
        there = there and _find(view, there, sub)
        if there:                               # another line just like it came to its place
            new_names.append(there)
            prints.append(_print(view, there) or pr)
            continue
        if not pr or _alike(now, pr):
            new_names.append(sub)
            prints.append(pr or now)                # (kept as it was: opening an older drawing does not change it)
            continue
        there = _find(view, pr, sub) if view is not None else None
        if there is not None and not _anothers_point(dim, view, there):     # the same geometry under another index: follow it
            new_names.append(there)
            prints.append(pr)
            continue
        if view is not None and _lines_on_their_way(view) and _ON_THEIR_WAY.setdefault(waits, 0) < 30:
            _ON_THEIR_WAY[waits] += 1           # its line can be one of those: nothing is told by number before they are there
            _not_followed(names)
            drawcopyrefs.look_again(dim, names)
            _look_later(dim)
            return "dangling" if _shown_lost(dim) else "later"
        there = None if swapped or view is None else _by_name(view, sub, pr, drawnames.keys_of(dim, i_, pr))
        if there == "":
            new_names.append(sub)
            prints.append(pr)
            state = "dangling"
            continue
        if there is None and not swapped and view is not None and _by_length(dim, names) and _part_hidden(
                view, follow_name(view, sub, pr, _shown_lost(dim), drawnames.keys_of(dim, i_, pr)), pr,
                drawnames.keys_of(dim, i_, pr)):
            new_names.append(sub)               # lost until all of the edge is in sight again
            prints.append(pr)
            state = "dangling"
            continue
        moved = None if there or swapped or view is None else _moved_whole(view, pr)
        if moved == "":
            new_names.append(sub)
            prints.append(pr)
            state = "dangling"
            continue
        there = there or moved and _find(view, moved, sub)
        gone = view is not None and _shown_lost(dim) and _gone_before(view, pr)
        there = there or (None if swapped or view is None or gone else _where_it_was(view, sub, pr, now))
        if there:                               # (an imported part: FreeCAD numbers its lines anew with every cut)
            new_names.append(there)
            prints.append(_print(view, there) or pr)
            continue
        if there is None and not swapped and now and _kind(now) == _kind(pr) and (not sub.startswith("Edge") or _kind(pr) != "Line" or
                                                                _direction(view, sub) is not None) \
                and _same_edited(view, sub, pr, now, gone) and (not _just_opened(view) or _in_place(pr, now)
                     or (not _on_copy(view, sub, now) and not _was_copy_size(view, pr))):
            new_names.append(sub)               # the model edited (a length, a radius): the same edge changed
            prints.append(now)
            continue
        there = None if swapped or view is None or gone else _changed_edge(view, pr, sub)
        if there is not None and _by_length(dim, names) and _part_hidden(view, there, pr, drawnames.keys_of(dim, i_, pr)):
            there = None                        # (its place couldn't tell; a post of another body or component stands before it)
        if there is not None:                   # 1096: its edge moved (a hole moved) and another took its index
            new_names.append(there)
            prints.append(_print(view, there) or pr)
            continue
        new_names.append(sub)
        prints.append(pr)
        state = "dangling"
    for i_, ((view, sub), pr) in enumerate(zip(names, old)):
        if view is not None and pr and prints[i_] and prints[i_] != pr and not swapped and drawnames.of_another_part(
                view, prints[i_], drawnames.keys_of(dim, i_, pr)):
            new_names[i_], prints[i_], state = sub, pr, "dangling"
    if state == "dangling":                     # the other end stays on its copy
        put = [n if r else a[1] for n, r, a in zip(new_names, crecs, actual)]
    else:
        put = new_names
    _ON_THEIR_WAY.pop(waits, None)
    _followed(dim, names)
    if put != [s for _v, s in actual]:
        it = iter(put)
        fixed = []
        for view, subs in refs:
            if isinstance(subs, (list, tuple)):
                fixed.append((view, [next(it) for _s in subs]))
            else:
                fixed.append((view, next(it)))
        dim.References2D = fixed
        if state != "dangling":
            state = "moved"
            if not dim.Document.Recomputing and "Recompute" not in dim.State:
                dim.recompute()                 # its value now, not at the next rebuild
    if before != list(prints):                  # the same again: no write (it set the drawing modified)
        dim.SWRefPrints = _encoded(prints, names)       # (an older drawing keeps its old prints until a real change)
        if follow_on():
            for i_, (pa, pb) in enumerate(zip(old, prints)):
                if pa != pb and new_crecs[i_] == crecs[i_]:
                    # changed by a model edit, not by a count change: the record goes with the new print
                    try:
                        d = json.loads(crecs[i_]) if crecs[i_] else None
                        new_crecs[i_] = json.dumps([d[0], d[1], new_names[i_], pb] + d[4:]) if d else \
                            _copy_rec(names[i_][0], new_names[i_], pb)
                    except Exception:
                        new_crecs[i_] = ""
    for i_, new in enumerate(anew):
        if new and not new_crecs[i_] and state != "dangling" and names[i_][0] is not None:
            new_crecs[i_] = _copy_rec(names[i_][0], new_names[i_], prints[i_])
    if follow_on() and new_crecs != kept_crecs:
        _store_copies(dim, new_crecs, write=COPIES in dim.PropertiesList)
    if state != "dangling":
        drawnames.remember(dim, [(v, n) for (v, _s), n in zip(names, new_names)], prints, other=swapped)
    if state != "dangling" and not _shows_same(dim.SWRefSource, names):
        dim.SWRefSource = src                   # on its geometry again: later changes are model edits
    return state


def dangling_color():
    """Options > Colors > Dimensions, Dangling (when set), else olive."""
    try:
        from . import paths
        u = paths.params().GetUnsigned("DanglingColor", 0)
    except Exception:
        u = 0
    if not u:
        return DANGLING
    return (round(((u >> 24) & 255) / 255.0, 3), round(((u >> 16) & 255) / 255.0, 3), round(((u >> 8) & 255) / 255.0, 3))


OVERRIDDEN = (0.0, 0.5, 0.5)        # dimensions whose value is overridden (Options > Colors > Dimensions, Overridden)


def overridden_color():
    """Options > Colors > Dimensions, Overridden (Mod/FreeWorks OverriddenColor when set), else teal."""
    try:
        from . import paths
        u = paths.params().GetUnsigned("OverriddenColor", 0)
    except Exception:
        u = 0
    if not u:
        return OVERRIDDEN
    return (round(((u >> 24) & 255) / 255.0, 3), round(((u >> 16) & 255) / 255.0, 3), round(((u >> 8) & 255) / 255.0, 3))


def paint_overridden(dim):
    """SolidWorks 2024: a dimension whose value is overridden (Primary Value > Override value) is drawn in its own
    colour while Document Properties > Dimensions "Highlight overridden dimensions in a different color" is on.
    The colour before is kept (SWOverColor) and put back when the override goes or the option is off."""
    vo = getattr(dim, "ViewObject", None)
    if vo is None or "Color" not in vo.PropertiesList:
        return
    on = bool(getattr(dim, "SWOverride", ""))
    if on:
        try:
            from . import drawdocprops
            on = bool(drawdocprops.row(dim.Document, "Dimensions",
                                       "Highlight overridden dimensions in a different color", True))
        except Exception as _fw_err:
            _fw_log("drawmaint.py:214", _fw_err)
    if on and "SWDangleColor" in dim.PropertiesList:
        return                       # dangling wins: its colour says the reference is gone
    if on:
        if "SWOverColor" not in dim.PropertiesList:
            dim.addProperty("App::PropertyString", "SWOverColor", "FreeCAD", "color before the override")
            dim.setPropertyStatus("SWOverColor", "Hidden")
            dim.SWOverColor = ",".join("%g" % c for c in tuple(vo.Color)[:3])
        vo.Color = overridden_color()
    elif "SWOverColor" in dim.PropertiesList:
        try:
            vo.Color = tuple(float(c) for c in dim.SWOverColor.split(","))
        except Exception as _fw_err:
            _fw_log("drawmaint.py:227", _fw_err)
        dim.removeProperty("SWOverColor")


def paint_all_overridden(doc):
    for o in doc.Objects:
        if o.TypeId == "TechDraw::DrawViewDimension" and (getattr(o, "SWOverride", "") or "SWOverColor" in o.PropertiesList):
            paint_overridden(o)


def hide_dangling(doc):
    """Document Properties > Detailing: Hide dangling dimensions and annotations."""
    try:
        from . import optionspages
        return bool(optionspages.doc_value(doc, "Detailing", "Hide dangling dimensions and annotations", False))
    except Exception:
        return False


def _hide(obj, on, why="SWHiddenDangling"):
    """Hides obj for a reason (dangling, its component suppressed) and shows it again when the reason goes."""
    vo = getattr(obj, "ViewObject", None)
    if vo is None:
        return
    if on:
        if why not in obj.PropertiesList:
            obj.addProperty("App::PropertyBool", why, "FreeCAD", "hidden by FreeCAD while this holds")
            obj.setPropertyStatus(why, "Hidden")
        if not getattr(obj, why):
            setattr(obj, why, True)
            vo.Visibility = False
    elif getattr(obj, why, False):
        setattr(obj, why, False)
        vo.Visibility = True


def _paint(dim, on):
    vo = getattr(dim, "ViewObject", None)
    if vo is None or "Color" not in vo.PropertiesList:
        return
    colour = dangling_color()
    if on:
        if "SWDangleColor" not in dim.PropertiesList:
            dim.addProperty("App::PropertyString", "SWDangleColor", "FreeCAD", "color before it dangled")
            dim.setPropertyStatus("SWDangleColor", "Hidden")
            dim.SWDangleColor = ",".join("%g" % c for c in tuple(vo.Color)[:3])
        if any(abs(a - b) > .003 for a, b in zip(vo.Color, colour)):       # (a file holds 0.502 for 0.5)
            vo.Color = colour
    elif "SWDangleColor" in dim.PropertiesList:
        try:
            vo.Color = tuple(float(c) for c in dim.SWDangleColor.split(","))
        except Exception as _fw_err:
            _fw_log("drawmaint.py:279", _fw_err)
        dim.removeProperty("SWDangleColor")


def _last_text(dim, prec, short):
    """The last value of dim as its text had it: SWLastValue is in mm or degrees, the text in the units of the drawing."""
    from . import drawunits
    kind = App.Units.Angle if dim.Type.startswith("Angle") else App.Units.Area if dim.Type == "Area" else App.Units.Length
    whole, factor, unit = App.Units.schemaTranslate(App.Units.Quantity(dim.SWLastValue, kind), drawunits.schema_of(dim.Document))
    if any(mark in whole for mark in ("'", '"', "′")) and unit != '"':
        return whole                            # 3" + 1/8", 38°39′35″
    text = "%.*f" % (prec, dim.SWLastValue / factor)
    return (text.rstrip("0").rstrip(".") if short and "." in text else text) + ("°" if kind == App.Units.Angle else "")


def _keep_value(dim, bad):
    """SolidWorks: a dangling dimension keeps showing its last value (TechDraw would show 0 for an edge that is
    gone). The value is kept while the dimension is good; when it dangles the text is frozen at that value, and
    it comes back live once the dimension is on geometry again."""
    try:
        frozen = getattr(dim, "SWFrozenSpec", None)
        if not bad:
            if frozen is not None and getattr(dim, "SWFrozen", False):
                dim.FormatSpec = frozen             # FormatSpec first, then Arbitrary off (TechDraw warns otherwise)
                dim.Arbitrary = bool(getattr(dim, "SWFrozenArbitrary", False))
                dim.SWFrozen = False
            if not dim.Arbitrary:
                v = dim.getRawValue()
                if abs(v) > 1e-9:
                    if "SWLastValue" not in dim.PropertiesList:
                        dim.addProperty("App::PropertyFloat", "SWLastValue", "FreeCAD", "last value on its geometry")
                        dim.setPropertyStatus("SWLastValue", "Hidden")
                    if abs(dim.SWLastValue - v) > 1e-9:
                        dim.SWLastValue = v
            return
        if getattr(dim, "SWFrozen", False) or "SWLastValue" not in dim.PropertiesList:
            return
        spec = dim.FormatSpec
        import re
        m = re.search(r"%[-+0#]*\d*(?:\.(\d+))?[wfgWFG]", spec)
        if not m:
            return
        prec = int(m.group(1)) if m.group(1) is not None else 2
        text = _last_text(dim, prec, "w" in m.group(0).lower())
        for n, t in (("SWFrozenSpec", "App::PropertyString"), ("SWFrozen", "App::PropertyBool"),
                     ("SWFrozenArbitrary", "App::PropertyBool")):
            if n not in dim.PropertiesList:
                dim.addProperty(t, n, "FreeCAD", "dangling dimension text")
                dim.setPropertyStatus(n, "Hidden")
        dim.SWFrozenSpec = spec
        dim.SWFrozenArbitrary = bool(dim.Arbitrary)
        dim.FormatSpec = spec[:m.start()] + text + spec[m.end():]
        dim.Arbitrary = True
        dim.SWFrozen = True
    except Exception as error:
        App.Console.PrintLog("FreeCAD: dangling value: %s\n" % error)


def _elsewhere(dim):
    """True when a reference of dim names other geometry than it was put on: what it measured may be gone, and FreeCAD
    gives its number to another edge until keep_references looks."""
    names = [(v, s) for v, subs in (dim.References2D or []) for s in (subs if isinstance(subs, (list, tuple)) else (subs,))]
    prints = _decoded(dim, list(getattr(dim, "SWRefPrints", None) or []), names)
    return len(prints) == len(names) and any(p and v is not None and not _alike(_print(v, s), p) for (v, s), p in zip(names, prints))


def _remember_last(dim):
    """Keep a good dimension's value (SWLastValue) at each recompute, for _keep_value."""
    if dim.Arbitrary or is_dangling(dim) or _elsewhere(dim):
        return
    v = dim.getRawValue()
    if abs(v) > 1e-9:
        if "SWLastValue" not in dim.PropertiesList:
            dim.addProperty("App::PropertyFloat", "SWLastValue", "FreeCAD", "last value on its geometry")
            dim.setPropertyStatus("SWLastValue", "Hidden")
        if abs(dim.SWLastValue - v) > 1e-9:
            dim.SWLastValue = v


@contextlib.contextmanager
def one_look():
    """While this lasts the lines of each view are read once. No view may be drawn anew in it."""
    if _PASS.get("on"):
        yield
        return
    _PASS.clear()
    _PASS["on"] = True
    try:
        yield
    finally:
        _PASS.clear()


def dangling(doc):
    """The drawing's dangling dimensions (drawn in the dangling colour, or hidden with Hide dangling dimensions
    and annotations; the others back as they were). Dimensions follow their geometry first (keep_references),
    and balloons of suppressed components are hidden (component_annotations)."""
    _PASS.clear()
    _PASS["on"] = True                  # each view's edges read once in this pass
    try:
        _all_drawn()
        out = _dangling(doc)
        for key, rec in _VIEWS.items():
            if key[0] == doc.Name and key not in _PASS.get("later", ()):
                rec["followed"] = True
        return out
    finally:
        _PASS.clear()


def show_dangling(dim, bad, hide):
    """dim drawn as a dangling dimension (its last value in the dangling colour, or hidden), or as a good one."""
    _keep_value(dim, bad)
    _paint(dim, bad and not hide)
    _hide(dim, bad and hide)


def draw_lost(page, window):
    """FreeCAD draws nothing for a dimension without its line on a sheet that was just opened, until the dimension is moved."""
    from . import tdclose
    if window.property("FWLostDrawn"):
        return
    lost = [d for d in page.Views if d.TypeId == "TechDraw::DrawViewDimension" and _shown_lost(d) and not getattr(d, "SWHiddenDangling", False)]
    if lost and not tdclose.finish(50):
        return                                  # at the next look
    from .cleanfiles import _keep_modified, _modified
    was = _modified(page.Document)
    for d in lost:
        touched = "Touched" in d.State
        d.X = d.X
        if not touched:
            d.purgeTouched()
    _keep_modified(page.Document, was)
    window.setProperty("FWLostDrawn", True)


_LATE = {}          # document -> its dimensions that wait for their view: the number FreeCAD shows is not the last one


def late(doc, views=None):
    """The dimensions (on these views) that could not be told yet at the last look, though the views are drawn."""
    have = [doc.getObject(n) for n in _LATE.get(doc.Name, ())]
    return [d for d in have if d is not None and (views is None or any(v in views for v, _s in d.References2D or []))]


def _dangling(doc):
    out, later = [], []
    _LATE[doc.Name] = later
    hide = hide_dangling(doc)
    for o in doc.Objects:
        if o.TypeId != "TechDraw::DrawViewDimension":
            continue
        try:
            drawn = all(v is not None and (v.getVisibleEdges() or v.getHiddenEdges())
                        for v, _s in (o.References2D or []))
        except Exception:
            drawn = False
        if not drawn and _shown_lost(o):        # its view has no lines yet: it stays lost until they are there
            out.append(o)
            continue
        # Linear diameter endpoints are managed as a pair by drawdimtools.
        # The general matcher can attach a missing endpoint to another hole.
        state = keep_references(o) if drawn and not getattr(o, "SWLinearOf", "") and not _awaits_point(o) else "ok"
        bad = state == "dangling" or is_dangling(o) or drawn and breakkeep.on_break(o)
        if state == "later" and not bad:        # FreeCAD may measure another line for now: that is not its last value
            later.append(o.Name)
            continue
        if not breakkeep.show_true(o, bad):
            show_dangling(o, bad, hide)
        if bad:
            out.append(o)
        elif drawn:
            try:
                from . import drawdimpm
                drawdimpm.follow_model(o)
            except Exception as error:
                _fw_log("drawmaint.py:worked-out numbers", error)
    try:
        from . import drawannot
        drawedgefollow.follow_all(drawannot, doc)
        drawedgelooks.follow_all(doc)
        drawunfold.follow_all(doc)
        drawballoonfollow.follow_all(doc)
        drawfacefollow.follow_all(doc)
    except Exception as error:
        _fw_log("drawmaint.py:symbols on lines", error)
    try:
        component_annotations(doc)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: balloons of suppressed components: %s\n" % error)
    return out


def component_annotations(doc):
    """SolidWorks hides the balloons of a suppressed component (they come back with it), and shows a balloon
    whose component was deleted dangling. Returns the balloons hidden."""
    hidden = []
    colour = dangling_color()
    for b in doc.Objects:
        name = drawballoonfollow.component_of(b) if getattr(b, "SWAnnotation", "") == "Balloon" else ""
        if not name:
            continue
        view = doc.getObject(getattr(b, "SWView", "") or "")
        comp = None
        try:
            from . import asmdrawing as AD
            asm = AD.assembly_of_view(view) if view is not None else None
            comp = asm.Document.getObject(name) if asm is not None else None
        except Exception:
            asm = None
        if asm is None:
            continue
        try:
            from . import asmcomp
            off = comp is not None and asmcomp.is_suppressed(comp)
        except Exception:
            off = False
        _hide(b, off, "SWHiddenSuppressed")
        if off:
            hidden.append(b)
        gone = comp is None
        try:
            if gone and "SWDangling" not in b.PropertiesList:
                b.addProperty("App::PropertyBool", "SWDangling", "FreeCAD", "its component is gone")
                b.setPropertyStatus("SWDangling", "Hidden")
            if gone and not b.SWDangling:
                b.SWDangling = True
                hexc = "#%02x%02x%02x" % tuple(int(c * 255) for c in colour)
                import re
                b.Symbol = re.sub(r'(stroke|fill)="#(?:000|000000)"', r'\1="%s"' % hexc, b.Symbol)
        except Exception as _fw_err:
            _fw_log("drawmaint.py:407", _fw_err)
    return hidden


# --------------------------------------------------------------------------- Detached drawing
def is_detached(doc):
    try:
        return dict(doc.Meta).get(DETACHED_META) == "1"
    except Exception:
        return False


def save_detached(doc, path):
    """Save As > Detached Drawing: a copy at path whose views show copies of their models' shapes kept in the
    drawing file itself, so it opens (and prints) without the models. The open drawing stays as it is."""
    from . import asmpackgo, saveas
    saveas.save_copy(doc, path)
    asmpackgo.rebase_copy(doc, path)            # the copy finds the models, wherever it is written
    det = App.openDocument(path, hidden=True)
    try:
        copies = {}
        for v in det.Objects:
            if not v.isDerivedFrom("TechDraw::DrawViewPart"):
                continue
            src = list(getattr(v, "XSource", []) or [])
            if not src:
                continue
            mine = []
            for o in src:
                key = (o.Document.Name, o.Name)
                if key not in copies:
                    try:
                        shape = o.Shape.copy()
                    except Exception:
                        continue
                    f = det.addObject("Part::Feature", "Detached_" + o.Name)
                    f.Label = "%s (detached)" % o.Label
                    f.Shape = shape
                    f.addProperty("App::PropertyString", "SWDetachedFrom", "FreeCAD", "the model it came from")
                    f.SWDetachedFrom = "%s#%s" % (getattr(o.Document, "FileName", "") or o.Document.Name, o.Name)
                    copies[key] = f
                mine.append(copies[key])
            if mine:
                v.XSource = []
                v.Source = mine
        meta = dict(det.Meta)
        meta[DETACHED_META] = "1"
        det.Meta = meta
        det.recompute()
        det.save()
    finally:
        App.closeDocument(det.Name)
    return path


# --------------------------------------------------------------------------- changed dimensions on open
CHANGED_ROW = ("Colors", "Use specified color for changed drawing dimensions on open")
CHANGED = (0.0, 0.33, 1.0)          # Drawings, Changed dimensions (blue)


def changed_on_open():
    """Options > System Options > Colors: Use specified color for changed drawing dimensions on open (on)."""
    try:
        from . import optionspages
        return bool(optionspages.stored(CHANGED_ROW[0], CHANGED_ROW[1], False))
    except Exception:
        return True


def _value(dim):
    try:
        return float(dim.getRawValue())
    except Exception:
        return None


def remember_values(doc):
    """At save: each dimension's value, so the next open can tell which ones the model changed."""
    for o in doc.Objects:
        if o.TypeId != "TechDraw::DrawViewDimension":
            continue
        v = _value(o)
        if v is None:
            continue
        if "SWSavedValue" not in o.PropertiesList:
            o.addProperty("App::PropertyFloat", "SWSavedValue", "FreeCAD", "the value when the drawing was saved")
            o.setPropertyStatus("SWSavedValue", "Hidden")
        if o.SWSavedValue != v:
            savenote.note(o, "SWSavedValue", v)
        _mark(o, "SWChangedColor", CHANGED, False)


def _mark(dim, prop, colour, on):
    vo = getattr(dim, "ViewObject", None)
    if vo is None or "Color" not in vo.PropertiesList:
        return
    if on:
        if prop not in dim.PropertiesList:
            dim.addProperty("App::PropertyString", prop, "FreeCAD", "color before it was marked")
            dim.setPropertyStatus(prop, "Hidden")
            dim.setPropertyStatus(prop, "Transient")
            setattr(dim, prop, ",".join("%g" % c for c in tuple(vo.Color)[:3]))
        vo.Color = colour
    elif prop in dim.PropertiesList:
        try:
            vo.Color = tuple(float(c) for c in getattr(dim, prop).split(","))
        except Exception as _fw_err:
            _fw_log("drawmaint.py:511", _fw_err)
        dim.removeProperty(prop)


def mark_changed(doc):
    """On open: the dimensions whose value differs from the one kept at the last save, in the changed colour
    (when the Colors option is on). Returns them."""
    out = []
    if not changed_on_open():
        return out
    for o in doc.Objects:
        if o.TypeId != "TechDraw::DrawViewDimension" or "SWSavedValue" not in o.PropertiesList:
            continue
        v = _value(o)
        if v is None or is_dangling(o):
            continue
        if abs(v - float(o.SWSavedValue)) > 1e-6:
            _mark(o, "SWChangedColor", CHANGED, True)
            out.append(o)
    return out


def _after_open(name, tries=0):
    try:
        doc = App.getDocument(name)
    except Exception:
        return
    dims = [o for o in doc.Objects if o.TypeId == "TechDraw::DrawViewDimension" and "SWSavedValue" in o.PropertiesList]
    if not dims:
        return
    views = {r[0].Name: r[0] for o in dims for r in (o.References2D or []) if r[0] is not None}
    if any(not (v.getVisibleEdges() or v.getHiddenEdges()) for v in views.values()) and tries < 30:
        from .restorehook import later_in_document
        later_in_document(doc, 300, _after_open, tries + 1)     # the views are still being drawn
        return
    from .cleanfiles import _keep_modified, _modified, _no_edits
    opened = _modified(doc)
    with _no_edits():       # this rebuild also does what waits in the models: an assembly whose part was just opened
        doc.recompute()
    if not mark_changed(doc):
        _keep_modified(doc, opened)     # every dimension still has its value: no edit


def _marks_later(name, vname, tries=25):
    try:
        drawstay.follow(App.getDocument(name).getObject(vname))
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_marks_later places", _fw_err)
    try:
        from . import drawannot, drawviewbodies
        v = App.getDocument(name).getObject(vname)
        if v is not None and getattr(v, drawviewbodies.AWAY, None) and not drawviewbodies.partial(v):
            drawviewbodies.put_lines_away(v)        # another model, or another configuration: all bodies show again
        if v is not None and tries and (getattr(v, "SWCenterMarkAnchors", None) and not drawannot.marks_drawn(v) or drawlinefollow.waits(v)):
            from .restorehook import later_in_document
            later_in_document(v.Document, 200, _marks_later, vname, tries - 1)      # they are still being drawn
            return
        if v is not None:
            lines = drawlinefollow.before(v)
            moved = getattr(v, "SWCenterMarkAnchors", None) and drawannot.follow_center_marks(v)
            drawlinefollow.follow(v, lines)
            if moved:
                v.Document.recompute([v])
                v.requestPaint()                # (a mark that is lost now shows its colour)
            drawhatchfollow.follow(v)
    except Exception as _fw_err:
        _fw_log("drawmaint.py:557", _fw_err)
    try:
        from . import drawannot
        doc = App.getDocument(name)
        # placed hole callouts follow their holes when the view redraws (a signature per callout: no loop)
        callouts = [o for o in doc.Objects if getattr(o, "SWHoleCallout", False) and o.TypeId == "TechDraw::DrawViewDimension"]
        if callouts:
            if not all(_shown_lost(o) or on_its_line(o) for o in callouts):
                dangling(doc)
            drawannot.refresh_hole_callouts(doc)
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_marks_later callouts", _fw_err)


_CHAMFERS_PENDING = set()
_MARKS_PENDING = set()


def marks_now(doc):
    """What waits until the views are drawn, at once: they are."""
    for key in [k for k in _MARKS_PENDING if k[0] == doc.Name]:
        _MARKS_PENDING.discard(key)
        _marks_later(doc.Name, key[2])


def _chamfers_later(name, doc):
    _CHAMFERS_PENDING.discard((name, id(doc)))
    if App.listDocuments().get(name) is not doc:
        return
    try:
        from . import drawdimtools
        drawdimtools.refresh_chamfers(App.getDocument(name))
        drawdimtools.refresh_arc_lengths(App.getDocument(name))
        drawdimtools.refresh_angular_running(App.getDocument(name))
        drawdimtools.refresh_linear_rounds(App.getDocument(name))
    except Exception as _fw_err:
        _fw_log("drawmaint.py:567", _fw_err)


class _Observer:
    def slotDeletedDocument(self, doc):
        try:
            for k in [k for k in _VIEWS if k[0] == doc.Name]:      # (1096) a later document of the same name starts clean
                _VIEWS.pop(k, None)
            drawnames.forget(doc.Name)
            drawedgelooks.forget(doc.Name)
            drawunfold.forget(doc.Name)
            drawlinefollow.forget(doc.Name)
            drawhatchfollow.forget(doc.Name)
            drawballoonfollow.forget(doc.Name)
            drawfacefollow.forget(doc.Name)
            from . import drawfamily
            drawfamily.forget(doc.Name)
            for k in [k for k in _ORIG if k[0] == doc.Name]:
                _ORIG.pop(k, None)
            for table in (_TURNS, _FACED, _WAITS, _ON_THEIR_WAY, _DRAWN, _MIDDLES):
                for k in [k for k in table if k[0] == doc.Name]:
                    table.pop(k, None)
            for k in [k for k in _OLDPRINTS if k[0] == doc.Name]:
                _OLDPRINTS.pop(k, None)
            for k in [k for k in _CREC if k[0] == doc.Name]:
                _CREC.pop(k, None)
            from . import drawready
            drawready.forget(doc)
        except Exception as _fw_err:
            _fw_log("drawmaint.py:views forget", _fw_err)

    def slotRecomputedObject(self, obj):
        try:
            if obj.isDerivedFrom("TechDraw::DrawViewPart"):
                page = _page_of(obj)
                if page is not None and getattr(page, "KeepUpdated", True):
                    _store(obj)
                    _DRAWN[obj.Document.Name, obj.Name] = _facing(obj)
                    drawnames.built(obj)
                drawstay.look(obj)
                doc = obj.Document
                name, vname = doc.Name, obj.Name
                from PySide import QtCore
                from . import drawready
                key = (name, id(doc))
                if key not in _CHAMFERS_PENDING:       # one pass for all the views of this recompute
                    _CHAMFERS_PENDING.add(key)
                    QtCore.QTimer.singleShot(0, lambda: drawready.when_drawn(lambda: _chamfers_later(name, doc)))

                def update_marks():
                    _MARKS_PENDING.discard(key + (vname,))
                    if App.listDocuments().get(name) is doc and doc.getObject(vname) is obj:
                        _marks_later(name, vname)
                if key + (vname,) not in _MARKS_PENDING:
                    _MARKS_PENDING.add(key + (vname,))
                    QtCore.QTimer.singleShot(0, lambda: drawready.when_drawn(update_marks))
            elif obj.TypeId == "TechDraw::DrawViewDimension" and not getattr(obj, "SWFrozen", False):
                _remember_last(obj)     # the last value is known before a model edit takes its geometry away
        except Exception as _fw_err:
            _fw_log("drawmaint.py:585", _fw_err)

    def slotBeforeRecomputeDocument(self, doc):
        try:
            _assembly_first(doc)
            _OWN_CHANGE.clear()
            _OWN_CHANGE.update((v.Document.Name, v.Name) for v in _excluded(doc))
        except Exception as _fw_err:
            _fw_log("drawmaint.py:excluded views", _fw_err)

    def slotUndoDocument(self, doc):
        try:
            _keep_lines(doc)
        except Exception as _fw_err:
            _fw_log("drawmaint.py:excluded views", _fw_err)

    slotRedoDocument = slotUndoDocument

    def slotRecomputedDocument(self, doc):
        self.slotUndoDocument(doc)
        try:
            if not any(o.TypeId == "TechDraw::DrawPage" for o in doc.findObjects("TechDraw::DrawPage")):
                check_models(doc)
            else:
                _draw_skipped_later(doc)
        except Exception as _fw_err:
            _fw_log("drawmaint.py:592", _fw_err)

    def slotStartSaveDocument(self, doc, path):
        try:
            if any(o.TypeId == "TechDraw::DrawPage" for o in doc.Objects):
                try:
                    from . import drawsheet
                    drawsheet.fields_current(doc)       # sheets behind the front one saved up to date
                except Exception as _fw_err:
                    _fw_log("drawmaint.py:601", _fw_err)
                try:
                    from . import drawmodeldocs
                    drawmodeldocs.remember(doc)
                except Exception as _fw_err:
                    _fw_log("drawmaint.py:model documents", _fw_err)
                try:
                    from . import drawviews
                    drawviews.held_pages_as_set(doc)
                except Exception as _fw_err:
                    _fw_log("drawmaint.py:held pages", _fw_err)
                remember_values(doc)
                keep_edge_tags(doc)
                store_copies_at_save(doc)       # (0.5.5)
                store_seen_at_save(doc)
                drawnames.store_at_save(doc)
                drawstay.store_at_save(doc)
                drawlinefollow.store_at_save(doc)
                drawhatchfollow.store_at_save(doc)
                drawedgefollow.store_at_save(doc)
                drawballoonfollow.store_at_save(doc)
                drawfacefollow.store_at_save(doc)
                drawedgelooks.store_at_save(doc)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: dimension values at save: %s\n" % error)



# Out-of-date views: SolidWorks crosshatches a view whose model changed while its sheet is not updated
# (Automatically update views off, or held on open) until the view is updated. A view keeps what it was
# projected from (SWModelSig: bounding box, faces and vertices of its sources); a sheet with Update View off shows
# a light hatch over each view whose models no longer match, drawn from the sheet's 1 s tick.
OUT_OF_DATE = {}        # (doc name, view name) -> (xmin, ymin, xmax, ymax) on the sheet


# SolidWorks' Drawing View PM > Automatic View Update > Exclude from automatic update: that view keeps its lines when
# its model changes, shows crosshatched as out of date, and Update View brings it up to date. So here, on sheets that
# update automatically (a sheet with Update View off already holds every view), for a model in its own file: a model in
# the drawing's own file rebuilds together with its views. A file keeps no lines, so an opened drawing shows the model as
# it is. Off: the box is stored but the view updates with its sheet, as before.
EXCLUDE_UPDATE = True


def can_exclude(v):
    """Views of models in other files only."""
    from . import drawviews as DV
    return EXCLUDE_UPDATE and all(o.Document is not v.Document for o in DV.source_shapes(v))


def held(page, v):
    """True when view v on page does not follow its model by itself: its sheet does not update automatically, or
    (EXCLUDE_UPDATE) the view is excluded from automatic update."""
    if not getattr(page, "KeepUpdated", True):
        return True
    return bool(getattr(v, "SWExcludeUpdate", False) and can_exclude(v))


_OWN_CHANGE = set()     # the excluded views that were to be drawn again before their model's rebuild began


def _excluded(model_doc):
    """The excluded views of other files that wait for a rebuild."""
    return [v for d in App.listDocuments().values() if d is not model_doc for v in d.findObjects("TechDraw::DrawViewPart")
            if getattr(v, "SWExcludeUpdate", False) and "Touched" in v.State and can_exclude(v)]


def _assembly_first(doc):
    """An assembly's views list hidden parts of the drawing itself (drawviews.ModelPart), and FreeCAD rebuilds every view
    of a part it has rebuilt. The parts of an excluded view are rebuilt here, before that; the other views follow.
    Not while doc is opening: its file has no lines to keep."""
    from . import drawviews as DV, restorehook
    if restorehook.opening(doc):
        return
    views = [v for v in doc.findObjects("TechDraw::DrawViewPart")]
    kept = [v for v in views if getattr(v, "SWExcludeUpdate", False) and "Touched" not in v.State and can_exclude(v)]
    parts = {o.Name: o for v in kept for o in v.XSource if DV.is_model_part(o) and "Touched" in o.State}
    for o in parts.values():
        o.recompute()
        o.purgeTouched()
    for v in views:
        if parts and v not in kept and any(o.Name in parts for o in v.XSource):
            v.touch()


def _skipped(doc):
    """FreeCAD leaves out of a rebuild everything that depends on an object with an error. So one failed mate kept every
    view of the assembly, and its dimensions, at the old sizes, though the components had changed. What this happened to, as
    (the models with other parts than their hidden parts, those hidden parts (drawviews.ModelPart) whose shape is no longer
    the assembly's, the shapes that half, removed and broken-out sections and mirrored views are drawn from, the views of a
    model without hidden parts)."""
    from . import drawviewbodies, drawviews as DV, restorehook
    if restorehook.opening(doc):
        return [], [], [], []
    failed, counted, parts, shapes, views = {}, {}, [], [], []

    def is_failed(m):
        key = (m.Document.Name, m.Name)
        if key not in failed:
            failed[key] = hasattr(m, "Shape") and any("Invalid" in x.State for x in [m] + m.OutListRecursive) and not m.Shape.isNull()
        return failed[key]
    for o in doc.findObjects("Part::FeaturePython"):
        if DV.is_drawing_shape(o):
            if any(b is not None and b.Document is not doc and is_failed(b) for b in o.Base or []) and DV.is_old(o):
                shapes.append(o)
        elif DV.is_model_part(o) and not drawviewbodies.is_bodies(o) and o.SWModel is not None and is_failed(o.SWModel):
            m = o.SWModel
            kids = DV._children(m)
            key = (m.Document.Name, m.Name)
            if key not in counted:
                counted[key] = m if kids and len(kids) != len(DV.model_parts(doc, m)) else None
            if counted[key] is not None or kids and not same_shape_text(o.Shape, kids[o.SWIndex]):
                parts.append(o)
    for v in doc.findObjects("TechDraw::DrawViewPart"):
        if any(o is not None and o.Document is not doc and hasattr(o, "Shape") and is_failed(o)
               for o in list(v.XSource) + list(v.Source)) and is_out_of_date(v):
            views.append(v)
    return [m for m in counted.values() if m is not None], parts, shapes, views


def draw_skipped(doc):
    """Those are read again one by one, and then what stands on them: views, sections, dimensions. A view that does not
    follow its model by itself keeps its lines, and its shape."""
    from . import drawviews as DV, tdclose
    models, parts, shapes, views = _skipped(doc)
    if not (parts or shapes or views):
        return False
    keep = [v for page in doc.findObjects("TechDraw::DrawPage") for v in views_on(page) if held(page, v)]
    held_names = {x.Name for v in keep for x in [v] + v.InListRecursive if x.Document is doc and not x.isDerivedFrom("TechDraw::DrawPage")}
    if keep:
        shapes = [o for o in shapes if not {x.Name for x in o.InList if x.isDerivedFrom("TechDraw::DrawView")} & held_names]
        views = [v for v in views if v.Name not in held_names]
    if not (parts or shapes or views):
        return False
    after = {v.Name for v in views}
    for m in models:                        # a component came, went, or was hidden or shown
        after |= {x.Name for o in DV.model_parts(doc, m) for x in o.InListRecursive if x.Document is doc}
        parts = [o for o in parts if o.SWModel is not m] + DV.sync_parts(doc, m)
    after |= {x.Name for o in parts + shapes + views for x in o.InListRecursive if x.Document is doc}
    after -= held_names
    after -= {o.Name for o in parts}
    order = [doc.getObject(n) for n in after | {o.Name for o in shapes}]
    order = [o for o in order if o is not None and not o.isDerivedFrom("TechDraw::DrawPage")]
    order.sort(key=lambda o: sum(x.Document is doc for x in o.OutListRecursive))        # what a thing stands on goes first
    solid = [o for o in order if o.isDerivedFrom("Part::Feature")]          # a view is drawn from it
    lines = [o for o in order if o.isDerivedFrom("TechDraw::DrawViewPart")]
    for o in parts + solid:
        o.recompute()
        o.purgeTouched()
    tdclose.finish()                        # TechDraw skips a view whose earlier work still runs
    for o in lines:
        drawnothingleft.redraw(o)
    tdclose.finish()                        # a dimension measures the new lines
    for o in order:
        if o not in lines and o not in solid:
            o.recompute()
    return True


def _draw_skipped_later(doc):
    from PySide import QtCore
    from . import saveas
    key = (doc.Name, id(doc))
    if key in _SKIPPED or not any(_skipped(doc)):
        return
    _SKIPPED.add(key)

    def go(name=doc.Name):
        d = App.listDocuments().get(name)
        if d is doc and (doc.Recomputing or saveas.writing(doc)):
            QtCore.QTimer.singleShot(WAIT_MS, go)
            return
        _SKIPPED.discard(key)
        if d is doc:
            try:
                draw_skipped(doc)
            except Exception as error:
                _fw_log("drawmaint.py:draw_skipped", error)
    QtCore.QTimer.singleShot(0, go)


_SKIPPED = set()        # drawings whose skipped parts are read again in the next turn


def _keep_lines(model_doc):
    """model_doc is rebuilt, and FreeCAD has marked every view of it for a rebuild: not the excluded ones."""
    for v in _excluded(model_doc):
        if (v.Document.Name, v.Name) not in _OWN_CHANGE and _shows(v, model_doc) and v.getVisibleEdges():
            v.purgeTouched()


def views_on(page):
    """The views on a sheet, a projection group's own views in its place."""
    out = []
    for v in page.Views:
        out += list(v.Views) if v.TypeId == "TechDraw::DrawProjGroup" else [v]
    return out


def _page_of(v):
    from . import drawings as D
    return D.page_of(v) or next((p for p in v.InListRecursive if p.isDerivedFrom("TechDraw::DrawPage")), None)


_SIG_CACHE = {}      # (document, object) -> (its shape, its part of the signature): counting faces is slow


def _shape_text(sh):
    bb, points = sh.BoundBox, [w.Point for w in sh.Vertexes]
    corner = App.Vector(bb.XMin, bb.YMin, bb.ZMin)
    return "%.4g,%.4g,%.4g,%.4g,%.4g,%.4g:%d:%d:%.6f" % (
        tuple(round(x, 9) + 0.0 for x in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)) +
        (len(sh.Faces), len(points), sum((p - corner).Length for p in points)))


def same_shape_text(a, b):
    return _same_part("part:" + _shape_text(a), "part:" + _shape_text(b))


def model_signature(v):
    from . import drawviews as DV
    out = []
    for o in DV.source_shapes(v):
        try:
            sh = o.Shape
            key = (o.Document.Name, o.Name)
            got = _SIG_CACHE.get(key)
            if got is None or not DV.same_shape(got[1], sh, got[0]):    # a Shape read is a new copy each time
                got = (DV.SHAPE_GEN[0], sh, "%s:%s" % (o.Name, _shape_text(sh)))
                if len(_SIG_CACHE) > 5000:     # a 301-part drawing has 4 x 301 sources
                    _SIG_CACHE.clear()
                _SIG_CACHE[key] = got
            out.append(got[2])
        except Exception:
            out.append(getattr(o, "Name", "?"))
    return "|".join(out)


def _store(v):
    sig = model_signature(v)
    if "SWModelSig" not in v.PropertiesList:
        v.addProperty("App::PropertyString", "SWModelSig", "FreeCAD", "what the view was projected from",
                      8 | 16, False, True)      # output, no recompute, hidden
    if v.SWModelSig != sig:
        v.SWModelSig = sig
    OUT_OF_DATE.pop((v.Document.Name, v.Name), None)


def _same_part(a, b):
    """Two parts of a signature mean the same shape. The last number says where the corners are: a hole or a fillet of
    another size changes nothing else. Drawings saved before it was added lack it."""
    if a == b:
        return True
    a, b = a.split(":"), b.split(":")
    if a[:4] != b[:4]:
        return False
    return len(a) != 5 or len(b) != 5 or abs(float(a[4]) - float(b[4])) < 1e-4


def is_out_of_date(v):
    sig = getattr(v, "SWModelSig", "")
    if not sig:
        return False
    was, now = sig.split("|"), model_signature(v).split("|")
    return len(was) != len(now) or not all(_same_part(a, b) for a, b in zip(was, now))


_LATER = set()


def _shows(v, model_doc):
    """True when view v shows something of model_doc (directly, or through an assembly that uses it)."""
    from . import asmdrawing, drawviews as DV
    shown = list(DV.source_shapes(v))
    for o in shown:
        d = getattr(o, "Document", None)
        if d is None:
            continue
        if d is model_doc:
            return True
        if DV.is_drawing_shape(o):      # a broken-out or removed section, a mirrored view
            shown += asmdrawing.shown_by(o.Base)
            continue
        m = getattr(o, "SWModel", None)          # an assembly view's model part: the assembly and its parts
        md = getattr(m, "Document", None)
        if md is model_doc:
            return True
        if d is v.Document:
            continue
        try:
            if model_doc in d.getDependentDocuments():
                return True
        except Exception as _fw_err:
            _fw_log("drawmaint.py:686", _fw_err)
    return False


_TOUCH = {}


def update_later(doc, views=()):
    """Recompute drawing doc once, after the model's rebuild has finished (never inside it). views are touched
    then, not now: touched inside the model's rebuild they were drawn again from its shape as it was (bench 11-13)."""
    from . import drawready
    key = (doc.Name, id(doc))
    _TOUCH.setdefault(key, set()).update(v.Name for v in views)
    drawready.model_rebuilt(doc, [v.Name for v in views])       # an export before they are drawn again draws them first
    if key in _LATER:
        return
    _LATER.add(key)
    from PySide import QtCore

    def go(name=doc.Name):
        from . import saveas, tdclose
        d = App.listDocuments().get(name)
        if d is doc and (doc.Recomputing or saveas.writing(doc)):
            QtCore.QTimer.singleShot(WAIT_MS, go)               # a rebuild runs events too, and so does a save
            return
        _LATER.discard(key)
        pending = _TOUCH.pop(key, None)
        if d is not doc or pending is None:                     # closed, or an export has just drawn them
            return
        try:
            objs = [d.getObject(n) for n in pending]
            objs = [o for o in objs if o is not None]
            # TechDraw skips a view whose earlier work still runs and keeps its old lines, so that ends first
            calm = tdclose.finish()
            for o in objs:
                o.touch()
            d.recompute()
            draw_skipped(d)
            if calm:
                drawready.drawn(d, pending)
                return
            # that work took over a minute: the views are drawn once more when it is done
            from . import drawviews as DV
            views = [o for o in objs if o.isDerivedFrom("TechDraw::DrawViewPart")]
            parts = set(o.Name for o in objs if not o.isDerivedFrom("TechDraw::DrawViewPart"))
            if parts:
                views += [v for v in d.Objects if v.isDerivedFrom("TechDraw::DrawViewPart") and v not in views and
                          any(getattr(x, "Name", "") in parts for x in (getattr(v, "XSource", []) or []))]
            for v in views:
                DV._reproject_when_idle(v)
            names = [v.Name for v in views]
            from .restorehook import later_in_document
            later_in_document(d, AGAIN_MS, _again, names)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: drawing update: %s\n" % error)
    QtCore.QTimer.singleShot(0, go)


AGAIN_MS = 2500
WAIT_MS = 200


def updated(doc):
    """drawready: every view that waited for update_later is drawn as its model is now."""
    _TOUCH.pop((doc.Name, id(doc)), None)


def _again(name, names):
    try:
        from . import drawready, tdclose
        d = App.getDocument(name)
        calm = tdclose.finish()
        for n in names:
            v = d.getObject(n)
            if v is not None:
                v.touch()
        d.recompute()
        if calm:
            drawready.drawn(d, names)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: drawing update: %s\n" % error)


def check_models(model_doc=None):
    """Sheets updated automatically: the views whose model changed are made again (SolidWorks' drawing follows
    its model). Sheets with Update View off: marks those views out of date (crosshatched); clears the ones that
    match."""
    from . import drawviewbodies, drawviews as DV
    for doc in App.listDocuments().values():
        stale = []
        for page in [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"]:
            sheet_held = not getattr(page, "KeepUpdated", True)
            for v in views_on(page):
                if not v.isDerivedFrom("TechDraw::DrawViewPart"):
                    continue
                key = (doc.Name, v.Name)
                if not (sheet_held or held(page, v)):
                    OUT_OF_DATE.pop(key, None)
                    # TechDraw re-projects a view only when it is touched itself, not when its model in another
                    # document is rebuilt (bench 11-13: a part edit left the view's old lines, re-centred)
                    if model_doc is not None and _shows(v, model_doc):
                        stale.append(v)
                    continue
                src = DV.source_shapes(v)
                if model_doc is not None and not any(getattr(o, "Document", None) is model_doc for o in src):
                    continue
                drawviewbodies.read_again(v)
                if is_out_of_date(v):
                    try:
                        OUT_OF_DATE[key] = DV.view_box(v)
                    except Exception as _fw_err:
                        _fw_log("drawmaint.py:775", _fw_err)
                else:
                    OUT_OF_DATE.pop(key, None)
        if stale:
            update_later(doc, DV.old_shapes(stale) + stale)


def _changed_while_closed(doc):
    """doc is opened. A view of an assembly is drawn from hidden parts of the drawing itself (drawviews.ModelPart), and the
    file has them as they were when it was saved. FreeCAD reads them again when it opens the assembly too, but not when that
    was open already and has changed since. A shape that the drawing makes itself (drawviews.DrawingShape) stays as it was then in
    any case."""
    from . import drawviewbodies, drawviews as DV
    views = [v for page in doc.findObjects("TechDraw::DrawPage") for v in views_on(page)
             if v.isDerivedFrom("TechDraw::DrawViewPart")]
    kids, old = {}, []
    for o in {o.Name: o for v in views for o in v.XSource}.values():
        if not DV.is_model_part(o) or o.SWModel is None:
            continue
        if drawviewbodies.is_bodies(o):
            if drawviewbodies.out_of_date(o):
                old.append(o)
            continue
        if o.SWModel not in kids:
            now = DV._children(o.SWModel)
            kids[o.SWModel] = now if len(now) == len(DV.model_parts(doc, o.SWModel)) else []
        now = kids[o.SWModel]
        if not now or not same_shape_text(o.Shape, now[o.SWIndex]):
            old.append(o)
    old += [o for o in doc.Objects if DV.is_drawing_shape(o) and (DV.is_old(o) or any(b in old for b in o.Base))]
    if old:                 # (an excluded view is not drawn again with its parts: _assembly_first)
        update_later(doc, old + [v for v in views if any(o in old for o in v.XSource + v.Source)])
    from . import asmdrawing
    asmdrawing.read_changed(doc)


def _draw_held_sheets(name):
    """The file keeps no lines, and FreeCAD draws nothing on a sheet that does not update by itself: opened, it was blank
    until the next Update. Its views are drawn once."""
    from . import drawviews as DV
    doc = App.getDocument(name)
    for page in doc.findObjects("TechDraw::DrawPage"):
        if page.KeepUpdated or getattr(page, "SWDetailing", False):         # (Detailing mode has its own lines)
            continue
        views = [v for v in views_on(page) if v.isDerivedFrom("TechDraw::DrawViewPart") and
                 not (v.getVisibleEdges() or v.getHiddenEdges())]
        if views:
            DV._hold_page(page, views, doc)


_HATCH = {}             # (document name, sheet name) -> {view name: our QGraphicsRectItem}


def paint_out_of_date(page):
    """The crosshatch over the out-of-date views of page's open sheet (our own items, not TechDraw's)."""
    from PySide import QtCore, QtGui, QtWidgets
    from . import drawings as D
    try:
        import TechDrawGui
        scene = _tdscene().scene_for_page(page)
    except Exception:
        scene = None
    if scene is None:
        return
    try:
        import shiboken6 as shiboken
    except Exception:
        try:
            import shiboken2 as shiboken
        except Exception:
            shiboken = None
    mine = _HATCH.setdefault((page.Document.Name, page.Name), {})
    doc = page.Document
    want = {}
    for v in views_on(page):
        if not held(page, v):
            if drawnothingleft.is_empty(v):
                want[v.Name] = drawnothingleft.box(v)
            continue
        box = OUT_OF_DATE.get((doc.Name, v.Name))
        if box is not None:
            want[v.Name] = box
    for name in list(mine):
        it = mine[name]
        alive = shiboken is None or shiboken.isValid(it)
        if not alive or name not in want or it.data(3) != repr(want[name]):
            if alive:
                try:
                    scene.removeItem(it)
                except Exception as _fw_err:
                    _fw_log("drawmaint.py:819", _fw_err)
            del mine[name]
    for name, (a, b, c, d) in want.items():
        if name in mine:
            continue
        p0, p1 = D.to_scene(a - 2, d + 2), D.to_scene(c + 2, b - 2)
        it = QtWidgets.QGraphicsRectItem(QtCore.QRectF(p0, p1).normalized())
        brush = QtGui.QBrush(QtGui.QColor(120, 120, 120, 110), QtCore.Qt.DiagCrossPattern)
        brush.setTransform(QtGui.QTransform().scale(6, 6))
        it.setBrush(brush)
        pen = QtGui.QPen(QtGui.QColor(120, 120, 120, 160))
        pen.setCosmetic(True)
        it.setPen(pen)
        it.setZValue(1e6)
        it.setAcceptedMouseButtons(QtCore.Qt.NoButton)
        it.setAcceptHoverEvents(False)
        it.setData(0, "SWOutOfDate")
        it.setData(3, repr((a, b, c, d)))
        v = doc.getObject(name)
        it.setToolTip(drawnothingleft.text(v) if drawnothingleft.is_empty(v) else
                      "View out of date: Update View brings it up to date")
        scene.addItem(it)
        mine[name] = it
    detailing_notice(page, bool(want))


NOTICE = "SWOutOfDateNotice"
NOTICE_TEXT = "The drawing is out of date: a model has changed since its views were made. Resolve the drawing " \
              "to update it."


def detailing_notice(page, stale=None):
    """Detailing mode: the out-of-date notice across the top of the sheet while a model has changed, with a
    Resolve Drawing button; none otherwise."""
    from PySide import QtWidgets
    from . import drawings as D
    gv = D.page_view(page)
    if gv is None:
        return None
    doc = page.Document
    if stale is None:
        stale = any((doc.Name, v.Name) in OUT_OF_DATE for v in views_on(page))
    on = bool(getattr(page, "SWDetailing", False)) and bool(stale)
    bar = gv.findChild(QtWidgets.QFrame, NOTICE)
    if not on:
        if bar is not None:
            bar.hide()
        return None
    if bar is None:
        bar = QtWidgets.QFrame(gv)
        bar.setObjectName(NOTICE)
        bar.setStyleSheet("QFrame#%s { background: #fff4c2; border: 1px solid #d9b100; }"
                          "QLabel { color: #3a3000; }" % NOTICE)
        lay = QtWidgets.QHBoxLayout(bar)
        lay.setContentsMargins(8, 3, 4, 3)
        label = QtWidgets.QLabel(NOTICE_TEXT, bar)
        label.setObjectName("SWOutOfDateText")
        lay.addWidget(label, 1)
        b = QtWidgets.QPushButton("Resolve Drawing", bar)
        b.setObjectName("SWOutOfDateResolve")
        dname = doc.Name

        def resolve():
            try:
                from . import drawdocprops
                drawdocprops.resolve_drawing(App.getDocument(dname))
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: Resolve Drawing: %s\n" % error)
        b.clicked.connect(resolve)
        lay.addWidget(b)
    bar.setGeometry(0, 0, gv.viewport().width(), bar.sizeHint().height())
    bar.show()
    bar.raise_()
    return bar


# FreeCAD 1.1 does not keep a cosmetic edge's tag in the file: every cosmetic line and circle comes back from an
# opened file with a new tag, so what the add-on keeps by tag (center marks, their anchors, centerlines, sketch
# entities on drawings...) no longer finds its edges. The tags in order are kept at save (SWEdgeTags) and every
# FreeWorks text naming an old tag is given the new one as the file opens.
_UUID = None


def keep_edge_tags(doc):
    for v in doc.Objects:
        try:
            if not v.isDerivedFrom("TechDraw::DrawViewPart"):
                continue
            tags = [e.Tag for e in list(v.CosmeticEdges) + list(getattr(v, "SWHiddenLines", []))]
            if not tags and "SWEdgeTags" not in v.PropertiesList:
                continue
            if "SWEdgeTags" not in v.PropertiesList:
                v.addProperty("App::PropertyStringList", "SWEdgeTags", "FreeCAD", "cosmetic edge tags at save")
                v.setPropertyStatus("SWEdgeTags", ["Hidden"])
            if list(v.SWEdgeTags) != tags:
                savenote.note(v, "SWEdgeTags", tags)
        except Exception as _fw_err:
            _fw_log("drawmaint.py:edgetags", _fw_err)


def restore_edge_tags(doc):
    """Gives every FreeWorks text property naming a cosmetic edge's tag as saved the tag it has now."""
    remap = {}
    for v in doc.Objects:
        try:
            old = list(getattr(v, "SWEdgeTags", []) or [])
            if not old or not v.isDerivedFrom("TechDraw::DrawViewPart"):
                continue
            new = [e.Tag for e in list(v.CosmeticEdges) + list(getattr(v, "SWHiddenLines", []))]
            if len(new) == len(old):
                remap.update({a: b for a, b in zip(old, new) if a != b})
        except Exception as _fw_err:
            _fw_log("drawmaint.py:edgetags", _fw_err)
    return rename_tags(doc, remap, savenote.note)


def rename_tags(doc, remap, write):
    """The tags of cosmetic lines that remap has are other ones now: so they are in all of FreeWorks' text properties. How
    many were changed."""
    import re
    global _UUID
    _UUID = _UUID or re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    if not remap:
        return 0
    drawlinefollow.renamed(doc, remap)
    sub = lambda text: _UUID.sub(lambda m: remap.get(m.group(0), m.group(0)), text)
    n = 0
    for o in doc.Objects:
        for p in o.PropertiesList:
            try:
                t = o.getTypeIdOfProperty(p)
                if t not in ("App::PropertyString", "App::PropertyStringList"):
                    continue
                val = getattr(o, p)
                if t == "App::PropertyString":
                    if _UUID.search(val or "") and sub(val) != val:
                        write(o, p, sub(val))
                        n += 1
                elif any(_UUID.search(x) for x in val):
                    out = [sub(x) for x in val]
                    if out != list(val):
                        write(o, p, out)
                        n += 1
            except Exception as _fw_err:
                _fw_log("drawmaint.py:edgetags", _fw_err)
    return n


def _restored(doc):
    from PySide import QtCore
    name = doc.Name
    from .cleanopen import unchanged
    with unchanged(doc):            # no edit: a drawing only just opened asked to be saved on Close
        try:
            _changed_while_closed(doc)
        except Exception as _fw_err:
            _fw_log("drawmaint.py:parts", _fw_err)
        try:
            restore_edge_tags(doc)      # before anything looks an edge up by its tag
        except Exception as _fw_err:
            _fw_log("drawmaint.py:edgetags", _fw_err)
    QtCore.QTimer.singleShot(1500, lambda: check_models())     # held sheets: which views are out of date
    from .restorehook import later_in_document
    later_in_document(doc, 300, _after_open)
    later_in_document(doc, 0, _draw_held_sheets)


_INSTALLED = []


def _wrap_colors():
    try:
        from . import optionspages as OP
    except Exception:
        return
    old = OP._colors

    def _colors():
        groups = old()
        try:
            rows = groups[0][1]
            if not any(getattr(r, "text", None) == CHANGED_ROW[1] for r in rows):
                at = next((i + 1 for i, r in enumerate(rows) if getattr(r, "text", "") ==
                           "Use specified color for Shaded With Edges mode"), len(rows))
                rows.insert(at, OP.Later(CHANGED_ROW[1], True, CHANGED_ROW[0]))
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Colors option: %s\n" % error)
        return groups
    OP._colors = _colors


def install():
    if _INSTALLED:
        return
    _tdclose()
    from . import drawcopyrefs
    drawcopyrefs.install()               # first: it notes what FreeCAD changes by itself
    _INSTALLED.append(_Observer())
    App.addDocumentObserver(_INSTALLED[0])
    drawstay.install()
    drawnothingleft.install()
    breakkeep.install()
    try:
        from . import drawmodeldocs
        from . import restorehook            # the file has opened (FreeCAD 1.1 has no finish-restore slot)
        drawmodeldocs.install()                         # first: what follows finds the models by their names now
        restorehook.on_restored(_restored)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: changed dimensions on open: %s\n" % error)
    _wrap_colors()
    try:
        from . import drawselfilter              # the Selection Filter toolbar on drawing sheets
        drawselfilter.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing selection filters: %s\n" % error)
    try:
        from . import drawattach                 # annotations attached to views, Hide/Show Annotations
        drawattach.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: annotation attach: %s\n" % error)
    try:
        from . import drawcrop                   # cropped views: moved, picked and dimensioned as a whole
        drawcrop.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: cropped views: %s\n" % error)
    try:
        from . import drawunits                  # dimensions in the drawing's units with another document in front
        drawunits.install()
    except Exception as error:
        _fw_log("drawunits", error)


def _tdclose():
    """tdclose r1: wait for TechDraw's background face work before a document closes (FreeCAD 26.3 crash)."""
    try:
        from . import tdclose
        tdclose.install()
    except Exception as error:
        _fw_log("tdclose", error)


def _cosmeticsafe():
    """Undo, Redo and Cancel put cosmetic lines and the dimensions on them back as they were."""
    try:
        from . import cosmeticsafe
        cosmeticsafe.install()
    except Exception as error:
        _fw_log("cosmeticsafe", error)


def _dimundo():
    """Undo, Redo and Cancel of a change of the part give each dimension its edges back."""
    try:
        from . import dimundo
        dimundo.install()
    except Exception as error:
        _fw_log("dimundo", error)


def _ownfiles():
    """A pasted sheet or picture has its own file in the document, not its original's."""
    try:
        from . import ownfiles
        ownfiles.install()
    except Exception as error:
        _fw_log("ownfiles", error)


_ownfiles()
_cosmeticsafe()
_dimundo()
_tdclose()                                   # also when only this module is imported (headless open/save, checks)


def _tdscene():
    """tdscene r1: TechDraw's sheet scene, with the FreeCAD 26.3 fallback (getSceneForPage fails to wrap there)."""
    from . import tdscene
    return tdscene
