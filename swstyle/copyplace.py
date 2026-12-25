# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which copy of a pattern a pick is on, in a part from an older version (0.5.5, reliable edits).

The patterns of older versions gave the first copy the seed's names, and each other copy a chance number that is new at
the next rebuild. copynames gives the copies names that stay, but the first one keeps the seed's (its PlainCopy), and at
the first rebuild after the file was opened the others still have the old ones. A fillet on such a copy stayed where it
was when the seed, the spacing or the skipped copies changed, and that is another copy's place then.

There the pick is known by its place: find() says which copy of which pattern it is on and what it is on the seed, now()
where that is after a change. An element that a later feature changed is not found; the other rules have it then.

The seed's plain names are not always on the first copy. FreeCAD gives them to the copy it comes to first when it walks
round a face, which can be another one at the next rebuild. As long as a pattern has not got names of its own (CopyRules
2), a name that only one element has does not tell the copy either. learn() then takes the place too, also for an edge
that a later feature made shorter: it lies on the seed's edge, moved to the copy.
"""
import FreeCAD as App
import Part

_FW_SEEN = set()
SEED = 0


def _fw_log(site, err):
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _older(obj):
    """A pattern or Mirror of FreeWorks with copies that are not told by their names."""
    rules = getattr(obj, "CopyRules", None)
    return rules is not None and bool(getattr(obj, "SWStyleKind", "")) and \
        (rules < 3 or bool(getattr(obj, "PlainCopy", ""))) and not getattr(obj, "Suppressed", False)


def _history(owner):
    """owner and what it was made on, the last one first."""
    out = []
    while owner is not None and len(out) < 1000:
        out.append(owner)
        owner = getattr(owner, "BaseFeature", None)
    return out


def _patterns(owner, cache):
    key = ("copyplace", owner.Document.Name, owner.Name)
    if key not in cache:
        cache[key] = [o for o in _history(owner) if _older(o)]
    return cache[key]


def needed(owner, rec, cache):
    """rec, what the history says of a pick on owner, does not say on which copy it is. (A name that two edges have, told
    apart by the faces beside them: in an older file those can have one of the chance numbers.)"""
    olds = _patterns(owner, cache)
    return bool(olds) and (not rec["u"] or ((rec["c"] or rec["n"] > 1) and any(o.CopyRules < 3 for o in olds)))


def _unsettled(owner, cache):
    return any(o.CopyRules < 3 for o in _patterns(owner, cache))


def learn(owner, rec, shape, sub, cache):
    """What rec["v"] is to be for the pick sub on shape, owner's: the way to it by its place, or None: its name does."""
    must = needed(owner, rec, cache)
    if not must and not _unsettled(owner, cache):
        return None
    first = path = find(owner, shape, sub, cache)
    if _unsettled(owner, cache):
        if path is None or len(path) == 1:
            path = find(owner, shape, sub, cache, True)
        if path is not None and any(step[1] != SEED for step in path[:-1]) and \
                now(path, rec["k"], owner, shape, cache) == ("is", [sub]):
            return path
    return first if must else None      # on no copy: the name is its own


def _moves(f, cache):
    """[(copy, how a point of the seed gets there)], the seed first."""
    key = ("copyplace-moves", f.Document.Name, f.Name)
    if key not in cache:
        from . import patterns, refpattern
        if f.SWStyleKind == patterns.MIRROR.internal:
            rows = refpattern.moves(f)[1]
        else:
            rows = patterns.places(f)
        cache[key] = [(SEED, App.Placement())] + [(tuple(k) if isinstance(k, (tuple, list)) else k, m) for k, m in rows]
    return cache[key]


def _measure(element):
    """What stays when it is moved: its kind, its size; and its middle."""
    if isinstance(element, Part.Vertex):
        return "Vertex", 0.0, element.Point
    if isinstance(element, Part.Edge):
        return type(element.Curve).__name__, element.Length, element.CenterOfMass
    return type(element.Surface).__name__, element.Area, element.CenterOfMass


def _at(shape, kind, what, size, middle, cache):
    """The elements of shape of this kind and size there."""
    key = ("copyplace-elements", shape.hashCode(), kind)
    if key not in cache:
        rows = getattr(shape, {"Edge": "Edges", "Face": "Faces", "Vertex": "Vertexes"}[kind])
        cache[key] = [("%s%d" % (kind, i), _measure(e)) for i, e in enumerate(rows, 1)
                      if not (kind == "Edge" and e.Degenerated)], shape
    near = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
    return [n for n, (w, s, m) in cache[key][0]
            if w == what and abs(s - size) <= near * max(1.0, abs(size)) and (m - middle).Length <= near]


def _lying(shape, kind, what, point, cache):
    """The elements of shape of this kind that point lies on."""
    key = ("copyplace-boxes", shape.hashCode(), kind)
    if key not in cache:
        # (0.5.5) boxes of a copy: once shape has been shown, its own are those of the triangles drawn, a little too small
        rows, plain = (getattr(x, {"Edge": "Edges", "Face": "Faces", "Vertex": "Vertexes"}[kind])
                       for x in (shape, shape.copy(False, False)))
        cache[key] = [("%s%d" % (kind, i), e, _measure(e)[0], b.BoundBox) for i, (e, b) in enumerate(zip(rows, plain), 1)
                      if not (kind == "Edge" and e.Degenerated)], shape
    near = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
    out, dot = [], None
    for name, e, w, box in cache[key][0]:
        if w == what and box.XMin - near <= point.x <= box.XMax + near and box.YMin - near <= point.y <= box.YMax + near \
                and box.ZMin - near <= point.z <= box.ZMax + near:
            dot = dot or Part.Vertex(point)
            if e.distToShape(dot)[0] <= near:
                out.append(name)
    return out


def _pieces(element, move, shape, cache):
    """The edges of shape that lie on element, the seed's, moved to a copy: it, or what later features left of it."""
    if not isinstance(element, Part.Edge):
        return []
    what, _size, _middle = _measure(element)
    there = element.copy()
    there.Placement = move.multiply(there.Placement)
    near, box = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6, there.BoundBox
    _at(shape, "Edge", what, 0.0, App.Vector(), cache)
    rows = cache[("copyplace-elements", shape.hashCode(), "Edge")][0]
    out = []
    for name, (w, _s, m) in rows:
        if w == what and box.XMin - near <= m.x <= box.XMax + near and box.YMin - near <= m.y <= box.YMax + near \
                and box.ZMin - near <= m.z <= box.ZMax + near:
            e = shape.getElement(name)
            some = [e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * q) for q in (.25, .5, .75)]
            if all(there.distToShape(Part.Vertex(q))[0] <= near for q in some):
                out.append(name)
    return out


def find(owner, shape, sub, cache, cut=False):
    """[[pattern, copy], ..., what it is called on the seed] of the element sub of shape, owner's, or None.
    cut: a later feature may have made it shorter."""
    try:
        return _find(owner, shape, sub, cache, cut)
    except Exception as err:
        _fw_log("copyplace.py:find", err)
        return None


def _find(owner, shape, sub, cache, cut=False):
    from . import persistrefs
    kind = sub.rstrip("0123456789")
    what, size, middle = _measure(shape.getElement(sub))
    for f in _patterns(owner, cache):
        base = f.BaseFeature
        if base is None:
            continue
        hits = [(k, n) for k, m in _moves(f, cache) for n in _at(base.Shape, kind, what, size, m.inverse().multVec(middle), cache)]
        if cut and not hits and kind == "Edge" and f.CopyRules < 3:
            point = shape.getElement(sub)
            point = point.valueAt((point.FirstParameter + point.LastParameter) / 2)
            hits = [(k, n) for k, m in _moves(f, cache) for n in _lying(base.Shape, kind, what, m.inverse().multVec(point), cache)]
        if len(hits) == 1:
            inner = _find(base, base.Shape, hits[0][1], cache, cut)
            return inner and [[f.Name, hits[0][0]]] + inner
        if hits:
            return None
    t = persistrefs._trails(owner, shape, cache)
    got = t.of(sub)
    return [got[0]] if got is not None and len(t.pieces(kind, got[0])) == 1 else None


def now(path, kind, owner, shape, cache):
    """Where the element find() told is in shape now: ("is", [name]), or ("gone", [], True). An edge that is in several
    pieces now is all of them."""
    try:
        got = _now(path, kind, owner, shape, cache)
    except Exception as err:
        _fw_log("copyplace.py:now", err)
        got = None
    return ("is", got) if got else ("gone", [], True)


def _now(path, kind, owner, shape, cache):
    """[names], or None."""
    from . import persistrefs
    if len(path) == 1:
        names = persistrefs._trails(owner, shape, cache).pieces(kind, path[0])
    else:
        (name, copy), f = path[0], owner.Document.getObject(path[0][0])
        base = f.BaseFeature if f in _history(owner) and not getattr(f, "Suppressed", False) else None
        move = dict(_moves(f, cache)).get(tuple(copy) if isinstance(copy, list) else copy) if base is not None else None
        on_seed = _now(path[1:], kind, base, base.Shape, cache) if move is not None else None
        if on_seed is None:
            return None
        seeds = [base.Shape.getElement(n) for n in on_seed]
        names = []
        if len(seeds) == 1:
            what, size, middle = _measure(seeds[0])
            names = _at(shape, kind, what, size, move.multVec(middle), cache)
        if not names and f.CopyRules < 3:
            return sorted({n for e in seeds for n in _pieces(e, move, shape, cache)}, key=lambda n: int(n[4:])) or None
    return names if len(names) == 1 else None
