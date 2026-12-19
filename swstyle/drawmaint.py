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

import os

import FreeCAD as App
import FreeCADGui as Gui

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


def is_dangling(dim):
    if getattr(dim, "SWLinearMissing", False) and getattr(dim, "SWLinearOf", ""):
        return True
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
            if sub and not _ref_ok(dim, view, sub):
                return True
    return False


# --------------------------------------------------------------------------- keeping dimensions on their geometry
# TechDraw names a view's edges and points by index, and the indices move when the model changes (a component
# suppressed, a feature added, hidden lines turned on): a dimension would then measure some other edge. SolidWorks
# keeps it on its own edge, or shows it dangling. Each reference keeps a print of its geometry; when the geometry
# at the index is no longer it, the same geometry is looked for elsewhere in the view and the dimension moved there.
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
                k = (round(e.Curve.Center.x + ox, 3), round(e.Curve.Center.y + oy, 3), round(e.Curve.Radius, 3))
            else:
                k = tuple(sorted([(round(a.x + ox, 3), round(a.y + oy, 3)), (round(b.x + ox, 3), round(b.y + oy, 3))]))
            return "%s|%s|%s" % (c, round(e.Length, 3), k)
        if sub.startswith("Vertex"):
            v = view.getVertexByIndex(int(sub[6:]))
            if v is None:
                return None
            return "Vertex|%s|%s" % (round(v.Point.x + ox, 3), round(v.Point.y + oy, 3))
    except Exception:
        return None
    return None


# 1099: TechDraw draws a view centred on the box of what it shows, so when that box changes (a plate made longer)
# every edge of the view moves, and a print in view coordinates no longer matched: the Ø dimension of hole A took
# hole B, which now sat where A had been in the view. Prints add the view's centre in model terms. A view whose
# drawing is not yet redone (its edges computed in the background) keeps the centre it was drawn with.
_ORIG = {}          # (document, view) -> {"o": (x, y) the drawn edges are centred on, "g": what was drawn}


def _drawn_sig(view):
    try:
        es = list(view.getVisibleEdges() or []) + list(view.getHiddenEdges() or [])
    except Exception:
        return None
    if not es:
        return None
    try:
        xs, ys = [], []
        for e in es:
            bb = e.BoundBox
            xs += [bb.XMin, bb.XMax]
            ys += [bb.YMin, bb.YMax]
        return (len(es), round(min(xs), 3), round(max(xs), 3), round(min(ys), 3), round(max(ys), 3))
    except Exception:
        return (len(es),)


def _live_origin(view):
    try:
        p = view.projectPoint(view.getGeometricCenter(), False)
        x, y = p.x, p.y
        rot = float(getattr(view, "Rotation", 0) or 0)
        if abs(rot) > 1e-9:             # the drawn edges are turned about the view centre, the centre is not
            import math
            r = math.radians(rot)
            x, y = x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r)
        return (x, y)
    except Exception:
        return None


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
        moved = rec is not None and (abs(live[0] - rec["o"][0]) > 1e-6 or abs(live[1] - rec["o"][1]) > 1e-6)
        if moved and sig is not None and sig == rec["g"]:
            o = rec["o"]                # the box changed but the view is not drawn again yet: as it was drawn
        else:
            o = live
            _ORIG[key] = {"o": live, "g": sig}
    if _PASS.get("on"):
        _PASS[pk] = o
    return o


# 1099: prints in model terms are stored with a leading "@". Prints without it come from an older FreeWorks
# (view coordinates); they are read in model terms with the view centre at the first look of this session, and
# kept as read (_OLDPRINTS), not written back: opening and closing an older drawing does not make it modified.
_OLDPRINTS = {}     # (document, dimension) -> (stored prints, the same in model terms)


def _encoded(prints):
    return ["@" + p if p else "" for p in prints]


def _decoded(dim, raw, names):
    if all(not p or p.startswith("@") for p in raw):
        return [p[1:] if p else p for p in raw]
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
    for (v, _s), p in zip(names, raw):
        if p.startswith("@"):
            out.append(p[1:])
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
            return "Vertex|%s|%s" % (round(float(length) + ox, 3), round(float(rest) + oy, 3))
        k = ast.literal_eval(rest)
        if kind == "Circle":
            k = (round(k[0] + ox, 3), round(k[1] + oy, 3), k[2])
        else:
            k = tuple(sorted([(round(a + ox, 3), round(b + oy, 3)) for a, b in k]))
        return "%s|%s|%s" % (kind, length, k)
    except Exception:
        return pr


def _kind(pr):
    return pr.split("|")[0] if pr else ""



# 1096: an edge under a dimension's old index that was ALREADY in the view before the edit (under another
# index) is another edge (hole B's circle after hole A was deleted), not the picked edge changed by a model
# edit: the dimension goes dangling, as in SolidWorks. A changed edge (hole moved or bigger, plate longer) is
# new to the view and still counts as the same edge, as before. Each view keeps the prints of its edges as
# they were at the last look (cur) and at the look before it changed (prev).
_VIEWS = {}         # (document, view) -> {"cur": frozenset of prints, "prev": frozenset or None}
_PASS = {}          # view key -> prints, while one dangling() pass runs (each view read once per pass)


def _all_prints(view):
    out = set()
    o = _origin(view)
    for kind, get in (("Edge", view.getEdgeByIndex), ("Vertex", view.getVertexByIndex)):
        i = 0
        while i < 100000:
            try:
                ok = get(i) is not None
            except Exception:
                ok = False
            if not ok:
                break
            pr = _print(view, "%s%d" % (kind, i), o)
            if pr:
                out.add(pr)
            i += 1
    return frozenset(out)


def _before(view):
    """The view's prints before its last change, or None when not known (first look since opening)."""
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
        _VIEWS[key] = {"cur": now, "prev": None}
        return None
    if rec["cur"] != now:
        rec["prev"], rec["cur"] = rec["cur"], now
    return rec["prev"]


def _changed_edge(view, pr, sub):
    """1096: the one edge of the view that is new since the edit (not there before) and is the same kind and size
    as the picked one: the picked edge moved (a hole moved 10 mm; the hole next to it took its index). None when
    not known, none, or more than one (then the dimension goes dangling)."""
    prev = _before(view)
    if prev is None or not pr:
        return None
    kind = _kind(pr)
    try:
        size = pr.split("|", 2)[1] if kind != "Circle" else pr.rsplit(",", 1)[-1]
    except Exception:
        return None
    what = "Vertex" if sub.startswith("Vertex") else "Edge"
    if what == "Vertex":
        return None                     # a point has no size to tell it by
    found = []
    o = _origin(view)
    i = 0
    while i < 100000:
        name = "%s%d" % (what, i)
        try:
            ok = view.getEdgeByIndex(i) is not None
        except Exception:
            ok = False
        if not ok:
            break
        got = _print(view, name, o)
        if got and got not in prev and _kind(got) == kind:
            try:
                same = (got.rsplit(",", 1)[-1] == size) if kind == "Circle" else (got.split("|", 2)[1] == size)
            except Exception:
                same = False
            if same:
                found.append(name)
                if len(found) > 1:
                    return None
        i += 1
    return found[0] if found else None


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
    x, y = q.x, q.y
    rot = float(getattr(view, "Rotation", 0) or 0)
    if abs(rot) > 1e-9:
        import math
        r = math.radians(rot)
        x, y = x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r)
    return x, y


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


def _model_of(view, sub, now):
    """(owner, name) of the source element behind the view's edge or point sub (print now) when it is on a pattern
    copy, else None."""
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
            hits = []
            if kind == "Vertex":
                for i, w in enumerate(shape.Vertexes, 1):
                    x, y = _model_xy(view, w.Point)
                    if abs(x - k[0]) <= tol and abs(y - k[1]) <= tol:
                        hits.append("Vertex%d" % i)
            else:
                for i, e in enumerate(shape.Edges, 1):
                    if not _edge_matches(view, e, kind, k, tol):
                        continue
                    hits.append("Edge%d" % i)
            hits = [h for h in hits if persistrefs.copy_info(shape, h, cache, owner) is not None]
            if len(hits) > 1:
                # several model elements draw as this one line (a boss's top and bottom rims in a top view): the
                # one nearest the viewer is the one drawn visible
                try:
                    d = view.Direction
                    def depth(h):
                        el = shape.getElement(h)
                        c = el.Curve.Center if hasattr(el, "Curve") and hasattr(el.Curve, "Center") else \
                            (el.Point if hasattr(el, "Point") else el.CenterOfMass)
                        return c.dot(d)
                    best = max(hits, key=depth)
                    if sum(1 for h in hits if abs(depth(h) - depth(best)) < 1e-6) == 1:
                        hits = [best]
                except Exception:
                    pass
            if len(hits) == 1:
                return owner, hits[0]
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_model_of", _fw_err)
    return None


def _edge_matches(view, e, kind, k, tol):
    c = type(e.Curve).__name__
    if kind == "Circle":
        if c != "Circle" or abs(e.Curve.Radius - k[2]) > tol:
            return False
        x, y = _model_xy(view, e.Curve.Center)
        return abs(x - k[0]) <= tol and abs(y - k[1]) <= tol
    if kind != c or len(e.Vertexes) < 2:
        return False
    ends = sorted([_model_xy(view, e.Vertexes[0].Point), _model_xy(view, e.Vertexes[-1].Point)])
    return all(abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol for a, b in zip(ends, k))


def _copy_rec(view, sub, pr):
    """The saved form of what copy the reference is on: [owner name, copy digits, sub, print], or "" """
    import json
    try:
        from . import persistrefs
        if not pr or not hasattr(persistrefs, "copy_digits"):
            return ""
        hit = _model_of(view, sub, pr)
        if hit is None:
            return ""
        owner, name = hit
        rec = persistrefs.copy_digits(owner, owner.Shape, name, {})
        return json.dumps([owner.Name, rec, sub, pr]) if rec is not None else ""
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_copy_rec", _fw_err)
        return ""


def _copy_follow(view, sub, pr, text):
    """(0.5.5) The view's edge (or point) of the same pattern copy when the pattern's counts changed: its sub name,
    "gone", or None (no record, counts unchanged, or not proven: the older rules decide)."""
    import json
    try:
        from . import persistrefs
        if not text or not hasattr(persistrefs, "follow_digits"):
            return None
        oname, rec, ssub, spr = json.loads(text)
        if ssub != sub or spr != pr:
            return None             # saved with another reference (stale)
        owner = None
        try:
            from . import drawviews as _dv
            for o in _dv.source_shapes(view):
                if getattr(o, "Name", None) == oname:
                    owner = o           # (the part can be in another document: the view's own source)
                    break
        except Exception:
            owner = None
        if owner is None:
            owner = view.Document.getObject(oname)
        if owner is None:
            return None
        same_counts = not persistrefs.digits_changed(rec, owner)
        if same_counts and (_print(view, sub) or "") == pr:
            return None         # nothing changed for it
        # (0.5.5 r2) counts unchanged but its edge changed (a spacing edit while the drawing was closed): the same
        # copy number, found again; it must still be the same size (no other kind of element)
        got = persistrefs.follow_digits(rec, owner, owner.Shape, "", {})
        if got in (None, "gone"):
            return got
        el = owner.Shape.getElement(got)
        kind = _kind(pr)
        o = _origin(view)
        what = "Vertex" if sub.startswith("Vertex") else "Edge"
        found = []
        try:
            top = 2 * (len(view.getVisibleEdges() or []) + len(view.getHiddenEdges() or [])) + 16
        except Exception:
            top = 400
        if what == "Vertex":
            top = 4 * top
        for i in range(top):
            # (an index can be empty while others after it are not: no stop at the first gap)
            name = "%s%d" % (what, i)
            try:
                ok = (view.getVertexByIndex(i) if what == "Vertex" else view.getEdgeByIndex(i)) is not None
            except Exception:
                ok = False
            if not ok:
                continue
            p = _print(view, name, o)
            if p and _kind(p) == kind and (what == "Vertex" or not same_counts or p.split("|")[1] == pr.split("|")[1]):
                import ast
                if what == "Vertex":
                    x, y = _model_xy(view, el.Point)
                    k = tuple(float(t) for t in p.split("|")[1:3])
                    if abs(x - k[0]) <= 2e-3 and abs(y - k[1]) <= 2e-3:
                        found.append(name)
                elif _edge_matches(view, el, kind, ast.literal_eval(p.split("|", 2)[2]), 2e-3):
                    found.append(name)
        if len(found) > 1 and len({_print(view, n, o) for n in found}) == 1:
            # (0.5.5 follow-up) the copy's edge lies exactly on another of the same copy in this view (a Fillet's
            # outer rim over the boss's foot, seen from the top): one and the same line on the sheet, so either is
            # the dimension's edge (the value and the place cannot differ); the lowest view index, as the pick tool
            return sorted(found, key=lambda n: int(n[len(what):]))[0]
        return found[0] if len(found) == 1 else None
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
    kind = "Vertex" if sub.startswith("Vertex") else "Edge"
    o = _origin(view)
    i = 0
    while i < 100000:
        name = "%s%d" % (kind, i)
        try:
            ok = (view.getVertexByIndex(i) if kind == "Vertex" else view.getEdgeByIndex(i)) is not None
        except Exception:
            ok = False
        if not ok:
            return None
        if _print(view, name, o) == pr:
            return name
        i += 1
    return None


def _sources(names):
    """The shapes the referenced views draw (their Source names), to tell a model edit from a shape swap."""
    out = []
    for view, _s in names:
        try:
            out += [o.Name for o in list(view.Source or []) + list(getattr(view, "XSource", []) or [])]
        except Exception as _fw_err:
            _fw_log("drawmaint.py:sources", _fw_err)
    return ",".join(sorted(set(out)))


def shape_swapped(view):
    """view is about to draw another shape (a broken-out section on, or off again): its dimensions must not take
    whatever edge now has their index as an edit of their own (a 120 edge became a 15.25 piece); they find their
    geometry again, else show dangling, as SolidWorks does."""
    for dim in view.Document.Objects:
        if dim.TypeId != "TechDraw::DrawViewDimension" or "SWRefSource" not in dim.PropertiesList:
            continue
        if any(v is view for v, _s in (dim.References2D or [])):
            dim.SWRefSource = ""


def keep_references(dim):
    """Keeps dim on the geometry it was put on (see above). Returns "ok", "moved" or "dangling".
    Only its own bookkeeping (SWRefPrints, SWRefSource) changed: the dimension is left as untouched as it was,
    so a rebuilt drawing does not ask "rebuild before saving?" at every Ctrl+S (it ran after each recompute)."""
    was = "Touched" in (dim.State or [])
    state = _keep_references(dim)
    if state != "moved" and not was and "Touched" in (dim.State or []):
        try:
            dim.purgeTouched()
        except Exception as _fw_err:
            _fw_log("drawmaint.py:keep_references purge", _fw_err)
    return state


def _keep_references(dim):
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
    swapped = dim.SWRefSource != src            # another shape in the view (a broken-out section): no model edit
    for v in {id(v): v for v, _s in names if v is not None}.values():
        # 1096: the view's edges as they are now, for the next edit (once per dangling() pass; a single
        # call outside a pass reads the view only when it has no record yet, or in the fallback below)
        if _PASS.get("on") or (v.Document.Name, v.Name) not in _VIEWS:
            _before(v)
    old = _decoded(dim, raw, names)
    if len(old) != len(names):                  # first look (or references changed): remember what they are on
        first = [_print(v, s) or "" for v, s in names]
        dim.SWRefPrints = _encoded(first)
        dim.SWRefSource = src
        if follow_on():
            _store_copies(dim, [_copy_rec(v, s, p) if v is not None else "" for (v, s), p in zip(names, first)],
                          write=True)
        return "ok"
    crecs = _copies_of(dim) if follow_on() else []
    if follow_on() and len(crecs) != len(names) and all(
            v is not None and (_print(v, s) or "") == p for (v, s), p in zip(names, old)):
        # (0.5.5) an older dimension, unchanged: what copies it is on, learned now (kept until saved)
        crecs = [_copy_rec(v, s, p) if p else "" for (v, s), p in zip(names, old)]
        _store_copies(dim, crecs)
    crecs = crecs if len(crecs) == len(names) else [""] * len(names)
    new_crecs = list(crecs)
    new_names, prints, state = [], [], "ok"
    for i_, ((view, sub), pr) in enumerate(zip(names, old)):
        if follow_on() and crecs[i_] and view is not None and not swapped:
            fol = _copy_follow(view, sub, pr, crecs[i_])
            if fol == "gone":                   # its pattern copy is gone: dangling, as SOLIDWORKS
                new_names.append(sub)
                prints.append(pr)
                state = "dangling"
                continue
            if fol is not None:                 # the same pattern copy, wherever it is now
                np_ = _print(view, fol) or pr
                new_names.append(fol)
                prints.append(np_)
                if fol != sub:
                    state = "moved" if state != "dangling" else state
                import json
                d = json.loads(crecs[i_])
                new_crecs[i_] = json.dumps([d[0], d[1], fol, np_])     # the digits stay the picked copy's
                continue
        now = _print(view, sub) if view is not None and sub else None
        if not pr or now == pr:
            new_names.append(sub)
            prints.append(now or pr)
            continue
        there = _find(view, pr, sub) if view is not None else None
        if there is not None:                   # the same geometry under another index: follow it
            new_names.append(there)
            prints.append(pr)
            state = "moved"
            continue
        if not swapped and now and _kind(now) == _kind(pr) and (not sub.startswith("Edge") or _kind(pr) != "Line" or
                                                                _direction(view, sub) is not None) \
                and not _seen_before(view, now, pr) and (_before(view) is not None or _in_place(pr, now)
                     or (not _on_copy(view, sub, now) and not _was_copy_size(view, pr))):
            new_names.append(sub)               # the model edited (a length, a radius): the same edge changed
            prints.append(now)
            continue
        there = None if swapped or view is None else _changed_edge(view, pr, sub)
        if there is not None:                   # 1096: its edge moved (a hole moved) and another took its index
            new_names.append(there)
            prints.append(_print(view, there) or pr)
            state = "moved"
            continue
        new_names.append(sub)
        prints.append(pr)
        state = "dangling"
    if state == "moved":
        it = iter(new_names)
        fixed = []
        for view, subs in refs:
            if isinstance(subs, (list, tuple)):
                fixed.append((view, [next(it) for _s in subs]))
            else:
                fixed.append((view, next(it)))
        dim.References2D = fixed
    if list(old) != list(prints):               # the same again: no write (it set the drawing modified)
        dim.SWRefPrints = _encoded(prints)      # (an older drawing keeps its old prints until a real change)
        if follow_on():
            for i_, (pa, pb) in enumerate(zip(old, prints)):
                if pa != pb and new_crecs[i_] == crecs[i_]:
                    # changed by a model edit, not by a count change: the record goes with the new print
                    try:
                        import json
                        d = json.loads(crecs[i_]) if crecs[i_] else None
                        new_crecs[i_] = json.dumps([d[0], d[1], new_names[i_], pb]) if d else \
                            _copy_rec(names[i_][0], new_names[i_], pb)
                    except Exception:
                        new_crecs[i_] = ""
    if follow_on() and new_crecs != crecs:
        _store_copies(dim, new_crecs, write=COPIES in dim.PropertiesList)
    if state != "dangling" and dim.SWRefSource != src:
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
        if tuple(round(c, 3) for c in tuple(vo.Color)[:3]) != colour:
            vo.Color = colour
    elif "SWDangleColor" in dim.PropertiesList:
        try:
            vo.Color = tuple(float(c) for c in dim.SWDangleColor.split(","))
        except Exception as _fw_err:
            _fw_log("drawmaint.py:279", _fw_err)
        dim.removeProperty("SWDangleColor")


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
        text = ("%." + str(prec) + "f") % dim.SWLastValue
        if "w" in m.group(0).lower():
            text = text.rstrip("0").rstrip(".") if "." in text else text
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


def _remember_last(dim):
    """Keep a good dimension's value (SWLastValue) at each recompute, for _keep_value."""
    if dim.Arbitrary or is_dangling(dim):
        return
    v = dim.getRawValue()
    if abs(v) > 1e-9:
        if "SWLastValue" not in dim.PropertiesList:
            dim.addProperty("App::PropertyFloat", "SWLastValue", "FreeCAD", "last value on its geometry")
            dim.setPropertyStatus("SWLastValue", "Hidden")
        if abs(dim.SWLastValue - v) > 1e-9:
            dim.SWLastValue = v


def dangling(doc):
    """The drawing's dangling dimensions (drawn in the dangling colour, or hidden with Hide dangling dimensions
    and annotations; the others back as they were). Dimensions follow their geometry first (keep_references),
    and balloons of suppressed components are hidden (component_annotations)."""
    _PASS.clear()
    _PASS["on"] = True                  # each view's edges read once in this pass
    try:
        return _dangling(doc)
    finally:
        _PASS.clear()


def _dangling(doc):
    out = []
    hide = hide_dangling(doc)
    for o in doc.Objects:
        if o.TypeId != "TechDraw::DrawViewDimension":
            continue
        try:
            drawn = all(v is not None and (v.getVisibleEdges() or v.getHiddenEdges())
                        for v, _s in (o.References2D or []))
        except Exception:
            drawn = False
        # Linear diameter endpoints are managed as a pair by drawdimtools.
        # The general matcher can attach a missing endpoint to another hole.
        state = keep_references(o) if drawn and not getattr(o, "SWLinearOf", "") else "ok"
        bad = state == "dangling" or is_dangling(o)
        _keep_value(o, bad)
        _paint(o, bad and not hide)
        _hide(o, bad and hide)
        if bad:
            out.append(o)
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
        name = getattr(b, "SWBalloonComponent", "") or ""
        if not name or getattr(b, "SWAnnotation", "") != "Balloon":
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
    doc.saveCopy(path)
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
        o.SWSavedValue = v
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
    doc.recompute()
    mark_changed(doc)


def _marks_later(name, vname):
    try:
        from . import drawannot
        v = App.getDocument(name).getObject(vname)
        if v is not None and getattr(v, "SWCenterMarkAnchors", None) and drawannot.follow_center_marks(v):
            v.Document.recompute([v])
    except Exception as _fw_err:
        _fw_log("drawmaint.py:557", _fw_err)
    try:
        from . import drawannot
        doc = App.getDocument(name)
        # placed hole callouts follow their holes when the view redraws (a signature per callout: no loop)
        if any(getattr(o, "SWHoleCallout", False) for o in doc.Objects):
            drawannot.refresh_hole_callouts(doc)
    except Exception as _fw_err:
        _fw_log("drawmaint.py:_marks_later callouts", _fw_err)


_CHAMFERS_PENDING = set()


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
            for k in [k for k in _ORIG if k[0] == doc.Name]:
                _ORIG.pop(k, None)
            for k in [k for k in _OLDPRINTS if k[0] == doc.Name]:
                _OLDPRINTS.pop(k, None)
            for k in [k for k in _CREC if k[0] == doc.Name]:
                _CREC.pop(k, None)
        except Exception as _fw_err:
            _fw_log("drawmaint.py:views forget", _fw_err)

    def slotRecomputedObject(self, obj):
        try:
            if obj.isDerivedFrom("TechDraw::DrawViewPart"):
                page = _page_of(obj)
                if page is not None and getattr(page, "KeepUpdated", True):
                    _store(obj)         # (an excluded view recomputes only when Update View touches it)
                doc = obj.Document
                name, vname = doc.Name, obj.Name
                from PySide import QtCore
                key = (name, id(doc))
                if key not in _CHAMFERS_PENDING:       # one pass for all the views of this recompute
                    _CHAMFERS_PENDING.add(key)
                    QtCore.QTimer.singleShot(0, lambda: _chamfers_later(name, doc))

                def update_marks():
                    if App.listDocuments().get(name) is doc and doc.getObject(vname) is obj:
                        _marks_later(name, vname)
                QtCore.QTimer.singleShot(0, update_marks)
            elif obj.TypeId == "TechDraw::DrawViewDimension" and not getattr(obj, "SWFrozen", False):
                _remember_last(obj)     # the last value is known before a model edit takes its geometry away
        except Exception as _fw_err:
            _fw_log("drawmaint.py:585", _fw_err)

    def slotRecomputedDocument(self, doc):
        try:
            if not any(o.TypeId == "TechDraw::DrawPage" for o in doc.findObjects("TechDraw::DrawPage")):
                check_models(doc)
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
                remember_values(doc)
                keep_edge_tags(doc)
                store_copies_at_save(doc)       # (0.5.5)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: dimension values at save: %s\n" % error)



# Out-of-date views: SolidWorks crosshatches a view whose model changed while its sheet is not updated
# (Automatically update views off, or held on open) until the view is updated. A view keeps what it was
# projected from (SWModelSig: bounding box, faces and vertices of its sources); a sheet with Update View off shows
# a light hatch over each view whose models no longer match, drawn from the sheet's 1 s tick.
OUT_OF_DATE = {}        # (doc name, view name) -> (xmin, ymin, xmax, ymax) on the sheet


# SolidWorks' Drawing View PM > Automatic View Update > Exclude from automatic update: that view keeps its lines when
# its model changes, shows crosshatched as out of date, and Update View brings it up to date. On: so here, on sheets
# that update automatically (a sheet with Update View off already holds every view). Off (as shipped): the box is
# stored but the view updates with its sheet, as before.
EXCLUDE_UPDATE = False


def held(page, v):
    """True when view v on page does not follow its model by itself: its sheet does not update automatically, or
    (EXCLUDE_UPDATE) the view is excluded from automatic update."""
    if not getattr(page, "KeepUpdated", True):
        return True
    return bool(EXCLUDE_UPDATE and getattr(v, "SWExcludeUpdate", False))


def _page_of(v):
    try:
        p = v.findParentPage()
        if p is not None:
            return p
    except Exception as _fw_err:
        _fw_log("drawmaint.py:621", _fw_err)
    return next((p for p in v.InListRecursive if p.isDerivedFrom("TechDraw::DrawPage")), None)


_SIG_CACHE = {}      # (document, object) -> (its shape, its part of the signature): counting faces is slow


def model_signature(v):
    from . import drawviews as DV
    out = []
    for o in DV.source_shapes(v):
        try:
            sh = o.Shape
            key = (o.Document.Name, o.Name)
            got = _SIG_CACHE.get(key)
            if got is None or not DV.same_shape(got[1], sh, got[0]):    # a Shape read is a new copy each time
                bb = sh.BoundBox
                got = (DV.SHAPE_GEN[0], sh, "%s:%.4g,%.4g,%.4g,%.4g,%.4g,%.4g:%d:%d" % (
                    o.Name, bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax, len(sh.Faces), len(sh.Vertexes)))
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


def is_out_of_date(v):
    sig = getattr(v, "SWModelSig", "")
    return bool(sig) and sig != model_signature(v)


_LATER = set()


def _shows(v, model_doc):
    """True when view v shows something of model_doc (directly, or through an assembly that uses it)."""
    from . import drawviews as DV
    for o in DV.source_shapes(v):
        d = getattr(o, "Document", None)
        if d is None:
            continue
        if d is model_doc:
            return True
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
    key = (doc.Name, id(doc))
    _TOUCH.setdefault(key, set()).update(v.Name for v in views)
    if key in _LATER:
        return
    _LATER.add(key)
    from PySide import QtCore

    def go(name=doc.Name):
        _LATER.discard(key)
        pending = _TOUCH.pop(key, ())
        d = App.listDocuments().get(name)
        if d is not doc:
            return
        try:
            objs = [d.getObject(n) for n in pending]
            objs = [o for o in objs if o is not None]
            for o in objs:
                o.touch()
            d.recompute()
            # the views drawn from them: projected once more when idle, as TechDraw skips a view's projection
            # while the one started by the model's own rebuild still runs (and keeps its old lines)
            from . import drawviews as DV
            views = [o for o in objs if o.isDerivedFrom("TechDraw::DrawViewPart")]
            parts = set(o.Name for o in objs if not o.isDerivedFrom("TechDraw::DrawViewPart"))
            if parts:
                views += [v for v in d.Objects if v.isDerivedFrom("TechDraw::DrawViewPart") and v not in views and
                          any(getattr(x, "Name", "") in parts for x in (getattr(v, "XSource", []) or []))]
            for v in views:
                DV._reproject_when_idle(v)
            names = [v.Name for v in views]
            # and once more a little later: without isWaitingForHlr (bench) the idle test above cannot tell that
            # the first projection still runs, and that one was made from the model as it was
            from .restorehook import later_in_document
            later_in_document(d, AGAIN_MS, _again, names)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: drawing update: %s\n" % error)
    QtCore.QTimer.singleShot(0, go)


AGAIN_MS = 2500


def _again(name, names):
    try:
        d = App.getDocument(name)
        for n in names:
            v = d.getObject(n)
            if v is not None:
                v.touch()
        d.recompute()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: drawing update: %s\n" % error)


def check_models(model_doc=None):
    """Sheets updated automatically: the views whose model changed are made again (SolidWorks' drawing follows
    its model). Sheets with Update View off: marks those views out of date (crosshatched); clears the ones that
    match."""
    from . import drawviews as DV
    for doc in App.listDocuments().values():
        stale = []
        for page in [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"]:
            sheet_held = not getattr(page, "KeepUpdated", True)
            for v in page.Views:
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
                if is_out_of_date(v):
                    try:
                        OUT_OF_DATE[key] = DV.view_box(v)
                    except Exception as _fw_err:
                        _fw_log("drawmaint.py:775", _fw_err)
                else:
                    OUT_OF_DATE.pop(key, None)
        if stale:
            update_later(doc, stale)


_HATCH = {}             # id(scene) -> {view name: our QGraphicsRectItem}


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
    mine = _HATCH.setdefault(id(scene), {})
    doc = page.Document
    want = {}
    for v in page.Views:
        if not held(page, v):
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
        it.setToolTip("View out of date: Update View brings it up to date")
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
        stale = any((doc.Name, v.Name) in OUT_OF_DATE for v in page.Views)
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
            tags = [e.Tag for e in v.CosmeticEdges]
            if not tags and "SWEdgeTags" not in v.PropertiesList:
                continue
            if "SWEdgeTags" not in v.PropertiesList:
                v.addProperty("App::PropertyStringList", "SWEdgeTags", "FreeCAD", "cosmetic edge tags at save")
                v.setPropertyStatus("SWEdgeTags", ["Hidden"])
            if list(v.SWEdgeTags) != tags:
                v.SWEdgeTags = tags
        except Exception as _fw_err:
            _fw_log("drawmaint.py:edgetags", _fw_err)


def restore_edge_tags(doc):
    """Gives every FreeWorks text property naming a cosmetic edge's tag as saved the tag it has now."""
    import re
    global _UUID
    _UUID = _UUID or re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    remap = {}
    for v in doc.Objects:
        try:
            old = list(getattr(v, "SWEdgeTags", []) or [])
            if not old or not v.isDerivedFrom("TechDraw::DrawViewPart"):
                continue
            new = [e.Tag for e in v.CosmeticEdges]
            if len(new) == len(old):
                remap.update({a: b for a, b in zip(old, new) if a != b})
        except Exception as _fw_err:
            _fw_log("drawmaint.py:edgetags", _fw_err)
    if not remap:
        return 0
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
                        setattr(o, p, sub(val))
                        n += 1
                elif any(_UUID.search(x) for x in val):
                    out = [sub(x) for x in val]
                    if out != list(val):
                        setattr(o, p, out)
                        n += 1
            except Exception as _fw_err:
                _fw_log("drawmaint.py:edgetags", _fw_err)
    return n


def _restored(doc):
    from PySide import QtCore
    name = doc.Name
    try:
        restore_edge_tags(doc)      # before anything looks an edge up by its tag
    except Exception as _fw_err:
        _fw_log("drawmaint.py:edgetags", _fw_err)
    QtCore.QTimer.singleShot(1500, lambda: check_models())     # held sheets: which views are out of date
    from .restorehook import later_in_document
    later_in_document(doc, 300, _after_open)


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
    _INSTALLED.append(_Observer())
    App.addDocumentObserver(_INSTALLED[0])
    try:
        from . import restorehook            # the file has opened (FreeCAD 1.1 has no finish-restore slot)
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


def _tdclose():
    """tdclose r1: wait for TechDraw's background face work before a document closes (FreeCAD 26.3 crash)."""
    try:
        from . import tdclose
        tdclose.install()
    except Exception as error:
        _fw_log("tdclose", error)


_tdclose()                                   # also when only this module is imported (headless open/save, checks)


def _tdscene():
    """tdscene r1: TechDraw's sheet scene, with the FreeCAD 26.3 fallback (getSceneForPage fails to wrap there)."""
    from . import tdscene
    return tdscene
