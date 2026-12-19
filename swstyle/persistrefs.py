# SPDX-License-Identifier: LGPL-2.1-or-later
"""Picked edges and faces found again by their geometry, as SolidWorks' persistent references.

In SolidWorks a fillet keeps its edges, and a sketch keeps its face, when a dimension before it
changes, a feature is suppressed and back, or a configuration changes. FreeCAD names picks
(Edge12, Face4) and tracks them through its element maps. When a map loses the name, FreeCAD
falls back to the plain number. The fillet then rounds whatever edge now has that number, or a
sketch fails with "?Face4", and changing the dimension back can leave the part different from
before.

This module remembers each pick by what it is:
- an edge: curve type, direction or axis, radius, length, the kinds of faces on either side, and
  where it sits in the part's box;
- a face: surface type, normal or axis, area, number of edges and place;
- a vertex: place and number of edges.
It learns a pick from the file as it was saved and after every good rebuild. After a rebuild, a
pick whose name now points at a different kind of element, or at one somewhere else, is moved to
the element that matches best, but only when that match is clear. Then the features are rebuilt
once. The links covered are those of PartDesign features, sketches and datums: fillet, chamfer
and draft edges and faces, sketch and datum attachments, up-to faces, pattern directions and
mirror planes.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import math

import FreeCAD as App

LINK_TYPES = ("App::PropertyLinkSub", "App::PropertyLinkSubList", "App::PropertyLinkSubHidden",
              "App::PropertyLinkSubListHidden")
SKIP_PROPS = ("ExpressionEngine", "Group", "Tip", "Origin", "BaseFeature", "Profile")
AGREE = 0.2          # the named element is still the pick (place moved less than this, in box units)
FIND = 0.25          # the farthest a pick is looked for (in box units)
BOX = 2.0            # the part's box grew or shrank more than this: too much changed to move picks
CLEAR = 0.6          # the best match must beat the second by this factor

_memo = {}           # (doc, owner, prop, target, n) -> the n-th pick's signature
_doubt = set()       # memo keys whose named element is not the pick and no clear match was found
_recomputing = set()
_box = {}            # (doc, owner, prop, target) -> the target's box diagonal when learned
_picked = {}         # (doc, owner, prop) -> [(target, short names)] as last learned
_learned = set()     # documents whose picks were learned as saved
_seen = {}           # (doc, owner, prop, target) -> target shape hash when last learned/checked
_busy = set()
_sides = {}          # memo key of an edge pick -> (its middle, the surfaces of the faces on either side)
_surfaces = {}       # shape hash -> the surfaces of its faces, while one check runs
_births = {}         # (1098) memo key of an edge pick on a hole -> its mapped (history) name when learned
_rims = {}           # memo key of an edge pick on a hole (inner boundary) -> the hole's middle in box units
_stale = set()       # (doc, owner) saved before its parent was rebuilt: its picks are not learned
_copies = {}         # (F12) memo key of an edge pick on a pattern copy -> (family, copies, middle, name) when learned
_copygone = {}       # (F12) memo key -> (family, copies, middle, short): the picked copy went when the count changed
_copytip = {}        # (F12 r7) memo key -> the refused pick's name in the picked shape itself, when the copy was
                     # seen through a later feature (compact "#.." names there: vetoed as well, see _veto)
refused = []         # (doc, owner label, prop, sub, candidate) lost picks not moved to another edge
gone = []            # (doc, owner label, prop, sub) of picks found to be gone, for the checks
last_scores = []     # the three best (score, sub) of the last find (for the checks)
moved = []           # (doc, owner label, prop, old sub, new sub) for the checks and the Report view


def _short(sub):
    """'Edge12' from 'Edge12', '?Edge12' or a mapped name ';#...;:H..,E.Edge12'."""
    sub = sub or ""
    if "." in sub and (";" in sub or sub.startswith("?")):
        sub = sub.rsplit(".", 1)[-1]
    return sub.lstrip("?")


def _norm(shape):
    bb = shape.BoundBox
    size = [max(bb.XLength, 1e-9), max(bb.YLength, 1e-9), max(bb.ZLength, 1e-9)]
    big = max(size)
    lo = (bb.XMin, bb.YMin, bb.ZMin)
    flat = [s < big * 1e-6 for s in size]

    def f(p):
        return tuple(0.0 if flat[i] else (p[i] - lo[i]) / size[i] for i in range(3))
    return f


def _name(obj):
    return type(obj).__name__


def _face_types(shape):
    """Edge hash -> the surface kinds of the faces around it, built once for a whole search
    (asking each edge for its faces is slow on a big part)."""
    around = {}
    for i, f in enumerate(shape.Faces):
        kind = _name(f.Surface)
        for e in f.Edges:
            around.setdefault(e.hashCode(), {})[i] = kind
    return {h: tuple(sorted(d.values())) for h, d in around.items()}


def signature(shape, sub, norm=None, around=None):
    """A description of shape's sub-element that survives a change of size, or None."""
    sub = _short(sub)
    try:
        el = shape.getElement(sub)
    except Exception:
        return None
    norm = norm or _norm(shape)
    try:
        import Part
        if sub.startswith("Edge"):
            curve = el.Curve
            a, b = el.ParameterRange
            mid = el.valueAt((a + b) / 2.0)
            axis = getattr(curve, "Axis", None) if _name(curve) in ("Circle", "Ellipse") else None
            direction = axis if axis is not None else el.tangentAt((a + b) / 2.0)
            if around is not None:
                faces = around.get(el.hashCode(), ())
            else:
                faces = tuple(sorted(_name(f.Surface) for f in shape.ancestorsOfType(el, Part.Face)))
            return ("Edge", _name(curve), norm(mid), direction, el.Length,
                    getattr(curve, "Radius", 0.0) if axis is not None else 0.0, faces)
        if sub.startswith("Face"):
            surf = el.Surface
            kind = _name(surf)
            if kind == "Plane":
                direction = el.normalAt(0, 0)
            elif hasattr(surf, "Axis"):
                direction = surf.Axis
            else:
                direction = None
            return ("Face", kind, norm(el.CenterOfMass), direction, el.Area,
                    getattr(surf, "Radius", 0.0), (len(el.Edges),))
        if sub.startswith("Vertex"):
            return ("Vertex", "Vertex", norm(el.Point), None, 1.0, 0.0,
                    (len(shape.ancestorsOfType(el, Part.Edge)),))
    except Exception:
        return None
    return None


def _parallel(a, b):
    if a is None or b is None:
        return a is None and b is None
    try:
        return abs(abs(App.Vector(a).normalize().dot(App.Vector(b).normalize())) - 1.0) < 1e-4
    except Exception:
        return False


TURN = 0.5          # loose match: score added per radian an edge turned (a loft's side edge when a section moves)


def _turn(a, b):
    try:
        c = abs(App.Vector(a).normalize().dot(App.Vector(b).normalize()))
        return math.acos(min(1.0, c))
    except Exception:
        return None


def score(a, b, loose=False):
    """How far b is from the pick a (0 = the same place and size), or None when b is another
    kind of element. loose: an edge that turned (not a circle's axis) still counts, the turn added."""
    if a is None or b is None or a[0] != b[0] or a[1] != b[1] or a[6] != b[6]:
        return None
    turn = 0.0
    if a[3] is not None and not _parallel(a[3], b[3]):
        if not (loose and a[0] == "Edge" and a[5] == 0.0 and b[3] is not None):
            return None
        turn = _turn(a[3], b[3])
        if turn is None or turn > 0.6:
            return None
    place = math.sqrt(sum((x - y) ** 2 for x, y in zip(a[2], b[2]))) + TURN * turn
    size = abs(math.log(max(a[4], 1e-12) / max(b[4], 1e-12)))
    radius = abs(math.log(max(a[5], 1e-12) / max(b[5], 1e-12))) if a[5] > 0 and b[5] > 0 else 0.0
    return place + 0.15 * size + 0.15 * radius


def find(shape, sig, taken=()):
    """The element of shape that clearly is sig's pick, or None."""
    if sig is None:
        return None
    kind = sig[0]
    items = shape.Edges if kind == "Edge" else shape.Faces if kind == "Face" else shape.Vertexes
    norm = _norm(shape)
    around = _face_types(shape) if kind == "Edge" else None
    sigs = []
    for i in range(len(items)):
        sub = "%s%d" % (kind, i + 1)
        if sub not in taken:
            sigs.append((sub, signature(shape, sub, norm, around)))
    scores = [(s, sub) for sub, s in ((sub, score(sig, other)) for sub, other in sigs) if s is not None]
    if kind == "Edge" and (not scores or min(scores)[0] > FIND):
        # no edge runs the same way: an edge of a loft or a draft turns when a section or an
        # angle changes (a propeller blade's tip edge when its plane moves); it is matched with
        # the turn counted against it
        scores = [(s, sub) for sub, s in ((sub, score(sig, other, True)) for sub, other in sigs) if s is not None]
    if not scores:
        return None
    scores.sort()
    best = scores[0]
    last_scores[:] = scores[:3]
    if best[0] > FIND:
        return None
    if len(scores) > 1 and scores[1][0] - best[0] < 0.02 and best[0] > CLEAR * scores[1][0]:
        return None          # two elements fit as well: not clear which one it was
    return best[1]


# ------------------------------------------------------------------- an edge that is gone
# A pick whose name is lost is looked for by its geometry (find). That is right when the edge
# moved with a dimension, and wrong when it was taken away: a filleted corner cut off by a notch
# has two new corners next to it, and the nearer one would get the fillet without a word. The two
# cases differ in the faces the edge ran between. When the edge moved, one of them moved (the
# side of a plate made wider). When both are still where they were and the edge found does not
# lie on both, they no longer meet: the edge is gone, and SolidWorks says the feature is missing
# a reference instead of moving it.
def _surface_key(face):
    """A plane or cylinder as numbers that do not depend on the face's outline, or None."""
    try:
        surf = face.Surface
        kind = _name(surf)
        if kind == "Plane":
            n = App.Vector(surf.Axis)
            n.normalize()
            d = n.dot(surf.Position)
            return ("Plane", n, d)
        if kind == "Cylinder":
            a = App.Vector(surf.Axis)
            a.normalize()
            c = surf.Center
            return ("Cylinder", a, c - a * c.dot(a), surf.Radius)
    except Exception:
        pass
    return None


def _same_surface(a, b, tol):
    if a is None or b is None or a[0] != b[0]:
        return False
    if a[0] == "Plane":
        dot = a[1].dot(b[1])
        return abs(abs(dot) - 1.0) < 1e-7 and abs(a[2] - (b[2] if dot > 0 else -b[2])) < tol
    return abs(abs(a[1].dot(b[1])) - 1.0) < 1e-7 and (a[2] - b[2]).Length < tol and abs(a[3] - b[3]) < tol


def _on_surface(key, point, tol):
    if key[0] == "Plane":
        return abs(key[1].dot(point) - key[2]) < tol
    rel = point - key[2]
    return abs((rel - key[1] * rel.dot(key[1])).Length - key[3]) < tol


def _edge_sides(shape, sub):
    """(the edge's middle, [the surfaces of the faces it runs between]) or None."""
    try:
        import Part
        el = shape.getElement(_short(sub))
        a, b = el.ParameterRange
        return (el.valueAt((a + b) / 2.0), [_surface_key(f) for f in shape.ancestorsOfType(el, Part.Face)])
    except Exception:
        return None


def _faces_with(shape):
    h = _hash(shape)
    got = _surfaces.get(h)
    if got is None:
        got = [(_surface_key(f), f) for f in shape.Faces]
        got = [(k, f) for k, f in got if k is not None]
        if h is not None:
            _surfaces[h] = got
    return got


def _gone(shape, mk, found):
    """True when the edge pick mk is gone from shape and found is another edge: the faces it ran
    between are both still at the place, and found does not lie on both."""
    sides = _sides.get(mk)
    if sides is None:
        sides = next((v for k, v in _sides.items() if k[:3] == mk[:3] and k[4] == mk[4]), None)
    if sides is None:
        return False
    middle, keys = sides
    if len(keys) != 2 or None in keys:
        return False
    try:
        import Part
        tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
        near = max(shape.BoundBox.DiagonalLength * 0.25, 1.0)
        spot = Part.Vertex(middle)
        for key in keys:
            if not any(_same_surface(key, k, tol) and f.distToShape(spot)[0] <= near for k, f in _faces_with(shape)):
                return False        # a side moved or went: the edge may have moved with it
        el = shape.getElement(found)
        a, b = el.ParameterRange
        point = el.valueAt((a + b) / 2.0)
        return not all(_on_surface(key, point, tol * 10) for key in keys)
    except Exception:
        return False


# A pick FreeCAD reports as lost (?Edge10), or an edge on a hole, is moved only to the same edge:
# one at the place it was, between the same two surfaces. A congruent edge of another hole near by
# is not it. SolidWorks then reports a missing reference and asks for a new pick; so does this.
def _on_hole(shape, sub):
    """The middle of the hole (inner boundary) the edge sub runs on, or None."""
    try:
        import Part
        el = shape.getElement(_short(sub))
        for f in shape.ancestorsOfType(el, Part.Face):
            if f.countElement("Wire") > 1 and f.OuterWire.findSubShape(el)[0] != "Edge":
                for w in f.Wires:
                    if not w.isSame(f.OuterWire) and w.findSubShape(el)[0] == "Edge":
                        return w.BoundBox.Center
    except Exception:
        pass
    return None


HOLE = 1e-3          # a hole is the picked one only where its middle still is (in box units)


def _mem(store, mk):
    """store's entry for the pick mk, also when the owner's link now points into another feature
    (FreeCAD relinks a dress-up to the feature before a deleted one, under the same name)."""
    v = store.get(mk)
    if v is None:
        v = next((v for k, v in store.items() if k[:3] == mk[:3] and k[4] == mk[4]), None)
    return v


TIGHT = 1e-3         # a lost face or vertex is put back only on the element at the same place and size


def _lr():
    from . import lostrefs
    return lostrefs


def _strict(memo, sub, mk, relinked):
    """The pick may only be put back on the same element (never on a congruent one near by)."""
    if "?" in sub or relinked:
        return True
    if memo[0] == "Edge":
        return _mem(_rims, mk) is not None
    return memo[0] == "Face" and memo[1] in ("Cylinder", "Cone", "Sphere", "Torus")


def _same_pick(shape, mk, memo, found, norm, lost):
    if memo[0] == "Edge":
        return _same_edge(shape, mk, found) or _same_hole(shape, mk, found, norm)
    s = score(memo, signature(shape, found, norm))
    return s is not None and s <= TIGHT


def _same_hole(shape, mk, found, norm):
    """found runs on a hole whose middle is where the pick's hole was (it changed size only)."""
    was = _mem(_rims, mk)
    if was is None:
        return False
    now = _on_hole(shape, found)
    return now is not None and all(abs(a - b) <= HOLE for a, b in zip(norm(now), was))


def _same_edge(shape, mk, found):
    sides = _sides.get(mk)
    if sides is None:
        sides = next((v for k, v in _sides.items() if k[:3] == mk[:3] and k[4] == mk[4]), None)
    if sides is None:
        return False
    middle, keys = sides
    if len(keys) != 2 or None in keys:
        return False
    try:
        import Part
        tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
        el = shape.getElement(found)
        a, b = el.ParameterRange
        if (el.valueAt((a + b) / 2.0) - middle).Length > tol * 100:
            return False
        now = [_surface_key(f) for f in shape.ancestorsOfType(el, Part.Face)]
        return all(any(_same_surface(k, n, tol) for n in now) for k in keys)
    except Exception:
        return False


# ----------------------------------------------------------------------------- pattern copies (F12)
# FreeCAD names a pattern's copies by their number in the pattern. With the count changed (3 -> 2 over the
# same overall length) copy 2 is no longer where it was: the one at 50 mm went and the old copy 3 at 80 mm
# is now number 2 and has copy 2's name. Stock FreeCAD then moves a chamfer on copy 2 silently to 80 mm.
# SOLIDWORKS-style rule: a pick on a pattern copy is kept when the copy is still where it was, or when the
# count did not change (spacing edited: the copy moved with its pattern); otherwise the pick is missing.
def _family(name):
    """(own element, feature tag) shared by a hole's edge and its pattern copies, or None."""
    if not name or ";:" not in name:
        return None
    m = _lr()._top_tag(name)
    head = name.split(";:", 1)[0]
    if m is None or not head:
        return None
    return (head, int(m.group(1), 16))


def _family_count(shape, fam, cache):
    key = (id(shape), fam)
    if key not in cache:
        n = 0
        kind = next((k for k in ("Face", "Vertex") if fam[0].startswith(k)), "Edge")    # (F12b) faces, vertices too
        for i in range(1, len({"Face": shape.Faces, "Vertex": shape.Vertexes}.get(kind, shape.Edges)) + 1):
            if _family(_lr().mapped(shape, "%s%d" % (kind, i))) == fam:
                n += 1
        cache[key] = n
    return cache[key]


def _middle(shape, sub):
    try:
        el = shape.getElement(sub)
        if sub.startswith("Face"):
            return el.CenterOfMass      # (F12b) a face pick: its centre
        if sub.startswith("Vertex"):
            return el.Point             # (F12b) a mate's vertex
        a, b = el.ParameterRange
        return el.valueAt((a + b) / 2.0)
    except Exception:
        return None


# (F12 r10, review K5) copies told by the pattern feature ------------------------------------------------------
# FreeCAD's names of pattern copies do not always share one family: a sketch-based Pad's copies are named
# "#14:1;..", "#a:1;:G0;XTR;.." and "#14:1;_2;..", and copies of separate solids get ";_2" on the last one (the
# family then counts 2 before and after 3 -> 2). An element is on a copy when the pattern feature made it (no equal
# element in its BaseFeature's shape) and the pattern's shape has another element just like it (same kind, size and
# carrier type); the copy count is the pattern's own (Occurrences ...).
def _is_pat(fam):
    return isinstance(fam, tuple) and len(fam) == 3 and fam[0] == "@pat"


def _pat_feats(owner, cache):
    """The PartDesign Transformed features in owner's history, newest first (as _pattern_shapes)."""
    key = ("pfeats", id(owner))
    if key in cache:
        return cache[key]
    inner, _m = _unwrap(owner)
    if inner is not owner:
        cache[key] = _pat_feats(inner, cache) if inner is not None else []
        return cache[key]
    out = []
    try:
        body = owner if owner.TypeId == "PartDesign::Body" else next(
            (b for b in owner.InList if b.TypeId == "PartDesign::Body"), None)
        last = owner.Tip if owner.TypeId == "PartDesign::Body" else owner
        if body is not None and last is not None:
            seen = set(o.Name for o in getattr(last, "OutListRecursive", []) or [])
            seen.add(last.Name)
            for f in reversed(list(body.Group)):
                try:
                    if f.Name in seen and f.isDerivedFrom("PartDesign::Transformed") \
                            and not getattr(f, "Suppressed", False):
                        sh = f.Shape
                        if sh is not None and not sh.isNull():
                            out.append(f)
                except Exception:
                    continue
    except Exception as _fw_err:
        _fw_log("persistrefs.py:pat_feats", _fw_err)
    cache[key] = out
    return out


_TABLES = {}        # (F12 r11, review P1) element tables of pattern / base shapes, kept across picks and passes;
                    # keyed by document, object and the shape's hash (a rebuilt shape gets a new key)


def _fshape(obj, cache):
    """obj.Shape, the same Python object for the whole pass: tables keyed by id() stay right (a freed temporary's id
    can come back for another shape)."""
    key = ("fshape", obj.Document.Name, obj.Name)
    sh = cache.get(key)
    if sh is None:
        sh = obj.Shape
        cache[key] = sh
    return sh


def _table(key, build):
    t = _TABLES.get(key)
    if t is None:
        if len(_TABLES) > 256:
            _TABLES.clear()
        t = _TABLES[key] = build()
    return t


def _pat_feat(owner, fam):
    try:
        doc = owner.Document
        f = doc.getObject(fam[1])
        return f if f is not None and f.isDerivedFrom("PartDesign::Transformed") else None
    except Exception:
        return None


def _pat_count(f):
    """The number of copies f makes: its Originals x its placements."""
    try:
        return max(1, len(list(getattr(f, "Originals", []) or []))) * _pat_places(f)
    except Exception:
        return -1


def _pat_places(f):
    """The number of placements f makes of its Originals."""
    try:
        t = f.TypeId
        if t == "PartDesign::MultiTransform":
            n = 1
            for sub in list(getattr(f, "Transformations", []) or []):
                n *= max(1, _pat_places(sub))
            return n
        if t == "PartDesign::Mirrored":
            return 2
        if t == "PartDesign::Scaled":
            return max(1, int(getattr(f, "Occurrences", 1)))
        n = max(1, int(getattr(f, "Occurrences", 1)))
        if hasattr(f, "Occurrences2"):
            n *= max(1, int(getattr(f, "Occurrences2", 1) or 1))
        return n
    except Exception:
        return -1


def _like_key(sh, kind, e):
    """What makes two elements copies of each other, wherever they are."""
    if kind == "Vertex":
        try:
            import Part
            eds = sh.ancestorsOfType(e, Part.Edge)
            return ("V", tuple(sorted((type(x.Curve).__name__, round(x.Length, 4)) for x in eds)))
        except Exception:
            return None
    if kind == "Face":
        srf = e.Surface
        r = getattr(srf, "Radius", None)
        return ("F", type(srf).__name__, round(e.Area, 4), round(r, 4) if r is not None else None)
    c = e.Curve
    r = getattr(c, "Radius", None)
    return ("E", type(c).__name__, round(e.Length, 4), round(r, 4) if r is not None else None)


def _pat_made(f, t, kind, cache):
    """True when the element t of pattern feature f's shape was made by f (it is a copy) and f's shape has
    another one just like it."""
    key = ("patmade", f.Name, t)
    if key in cache:
        return cache[key]
    ok = False
    try:
        psh = _fshape(f, cache)
        el = psh.getElement(t)
        base = getattr(f, "BaseFeature", None)
        bsh = _fshape(base, cache) if base is not None else None
        in_base = bsh is not None and not bsh.isNull() and \
            _twin_exact(bsh, psh, t, cache, (f.Document.Name, base.Name, bsh.hashCode())) is not None
        if not in_base:
            def build():
                likes = {}
                for i, e in enumerate({"Face": psh.Faces, "Vertex": psh.Vertexes}.get(kind, psh.Edges), 1):
                    try:
                        k = _like_key(psh, kind, e)
                        likes[k] = likes.get(k, 0) + 1
                    except Exception:
                        continue
                return likes
            likes = _table(("likes", f.Document.Name, f.Name, psh.hashCode(), kind), build)
            ok = likes.get(_like_key(psh, kind, el), 0) >= 2
    except Exception as _fw_err:
        _fw_log("persistrefs.py:pat_made", _fw_err)
    cache[key] = ok
    return ok


def _twin_exact(pshape, shape, sub, cache, skey=None):
    """_twin without the loose match: the element of pshape equal to shape's sub (same frame)."""
    try:
        el = shape.getElement(sub)
        kind = "Face" if sub.startswith("Face") else "Vertex" if sub.startswith("Vertex") else "Edge"
        tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6 + 1e-7
        if kind == "Vertex":
            want = (el.Point, None)
        elif kind == "Face":
            want = (el.CenterOfMass, el.Area)
        else:
            a, b = el.ParameterRange
            want = (el.valueAt((a + b) / 2.0), el.Length)
        def build():
            table = []
            for i, e in enumerate({"Face": pshape.Faces, "Vertex": pshape.Vertexes}.get(kind, pshape.Edges), 1):
                try:
                    if kind == "Vertex":
                        table.append(("%s%d" % (kind, i), e.Point, None))
                    elif kind == "Face":
                        table.append(("%s%d" % (kind, i), e.CenterOfMass, e.Area))
                    else:
                        a, b = e.ParameterRange
                        table.append(("%s%d" % (kind, i), e.valueAt((a + b) / 2.0), e.Length))
                except Exception:
                    continue
            return table
        if skey is not None:
            table = _table(("exact",) + tuple(skey) + (kind,), build)
        else:
            ck = ("exact", id(pshape), kind)
            table = cache.get(ck)
            if table is None:
                table = cache[ck] = build()
        for nm, c, size in table:
            if (c - want[0]).Length <= tol and (size is None or abs(size - want[1]) <= max(tol, abs(want[1]) * 1e-7)):
                return nm
    except Exception:
        pass
    return None


def _pat_copy(owner, shape, sub, cache, only=None):
    """(("@pat", pattern feature name, kind), copy count, middle, mapped name) when shape's sub is on a copy a
    PartDesign pattern feature of owner's history made, else None. only: that pattern feature only."""
    try:
        kind = "Face" if sub.startswith("Face") else "Vertex" if sub.startswith("Vertex") else "Edge"
        alt = _unplace(owner)
        for f in _pat_feats(owner, cache):
            if only is not None and f.Name != only:
                continue
            psh = _fshape(f, cache)
            t = _twin(psh, shape, sub, cache, alt)
            if t is None or not _pat_made(f, t, kind, cache):
                continue
            mid = _middle(shape, sub)
            if mid is None:
                return None
            return (("@pat", f.Name, kind), _pat_count(f), mid, _lr().mapped(shape, sub))
    except Exception as _fw_err:
        _fw_log("persistrefs.py:pat_copy", _fw_err)
    return None


def copy_info(shape, sub, cache=None, owner=None):
    """(family, copies, middle, mapped name) of shape's sub when it is on a pattern copy (its family has 2 or
    more members), else None. Also used by asmpersist for mates (F12b) and drawmaint (L2).
    (F12 r7, review D1/E1) owner = the object shape is from (a Body, a feature). Once any feature follows the
    pattern, the Body's elements get new compact names ("#1c:3;:H...") and the copies no longer share a family
    there: the element is then looked up in the pattern features' own shapes (_resolve), where they do; the
    family, count and name come from there."""
    cache = {} if cache is None else cache
    name = _lr().mapped(shape, sub)
    if owner is not None:
        got = _pat_copy(owner, shape, sub, cache)       # (F12 r10, K5) by the pattern feature, not by names
        if got is not None:
            return got
    fam = _family(name)
    mid = _middle(shape, sub) if fam else None
    n = _family_count(shape, fam, cache) if fam else 0
    if fam and mid is not None and n >= 2:
        return (fam, n, mid, name)
    got = _resolve(owner, shape, sub, cache) if owner is not None else None
    if got is not None:
        pshape, psub = got
        info = copy_info(pshape, psub, cache)
        if info is not None:
            m = _middle(shape, sub)
            return (info[0], info[1], m if m is not None else info[2], info[3])
    return None


# (F12 r7) pattern copies seen through a later feature ------------------------------------------------------
def _pattern_shapes(owner, cache):
    """The own shapes of the PartDesign pattern features (LinearPattern, PolarPattern, Mirrored, MultiTransform)
    in owner's history (owner a Body: its Tip's), newest first; each with the placement that brings it to
    owner's shape's frame."""
    key = ("pshapes", id(owner))
    if key in cache:
        return cache[key]
    inner, _m = _unwrap(owner)
    if inner is not owner:
        cache[key] = _pattern_shapes(inner, cache) if inner is not None else []
        return cache[key]
    out = []
    try:
        body = owner if owner.TypeId == "PartDesign::Body" else next(
            (b for b in owner.InList if b.TypeId == "PartDesign::Body"), None)
        last = owner.Tip if owner.TypeId == "PartDesign::Body" else owner
        if body is not None and last is not None:
            seen = set(o.Name for o in getattr(last, "OutListRecursive", []) or [])
            seen.add(last.Name)
            for f in reversed(list(body.Group)):
                try:
                    if f.Name in seen and f.isDerivedFrom("PartDesign::Transformed"):
                        sh = f.Shape
                        if sh is not None and not sh.isNull():
                            out.append(sh)
                except Exception:
                    continue
    except Exception as _fw_err:
        _fw_log("persistrefs.py:pattern_shapes", _fw_err)
    cache[key] = out
    return out


def _twin(pshape, shape, sub, cache, alt=None):
    """The name in pshape of the element that is geometrically shape's sub (same kind, same place and size),
    else None. Element geometry is compared as the shapes give it; alt (a Placement) is also tried on shape's
    side (a Body placed in its document: its shape is placed, its features' shapes may not be)."""
    try:
        el = shape.getElement(sub)
    except Exception:
        return None
    kind = "Face" if sub.startswith("Face") else "Vertex" if sub.startswith("Vertex") else "Edge"
    tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6 + 1e-7

    def key_of(sh, e):
        if kind == "Vertex":
            return (e.Point,)
        if kind == "Face":
            return (e.CenterOfMass, e.Area)
        a, b = e.ParameterRange
        return (e.valueAt((a + b) / 2.0), e.Length)

    try:
        want = key_of(shape, el)
    except Exception:
        return None
    ck = ("twins", id(pshape), kind)
    table = cache.get(ck)
    if table is None:
        table = []
        for i, e in enumerate({"Face": pshape.Faces, "Vertex": pshape.Vertexes}.get(kind, pshape.Edges), 1):
            try:
                table.append(("%s%d" % (kind, i), key_of(pshape, e)))
            except Exception:
                continue
        cache[ck] = table
    wants = [] if isinstance(alt, _Map) else [want[0]]
    for a_ in (alt.alts if isinstance(alt, _Map) else [alt] if alt is not None else []):
        try:
            wants.append(a_.multVec(want[0]))
        except Exception:
            pass
    for w in wants:
        for nm, k in table:
            if (k[0] - w).Length <= tol and (len(k) < 2 or abs(k[1] - want[1]) <= max(tol, abs(want[1]) * 1e-7)):
                return nm
    return _loose_twin(pshape, el, kind, cache, tol, alt)


# (F12 r8, review K2) A later feature (chamfer, fillet, draft, a pocket through it) changes a copy's face or edge
# after the pattern: the element is then no longer equal to the pattern feature's one, only part of it.
def _surf(f, alt=None):
    """(kind, point, direction, radius) of a face's surface in the frame alt brings it to, or None."""
    s = f.Surface
    t = type(s).__name__
    if t not in ("Plane", "Cylinder", "Cone", "Sphere"):
        return None
    pos = s.Apex if t == "Cone" else s.Center if t == "Sphere" else s.Position
    ax = getattr(s, "Axis", None)
    if t == "Plane":
        u0, u1, v0, v1 = f.ParameterRange
        ax = f.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
    rad = getattr(s, "SemiAngle", None) if t == "Cone" else getattr(s, "Radius", None)
    if alt is not None:
        pos = alt.multVec(pos)
        ax = alt.Rotation.multVec(ax) if ax is not None else None
    return (t, pos, ax, rad)


def _same_carrier(a, b, tol):
    """Two surfaces (from _surf) or curves (from _curve) are the same one."""
    if a is None or b is None or a[0] != b[0]:
        return False
    t, p1, d1, r1 = a
    _, p2, d2, r2 = b
    if r1 is not None and abs(r1 - r2) > max(tol, abs(r2) * 1e-7):
        return False
    if d1 is not None:
        n1, n2 = App.Vector(d1).normalize(), App.Vector(d2).normalize()
        if n1.cross(n2).Length > 1e-6:
            return False
        if t in ("Plane",):
            return abs((p1 - p2).dot(n2)) <= tol
        if t in ("Cylinder", "Line"):
            return (p1 - p2).cross(n2).Length <= tol        # same axis line
    return (p1 - p2).Length <= tol                          # cone apex, sphere / circle centre


def _curve(e, alt=None):
    c = e.Curve
    t = type(c).__name__
    if t == "Circle":
        pos, ax, rad = c.Center, c.Axis, c.Radius
    elif t in ("Line", "LineSegment"):
        t = "Line"
        pos, ax, rad = e.Vertexes[0].Point, e.Vertexes[-1].Point - e.Vertexes[0].Point, None
        if ax.Length <= 1e-12:
            return None
    else:
        return None
    if alt is not None:
        pos, ax = alt.multVec(pos), alt.Rotation.multVec(ax)
    return (t, pos, ax, rad)


def _loose_twin(pshape, el, kind, cache, tol, alt=None):
    """(F12 r8, K2) The one element of pshape that el is a part of: a face on the same surface (plane, or
    cylinder/cone/sphere) whose centre lies in that face; an edge on the same
    circle or line whose middle lies on that edge and which is no longer. Exactly one such element, else None.
    Vertices: exact only."""
    if kind == "Vertex":
        return None
    try:
        import Part
        tries = list(alt.alts) if isinstance(alt, _Map) else [None] + ([alt] if alt is not None else [])
        for a in tries:
            if kind == "Face":
                me = _surf(el, a)
                c = el.CenterOfMass
                size = el.Area
            else:
                me = _curve(el, a)
                r0, r1 = el.ParameterRange
                c = el.valueAt((r0 + r1) / 2.0)
                size = el.Length
            if me is None:
                return None
            if a is not None:
                c = a.multVec(c)
            ck = ("loose", id(pshape), kind)
            items = cache.get(ck)
            if items is None:
                items = []
                for i, e in enumerate(pshape.Faces if kind == "Face" else pshape.Edges, 1):
                    try:
                        items.append(("%s%d" % (kind, i), e,
                                      _surf(e) if kind == "Face" else _curve(e),
                                      e.Area if kind == "Face" else e.Length))
                    except Exception:
                        continue
                cache[ck] = items
            pt = Part.Vertex(c)
            hits = []
            for nm, e, car, psize in items:
                if kind != "Face" and size > psize + max(tol, psize * 1e-7):
                    continue        # an edge is no longer than the pattern's (a draft can grow a face: its
                                    # centre must still lie in the pattern face, and only one may hold it)
                if not _same_carrier(me, car, tol):
                    continue
                if e.distToShape(pt)[0] > tol * 10:
                    continue
                hits.append(nm)
            if len(hits) == 1:
                return hits[0]
            if hits:
                return None         # more than one: not sure which, no family
    except Exception as _fw_err:
        _fw_log("persistrefs.py:loose_twin", _fw_err)
    return None


class _Map(object):
    """(F12 other copiers) a point map with the multVec / Rotation.multVec interface _twin and _loose_twin use,
    from a matrix (a mirror is not a Placement)."""

    def __init__(self, m):
        self.m = m
        self.alts = [self]      # maps to try, in order; a copy's own coordinates are never tried (a mirror's
                                # copy can sit where another copy of the source is)
        o = m.multVec(App.Vector(0, 0, 0))
        self.Rotation = type("R", (), {"multVec": staticmethod(lambda d: m.multVec(App.Vector(d)) - o)})()

    def multVec(self, p):
        return self.m.multVec(App.Vector(p))

    def matrix(self):
        return self.m


def _mirror_matrix(base, normal):
    n = App.Vector(normal)
    if n.Length <= 1e-12:
        return None
    n.normalize()
    m = App.Matrix(1 - 2 * n.x * n.x, -2 * n.x * n.y, -2 * n.x * n.z, 0,
                   -2 * n.y * n.x, 1 - 2 * n.y * n.y, -2 * n.y * n.z, 0,
                   -2 * n.z * n.x, -2 * n.z * n.y, 1 - 2 * n.z * n.z, 0,
                   0, 0, 0, 1)
    t = n * (2 * App.Vector(base).dot(n))
    m.A14, m.A24, m.A34 = t.x, t.y, t.z
    return m


def _unwrap(owner, depth=0):
    """(F12 other copiers) An object whose shape is a copy of another's: a SubShapeBinder of one object, a Draft
    Clone of one object, a Part Mirroring. Returns (the object the copy comes from, recursively, and the Matrix that
    takes a point of owner's shape to that object's shape), or (owner, None) when owner is no such copy."""
    try:
        if depth > 6 or owner is None:
            return owner, None
        src, m = None, None
        t = owner.TypeId
        proxy = type(getattr(owner, "Proxy", None)).__name__
        if t == "PartDesign::SubShapeBinder" or t == "PartDesign::ShapeBinder":
            sup = list(getattr(owner, "Support", []) or [])
            if len(sup) == 1 and (not sup[0][1] or list(sup[0][1]) in ([""], [])):
                src = sup[0][0]
        elif proxy == "Clone" or ("Clone" in owner.Name and hasattr(owner, "Objects")):
            objs = list(getattr(owner, "Objects", []) or [])
            sc = getattr(owner, "Scale", App.Vector(1, 1, 1))
            if len(objs) == 1 and (sc - App.Vector(1, 1, 1)).Length < 1e-12:
                src = objs[0]
        elif t == "Part::Mirroring":
            src = getattr(owner, "Source", None)
            if src is not None:
                plc = owner.Placement.toMatrix()
                mm = _mirror_matrix(owner.Base, owner.Normal)
                if mm is None:
                    return owner, None
                # owner.Shape = plc * mirror(src.Shape): a point p of it comes from mirror(plc^-1 p)
                m = mm.multiply(plc.inverse())
        if src is None:
            return owner, None
        if m is None:
            # a binder / clone: the same geometry under another placement. Which one depends on the copier (a
            # Clone carries src's local geometry under its own placement; a SubShapeBinder takes src's placed
            # geometry under its own): take the candidate that puts owner's vertices on src's.
            m = _copy_map(owner, src)
            if m is None:
                return owner, None
        inner, m2 = _unwrap(src, depth + 1)
        return inner, (m2.multiply(m) if m2 is not None else m)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:unwrap", _fw_err)
        return owner, None


def _copy_map(owner, src):
    """The Matrix taking a point of owner's shape (a copy of src's) to src's shape, checked on vertices, or None."""
    try:
        osh, ssh = owner.Shape, src.Shape
        if osh.isNull() or ssh.isNull() or not osh.Vertexes or len(osh.Vertexes) != len(ssh.Vertexes):
            return None
        tol = max(ssh.BoundBox.DiagonalLength, 1.0) * 1e-6 + 1e-7
        oi = osh.Matrix.inverse()
        cands = [oi, ssh.Matrix.multiply(oi)]
        pts = [v.Point for v in osh.Vertexes[:6]]
        sv = [v.Point for v in ssh.Vertexes]
        for m in cands:
            if all(any((m.multVec(p) - q).Length <= tol for q in sv) for p in pts):
                return m
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_map", _fw_err)
    return None


def _unplace(owner):
    """The map from owner's shape to its Body's own (unplaced) frame: the inverse of the Body's placement, and
    (other copiers) through a binder / clone / mirror copy of the Body first. None when nothing to map."""
    inner, m = _unwrap(owner)
    if inner is not owner:
        try:
            ip = _unplace(inner) if inner is not None else None
            if m is None:
                return ip
            out = _Map(m)
            if ip is not None:
                im = ip.matrix() if isinstance(ip, _Map) else ip.toMatrix()
                out.alts.append(_Map(im.multiply(m)))
            return out
        except Exception as _fw_err:
            _fw_log("persistrefs.py:unplace_copy", _fw_err)
            return None
    try:
        body = owner if owner.TypeId == "PartDesign::Body" else next(
            (b for b in owner.InList if b.TypeId == "PartDesign::Body"), None)
        plc = body.Placement if body is not None else None
        if plc is None or plc.isIdentity():
            return None
        return plc.inverse()
    except Exception:
        return None


def _resolve(owner, shape, sub, cache):
    """(pattern feature's shape, name there) for shape's sub when it is a copy in a pattern feature of owner's
    history, else None."""
    alt = _unplace(owner)
    for pshape in _pattern_shapes(owner, cache):
        if pshape.isSame(shape):
            continue
        t = _twin(pshape, shape, sub, cache, alt)
        if t is None:
            continue
        name = _lr().mapped(pshape, t)
        fam = _family(name)
        if fam and _family_count(pshape, fam, cache) >= 2:
            return pshape, t
    return None


def _fam_shape(shape, fam, cache, owner):
    """The shape fam's members are counted in: shape itself, or (r7) the pattern feature's own shape."""
    if owner is None or _family_count(shape, fam, cache):
        return shape
    for pshape in _pattern_shapes(owner, cache):
        if _family_count(pshape, fam, cache):
            return pshape
    return shape


def family_count(shape, fam, cache=None, owner=None):
    cache = {} if cache is None else cache
    if _is_pat(fam):
        f = _pat_feat(owner, fam)
        return _pat_count(f) if f is not None else 0
    return _family_count(_fam_shape(shape, fam, cache, owner), fam, cache)


def copy_name(shape, sub, fam, cache=None, owner=None):
    """The mapped name of shape's sub where fam's members are named (see _fam_shape), or None when the element
    is not there (another element, or changed by a later feature)."""
    cache = {} if cache is None else cache
    if _is_pat(fam):
        got = _pat_copy(owner, shape, sub, cache, only=fam[1])
        return got[3] if got is not None else None
    fs = _fam_shape(shape, fam, cache, owner)
    if fs is shape:
        return _lr().mapped(shape, sub)
    t = _twin(fs, shape, sub, cache, _unplace(owner))
    return _lr().mapped(fs, t) if t is not None else None


def _learn_copy(k, shape, sub, cache, owner=None):
    info = copy_info(shape, sub, cache, owner)
    if info is not None:
        _copies[k] = info
    else:
        _copies.pop(k, None)


def _near(shape, like, mid, tol, cache):
    """(F12 r7) Names of shape's elements of like's kind whose middle is at mid: a copy back after a later
    feature may come back under another number (the later feature's elements are numbered after it)."""
    kind = "Face" if like.startswith("Face") else "Vertex" if like.startswith("Vertex") else "Edge"
    out = []
    try:
        for i in range(1, len({"Face": shape.Faces, "Vertex": shape.Vertexes}.get(kind, shape.Edges)) + 1):
            m = _middle(shape, "%s%d" % (kind, i))
            if m is not None and (m - mid).Length <= tol:
                out.append("%s%d" % (kind, i))
    except Exception as _fw_err:
        _fw_log("persistrefs.py:near", _fw_err)
    return tuple(out)


def _veto(mk, went, shape, short, tol):
    """(F12 r7) The refused pick's own name (in the shape it picks from) is vetoed too, where it differs from
    the pattern feature's name in went: through a later feature, the copy that took the gone copy's number has
    the same compact name there, and a same-name re-bind (rebuildretry, picksgeo) would put the pick on it."""
    try:
        tip = _lr().mapped(shape, short)
        if tip and _lr().birth(tip) is not None and _lr().birth(tip) != _lr().birth(went[3]):
            _lr().gone_at(tip, went[2], tol, mk[0])
            _copytip[mk] = tip
    except Exception as _fw_err:
        _fw_log("persistrefs.py:veto", _fw_err)


def _unveto(mk):
    tip = _copytip.pop(mk, None)
    if tip:
        _lr().back(tip, mk[0])


def _copy_moved(shape, mk, short, cache, owner=None):
    return copy_went(shape, _copies.get(mk), short, cache, owner)


def copy_went(shape, was, short, cache=None, owner=None):
    """None: not a pattern copy pick (was None), or short is still the pick. Else was (family, copies, middle,
    name as learned): the copy count changed and the element now under the pick's name is not that copy."""
    if was is None:
        return None
    cache = {} if cache is None else cache
    fam, n, mid, name = was
    now_mid = _middle(shape, short)
    tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4
    here = now_mid is not None and (now_mid - mid).Length <= tol
    now_name = copy_name(shape, short, fam, cache, owner)      # (r7) named where the family is
    if family_count(shape, fam, cache, owner) == n:
        if here or (now_name is not None if _is_pat(fam) else _family(now_name) == fam):
            return None     # same count: the spacing changed and the copy moved with its pattern
        return was
    # the count changed: only the same copy (same birth, copy marker included) where it was is the pick.
    # Another copy now at that spot (overall length kept, copy 3 gone, copy 2 moved onto its place) is not.
    b_old, b_now = _lr().birth(name), _lr().birth(now_name)
    if _is_pat(fam):
        # (K5) the names of these copies say nothing of the copy: only an element of the same pattern where it
        # was, with the same history name, is the pick; anything else is refused (lost, visible)
        if here and now_name is not None and b_old is not None and b_old == b_now:
            return None
        return was
    if here and (b_old is None or b_old == b_now):
        return None
    return was


def _peer_feat(shape, x, y, cache, owner):
    """(F12 r12) The pattern / mirror feature (PartDesign Transformed) of owner's history in whose own shape x and y
    are two different elements alike (same kind, size, carrier) of a group that has a copy that feature made: x and y
    are copies of one pattern, the original included. None if not."""
    alt = _unplace(owner)
    for f in _pat_feats(owner, cache):
        try:
            psh = _fshape(f, cache)
            tx, ty = _twin(psh, shape, x, cache, alt), _twin(psh, shape, y, cache, alt)
            if not tx or not ty or tx == ty or tx[:4] != ty[:4]:
                continue
            kind = "Face" if tx.startswith("Face") else "Vertex" if tx.startswith("Vertex") else "Edge"
            if _like_key(psh, kind, psh.getElement(tx)) != _like_key(psh, kind, psh.getElement(ty)):
                continue
            if _pat_made(f, tx, kind, cache) or _pat_made(f, ty, kind, cache):
                return f
        except Exception as _fw_err:
            _fw_log("persistrefs.py:peer_feat", _fw_err)
    return None


def _copy_peer(shape, mk, short, found, sub, cache, owner):
    """(F12 r12, review N2 r4 P1) None when found is not another copy of the pick's pattern or mirror (original
    included): the usual rules. Else "keep" when FreeCAD's name is valid and the pattern's count is unchanged (FreeCAD
    names copies by number, so its name follows the copy: the found element only sits where the pick was), or
    "refuse": moving a pick onto another copy of its pattern is never the same pick."""
    try:
        was = _copies.get(mk)
        if "?" in sub:
            if was is None or not _is_pat(was[0]):
                return None
            f = _pat_feat(owner, was[0])
            if f is None:
                return None
            alt = _unplace(owner)
            psh = _fshape(f, cache)
            t = _twin(psh, shape, found, cache, alt)
            kind = was[0][2]
            if not t or not t.startswith(kind):
                return None
            key = _like_key(psh, kind, psh.getElement(t))
            els = {"Face": psh.Faces, "Vertex": psh.Vertexes}.get(kind, psh.Edges)
            alike = [("%s%d" % (kind, i)) for i, e in enumerate(els, 1) if _like_key(psh, kind, e) == key]
            return "refuse" if len(alike) >= 2 and any(_pat_made(f, n, kind, cache) for n in alike) else None
        f = _peer_feat(shape, short, found, cache, owner)
        if f is None:
            return None
        if was is not None and _is_pat(was[0]) and was[0][1] == f.Name and _pat_count(f) != was[1]:
            return "refuse"
        return "keep"
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_peer", _fw_err)
        return None


def copy_kept(shape, was, short, cache=None, owner=None):
    """(F12 r10, K5) True when short is the very pattern copy that was learned, where it was (same middle, an
    element of the same pattern / family, same history name): then nothing else may move the pick (the match by
    place in the part's box would take another copy once the pattern grows)."""
    if was is None:
        return False
    try:
        cache = {} if cache is None else cache
        fam, n, mid, name = was
        now_mid = _middle(shape, short)
        tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4
        if now_mid is None or (now_mid - mid).Length > tol:
            return False
        now_name = copy_name(shape, short, fam, cache, owner)
        if now_name is None or not (_is_pat(fam) or _family(now_name) == fam):
            return False
        b_old, b_now = _lr().birth(name), _lr().birth(now_name)
        return b_old is not None and b_old == b_now
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_kept", _fw_err)
        return False


NEEDS = "FwNeedsRepick"     # saved with the feature: its picks must be selected again (not learned)


def _flag(obj, on):
    """Keep "select again" across save and reopen; only a new pick by the user clears it."""
    try:
        if NEEDS not in obj.PropertiesList:
            if not on:
                return
            obj.addProperty("App::PropertyBool", NEEDS, "Base",
                            "The picks must be selected again (the part changed before they were saved)",
                            0, False, True)
        if getattr(obj, NEEDS) != on:
            setattr(obj, NEEDS, on)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:needs", _fw_err)


def _saved_stale(obj, items):
    """A target obj picks from was saved before it was rebuilt (Touched or Invalid)."""
    try:
        return any("Touched" in t.State or "Invalid" in t.State for t, _s in items)
    except Exception:
        return False


# ----------------------------------------------------------------------------- the links
def _owners(doc):
    for obj in doc.Objects:
        try:
            if obj.isDerivedFrom("PartDesign::Feature") or obj.TypeId == "Sketcher::SketchObject" \
                    or obj.TypeId.startswith("PartDesign::") and "Datum" in obj.TypeId \
                    or obj.TypeId in ("PartDesign::Plane", "PartDesign::Line", "PartDesign::Point"):
                yield obj
        except Exception:
            continue


def links(obj):
    """[(prop, [(target, [subs])])] for obj's links to sub-elements."""
    out = []
    for prop in obj.PropertiesList:
        if prop in SKIP_PROPS:
            continue
        try:
            if obj.getTypeIdOfProperty(prop) not in LINK_TYPES:
                continue
            value = getattr(obj, prop)
        except Exception:
            continue
        if not value:
            continue
        if isinstance(value, tuple) and len(value) == 2 and not isinstance(value[0], tuple):
            value = [value]
        items = []
        for item in value:
            try:
                target, subs = item
            except Exception:
                continue
            if target is None:
                continue
            subs = [subs] if isinstance(subs, str) else list(subs or [])
            subs = [s for s in subs if s]
            if subs and hasattr(target, "Shape"):
                items.append((target, subs))
        if items:
            out.append((prop, items))
    return out


def _target_ok(target):
    """The target's shape is the one the picks are on: it built, or it failed and shows the model
    as it was before it (rebuildretry.carry_on, as SolidWorks)."""
    try:
        if target.Shape.isNull():
            return False
        if "Invalid" not in target.State:
            return True
        base = getattr(target, "BaseFeature", None)
        return base is not None and target.Shape.isPartner(base.Shape)
    except Exception:
        return False


def _built(target):
    try:
        return "Invalid" not in target.State and not target.Shape.isNull()
    except Exception:
        return False


def _hash(shape):
    try:
        return shape.hashCode()
    except Exception:
        return None


def learn(doc, saved=False):
    """Remember every pick as it is now (saved=True: as the file has it, before any rebuild)."""
    supp = _any_suppressed(doc)         # extapps/66: once for the pass, not once per owner
    cache = {}
    for obj in _owners(doc):
        if not saved and "Invalid" in obj.State:
            continue
        if not saved and (getattr(obj, "Suppressed", False) or _upstream_suppressed(obj, supp)):
            # a suppressed feature, or one whose parent is: its names are not read against the model
            # now (the edge is not there, the name is another edge's). Learned here, that other edge
            # would be "found" as the pick when the feature comes back.
            continue
        if saved and getattr(obj, NEEDS, False):
            _stale.add((doc.Name, obj.Name))    # flagged in an earlier session and not picked again since
        for prop, items in links(obj):
            _picked[(doc.Name, obj.Name, prop)] = [(t.Name, [_short(x) for x in subs]) for t, subs in items]
            if saved and _saved_stale(obj, items):
                # the names were not rebuilt against the part as saved: learning them from it now
                # would take another edge for the pick
                _stale.add((doc.Name, obj.Name))
                _flag(obj, True)
                App.Console.PrintLog("FreeCAD: %s was saved before it was rebuilt; its picks are not learned\n"
                                     % obj.Label)
            if (doc.Name, obj.Name) in _stale:
                continue        # until the user picks again (forget)
            for target, subs in items:
                if not saved and not _built(target):
                    continue        # not on a failed feature's stand-in shape: the picks as they were before
                try:
                    shape = target.Shape
                except Exception:
                    continue
                if shape.isNull():
                    continue
                norm = _norm(shape)
                for n, sub in enumerate(subs):
                    k = (doc.Name, obj.Name, prop, target.Name, n)
                    if k in _doubt or "?" in sub:
                        continue        # (a name FreeCAD marks as lost names nothing to learn, also as saved)
                    sig = signature(shape, sub, norm)
                    if sig is not None:
                        _memo[k] = sig
                        if k in _copygone:
                            _lr().back(_copygone.pop(k)[3], k[0])
                            _unveto(k)
                        if sig[0] in ("Edge", "Face"):
                            _learn_copy(k, shape, sub, cache, target)   # (F12b) faces too; (r7) after later features
                        if sig[0] == "Edge":
                            sides = _edge_sides(shape, sub)
                            if sides is not None:
                                _sides[k] = sides
                            hole = _on_hole(shape, sub)
                            if hole is not None:
                                _rims[k] = norm(hole)
                                b = _lr().mapped(shape, sub)
                                if b:
                                    _births[k] = b
                                else:
                                    _births.pop(k, None)
                            else:
                                _rims.pop(k, None)
                                _births.pop(k, None)
                _seen[(doc.Name, obj.Name, prop, target.Name)] = _hash(shape)
                _box[(doc.Name, obj.Name, prop, target.Name)] = shape.BoundBox.DiagonalLength


def check(doc):
    """Move the picks whose name now points elsewhere back to their element. Returns the owners
    changed; learns the picks that are right."""
    changed = []
    supp = _any_suppressed(doc)         # extapps/66: once for the pass, not once per owner
    cache = {}
    for obj in _owners(doc):
        if getattr(obj, "Suppressed", False):
            continue            # a suppressed feature is not rebuilt: its picks wait as they are
        hold = _upstream_suppressed(obj, supp)
        for prop, items in links(obj):
            new_items, touched = [], False
            for target, subs in items:
                if not _target_ok(target):
                    new_items.append((target, subs))
                    continue
                shape = target.Shape
                key = (doc.Name, obj.Name, prop, target.Name)
                h = _hash(shape)
                lost = any(s.startswith("?") or "?" in s for s in subs)
                if h is not None and _seen.get(key) == h and not lost and "Invalid" not in obj.State:
                    new_items.append((target, subs))
                    continue
                norm = _norm(shape)
                was = _box.get(key)
                diag = shape.BoundBox.DiagonalLength
                wild = was is not None and (diag > was * BOX or diag * BOX < was)   # e.g. the first feature suppressed
                out, taken = [], set()
                for n, sub in enumerate(subs):
                    short = _short(sub)
                    mk = (doc.Name, obj.Name, prop, target.Name, n)
                    _doubt.discard(mk)
                    memo = _memo.get(mk)
                    relinked = False
                    if memo is None:
                        memo = _moved_target(doc.Name, obj.Name, prop, target.Name, n)
                        relinked = memo is not None
                    if memo is None and "?" in sub:
                        out.append(sub)     # lost and never learned: Edge10 now may be any edge (or face)
                        taken.add(short)
                        continue
                    gonecopy = _copygone.get(mk)
                    if gonecopy is not None and "?" in sub:
                        # (F12) the picked pattern copy went: it comes back only when the copy is there again
                        fam, n, mid, name, was_short = gonecopy
                        back = None
                        for cand in (short, was_short) + _near(shape, was_short, mid, max(diag, 1.0) * 1e-4, cache):
                            m = _middle(shape, cand)
                            cn = copy_name(shape, cand, fam, cache, target)
                            b_old = _lr().birth(name)
                            if m is not None and (m - mid).Length <= max(diag, 1.0) * 1e-4 and \
                                    (cn is not None if _is_pat(fam) else _family(cn) == fam) and (b_old is None or _lr().birth(cn) == b_old) \
                                    and cand not in taken:
                                back = cand
                                break
                        if back is not None and not hold:
                            _copygone.pop(mk, None)
                            _lr().back(name, mk[0])
                            _unveto(mk)
                            out.append(back)
                            taken.add(back)
                            touched = True
                        else:
                            out.append(sub)
                            taken.add(short)
                        continue
                    if memo is not None and not relinked and "?" not in sub and not hold:
                        went = _copy_moved(shape, mk, short, cache, target)
                        if went is not None:
                            refused.append((doc.Name, obj.Label, prop, sub, short))
                            _lr().refuse("persistrefs", obj.Label, prop, sub, short,
                                         "the pattern copy it was on is gone (the copy count changed)")
                            _copygone[mk] = went + (short,)
                            _lr().gone_at(went[3], went[2], max(diag, 1.0) * 1e-4, mk[0])
                            _veto(mk, went, shape, short, max(diag, 1.0) * 1e-4)
                            out.append("?" + short)
                            taken.add(short)
                            touched = True
                            continue
                        if copy_kept(shape, _copies.get(mk), short, cache, target):
                            out.append(sub)     # (K5) the same copy where it was: kept
                            taken.add(short)
                            continue
                    now = signature(shape, short, norm)
                    s = score(memo, now) if memo is not None else None
                    born = _births.get(mk) if memo is not None and not relinked else None
                    if born and "?" not in sub and not wild and _lr().same(born, shape, short) is True:
                        # 1098 (N1): FreeCAD's history name still resolves to the hole rim that was
                        # picked, wherever a dimension moved the hole: it is the pick (SOLIDWORKS keeps it)
                        out.append(sub)
                        taken.add(short)
                        continue
                    if memo is None or (s is not None and s <= AGREE and not sub.startswith("?")):
                        out.append(short if sub.startswith("?") else sub)
                        taken.add(short)
                        continue
                    found = None if wild else find(shape, memo, taken)
                    if found and found != short and memo[0] == "Edge" and _gone(shape, mk, found):
                        # not moved: taken away (the faces it ran between no longer meet there)
                        gone.append((doc.Name, obj.Label, prop, sub))
                        App.Console.PrintLog("FreeCAD: %s %s %s is gone from the model (not moved to %s)\n"
                                             % (obj.Label, prop, sub, found))
                        found = None
                        if "?" not in sub and not hold:
                            out.append("?" + short)     # its number now names another edge
                            taken.add(short)
                            touched = True
                            continue
                    kin = _lr().same(born, shape, found) if born and found else None
                    if found and (kin is False or (kin is not True and _strict(memo, sub, mk, relinked)
                                                   and not _same_pick(shape, mk, memo, found, norm, "?" in sub))):
                        # 1098: a rim born of another hole is never the pick, even where the picked
                        # hole was (holes swapped places); one born of the picked hole is, wherever it is
                        refused.append((doc.Name, obj.Label, prop, sub, found))
                        App.Console.PrintLog("FreeCAD: %s %s %s is missing; not moved to %s. Select it again.\n"
                                             % (obj.Label, prop, sub, found))
                        found = None
                        if "?" not in sub and not hold:
                            # the number now names another element: mark it lost, so the feature
                            # reports the missing pick instead of working on that element
                            out.append("?" + short)
                            taken.add(short)
                            touched = True
                            continue
                    if hold and found != short:
                        found = None        # only a lost name put back on the same element
                    if found and found != short and not wild:
                        peer = _copy_peer(shape, mk, short, found, sub, cache, target)
                        if peer == "keep":
                            # (F12 r12, P1) FreeCAD's own name and the element found are copies of one pattern /
                            # mirror whose count did not change: FreeCAD renames by copy, so its name is the pick;
                            # moving it to the copy that now sits where the pick was is never the same pick
                            out.append(sub)
                            taken.add(short)
                            continue
                        if peer == "refuse":
                            refused.append((doc.Name, obj.Label, prop, sub, found))
                            App.Console.PrintLog("FreeCAD: %s %s %s is missing; not moved to %s (another copy of its "
                                                 "pattern). Select it again.\n" % (obj.Label, prop, sub, found))
                            if "?" not in sub and not hold:
                                out.append("?" + short)
                                taken.add(short)
                                touched = True
                            else:
                                out.append(sub)
                                taken.add(short)
                            continue
                    if found and found != short:
                        moved.append((doc.Name, obj.Label, prop, sub, found, [round(x, 3) for x, _y in last_scores], wild))
                        App.Console.PrintLog("FreeCAD: %s %s %s -> %s (found by its geometry)\n"
                                             % (obj.Label, prop, sub, found))
                        out.append(found)
                        taken.add(found)
                        touched = True
                    elif found == short and "?" in sub:
                        out.append(found)
                        taken.add(found)
                        touched = True
                    else:
                        if found is None and not hold:
                            _doubt.add(mk)      # keep the pick as it was; do not learn the wrong one
                        out.append(sub)
                        taken.add(short)
                new_items.append((target, out))
                _seen[key] = h
            if touched:
                try:
                    _write(obj, prop, new_items)
                    _picked[(doc.Name, obj.Name, prop)] = [(t.Name, [_short(x) for x in subs]) for t, subs in new_items]
                    changed.append(obj)
                except Exception as error:
                    App.Console.PrintLog("FreeCAD: could not repick %s.%s (%s)\n" % (obj.Label, prop, error))
    _surfaces.clear()
    return changed


def _any_suppressed(doc):
    """Anything in the document suppressed (extapps/66: asked once per pass over the owners)."""
    try:
        return any(getattr(o, "Suppressed", False) for o in doc.Objects)
    except Exception:
        return True             # unknown: let _upstream_suppressed look as before


def _upstream_suppressed(obj, any_suppressed=None):
    """A feature obj is built on is suppressed: obj's picks are gone only for now (in SolidWorks
    too, the children of a suppressed feature fail and come back with it), so they are not moved.
    "Built on" is SolidWorks' parent/child relation (suppress.parents: the features that made the
    edges and faces obj picks), not every feature that comes before obj: with a cut suppressed, a
    later fillet on the first extrude's edges still has its edges, under other names."""
    try:
        if any_suppressed is False or (any_suppressed is None and
                                       not any(getattr(o, "Suppressed", False) for o in obj.Document.Objects)):
            return False
        from . import suppress
        return any(getattr(p, "Suppressed", False) for p in suppress.parents(obj))
    except Exception:
        return False


def _moved_target(doc, owner, prop, target, n):
    """The pick's signature from the feature it pointed into before: a feature inserted before
    a fillet (rolled back, a cut added, rolled forward) becomes the fillet's base, and its edges
    are looked for on the new base."""
    for k, sig in _memo.items():
        if k[0] == doc and k[1] == owner and k[2] == prop and k[4] == n and k[3] != target:
            return sig
    return None


def _write(obj, prop, items):
    kind = obj.getTypeIdOfProperty(prop)
    if kind in ("App::PropertyLinkSub", "App::PropertyLinkSubHidden"):
        target, subs = items[0]
        setattr(obj, prop, (target, subs))
    else:
        setattr(obj, prop, [(target, tuple(subs)) for target, subs in items])


def after_rebuild(doc):
    """check(), then one rebuild of what moved (no loop), then learn what is right."""
    if doc.Name in _busy:
        return []
    _busy.add(doc.Name)
    try:
        changed = []
        for _round in range(6):         # down the tree: a pick on a re-linked feature is found once it rebuilt
            now = check(doc)
            if not now:
                break
            changed += [o for o in now if o not in changed]
            for obj in now:
                try:
                    obj.touch()
                except Exception as _fw_err:
                    _fw_log("persistrefs.py:414", _fw_err)
            doc.recompute()
            try:
                from . import rebuildretry
                rebuildretry.carry_on(doc)      # past a failed feature, so the next round sees the model
            except Exception as _fw_err:
                _fw_log("persistrefs.py:420", _fw_err)
        learn(doc)
        return changed
    finally:
        _busy.discard(doc.Name)


def forget(obj, prop=None):
    """The user picked again (an edit, not a rebuild): what they picked now is the pick."""
    name = obj.Document.Name
    for d in (_memo, _seen, _picked, _box, _sides):
        for k in [k for k in d if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
            del d[k]
    for k in [k for k in _doubt if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        _doubt.discard(k)
    for k in [k for k in _rims if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        del _rims[k]
    for k in [k for k in _births if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        del _births[k]
    for d in (_copies, _copygone):
        for k in [k for k in d if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
            if d is _copygone:
                _lr().back(d[k][3], k[0])
                _unveto(k)
            del d[k]
    _stale.discard((name, obj.Name))
    _flag(obj, False)


class _Watch:
    def slotBeforeRecomputeDocument(self, doc):
        if doc.Name not in _learned and not doc.Restoring:
            _restored(doc)          # the first rebuild after opening: the picks as saved first
        _recomputing.add(doc.Name)

    def slotChangedObject(self, obj, prop):
        try:
            doc = obj.Document.Name
        except Exception:
            return
        if doc in _recomputing or doc in _busy or prop in SKIP_PROPS:
            return
        try:
            if obj.Document.Recomputing:
                # (F12) FreeCAD re-binding a pick's name while it rebuilds, not the user picking again.
                # FreeCAD 1.1.4 never tells Python observers a rebuild starts, so _recomputing stays empty
                # there and this change used to wipe what the pick was (a gone split piece then followed
                # its sibling silently).
                return
        except Exception as _fw_err:
            _fw_log("persistrefs.py:recomputing", _fw_err)
        try:
            if obj.Document.Transacting:
                return          # Undo / Redo puts an older pick back: what it was picked as still holds
        except Exception as _fw_err:
            _fw_log("persistrefs.py:454", _fw_err)
        try:
            from . import rebuildretry
            if doc in rebuildretry._busy:
                return          # a feature rebuilt past a failed one (carry_on), not the user
        except Exception as _fw_err:
            _fw_log("persistrefs.py:460", _fw_err)
        try:
            if obj.getTypeIdOfProperty(prop) not in LINK_TYPES:
                return
            now = [(t.Name, [_short(x) for x in subs]) for t, subs in dict(links(obj)).get(prop, [])]
            had = _picked.get((doc, obj.Name, prop))
            if had is not None and had == now:
                return          # FreeCAD only re-marked a name (?Edge35): the same picks
            if had is not None and [x for _t, x in had] == [x for _t, x in now] and \
                    getattr(obj, "BaseFeature", None) is not None and \
                    [t for t, _x in now] == [obj.BaseFeature.Name] * len(now):
                # a feature went in before this one (rolled back, a cut added): FreeCAD moved the
                # picks onto the new base under the same names. They are still the user's picks:
                # keep what they were, so check() finds them on the new base.
                _picked[(doc, obj.Name, prop)] = now
                return
            forget(obj, prop)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:478", _fw_err)

    def slotRecomputedDocument(self, doc):
        _recomputing.discard(doc.Name)
        if doc.Name in _busy:
            return
        try:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda name=doc.Name: _later(name))
        except Exception as _fw_err:
            _fw_log("persistrefs.py:488", _fw_err)

    def slotDeletedDocument(self, doc):
        name = doc.Name
        for d in (_memo, _seen, _picked, _box, _sides):
            for k in [k for k in d if k[0] == name]:
                del d[k]
        for k in [k for k in _rims if k[0] == name]:
            del _rims[k]
        for k in [k for k in _births if k[0] == name]:
            del _births[k]
        for k in [k for k in _stale if k[0] == name]:
            _stale.discard(k)
        for d in (_copies, _copygone, _copytip):    # (F12 r2) a later document may get the same name
            for k in [k for k in d if k[0] == name]:
                del d[k]
        try:
            _lr().forget_doc(name)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:forget_doc", _fw_err)
        _recomputing.discard(name)
        _learned.discard(name)


def _later(name):
    try:
        doc = App.getDocument(name)
    except Exception:
        return
    after_rebuild(doc)


def _restored(doc):
    if doc.Name in _learned:
        return
    _learned.add(doc.Name)
    try:
        learn(doc, saved=True)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: persistent references: %s\n" % error)


_watch = []


def install():
    if _watch:
        return
    _watch.append(_Watch())
    App.addDocumentObserver(_watch[0])
    try:
        from . import restorehook
        restorehook.on_restored(_restored)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:529", _fw_err)
