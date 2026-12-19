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


def _is_binder(obj):
    try:
        return obj.TypeId == "PartDesign::SubShapeBinder"
    except Exception:
        return False


def _link_prop(obj, prop):
    """(0.5.5 binder guard) a pick property persistrefs looks after. A Shape Binder's Support is an XLink list:
    FreeCAD renames its face / edge pick by number like any other, so on a pattern copy that goes away it moved
    to another copy with no warning. Only the binder's Support is taken, no other XLink."""
    try:
        kind = obj.getTypeIdOfProperty(prop)
    except Exception:
        return False
    if kind in LINK_TYPES:
        return True
    return kind == "App::PropertyXLinkSubList" and prop == "Support" and _is_binder(obj)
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
    kind = next((k for k in ("Face", "Vertex") if fam[0].startswith(k)), "Edge")    # (F12b) faces, vertices too
    once = cache.get("famcount_on")
    if once is None:        # (053q r2, F12 review) the switch is read once per cache (one learn pass), not per call
        once = cache["famcount_on"] = App.ParamGet(_FW_PARAMS).GetBool("PickFamilyCountOnce", True)
    if not _FAMCOUNT_ONCE[0] or not once:
        key = (id(shape), fam)
        if key not in cache:
            n = 0
            for i in range(1, len({"Face": shape.Faces, "Vertex": shape.Vertexes}.get(kind, shape.Edges)) + 1):
                if _family(_lr().mapped(shape, "%s%d" % (kind, i))) == fam:
                    n += 1
            cache[key] = n
        return cache[key]
    # speed-053q: one walk per shape and kind counts every family (was one walk per family asked, ~10 per
    # rebuild on a 40-feature part). The shape is kept in the entry, so its id cannot be reused by another
    # shape while this cache lives (the per-family key above could be).
    key = ("famcount", id(shape), kind)
    got = cache.get(key)
    if got is None or got[0] is not shape:
        counts = {}
        # (053q r2) countElement: the old line built the Faces, Vertexes and Edges lists (one Python object per
        # element, ~1-2 ms on a 40-feature part) to read one length
        for i in range(1, _count(shape, kind) + 1):
            f = _family(_lr().mapped(shape, "%s%d" % (kind, i)))
            if f is not None:
                counts[f] = counts.get(f, 0) + 1
        got = cache[key] = (shape, counts)
    return got[1].get(fam, 0)


def _elements(shape, kind):
    """(053q r2) shape's Faces, Vertexes or Edges: only the list asked for is built (the old dict literal built all
    three, one Python object per element, to use one)."""
    return getattr(shape, {"Face": "Faces", "Vertex": "Vertexes"}.get(kind, "Edges"))


def _count(shape, kind):
    try:
        return shape.countElement(kind)
    except Exception:
        return len({"Face": shape.Faces, "Vertex": shape.Vertexes}.get(kind, shape.Edges))


_FW_PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
_FAMCOUNT_ONCE = [True]     # tests turn the new count off here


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
                for i, e in enumerate(_elements(psh, kind), 1):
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
            for i, e in enumerate(_elements(pshape, kind), 1):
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
        for i, e in enumerate(_elements(pshape, kind), 1):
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


_csize = {}          # (K5 r3b) (family, learned name, learned middle) -> the learned element's size (area / length)


def _csize_key(was):
    m = was[2]
    return (repr(was[0]), was[3], None if m is None else (round(m.x, 6), round(m.y, 6), round(m.z, 6)))


def _size_of(shape, sub):
    try:
        el = shape.getElement(sub)
        return el.Area if sub.startswith("Face") else el.Length if sub.startswith("Edge") else 0.0
    except Exception:
        return None


def _same_size(was, shape, sub):
    """(K5 r3b, review H1) True when shape's sub has the size learned with the pick (face area / edge length, within
    1e-6 relative). Two faces of one copy can share a centre (a tube's inner and outer cylinder): the place alone does
    not tell them apart. Unknown learned size: False (refused, as before r3)."""
    want = _csize.get(_csize_key(was))
    got = _size_of(shape, sub)
    if want is None or got is None:
        return False
    return abs(got - want) <= 1e-6 * max(abs(want), 1.0)


def _learn_copy(k, shape, sub, cache, owner=None):
    info = copy_info(shape, sub, cache, owner)
    if info is not None:
        _copies[k] = info
        if _is_pat(info[0]):
            _csize[_csize_key(info)] = _size_of(shape, sub)     # (K5 r3b, review H1)
        r = _pat_rank_of(owner, shape, sub, info[0], cache) if _is_pat(info[0]) else None
        if r is not None:
            _ranks[k] = r
        else:
            _ranks.pop(k, None)
        c = _copy_index_of(owner, shape, sub, info[0], cache) if _is_pat(info[0]) else None
        if c is None and not _is_pat(info[0]):
            c = _draft_index_of(owner, shape, sub, cache)       # (0.5.5) a Draft array's copy: its own digits
        if c is None:
            c = _hist_index_of(owner, shape, sub, cache)        # (0.5.5 follow-up) made from a copy by a later feature
        if c is not None:
            _cidx[k] = c
            if k[2] == "ExternalGeometry":
                try:
                    m = shape.getElementMappedName(_short(sub))
                    m = m[0] if isinstance(m, (tuple, list)) else m
                    if m and m != _short(sub):
                        _extref[k] = (m if m.startswith(";") else ";" + m, _short(sub))
                except Exception:
                    pass
        else:
            _cidx.pop(k, None)
    else:
        _copies.pop(k, None)
        _ranks.pop(k, None)
        _cidx.pop(k, None)
        # (0.5.5) a Draft array's copy whose names share no family (a 2D/3D ortho array): its own digits
        c = _draft_index_of(owner, shape, sub, cache) if owner is not None else None
        if c is None and owner is not None:
            c = _hist_index_of(owner, shape, sub, cache)        # (0.5.5 follow-up) made from a copy by a later feature
        if c is not None:
            _cidx[k] = c


# (F12 post-release, fewer over-strict) a pick whose name FreeCAD lost ("?") while the pattern kept its count (only
# the spacing changed): the same copy is found again by its place among the pattern's like elements.
_ranks = {}         # memo key -> (copy id, how many like elements, like key, settings) in the pattern feature's own shape


def _like_full(sh, kind, e):
    k = _like_key(sh, kind, e)
    if kind == "Vertex":
        try:
            import Part
            k = (k, tuple(sorted((type(f_.Surface).__name__, round(f_.Area, 3)) for f_ in sh.ancestorsOfType(e, Part.Face))))
        except Exception:
            pass
    return k


def _pat_likes(f, psh, kind, key, cache):
    ck = ("likelist", f.Name, kind, key)
    if ck not in cache:
        els = {"Face": psh.Faces, "Vertex": psh.Vertexes}.get(kind, psh.Edges)
        cache[ck] = [i for i in range(1, len(els) + 1) if _like_full(psh, kind, els[i - 1]) == key]
    return cache[ck]


def _copy_id(psh, name, f=None, cache=None):
    """(N2 r5) FreeCAD's history name of a pattern feature's own element: the same copy keeps it when only the
    spacing changes (the copy marker in it is the copy's number). None when the shape has no element map.
    (review N2 r5, N1) Copy ids are comparable ONLY at an unchanged copy count and pattern settings (_pat_sig):
    FreeCAD numbers copies across a MultiTransform's whole transform list, so raising one transform's count
    (linear x mirror, 3 -> 4) renumbers the copies of the others. Every caller checks count and settings first.
    (N3) With f, the original (an element f did not make: it is in f's base) is "@orig": right after a file is
    opened, before a recompute, its history name can be missing while the copies keep theirs."""
    if f is not None:
        try:
            kind = "Face" if name.startswith("Face") else "Vertex" if name.startswith("Vertex") else "Edge"
            base = getattr(f, "BaseFeature", None)
            bsh = _fshape(base, cache if cache is not None else {}) if base is not None else None
            if bsh is not None and not bsh.isNull() and \
                    _twin_exact(bsh, psh, name, cache if cache is not None else {}, None) is not None:
                return "@orig"
        except Exception as _fw_err:
            _fw_log("persistrefs.py:copy_id", _fw_err)
    try:
        m = psh.getElementMappedName(name)
        if isinstance(m, (tuple, list)):
            m = m[0] if m else None
        return str(m) if m and m != name else None
    except Exception:
        return None


def _pat_rank_of(owner, shape, sub, fam, cache):
    """(rank, total, like key) of shape's sub among the elements of its pattern feature's own shape that are like it."""
    try:
        f = _pat_feat(owner, fam)
        if f is None:
            return None
        psh = _fshape(f, cache)
        t = _twin(psh, shape, sub, cache, _unplace(owner))
        if t is None:
            return None
        kind = fam[2]
        key = _like_full(psh, kind, psh.getElement(t))
        members = _pat_likes(f, psh, kind, key, cache)
        n = int(t[len(kind):])
        # (N2 r5, review N2 r4 R1) the copy is told by FreeCAD's own name for it in the pattern feature's shape (its
        # copy marker: none for the original, then the copy number), not by its place in the element list, which
        # swaps between copies when a polar pattern's angle changes
        return (_copy_id(psh, t, f, cache), len(members), key, _pat_sig(f)) if n in members else None
    except Exception as _fw_err:
        _fw_log("persistrefs.py:pat_rank", _fw_err)
        return None


_SPACING = {"Length", "Length2", "Offset", "Offset2", "Angle", "Spacings", "Spacings2", "Label", "Label2",
            "Visibility", "Placement", "Shape", "PreviewShape", "SuppressedShape", "ExpressionEngine", "_Body",
            "ShapeMaterial", "_ElementMapVersion"}


def _pat_sig(f):
    """Everything about pattern feature f but its spacing (Length, Offset, Angle, Spacings): Originals, counts,
    directions, modes. A pick follows its copy by rank only while this is unchanged."""
    out = []
    try:
        feats = [f] + list(getattr(f, "Transformations", []) or [])
        for g in feats:
            for p in sorted(g.PropertiesList):
                if p in _SPACING:
                    continue
                try:
                    v = getattr(g, p)
                    if isinstance(v, list):
                        v = [getattr(x, "Name", x) for x in v]
                    elif isinstance(v, tuple):
                        v = tuple(getattr(x, "Name", x) if not isinstance(x, (list, tuple)) else tuple(x) for x in v)
                    else:
                        v = getattr(v, "Name", v)
                    out.append((g.Name, p, repr(v)))
                except Exception:
                    continue
    except Exception:
        pass
    return tuple(out)


def _same_copy_again(mk, shape, short, cache, owner):
    """The name in shape of the pick's copy when FreeCAD lost the name but the pattern kept its count and its like
    elements (a spacing change): the element at the same rank, mapped back to shape. None when not provable."""
    try:
        was, rk = _copies.get(mk), _ranks.get(mk)
        if was is None or rk is None or not _is_pat(was[0]):
            return None
        fam = was[0]
        if family_count(shape, fam, cache, owner) != was[1]:
            return None             # the count changed: the r10 rule (refuse) stands
        f = _pat_feat(owner, fam)
        if f is None or _pat_sig(f) != rk[3]:
            return None             # more than the spacing changed (Originals, counts, directions): not provable
        psh = _fshape(f, cache)
        kind = fam[2]
        members = _pat_likes(f, psh, kind, rk[2], cache)
        if len(members) != rk[1] or rk[0] is None:
            return None
        hit = [i for i in members if _copy_id(psh, "%s%d" % (kind, i), f, cache) == rk[0]]
        if len(hit) != 1:
            return None
        want = "%s%d" % (kind, hit[0])
        alt = _unplace(owner)
        els = {"Face": shape.Faces, "Vertex": shape.Vertexes}.get(kind, shape.Edges)
        hits = [("%s%d" % (kind, i)) for i in range(1, len(els) + 1)
                if _twin(psh, shape, "%s%d" % (kind, i), cache, alt) == want]
        if len(hits) != 1:
            return None
        return hits[0]
    except Exception as _fw_err:
        _fw_log("persistrefs.py:same_copy_again", _fw_err)
        return None


def _near(shape, like, mid, tol, cache):
    """(F12 r7) Names of shape's elements of like's kind whose middle is at mid: a copy back after a later
    feature may come back under another number (the later feature's elements are numbered after it)."""
    kind = "Face" if like.startswith("Face") else "Vertex" if like.startswith("Vertex") else "Edge"
    out = []
    try:
        for i in range(1, _count(shape, kind) + 1):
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


def _veto_everywhere(mk, shape, short):
    """(review N2 r6, NA) The copy now under the pick's number may sit exactly where the gone copy was (the next
    copy moved up into its place), so a place-based veto lets a same-name re-bind (picksgeo) take it: veto that
    element's history name wherever it is, until the pick comes back or is picked again."""
    try:
        tip = _lr().mapped(shape, short)
        b = _lr().birth(tip) if tip else None
        if b is not None:
            _lr()._gone_at.setdefault(b, {})[mk[0]] = []
            _copytip[mk] = tip
    except Exception as _fw_err:
        _fw_log("persistrefs.py:veto_everywhere", _fw_err)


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
        if now_name is not None and _same_copy_number(owner, fam, b_old, b_now, n):
            return None     # (athunt) the same numbered copy of a one-direction Linear / Polar pattern, moved
        if here and now_name is not None and _mt_place(owner, fam) and _same_size(was, shape, short):
            return None     # (K5 r3) MultiTransform: copies renumber, a copy is known by its place only
        return was
    if here and (b_old is None or b_old == b_now):
        return None
    return was


def _mt_place(owner, fam):
    """(K5 r3, post-release) True when the pick's pattern is a PartDesign MultiTransform. A count change renumbers its
    copies across the transforms (review N2 r5 N1, extgeo r1 E1), so neither the copy number nor the history name says
    which copy is which; FreeCAD and the review judge such a copy by its place. An element of the same MultiTransform
    still exactly at the learned copy's middle after a count change is that copy; anything else stays refused."""
    try:
        f = _pat_feat(owner, fam)
        return f is not None and f.TypeId == "PartDesign::MultiTransform"
    except Exception as _fw_err:
        _fw_log("persistrefs.py:mt_place", _fw_err)
        return False


def _same_copy_number(owner, fam, b_old, b_now, was_count=None):
    """(athunt, post-release; K5 r1 count down, r2 count up too) True when the pick's copy and the element now under FreeCAD's name are the same
    numbered copy (copy marker _2, _3 ...) of a one-direction PartDesign Linear or Polar pattern. FreeCAD numbers
    such a pattern's copies 1..count in order, so after a count change copy k is still copy k, only moved (Length or
    Angle is the overall size: the spacing follows the count). A copy that went (k > new count) leaves FreeCAD's name
    on another number: refused as before. MultiTransform renumbers copies across its transforms (review N2 r5 N1),
    a 2-direction linear across both directions, and the original carries no marker: those keep the old rule."""
    try:
        if b_old is None or b_now is None or b_old != b_now:
            return False
        marks = tuple(b_old[2]) if len(b_old) > 2 else ()
        # copy k >= 2 carries "_k". Copy 1 carries no number, and neither does the original or any element whose
        # history name was lost on the way (a later Draft, a boss Pad: "Face1;:H.." for every copy): no number, no proof
        if len(marks) != 1 or not str(marks[0]).startswith("_") or not str(marks[0])[1:].isdigit():
            return False
        f = _pat_feat(owner, fam)
        if f is None or f.TypeId not in ("PartDesign::LinearPattern", "PartDesign::PolarPattern"):
            return False
        if int(getattr(f, "Occurrences2", 1) or 1) > 1:
            return False
        if len(list(getattr(f, "Originals", []) or [])) > 1:
            return False
        if was_count is None or _pat_count(f) == was_count:
            # (K5 r2) a count change, either way: the approved k5x rows want the numbered copy followed when copies are
            # taken away (sparsen_c3) and when copies are added (densify_c2, densify_c3 corrected to x 0 by review)
            return False
        return 2 <= int(str(marks[0])[1:]) < int(getattr(f, "Occurrences", 0) or 0)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:same_copy_number", _fw_err)
        return False


# (0.5.5, owner 12-19: "picks follow the right copy, the way SOLIDWORKS does") ---------------------------------------
# SOLIDWORKS keeps a pick on its pattern instance: instance (i, j) of a 2-direction pattern stays (i, j) when a count
# or the spacing changes, and the pick shows as missing only when that instance is gone. FreeCAD numbers the copies of
# a pattern feature 0 (the original), 1, 2 ... with a mixed-radix index (FreeCAD 26.3, probe mt.py): a 2-direction
# Linear Pattern runs Direction 2 fastest (copy = j + n2 * i), a MultiTransform runs its first transformation fastest
# (copy = l + n_L * p). In the pattern feature's own shape copy 0 is the original (in the base), copy 1 carries
# ";:U;XTR", copy k >= 2 carries ";_k" before the pattern's first history step. A count change renumbers copies (the
# F12 bug: copy 3 takes copy 2's number), but the digits of a copy do not change: they are learned with the pick and
# the pick is moved to the element with the same digits and the same place in its copy.
import re as _re

_extref = {}        # (0.5.5) ExternalGeometry memo key -> (mapped name, short) as learned: its geometry's key
_cidx = {}          # memo key -> (pattern feature name, copy index, radices, settings without counts, like key,
                    #              seed id (history name without the copy marker), shape of the copy (invariant))
_COUNTS = {"Occurrences", "Occurrences2"}


def follow_on():
    """Switch Mod/FreeWorks PatternCopyFollow (default on); env FW_COPY_FOLLOW=0/1."""
    import os
    env = os.environ.get("FW_COPY_FOLLOW")
    if env in ("0", "1"):
        return env == "1"
    try:
        return App.ParamGet(_FW_PARAMS).GetBool("PatternCopyFollow", True)
    except Exception:
        return True


def _radices(f):
    """The digits of f's copy index, fastest first (see above). Linear and Scaled give (n2, n1) where they have a
    second direction (n2 may be 1), Polar (n,), Mirrored (2,). None: a kind not known."""
    try:
        t = f.TypeId
        if t == "PartDesign::MultiTransform":
            out = []
            for g in list(getattr(f, "Transformations", []) or []):
                r = _radices(g)
                if r is None:
                    return None
                out.extend(r)
            return tuple(out)
        if t == "PartDesign::Mirrored":
            return (2,)
        if t in ("PartDesign::LinearPattern", "PartDesign::PolarPattern", "PartDesign::Scaled"):
            n1 = max(1, int(getattr(f, "Occurrences", 1) or 1))
            if hasattr(f, "Occurrences2"):
                return (max(1, int(getattr(f, "Occurrences2", 1) or 1)), n1)
            return (n1,)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:radices", _fw_err)
    return None


def _pat_sig_nocount(f):
    """_pat_sig without the counts: what else must stay for copy digits to mean the same copy."""
    return tuple(x for x in _pat_sig(f) if x[1] not in _COUNTS)


def _mapped(psh, name):
    try:
        m = psh.getElementMappedName(name)
        if isinstance(m, (tuple, list)):
            m = m[0] if m else None
        return m if m and isinstance(m, str) and m != name else None
    except Exception:
        return None


_MARK = _re.compile(r";_(\d+);:H")


def _copy_index(psh, name, f, cache):
    """The copy index of psh's element name (0 = the original), or None. FreeCAD 26.3 writes ";_k" (k >= 2) into the
    history name of copy k (the last such marker is this pattern's: a pattern of a pattern nests them); copy 1 has
    none (";:U;XTR" for sketch-based seeds, another history step for primitives); the original is in f's base."""
    if _copy_id(psh, name, f, cache) == "@orig":
        return 0
    m = _mapped(psh, name)
    if m is None:
        return None
    marks = _MARK.findall(m)
    if marks:
        return int(marks[-1])
    if ";:M;FUS" in m or ";:M;FUSE" in m:
        # (0.5.5 follow-up, sweep draftcopies) a copy's face MODIFIED by the fusion with the base (a boss side face
        # whose bottom edge the plate took): the name before ";:M;FUS" is the copy's own. Copy k >= 2 carries ";_k"
        # there (found above); copy 1 carries the pattern's step after the seed element ("Face1;:H-3c7,F;:H:9,F"),
        # the original none (it is "@orig" above). Anything else made by a fusion stays not told.
        head = m.split(";:M;FUS", 1)[0]
        if fusion_copy_on() and head.count(";") >= 2 and "(" not in head and ";:G" not in head \
                and _re.fullmatch(r"(Face|Edge|Vertex)\d+;:H-?[0-9a-f]+,[FEV];:H:[0-9a-f]+,[FEV]", head):
            return 1
        return None             # made by a fusion (a copy's rim on the base): its copy is not told by its name
    return 1


def fusion_copy_on():
    """Switch Mod/FreeWorks PatternCopyFusedFaces (default on); env FW_COPY_FUSED=0/1."""
    import os
    env = os.environ.get("FW_COPY_FUSED")
    if env in ("0", "1"):
        return env == "1"
    try:
        return App.ParamGet(_FW_PARAMS).GetBool("PatternCopyFusedFaces", True)
    except Exception:
        return True


def _head(psh, name):
    """The seed element a primitive's copy comes from ("Edge3" in "Edge3;:H..."); None for hashed ids ("#34:1")."""
    m = _mapped(psh, name)
    if m is None:
        return None
    h = m.split(";", 1)[0]
    return h if h and not h.startswith("#") else None


def _seed_id(psh, name):
    """What a copy k >= 2 shares with the other copies of its seed element: its history name before the marker."""
    m = _mapped(psh, name)
    if m is None:
        return None
    hits = list(_MARK.finditer(m))
    return m[:hits[-1].start()] if hits else None


def _copy_members(psh, f, idx, cache):
    """Names of psh's elements (all kinds) of copy idx: its shape, to tell its elements apart wherever it is."""
    key = ("copymembers", f.Name, idx)
    if key in cache:
        return cache[key]
    out = []
    for kind in ("Face", "Edge", "Vertex"):
        for i in range(1, _count(psh, kind) + 1):
            n = "%s%d" % (kind, i)
            if _copy_index(psh, n, f, cache) == idx:
                out.append(n)
    cache[key] = out
    return out


def _in_copy(psh, name, f, idx, cache):
    """What tells name from the other elements of its copy, whatever the copy's place: the sorted distances from its
    middle to the middles of every element of the copy (rounded)."""
    mid = _middle(psh, name)
    if mid is None:
        return None
    out = []
    for n in _copy_members(psh, f, idx, cache):
        m = _middle(psh, n)
        if m is not None:
            out.append(round((m - mid).Length, 3))
    return tuple(sorted(out))


def _copy_index_of(owner, shape, sub, fam, cache):
    """What the pick's copy is, to find it after a count change (see _cidx), or None."""
    try:
        f = _pat_feat(owner, fam)
        if f is None or len(list(getattr(f, "Originals", []) or [])) > 1:
            return None         # several originals: FreeCAD interleaves them; not followed (refused as before)
        rad = _radices(f)
        if rad is None:
            return None
        psh = _fshape(f, cache)
        t = _twin(psh, shape, sub, cache, _unplace(owner))
        if t is None:
            return None
        idx = _copy_index(psh, t, f, cache)
        if idx is None:
            return None
        kind = fam[2]
        key = _like_full(psh, kind, psh.getElement(t))
        return (f.Name, idx, rad, _pat_sig_nocount(f), key, _seed_id(psh, t) if idx >= 2 else None,
                _in_copy(psh, t, f, idx, cache), _head(psh, t))
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_index_of", _fw_err)
        return None


def _counts_changed(mk, owner):
    """(0.5.5) The learned pattern of the pick has other counts now."""
    ci = _cidx.get(mk)
    if ci is None or not follow_on():
        return False
    if _is_draft_rec(ci):
        return _draft_counts_changed(ci, owner)
    if _is_hist_rec(ci):
        return _hist_counts_changed(ci, owner)
    try:
        f = owner.Document.getObject(ci[0])
        return f is not None and _radices(f) != ci[2]
    except Exception:
        return False


# (0.5.5) Draft arrays (ortho, polar, path; plain or link): FreeCAD 26.3 builds the array's shape copy by copy, and
# each element of copy k >= 1 carries ";:C<k>" after its name in the base object ("Face1;:C3;:H..."); copy 0 carries
# none. An ortho array runs Z fastest, then Y, then X (copy = iz + nz * (iy + ny * ix)). A pick on a copy is held as
# (the array, its copy digits, the element of the base it comes from): after a count change it moves to the element
# from that base element in the copy with the same digits, or is missing when that copy is gone (SOLIDWORKS).
# Binders, Clones and Part Mirrors of an array reach it through _unwrap (by place).
# (0.5.5 r3) The copy number after ";:C" is hexadecimal (copy 10 = ";:Ca", copy 16 = ";:C10"). A circular array
# numbers its copies ring by ring (ring 0 = the original); its digits are (place in the ring, ring), and a ring's size
# is FreeCAD's own: floor(floor(2 pi r / tangential distance) / symmetry) * symmetry. A FUSED array keeps no copy
# number once copies touch (";:M..;FUS" names): there the copy is told by place, from the array's PlacementList (the
# element sits on its base element moved by that copy's placement), and the element within the copy by its place and
# size in the base's own frame, so a piece the fuse cut differently is not taken for the old one (not provable).
_CMARK = _re.compile(r";:C([0-9a-f]+)(?=;|$)")
_DRAFT = "@draft"


def _is_draft_rec(rec):
    return isinstance(rec, (tuple, list)) and len(rec) > 1 and rec[0] == _DRAFT


def _circ_rings(arr):
    import math
    nc = max(1, int(arr.NumberCircles))
    sym = max(1, int(arr.Symmetry))
    rd = float(arr.RadialDistance.Value if hasattr(arr.RadialDistance, "Value") else arr.RadialDistance)
    td = float(arr.TangentialDistance.Value if hasattr(arr.TangentialDistance, "Value") else arr.TangentialDistance)
    if td <= 0:
        return None
    rings = [1]
    for x in range(1, nc):
        n = int(math.floor(2 * x * rd * math.pi / td))
        rings.append(max(0, int(math.floor(n / sym) * sym)))
    return tuple(rings)


def _draft_kind(arr):
    """("ortho"|"polar"|"circular"|"path", radices (fastest first; circular: ring sizes), settings without counts and
    spacing) or None."""
    try:
        ptype = getattr(getattr(arr, "Proxy", None), "Type", None)
        fused = bool(getattr(arr, "Fuse", False))
        if fused and not all(getattr(arr, "VisibilityList", []) or [True]):
            return None         # hidden copies leave the PlacementList: not told by place
        base = getattr(arr, "Base", None)
        bname = getattr(base, "Name", None)
        if ptype == "Array":
            at = getattr(arr, "ArrayType", "")
            if at == "ortho":
                rad = (max(1, int(arr.NumberZ)), max(1, int(arr.NumberY)), max(1, int(arr.NumberX)))
            elif at == "polar":
                rad = (max(1, int(arr.NumberPolar)),)
            elif at == "circular":
                rad = _circ_rings(arr)
                if rad is None:
                    return None
            else:
                return None
            return (at, rad, (at, bname, fused) if fused else (at, bname))
        if ptype == "PathArray":
            return ("path", (max(1, int(arr.Count)),), ("path", bname, fused) if fused else ("path", bname))
    except Exception as _fw_err:
        _fw_log("persistrefs.py:draft_kind", _fw_err)
    return None


def _draft_total(at, rad):
    n = 1
    if at == "circular":
        return sum(rad)
    for r in rad:
        n *= r
    return n


def _draft_digits(at, idx, rad):
    """Copy index -> digits (fastest first; circular: (place in ring, ring)), or None."""
    x = int(idx)
    if x < 0 or any(int(r) < 0 for r in rad):
        return None         # (r5, outside review) never a negative digit
    if at == "circular":
        for ring, size in enumerate(rad):
            if x < size:
                return (x, ring)
            x -= size
        return None
    digits = []
    for r in rad:
        digits.append(x % r)
        x //= r
    return tuple(digits) if not x else None


def _draft_index(at, digits, rad):
    """Digits -> copy index with radices rad, or "gone" when that copy is not in it."""
    if any(int(d) < 0 for d in digits):
        return None         # (r5, outside review) never a negative digit: not a copy (not provable)
    if at == "circular":
        pos, ring = digits
        if ring >= len(rad) or pos >= rad[ring]:
            return "gone"
        return sum(rad[:ring]) + pos
    if len(digits) != len(rad) or any(d >= r for d, r in zip(digits, rad)):
        return "gone"
    idx, mul = 0, 1
    for d, r in zip(digits, rad):
        idx += d * mul
        mul *= r
    return idx


def _head_of(ash, name):
    m = _mapped(ash, name)
    if m is None:
        return None, None
    head = m.split(";", 1)[0]
    if not head or head.startswith("#"):
        return None, None
    return m, head


def _draft_marked(ash, name):
    """(copy index from ";:C", base element head) of the array shape's element, or None."""
    m, head = _head_of(ash, name)
    if m is None:
        return None
    marks = _CMARK.findall(m)
    return (int(marks[0], 16) if marks else 0, head)


def _base_local(arr, cache):
    key = ("draftbase", arr.Document.Name, arr.Name)
    if key in cache:
        return cache[key]
    sh = None
    try:
        b = arr.Base.Shape
        sh = b.copy()
        sh.transformShape(b.Placement.Matrix.inverse())
    except Exception:
        sh = None
    cache[key] = sh
    return sh


def _bbkey(bb):
    return (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)


def _bb_close(a, b, tol):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _draft_placed(arr, ash, name, cache):
    """(copy index by place, head, the element's box in the base's frame, its size) for a fused array, or None."""
    m, head = _head_of(ash, name)
    if m is None:
        return None
    base = _base_local(arr, cache)
    if base is None:
        return None
    try:
        el = ash.getElement(name)
        bel = base.getElement(head)
        pls = list(arr.PlacementList)
        amat = arr.Placement.Matrix.inverse()
    except Exception:
        return None
    tol = max(base.BoundBox.DiagonalLength, 1.0) * 1e-6
    bbb = bel.BoundBox
    bbb.enlarge(tol * 10)
    hits = []
    for k, pl in enumerate(pls):
        try:
            t = el.transformed(pl.toMatrix().inverse().multiply(amat))
        except Exception:
            continue
        if not bbb.isInside(t.BoundBox):
            continue
        # (r5, outside review) the whole element lies on the base element there, not only touches it: where copies
        # overlap, another copy's piece can end on this copy's edge (distance 0) inside its box
        if not _inside(_samples(t), bel, tol * 10):
            continue
        hits.append((k, _bbkey(t.BoundBox), t))
    if len(hits) != 1:
        return None
    return (hits[0][0], head, hits[0][1], _size_of(ash, name), hits[0][2])


_piece_shape = {}   # (r4) (doc, array, copy, head, box) -> the picked element in the base's frame (this session only)


def _bbkey_r(box):
    return tuple(round(x, 6) for x in box)


def _samples(t):
    """(r4) A few points of an element in the base's frame (edge: 5 along it; face: its edges' middles; vertex: it),
    to tell later whether the element is part of a bigger one (an edge the fuse had cut, whole again)."""
    out = []
    try:
        if t.ShapeType == "Vertex":
            out = [t.Point]
        elif t.ShapeType == "Edge":
            a, b = t.ParameterRange
            out = [t.valueAt(a + (b - a) * f) for f in (0.05, 0.27, 0.5, 0.73, 0.95)]
        else:
            for e in t.Edges[:8]:
                a, b = e.ParameterRange
                out.append(e.valueAt((a + b) / 2.0))
    except Exception:
        out = []
    return tuple((v.x, v.y, v.z) for v in out)


def _inside(pts, t, tol):
    try:
        import Part
        return bool(pts) and all(Part.Vertex(App.Vector(*q)).distToShape(t)[0] <= tol for q in pts)
    except Exception:
        return False


def _draft_copy_of(ash, name, arr=None, cache=None):
    """(copy index, base element head) of the array shape's element, or None."""
    if arr is not None and getattr(arr, "Fuse", False):
        p = _draft_placed(arr, ash, name, cache if cache is not None else {})
        return (p[0], p[1]) if p else None
    return _draft_marked(ash, name)


def _draft_src(owner, shape, sub, cache):
    """(array object, its shape, the element of that shape the pick is, matrix owner -> array or None)."""
    inner, mat = _unwrap(owner)
    if inner is None or _draft_kind(inner) is None:
        return None
    ash = _fshape(inner, cache)
    if inner is owner or mat is None:
        return inner, ash, sub, None
    kind = "Face" if sub.startswith("Face") else "Vertex" if sub.startswith("Vertex") else "Edge"
    mid = _middle(shape, sub)
    if mid is None:
        return None
    p = mat.multiply(mid)
    size = _size_of(shape, sub)
    tol = max(ash.BoundBox.DiagonalLength, 1.0) * 1e-6
    hits = [("%s%d" % (kind, i)) for i in range(1, _count(ash, kind) + 1)
            if (_middle(ash, "%s%d" % (kind, i)) - p).Length <= tol
            and (size is None or _size_of(ash, "%s%d" % (kind, i)) is None
                 or abs(_size_of(ash, "%s%d" % (kind, i)) - size) <= 1e-6 * max(abs(size), 1.0))]
    if len(hits) != 1:
        return None
    return inner, ash, hits[0], mat


def _draft_index_of(owner, shape, sub, cache):
    """The record of the pick's Draft array copy (see above), or None."""
    try:
        sub = _short(sub)
        got = _draft_src(owner, shape, sub, cache)
        if got is None:
            return None
        arr, ash, asub, _mat = got
        kd = _draft_kind(arr)
        if kd is None:
            return None
        size = box = None
        if getattr(arr, "Fuse", False):
            p = _draft_placed(arr, ash, asub, cache)
            if p is None:
                return None
            c, size, box = (p[0], p[1]), p[3], (p[2], _samples(p[4]))
            _piece_shape[(arr.Document.Name, arr.Name, c[0], c[1], _bbkey_r(p[2]))] = p[4]
        else:
            c = _draft_marked(ash, asub)
        if c is None or c[0] >= _draft_total(kd[0], kd[1]):
            return None
        # same tuple shape as a pattern record: (name, idx, radices, settings, like key, size, box, head); a fused
        # array's record carries the element's size and its box in the base's frame
        return (_DRAFT, c[0], kd[1], kd[2], arr.Name, size, box, c[1])
    except Exception as _fw_err:
        _fw_log("persistrefs.py:draft_index_of", _fw_err)
        return None


def _draft_counts_changed(rec, owner):
    try:
        arr = owner.Document.getObject(rec[4])
        kd = _draft_kind(arr) if arr is not None else None
        if kd is not None and len(kd[2]) > 2 and kd[2][2]:
            return True         # (r3) a fused array renames its elements on any change (spacing too): ask the copy
        return kd is not None and tuple(kd[1]) != tuple(rec[2])
    except Exception:
        return False


_grown_rec = {}     # (r4) memo key of a piece added to a pick -> the record of the whole element it was cut from
_grow_src = {}      # (r4) (doc, obj, prop) -> for each sub written, the index of the sub it came from
_edge_src = {}


def _can_grow(obj, prop):
    """(r4) Picks that may become several (a split edge or face kept whole): a Part workbench Chamfer / Fillet's
    edges and a Shape Binder's faces and edges. Other picks (one edge, one face) stay one: not provable there."""
    return (prop == "EdgeLinks" and getattr(obj, "TypeId", "") in ("Part::Chamfer", "Part::Fillet")) or \
        (prop == "Support" and _is_binder(obj))


def _draft_follow(rec, shape, short, cache, owner, multi=False):
    """The name in shape of the element from the same base element in the copy with the same digits, "gone", or
    None (not provable: the old rules refuse)."""
    try:
        _d, idx, rad, sig, aname, size, box, head = rec[:8]
        arr = owner.Document.getObject(aname)
        kd = _draft_kind(arr) if arr is not None else None
        if kd is None or tuple(kd[2]) != tuple(sig):
            return None
        at = kd[0]
        if at != "circular" and len(kd[1]) != len(rad):
            return None
        digits = _draft_digits(at, idx, rad)
        if digits is None:
            return None
        idx2 = _draft_index(at, digits, kd[1])
        if idx2 == "gone":
            return "gone"
        ash = _fshape(arr, cache)
        kind = "Face" if short.startswith("Face") else "Vertex" if short.startswith("Vertex") else "Edge"
        names = ["%s%d" % (kind, i) for i in range(1, _count(ash, kind) + 1)]
        if getattr(arr, "Fuse", False):
            if box is None or size is None:
                return None
            base = _base_local(arr, cache)
            if base is None:
                return None
            tol = max(base.BoundBox.DiagonalLength, 1.0) * 1e-5
            pts = ()
            if len(box) == 2 and isinstance(box[0], (tuple, list)):
                box, pts = box
            pieces = []
            for n in names:
                if _head_of(ash, n)[1] != head:
                    continue
                p = _draft_placed(arr, ash, n, cache)
                if p is not None and p[0] == idx2:
                    pieces.append((n, p))
            cands = [n for n, p in pieces if _bb_close(p[2], box, tol) and p[3] is not None
                     and abs(p[3] - size) <= 1e-6 * max(abs(size), 1.0)]
            if not cands and pts:
                # (r4) the picked element is part of one element now (the fuse no longer cuts it): that one
                cands = [n for n, p in pieces if _inside(pts, p[4], tol * 10)]
            if not cands and pieces and multi:
                # (r4) a picked piece cut further: the pieces that lie on it (known only in the session it was learnt)
                old = _piece_shape.get((arr.Document.Name, arr.Name, int(idx), head, _bbkey_r(box)))
                if old is not None:
                    inner = [n for n, p in pieces if _inside(_samples(p[4]), old, tol * 10)]
                    if len(inner) == 1:
                        cands = inner
                    elif len(inner) > 1 and _unwrap(owner)[0] is arr and _unwrap(owner)[1] is None and \
                            (shape.isSame(ash) or owner is arr):
                        return tuple(inner)
            if not cands and pieces and multi:
                # (r4) the whole element was picked and the fuse now cuts it: all its pieces in that copy, as
                # SOLIDWORKS keeps a split edge or face in the feature; a piece that was picked is not provable
                try:
                    whole = _size_of(base, head)
                except Exception:
                    whole = None
                if whole is not None and abs(whole - size) <= 1e-6 * max(abs(size), 1.0):
                    names2 = tuple(n for n, _p in pieces)
                    if len(names2) == 1:
                        cands = [names2[0]]
                    elif _unwrap(owner)[0] is arr and _unwrap(owner)[1] is None and \
                            (shape.isSame(ash) or owner is arr):
                        return names2
        else:
            cands = [n for n in names if _draft_marked(ash, n) == (idx2, head)]
        if len(cands) != 1:
            return None
        want = cands[0]
        inner, mat = _unwrap(owner)
        if inner is not arr:
            return None
        if mat is None:
            return want if (shape.isSame(ash) or owner is arr) else None
        # back into owner's shape by place (a binder / clone / mirror of the array)
        p = mat.inverse().multiply(_middle(ash, want))
        size = _size_of(ash, want)
        tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
        hits = [("%s%d" % (kind, i)) for i in range(1, _count(shape, kind) + 1)
                if (_middle(shape, "%s%d" % (kind, i)) - p).Length <= tol
                and (size is None or _size_of(shape, "%s%d" % (kind, i)) is None
                     or abs(_size_of(shape, "%s%d" % (kind, i)) - size) <= 1e-6 * max(abs(size), 1.0))]
        return hits[0] if len(hits) == 1 else None
    except Exception as _fw_err:
        _fw_log("persistrefs.py:draft_follow", _fw_err)
        return None




# (0.5.5 follow-up, sweep WARN rows) A pick on an element a later feature made from a pattern copy (the cone and rims
# a Chamfer / Fillet cuts into each copy, a Draft's tilted sides) has no twin in the pattern feature's own shape, so
# its copy could not be told and a count change left it missing. SOLIDWORKS keeps such a pick on its instance. FreeCAD
# keeps each element's history (DocumentObject.getElementHistory): the element of the pattern feature it was made
# from, whose copy number FreeCAD writes into its name, and the element of the original feature that copy comes from.
# The pick is held as (pattern, copy index, original element, the steps the later features took); after a count
# change it goes to the one element whose history has the same original element and steps, through the copy with the
# same digits; "gone" when that copy is gone; None when not exactly one (the old rules refuse, visibly).
_HIST = "@hist"


def hist_follow_on():
    """Element-history copy records. (review F2) No switch of their own: they are the proof the partial build of a
    dress-up needs (row dh_draft_linear_reopen: without them a Chamfer on a drafted copy's rim follows FreeCAD's
    number after a reopen, a silent wrong copy), so they are on exactly when DressUpPartialBuild is on (and
    PatternCopyFollow). DressUpPartialBuild off = no history records, as before this package."""
    try:
        from . import dressheld
        return dressheld.on() and follow_on()
    except ImportError:
        return False


def _is_hist_rec(rec):
    return isinstance(rec, (tuple, list)) and len(rec) > 1 and rec[0] == _HIST


def _step_key(text):
    """A history step without its numbers: FreeCAD's compact ids ("#30:3") and string-hasher ids ("H4f9") differ
    from copy to copy and save to save; what stays is the kind of step (":U3", ":G", ":M") and the operation (CHF)."""
    t = _re.sub(r"#[0-9a-f]+:[0-9a-f]+", "#", str(text))
    return _re.sub(r"H-?[0-9a-f]+", "H", t)


def _hist_owner(owner):
    """The object whose element history names the pick (a Body: its Tip, which has the same shape and names)."""
    try:
        if owner is not None and owner.TypeId == "PartDesign::Body" and owner.Tip is not None:
            return owner.Tip
    except Exception:
        pass
    return owner


def _hist_trace(owner, sub, cache):
    """(pattern feature, its element's mapped name, (original object name, element), steps) for owner's element sub
    when its history goes through a pattern feature of owner's history; else None."""
    key = ("histtrace", id(owner), sub)
    if key in cache:
        return cache[key]
    out = None
    try:
        ho = _hist_owner(owner)
        pats = {f.Name: f for f in _pat_feats(owner, cache)}
        hist = list(ho.getElementHistory(sub)) if pats and ho is not None else []
        steps = []
        for i, h in enumerate(hist):
            obj, name, inter = h[0], h[1], list(h[2]) if len(h) > 2 else []
            if obj is not None and obj.Name in pats:
                if i == 0 or i + 1 >= len(hist):
                    break           # the pattern's own element (the twin rules hold it) or no original behind it
                nxt = hist[i + 1]
                out = (pats[obj.Name], name, (nxt[0].Name, _step_key(nxt[1])), tuple(steps))
                break
            steps.append(_step_key(name) + "|" + ",".join(_step_key(x) for x in inter))
    except Exception as _fw_err:
        _fw_log("persistrefs.py:hist_trace", _fw_err)
        out = None
    cache[key] = out
    return out


def _hist_copy(f, mapped, cache):
    """The copy index of the pattern feature f's element with that mapped name, or None."""
    try:
        psh = _fshape(f, cache)
        name = psh.getElementName(mapped)
        if not name or not _re.fullmatch(r"(Face|Edge|Vertex)\d+", str(name)):
            return None
        return _copy_index(psh, str(name), f, cache)
    except Exception:
        return None


def _hist_like(owner, shape, kind, f, seed, steps, cache):
    """{copy index: [names]} of shape's elements of kind whose history goes through f from seed by steps."""
    out = {}
    for i in range(1, _count(shape, kind) + 1):
        n = "%s%d" % (kind, i)
        tr = _hist_trace(owner, n, cache)
        if tr is None or tr[0].Name != f.Name or tr[2] != seed or tr[3] != steps:
            continue
        idx = _hist_copy(f, tr[1], cache)
        if idx is not None:
            out.setdefault(idx, []).append(n)
    return out


def _hist_index_of(owner, shape, sub, cache):
    """The history record of the pick (see above), or None."""
    try:
        if owner is None or not hist_follow_on():
            return None
        sub = _short(sub)
        kind = "Face" if sub.startswith("Face") else "Vertex" if sub.startswith("Vertex") else "Edge"
        tr = _hist_trace(owner, sub, cache)
        if tr is None:
            return None
        f, mapped, seed, steps = tr
        if len(list(getattr(f, "Originals", []) or [])) > 1:
            return None
        rad = _radices(f)
        idx = _hist_copy(f, mapped, cache)
        if rad is None or idx is None or idx == 0:
            return None         # the original (or the pattern's base, e.g. a plate face a copy's foot lies on):
                                # not told apart by its history; the older rules keep it
        if _hist_like(owner, shape, kind, f, seed, steps, cache).get(idx) != [sub]:
            return None         # not the only element of its copy made that way: not provable
        return (_HIST, f.Name, idx, rad, _pat_sig_nocount(f), seed, steps, kind)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:hist_index_of", _fw_err)
        return None


def _hist_in(rec):
    tup = lambda x: tuple(tup(y) for y in x) if isinstance(x, (list, tuple)) else x
    return (_HIST, rec[1], int(rec[2]), tup(rec[3]), tup(rec[4]), tup(rec[5]), tup(rec[6]), rec[7])


def _hist_counts_changed(rec, owner):
    try:
        f = owner.Document.getObject(rec[1])
        return f is not None and _radices(f) != tuple(rec[3])
    except Exception:
        return False


def _hist_follow(rec, shape, short, cache, owner):
    """The name in shape of the pick's element in the copy with the same digits, "gone", or None (not provable)."""
    try:
        if not hist_follow_on():
            return None
        _h, fname, idx, rad, sig, seed, steps, kind = _hist_in(rec)
        f = owner.Document.getObject(fname)
        if f is None or not f.isDerivedFrom("PartDesign::Transformed") or getattr(f, "Suppressed", False):
            return None
        if _pat_sig_nocount(f) != sig:
            return None
        rad2 = _radices(f)
        if rad2 is None or len(rad2) != len(rad):
            return None
        digits, x = [], idx
        for r in rad:
            digits.append(x % r)
            x //= r
        if x:
            return None
        if any(d >= r2 for d, r2 in zip(digits, rad2)):
            return "gone"
        idx2, mul = 0, 1
        for d, r2 in zip(digits, rad2):
            idx2 += d * mul
            mul *= r2
        hits = _hist_like(owner, shape, kind, f, seed, steps, cache).get(idx2, [])
        return hits[0] if len(hits) == 1 else None
    except Exception as _fw_err:
        _fw_log("persistrefs.py:hist_follow", _fw_err)
        return None


def copy_digits(owner, shape, short, cache=None):
    """(0.5.5, public: asmpersist, drawmaint) What the copy of shape's element short is (its pattern feature, copy
    digits, place in the copy), to find it after a count change with follow_digits; None if not on a pattern copy.
    A plain tuple of str/int/float: it can be saved as JSON with a joint or a drawing."""
    try:
        cache = cache if cache is not None else {}
        info = copy_info(shape, short, cache, owner)
        got = _copy_index_of(owner, shape, short, info[0], cache) if info is not None and _is_pat(info[0]) else None
        return got if got is not None else _hist_index_of(owner, shape, short, cache)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_digits", _fw_err)
        return None


def follow_digits(rec, owner, shape, short, cache=None):
    """(0.5.5, public) The element name in shape of the copy rec (copy_digits) describes, "gone", or None."""
    return _follow_rec(_rec_in(rec), shape, short, cache if cache is not None else {}, owner)


def digits_changed(rec, owner):
    """(0.5.5, public) The counts of rec's pattern are not the ones rec was taken with."""
    rec = _rec_in(rec)
    if _is_hist_rec(rec):
        return _hist_counts_changed(rec, owner)
    if _is_draft_rec(rec):
        return _draft_counts_changed(rec, owner)
    try:
        f = owner.Document.getObject(rec[0]) if rec else None
        return f is not None and _radices(f) != rec[2]
    except Exception:
        return False


def _rec_in(rec):
    """A record back from JSON (lists for tuples)."""
    if rec is None:
        return None
    if _is_hist_rec(rec):
        try:
            return _hist_in(rec)
        except Exception:
            return None
    try:
        fname, idx, rad, sig, key, sid, inc = rec[:7]
        head = rec[7] if len(rec) > 7 else None
        tup = lambda x: tuple(tup(y) for y in x) if isinstance(x, (list, tuple)) else x
        return (fname, int(idx), tup(rad), tup(sig), tup(key), sid, tup(inc) if inc is not None else None, head)
    except Exception:
        return None


def _copy_follow(mk, shape, short, cache, owner, multi=False):
    """(0.5.5) Where the pick's copy is now: the name in shape of the element with the learned copy digits and the same
    place in its copy; "gone" when that copy no longer exists (a count went down past it: missing, as in SOLIDWORKS);
    None when it cannot be proven (the old rules then refuse the pick, visibly)."""
    return _follow_rec(_cidx.get(mk), shape, short, cache, owner, multi)


def _follow_rec(ci, shape, short, cache, owner, multi=False):
    if not follow_on():
        return None
    if ci is None:
        return None
    if _is_draft_rec(ci):
        return _draft_follow(ci, shape, short, cache, owner, multi)
    if _is_hist_rec(ci):
        return _hist_follow(ci, shape, short, cache, owner)
    try:
        fname, idx, rad, sig, key, sid, inc = ci[:7]
        f = owner.Document.getObject(fname)
        if f is None or not f.isDerivedFrom("PartDesign::Transformed") or getattr(f, "Suppressed", False):
            return None
        if _pat_sig_nocount(f) != sig:
            return None                 # more than counts and spacing changed (Originals, directions, modes)
        rad2 = _radices(f)
        if rad2 is None or len(rad2) != len(rad):
            return None
        digits, x = [], idx
        for r in rad:
            digits.append(x % r)
            x //= r
        if x:
            return None
        if any(d >= r2 for d, r2 in zip(digits, rad2)):
            return "gone"
        idx2, mul = 0, 1
        for d, r2 in zip(digits, rad2):
            idx2 += d * mul
            mul *= r2
        psh = _fshape(f, cache)
        kind = "Face" if short.startswith("Face") else "Vertex" if short.startswith("Vertex") else "Edge"
        members = _pat_likes(f, psh, kind, key, cache)
        if not members:
            # a size edit in the same change: the like key of what is under FreeCAD's name now
            t = _twin(psh, shape, short, cache, _unplace(owner))
            if t is None or not t.startswith(kind):
                return None
            members = _pat_likes(f, psh, kind, _like_full(psh, kind, psh.getElement(t)), cache)
        cands = ["%s%d" % (kind, i) for i in members if _copy_index(psh, "%s%d" % (kind, i), f, cache) == idx2]
        if len(cands) > 1 and sid is not None and idx2 >= 2:
            same = [c for c in cands if _seed_id(psh, c) == sid]
            if same:
                cands = same
        if len(cands) > 1 and inc is not None:
            same = [c for c in cands if _in_copy(psh, c, f, idx2, cache) == inc]
            cands = same or cands
        if len(cands) > 1:
            # mirror-alike elements of one copy (a through hole's two rims): FreeCAD's own name when it is one of
            # them (it renames within a copy correctly), else the one with the same seed element (a primitive's
            # "Edge3" before the history)
            alt = _twin(psh, shape, short, cache, _unplace(owner)) if short else None
            if alt in cands:
                cands = [alt]
            else:
                seeds = [c for c in cands if _head(psh, c) is not None and _head(psh, c) == ci[7]] if len(ci) > 7 else []
                if len(seeds) == 1:
                    cands = seeds
        if len(cands) != 1:
            return None
        want = cands[0]
        alt = _unplace(owner)
        if shape.isSame(psh):
            return want
        hits = [("%s%d" % (kind, i)) for i in range(1, _count(shape, kind) + 1)
                if _twin(psh, shape, "%s%d" % (kind, i), cache, alt) == want]
        return hits[0] if len(hits) == 1 else None
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_follow", _fw_err)
        return None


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


def _gone_copy(mk, f, shape, short, cache, owner):
    """(review N2 r6, NA) True when the pick's learned copy is provably not the one under FreeCAD's name any more:
    the count and settings are unchanged but the learned copy id is no longer among the pattern's like elements
    (e.g. that copy now lands exactly on an identical earlier feature and fuses into it, reading as "@orig"), or
    FreeCAD's name now sits on a copy with another id. FreeCAD then names the NEXT copy by the old number."""
    try:
        rk = _ranks.get(mk)
        if rk is None or rk[0] is None or _pat_sig(f) != rk[3]:
            return False            # nothing learned, or more than the spacing changed (other rules apply)
        psh = _fshape(f, cache)
        kind = "Face" if short.startswith("Face") else "Vertex" if short.startswith("Vertex") else "Edge"
        t = _twin(psh, shape, short, cache, _unplace(owner))
        # (review N2 r7, R1) the like key of the element now under FreeCAD's name, not the one learned at pick time:
        # a size edit of the patterned feature (boss radius 3 -> 3.5) changes every copy's key, and with the old key
        # no copy matches, which read as "the learned copy is gone"
        key = _like_full(psh, kind, psh.getElement(t)) if t else rk[2]
        members = _pat_likes(f, psh, kind, key, cache)
        if not members:
            return False            # nothing to compare: no verdict, the other rules apply
        ids = [_copy_id(psh, "%s%d" % (kind, i), f, cache) for i in members]
        if rk[0] not in ids:
            return True
        now = _copy_id(psh, t, f, cache) if t else None
        return now is not None and now != rk[0]
    except Exception as _fw_err:
        _fw_log("persistrefs.py:gone_copy", _fw_err)
        return False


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
            els = _elements(psh, kind)
            alike = [("%s%d" % (kind, i)) for i, e in enumerate(els, 1) if _like_key(psh, kind, e) == key]
            return "refuse" if len(alike) >= 2 and any(_pat_made(f, n, kind, cache) for n in alike) else None
        f = _peer_feat(shape, short, found, cache, owner)
        if f is None:
            return None
        if was is not None and _is_pat(was[0]) and was[0][1] == f.Name and _pat_count(f) != was[1]:
            # (athunt) FreeCAD's name still on the same numbered copy of a one-direction Linear / Polar: keep it
            now = copy_name(shape, short, was[0], cache, owner)
            if now is not None and _same_copy_number(owner, was[0], _lr().birth(was[3]), _lr().birth(now), was[1]):
                return "keep"
            if now is not None and _mt_place(owner, was[0]):
                nm = _middle(shape, short)
                tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4
                if nm is not None and (nm - was[2]).Length <= tol and _same_size(was, shape, short):
                    return "keep"   # (K5 r3) MultiTransform copy still at its place under FreeCAD's name
            return "refuse"
        if was is not None and _is_pat(was[0]) and was[0][1] == f.Name and _gone_copy(mk, f, shape, short, cache, owner):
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
                    or obj.TypeId in ("PartDesign::Plane", "PartDesign::Line", "PartDesign::Point") \
                    or obj.TypeId in ("Part::Chamfer", "Part::Fillet") or _is_binder(obj):
                # (F12 post-release) Part workbench Chamfer / Fillet edge picks: FreeCAD renames them by number,
                # so on a copy of a Draft array, Binder, Clone or Part Mirror they moved to another copy when the
                # count changed; now they show the missing edge. (0.5.5) Shape Binder face / edge picks the same
                # way: a refused binder pick is shown by lostbind (FreeCAD turns "?Face9" into the whole part)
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
            if not _link_prop(obj, prop):
                continue
            value = getattr(obj, prop)
        except Exception:
            continue
        if prop == "Support" and _is_binder(obj):
            # (0.5.5) a binder pick the guard refused: FreeCAD made it the whole part (""); read it as the "?" pick
            # the guard wrote, so it comes back when its copy does (count back, Undo)
            try:
                from . import lostbind
                h = lostbind.held(obj)
            except Exception:
                h = None
            if h:
                doc = obj.Document
                value = [(doc.getObject(n), subs) for n, subs in h if doc.getObject(n) is not None]
        if not value:
            continue
        if isinstance(value, tuple) and len(value) == 2 and not isinstance(value[0], tuple):
            value = [value]
        if prop == "Base" and len(value) == 1:
            # (0.5.5 follow-up) a dress-up built without picks on a gone pattern copy: read them back in their
            # positions (the memory is kept by position), so they come back with their copy
            try:
                from . import dressheld
                if dressheld.is_dressup(obj):
                    t0, s0 = value[0]
                    s0 = [s0] if isinstance(s0, str) else list(s0 or [])
                    f0 = dressheld.full(obj, t0, [s for s in s0 if s])
                    if len(f0) != len([s for s in s0 if s]):
                        value = [(t0, f0)]
            except ImportError:
                pass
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
            _held = lost_externals(obj) if prop == "ExternalGeometry" else {}
            _lb = 0
            for target, subs in items:
                _lb0, _lb = _lb, _lb + len(subs)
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
                        if sig[0] in ("Edge", "Face") and not (-3 - (_lb0 + n)) in _held:
                            # (0.5.5) an external held lost names another copy now (FreeCAD's rename): never learned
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
            _gbase = 0          # (0.5.5) index of this target's first sub in the property's flat list
            for target, subs in items:
                _gb, _gbase = _gbase, _gbase + len(subs)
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
                extras, drops, followed = [], set(), set()      # (r4) a picked edge the fuse cut / made whole again
                for n, sub in enumerate(subs):
                    short = _short(sub)
                    mk = (doc.Name, obj.Name, prop, target.Name, n)
                    _doubt.discard(mk)
                    memo = _memo.get(mk)
                    relinked = False
                    grec = _grown_rec.get(mk)
                    if grec is not None and follow_on() and not hold:
                        # (r4) a piece added when the fuse cut the picked element: when that element is whole
                        # again (Undo, count back), the first pick holds it and this one goes
                        r = _follow_rec(grec, shape, short, cache, target, True)
                        if isinstance(r, str) and r != "gone" and r in taken:
                            drops.add(n)
                            touched = True
                            continue
                    if memo is None:
                        memo = _moved_target(doc.Name, obj.Name, prop, target.Name, n)
                        relinked = memo is not None
                    if memo is None and "?" in sub and not hold and prop == "Base" and _held_dress(obj) \
                            and (mk in _cidx or _held_rec(obj, mk)):
                        # (0.5.5 follow-up) a held dress-up pick after a reopen (no memo yet): its saved copy record
                        # brings it back only when that copy exists again
                        fol = _copy_follow(mk, shape, short, cache, target)
                        if fol not in (None, "gone") and fol not in taken:
                            out.append(fol)
                            taken.add(fol)
                            touched = True
                            continue
                    if memo is None and "?" in sub:
                        out.append(sub)     # lost and never learned: Edge10 now may be any edge (or face)
                        taken.add(short)
                        continue
                    gonecopy = _copygone.get(mk)
                    if gonecopy is not None and "?" in sub:
                        # (F12) the picked pattern copy went: it comes back only when the copy is there again
                        fam, n, mid, name, was_short = gonecopy
                        back = None
                        # (0.5.5) with its copy digits known, the copy comes back only by its digits: another copy
                        # that now stands at the old place is not it (SOLIDWORKS instance rule)
                        by_place = () if (mk in _cidx and follow_on()) else \
                            (short, was_short) + _near(shape, was_short, mid, max(diag, 1.0) * 1e-4, cache)
                        for cand in by_place:
                            m = _middle(shape, cand)
                            cn = copy_name(shape, cand, fam, cache, target)
                            b_old = _lr().birth(name)
                            if m is not None and (m - mid).Length <= max(diag, 1.0) * 1e-4 and \
                                    (cn is not None if _is_pat(fam) else _family(cn) == fam) and (b_old is None or _lr().birth(cn) == b_old) \
                                    and cand not in taken:
                                back = cand
                                break
                        if back is None and not hold:
                            fol = _copy_follow(mk, shape, short, cache, target)     # (0.5.5) its digits exist again
                            if fol not in (None, "gone") and fol not in taken:
                                back = fol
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
                    if prop == "ExternalGeometry" and obj.TypeId == "Sketcher::SketchObject" and ext_guard_on():
                        # (post-release; r2: only with the switch on, off = N2 r8 exactly) ExternalGeometry is read-only: a "?" cannot be written. FreeWorks holds the
                        # edge lost itself (FwLostExternals: dangling, red, What's Wrong) when its copy is gone,
                        # and lets it go when FreeCAD's name is on that copy again; otherwise FreeCAD's name stands.
                        held = lost_externals(obj).get(-3 - n)
                        if memo is not None and not relinked and "?" not in sub and not hold and mk in _cidx and \
                                (held is not None or _counts_changed(mk, target)):
                            # (0.5.5) the external edge keeps its pattern copy (SOLIDWORKS): missing only when the
                            # copy is gone; otherwise FreeWorks writes that copy's edge in place of FreeCAD's number
                            fol = _copy_follow(mk, shape, short, cache, target)
                            if fol == "gone":
                                if held is None:
                                    _set_lost_ext(obj, n, _cidx[mk][1] if _is_hist_rec(_cidx[mk]) else _cidx[mk][0], short, True)
                                    _lr().refuse("persistrefs", obj.Label, prop, sub, short,
                                                 "the pattern copy its external edge was taken from is gone")
                                    refused.append((doc.Name, obj.Label, prop, sub, short))
                                out.append(sub)
                                taken.add(short)
                                continue
                            if fol is not None:
                                if fol != short and _ext_rewrite(obj, _gb + n, fol):
                                    moved.append((doc.Name, obj.Label, prop, sub, fol, [], False))
                                    App.Console.PrintLog("FreeCAD: %s external edge %s -> %s (the same pattern copy)\n"
                                                         % (obj.Label, short, fol))
                                    if obj not in changed:
                                        changed.append(obj)
                                if held is not None and (fol == short or _ext_name(obj, _gb + n) == fol):
                                    _set_lost_ext(obj, n, "", "", False)
                                out.append(sub)
                                taken.add(short)
                                continue
                        if held is not None:
                            now = copy_name(shape, short, ("@pat", held[0], short.rstrip("0123456789")), cache, target)
                            f = _pat_feat(target, ("@pat", held[0], "Edge"))
                            single = f is not None and f.TypeId in ("PartDesign::LinearPattern", "PartDesign::PolarPattern") \
                                and int(getattr(f, "Occurrences2", 1) or 1) <= 1
                            # (r2) a MultiTransform's numbers are renumbered: no automatic let-go there, only a re-pick
                            if single and now is not None and _lr().birth(now) == _lr().birth(held[1]):
                                _set_lost_ext(obj, n, "", "", False)
                        elif memo is not None and not relinked and "?" not in sub and not hold:
                            went = _copy_moved(shape, mk, short, cache, target)
                            if went is not None and _ext_copy_gone(target, went[0], went[3], went[2],
                                                                   _middle(shape, short), max(diag, 1.0) * 1e-4):
                                _set_lost_ext(obj, n, went[0][1], went[3], True)
                                _lr().refuse("persistrefs", obj.Label, prop, sub, short,
                                             "the pattern copy its external edge was taken from is gone")
                                refused.append((doc.Name, obj.Label, prop, sub, short))
                        out.append(sub)
                        taken.add(short)
                        continue
                    if memo is not None and not relinked and "?" not in sub and not hold:
                        went = _copy_moved(shape, mk, short, cache, target)
                        fol = None
                        if went is not None or _counts_changed(mk, target):
                            # (0.5.5) a count changed: the pick's copy is the one with its copy digits (SOLIDWORKS),
                            # also where FreeCAD's own renumbering or the place rule kept another copy's name
                            fol = _copy_follow(mk, shape, short, cache, target, multi=_can_grow(obj, prop))
                            if fol == "gone" and went is None and _copies.get(mk) is not None:
                                went = _copies.get(mk)
                        if isinstance(fol, tuple):
                            # (r4) the whole picked element is cut in pieces now (a fused array): it keeps them all,
                            # the first in its place, the others at the end of the list (other picks keep their place)
                            fol = tuple(x for x in fol if x not in taken)
                            if fol:
                                moved.append((doc.Name, obj.Label, prop, sub, "+".join(fol), [], False))
                                App.Console.PrintLog("FreeCAD: %s %s %s -> %s (the same pattern copy, cut in %d)\n"
                                                     % (obj.Label, prop, sub, " ".join(fol), len(fol)))
                                out.append(fol[0])
                                taken.update(fol)
                                followed.update(fol)
                                extras += [(x, n) for x in fol[1:]]
                                touched = True
                                continue
                            fol = None
                        if fol not in (None, "gone") and fol != short and fol in followed and _can_grow(obj, prop):
                            # (r4) pieces of one picked element are whole again: one pick holds it, this one goes
                            drops.add(n)
                            touched = True
                            continue
                        if fol not in (None, "gone") and (fol == short or fol not in taken):
                            # (0.5.5) the same copy (same copy digits, same place in it), moved: the pick follows it
                            if fol != short:
                                moved.append((doc.Name, obj.Label, prop, sub, fol, [], False))
                                App.Console.PrintLog("FreeCAD: %s %s %s -> %s (the same pattern copy)\n"
                                                     % (obj.Label, prop, sub, fol))
                                touched = True
                            out.append(fol)
                            taken.add(fol)
                            followed.add(fol)
                            continue
                        if went is not None:
                            refused.append((doc.Name, obj.Label, prop, sub, short))
                            _lr().refuse("persistrefs", obj.Label, prop, sub, short,
                                         "the pattern copy it was on is gone (the copy count changed)")
                            _copygone[mk] = went + (short,)
                            _lr().gone_at(went[3], went[2], max(diag, 1.0) * 1e-4, mk[0])
                            _veto(mk, went, shape, short, max(diag, 1.0) * 1e-4)
                            if fol == "gone":
                                # (0.5.5) gone by its copy digits: another copy may now stand at its place, so a
                                # re-bind by place or name (rebuildretry, picksgeo) must not take it either
                                _veto_everywhere(mk, shape, short)
                            out.append("?" + short)
                            taken.add(short)
                            touched = True
                            continue
                        was = _copies.get(mk)
                        pf = _pat_feat(target, was[0]) if was is not None and _is_pat(was[0]) else None
                        if pf is not None and _pat_count(pf) == was[1] and _gone_copy(mk, pf, shape, short, cache, target):
                            # (review N2 r6, NA) the learned copy is gone at an unchanged count (it fused into an
                            # identical earlier feature): FreeCAD's number now names the next copy
                            refused.append((doc.Name, obj.Label, prop, sub, short))
                            _lr().refuse("persistrefs", obj.Label, prop, sub, short,
                                         "the pattern copy it was on is gone (it now merges with another feature)")
                            # held lost like a count change (r4..r12): comes back only where that copy was
                            _copygone[mk] = was + (short,)
                            _lr().gone_at(was[3], was[2], max(diag, 1.0) * 1e-4, mk[0])
                            _veto(mk, was, shape, short, max(diag, 1.0) * 1e-4)
                            _veto_everywhere(mk, shape, short)
                            out.append("?" + short)
                            taken.add(short)
                            touched = True
                            continue
                        if copy_kept(shape, _copies.get(mk), short, cache, target):
                            out.append(sub)     # (K5) the same copy where it was: kept
                            taken.add(short)
                            continue
                    if "?" in sub and not relinked and not hold and prop == "Base" and _held_dress(obj) \
                            and (mk in _cidx or _held_rec(obj, mk)):
                        # (0.5.5 follow-up) a pick held out of a dress-up (its copy went): back when its copy is
                        # (also after a reopen: its copy record is saved with it)
                        fol = _copy_follow(mk, shape, short, cache, target)
                        if fol not in (None, "gone") and fol not in taken:
                            out.append(fol)
                            taken.add(fol)
                            touched = True
                            continue
                    if memo is not None and not relinked and "?" in sub and not hold and mk not in _copygone:
                        again = _same_copy_again(mk, shape, short, cache, target)
                        if again is None and _counts_changed(mk, target):
                            again = _copy_follow(mk, shape, short, cache, target, multi=_can_grow(obj, prop))     # (0.5.5) counts changed too
                            again = None if again == "gone" else again
                        if isinstance(again, tuple):
                            # (r4) FreeCAD lost the name because the fuse cut the picked element: all its pieces
                            again = tuple(x for x in again if x not in taken)
                            if again:
                                moved.append((doc.Name, obj.Label, prop, sub, "+".join(again), [], False))
                                App.Console.PrintLog("FreeCAD: %s %s %s -> %s (the same pattern copy, cut in %d)\n"
                                                     % (obj.Label, prop, sub, " ".join(again), len(again)))
                                out.append(again[0])
                                taken.update(again)
                                followed.update(again)
                                extras += [(x, n) for x in again[1:]]
                                touched = True
                                continue
                            again = None
                        if again is not None and again in followed and _can_grow(obj, prop):
                            drops.add(n)            # (r4) pieces whole again: one pick holds it
                            touched = True
                            continue
                        if again is not None and again not in taken:
                            followed.add(again)
                            out.append(again)       # (post-release) the same copy, the pattern only re-spaced
                            taken.add(again)
                            touched = True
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
                if extras or drops:
                    keep = [i for i in range(len(subs)) if i not in drops]
                    rec0s = [_grown_rec.get((doc.Name, obj.Name, prop, target.Name, n0)) or
                             _cidx.get((doc.Name, obj.Name, prop, target.Name, n0)) for _x, n0 in extras]
                    if drops:
                        # re-number the pieces' records to their new places in the list
                        base_k = (doc.Name, obj.Name, prop, target.Name)
                        old_g = {i: _grown_rec.pop(base_k + (i,)) for i in range(len(subs))
                                 if base_k + (i,) in _grown_rec}
                        for new_i, i in enumerate(keep):
                            if i in old_g:
                                _grown_rec[base_k + (new_i,)] = old_g[i]
                    for j, rec0 in enumerate(rec0s):
                        if rec0 is not None:
                            _grown_rec[(doc.Name, obj.Name, prop, target.Name, len(keep) + j)] = rec0
                    out += [x for x, _n in extras]
                    _grow_src.setdefault((doc.Name, obj.Name, prop), []).extend(
                        [_gb + n for n in range(len(subs)) if n not in drops] + [_gb + n for _x, n in extras])
                else:
                    _grow_src.setdefault((doc.Name, obj.Name, prop), []).extend(range(_gb, _gb + len(subs)))
                new_items.append((target, out))
                _seen[key] = h
            src = _grow_src.pop((doc.Name, obj.Name, prop), None)
            if not touched and not hold and prop == "Base" and len(new_items) == 1 and \
                    (_dress_lost_copy(obj, doc, prop, new_items[0]) or _dress_off_held(obj)):
                touched = True      # (0.5.5 follow-up) FreeCAD lost a pick on a gone copy itself: hold it, build the rest
            if touched:
                try:
                    if src is not None and len(src) != sum(len(ss) for _t, ss in new_items):
                        src = None
                    _edge_src[(doc.Name, obj.Name, prop)] = src
                    _write(obj, prop, new_items)
                    _picked[(doc.Name, obj.Name, prop)] = [(t.Name, [_short(x) for x in subs]) for t, subs in new_items]
                    changed.append(obj)
                except Exception as error:
                    App.Console.PrintLog("FreeCAD: could not repick %s.%s (%s)\n" % (obj.Label, prop, error))
    if follow_on() and ext_guard_on():
        for obj in _ext_reattach(doc, cache):
            if obj not in changed:
                changed.append(obj)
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
    if _is_binder(obj) and prop == "Support":
        refused = ["%s %s" % (getattr(t, "Label", "") or getattr(t, "Name", ""), s.lstrip("?"))
                   for t, subs in items for s in subs if s.startswith("?")]
        if refused:
            # (0.5.5) FreeCAD turns a "?Face9" binder pick into the whole part: lostbind shows it as an error
            try:
                from . import lostbind
                with lostbind.guard_refusal(obj, refused, items):
                    _write_link(obj, prop, items)
                return
            except ImportError:
                pass
    _write_link(obj, prop, items)


def _held_rec(obj, mk):
    """(0.5.5 follow-up) The copy record saved with a held dress-up pick, back into the guard's memory."""
    try:
        import json
        from . import dressheld
        text = dressheld.held_recs(obj).get(mk[4])
        rec = _rec_in(json.loads(text)) if text else None
        if rec is None:
            return False
        _cidx[mk] = rec
        return True
    except Exception as _fw_err:
        _fw_log("persistrefs.py:held_rec", _fw_err)
        return False


def _dress_lost_copy(obj, doc, prop, item):
    """A dress-up whose Base (as stored) has "?" picks that were on a known pattern copy, next to picks that
    still build: SOLIDWORKS builds those and flags the missing ones (dressheld holds them)."""
    try:
        from . import dressheld
        if not dressheld.is_dressup(obj, prop) or not dressheld.on():
            return False
        target, out = item
        raw = obj.Base[1] if obj.Base else []
        if not any("?" in x for x in raw):
            return False
        q = [i for i, x in enumerate(out) if "?" in x]
        return bool(q) and len(q) < len(out) and all((doc.Name, obj.Name, prop, target.Name, i) in _cidx for i in q)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:dress_lost_copy", _fw_err)
        return False


def _dress_off_held(obj):
    try:
        from . import dressheld
        return dressheld.off_held(obj)
    except ImportError:
        return False


def _held_dress(obj):
    try:
        from . import dressheld
        return bool(dressheld.held(obj))
    except ImportError:
        return False


def _write_dress(obj, prop, items):
    """(0.5.5 follow-up) A dress-up's Base: picks on a gone pattern copy are held out (dressheld), the rest built."""
    try:
        from . import dressheld
        if dressheld.is_dressup(obj, prop) and len(items) == 1:
            import json
            target, subs = items[0]
            recs = {}
            for i, s in enumerate(subs):
                r = _cidx.get((obj.Document.Name, obj.Name, prop, target.Name, i)) if s.startswith("?") else None
                if r is not None and not _is_draft_rec(r):
                    try:
                        recs[i] = json.dumps(r)
                    except Exception:
                        pass
            return [(target, dressheld.split(obj, target, list(subs), recs))]
    except ImportError:
        pass
    return items


def _write_link(obj, prop, items):
    items = _write_dress(obj, prop, items)
    if prop == "EdgeLinks" and getattr(obj, "TypeId", "") in ("Part::Chamfer", "Part::Fillet"):
        # (0.5.5) a Part workbench Chamfer / Fillet rebuilds from its Edges list (number, sizes): a pick moved to
        # another name (the same copy, renumbered) goes there too, with its sizes; a "?" pick keeps its old entry
        try:
            old = list(obj.Edges)
            subs = [s for _t, ss in items for s in ss]
            src = _edge_src.pop((obj.Document.Name, obj.Name, prop), None)
            if src is not None and len(src) == len(subs) and all(0 <= i < len(old) for i in src) and \
                    (len(subs) != len(old) or list(src) != list(range(len(old)))):
                # (r4) a pick cut in pieces (more entries) or whole again (fewer): each entry keeps its pick's sizes
                new = []
                for i, s in zip(src, subs):
                    n0, r1, r2 = old[i]
                    s2 = _short(s)
                    new.append((int(s2[4:]), r1, r2) if s2.startswith("Edge") and not s.startswith("?") else (n0, r1, r2))
                if new != old:
                    obj.Edges = new
            elif len(old) == len(subs):
                new = []
                for (n, r1, r2), s in zip(old, subs):
                    s2 = _short(s)
                    new.append((int(s2[4:]), r1, r2) if s2.startswith("Edge") and not s.startswith("?") else (n, r1, r2))
                if new != old:
                    obj.Edges = new
        except Exception as _fw_err:
            _fw_log("persistrefs.py:write_edges", _fw_err)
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


# ----------------------------------------------------------------------------- (post-release) sketch external refs
EXT_GUARD_KEY = "ExternalCopyGuard"     # Mod/FreeWorks switch, on by default
LOST_EXT = "FwLostExternals"            # saved with the sketch: "index|pattern feature|copy name as picked"


def ext_guard_on():
    try:
        from . import paths
        return paths.params().GetBool(EXT_GUARD_KEY, True)
    except Exception:
        return True


def _ext_copy_gone(owner, fam, name, mid=None, now_mid=None, tol=None):
    """(post-release, athunt) True when the pattern copy a sketch's external edge was taken from no longer exists:
    its copy number (FreeCAD's marker _k in the pattern feature's own history name) is past the copies the pattern
    makes now (Linear, Polar, MultiTransform: k counts every placement, the original being 0). Then FreeCAD's number
    names another copy, and the sketch silently takes that copy's edge (stock FreeCAD too: ExternalGeometry cannot be
    marked lost from Python, it is read-only). A copy that still exists (k below the count) is left to FreeCAD."""
    try:
        if not _is_pat(fam):
            return False
        f = _pat_feat(owner, fam)
        if f is None:
            return False
        if f.TypeId not in ("PartDesign::LinearPattern", "PartDesign::PolarPattern") \
                or int(getattr(f, "Occurrences2", 1) or 1) > 1 or len(list(getattr(f, "Originals", []) or [])) > 1:
            # (r2, review E1) a MultiTransform (or a 2-direction linear, several originals) renumbers its copies when a
            # count changes: the number says nothing. The same copy is the one where the pick was: FreeCAD's element
            # anywhere else is another copy (or the picked one is gone)
            return mid is not None and now_mid is not None and tol is not None and (now_mid - mid).Length > tol
        now = _pat_count(f)
        if now < 1:
            return False
        b = _lr().birth(name)
        marks = tuple(b[2]) if b is not None and len(b) > 2 else ()
        if len(marks) == 1 and str(marks[0]).startswith("_") and str(marks[0])[1:].isdigit():
            return int(str(marks[0])[1:]) >= now
        return now <= 1         # no number (copy 1, or names lost on the way): gone only when no copy is left
    except Exception as _fw_err:
        _fw_log("persistrefs.py:ext_copy_gone", _fw_err)
        return False


def _ext_name(sketch, gidx):
    try:
        flat = [x for _o, subs in sketch.ExternalGeometry for x in subs]
        return _short(flat[gidx])
    except Exception:
        return None


def _ext_rewrite(sketch, gidx, new):
    """(0.5.5) Point the sketch's external reference number gidx (in ExternalGeometry's flat list) at element new of
    the same object. ExternalGeometry is read-only from Python; its saved form is rewritten in place, together with
    the key its external geometry is kept under (ExternalGeo ref = object.mapped name), so the geometry keeps its id
    and its constraints (a new key alone would add a new geometry and leave the old one missing)."""
    try:
        import io, re, zipfile
        from xml.sax.saxutils import escape, unescape

        def get(p):
            z = zipfile.ZipFile(io.BytesIO(bytes(sketch.dumpPropertyContent(p))))
            return z.read("Persistence.xml").decode("utf-8")

        def put(p, xml):
            out = io.BytesIO()
            zo = zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED)
            zo.writestr("Persistence.xml", xml)
            zo.close()
            sketch.restorePropertyContent(p, bytearray(out.getvalue()))

        lx = get("ExternalGeometry")
        tags = list(re.finditer(r"<Link\b[^>]*/>", lx))
        if gidx >= len(tags):
            return False
        t = tags[gidx]
        objn = re.search(r'\bobj="([^"]*)"', t.group(0))
        shadow = re.search(r'\bshadow="([^"]*)"', t.group(0))
        if objn is None or shadow is None:
            return False
        objn = unescape(objn.group(1))
        old = unescape(shadow.group(1))
        old = old[:old.rfind(".")] if "." in old else old         # "<mapped>.Edge6" -> "<mapped>"
        target = sketch.Document.getObject(objn)
        if target is None or not old:
            return False
        nm = target.Shape.getElementMappedName(new)
        nm = nm[0] if isinstance(nm, (tuple, list)) else nm
        if not nm or nm == new:
            return False
        nm = nm if nm.startswith(";") else ";" + nm
        gx = get("ExternalGeo")
        a, b = '"%s.%s"' % (escape(objn), escape(old, {'"': "&quot;"})), '"%s.%s"' % (escape(objn), escape(nm, {'"': "&quot;"}))
        if gx.count(a) < 1:
            return False
        tag = re.sub(r'\s(sub|shadow)="[^"]*"', "", t.group(0))
        tag = tag.replace("<Link", '<Link sub="%s" shadow="%s.%s"' % (new, escape(nm, {'"': "&quot;"}), new), 1)
        put("ExternalGeo", gx.replace(a, b))
        put("ExternalGeometry", lx[:t.start()] + tag + lx[t.end():])
        sketch.touch()
        return _ext_name(sketch, gidx) == new
    except Exception as _fw_err:
        _fw_log("persistrefs.py:ext_rewrite", _fw_err)
        return False


def _ext_reattach(doc, cache):
    """(0.5.5) FreeCAD drops a sketch's external link outright when the copy's number no longer exists (a count went
    down) and keeps its geometry as missing. If the pick's pattern copy still exists (copy digits, SOLIDWORKS), the
    link is put back on that copy's edge and the missing geometry takes its new key (same id, constraints kept)."""
    out = []
    import io, re, zipfile
    from xml.sax.saxutils import escape
    for mk in [k for k in list(_extref) if k[0] == doc.Name]:
        try:
            obj = doc.getObject(mk[1])
            target = doc.getObject(mk[3])
            if obj is None or target is None or obj.TypeId != "Sketcher::SketchObject" or mk not in _cidx:
                continue
            old, oshort = _extref[mk]
            flat = [(o.Name, _short(x)) for o, subs in obj.ExternalGeometry for x in subs]
            z = zipfile.ZipFile(io.BytesIO(bytes(obj.dumpPropertyContent("ExternalGeo"))))
            gx = z.read("Persistence.xml").decode("utf-8")
            a = '"%s.%s"' % (escape(target.Name), escape(old, {'"': "&quot;"}))
            if gx.count(a) < 1:
                continue            # its geometry has another key now (followed or re-picked)
            m = target.Shape.getElementMappedName
            if any(n == target.Name and (lambda mm: (mm[0] if isinstance(mm, (tuple, list)) else mm))(m(x)) in (old, old[1:])
                   for n, x in flat):
                continue            # still linked
            fol = _copy_follow(mk, target.Shape, oshort, cache, target)
            if fol in (None, "gone"):
                continue            # gone: stays missing (FreeCAD shows it), as SOLIDWORKS
            nm = m(fol)
            nm = nm[0] if isinstance(nm, (tuple, list)) else nm
            if not nm or nm == fol:
                continue
            nm = nm if nm.startswith(";") else ";" + nm
            if any(n == target.Name and x == fol for n, x in flat):
                continue            # that edge is already an external of this sketch
            b = '"%s.%s"' % (escape(target.Name), escape(nm, {'"': "&quot;"}))
            zl = zipfile.ZipFile(io.BytesIO(bytes(obj.dumpPropertyContent("ExternalGeometry"))))
            lx = zl.read("Persistence.xml").decode("utf-8")
            cnt = re.search(r'<LinkSubList count="(\d+)"', lx)
            if cnt is None:
                continue
            link = '    <Link obj="%s" sub="%s" shadow="%s.%s"/>\n' % (escape(target.Name), fol, escape(nm, {'"': "&quot;"}), fol)
            lx = lx.replace(cnt.group(0), '<LinkSubList count="%d"' % (int(cnt.group(1)) + 1), 1)
            lx = lx.replace("</LinkSubList>", link + "</LinkSubList>", 1)
            for p, xml in (("ExternalGeo", gx.replace(a, b)), ("ExternalGeometry", lx)):
                bio = io.BytesIO()
                zo = zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED)
                zo.writestr("Persistence.xml", xml)
                zo.close()
                obj.restorePropertyContent(p, bytearray(bio.getvalue()))
            obj.touch()
            _extref[mk] = (nm, fol)
            moved.append((doc.Name, obj.Label, "ExternalGeometry", oshort, fol, [], False))
            App.Console.PrintLog("FreeCAD: %s external edge %s put back on %s (the same pattern copy)\n"
                                 % (obj.Label, oshort, fol))
            out.append(obj)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:ext_reattach", _fw_err)
    return out


def lost_externals(sketch):
    """{external geo id (-3, -4 ...): (pattern feature name, copy name as picked)} the guard holds lost."""
    out = {}
    try:
        for line in list(getattr(sketch, LOST_EXT, []) or []):
            k, feat, name = line.split("|", 2)
            out[-3 - int(k)] = (feat, name)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:lost_externals", _fw_err)
    return out


def _set_lost_ext(obj, k, feat, name, on):
    try:
        lines = list(getattr(obj, LOST_EXT, []) or []) if LOST_EXT in obj.PropertiesList else []
        lines = [x for x in lines if x.split("|", 1)[0] != str(k)]
        if on:
            lines.append("%d|%s|%s" % (k, feat, name))
        if LOST_EXT not in obj.PropertiesList:
            if not on:
                return
            obj.addProperty("App::PropertyStringList", LOST_EXT, "Base",
                            "External edges whose pattern copy is gone (select them again)", 0, False, True)
        if list(getattr(obj, LOST_EXT)) != lines:
            setattr(obj, LOST_EXT, lines)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:set_lost_ext", _fw_err)


def forget(obj, prop=None):
    """The user picked again (an edit, not a rebuild): what they picked now is the pick."""
    name = obj.Document.Name
    if prop in (None, "ExternalGeometry") and LOST_EXT in getattr(obj, "PropertiesList", []):
        try:
            setattr(obj, LOST_EXT, [])      # the externals were edited: indices and picks are the user's again
        except Exception as _fw_err:
            _fw_log("persistrefs.py:forget_ext", _fw_err)
    for d in (_memo, _seen, _picked, _box, _sides):
        for k in [k for k in d if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
            del d[k]
    for k in [k for k in _doubt if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        _doubt.discard(k)
    for k in [k for k in _rims if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        del _rims[k]
    for k in [k for k in _births if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        del _births[k]
    for d in (_copies, _copygone, _cidx, _extref):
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
            if not _link_prop(obj, prop):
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
        coalesce = _coalesce_on()
        if coalesce and doc.Name in _queued:
            return      # speed-053v: a check+learn of this document is already queued; it will see this rebuild too
        try:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda name=doc.Name: _later(name))
            if coalesce:
                _queued.add(doc.Name)   # only once the pass is really queued (never stuck marked)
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
        for d in (_copies, _copygone, _copytip, _cidx, _extref, _grown_rec, _piece_shape, _grow_src,
                  _edge_src):    # (F12 r2) a later document may get the same name; (r5, review N1) r4's dicts too
            for k in [k for k in d if k[0] == name]:
                del d[k]
        try:
            _lr().forget_doc(name)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:forget_doc", _fw_err)
        _recomputing.discard(name)
        _learned.discard(name)
        _queued.discard(name)


_queued = set()     # speed-053v: documents with a check+learn queued (PersistRefsCoalesce)
COALESCE = "PersistRefsCoalesce"


def _coalesce_on():
    """speed-053v (Mod/FreeWorks PersistRefsCoalesce, default on): one queued check+learn per document. Exit Sketch
    and a new Extrude each finish two rebuilds in a row, and each queued its own pass (~20-40 ms of main thread
    each); the one pass that runs sees the final model. check() compares with the last learn, so two changes seen
    in one check act like one combined rebuild (F12 owner, 12-18). The mark is cleared when the queued pass STARTS,
    so a rebuild that ends during or after it (after_rebuild's own recompute runs under _busy and is skipped as
    before) queues one more pass."""
    try:
        return App.ParamGet(_FW_PARAMS).GetBool(COALESCE, True)
    except Exception:
        return True


def _later(name):
    _queued.discard(name)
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


def _crc(v):
    import zlib
    return zlib.crc32(repr(v).encode()) & 0x7FFFFFFF


def copy_record(owner, shape, sub, cache=None):
    """(F12 post-release, fewer over-strict) A short text that tells which copy of its pattern shape's sub is, for a
    mate saved on it: pattern feature, kind, count, rank among the like elements, how many, and prints of the like
    key and of the pattern's settings but its spacing. None when sub is not on a copy told by its pattern feature."""
    cache = {} if cache is None else cache
    try:
        info = copy_info(shape, sub, cache, owner)
        if info is None or not _is_pat(info[0]):
            return None
        fam = info[0]
        r = _pat_rank_of(owner, shape, sub, fam, cache)
        if r is None:
            return None
        if r[0] is None:
            return None
        return "%s:%s:%d:%d:%d:%d:%d" % (fam[1], fam[2], info[1], _crc(r[0]), r[1], _crc(r[2]), _crc(r[3]))
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_record", _fw_err)
        return None


def copy_from_record(owner, shape, rec, cache=None):
    """The name in shape of the copy rec (copy_record) was written for, when the pattern still has the same count,
    the same settings but its spacing and the same like elements; else None (not provable)."""
    cache = {} if cache is None else cache
    try:
        fname, kind, n, rank, total, likecrc, sigcrc = rec.split(":")
        n, rank, total, likecrc, sigcrc = int(n), int(rank), int(total), int(likecrc), int(sigcrc)
        f = owner.Document.getObject(fname)
        if f is None or not f.isDerivedFrom("PartDesign::Transformed"):
            return None
        if _pat_count(f) != n or _crc(_pat_sig(f)) != sigcrc:
            return None
        psh = _fshape(f, cache)
        els = {"Face": psh.Faces, "Vertex": psh.Vertexes}.get(kind, psh.Edges)
        groups = {}
        for i in range(1, len(els) + 1):
            k = _like_full(psh, kind, els[i - 1])
            if _crc(k) == likecrc:
                groups.setdefault(repr(k), []).append(i)
        if len(groups) != 1:
            return None
        members = list(groups.values())[0]
        if len(members) != total:
            return None
        hit = [i for i in members if _crc(_copy_id(psh, "%s%d" % (kind, i), f, cache)) == rank]
        if len(hit) != 1:
            return None
        want = "%s%d" % (kind, hit[0])
        alt = _unplace(owner)
        sels = {"Face": shape.Faces, "Vertex": shape.Vertexes}.get(kind, shape.Edges)
        hits = [("%s%d" % (kind, i)) for i in range(1, len(sels) + 1)
                if _twin(psh, shape, "%s%d" % (kind, i), cache, alt) == want]
        if len(hits) != 1:
            return None
        info = copy_info(shape, hits[0], cache, owner)
        if info is None or info[0][1] != fname or info[1] != n:
            return None
        return hits[0]
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_from_record", _fw_err)
        return None
