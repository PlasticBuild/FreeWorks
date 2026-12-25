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
LINK_ONE = ("App::PropertyLinkSub", "App::PropertyLinkSubHidden", "App::PropertyLinkSubGlobal")    # one object's
LINK_GLOBAL = ("App::PropertyLinkSubGlobal", "App::PropertyLinkSubListGlobal")      # may name something outside the body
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
    if kind in LINK_GLOBAL:
        from . import datumkeep
        if obj.TypeId in datumkeep.KINDS:           # the picks reference geometry keeps beside its attachment
            return kind == "App::PropertyLinkSubGlobal"
        # the picks of the features FreeWorks draws itself (Dome, Wrap, Full Round and Face Fillet, patterns, surfaces ...).
        # The links of sheet metal picks that are kept as points are looked after where they are made (pointrefs, smtabslot)
        return (not prop.startswith("FW") or prop == "FWElementRefs") and \
            (_outside(obj) or obj.isDerivedFrom("PartDesign::Feature"))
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
_as_saved = {}       # document -> its objects that were Touched or Invalid when its file opened
_file_lost = {}      # (doc, owner, prop, target, n) -> _spot of the element a pick that was lost in the file was built on
_gone_links = set()  # (document, owner, property, target) with a pick that its history says is gone from the model
_seen = {}           # (doc, owner, prop, target) -> target shape hash when last learned/checked
_busy = set()
_first_ends = {}     # memo key of an edge picked in full -> the faces at its ends when it was picked (see _whole)
_sides = {}          # memo key of an edge pick -> (its middle, the surfaces of the faces on either side)
_surfaces = {}       # shape hash -> the surfaces of its faces, while one check runs
_draft_planes = {}
_births = {}         # mapped history of a hole rim or direct pocket pick
_was = {}            # (0.5.5 reliable edits) memo key -> (the shape a pick was learned on, its owner, its name there)
_lost_now = {}       # (0.5.5 reliable edits) document -> names of the features with a lost pick after the last check
_prior = {}          # memo key -> what the pick was at the rebuild before (see _still)
_kept_trail = {}     # (0.5.5 reliable edits) memo key -> the trail of a pick that is lost (also as read from the file)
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
    """(the edge's middle, [the surfaces of the faces it runs between], [the way each face looks there]) or None."""
    try:
        import Part
        el = shape.getElement(_short(sub))
        a, b = el.ParameterRange
        middle = el.valueAt((a + b) / 2.0)
        faces = shape.ancestorsOfType(el, Part.Face)
        return middle, [_surface_key(f) for f in faces], [_looks(f, middle) for f in faces]
    except Exception:
        return None


def _face_side(shape, sub):
    """_edge_sides for a face: (its middle, [its surface], [the way it looks]) or None."""
    try:
        f = shape.getElement(_short(sub))
        return f.CenterOfMass, [_surface_key(f)], [_looks(f, f.CenterOfMass)]
    except Exception:
        return None


def _looks(face, point):
    """The way the face looks (out of the material) at a point on it, or None."""
    try:
        return face.normalAt(*face.Surface.parameter(point))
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
    middle, keys = sides[:2]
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
    if v is None:       # (not another pick of the same list, from a second feature)
        held = [name for name, _subs in _picked.get(mk[:3], ())]
        v = next((v for k, v in store.items() if k[:3] == mk[:3] and k[4] == mk[4]
                  and not (k[3] in held and mk[3] in held)), None)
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
    middle, keys = sides[:2]
    # the material is on the same side of both faces: a hole that no longer comes out of its wall has a circle in the
    # same place, but that is the inner corner of a closed hole, where a chamfer adds material
    ways = sides[2] if len(sides) > 2 and _pt().on() else [None] * len(keys)
    if len(keys) != 2 and not _pt().on():
        return False
    try:
        import Part
        tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
        there, now, looks = _edge_sides(shape, found)
        faces = shape.ancestorsOfType(shape.getElement(found), Part.Face)
        if not keys:
            return not now and _same_curve(shape, mk, found, tol * 100)     # a curve on its own
        if (there - middle).Length > tol * 100:
            if not _same_round(shape, mk, found, tol * 100):
                return False
            looks = [_looks(f, middle) for f in faces]      # a full circle that starts at another point
        if len(keys) != 2 and len(now) != len(keys):
            return False
        if None in keys or len(keys) != 2:
            # nothing tells the size of a cone or a free form: a bigger circle through the same point is another edge
            memo = _mem(_memo, mk)
            edge = shape.getElement(_short(found))
            if memo is None or memo[1] != _name(edge.Curve) or abs(edge.Length - memo[4]) > tol * 100:
                return False

        def same(n, k, w):
            """The new face beside it is the one it had there."""
            if k is not None:
                return _same_surface(k, now[n], tol) and (w is None or looks[n] is None or w.dot(looks[n]) > 0)
            if now[n] is not None:
                return False
            if w is not None and looks[n] is not None:      # a cone, a ball, a free form: it leaves the edge the same way
                return w.dot(looks[n]) > 1.0 - 1e-9
            return _same_beside(mk, faces[n], tol * 100)
        return all(any(same(n, k, w) for n in range(len(now))) for k, w in zip(keys, ways))
    except Exception:
        return False


def _same_curve(shape, mk, found, near):
    """found is the same curve as the pick mk was: its kind, length, middle and ends."""
    was = _mem(_was, mk)
    if was is None:
        return False
    a, b = was[0].getElement(was[2]), shape.getElement(found)
    ends = [sorted(tuple(v.Point) for v in e.Vertexes) for e in (a, b)] if not a.isClosed() else [[], []]
    return a.isClosed() == b.isClosed() and type(a.Curve) is type(b.Curve) and abs(a.Length - b.Length) <= near and \
        (a.CenterOfMass - b.CenterOfMass).Length <= near and len(ends[0]) == len(ends[1]) and \
        all((App.Vector(*p) - App.Vector(*q)).Length <= near for p, q in zip(*ends))


def _same_round(shape, mk, found, near):
    """found is the closed edge the pick mk was, drawn from another starting point."""
    was = _mem(_was, mk)
    if was is None or not _same_curve(shape, mk, found, near):
        return False
    import Part
    a, b = was[0].getElement(was[2]), shape.getElement(found)
    return b.isClosed() and b.distToShape(Part.Vertex(a.valueAt(a.FirstParameter)))[0] <= near


def _same_beside(mk, face, near):
    """One of the faces beside the edge mk, as it was, is like face: for one that has no direction at the edge."""
    was = _mem(_was, mk)
    if was is None:
        return False
    import Part
    return any(type(f.Surface) is type(face.Surface) and abs(f.Area - face.Area) <= near * max(f.Length, 1.0)
               and (f.CenterOfMass - face.CenterOfMass).Length <= near
               for f in was[0].ancestorsOfType(was[0].getElement(was[2]), Part.Face))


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


_CELL = 0.01        # mm: the grid the elements of a shape are sorted into


def _by_place(table):
    """{grid cell: [(position in table, row)]} by the row's middle."""
    grid = {}
    for n, row in enumerate(table):
        c = row[1]
        try:
            cell = (math.floor(c.x / _CELL), math.floor(c.y / _CELL), math.floor(c.z / _CELL))
        except (ValueError, OverflowError):
            continue                        # no real place: it never is within reach of anything
        grid.setdefault(cell, []).append((n, row))
    return grid


def _within_reach(table, grid, p, tol):
    """The rows of table that can lie within tol of p, in the table's order."""
    if tol > _CELL / 2:
        return table
    a, b, c = (range(math.floor((x - tol) / _CELL), math.floor((x + tol) / _CELL) + 1) for x in (p.x, p.y, p.z))
    return [row for _n, row in sorted((hit for i in a for j in b for k in c for hit in grid.get((i, j, k), ())),
                                      key=lambda hit: hit[0])]


def _reach(shape, cache):
    """How far apart two elements may lie and still be the same, for shape. Its box is measured once per pass."""
    key = ("reach", id(shape))
    kept = cache.get(key)
    if kept is None:                        # the shape is kept as well: another one must not get its id
        kept = cache[key] = (max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6 + 1e-7, shape)
    return kept[0]


def _twin_exact(pshape, shape, sub, cache, skey=None):
    """_twin without the loose match: the element of pshape equal to shape's sub (same frame)."""
    try:
        el = shape.getElement(sub)
        kind = "Face" if sub.startswith("Face") else "Vertex" if sub.startswith("Vertex") else "Edge"
        tol = _reach(shape, cache)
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
            return table, _by_place(table)
        if skey is not None:
            table = _table(("exact",) + tuple(skey) + (kind,), build)
        else:
            ck = ("exact", id(pshape), kind)
            table = cache.get(ck)
            if table is None:
                table = cache[ck] = build()
        for nm, c, size in _within_reach(table[0], table[1], want[0], tol):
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
    pos = s.Apex if t == "Cone" else s.Position if t == "Plane" else s.Center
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


def _only_number(copy_id):
    """A copy id that is only the element's number in the pattern's own rebuild ("Face17;:Hd33,F", where copies run into
    walls that were there): after any change of what is before the pattern another copy has it."""
    return _re.match(r"(Face|Edge|Vertex)\d+;:H", str(copy_id or "")) is not None


def _same_copy_again(mk, shape, short, cache, owner):
    """The name in shape of the pick's copy when FreeCAD lost the name but the pattern kept its count and its like
    elements (a spacing change): the element at the same rank, mapped back to shape. None when not provable."""
    try:
        was, rk = _copies.get(mk), _ranks.get(mk)
        if was is None or rk is None or not _is_pat(was[0]) or _only_number(rk[0]):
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

_opened = {}        # (document, feature) -> its shape as the file had it, when a pick on it was lost there (_was_another)
_rival = {}         # memo key -> True: another element stood at the lost pick's place when the file was saved
_ext_undone = {}    # memo key of an outside edge -> the name Undo gave its link back, when the guard had learned another one
_ext_names = {}     # (document, sketch, its ID, curve id) -> the names that curve had, with its feature (_ext_stepped)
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


def copy_is_there(doc, text):
    """The pattern of a saved copy record (dressheld) still has all its copies: the edge is gone, not its copy."""
    try:
        import json
        ci = _rec_in(json.loads(text))
        if ci is None or _is_draft_rec(ci) or _is_hist_rec(ci):
            return False
        f = doc.getObject(ci[0])
        return f is not None and not getattr(f, "Suppressed", False) and _radices(f) == tuple(ci[2])
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_is_there", _fw_err)
        return False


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


_TMARK = _re.compile(r";_(\d+);:H-?([0-9a-f]*)")
_TTAG = _re.compile(r";:H-?([0-9a-f]+)")


def _mark_ids(f):
    """The tags FreeCAD puts on f's copy markers: its originals and the sketches they are made from."""
    return set().union(*(_ids_of(o) for o in (list(getattr(f, "Originals", []) or []) or [getattr(f, "BaseFeature", None)])))


def _ids_of(o):
    """The tags of a pattern's original: its own and its sketch's."""
    if o is None:
        return set()
    prof = getattr(o, "Profile", None)
    prof = prof[0] if isinstance(prof, (tuple, list)) and prof else prof
    return {"%x" % x.ID for x in (o, prof) if hasattr(x, "ID")}


def _table_marks(psh, m, f):
    """(0.5.5 reliable edits) The copy numbers FreeCAD keeps in its name table: a hole's rim cut by a pattern reads
    "#42:1;:M;CUT;..." where #42 is "#1d:;_2;:H1362:3,E". Unread, copies 1, 2, 3 ... all counted as copy 1, and a
    chamfer on the last hole moved to another hole when the count went down (no warning). Only the markers of f's
    own originals count (a pattern inside the pattern has markers too)."""
    if "#" not in m:
        return []
    try:
        from . import picktrail
        if not picktrail.on():
            return []
        text = picktrail.expand(psh.Hasher, m)
        marks = []
        for x in _TMARK.finditer(text):
            # (r2) a pocket's upright edge reads "...;:H11f0:7,E;_2;:H:3,E": no tag of its own, the last one counts
            tag = x.group(2) or next(iter(_TTAG.findall(text, 0, x.start())[-1:]), "")
            marks.append((x.group(1), tag))
        if not marks:
            return []
        ids = _mark_ids(f)
        mine = [k for k, tag in marks if tag in ids]
        if mine:
            return mine
        body = f.getParentGeoFeatureGroup()
        others = set()
        for o in (body.Group if body is not None else []):
            if o is not f and o.isDerivedFrom("PartDesign::Transformed"):
                others |= _mark_ids(o)
        return [k for k, tag in marks if tag not in others]
    except Exception as _fw_err:
        _fw_log("persistrefs.py:table_marks", _fw_err)
        return []


def _copy_index(psh, name, f, cache):
    """The copy index of psh's element name (0 = the original), or None. FreeCAD 26.3 writes ";_k" (k >= 2) into the
    history name of copy k (the last such marker is this pattern's: a pattern of a pattern nests them); copy 1 has
    none (";:U;XTR" for sketch-based seeds, another history step for primitives); the original is in f's base."""
    if _copy_id(psh, name, f, cache) == "@orig":
        return 0
    m = _mapped(psh, name)
    if m is None:
        return None
    if _pn().any_in(f.Document):
        by_place, told = _pn().copy_of(f, psh, _pt().expand(psh.Hasher, m))
        if by_place:
            return told
    told = _copy_by_name(psh, m, f, cache)
    if told is not None and (told != NOT_TOLD or _CUT.search(_pt().expand(psh.Hasher, m))):
        return told if told != NOT_TOLD else None
    marks = _MARK.findall(m) or _table_marks(psh, m, f)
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
        if fusion_copy_on() and _first_copy(psh, m):
            return 1
        return None             # made by a fusion (a copy's rim on the base): its copy is not told by its name
    return 1


_CUT = _re.compile(r";:[MGU]\d*(?:\(|;(?:FUS|CUT|RFI))")       # changed or made by joining the copies
_OWN_STEP = _re.compile(r";:H(?::[0-9a-f]+)?,[FEV]")       # the pattern's own step on a copy of a primitive


def _name_lines(text):
    """The names a name is made of: itself without what it was made one with, then each of those the same way."""
    main, inner, depth, start = [], [], 0, 0
    for i, c in enumerate(text):
        if c == "(":
            if depth == 0:
                main.append(text[start:i])
                start = i + 1
            depth += 1
        elif c == "|" and depth == 1:
            inner.append(text[start:i])
            start = i + 1
        elif c == ")" and depth:
            depth -= 1
            if depth == 0:
                inner.append(text[start:i])
                start = i + 1
    main.append(text[start:])
    return ["".join(main)] + [x for part in inner for x in _name_lines(part)]


def _copy_in_line(line, f, shape, cache):
    """(0.5.5 reliable edits) The copy of pattern f that line, the name of one of shape's elements (written out), was made
    on: 0 the original, None when it is not f's, NOT_TOLD when the names don't say which. Copy k >= 2 has ";_k". Copy 1
    has only the pattern's step ("Edge3;:H-b89,E;:H:9,E") after a primitive, and mostly after a sketched boss that is the
    body's first feature; after another one it has nothing, and the original went through its feature ("...;XTR;:H52c:7,E;
    :H-52d,E"). Also when another copy cut the element ("...;:M2;FUS;...")."""
    tags = _TTAG.findall(line)
    made = [o for o in list(getattr(f, "Originals", []) or []) if tags and tags[0] in _ids_of(o)]
    if len(made) != 1:
        return None
    marks = _TMARK.findall(line)
    if marks:
        return int(marks[-1][0]) if len(marks) == 1 else NOT_TOLD
    if _OWN_STEP.search(line):
        return 1
    own = "%x" % made[0].ID
    if tags[0] == own or _re.search(r";:H-%s(?![0-9a-f])" % own, line):
        return 0
    if getattr(made[0], "BaseFeature", None) is not None:
        return 1
    return 0 if _has_steps(shape, _mark_ids(f), cache) else NOT_TOLD


NOT_TOLD = -1


def _has_steps(shape, ids, cache):
    """The names of shape's faces have the pattern's step on copy 1 (not after a sketched circle in a first feature)."""
    key = ("ownstep", _hash(shape), tuple(sorted(ids)))
    if key not in cache:
        cache[key] = any(_OWN_STEP.search(x) and (_TTAG.findall(x) or [""])[0] in ids
                         for x in (_own_line(shape, "Face%d" % i) for i in range(1, _count(shape, "Face") + 1)))
    return cache[key]


def _own_line(shape, sub):
    return _name_lines(_pt().expand(shape.Hasher, _mapped(shape, sub) or ""))[0]


def _copy_by_name(psh, m, f, cache):
    """_copy_in_line of an element of f's own shape with the history name m; NOT_TOLD also for one made one from the
    elements of several copies."""
    try:
        if not _pt().on():
            return None
        lines = _name_lines(_pt().expand(psh.Hasher, m))
        got = [_copy_in_line(x, f, psh, cache) for x in lines]
        return NOT_TOLD if len(set(got) - {None, NOT_TOLD}) > 1 else got[0]
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_by_name", _fw_err)
        return None


def _first_copy(psh, m):
    """(0.5.5 reliable edits) The same for a boss made from a sketch, whose names are in the name table: its side reads
    "g1;SKT;...;XTR;:H11f0:7,F;:H,F;:M;FUS;..." on copy 1, and without the pattern's own step (";:H,F") on the
    original. Not a rim (made by the fusion) and nothing merged."""
    try:
        from . import picktrail
        if not picktrail.on():
            return False
        head = picktrail.expand(psh.Hasher, m).split(";:M;FUS", 1)[0]
        return "(" not in head and "FUS" not in head and "CUT" not in head and \
            _re.search(r";:H-?[0-9a-f]+(?::[0-9a-f]+)?,([FEV]);:H(?::[0-9a-f]+)?,\1$", head) is not None
    except Exception as _fw_err:
        _fw_log("persistrefs.py:first_copy", _fw_err)
        return False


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
    if not hits and "#" in m:
        try:
            from . import picktrail
            if picktrail.on():
                m = picktrail.expand(psh.Hasher, m)
                hits = list(_MARK.finditer(m))
        except Exception as _fw_err:
            _fw_log("persistrefs.py:seed_id", _fw_err)
    return m[:hits[-1].start()] if hits else None


def _copy_members(psh, f, idx, cache):
    """Names of psh's elements (all kinds) of copy idx: its shape, to tell its elements apart wherever it is."""
    key = ("copymembers", f.Name)
    if key not in cache:
        copies = {}         # all copies at once: with a pick on each, the elements are looked at once only
        for kind in ("Face", "Edge", "Vertex"):
            for i in range(1, _count(psh, kind) + 1):
                n = "%s%d" % (kind, i)
                copies.setdefault(_copy_index(psh, n, f, cache), []).append(n)
        cache[key] = copies
    return cache[key].get(idx, [])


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
    bbb = bel.copy(False, False).BoundBox       # (0.5.5: of a shape that was shown it is a little too small)
    bbb.enlarge(tol * 10)
    hits = []
    for k, pl in enumerate(pls):
        try:
            t = el.transformed(pl.toMatrix().inverse().multiply(amat)).copy(False, False)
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


def _draft_origin(owner, cache):
    """_unwrap(owner). In a Body made on a Draft array: that array, whose elements later features leave where they are."""
    if owner.TypeId.startswith("PartDesign::") and not owner.TypeId.endswith("Binder") and _any_array(cache):
        body = owner.getParentGeoFeatureGroup()
        first = body.Group[0] if body is not None and body.TypeId == "PartDesign::Body" and body.Group else None
        array = getattr(first, "BaseFeature", None) if first is not None and first.TypeId == "PartDesign::FeatureBase" else None
        mat = _copy_map(first, array) if _is_array(array) else None
        if mat is not None:
            return array, mat
    return _unwrap(owner)


def _draft_src(owner, shape, sub, cache):
    """(array object, its shape, the element of that shape the pick is, matrix owner -> array or None)."""
    inner, mat = _draft_origin(owner, cache)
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


# (0.5.5 reliable edits) FreeWorks' own features, by their kind or the module they are made in. What a picked face or
# edge stands for once a cut has gone through it:
_ALL_PIECES = {     # all its pieces: the box takes several, in any order (sizes for each item go along, _ITEM_SIZES)
    "Dome": ("Faces",), "FaceFillet": ("FaceSet1", "FaceSet2"), "ReplaceFace": ("Targets",), "HealEdges": ("Faces",),
    "FullRoundFillet": ("SideFace1", "CenterFace", "SideFace2"), "Lip/Groove": ("Faces", "LipFaces"),
    "LinearPattern": ("Faces",), "CircularPattern": ("Faces",), "CurveDrivenPattern": ("Faces",), "Mirror": ("Faces",),
    "SketchDrivenPattern": ("Faces",), "TableDrivenPattern": ("Faces",), "FillPattern": ("Faces",),
    "ChainPattern": ("Faces",), "conicfillet": ("Base",), "multiradius": ("Base",), "offsetchamfer": ("Base",),
    "multishell": ("Base",), "partingdraft": ("Base",), "deleteface": ("Faces",)}
_ANY_PIECE = (      # any one of them: a direction, a plane, an axis, the body it is on
    "Direction", "Direction1", "Direction2", "Reference1", "Reference2", "Axis", "Plane", "Plane2", "FaceNormal",
    "StartVector", "EndVector", "GuideVector", "DirectionVector", "PathPlane", "PullDirection", "PullPlane",
    "ExtractDirection", "UpTo", "TrimRef1", "TrimRef2", "Bodies", "TargetBodies", "ToolBody")
_ITEM_SIZES = ("ItemRadii", "ItemDistances", "ItemDistances2")
# the surface and curve features outside a body (Part::FeaturePython), by module, and their boxes that take several items
_OUTSIDE = ("boundarysurface", "curves", "deleteface", "deletehole", "fillpatch", "midsurface", "parttools", "planarsurface",
            "radiatepm", "refgeom2", "sketchextras", "surfacefeatures", "surfacefillet", "surfacepms", "untrimsurface")
_OUTSIDE_ALL = ("Boundary", "Bounding", "Edges", "Entities", "Faces", "Surfaces", "Targets")
_OUTSIDE_ANY = ("FromEntity", "Reference", "UpTo2", "Vector")


def _module(obj):
    """The module obj's class is in. While a file opens the class is not back yet, only its name is there (cleanfiles)."""
    proxy = getattr(obj, "Proxy", None)
    if proxy is not None:
        return type(proxy).__module__
    return str(getattr(obj, "FreeWorksClass", "") or "").partition(":")[0]


def _outside(obj):
    """obj is a surface or curve FreeWorks draws itself, beside the bodies."""
    try:
        if obj.TypeId != "Part::FeaturePython":
            return False
        package, _dot, module = _module(obj).rpartition(".")
        return package.endswith("swstyle") and module in _OUTSIDE
    except Exception:
        return False


_between = {}           # {(document, feature's ID, link property): names of the features _put_between moved it on to}
_base_was = {}          # {(document, feature): its BaseFeature} while that is changed


def _own_kind(obj):
    """The kind of a feature FreeWorks draws itself, "" for FreeCAD's own."""
    try:
        if not obj.TypeId.endswith("Python"):
            return ""
        return getattr(obj, "SWStyleKind", "") or _module(obj).rsplit(".", 1)[-1]
    except Exception:
        return ""


def _any_piece(kind, prop):
    return prop in _ANY_PIECE and kind != "boundarysurface"     # (its Direction1 and 2 are the curves themselves)


def _grows(obj, prop):
    """What a pick of obj's prop is when a cut went through it: True = all the pieces, False = any piece, "one" = one
    piece would be a guess (a wrap, a sweep's path, a variable fillet): the pick is lost then, with a message."""
    if _can_grow(obj, prop) or _dress_kind(obj, prop):
        return True
    kind = _own_kind(obj)
    if _outside(obj):
        return True if prop in _OUTSIDE_ALL else False if prop in _OUTSIDE_ANY or _any_piece(kind, prop) else "one"
    if not kind or prop in _ANY_PIECE:
        return False
    if kind == "offsetchamfer" and str(getattr(obj, "Mode", "")) != "Offset Face":
        return "one"            # two sets of faces in one list
    return True if prop in _ALL_PIECES.get(kind, ()) else "one"


def _item_sizes(obj, src):
    """A Multiple Radius Fillet or Multi Distance Chamfer has a size for each pick: pieces of a pick get its size. src:
    for each pick now, the number of the one it comes from."""
    try:
        count = len([s for s in obj.Base[1] if s]) if obj.Base else 0
        for name in _ITEM_SIZES:
            old = list(getattr(obj, name, None) or [])
            if old and len(old) == count and all(i < count for i in src):
                new = [old[i] for i in src]
                if new != old:
                    setattr(obj, name, new)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:item_sizes", _fw_err)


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
        inner, mat = _draft_origin(owner, cache)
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
    if _is_draft_rec(rec):
        tup = lambda x: tuple(tup(y) for y in x) if isinstance(x, (list, tuple)) else x
        return tup(rec)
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
    return _follow_rec(_cidx.get(mk), shape, short, cache, owner, multi, what=_what_in_copy(mk, cache))


def _what_in_copy(mk, cache):
    return (_trail_rec(mk, cache) or {}).get("q") if _pt().on() else None


def _follow_rec(ci, shape, short, cache, owner, multi=False, check_loss=False, what=None, named=True):
    """what: what the pick is in its copy (picktrail.in_copy), when that is known: then only that element is it.
    named: short is what FreeCAD calls the pick now; else it is only the name it had, another element's by now."""
    if ci is None:
        return None
    follow = follow_on()
    if not follow and (not check_loss or _is_draft_rec(ci) or _is_hist_rec(ci)):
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
        if not follow:
            return None
        idx2, mul = 0, 1
        for d, r2 in zip(digits, rad2):
            idx2 += d * mul
            mul *= r2
        psh = _fshape(f, cache)
        kind = "Face" if short.startswith("Face") else "Vertex" if short.startswith("Vertex") else "Edge"
        if what:
            hits = _what_there(f, psh, shape, kind, idx2, what, cache, owner)
            if hits is not None:
                # the copy is there: the pick is that element of it, or gone (cut away, or between other faces now)
                return "gone" if not hits else hits[0] if len(hits) == 1 else \
                    tuple(hits) if multi and _one_carrier(shape, hits) else None
        members = _pat_likes(f, psh, kind, key, cache)
        if not members:
            # a size edit in the same change: the like key of what is under FreeCAD's name now
            t = _twin(psh, shape, short, cache, _unplace(owner)) if named else None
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
            alt = _twin(psh, shape, short, cache, _unplace(owner)) if short and named else None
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


def _what_there(f, psh, shape, kind, idx, what, cache, owner):
    """The elements of shape that are what in copy idx of pattern f, or None when the names don't tell."""
    t = _trails(f, psh, cache)
    if not t.readable(kind) or (kind == "Edge" and not t.readable("Face")):
        return None
    mine = [n for n in ("%s%d" % (kind, i) for i in range(1, _count(psh, kind) + 1))
            if t.in_copy(n) == what and _copy_index(psh, n, f, cache) == idx]
    if shape.isSame(psh):
        return mine
    alt = _unplace(owner)
    return [x for x in ("%s%d" % (kind, i) for i in range(1, _count(shape, kind) + 1))
            if _twin(psh, shape, x, cache, alt) in mine]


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


def _behind(items):
    """A target of these picks is not rebuilt (Touched or Invalid)."""
    try:
        return any("Touched" in t.State or "Invalid" in t.State for t, _s in items)
    except Exception:
        return False


def _saved_stale(obj, items):
    """A target obj picks from was saved before it was rebuilt: it was Touched or Invalid when the file opened. (What
    it is now does not say: a macro or a quick edit may have changed it since.)"""
    try:
        if any(t.Document.Name not in _as_saved for t, _s in items):
            return _behind(items)
        return any(t.Name in _as_saved[t.Document.Name] for t, _s in items)
    except Exception:
        return False


# ----------------------------------------------------------------------------- the links
def _in_part(obj):
    """Reference geometry whose picks are on features of its own part, not on a component of an assembly (those go through
    the component, "Pad.Face3", and are the assembly's to follow)."""
    return not any(target.isDerivedFrom("App::Link") or target.Document is not obj.Document or
                   "." in sub.rsplit(";", 1)[0].lstrip("?")
                   for _prop, items in links(obj) for target, subs in items for sub in subs)


def _owners(doc):
    from .datumkeep import KINDS as kinds       # planes, axes, points and coordinate systems, in a body or not
    for obj in doc.Objects:
        try:
            if obj.isDerivedFrom("PartDesign::Feature") or obj.TypeId == "Sketcher::SketchObject" \
                    or obj.TypeId.startswith("PartDesign::") and "Datum" in obj.TypeId \
                    or obj.TypeId in kinds and (obj.TypeId.startswith("PartDesign::") or _in_part(obj)) \
                    or obj.TypeId in ("Part::Chamfer", "Part::Fillet") or _is_binder(obj) or _outside(obj):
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
                value = lostbind.held(obj) or lostbind.straight(obj, value or [])
            except Exception as _fw_err:
                _fw_log("persistrefs.py:links_binder", _fw_err)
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
            out.append((prop, items if prop == "ExternalGeometry" else _by_feature(items)))
    return out


def _by_feature(items):
    """One entry for each feature picked from. A pick is known by its feature and its number there, and a list with
    another feature's pick in between (a plane through a point of A, one of B and one of A) has two entries for A:
    both first picks had the same number, and an edit turned the one into the other."""
    out = {}
    for target, subs in items:
        out.setdefault(target.Name, (target, []))[1].extend(subs)
    return list(out.values())


def _as_listed(obj, prop, items):
    """items (one entry for each feature) as the list property holds them: its picks in the order they were made, and
    the whole objects between them (an origin plane next to a face), which the guard does not look at."""
    left = {target.Name: (target, list(subs)) for target, subs in items}
    flat = []
    for target, subs in getattr(obj, prop) or []:
        for sub in ([subs] if isinstance(subs, str) else list(subs or [])) or [""]:
            if target is None:
                continue
            if not sub or not hasattr(target, "Shape"):
                if not (_is_binder(obj) and target.Name in left):       # (there "" is a pick that was refused)
                    flat.append((target, sub))
            elif target.Name in left and left[target.Name][1]:
                flat.append((target, left[target.Name][1].pop(0)))
    flat += [(target, sub) for target, subs in left.values() for sub in subs]       # pieces added to a pick
    out = []
    for target, sub in flat:
        if out and out[-1][0] is target:
            out[-1][1].append(sub)
        else:
            out.append((target, [sub]))
    return [(target, tuple(subs)) for target, subs in out]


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


def _pocket_pick(target, prop):
    return getattr(target, "TypeId", "") == "PartDesign::Pocket" and prop in ("AttachmentSupport", "Support", "Base")


def _draft_plane(obj, target, shape, sub):
    """Match a Draft neutral plane through a changed cut by parent face and oriented plane."""
    try:
        if obj.TypeId != "PartDesign::Draft" or target.TypeId not in (
                "PartDesign::SubtractiveBox", "PartDesign::SubtractiveCylinder", "PartDesign::Pocket"):
            return None
        if obj.BaseFeature != target or not target.BaseFeature or not _re.fullmatch(r"Face[1-9][0-9]*", sub):
            return None
        face = shape.getElement(sub)
        if _name(face.Surface) != "Plane":
            return None
        previous = target.BaseFeature
        parents = [mapped for owner, mapped, _ in target.getElementHistory(sub) if owner is previous]
        if len(parents) != 1 or not parents[0] or not previous.Shape.getElementIndexedName(parents[0]):
            return None
        normal = face.normalAt(0, 0)
        plane = tuple(round(v, 9) for v in (normal.x, normal.y, normal.z, normal.dot(face.CenterOfMass)))
        return obj.ID, target.ID, previous.ID, parents[0], plane
    except Exception:
        return None


def _same_draft_plane(key, obj, target, shape, short):
    wanted = _draft_planes.get(key)
    if not wanted or _draft_plane(obj, target, shape, short) != wanted:
        return False
    # A split of the old face has several descendants on the same plane. Never choose among them.
    return not any(name != short and _draft_plane(obj, target, shape, name) == wanted
                   for name in ("Face%d" % i for i in range(1, shape.countElement("Face") + 1)))


# ------------------------------------------------------------------- (0.5.5 reliable edits) picks by their history
# picktrail reads what an element is (the sketch line and the features that made it) from FreeCAD's names. A pick is
# first looked for by that: found = the same element, wherever the edit moved it; an edge a cut went through = all its
# pieces; not found = gone (shown), never the nearest look-alike. Switch Mod/FreeWorks PickHistoryFollow.
LOST_PICKS = "FwPickMemory"     # saved with the feature: what its lost picks were, so they come back after a reopen


def _pt():
    from . import picktrail
    return picktrail


def _ps():
    from . import picksteps
    return picksteps


def _fp():
    from . import farpicks
    return farpicks


def _pn():
    from . import picknumbers
    return picknumbers


def _cp():
    from . import copyplace
    return copyplace


def _en():
    from . import endnames
    return endnames


def _ek():
    from . import extkinds
    return extkinds


class _Was(tuple):
    """(shape, feature, name) of a pick when it was last right. ends: endnames.snaps at that time."""
    ends = None


def as_now(shape, target, name, cache):
    """A pick as _was has it, for the mates (asmtrail)."""
    was = _Was((shape, target, name))
    if _pt().on():
        was.ends = _en().snaps(target.Document, cache)
    return was


def _look_numbers(doc, saved=False):
    """Shapes without history (a knitted surface) that were made again: do they number their elements as before?"""
    if _pt().on():
        _pn().look(doc, lambda: [v[0] for k, v in list(_was.items()) if k[0] == doc.Name], saved)


def _trails(owner, shape, cache):
    """picktrail.Trails of shape, one for the whole pass."""
    key = ("trails", _hash(shape), getattr(owner, "ID", owner))
    got = cache.get(key)
    if got is None:
        # the shape is kept too: its hash stays its own while cached
        numbers = _pn().of(owner.Document, shape) if hasattr(owner, "Document") else None
        home = cache.get("home")        # only in asmtrail's caches, for a mate on a configuration's copy of a part
        got = cache[key] = (_pt().Trails(owner, shape, cache.setdefault("readers", []), numbers, home), shape)
    return got[0]


def _remember_shape(k, target, shape, short, cache=None):
    cache = {} if cache is None else cache
    before, _was[k] = _was.get(k), _Was((shape, target, short))
    _was[k].ends = _en().snaps(target.Document, cache)
    _pn().seen(k[0], shape)
    old = _kept_trail.pop(k, None)
    if old is not None and not old.get("z"):
        read = _ends_read(before, old, _trails(target, shape, cache), target, cache)
        if read is not None:
            old = _en().now(old, read, _trails(target, shape, cache))
            if k in _first_ends:
                _first_ends[k] = frozenset(read(x) for x in _first_ends[k])
        _prior[k] = old
    if _cp()._patterns(target, cache):
        _trail_rec(k, cache)        # which copy it is on: as long as the patterns are as they were for this shape


def _with_ends(rec, was, cache):
    """rec for the file: with what its names of the ends of a boss or cut are ("en")."""
    ends = getattr(was, "ends", None)
    if rec is None or not ends:
        return rec
    try:
        kept = _en().keep(rec, ends, bool(rec.get("d")), lambda owner, shape: _trails(owner, shape, cache), cache)
        rec = {k: v for k, v in rec.items() if k != "en"}
        return dict(rec, en=kept) if kept else rec
    except Exception as _fw_err:
        _fw_log("persistrefs.py:with_ends", _fw_err)
        return rec


def _ends_read(was, rec, t, target, cache):
    """endnames.reading for the record rec, which was made at the time of was; None when the ends are called the same."""
    try:
        ends = getattr(was, "ends", None)
        if rec.get("en") and (ends is None or cache.get("home") is not None):     # (such a copy is made anew each time)
            ends = _en().from_file(rec["en"], target.Document, cache)
        return _en().reading(ends, bool(rec.get("d")), target.Document, t,
                             lambda owner, shape: _trails(owner, shape, cache), cache)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:ends_read", _fw_err)
        return None


def _pats_now(target, cache):
    """The settings of all patterns in target's history: while they stay, copy 3 is the same copy."""
    key = ("patsnow", target.Document.Name, target.Name)
    if key not in cache:
        import hashlib
        text = repr([(f.Name, _pat_sig(f)) for f in _pat_feats(target, cache)])
        cache[key] = hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=12).hexdigest()
    return cache[key]


def _is_array(obj):
    made_by = type(getattr(obj, "Proxy", None)).__module__
    return made_by.startswith("draftobjects.") and "array" in made_by


def _any_array(cache):
    if "arrays" not in cache:
        cache["arrays"] = any(_is_array(o) for doc in App.listDocuments().values() for o in doc.Objects)
    return cache["arrays"]


def _on_array(mk, target, cache):
    """The pick mk is on a copy of a Draft array. Its history has a running number for the copy, or none for the first
    one and in a fused array. That is another copy's once a ring of a circular array holds more of them, or the fuse
    cuts them in other places. There the copy's own digits tell (_draft_index_of), or its place."""
    if not _any_array(cache):
        return False
    key = ("arrays", target.Document.Name, target.Name)
    if key not in cache:
        tags = cache[key] = set()
        for o in [target] + target.OutListRecursive:
            if _is_array(o):
                tags.update("%x" % x.ID for x in [o] + o.OutListRecursive)
    if not cache[key]:
        return False
    if not target.TypeId.startswith("PartDesign::") or target.TypeId == "PartDesign::SubShapeBinder":
        return True         # an array, or a Clone, a Part Mirror, a binder of it
    rec = _trail_rec(mk, cache) or {}
    return not cache[key].isdisjoint(_re.findall("@([0-9a-f]+)", repr([rec.get(k) for k in "pgf"])))


def _on_no_copy(mk, target, cache):
    """The history of the pick mk was read, there is no copy number in it, and no pattern before it. (FreeCAD counts the
    lines where two features meet too: "#70c:1;:G3", "#70c:1;:G4". The older rules take those for copies.)"""
    rec = _trail_rec(mk, cache)
    return rec is not None and rec.get("c") is False and not _pat_feats(target, cache)


def _copy_no(target, shape, sub, cache):
    """"Pattern:2" for an element of that pattern's copy 2, "" for one on no copy (the original too), None when it
    can't be told. (FreeCAD writes no number into copy 1's names: they read like the original's.)"""
    try:
        alt = _unplace(target)
        kind = sub.rstrip("0123456789")
        first = []              # the patterns it is on the original of: it stands in what they copied from
        for f in _pat_feats(target, cache):
            psh = _fshape(f, cache)
            t = _twin(psh, shape, sub, cache, alt)
            if t is None or not _pat_made(f, t, kind, cache):
                if t is not None and _copy_id(psh, t, f, cache) == "@orig":
                    first.append(f)
                continue
            idx = _copy_index(psh, t, f, cache)
            if idx is None and kind == "Face" and _copies_in(target, shape, sub, cache):
                break           # one face of several copies: it is the one's that FreeCAD names it after
            return None if idx is None else "%s:%d" % (f.Name, idx) if idx else ""
        return _copy_in_name(target, shape, sub, cache, first)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:copy_no", _fw_err)
        return None


def _copy_in_name(target, shape, sub, cache, first=()):
    """_copy_no for an element that is not in the pattern's own shape: a later feature made it from a copy (the rim of
    a boss with draft), and its name holds the name of what it was made from, with the copy's number in it. An edge can
    be named after the plate the boss stands on: then the face on its other side tells. first: the patterns it is known
    to be on the original of (in a part with several bodies the original's name reads like copy 1's)."""
    feats = [f for f in _pat_feats(target, cache) if f not in first] if _pt().on() else []
    if not feats:
        return ""

    def told(names):
        ks = [(f.Name, _copy_in_line(x, f, shape, cache)) for f in feats for x in names]
        return set(None if k == NOT_TOLD else "%s:%d" % (n, k) if k else "" for n, k in ks if k is not None)
    line = _own_line(shape, sub)
    got = told([line])
    if not got and sub.startswith("Edge"):
        got = told([_own_line(shape, x) for x in _trails(target, shape, cache)._faces_at(sub)])
    return got.pop() if len(got) == 1 else None if got or _TMARK.search(line) else ""


def _trail_rec(mk, cache):
    """{"k": kind, "p": piece, "g": group, "w": told apart by a running number only, "all": every piece was picked,
    "n": elements in the group, "f": the faces an edge with a running number lies between, "u": no other element was
    the same by its history, "c": on a pattern copy, "fu": those two faces met nowhere else, "d": the part had an
    extrusion with draft to both sides, "e": the faces around it, or for one piece of several "o", "x": those not
    around the other pieces, and the other way round (NEAR of them), "at": where it was, when no face is only
    around its piece, "half": [o, x, at] of every piece that was picked of what is in one piece now, "join": those of
    a pick that held another piece of it, "b": the copy it is on, when only that tells it
    from the others, "y": the settings of the patterns and "q": what it is in its copy, for a pick on a copy, "r": the counts of
    the pattern in "b", "h": what it is was taken over from before (_still), "m": it was picked on a face made one from
    several copies of a pattern, "pm": the elements it was made one from,
    "al": which it was not yet when it was picked, "fm": {one of "f": the faces that one was made
    from}, "i": the elements without history it starts from (picknumbers), "l": the features and
    sketch lines it is made from (picktrail.made_from), "z": see _for_good, "v": the copy it is on when no name tells that
    (copyplace)} of the pick mk when it was last right, or None."""
    rec = _mem(_kept_trail, mk)
    if rec is not None:
        return rec
    was = _mem(_was, mk)
    if was is None:
        return None
    try:
        shape, owner, short = was
        kind = short.rstrip("0123456789")
        t = _trails(owner, shape, cache)
        if kind == "Vertex":
            rec = _corner_rec(t, shape, short, owner, cache)
            if rec is not None:
                _kept_trail[mk] = rec
            return rec
        t.read(kind)
        got = t.of(short)
        if got is None:
            return None
        piece, group, weak, merged = got
        f = t.sides(short) if kind == "Edge" else None
        before = _prior.pop(mk, None)
        old = _still(before, t, short, f, owner, shape, cache)
        if old is not None:
            piece, group, weak, f = old["p"], old["g"], old["w"], old.get("f")
        ps = t.pieces(kind, piece)
        if f and len(f) == 2:       # the rest of a pocket's rim, under a boss that hangs over it, is another edge
            ps = [x for x in ps if x == short or _lies(t, x, f, old)]
        pats = _pat_feats(owner, cache)
        copy = None
        if pats and len(ps) > 1:
            copy = _copy_no(owner, shape, short, cache)     # the original and copy 1 (also when they are in one line)
            own = ps if copy is None else [x for x in ps if x == short or _copy_no(owner, shape, x, cache) == copy]
            if len(own) == len(ps):
                copy = None
            ps = own
        more = old is not None and (old["p"] != got[0] or (kind == "Edge" and f != t.sides(short)))
        if copy is None and old is not None:
            copy = old.get("b")
            more = more or copy is not None
        mine = set(v[2] for k, v in _was.items() if k[:3] == mk[:3])
        whole = len(ps) <= 1 or (set(ps) <= mine and _one_carrier(shape, ps))
        if old is None:
            weak = weak or t.counted(kind, group)
        rec = {"k": kind, "p": piece, "g": group, "w": weak, "all": whole, "n": len(t.group(kind, group)),
               "u": not weak and (len(ps) <= 1 or _one_carrier(shape, ps)), "c": t.copied(short)}
        if merged and old is None and set(merged) != {piece}:
            rec["pm"] = list(merged[:NEAR])
            if before and before.get("p") == piece and (before.get("al") or not before.get("pm")):
                rec["al"] = True        # before that it was an element of its own
        if t.two_ways:
            rec["d"] = True
        if _pn().any_in(owner.Document):
            start = _pn().used(owner.Document, shape, t.written_out(short), owner)
            start += [x for x in (old or {}).get("i", []) if x not in start]
            if start:
                rec["i"] = start
        if copy is not None:
            rec["b"] = copy
        if old is not None:
            rec["h"], rec["c"] = more, rec["c"] or old.get("c", True)
        if kind == "Face" and pats and ((before and before.get("m") and before["p"] == piece) or
                                        (old is None and _copies_in(owner, shape, short, cache))):
            rec["m"] = True
        if kind == "Edge":
            rec["f"] = f
            rec["fu"] = bool(rec["f"]) and len(rec["f"]) == 2 and \
                (old.get("fu", False) if old is not None else _one_line(shape, t.beside(short)))
            parts = {t.of(x)[0]: list(t.of(x)[3][:NEAR]) for x in t._faces_at(short)} if rec["fu"] and old is None else {}
            parts = {x: row for x, row in parts.items() if row and set(row) != {x}}
            if parts:
                rec["fm"] = parts
            if weak and rec["f"]:
                like = [x for x in t.group(kind, group) if _lies(t, x, rec["f"], old)]
                if pats and copy is None and not _one_line(shape, like):
                    copy = _copy_no(owner, shape, short, cache)
                    if copy is not None:
                        rec["b"], rec["c"] = copy, rec["c"] or bool(copy)
                like = [x for x in like if x == short or x in _on_its_copy(rec, [x], owner, shape, cache)]
                rec["u"] = _one_line(shape, like)
                rec["all"] = len(like) == 1 or set(like) <= mine
                ps = like
        if rec["u"]:
            here, there = t.around(short), [t.around(x) for x in ps if x != short]
            if here and not there:
                rec["e"] = sorted(here)[:NEAR]
            elif here is not None and None not in there:
                there = set().union(*there)
                rec["o"], rec["x"] = sorted(here - there)[:NEAR], sorted(there - here)[:NEAR]
                at = _middle(shape, short) if rec["x"] and not rec["o"] else None
                if at is not None:
                    rec["at"] = [round(x, 6) for x in at]
        if rec["u"] and rec["all"] and len(ps) == 1 and before and before.get("p") == rec["p"]:
            part = _halves(before)
            if part or not before["all"]:       # (of pieces that were all picked it is the whole edge)
                part = part + before.get("join", [])
            if part:
                rec["half"] = part      # not all pieces were picked, and they are one now: for when they part again
        if kind == "Edge" and rec["all"] and rec.get("e") and mk not in _first_ends and "half" not in rec:
            _first_ends[mk] = frozenset(rec["e"])
        if pats and (rec["c"] or (mk in _copies and not (kind == "Face" and _on_none(owner, shape, short, cache)))):
            rec["c"], rec["y"], rec["q"] = True, _pats_now(owner, cache), t.in_copy(short)
            if rec.get("b"):
                rec["r"] = _radices(owner.Document.getObject(rec["b"].rsplit(":", 1)[0]))
        way = _cp().learn(owner, rec, shape, short, cache)
        if way is not None:
            rec["v"] = way
        rec["l"] = _pt().made_from([rec["p"], rec["g"]] + list(rec.get("f") or []))
        _kept_trail[mk] = rec
        return rec
    except Exception as _fw_err:
        _fw_log("persistrefs.py:trail_rec", _fw_err)
        return None


def _corners(t, shape, faces):
    """The corners where all these faces (trails), or what is left of them, meet."""
    out = None
    for x in faces:
        here = set()
        for f in t.pieces("Face", x):
            here.update("Vertex%d" % shape.findSubShape(v)[1] for v in shape.getElement(f).Vertexes)
        out = here if out is None else out & here
    return _in_order(out or ())


def _corner_rec(t, shape, short, owner, cache):
    """_trail_rec of a corner: a corner is where faces meet. "p": its own name's trail, for two corners of the same faces.
    None on a pattern copy: then the older rules decide."""
    faces = t.sides(short)
    if not faces or (_pat_feats(owner, cache) and (t.copied(short) or any(t.copied(f) for f in t._faces_at(short)))):
        return None
    own = t.of(short)
    piece = own[0] if own is not None and not own[2] else None
    like = _corners(t, shape, faces)
    named = [x for x in like if piece is not None and x in t.pieces("Vertex", piece)]
    return {"k": "Vertex", "p": piece, "g": None, "w": False, "all": True, "n": len(like), "f": faces, "c": False,
            "u": like == [short] or named == [short], "l": _pt().made_from(faces + ([piece] if piece else []))}


def _corner_now(rec, t, shape, memo, norm):
    """_by_history of a corner."""
    if not t.readable("Face"):
        return None
    got = _corners(t, shape, rec["f"])
    if len(got) > 1:
        got = [x for x in got if t.sides(x) == rec["f"]] or got     # (a third face through it too is another corner)
    if len(got) > 1 and rec.get("p"):
        got = [x for x in t.pieces("Vertex", rec["p"]) if x in got] or got
    if len(got) > 1:
        best = _closest(shape, got, memo, norm)
        return ("is", [best]) if best is not None else None
    return ("is", got) if got else ("gone", [])


def _halves(rec):
    """[[faces only around it, faces only around the other pieces, where it was]] of a pick on one piece of several,
    or those kept since an edit made the pieces one."""
    if rec["all"] or not (rec.get("o") or rec.get("x")):
        return list(rec.get("half") or [])
    return [[rec["o"], rec["x"], rec.get("at")]]


def _half_pieces(names, halves, near, shape):
    """The pieces that were picked before an edit made all of them one for a while."""
    out = set()
    for own, other, at in halves:
        own, other = set(own), set(other)
        if own:
            out.update(x for x in names if len(near[x] & own) > len(near[x] & other))
            continue
        mine = [x for x in names if not near[x] & other]        # the same faces around several: the one where it was
        if at and len(mine) > 1:
            far = sorted((App.Vector(*at).distanceToPoint(_middle(shape, x)), x) for x in mine)
            if far[0][0] < far[1][0] / 2:
                mine = [far[0][1]]
        if len(mine) < len(names):
            out.update(mine)
    if not out:         # the face at its end is not there either now: at least not the piece at the other's end
        there = set().union(*(set(other) for _own, other, _at in halves))
        out.update(x for x in names if not near[x] & there)
    return _in_order(out)


def _for_good(doc, rec):
    """rec, a trail that goes into the file, with "z" when a sketch line or a feature it is made from was deleted and
    had the highest number. FreeCAD goes on from the highest number that is in the file: the next one drawn gets the
    deleted one's number, and with it the names of all that was made from it. Undo can't bring it back in a file that
    was closed, so what has these names then is another element."""
    if rec is None or rec.get("z") or not rec.get("l"):
        return rec
    objs = dict((o.ID, o) for o in doc.Objects)
    for who, line in rec["l"]:
        o = objs.get(who)
        if o is None:
            gone = who > max(objs)
        else:
            lines = [g.Id for g in o.GeometryFacadeList] if line and o.isDerivedFrom("Sketcher::SketchObject") else [line]
            gone = line not in lines and line > max(lines or [0])
        if gone:
            return dict(rec, z=True)
    return rec


def _still(old, t, short, f, owner, shape, cache):
    """old, what a pick was before, when it is more than its element (short, between the faces f) tells now: this one
    was made one with others, or a face beside it was (two pattern copies that overlap). It goes back to its own
    element when they part again. None when the element says as much, or when old does not hold for it."""
    if old is None or old["k"] != short.rstrip("0123456789"):
        return None
    got = t.of(short)
    if old["p"] == got[0] and (old.get("f") or None) == (f or None) and old.get("b") is None:
        return None
    if short not in (t.group(old["k"], old["g"]) if old["w"] else t.pieces(old["k"], old["p"])):
        return None
    if old.get("f") and old["f"] != f and not t.lies_between(short, old["f"]):
        return None
    return old if _on_its_copy(old, [short], owner, shape, cache) else None


def _lies(t, edge, f, old):
    return t.sides(edge) == f or (old is not None and t.lies_between(edge, f))


def _on_none(target, shape, sub, cache):
    """The face sub was made by a feature that no pattern copies: patterns only cut into it (the flat end their holes
    open into), and it is not on one of their copies."""
    m = _mapped(shape, sub)
    makers = [_TTAG.findall(x)[:1] for x in (_name_lines(_pt().expand(shape.Hasher, m)) if m else [])]
    copied = set()
    for f in _pat_feats(target, cache):
        seeds = list(getattr(f, "Originals", []) or [])
        if not seeds:
            return False
        copied.update(*[_ids_of(o) for o in seeds])
    return bool(makers) and all(x and x[0] not in copied for x in makers)


def _copies_in(target, shape, sub, cache):
    """The copies of a pattern that sub was made one from ("" the original, "Pattern:2"); empty when it is one copy's own,
    or on none."""
    m = _mapped(shape, sub)
    lines = _name_lines(_pt().expand(shape.Hasher, m)) if m else []
    for f in _pat_feats(target, cache) if len(lines) > 1 else ():
        ks = set(_copy_in_line(x, f, shape, cache) for x in lines) - {None, NOT_TOLD}
        if len(ks) > 1:
            return set("%s:%d" % (f.Name, k) if k else "" for k in ks)
    return set()


def _on_its_copy(rec, names, target, shape, cache):
    """Those of names on the pattern copy the pick was on, where only that tells them apart. An edge that runs over
    several copies now is each one's edge (as in SOLIDWORKS: an edge is where two faces meet)."""
    b = rec.get("b")
    return names if b is None else [x for x in names if _copy_no(target, shape, x, cache) == b or
                                    (rec["k"] == "Edge" and b in _copies_in(target, shape, x, cache))]


def _same_as(mk):
    """What tells the pick mk's element from others (two picks with the same answer are pieces of one element)."""
    rec = _kept_trail.get(mk) or {}
    return (rec.get("p") if not rec.get("w") or not rec.get("f") else rec.get("g"), tuple(rec.get("f") or ()),
            rec.get("b"))


def _one_carrier(shape, names):
    """The elements lie on one line, circle or surface: pieces of one element."""
    try:
        read = _surf if names[0].startswith("Face") else _curve
        first = read(shape.getElement(names[0]))
        tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
        return first is not None and all(_same_carrier(first, read(shape.getElement(n)), tol) for n in names[1:])
    except Exception:
        return False


def _one_line(shape, names):
    return len(names) == 1 or (len(names) > 1 and _one_carrier(shape, names))


def _by_faces(t, rec, names, shape):
    """An edge is where two faces meet (SOLIDWORKS). names: what the edge's own name says it is now. That must lie
    between the two faces it was picked between; else the edge is where they meet now, and gone when they do not meet
    or one of them is gone. (A notch drawn into a pocket's wall takes the end of the wall's sketch line to another
    corner; a pocket cut through the part has no floor, so its floor edges are gone too, not at the far side.)"""
    f = rec.get("f")
    if rec["k"] != "Edge" or not f or len(f) != 2 or (names and all(t.sides(x) == f for x in names)) or \
            not t.readable("Face"):
        return names
    right = [x for x in names if t.lies_between(x, f)]
    if names and rec["p"].startswith("Edge{"):
        return right or names   # (cutnames: the name is the two walls it lies on, but not at which end of the hole)
    if names and not right and rec.get("fm"):
        # a face beside it was made one with others (a boss level with its plate), and now it is one of those again
        right = [x for x in names if _parts_beside(t, x, f, rec["fm"])]
    if len(names) == 1 and t.own_place(names[0], rec["p"], f):
        return names            # the face beside it is made one with others now, or is on its own again
    if not t.there(f):
        return []
    if right:
        return right            # the rest of it is an edge of other faces now (a boss that hangs over its plate)
    now = t.between(f) if rec.get("fu") else []
    return now if now and _one_line(shape, now) else []


def _parts_beside(t, edge, f, fm):
    """edge lies between the two faces f, or between one of those that such a face was made one from and the other."""
    near = sorted(t._faces_at(edge))
    if len(near) != 2:
        return False
    a, b = (set(n for y in [x] + list(fm.get(x, ())) for n in t.pieces("Face", y)) for x in f)
    return (near[0] in a and near[1] in b) or (near[1] in a and near[0] in b)


def _uncovered(mk, rec, names, target, shape, cache):
    """names without those of another pattern copy. The pick was the only one with its history, so nothing was kept of its copy
    ("b"); an edit can uncover the same edge of another copy in line with it (a pocket moved off the original's rim, beside the
    mirrored one's): that is no piece of the pick. A copy that can't be told changes nothing."""
    was = _mem(_was, mk)
    if len(names) < 2 or rec.get("b") is not None or was is None or not _pat_feats(target, cache):
        return names
    # (an edge that ran over several copies when it was last right is each one's: cut between them, it keeps its pieces)
    b = _copies_in(was[1], was[0], was[2], cache) or {_copy_no(was[1], was[0], was[2], cache)}
    if None in b:
        return names
    mine = [x for x in names if _copy_no(target, shape, x, cache) in b | {None} or b & _copies_in(target, shape, x, cache)]
    return mine or names


def _own_pieces(t, rec, names, shape, memo, norm, mk):
    """names: all pieces there are now of the edge or face the pick was (a piece of). Those that are the pick, or what
    is left of it, with the faces around them that only it had. The piece beside it is another edge."""
    if not rec.get("o") and (len(names) < 2 or not (rec.get("e") or rec.get("half"))):
        return names
    near = {x: t.around(x) for x in names}
    if None in near.values():
        return names
    if rec.get("half"):
        mine = _half_pieces(names, rec["half"], near, shape)
        if mine:
            return mine
    if not rec.get("o"):
        same = [x for x in names if near[x].issuperset(rec["e"])] if rec.get("e") else []
        # it is all there: the others came beside it, not out of it - unless an earlier edit had left one piece of it
        return _whole(shape, names, same[0], near, _first_ends.get(mk)) if len(same) == 1 else names
    own, other = set(rec["o"]), set(rec["x"])
    mine = [x for x in names if len(near[x] & own) > len(near[x] & other)]
    both = [x for x in names if x not in mine and near[x] & own]    # joined to its neighbour, or cut in another place
    new = [x for x in names if not near[x] & (own | other)]         # between two new cuts
    if rec["all"]:
        if "join" in rec:
            return names        # it stood for all of them while they were one: each was picked
        return _in_order(mine + both + new)     # the pieces beside it were picked too: none is left out
    mine += [x for x in new if _on_old(mk, shape, x, memo)]
    if not mine and len(both) > 1:
        best = _closest(shape, both, memo, norm)
        both = [best] if best is not None else []
    return _in_order(mine or both)


def _whole(shape, names, piece, near, first):
    """The edge was picked in full, then an edit left one piece of it, and now there are more: the pieces from this
    one to where the edge ended when it was picked. (A boss over one end of a pocket's rim, moved to its middle.)"""
    lost = (first or frozenset()) - near[piece]
    if not lost:
        return [piece]
    c = shape.getElement(piece).Curve
    if c.TypeId != "Part::GeomLine":
        return _in_order([x for x in names if x == piece or near[x] & lost])
    row = sorted(names, key=lambda x: shape.getElement(x).CenterOfMass.dot(c.Direction))
    k = row.index(piece)
    ends = [min(at, key=lambda i: abs(i - k)) for at in ([i for i, x in enumerate(row) if f in near[x]] for f in lost) if at]
    return _in_order(row[min(ends + [k]):max(ends + [k]) + 1])


def _in_order(names):
    return sorted(names, key=lambda n: int(n.lstrip("EdgeFacVrtx")))


def _on_old(mk, shape, sub, memo):
    """The middle of sub is on the element as it was picked."""
    try:
        import Part
        e = shape.getElement(sub)
        small = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
        if sub.startswith("Edge"):
            mid = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        else:
            mid = e.CenterOfMass
        was = _mem(_was, mk)
        if was is not None:
            return was[0].getElement(was[2]).distToShape(Part.Vertex(mid))[0] <= small
        side = _mem(_sides, mk)     # after a file was opened: its middle and length are saved with the feature
        return side is not None and memo is not None and sub.startswith("Edge") and \
            (mid - side[0]).Length + e.Length / 2.0 <= memo[4] / 2.0 + small
    except Exception as _fw_err:
        _fw_log("persistrefs.py:on_old", _fw_err)
        return False


NEAR = 16           # faces kept to tell a piece by (a plate's top can have hundreds of holes beside it)
_BY_PICK = (_memo, _was, _kept_trail, _prior, _cidx, _births, _rims, _sides, _draft_planes, _first_ends,
            _copies, _copygone, _copytip, _ranks, _file_lost, _rival)


def _rekey(base_k, keep, grown, shape, norm):
    """The memory of a feature's picks follows their new places in its list. keep: the old numbers that stay, in
    order; grown: [(name, number of the pick it is a piece of)], added after them. (A failed feature is not learned
    again, so a pick would be looked at with its neighbour's memory and lost.)"""
    recs = [_kept_trail.get(base_k + (n0,)) for _x, n0 in grown]
    ends = [_first_ends.get(base_k + (n0,)) for _x, n0 in grown]
    if keep != list(range(len(keep))):
        for d in _BY_PICK:
            old = {i: d.pop(base_k + (i,)) for i in sorted(k[4] for k in d if k[:4] == base_k)}
            for new, i in enumerate(keep):
                if i in old:
                    d[base_k + (new,)] = old[i]
        doubts = {k[4] for k in _doubt if k[:4] == base_k}
        _doubt.difference_update([base_k + (i,) for i in doubts])
        _doubt.update(base_k + (new,) for new, i in enumerate(keep) if i in doubts)
    for j, (x, _n0) in enumerate(grown):
        if recs[j] is None:
            continue
        k = base_k + (len(keep) + j,)
        for d in _BY_PICK:
            d.pop(k, None)
        _kept_trail[k] = dict(recs[j])
        if ends[j]:
            _first_ends[k] = ends[j]
        sig = signature(shape, x, norm)
        if sig is not None:
            _memo[k] = sig


def _closest(shape, names, memo, norm):
    """The one of names that clearly is where the pick was, or None."""
    if memo is None:
        return None
    got = sorted((s, n) for s, n in ((score(memo, signature(shape, n, norm), True), n) for n in names) if s is not None)
    if not got or (len(got) > 1 and got[1][0] - got[0][0] < 0.02 and got[0][0] > CLEAR * got[1][0]):
        return None
    return got[0][1]


def _under_sketch(mk, shape, names):
    """The one piece of a flat face that the whole sketch of a Wrap lies over, or None: then a piece is no guess."""
    obj = App.getDocument(mk[0]).getObject(mk[1])
    sketch = getattr(obj, "Sketch", None) if _own_kind(obj) == "Wrap" and mk[2] == "Face" else None
    if sketch is None or not hasattr(sketch, "Shape") or not sketch.Shape.Edges:
        return None
    import Part
    way = sketch.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    if not all(type(shape.getElement(n).Surface).__name__ == "Plane" and abs(shape.getElement(n).normalAt(0, 0).dot(way)) > 1e-6
               for n in names):
        return None
    reach = way * (shape.BoundBox.DiagonalLength + sketch.Shape.BoundBox.Center.distanceToPoint(shape.BoundBox.Center) + 1.0)
    lines = []
    for e in sketch.Shape.Edges:
        a, b = e.FirstParameter, e.LastParameter
        lines += [Part.makeLine(p - reach, p + reach) for p in (e.valueAt(a + (b - a) * k) for k in (.05, .35, .65, .95))]
    over = [n for n in names if any(shape.getElement(n).distToShape(line)[0] < 1e-7 for line in lines)]
    return over[0] if len(over) == 1 and all(shape.getElement(over[0]).distToShape(line)[0] < 1e-7 for line in lines) else None


def _turned(t, rec, target, cache):
    """rec, with the flat ends of a revolve called as they are now, all the way round or not (picktrail.Turned)."""
    doc = target.Document
    turned = cache.get(("turned", doc.Name))
    if turned is None:
        turned = cache["turned", doc.Name] = _pt().Turned(doc) if any(
            o.TypeId in ("PartDesign::Revolution", "PartDesign::Groove", "Part::Revolution") for o in doc.Objects) else False
    if not turned:
        return rec
    now = t.turned(turned)
    new = dict(rec)
    for k in ("p", "g"):
        if new.get(k):
            new[k] = now(new[k])
    for k in ("f", "e", "o", "x", "pm", "join"):
        if new.get(k):
            new[k] = [now(x) if isinstance(x, str) else x for x in new[k]]
    if new.get("f"):
        new["f"] = sorted(new["f"])
    if new.get("fm"):
        new["fm"] = {now(x): [now(y) for y in row] for x, row in new["fm"].items()}
    if new.get("half"):
        new["half"] = [[[now(x) for x in own], [now(x) for x in other], at] for own, other, at in new["half"]]
    return new


def _names_now(t, rec):
    """rec, with the element and the faces an edge lies between as they are called now: what was made one from several
    has another name when a step before it is suppressed and it is made one from others, or from none."""
    if rec.get("pm") and not t.pieces(rec["k"], rec["p"]) and not (rec["w"] and t.group(rec["k"], rec["g"])):
        now = set(t.of(n)[:2] for part in rec["pm"] for n in t.pieces(rec["k"], part))
        if len(now) == 1:
            piece, group = now.pop()
            rec = dict(rec, p=piece, g=group, w=False, u=rec["u"] and not rec["w"])
    if not rec.get("fm") or t.there(rec["f"]):
        return rec
    out = set()
    for x in rec["f"]:
        faces = t.pieces("Face", x) or [n for part in rec["fm"].get(x, ()) for n in t.pieces("Face", part)]
        names = set(t.of(n)[0] for n in faces)
        if len(names) != 1:
            return rec
        out |= names
    return dict(rec, f=sorted(out)) if len(out) == 2 else rec


def _joined(mk, rec, t, shape):
    """Several elements had the pick's history. It is the one that the picked one lies in as a part: the two sides of a
    bend are one flat face when the bend is suppressed. None: not told."""
    was = _mem(_was, mk)
    if was is None or rec.get("c") or rec["k"] not in ("Face", "Edge"):
        return None
    old, size = was[0].getElement(was[2]), "Area" if rec["k"] == "Face" else "Length"
    read, points = _surf if rec["k"] == "Face" else _curve, _samples(old)
    small = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
    got = []
    for name in t.pieces(rec["k"], rec["p"]):
        new = shape.getElement(name)
        if _same_carrier(read(old), read(new), small) and _inside(points, new, small):
            got.append(name)
    return ("is", got) if len(got) == 1 and getattr(shape.getElement(got[0]), size) > getattr(old, size) + small else None


def _by_history(mk, sub, shape, memo, norm, cache, target, grow, rec=None):
    """What the pick mk is on shape now: ("is", [names]) the same element (or all its pieces), ("gone", []) it is not
    there any more, or None (its history does not tell). grow: see _grows."""
    rec = rec or _trail_rec(mk, cache)
    if rec is None:
        return None
    if rec.get("z"):
        return "gone", []
    one, grow = grow == "one", grow is True
    try:
        short = _short(sub)
        t = _trails(target, shape, cache)
        kind = rec["k"]
        read = _ends_read(_mem(_was, mk), rec, t, target, cache)
        if read is not None:
            rec = _en().now(rec, read, t)       # a boss or cut calls its ends in another way now
        rec = _turned(t, rec, target, cache)
        if kind == "Vertex":
            return _corner_now(rec, t, shape, memo, norm)
        t.read(kind)
        if bool(t.two_ways) != bool(rec.get("d")):
            return None             # draft added to, or taken off, an extrusion to both sides
        rec = _names_now(t, rec)
        if not rec["w"]:
            if not rec["u"]:        # several elements had this history when it was picked: it does not tell which
                return _joined(mk, rec, t, shape)
            ps = _on_its_copy(rec, _by_faces(t, rec, _on_its_copy(rec, t.pieces(kind, rec["p"]), target, shape, cache),
                                             shape), target, shape, cache)
            ps = _uncovered(mk, rec, ps, target, shape, cache)
            if ps and (grow or kind == "Edge"):
                ps = _own_pieces(t, rec, ps, shape, memo, norm, mk)
            elif len(ps) > 1 and rec.get("o"):
                # a face cut in pieces, and one of them is picked: what is left of that piece, not the one beside it
                ps = _own_pieces(t, rec, ps, shape, memo, norm, mk) or ps
            if kind == "Face" and rec.get("c") and not rec.get("m"):
                ps = [x for x in ps if not _copies_in(target, shape, x, cache)]
            if not ps:
                return ("gone", []) if t.readable(kind) else None
            if len(ps) == 1:
                return "is", ps
            if _one_carrier(shape, ps):
                if grow and (rec["all"] or rec.get("o")):
                    return "is", sorted(ps, key=lambda n: (n != short, int(n[len(kind):])))
                if one:
                    best = _under_sketch(mk, shape, ps)
                    return ("is", [best]) if best is not None else ("gone", [])
                best = _closest(shape, ps, memo, norm)
                if best is None and kind == "Face":
                    best = max(ps, key=lambda n: shape.getElement(n).Area)     # any piece: the same surface
                return ("is", [best]) if best is not None else None
            if short in ps:
                return None     # made twice from one sketch line (a pattern's first copy, a shared sketch): not told
            best = _closest(shape, ps, memo, norm)
            return ("is", [best]) if best is not None else ("gone", [])     # but the edge it has now is neither
        gs = _on_its_copy(rec, t.group(kind, rec["g"]), target, shape, cache)
        if not gs and rec.get("f") and rec["u"]:
            # FreeCAD names an edge after one of its two faces, now after the other one
            gs = _on_its_copy(rec, _by_faces(t, rec, [], shape), target, shape, cache)
        if not gs:
            return ("gone", []) if t.readable(kind) else None
        if rec.get("f") and rec["u"]:
            same = _uncovered(mk, rec, [x for x in gs if t.sides(x) == rec["f"]], target, shape, cache)
            if same:
                same = _own_pieces(t, rec, same, shape, memo, norm, mk)
                if not same:
                    return "gone", []
            if len(same) == 1:
                return "is", same
            if same and _one_carrier(shape, same):
                best = _closest(shape, same, memo, norm)
                if grow and (rec["all"] or rec.get("o")):
                    return "is", sorted(same, key=lambda x: (x != short, int(x[len(kind):])))
                if one:
                    return "gone", []
                return ("is", [best]) if best is not None else None
            if not same and t.readable("Face"):
                same = _on_its_copy(rec, _by_faces(t, rec, [], shape), target, shape, cache)
                if len(same) == 1:
                    return "is", same
                if not same:
                    return "gone", []
        if len(gs) == 1 and rec["n"] == 1:
            return "is", gs
        best = _closest(shape, gs, memo, norm)
        ps = t.pieces(kind, rec["p"])
        if not rec["u"] and len(gs) < rec["n"] and best is not None and not _on_old(mk, shape, best, memo):
            return None         # several were alike by their names, now fewer: the nearest one left may be another one
        if best is not None and (best in ps or len(gs) != rec["n"]):
            return "is", [best]
        if len(ps) == 1 and len(gs) == rec["n"]:
            return "is", ps     # the same edges of the same face as before: FreeCAD counts them the same way
        return ("is", [best]) if best is not None else None
    except Exception as _fw_err:
        _fw_log("persistrefs.py:by_history", _fw_err)
        return None


def _told(mk, sub, shape, memo, norm, cache, target, grow):
    """_by_history for a pick that was the only one with its history, on no pattern copy, or on one while nothing but
    the spacing of the patterns has changed (else the copy rules decide); None for the others."""
    rec = _trail_rec(mk, cache)
    if rec is not None and rec.get("z"):
        return "gone", []
    if rec is not None and rec.get("v"):
        return _cp().now(rec["v"], rec["k"], target, shape, cache)
    if rec is None or not rec.get("u"):
        return None
    if rec.get("c", True) and rec.get("y") != _pats_now(target, cache) and (
            rec.get("y") or not rec.get("p") or _pat_feats(target, cache)):
        return None         # (without any pattern it is FreeCAD's mark for a name that was taken, no number of a copy)
    return _by_history(mk, sub, shape, memo, norm, cache, target, grow)


def _told_copy(mk, sub, shape, memo, norm, cache, target, grow):
    """_by_history for a pick on a pattern copy after the patterns changed: the same element of the copy with the same
    copy digits (SOLIDWORKS), ("gone", [], True) when that copy is gone, None when the copy was not told by its name.
    For an edge that a later feature made on the copy (a rim after Draft): it is not in the pattern's own shape."""
    rec = _trail_rec(mk, cache)
    if rec is None or not rec.get("u") or rec.get("b") is None or not follow_on() or rec.get("y") in (None, _pats_now(target, cache)):
        return None
    if rec["b"]:
        name, k = rec["b"].rsplit(":", 1)
        f = target.Document.getObject(name)
        now = _radices(f) if f is not None and not getattr(f, "Suppressed", False) else None
        k = _same_digits(int(k), rec.get("r"), now)
        if k is None:
            return None
        if k < 0:
            return "gone", [], True
        rec = dict(rec, b="%s:%d" % (name, k))
    return _by_history(mk, sub, shape, memo, norm, cache, target, grow, rec)


def _same_digits(idx, was, now):
    """The number of copy idx of a pattern with counts was, now that they are now: -1 when that copy is gone, None
    when the two can't be compared."""
    if not was or not now or len(was) != len(now):
        return None
    out, mul = 0, 1
    for a, b in zip(was, now):
        d, idx = idx % a, idx // a
        if d >= b:
            return -1
        out, mul = out + d * mul, mul * b
    return None if idx else out


def _numbers_stay(f):
    """The numbers in a pattern's names stay with their copies when its count changes: one original, and one direction
    now and before."""
    from . import asmpersist
    return len(list(getattr(f, "Originals", []) or [])) <= 1 and (
        f.TypeId in ("PartDesign::PolarPattern", "PartDesign::Mirrored") or
        f.TypeId == "PartDesign::LinearPattern" and asmpersist._one_row_only(f))


def _no_edit(doc):
    """FreeWorks' own note is no edit of a file that was only opened."""
    if not App.GuiUp:
        import contextlib
        return contextlib.nullcontext()
    from . import cleanopen
    return cleanopen.unchanged(doc)


def _save_lost(obj, cache):
    """Keep what obj's lost picks were with the feature (FwPickMemory), and drop it when none is lost."""
    try:
        rows = _fp().asleep(obj) or _rows(obj, cache)
        names = _pn().kept(obj.Document) if rows else None
        if names is not None:
            import json
            rows[0] = json.dumps(dict(json.loads(rows[0]), n=names))
        if LOST_PICKS not in obj.PropertiesList:
            if not rows:
                return
            obj.addProperty("App::PropertyStringList", LOST_PICKS, "Base",
                            "What the missing picks of this feature were, to find them again (FreeWorks)",
                            24, False, True)
        if list(getattr(obj, LOST_PICKS)) != rows:
            setattr(obj, LOST_PICKS, rows)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:save_lost", _fw_err)


def _rows(obj, cache):
    """What obj's lost picks were, and its picks in other files, as text."""
    rows = []
    for prop, items in links(obj):
        if prop == "ExternalGeometry":
            continue
        behind = _behind(items)     # picks on a failed feature: its stand-in shape is not learned from
        for target, subs in items:
            far = target.Document != obj.Document       # that file can change while this one is closed (farpicks)
            for n, sub in enumerate(subs):
                mk = (obj.Document.Name, obj.Name, prop, target.Name, n)
                if not sub or ("?" not in sub and not behind and not far):
                    first = _first_ends.get(mk) if sub else None
                    rec = _trail_rec(mk, cache) if first or mk in _prior or mk in _kept_trail else None
                    row = {"i": [prop, target.Name, n], "s": _short(sub)}
                    if rec is not None and first and ("Invalid" in obj.State or (rec.get("e") and first != set(rec["e"]))):
                        row["w"] = sorted(first)
                    if rec is not None and (rec.get("h") or rec.get("half")):
                        row["t"] = _for_good(obj.Document, _with_ends(rec, _mem(_was, mk), cache))
                    if len(row) > 2:
                        import json
                        rows.append(json.dumps(row))
                    continue
                rec, memo, ci = _trail_rec(mk, cache), _mem(_memo, mk), _cidx.get(mk)
                if rec is None and ci is None:
                    continue
                import json
                row = {"i": [prop, target.Name, n], "s": _short(sub), "t": _for_good(target.Document, _with_ends(rec, _mem(_was, mk), cache))}
                if far and "?" not in sub and not behind:
                    row["v"] = _fp().row_name(target, _short(sub))
                    if row["v"] is None or (rec or {}).get("i"):
                        continue
                    was = _copies.get(mk)
                    if was is not None:
                        row["p"] = [was[0], was[1], list(was[2]) if was[2] is not None else None, was[3],
                                    _csize.get(_csize_key(was)), _ranks.get(mk)]
                if mk in _first_ends:
                    row["w"] = sorted(_first_ends[mk])
                if memo is not None:
                    row["m"] = [memo[0], memo[1], list(memo[2]), list(memo[3]) if memo[3] is not None else None,
                                memo[4], memo[5], list(memo[6])]
                if ci is not None and (far or not _is_draft_rec(ci)):
                    row["c"] = ci
                if not far and "?" in sub and _rival_there(mk, target, _short(sub), cache):
                    row["o"] = True
                if mk in _sides:
                    # where the edge ran and between which surfaces: an equal one drawn again there is the pick
                    row["e"] = [list(_sides[mk][0]), [
                        [list(x) if isinstance(x, App.Vector) else x for x in key] if key is not None else None
                        for key in _sides[mk][1]], [list(x) if x is not None else None for x in _sides[mk][2]]]
                rows.append(json.dumps(row))
    return rows


def _rival_there(mk, target, short, cache):
    """Another element stands where the lost pick mk was, and it is known as another one: the guard doesn't take it, and
    must not after the file is opened again either."""
    try:
        memo, shape = _mem(_memo, mk), target.Shape
        if memo is None or memo[0] not in ("Edge", "Face", "Vertex") or shape.isNull():
            return False
        same = _same_edge if memo[0] == "Edge" else _same_corner if memo[0] == "Vertex" else _same_face
        there = [x for x in {find(shape, memo, set()), short} if x and signature(shape, x) is not None]
        return any(same(shape, mk, x) and _was_another(shape, mk, x, cache, target) for x in there)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:rival", _fw_err)
        return False


def _all_kept(obj, prop, items):
    """Every pick of prop has its saved history (_load_lost)."""
    mks = [(obj.Document.Name, obj.Name, prop, t.Name, n)
           for (t, subs), nos in zip(items, _numbers(obj, prop, items)) for n, s in zip(nos, subs) if s]
    return bool(mks) and all(mk in _kept_trail for mk in mks)


def take_row(mk, row):
    """A saved pick (_save_lost) into memory as pick mk. False when the row has no more than its name."""
    if row.get("t"):
        _kept_trail[mk] = row["t"]
    if row.get("w"):
        _first_ends[mk] = frozenset(row["w"])
    if row.get("o"):
        _rival[mk] = True
    m = row.get("m")
    if m:
        _memo[mk] = (m[0], m[1], tuple(m[2]), App.Vector(*m[3]) if m[3] is not None else None, m[4], m[5], tuple(m[6]))
    e = row.get("e")
    if e:
        _sides[mk] = (App.Vector(*e[0]), [
            tuple(App.Vector(*x) if isinstance(x, list) else x for x in key) if key else None for key in e[1]],
            [App.Vector(*x) if x else None for x in (e[2] if len(e) > 2 else [None] * len(e[1]))])
    p = row.get("p")
    if p:
        tup = lambda x: tuple(tup(y) for y in x) if isinstance(x, list) else x
        info = (tup(p[0]), p[1], App.Vector(*p[2]) if p[2] is not None else None, p[3])
        _copies[mk] = info
        if p[4] is not None:
            _csize[_csize_key(info)] = p[4]
        if p[5] is not None:
            _ranks[mk] = tup(p[5])
    ci = _rec_in(row["c"]) if row.get("c") else None
    if ci is not None:
        _cidx[mk] = ci
    return bool(row.get("t") or ci is not None)


def _load_lost(obj):
    """The saved lost picks of obj back into memory (after a file was opened)."""
    try:
        rows = list(getattr(obj, LOST_PICKS, []) or [])
        if not rows or not _pt().on():
            return
        import json
        held, whole = {}, {}
        for prop, items in links(obj):
            behind = _saved_stale(obj, items)
            for target, subs in items:
                for n, sub in enumerate(subs):
                    whole[(prop, target.Name, n)] = _short(sub)
                    if "?" in sub or (sub and behind):
                        held[(prop, target.Name, n)] = _short(sub)
        for text in rows:
            row = json.loads(text)
            prop, tname, n = row["i"]
            if row.get("w") and whole.get((prop, tname, n)) == row["s"]:
                _first_ends[(obj.Document.Name, obj.Name, prop, tname, n)] = frozenset(row["w"])
            mk = (obj.Document.Name, obj.Name, prop, tname, n)
            if row.get("t") and "m" not in row and (prop, tname, n) not in held and whole.get((prop, tname, n)) == row["s"] \
                    and not row["t"].get("z"):
                _prior[mk] = row["t"]
            if held.get((prop, tname, n)) != row["s"]:
                continue        # picked again since
            take_row(mk, row)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:load_lost", _fw_err)


def _by_number(obj, prop):
    """obj, as its file was saved, stands on a pick that FreeCAD had marked lost: up to 0.5.4 the features FreeWorks draws
    itself took the element with the old number then ("?Face2": Face2). What the saved solid was built on is the pick.
    Not in a Composite Curve or a Move Face: they were built without a lost pick."""
    try:
        if (_module(obj).rpartition(".")[2], prop) in (("curves", "Entities"), ("moveface", "Faces")):
            return False
        kind = _own_kind(obj)
        if not (_outside(obj) or kind and (obj.getTypeIdOfProperty(prop).endswith("Global")
                                           or (kind, prop) in (("partingdraft", "Base"), ("moveface", "Axis")))):
            return False
        return not {"Touched", "Invalid"} & set(obj.State) and obj.Name not in _as_saved.get(obj.Document.Name, ())
    except Exception:
        return False


def as_saved(obj, prop, target, sub):
    """True when the pick sub ("?Face2") of obj was lost in its file already, the saved solid was built on the element with
    that number (_by_number), and the same element is there still. So a file opens as it was saved; a pick that the guard
    doesn't take over asks as soon as the model before it changes."""
    try:
        for (t, subs), nos in (x for p, items in links(obj) if p == prop for x in zip(items, _numbers(obj, prop, items))):
            for n, s in zip(nos, subs):
                spot = _file_lost.get((obj.Document.Name, obj.Name, prop, t.Name, n))
                if t is target and s == sub and spot is not None:
                    return spot == _spot(t.Shape, sub)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:as_saved", _fw_err)
    return False


def _spot(shape, sub):
    """What tells whether an element is the same one, at the same place and as large."""
    e = shape.getElement(_short(sub))
    c, size = (e.Point, 0.0) if e.ShapeType == "Vertex" else (e.CenterOfMass, e.Mass)
    return e.ShapeType, len(shape.Faces), len(shape.Edges), round(size, 5) + 0.0, tuple(round(x, 5) + 0.0 for x in c)


def _load_numbers(doc):
    """What the renumbered elements were called when the file was saved (_save_lost), before any pick is read."""
    for obj in doc.Objects:
        for text in list(getattr(obj, LOST_PICKS, None) or []):
            if '"n": {' in text:
                import json
                _pn().restore(doc, json.loads(text)["n"])
                return


def _new_picks(doc, name, prop, items):
    """Picks just made whose feature failed at once (a chamfer too large for its hole): nothing is known of them yet,
    and what they are on is built. They are learned like any other pick; else the next change of an earlier feature
    would leave them on another edge without a word."""
    return not any(k[:3] == (doc, name, prop) for k in _memo) and \
        all(_built(t) and not any("?" in x for x in subs) for t, subs in items)


def learn(doc, saved=False):
    """Remember every pick as it is now (saved=True: as the file has it, before any rebuild)."""
    supp = _any_suppressed(doc)         # extapps/66: once for the pass, not once per owner
    cache = {}
    trails = _pt().on()
    _look_numbers(doc, saved)
    if saved and trails:
        _load_numbers(doc)
    far = _fp().kept(doc)
    for obj in _owners(doc):
        if saved:
            _load_lost(obj)
        failed = not saved and "Invalid" in obj.State
        if not saved and (getattr(obj, "Suppressed", False) or _upstream_suppressed(obj, supp)):
            # a suppressed feature, or one whose parent is: its names are not read against the model
            # now (the edge is not there, the name is another edge's). Learned here, that other edge
            # would be "found" as the pick when the feature comes back.
            continue
        if saved and getattr(obj, NEEDS, False):
            _stale.add((doc.Name, obj.Name))    # flagged in an earlier session and not picked again since
        _ext_moved(obj)
        for prop, items in links(obj):
            if failed and not _new_picks(doc.Name, obj.Name, prop, items):
                continue
            _picked[(doc.Name, obj.Name, prop)] = [(t.Name, [_short(x) for x in subs]) for t, subs in items]
            if saved and trails:
                for target, subs in items:
                    if any("?" in x for x in subs) and _built(target):
                        _opened[(doc.Name, target.Name)] = (target.Shape, target)
            if saved and _saved_stale(obj, items) and _all_kept(obj, prop, items):
                continue        # behind a failed feature: what the picks were is saved with obj (FwPickMemory)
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
            for (target, subs), nos in zip(items, _numbers(obj, prop, items)):
                if not saved and not _built(target):
                    continue        # not on a failed feature's stand-in shape: the picks as they were before
                try:
                    shape = target.Shape
                except Exception:
                    continue
                if shape.isNull():
                    continue
                norm = _norm(shape)
                for n, sub in zip(nos, subs):
                    k = (doc.Name, obj.Name, prop, target.Name, n)
                    if "?" in sub and saved and k not in _doubt and k not in far and _by_number(obj, prop):
                        _file_lost[k] = _spot(shape, sub)
                    elif "?" not in sub:
                        _file_lost.pop(k, None)     # found or picked again: the file no longer counts
                    if k in _doubt or k in far or "?" in sub and (k not in _file_lost or not saved
                                                                  or getattr(obj, LOST_PICKS, None)):
                        continue        # (a name FreeCAD marks as lost names nothing to learn, also as saved)
                    sig = signature(shape, sub, norm)
                    if sig is not None:
                        _memo[k] = sig
                        if trails and sig[0] in ("Edge", "Face", "Vertex"):
                            _remember_shape(k, target, shape, _short(sub), cache)
                        else:
                            _was.pop(k, None)
                            _kept_trail.pop(k, None)
                        if prop == "NeutralPlane" and len(subs) == 1:
                            _draft_planes[k] = _draft_plane(obj, target, shape, _short(sub))
                        if k in _copygone:
                            _lr().back(_copygone.pop(k)[3], k[0])
                            _unveto(k)
                        if sig[0] in ("Edge", "Face") and not -3 - n in _held:
                            # (0.5.5) an external held lost names another copy now (FreeCAD's rename): never learned
                            _learn_copy(k, shape, sub, cache, target)   # (F12b) faces too; (r7) after later features
                            if trails and _pat_feats(target, cache):
                                _trail_rec(k, cache)        # the patterns' own shapes tell copy 1: now, not later
                        if sig[0] in ("Edge", "Face"):
                            sides = _edge_sides(shape, sub) if sig[0] == "Edge" else _face_side(shape, sub)
                            if sides is not None:
                                _sides[k] = sides
                        if sig[0] == "Edge":
                            hole = _on_hole(shape, sub)
                            if hole is not None:
                                _rims[k] = norm(hole)
                            else:
                                _rims.pop(k, None)
                        if (sig[0] == "Edge" and k in _rims) or (
                                sig[0] in ("Edge", "Face") and _pocket_pick(target, prop)):
                            birth = _lr().mapped(shape, sub)
                            if birth and _lr().birth(birth) is not None:
                                _births[k] = birth
                            else:
                                _births.pop(k, None)
                        else:
                            _births.pop(k, None)
                _seen[(doc.Name, obj.Name, prop, target.Name)] = _hash(shape)
                _box[(doc.Name, obj.Name, prop, target.Name)] = shape.BoundBox.DiagonalLength


def _forget_dead(doc):
    """The shapes remembered of features that are gone (Cancel or Undo took the part's body away with the page that made
    it): their history can't be read any more, and asking for it stopped the check of all picks."""
    for store in (_was, _opened):
        for k, v in list(store.items()):
            if k[0] == doc.Name:
                try:
                    v[1].Name
                except (ReferenceError, AttributeError):
                    del store[k]


def check(doc, only=None):
    """Move the picks whose name now points elsewhere back to their element. Returns the owners
    changed; learns the picks that are right. only: the names of the owners to look at."""
    _forget_dead(doc)
    changed = []
    supp = _any_suppressed(doc)         # extapps/66: once for the pass, not once per owner
    cache = {}
    trails = _pt().on()
    _look_numbers(doc)
    lost_now = _lost_now.setdefault(doc.Name, set())
    lost_now -= set(lost_now) if only is None else set(only)
    for obj in _owners(doc):
        if only is not None and obj.Name not in only:
            continue
        if obj.Name in _given_up.get(doc.Name, ()):
            lost_now.add(obj.Name)
            continue            # found and lost again in turn: lost until the next rebuild of another origin
        if getattr(obj, "Suppressed", False):
            continue            # a suppressed feature is not rebuilt: its picks wait as they are
        hold = _upstream_suppressed(obj, supp)
        _ext_moved(obj)
        for prop, items in links(obj):
            if prop == "ExternalGeometry" and not hold and _ext_ends(obj, items, cache):
                changed.append(obj)
                items = next((x for p, x in links(obj) if p == prop), items)
            new_items, touched = [], False
            _gbase = 0          # (0.5.5) index of this target's first sub in the property's flat list
            for (target, subs), nos in zip(items, _numbers(obj, prop, items)):
                _gb, _gbase = _gbase, _gbase + len(subs)
                if not _target_ok(target):
                    new_items.append((target, subs))
                    continue
                shape = target.Shape
                key = (doc.Name, obj.Name, prop, target.Name)
                _gone_links.discard(key)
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
                was_touched = touched
                traced = {}         # (0.5.5 reliable edits) names given to picks by their history -> what they are
                holds = {}          # name -> the pick that has it now
                for n, sub in enumerate(subs):
                    short = _short(sub)
                    mk = (doc.Name, obj.Name, prop, target.Name, nos[n])
                    guess = False
                    _doubt.discard(mk)
                    memo = _memo.get(mk)
                    relinked = False
                    told_by_history = trails and not _on_array(mk, target, cache)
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
                        memo = _moved_target(*mk, [t.Name for t, _subs in items])
                        relinked = memo is not None
                    told = None
                    if told_by_history and not hold and prop != "ExternalGeometry" and mk not in _copygone:
                        # (0.5.5 reliable edits) a pick on no pattern copy, the only one with its history: that decides.
                        # (FreeCAD numbers a face's edges too, and the copy guard took those numbers for copies.)
                        # On a copy too, while nothing but the spacing of the patterns has changed.
                        grow = _grows(obj, prop)
                        told = _told(mk, sub, shape, memo, norm, cache, target, grow)
                        if told is None and mk not in _cidx and mk not in _copies:
                            told = _told_copy(mk, sub, shape, memo, norm, cache, target, grow)
                    if told is None and memo is None and "?" in sub and not hold and prop == "Base" and _held_dress(obj) \
                            and (mk in _cidx or _held_rec(obj, mk)):
                        # (0.5.5 follow-up) a held dress-up pick after a reopen (no memo yet): its saved copy record
                        # brings it back only when that copy exists again
                        fol = _copy_follow(mk, shape, short, cache, target)
                        if fol not in (None, "gone") and fol not in taken:
                            out.append(fol)
                            taken.add(fol)
                            touched = True
                            continue
                    if told is None and memo is None and "?" in sub:
                        out.append(sub)     # lost and never learned: Edge10 now may be any edge (or face)
                        if not told_by_history:
                            taken.add(short)    # (0.5.5: that name may be another pick's element now)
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
                            if not told_by_history:
                                taken.add(short)
                        continue
                    if prop == "ExternalGeometry" and obj.TypeId == "Sketcher::SketchObject" and ext_guard_on():
                        # (post-release; r2: only with the switch on, off = N2 r8 exactly) ExternalGeometry is read-only: a "?" cannot be written. FreeWorks holds the
                        # edge lost itself (FwLostExternals: dangling, red, What's Wrong) when its copy is gone,
                        # and lets it go when FreeCAD's name is on that copy again; otherwise FreeCAD's name stands.
                        k = nos[n]
                        held = lost_externals(obj).get(-3 - k)
                        if memo is not None and not relinked and "?" not in sub and not hold and mk in _cidx and \
                                (held is not None or _counts_changed(mk, target)):
                            # (0.5.5) the external edge keeps its pattern copy (SOLIDWORKS): missing only when the
                            # copy is gone; otherwise FreeWorks writes that copy's edge in place of FreeCAD's number
                            fol = _copy_follow(mk, shape, short, cache, target)
                            if fol == "gone":
                                if held is None:
                                    _set_lost_ext(obj, k, _cidx[mk][1] if _is_hist_rec(_cidx[mk]) else _cidx[mk][0], short, True)
                                    _lr().refuse("persistrefs", obj.Label, prop, sub, short,
                                                 "the pattern copy its external edge was taken from is gone")
                                    refused.append((doc.Name, obj.Label, prop, sub, short))
                                out.append(sub)
                                taken.add(short)
                                continue
                            if fol is not None:
                                if fol != short and _ext_rewrite(obj, k, fol):
                                    moved.append((doc.Name, obj.Label, prop, sub, fol, [], False))
                                    App.Console.PrintLog("FreeCAD: %s external edge %s -> %s (the same pattern copy)\n"
                                                         % (obj.Label, short, fol))
                                    if obj not in changed:
                                        changed.append(obj)
                                if held is not None and (fol == short or _ext_name(obj, k) == fol):
                                    _set_lost_ext(obj, k, "", "", False)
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
                                _set_lost_ext(obj, k, "", "", False)
                        elif memo is not None and not relinked and "?" not in sub and not hold:
                            went = _copy_moved(shape, mk, short, cache, target)
                            if went is not None and _ext_copy_gone(target, went[0], went[3], went[2],
                                                                   _middle(shape, short), max(diag, 1.0) * 1e-4):
                                _set_lost_ext(obj, k, went[0][1], went[3], True)
                                _lr().refuse("persistrefs", obj.Label, prop, sub, short,
                                             "the pattern copy its external edge was taken from is gone")
                                refused.append((doc.Name, obj.Label, prop, sub, short))
                        out.append(sub)
                        taken.add(short)
                        continue
                    if told is None and memo is not None and not relinked and "?" not in sub and not hold and \
                            not (told_by_history and _on_no_copy(mk, target, cache)):
                        went = _copy_moved(shape, mk, short, cache, target)
                        fol = None
                        if went is not None or _counts_changed(mk, target):
                            # (0.5.5) a count changed: the pick's copy is the one with its copy digits (SOLIDWORKS),
                            # also where FreeCAD's own renumbering or the place rule kept another copy's name
                            # Even with following off, a removed copy must veto a retry at its old location.
                            fol = _follow_rec(_cidx.get(mk), shape, short, cache, target,
                                              multi=_can_grow(obj, prop), check_loss=True,
                                              what=_what_in_copy(mk, cache))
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
                            if not told_by_history:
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
                    if told is None and "?" in sub and not relinked and not hold and prop == "Base" and _held_dress(obj) \
                            and (mk in _cidx or _held_rec(obj, mk)):
                        # (0.5.5 follow-up) a pick held out of a dress-up (its copy went): back when its copy is
                        # (also after a reopen: its copy record is saved with it)
                        fol = _copy_follow(mk, shape, short, cache, target)
                        if fol not in (None, "gone") and fol not in taken:
                            out.append(fol)
                            taken.add(fol)
                            touched = True
                            continue
                    if told is None and memo is not None and not relinked and "?" in sub and not hold and mk not in _copygone:
                        again = _same_copy_again(mk, shape, short, cache, target)
                        if again is None and _counts_changed(mk, target):
                            again = _copy_follow(mk, shape, short, cache, target, multi=_can_grow(obj, prop))     # (0.5.5) counts changed too
                            if again == "gone" and mk not in _was:
                                _gone_links.add(key)
                                out.append(sub)     # lost in its file: its copy isn't there, and what is at its place is another
                                continue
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
                    if prop == "NeutralPlane" and sub == "?" + short and not (hold or relinked or wild) \
                            and memo is not None and len(subs) == 1 and mk not in _copygone \
                            and (doc.Name, obj.Name) not in _stale and _same_draft_plane(mk, obj, target, shape, short):
                        out.append(short)
                        taken.add(short)
                        touched = True
                        continue
                    if told_by_history and not hold and prop != "ExternalGeometry" and mk not in _copygone:
                        # (0.5.5 reliable edits) FreeCAD's history says what the pick is, wherever the edit moved it
                        grow = _grows(obj, prop)
                        rec = _trail_rec(mk, cache)
                        if told is None:
                            same_pats = not (rec and rec.get("y") and rec["y"] != _pats_now(target, cache))
                            told = (_by_history if same_pats else _told_copy)(mk, sub, shape, memo, norm, cache, target, grow)
                        sure = rec is None or _pn().trust(target.Document, rec.get("i"))
                        guess = sure is False
                        if sure is None and (told is None or told[0] == "gone"):
                            told = ("gone", [], True)   # its number says one element and its place another: no guess
                        elif guess and told is not None and told[0] == "gone":
                            told = None         # what it starts from is numbered anew, or has a history now: not told
                        if told is None and not guess and mk in _was:
                            told = _pn().follow(_was[mk], shape)    # an element that never had a name
                        if told is None and (rec is None or guess) and mk in _was and \
                                _same_place(shape, mk, memo, short, norm, taken, cache, target) is not None:
                            told = ("gone", [])         # its history can't be read, but an equal one is where it was
                        elif told is None and guess:
                            told = ("gone", [], True)   # nor told, nor where it was: never on to the next best one
                        if told is not None and told[0] == "is":
                            fresh = [x for x in told[1] if x not in taken]
                            if not fresh:
                                if grow is True and all(traced.get(x) == _same_as(mk) for x in told[1]):
                                    drops.add(n)        # its pieces are one edge again, and another pick holds it
                                    first = _kept_trail.get(holds.get(told[1][0]))
                                    if first is not None and rec is not None:
                                        have = first.setdefault("join", [])
                                        have += [x for x in _halves(rec) if x not in have]
                                    touched = True
                                    continue
                                if all(x in traced for x in told[1]):
                                    told = ("gone", [])     # that is another pick's element: this one is not there
                            else:
                                if fresh != [short] or "?" in sub:
                                    moved.append((doc.Name, obj.Label, prop, sub, "+".join(fresh), [], False))
                                    App.Console.PrintLog("FreeCAD: %s %s %s -> %s (the same element, by its history)\n"
                                                         % (obj.Label, prop, sub, " ".join(fresh)))
                                    touched = True
                                out.append(fresh[0] if fresh != [short] or "?" in sub else sub)
                                taken.update(fresh)
                                traced.update((x, _same_as(mk)) for x in fresh)
                                holds.update((x, mk) for x in fresh)
                                extras += [(x, n) for x in fresh[1:]]
                                continue
                        if told is not None and told[0] == "gone":
                            same = _same_place(shape, mk, memo, short, norm, taken, cache, target) if len(told) == 2 else None
                            if same is None and len(told) == 2 and rec is not None:
                                same = _same_end(mk, rec, shape, taken, cache, target)
                            if same is None:
                                _gone_links.add(key)
                                if "?" not in sub:
                                    refused.append((doc.Name, obj.Label, prop, sub, short))
                                    App.Console.PrintLog("FreeCAD: %s %s %s is gone from the model\n"
                                                         % (obj.Label, prop, sub))
                                    touched = True
                                out.append(sub if "?" in sub else "?" + short)
                                continue        # its old name may be another pick's element now: not taken
                            if same != short or "?" in sub:
                                moved.append((doc.Name, obj.Label, prop, sub, same, [], False))
                                touched = True
                            out.append(same if same != short or "?" in sub else sub)
                            taken.add(same)
                            continue
                    now = signature(shape, short, norm)
                    s = score(memo, now) if memo is not None else None
                    born = _births.get(mk) if memo is not None and not relinked and not guess else None
                    if born and _pocket_pick(target, prop) and not hold:
                        # A nearby pocket can be closer to the old pick than its own moved face.
                        original = shape.getElementIndexedName(born)
                        if (original and original not in taken and _lr().mapped(shape, original) == born
                                and _lr().same(born, shape, original) is True):
                            keep = sub if original == short and "?" not in sub else original
                        else:
                            keep = sub if "?" in sub else "?" + short
                            if keep != sub:
                                refused.append((doc.Name, obj.Label, prop, sub, original))
                        touched |= keep != sub
                        out.append(keep)
                        taken.add(_short(keep))
                        continue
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
                if traced and extras:
                    # a piece another pick holds already is not added again (a failed fillet's pieces are not learned,
                    # so each pass would add them once more)
                    here, more = set(_short(x) for x in out), []
                    for x, n0 in extras:
                        if x not in here:
                            here.add(x)
                            more.append((x, n0))
                    extras = more
                if traced and touched and not was_touched and not drops and not extras and out == list(subs):
                    touched = False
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
                    if traced:
                        _rekey((doc.Name, obj.Name, prop, target.Name), keep, extras, shape, norm)
                        if not was_touched and out == list(subs):
                            touched = False     # the same list as before
                    _grow_src.setdefault((doc.Name, obj.Name, prop), []).extend(
                        [_gb + n for n in range(len(subs)) if n not in drops] + [_gb + n for _x, n in extras])
                else:
                    _grow_src.setdefault((doc.Name, obj.Name, prop), []).extend(range(_gb, _gb + len(subs)))
                new_items.append((target, out))
                _seen[key] = h
            if any("?" in x for _t, ss in new_items for x in ss) or (trails and _behind(items)):
                lost_now.add(obj.Name)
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
        for obj in _ext_reattach(doc, cache) + _ek().again(doc):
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


def _moved_target(doc, owner, prop, target, n, here=()):
    """The pick's signature from the feature it pointed into before: a feature inserted before
    a fillet (rolled back, a cut added, rolled forward) becomes the fillet's base, and its edges
    are looked for on the new base. here: the features it has picks on now; what was picked on one of them has not
    moved (a binder on a face of the boss and a lost one of the pattern got the boss's face twice)."""
    for k, sig in _memo.items():
        if k[0] == doc and k[1] == owner and k[2] == prop and k[4] == n and k[3] != target and k[3] not in here:
            return sig
    return None


def _write(obj, prop, items):
    shape = obj.Shape if prop == "Support" and getattr(obj, "BindMode", "") == "Frozen" else None
    _write_now(obj, prop, items)
    if shape is not None and not shape.isNull():
        _fp().give_back(obj, shape)         # a locked outside reference: only its pick's name changes


def _write_now(obj, prop, items):
    if _is_binder(obj) and prop == "Support":
        from . import lostbind
        refused = ["%s %s" % (getattr(t, "Label", "") or getattr(t, "Name", ""), s.lstrip("?"))
                   for t, subs in items for s in subs if s.startswith("?")]
        support = lostbind.winding(obj, items, _edge_src.pop((obj.Document.Name, obj.Name, prop), None))
        if refused:
            # (0.5.5) FreeCAD turns a "?Face9" binder pick into the whole part: lostbind shows it as an error
            with lostbind.guard_refusal(obj, refused, items):
                _write_link(obj, prop, support)
            return
        items = support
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
        if not q or len(q) >= len(out):
            return False
        return _pt().on() or all((doc.Name, obj.Name, prop, target.Name, i) in _cidx for i in q)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:dress_lost_copy", _fw_err)
        return False


def _dress_kind(obj, prop):
    """A dress-up's edges and faces, an Edge Flange's and a Hem's edges: an edge an earlier cut went through is picked in
    all its pieces."""
    if prop == "baseObject":
        own = obj.PropertiesList        # (an edge with a length, profile or width of its own stays one)
        return ("LengthSpec" in own or "HemType" in own) and not getattr(obj, "SWMultiLength", False) and \
            not any(getattr(obj, n, None) for n in ("SWProfile", "SWMergeEdge", "SWHemWidth"))
    try:
        from . import dressheld
        return dressheld.is_dressup(obj, prop) and dressheld.on()
    except ImportError:
        return False


def _same_place(shape, mk, memo, short, norm, taken, cache, target):
    """A pick whose element is gone by its history, but an equal one is exactly where it was (a line drawn again):
    its name, else None."""
    if memo is None:
        return None
    same = _same_edge if memo[0] == "Edge" else _same_corner if memo[0] == "Vertex" else _same_face
    if short not in taken:
        sig = signature(shape, short, norm)
        s = score(memo, sig)
        if s is not None and (s <= TIGHT or memo[0] == "Face" and _size_held(memo, sig)) and same(shape, mk, short) and \
                not _was_another(shape, mk, short, cache, target):
            return short
    found = find(shape, memo, taken)
    if found is None or not same(shape, mk, found) or _was_another(shape, mk, found, cache, target):
        return None
    if memo[0] in ("Edge", "Vertex"):
        return found
    return found if _size_held(memo, signature(shape, found, norm)) else None


def _same_corner(shape, mk, name):
    """The corner name is exactly where the picked one was."""
    try:
        was = _mem(_was, mk)
        return was is not None and shape.getElement(name).Point.distanceToPoint(was[0].getElement(was[2]).Point) < 1e-6
    except Exception:
        return False


def _same_end(mk, rec, shape, taken, cache, target):
    """The end face of a boss, cut, revolve, loft or sweep whose sketch was drawn anew: FreeCAD names it by one line of the
    outline, and that line is gone, but the feature still has that end. Its name, else None.

    A sketch of one outline has one such end before and after. With several outlines the new one has to cover the old one,
    and only that: an outline split in two or two made one are no longer the picked face."""
    was = _mem(_was, mk)
    if was is None or rec["k"] != "Face":
        return None
    try:
        before = _trails(was[1], was[0], cache).ends()
        end, line = next(((e, x) for e, lines in before.items() for x, (_n, faces) in lines.items() if was[2] in faces),
                         (None, None))
        now = _trails(target, shape, cache).ends().get(end)
        if not now or now.get(line, " ")[0] == before[end][line][0]:
            return None         # no such end, or the same one: then its history told
        lines, old = before[end], was[0].getElement(was[2])
        covers = lambda x: [f for f in now[x][1] if f not in taken and _overlap(old, shape.getElement(f))]
        if line in now:
            new = line          # a loft's far end, written in the other way
        elif len(lines) == 1 and len(now) == 1:
            new = next(iter(now))
        else:
            came = [x for x in now if x not in lines and covers(x)]
            if len(came) != 1:
                return None
            new = came[0]
            others = [was[0].getElement(f) for x, (_n, faces) in lines.items() if x != line and x not in now for f in faces]
            if any(_overlap(o, shape.getElement(f)) for o in others for f in now[new][1]):
                return None
        faces = now[new][1]
        # an end that a later cut divides: the piece at the picked one's place, never the one that is left
        faces = covers(new) if len(faces) > 1 or len(lines[line][1]) > 1 else [f for f in faces if f not in taken]
        return faces[0] if len(faces) == 1 else None
    except Exception as _fw_err:
        _fw_log("persistrefs.py:same_end", _fw_err)
        return None


def _overlap(a, b):
    """The flat faces a and b cover each other in part."""
    return a.BoundBox.intersect(b.BoundBox) and a.common(b).Area > 1e-6 * min(a.Area, b.Area)


def _size_held(memo, sig):
    """A face found where the picked one was (_same_face) has its size too. The score goes by the part's box, and FreeCAD
    gives an opened part another box than a rebuilt one: the area tells it then."""
    s = score(memo, sig)
    return s is not None and (s <= TIGHT or memo[:2] == sig[:2] and memo[6] == sig[6] and
                              abs(sig[4] - memo[4]) <= 1e-6 * abs(memo[4]) and abs(sig[5] - memo[5]) <= 1e-6)


def _same_face(shape, mk, found):
    """found is where the face mk was (in the part, not in proportion to it) and looks the same way: a pocket's back
    wall that comes to where its front wall was looks the other way."""
    was = _mem(_sides, mk)
    now = _face_side(shape, found)
    if was is None or now is None:
        return False
    tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
    key, k, way, w = was[1][0], now[1][0], was[2][0], now[2][0]
    return (now[0] - was[0]).Length <= tol * 100 and (key is None or _same_surface(key, k, tol)) and \
        (way is None or w is None or way.dot(w) > 0)


def _was_another(shape, mk, found, cache, target):
    """found was in the model before too, as another element than the pick: it only came to its place."""
    was = _mem(_was, mk)
    opened = _opened.get((mk[0], mk[3])) if was is None else None
    if was is None and opened is None:
        return False
    now = _trails(target, shape, cache).of(found)
    if now is None:
        return False
    if was is not None:
        if any("PartUnknown" in t for t in (_trails(was[1], was[0], cache).of(was[2]) or ("",))[:1]):
            return True         # an earlier derived part whose original has changed: which one it was isn't known
        old = _trails(was[1], was[0], cache).pieces(found.rstrip("0123456789"), now[0])
        return bool(old) and was[2] not in old
    # lost in its file already: what the file had elsewhere is not the pick when it comes to the pick's place
    old = _trails(opened[1], opened[0], cache).pieces(found.rstrip("0123456789"), now[0])
    here = _spot(shape, found)[3:]
    return bool(old) and (mk in _rival or all(_spot(opened[0], x)[3:] != here for x in old))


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


def _write_back(obj, prop, items):
    """Picks as they were written before (picksteps): nothing worked out again."""
    if obj.getTypeIdOfProperty(prop) in LINK_ONE:
        setattr(obj, prop, (items[0][0], items[0][1]) if items else None)
    else:
        setattr(obj, prop, [(target, tuple(subs)) for target, subs in items])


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
    src = _edge_src.pop((obj.Document.Name, obj.Name, prop), None)
    if src is not None and prop == "Base" and _own_kind(obj):
        _item_sizes(obj, src)
    if obj.getTypeIdOfProperty(prop) in LINK_ONE:
        target, subs = items[0]
        setattr(obj, prop, (target, subs))
    else:
        setattr(obj, prop, _as_listed(obj, prop, items))


# Since the last rebuild that after_rebuild() did not make itself (the user's, Undo, Redo, a new pick):
_moves = {}             # document -> the moves of picks it has rebuilt for
_given_up = {}          # document -> names of the features whose moved picks it left lost


def _forget_moves(name):
    _moves.pop(name, None)
    _given_up.pop(name, None)


def _place(target, sub):
    """Where a picked element is, and how large: names such as Edge12 come back for other edges."""
    try:
        el = target.Shape.getElement(_short(sub))
        size = el.Area if _short(sub).startswith("Face") else getattr(el, "Length", 0.0)
        return tuple(round(x, 4) for x in tuple(_middle(target.Shape, sub)) + (size,))
    except Exception:
        return None


def _moved_before(doc, moved):
    """A rebuild was made for these very moves already (the same owners, properties, positions and elements, on the same
    bodies), and it lost the picks again. The next one would too, and each rebuild makes several watchers look at the
    part again: FreeCAD rebuilt for ever and stood still."""
    state = []
    for obj in moved:
        base = getattr(getattr(obj, "BaseFeature", None), "Shape", None)
        body = None if base is None or base.isNull() else (len(base.Faces), len(base.Edges), "%.6g" % base.Volume)
        picks = [(prop, n, target.Name, i, sub, _place(target, sub)) for prop, items in links(obj)
                 for n, (target, subs) in enumerate(items) for i, sub in enumerate(subs)]
        state.append((obj.Name, body, str(picks)))
    state, seen = tuple(sorted(state)), _moves.setdefault(doc.Name, set())
    if state in seen:
        return True
    seen.add(state)
    return False


def _give_up(doc, moved, before):
    """No further rebuild for these moves. A failed feature is red, and its picks stay where they were found. One that did
    rebuild is built on what FreeCAD took instead: those picks are lost, and shown so. True = to be rebuilt for that."""
    marked = False
    for obj in moved:
        if "Invalid" in obj.State:
            continue
        was = {(prop, target.Name, i): sub for prop, items in before.get(obj.Name, ())
               for target, subs in items for i, sub in enumerate(subs)}
        for prop, items in links(obj):
            new = [(target, [sub if "?" in sub or _short(was.get((prop, target.Name, i), sub)) == _short(sub)
                             and "?" not in was.get((prop, target.Name, i), sub) else "?" + _short(sub)
                             for i, sub in enumerate(subs)]) for target, subs in items]
            if new == [(target, list(subs)) for target, subs in items]:
                continue
            _given_up.setdefault(doc.Name, set()).add(obj.Name)
            obj.touch()
            try:
                _write(obj, prop, new)
                _lost_now.setdefault(doc.Name, set()).add(obj.Name)
                marked = True
            except Exception as _fw_err:        # a sketch's outside edges can't be written: their own guard shows them
                _fw_log("persistrefs.py:give_up", _fw_err)
    return marked


def after_rebuild(doc):
    """check(), then one rebuild of what moved (no loop), then learn what is right."""
    if doc.Name in _busy:
        return []
    _busy.add(doc.Name)
    try:
        changed = []
        for _round in range(6):         # down the tree: a pick on a re-linked feature is found once it rebuilt
            before = {o.Name: links(o) for o in _owners(doc)} if _moves.get(doc.Name) else {}
            now = _ps().again(doc) if step_on() else []
            now += [o for o in check(doc) if o not in now]
            if not now:
                break
            changed += [o for o in now if o not in changed]
            if _moved_before(doc, now):
                if _give_up(doc, now, before):
                    doc.recompute()
                break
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
        back = _ext_given_back(doc)
        if back:
            changed += [o for o in back if o not in changed]
            doc.recompute()
        _ext_once(doc)
        learn(doc)
        for k in [k for k in _ext_undone if k[0] == doc.Name]:
            del _ext_undone[k]
        if _pt().on():
            cache, lost_now = {}, _lost_now.get(doc.Name, ())
            noted = [obj for obj in _owners(doc) if obj.Name in lost_now or LOST_PICKS in obj.PropertiesList]
            if noted:
                with _no_edit(doc):
                    for obj in noted:
                        _save_lost(obj, cache)
        if step_on():
            _ps().record(doc)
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


def _ext_rewrite(sketch, gidx, new, owner=None):
    """(0.5.5) Point the sketch's external reference number gidx (in ExternalGeometry's flat list) at element new of
    the same object, or of owner. ExternalGeometry is read-only from Python; its saved form is rewritten in place, together with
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
        target = owner or sketch.Document.getObject(objn)
        if target is None or not old:
            return False
        nm = target.Shape.getElementMappedName(new)
        nm = nm[0] if isinstance(nm, (tuple, list)) else nm
        if not nm or nm == new:
            return False
        nm = nm if nm.startswith(";") else ";" + nm
        gx = get("ExternalGeo")
        a, b = '"%s.%s"' % (escape(objn), escape(old, {'"': "&quot;"})), '"%s.%s"' % (escape(target.Name), escape(nm, {'"': "&quot;"}))
        if gx.count(a) < 1:
            return False
        tag = re.sub(r'\s(sub|shadow)="[^"]*"', "", t.group(0)).replace('obj="%s"' % escape(objn), 'obj="%s"' % escape(target.Name), 1)
        tag = tag.replace("<Link", '<Link sub="%s" shadow="%s.%s"' % (new, escape(nm, {'"': "&quot;"}), new), 1)
        put("ExternalGeo", gx.replace(a, b))
        put("ExternalGeometry", lx[:t.start()] + tag + lx[t.end():])
        sketch.touch()
        return _ext_name(sketch, gidx) == new
    except Exception as _fw_err:
        _fw_log("persistrefs.py:ext_rewrite", _fw_err)
        return False


def _other_number(shape, kind, now, right, t):
    """The names say another element than the history: FreeCAD told it from others of the same face by a running number, and
    counts these in another order now (the edges inside a Shell come out in an order of chance)."""
    if now == right:
        return False
    try:
        shape.getElement(now)
        t.read(kind)
        return t.sides(now) != t.sides(right)       # (also of a corner: the copies of a pattern have the same history there)
    except Exception:
        return True         # there is no such element any more


def _ext_ends(sketch, items, cache, rebuilt=None):
    """The sketch's outside edges on the ends of a boss or cut that calls its ends in another way now (endnames) go back to
    the end they were taken from, all in one go: two of them can change places. True when one did. The same for an edge whose
    name is right but for a number, when that number is another edge's now, and for one that was made one with another edge for a
    while (a cut whose side came to lie on the plate's side): FreeCAD goes on with either of them.
    rebuilt: this feature was made anew and the sketch not yet. FreeCAD may have found two edges on one element then, and would
    delete the second curve with its dimensions."""
    import io, re, zipfile
    from xml.sax.saxutils import escape
    if sketch.TypeId != "Sketcher::SketchObject" or not ext_guard_on() or not _pt().on():
        return False
    quote, new = {'"': "&quot;"}, {}
    try:
        at, _marked, names = _ext_at.get((sketch.Document.Name, sketch.Name), ({}, None, {}))
        if sum(len(subs) for _t, subs in sketch.ExternalGeometry) != sum(k >= 0 for k in names):
            return False            # other edges than the guard knows
        curves = _ext_curves(sketch)
        for (target, subs), nos in zip(items, _numbers(sketch, "ExternalGeometry", items)):
            if not _target_ok(target) or rebuilt not in (None, target):
                continue
            shape = target.Shape
            for n, sub in enumerate(subs):
                mk, short = (sketch.Document.Name, sketch.Name, "ExternalGeometry", target.Name, nos[n]), _short(sub)
                rec = _trail_rec(mk, cache) if mk in _was and (rebuilt or "?" not in sub) else None
                if rec is None or rec["k"] != short.rstrip("0123456789"):
                    continue
                if mk in _ext_undone and "?" not in sub and (_mapped(shape, short) or "").lstrip(";") == _ext_undone[mk]:
                    continue        # just what Undo gave back
                counted = _ends_read(_was[mk], rec, _trails(target, shape, cache), target, cache) is None
                if counted and not (rec.get("w") and rec.get("f") or rec["k"] == "Vertex" or rec.get("al") or rec.get("h")):
                    continue
                fol = _ext_same(sketch, mk, target, short, cache)
                if counted and fol and "?" not in sub and not _other_number(shape, rec["k"], short, fol, _trails(target, shape, cache)):
                    continue
                name = fol and _mapped(shape, fol)
                if not name:
                    continue
                name = name if name.startswith(";") else ";" + name
                ref = "%s.%s" % (target.Name, name)
                if fol != short or any(at.get(i) == nos[n] and now != ref for i, now in curves):
                    new[nos[n]] = short, fol, name, ref
        if not new:
            return False
        want = {i: new[at[i]][3] for i, _now in curves if at.get(i) in new}
        if len({row[3] for row in new.values()}) != len(new) or any(now in want.values() and i not in want for i, now in curves):
            return False            # that edge is another outside edge of this sketch already

        def text(prop):
            packed = zipfile.ZipFile(io.BytesIO(bytes(sketch.dumpPropertyContent(prop))))
            return packed.read("Persistence.xml").decode("utf-8")

        def put(prop, xml):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as packed:
                packed.writestr("Persistence.xml", xml)
            sketch.restorePropertyContent(prop, bytearray(out.getvalue()))

        xml = text("ExternalGeometry")
        tags = list(re.finditer(r"<Link\b[^>]*/>", xml))
        for k in sorted(new, reverse=True):
            _short_now, fol, name, _ref = new[k]
            tag = re.sub(r'\s(sub|shadow|shadowed)="[^"]*"', "", tags[k].group(0))
            tag = tag.replace("<Link", '<Link sub="%s" shadow="%s.%s"' % (fol, escape(name, quote), fol), 1)
            xml = xml[:tags[k].start()] + tag + xml[tags[k].end():]
        put("ExternalGeometry", xml)
        # in a rebuild FreeCAD calls the curves as their links by itself, else it is done here
        if any(now != want.get(i, now) for i, now in _ext_curves(sketch)):
            def called(curve):
                ref = want.get(int(re.search(r'\bid="(-?\d+)"', curve.group(0)).group(1)))
                return curve.group(0) if ref is None else \
                    re.sub(r'(\s[rR]ef=)"[^"]*"', lambda m: '%s"%s"' % (m.group(1), escape(ref, quote)), curve.group(0))
            put("ExternalGeo", re.sub(r"<Geometry\b.*?</Geometry>", called, text("ExternalGeo"), flags=re.S))
        sketch.touch()
        for short, fol, _name, _ref in new.values():
            moved.append((sketch.Document.Name, sketch.Label, "ExternalGeometry", short, fol, [], False))
            App.Console.PrintLog("FreeCAD: %s external edge %s -> %s (the same end of the feature)\n" % (sketch.Label, short, fol))
        return True
    except Exception as _fw_err:
        _fw_log("persistrefs.py:ext_ends", _fw_err)
        return False


def _ext_reattach(doc, cache):
    """(0.5.5) FreeCAD drops a sketch's external link outright when the copy's number no longer exists (a count went
    down) and keeps its geometry as missing. If the pick's pattern copy still exists (copy digits, SOLIDWORKS), the
    link is put back on that copy's edge and the missing geometry takes its new key (same id, constraints kept).
    The same for an edge on no copy that is still there by its history: FreeCAD names the sides of an outline another
    way as soon as it has six of them (a plate with a hole gets its second round corner), and loses the ones that also
    changed their length."""
    out = []
    import io, re, zipfile
    from xml.sax.saxutils import escape
    lost = _ext_lost(doc)
    for mk in [k for k in list(_extref) if k[0] == doc.Name] + list(lost):
        try:
            obj = doc.getObject(mk[1])
            target = doc.getObject(mk[3])
            if obj is None or target is None or obj.TypeId != "Sketcher::SketchObject" or (mk not in _cidx and mk not in lost):
                continue
            old, oshort = lost.get(mk) or _extref[mk]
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
            fol = _ext_same(obj, mk, target, oshort, cache) if mk in lost else \
                _copy_follow(mk, target.Shape, oshort, cache, target)
            if fol in (None, "gone"):
                continue            # gone: stays missing (FreeCAD shows it), as SOLIDWORKS
            if _ek().off_plane(obj, "%s.%s" % (target.Name, old), target.Shape.getElement(fol)):
                continue            # still there, but not where the sketch cuts it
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
            _ext_called(obj, target.Name, old, nm)
            if mk not in lost:
                _extref[mk] = (nm, fol)
            moved.append((doc.Name, obj.Label, "ExternalGeometry", oshort, fol, [], False))
            App.Console.PrintLog("FreeCAD: %s external edge %s put back on %s (%s)\n"
                                 % (obj.Label, oshort, fol, "its history" if mk in lost else "the same pattern copy"))
            out.append(obj)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:ext_reattach", _fw_err)
    return out


def _ext_curves(sketch):
    """[(id, "Feature.;name")] of the sketch's outside curves."""
    import Sketcher
    out = []
    for geo in list(sketch.ExternalGeo)[2:]:
        facade = Sketcher.ExternalGeometryFacade(geo)
        out.append((facade.Id, facade.Ref))
    return out


def _ext_missing(sketch):
    """The ids of the outside curves that FreeCAD has marked as missing."""
    import Sketcher
    facades = [Sketcher.ExternalGeometryFacade(geo) for geo in list(sketch.ExternalGeo)[2:]]
    return {facade.Id for facade in facades if facade.testFlag("Missing")}


def _ext_called(sketch, feature, old, new):
    """The curves of feature's element old are called new from now on (_ext_reattach, after the user's step was closed)."""
    for i, ref in _ext_curves(sketch):
        if ref == "%s.%s" % (feature, new):
            names = _ext_names.setdefault((sketch.Document.Name, sketch.Name, sketch.ID, i), [])
            names += [x for x in ("%s.%s" % (feature, old), ref) if x not in names]


def _ext_stands(doc, ref):
    """Whether the feature named in this reference of a curve has an element of just that name now."""
    name, _dot, mapped = ref.partition(".")
    target = doc.getObject(name)
    if target is None or not mapped or getattr(target, "Shape", None) is None or target.Shape.isNull():
        return False
    return mapped.lstrip(";") in {m.lstrip(";") for m in target.Shape.ElementMap}


def _ext_stepped(doc):
    """After Undo or Redo: a link that was put back later than the step it belongs to is as FreeCAD had it, its curve is not.
    The curve gets the name it had with that link, or the next rebuild makes a second one, and the dimensions stay on the first.
    Not when the curve stands on an edge of the shape and the link does not: then the link is the one of a later state
    (_ext_links_stepped)."""
    import io, re, zipfile
    from xml.sax.saxutils import escape, unescape
    quote = {'"': "&quot;"}
    for name in {k[1] for k in _ext_names if k[0] == doc.Name}:
        try:
            sketch = doc.getObject(name)
            known = {} if sketch is None else {k[3]: v for k, v in _ext_names.items() if k[:3] == (doc.Name, name, sketch.ID)}
            if not known:
                continue
            xml = zipfile.ZipFile(io.BytesIO(bytes(sketch.dumpPropertyContent("ExternalGeometry")))).read("Persistence.xml").decode("utf-8")
            links = {"%s.%s" % (o, x.rpartition(".")[0]) for o, x in
                     ((unescape(a), unescape(b, {"&quot;": '"'})) for a, b in re.findall(r'<Link obj="([^"]*)"[^>]*? shadow="([^"]*)"', xml))}
            curves = _ext_curves(sketch)
            refs = {ref for _i, ref in curves}
            back = {}
            for i, ref in curves:
                was = [x for x in known.get(i, ()) if x in links and x not in refs]
                if ref not in links and len(was) == 1 and (not _ext_stands(doc, ref) or _ext_stands(doc, was[0])):
                    back[ref] = was[0]
            if not back or len(set(back.values())) != len(back):
                continue
            xml = zipfile.ZipFile(io.BytesIO(bytes(sketch.dumpPropertyContent("ExternalGeo")))).read("Persistence.xml").decode("utf-8")
            for a, b in back.items():
                xml = xml.replace('"%s"' % escape(a, quote), '"%s"' % escape(b, quote))
            bio = io.BytesIO()
            with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as packed:
                packed.writestr("Persistence.xml", xml)
            touched = "Touched" in sketch.State
            sketch.restorePropertyContent("ExternalGeo", bytearray(bio.getvalue()))
            if not touched:
                sketch.purgeTouched()
        except Exception as _fw_err:
            _fw_log("persistrefs.py:ext_stepped", _fw_err)


def _ext_links_stepped(doc):
    """After Undo or Redo: FreeCAD gives a link its new name outside the step, so the link keeps it while the shape and the
    sketch's curve have the old one again. The next rebuild then took the edge with the link's old number, another one, as an
    outside edge too. The link gets the name of its curve. A curve that stands on an edge of the shape and has no link at all (the
    edge was lost in the state that was undone) gets one."""
    import io, re, zipfile
    from xml.sax.saxutils import escape, unescape
    quote, plain = {'"': "&quot;"}, {"&quot;": '"'}
    for sketch in doc.Objects:
        if sketch.TypeId != "Sketcher::SketchObject" or not sketch.ExternalGeometry:
            continue
        try:
            xml = zipfile.ZipFile(io.BytesIO(bytes(sketch.dumpPropertyContent("ExternalGeometry")))).read("Persistence.xml").decode("utf-8")
            tags = list(re.finditer(r'<Link obj="([^"]*)"[^>]*? shadow="([^"]*)"[^>]*/>', xml))
            links = [(unescape(t.group(1)), unescape(t.group(2), plain).rpartition(".")[0]) for t in tags]
            curves, missing = [], _ext_missing(sketch)
            for i, ref in _ext_curves(sketch):
                name, _dot, mapped = ref.partition(".")
                if mapped and i not in missing and (name, mapped) not in curves:
                    curves.append((name, mapped))
            here, new, more = {}, {}, []
            for name in {n for n, _mapped in set(links) ^ set(curves)}:
                target = doc.getObject(name)
                if target is None or target.Shape.isNull():
                    continue
                here[name] = {";" + m.lstrip(";"): short for m, short in target.Shape.ElementMap.items()}
                # a link whose name no curve has: not on this shape, or left with the name of another edge that is
                gone = [k for k, (n, mapped) in enumerate(links) if n == name and mapped and (n, mapped) not in curves]
                left = [m for n, m in curves if n == name and (n, m) not in links and m in here[name]]
                numbers = {k: re.search(r'\ssub="([^"]*)"', tags[k].group(0)).group(1) for k in gone}
                for k in list(gone):        # its number is still that of the state: the edge of this curve
                    m = next((m for m in left if here[name][m] == numbers[k]), None)
                    if m is not None:
                        new[k] = (here[name][m], m)
                        gone.remove(k)
                        left.remove(m)
                if len(gone) == len(left) or len(gone) < len(left) and not _marks(sketch):
                    new.update((k, (here[name][m], m)) for k, m in zip(gone, left))
                    more += [(name, here[name][m], m) for m in left[len(gone):]]
            if not new and not more:
                continue
            for k in sorted(new, reverse=True):
                short, mapped = new[k]
                tag = re.sub(r'\s(sub|shadow|shadowed)="[^"]*"', "", tags[k].group(0))
                tag = tag.replace("<Link", '<Link sub="%s" shadow="%s.%s"' % (short, escape(mapped, quote), short), 1)
                xml = xml[:tags[k].start()] + tag + xml[tags[k].end():]
            if more:
                xml = re.sub(r'<LinkSubList count="\d+"', '<LinkSubList count="%d"' % (len(tags) + len(more)), xml, count=1)
                xml = xml.replace("</LinkSubList>", "".join('<Link obj="%s" sub="%s" shadow="%s.%s"/>\n' % (
                    escape(name), short, escape(mapped, quote), short) for name, short, mapped in more) + "</LinkSubList>", 1)
            bio = io.BytesIO()
            with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as packed:
                packed.writestr("Persistence.xml", xml)
            touched = "Touched" in sketch.State
            sketch.restorePropertyContent("ExternalGeometry", bytearray(bio.getvalue()))
            if not touched:
                sketch.purgeTouched()
        except Exception as _fw_err:
            _fw_log("persistrefs.py:ext_links_stepped", _fw_err)


def _ext_note_undone(sketch):
    """After Undo or Redo the links are as FreeCAD had them in that state. What was learned since can be another element (a cut
    moved by just its own height: FreeCAD goes on with the equal corner on its other side): noted here, _ext_ends keeps to
    it. Not for the inner edges of a Shell, whose names FreeCAD deals out anew."""
    import io, re, zipfile
    from xml.sax.saxutils import unescape
    if not sketch.ExternalGeometry:
        return
    xml = zipfile.ZipFile(io.BytesIO(bytes(sketch.dumpPropertyContent("ExternalGeometry")))).read("Persistence.xml").decode("utf-8")
    names = {}
    for k, tag in enumerate(re.finditer(r"<Link\b[^>]*/>", xml)):
        name = re.search(r'\sshadow="([^"]*)"', tag.group(0))
        names[k] = unescape(name.group(1), {"&quot;": '"'}).rpartition(".")[0].lstrip(";") if name else ""
    for mk in [k for k in _was if k[:3] == (sketch.Document.Name, sketch.Name, "ExternalGeometry") and len(k) > 4]:
        _ext_undone.pop(mk, None)
        shape, _owner, short = _was[mk]
        learned, name = (_mapped(shape, short) or "").lstrip(";"), names.get(mk[4])
        if name and learned and name != learned and ";THK" not in name + learned:
            _ext_undone[mk] = name


def _ext_given_back(doc):
    """A sketch that lists an outside edge twice while another of its curves has no link: the second link goes to that curve's
    own edge, when the feature has an element of just the name the curve carries. FreeCAD leaves it like this when the edge was
    lost, the file saved and opened, and the edge comes back: the curve then stands still and nothing says so.
    Returns the sketches that changed."""
    import io, re, zipfile
    from xml.sax.saxutils import escape
    out = []
    for sketch in doc.findObjects("Sketcher::SketchObject"):
        try:
            flat = [(o.Name, _short(x)) for o, subs in sketch.ExternalGeometry for x in subs]
            spare = [k for k, x in enumerate(flat) if x in flat[:k]]
            if not spare or _marks(sketch):         # (an edge held lost here stays so)
                continue
            free = []
            for ref in dict.fromkeys(ref for _i, ref in _ext_curves(sketch) if ref):
                name, _dot, mapped = ref.partition(".")
                target = doc.getObject(name)
                at = target.Shape.ElementMap.get(mapped.lstrip(";")) if target is not None and mapped else None
                if at and (name, at) not in flat:
                    free.append((name, mapped, at))
            xml = zipfile.ZipFile(io.BytesIO(bytes(sketch.dumpPropertyContent("ExternalGeometry")))).read("Persistence.xml").decode("utf-8")
            tags = list(re.finditer(r'<Link obj="[^"]*"[^>]*/>', xml))
            if not free or len(tags) != len(flat):
                continue
            for k, (name, mapped, at) in reversed(list(zip(spare, free))):
                link = '<Link obj="%s" sub="%s" shadow="%s.%s"/>' % (escape(name), at, escape(mapped, {'"': "&quot;"}), at)
                xml = xml[:tags[k].start()] + link + xml[tags[k].end():]
            bio = io.BytesIO()
            with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as packed:
                packed.writestr("Persistence.xml", xml)
            sketch.restorePropertyContent("ExternalGeometry", bytearray(bio.getvalue()))
            sketch.touch()
            out.append(sketch)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:ext_given_back", _fw_err)
    return out


def _ext_once(doc):
    """An outside edge that a sketch lists twice is listed once. FreeCAD adds links of its own for curves whose names change
    in the same rebuild, next to the ones put back here. Only when each curve still has its link afterwards."""
    import io, re, zipfile
    for sketch in doc.Objects:
        if sketch.TypeId != "Sketcher::SketchObject" or not sketch.ExternalGeometry:
            continue
        try:
            flat = [(o.Name, _short(x)) for o, subs in sketch.ExternalGeometry for x in subs]
            if len(set(flat)) == len(flat):
                continue
            xml = zipfile.ZipFile(io.BytesIO(bytes(sketch.dumpPropertyContent("ExternalGeometry")))).read("Persistence.xml").decode("utf-8")
            tags = list(re.finditer(r'[ \t]*<Link obj="[^"]*"[^>]*/>\r?\n?', xml))
            curves = {ref for _i, ref in _ext_curves(sketch) if ref}
            if len(tags) != len(flat) or len(set(flat)) != len(curves):
                continue
            for k in range(len(flat) - 1, -1, -1):
                if flat[k] in flat[:k]:
                    xml = xml[:tags[k].start()] + xml[tags[k].end():]
            xml = re.sub(r'<LinkSubList count="\d+"', '<LinkSubList count="%d"' % len(set(flat)), xml, count=1)
            bio = io.BytesIO()
            with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as packed:
                packed.writestr("Persistence.xml", xml)
            touched = "Touched" in sketch.State
            sketch.restorePropertyContent("ExternalGeometry", bytearray(bio.getvalue()))
            if not touched:
                sketch.purgeTouched()
        except Exception as _fw_err:
            _fw_log("persistrefs.py:ext_once", _fw_err)


def _ext_lost(doc):
    """{memo key: (the name its curve is kept under, "Edge4" then)} of the outside edges without a link, on no pattern copy,
    whose history is known."""
    out = {}
    for mk in [k for k in set(_was) | set(_kept_trail) if k[0] == doc.Name and k[2] == "ExternalGeometry" and len(k) > 4]:
        if mk[4] >= 0 or mk in _cidx or not _pt().on():
            continue            # (a number under 0: _ext_moved)
        try:
            import Sketcher
            sketch = doc.getObject(mk[1])
            short = _ext_at.get(mk[:2], ({}, None, {}))[2].get(mk[4], ("", ""))[1]
            for geo in list(sketch.ExternalGeo)[2:] if sketch is not None else []:
                facade = Sketcher.ExternalGeometryFacade(geo)
                name, _dot, mapped = facade.Ref.partition(".")
                if facade.Id == -1 - mk[4] and name == mk[3] and mapped:
                    out[mk] = mapped, short
        except Exception as _fw_err:
            _fw_log("persistrefs.py:ext_lost", _fw_err)
    return out


def _ext_same(sketch, mk, target, short, cache):
    """The one edge or corner of target that has the history of the lost outside edge mk, else None."""
    if not _pt().on() or not _target_ok(target) or getattr(sketch, "Suppressed", False) or _upstream_suppressed(sketch):
        return None
    shape = target.Shape
    told = _told(mk, short, shape, _memo.get(mk), _norm(shape), cache, target, "one")
    return told[1][0] if told is not None and told[0] == "is" and len(told[1]) == 1 else None


def _numbers(obj, prop, items):
    """The numbers the picks of items (links()) go by in the memory. In ExternalGeometry it is the link's in the whole list,
    as in LOST_EXT and in the file: the links on one object need not stand together there."""
    if prop != "ExternalGeometry":
        return [range(len(subs)) for _t, subs in items]
    out, k = [], 0
    for target, subs in obj.ExternalGeometry:
        subs = subs if isinstance(subs, (list, tuple)) else (subs,)
        nos = [k + n for n, s in enumerate(subs) if s]
        k += len(subs)
        if nos and target is not None and hasattr(target, "Shape"):
            out.append(nos)
    return out


# (0.5.5) FreeCAD takes the link of a lost edge out of ExternalGeometry and the ones behind it move up; Undo puts it back.
# The curves stay in the sketch and keep their ids: they tell which link is which.
_ext_at = {}        # (doc, sketch) -> ({id of an outside curve: number of its link, -1 - id for a lost one}, LOST_EXT then,
#                     {number: (object, element) then})


def _ext_moved(sketch):
    """What is known of the sketch's outside edges, and the marks of the ones held lost, go along with their links.
    Returns {number before: number now}."""
    if not sketch.isDerivedFrom("Sketcher::SketchObject"):
        return {}
    me = (sketch.Document.Name, sketch.Name)
    if me not in _ext_at and len(sketch.ExternalGeo) < 3:
        return {}
    try:
        import Sketcher
        from .fwsketch import references
        now = {}
        for geo, owner in zip(list(sketch.ExternalGeo)[2:], references.owners(sketch)):
            i = Sketcher.ExternalGeometryFacade(geo).Id
            now[i] = -1 - i if owner.link is None else owner.link
        was, marks, names = _ext_at.get(me, ({}, None, {}))
        to = {}
        for i, k in was.items():
            if to.get(k, -1) < 0:       # (a face has several curves, and one of them can be lost)
                to[k] = now.get(i, -1 - i)
        if any(a != b for a, b in to.items()):
            _ext_renumber(sketch, me + ("ExternalGeometry",), to, marks)
        kept = {b: names[a] for a, b in to.items() if b < 0 and a in names}
        flat = [(o.Name, _short(x)) for o, subs in sketch.ExternalGeometry for x in subs]
        _ext_at[me] = now, _marks(sketch), {**kept, **dict(enumerate(flat))}
        return to
    except Exception as _fw_err:
        _fw_log("persistrefs.py:ext_moved", _fw_err)
        return {}


def _ext_renumber(sketch, me, to, marks):
    for d in (_memo, _sides, _draft_planes, _was, _kept_trail, _prior, _first_ends, _rims, _births, _copies, _copygone,
              _copytip, _ranks, _cidx, _extref, _grown_rec, _file_lost):
        rows = [(k, d.pop(k)) for k in [k for k in d if k[:3] == me and len(k) > 4]]
        d.update({k[:4] + (to[k[4]],): v for k, v in rows if k[4] in to})
    rows = [k for k in _doubt if k[:3] == me and len(k) > 4]
    _doubt.difference_update(rows)
    _doubt.update(k[:4] + (to[k[4]],) for k in rows if k[4] in to)
    lines = _marks(sketch)
    if lines and lines == marks:        # (else Undo has brought back the marks of that state)
        rows = [(to.get(int(k), -1), rest) for k, rest in (x.split("|", 1) for x in lines)]
        setattr(sketch, LOST_EXT, ["%d|%s" % row for row in rows if row[0] >= 0])


def _marks(sketch):
    return list(getattr(sketch, LOST_EXT, None) or [])


def _ext_edited(sketch):
    """The user took an outside edge more, or one less: only that one is new, the others are what they were. An edge held
    lost stays so, whatever else is taken."""
    me = (sketch.Document.Name, sketch.Name, "ExternalGeometry")
    had = _ext_at.get(me[:2], (None, None, {}))[2]
    to = _ext_moved(sketch)
    if not to:
        return False
    ids, _lines, now = _ext_at[me[:2]]
    # (after Undo another curve can get the id of the one taken back: the name says so)
    same = {b for a, b in to.items() if b < 0 or had.get(a) == now.get(b)}
    for d in (_memo, _sides, _draft_planes, _was, _kept_trail, _prior, _first_ends, _rims, _births, _copies, _copygone,
              _copytip, _ranks, _cidx, _extref, _grown_rec, _file_lost):
        for k in [k for k in d if k[:3] == me and len(k) > 4 and k[4] not in same]:
            del d[k]
    _doubt.difference_update([k for k in _doubt if k[:3] == me and len(k) > 4 and k[4] not in same])
    for d in (_seen, _box):
        for k in [k for k in d if k[:3] == me]:
            del d[k]
    _picked.pop(me, None)
    lines = [x for x in _marks(sketch) if int(x.split("|", 1)[0]) in same]
    if lines != _marks(sketch):
        setattr(sketch, LOST_EXT, lines)
    _ext_at[me[:2]] = ids, lines, now
    return True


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
        me = (obj.Document.Name, obj.Name)
        if me in _ext_at:
            _ext_at[me] = _ext_at[me][0], lines, _ext_at[me][2]
    except Exception as _fw_err:
        _fw_log("persistrefs.py:set_lost_ext", _fw_err)


def forget(obj, prop=None):
    """The user picked again (an edit, not a rebuild): what they picked now is the pick."""
    name = obj.Document.Name
    _forget_moves(name)
    if prop == "ExternalGeometry" and _ext_edited(obj):
        _stale.discard((name, obj.Name))
        _flag(obj, False)
        return
    if prop in (None, "ExternalGeometry"):
        _ext_at.pop((name, obj.Name), None)
    if prop in (None, "ExternalGeometry") and LOST_EXT in getattr(obj, "PropertiesList", []):
        try:
            setattr(obj, LOST_EXT, [])      # the externals were edited: indices and picks are the user's again
        except Exception as _fw_err:
            _fw_log("persistrefs.py:forget_ext", _fw_err)
    for d in (_memo, _seen, _picked, _box, _sides, _draft_planes, _was, _kept_trail, _prior, _first_ends):
        for k in [k for k in d if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
            del d[k]
    for k in [k for k in _doubt if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        _doubt.discard(k)
    for k in [k for k in _rims if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        del _rims[k]
    for k in [k for k in _births if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        del _births[k]
    for d in (_copies, _copygone, _cidx, _extref, _file_lost, _rival):
        for k in [k for k in d if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
            if d is _copygone:
                _lr().back(d[k][3], k[0])
                _unveto(k)
            del d[k]
    for k in [k for k in _gone_links if k[0] == name and k[1] == obj.Name and (prop is None or k[2] == prop)]:
        _gone_links.discard(k)
    _stale.discard((name, obj.Name))
    _flag(obj, False)


def renamed(obj, prop, names):
    """obj's picks in prop went from one step to another without a new pick ({old name: new name}; see
    picksteps.moves): what is known of them, and the ones held out (dressheld), go along."""
    me = (obj.Document.Name, obj.Name, prop)
    for d in (_memo, _seen, _box, _sides, _draft_planes, _was, _kept_trail, _prior, _first_ends, _rims, _births, _copies,
              _copygone, _copytip, _ranks, _cidx, _extref, _grown_rec):
        for k in [k for k in d if k[:3] == me and k[3] in names]:
            d[me + (names[k[3]],) + k[4:]] = d.pop(k)
    for d in (_doubt, _gone_links):
        for k in [k for k in d if k[:3] == me and k[3] in names]:
            d.discard(k)
            d.add(me + (names[k[3]],) + k[4:])
    if me in _picked:
        _picked[me] = [(names.get(t, t), subs) for t, subs in _picked[me]]
    if prop == "Base":
        from . import dressheld
        dressheld.renamed(obj, names)


def _put_between(obj, was):
    """A feature went in before obj (rolled back, a cut added), obj's BaseFeature was `was`. FreeCAD moves the picks of
    its own fillets and drafts on to the new feature; those of the features FreeWorks draws itself stayed on the part as
    it was before the cut: a Face Fillet found neither of its faces and did nothing, a Dome filled the cut again."""
    doc, now = obj.Document, obj.BaseFeature
    if now is None or was is None or now is was or doc.Transacting or doc.Restoring or doc.Recomputing \
            or not _own_kind(obj) or not obj.isDerivedFrom("PartDesign::Feature"):
        return
    helpers = _ps()._helpers(doc)
    if now.Name in helpers:
        return          # a hidden step of FreeWorks: the part is the same as before it
    front, below, steps = {was.Name, _ps()._front(was.Name, helpers)}, now.BaseFeature, 0
    while below is not None and below.Name not in front and steps < 10000:
        below, steps = getattr(below, "BaseFeature", None), steps + 1
    if below is None:
        return          # not put in between: another order, or a feature taken out
    for prop in obj.PropertiesList:
        if prop in SKIP_PROPS or not _link_prop(obj, prop):
            continue
        value = getattr(obj, prop)
        rows = [value] if isinstance(value, tuple) else list(value or [])
        new = []
        for target, subs in rows:
            subs = [subs] if isinstance(subs, str) else list(subs or [])
            picks = [x for x in subs if _short(x).lstrip("?").startswith(("Face", "Edge", "Vertex"))]
            new.append((now if target is not None and target.Name in front and picks and len(picks) == len(subs) else target, tuple(subs)))
        if all(a[0] is b[0] for a, b in zip(rows, new)):
            continue
        renamed(obj, prop, {name: now.Name for name in front})     # still the user's picks: what is known of them goes along
        _between.setdefault((doc.Name, obj.ID, prop), set()).add(now.Name)
        setattr(obj, prop, new[0] if isinstance(value, tuple) else new)


def _taken_out(gone):
    """gone is deleted, and it was put in before a feature of FreeWorks (_put_between). FreeCAD puts the picks of its own
    fillets back on the part below; those of a feature FreeWorks draws lost their link: a fillet without any edges.
    (Delete in the menu has put them back before: deletekeep.)"""
    doc = gone.Document
    if doc.Transacting or doc.Restoring or not any(k[0] == doc.Name and gone.Name in v for k, v in _between.items()):
        return
    from . import deletekeep
    for obj in {o.Name: o for o in gone.InList}.values():
        for prop in [k[2] for k, v in _between.items() if k[:2] == (doc.Name, obj.ID) and gone.Name in v]:
            value = getattr(obj, prop, None)
            rows = [value] if isinstance(value, tuple) else list(value or [])
            below = obj.BaseFeature if obj.BaseFeature is not gone else gone.BaseFeature
            if below is None or below is gone or not any(target is gone for target, _subs in rows):
                continue
            new, boxes = [], {}
            for target, subs in rows:
                subs = [subs] if isinstance(subs, str) else list(subs or [])
                if target is gone and not gone.Shape.isNull():      # (not made yet: the picks are still those of the part below)
                    subs = [x if x.startswith("?") else deletekeep._found(gone.Shape, _short(x), below.Shape, boxes) or "?" + _short(x)
                            for x in subs]
                new.append((below if target is gone else target, tuple(subs)))
            renamed(obj, prop, {gone.Name: below.Name})
            setattr(obj, prop, new[0] if isinstance(value, tuple) else new)


def is_gone(obj, prop):
    """A pick of obj's link prop is gone from the model by its history: nothing may take its place unseen."""
    name = obj.Document.Name
    return any(k[0] == name and k[1] == obj.Name and k[2] == prop for k in _gone_links)


def behind(obj, prop):
    """obj's link was not looked at yet since the part it picks on was made again: an element without a name can have
    another number now."""
    for k, (shape, _owner, _short_) in list(_was.items()):
        if k[:3] == (obj.Document.Name, obj.Name, prop):
            target = obj.Document.getObject(k[3])
            if target is not None and not target.Shape.isPartner(shape):
                return True
    return False


def still_right(obj, prop):
    """Every pick of obj's link prop is on the element it was picked on, by its history. When obj can't be made all the
    same, its picks are not the reason: looked for by place, they would only move to another edge where it can."""
    if not _pt().on():
        return False
    cache, found = {}, False
    try:
        for p, items in links(obj):
            for (target, subs), nos in zip(items, _numbers(obj, prop, items)) if p == prop else ():
                if not _built(target):
                    return False
                shape = target.Shape
                for n, sub in zip(nos, subs):
                    mk = (obj.Document.Name, obj.Name, prop, target.Name, n)
                    memo = _memo.get(mk)
                    if memo is None or "?" in sub or mk in _copygone or _on_array(mk, target, cache):
                        return False
                    a = (mk, sub, shape, memo, _norm(shape), cache, target, _grows(obj, prop))
                    told = _told(*a) or _told_copy(*a)
                    if not told or told[0] != "is" or _short(sub) not in told[1]:
                        return False
                    found = True
    except Exception as _fw_err:
        _fw_log("persistrefs.py:still_right", _fw_err)
        return False
    return found


def _keep_surviving_rim(removed):
    """Follow a single inherited circular edge as the Body bypasses an unrelated cut."""
    if removed.TypeId not in ("PartDesign::SubtractiveCylinder", "PartDesign::Pocket"):
        return
    doc = removed.Document
    if doc.Transacting or doc.Restoring or doc.Recomputing or doc.Name in _busy or doc.Name in _recomputing:
        return
    previous = removed.BaseFeature
    users = removed.InList
    if not previous or len(users) != 1 or users[0].TypeId != "PartDesign::FeaturePython":
        return
    feature = users[0]
    if feature.BaseFeature != previous or not feature.isValid() or not feature.Base:
        return
    source, subs = feature.Base
    if source != removed or len(subs) != 1 or getattr(feature, "FwNeedsRepick", False):
        return
    from . import multiradius, offsetchamfer, dressrepair
    if type(feature.Proxy) not in (multiradius.MultiRadiusFeature, offsetchamfer.OffsetChamferFeature):
        return
    if (doc.Name, feature.Name) in _stale:
        return
    if getattr(feature.Proxy, "_fw_stale", False) or getattr(feature.Proxy, "_fw_explicit", None):
        return
    body = feature.getParentGeoFeatureGroup()
    if not body or previous.getParentGeoFeatureGroup() != body or removed in body.Group:
        return
    name = subs[0]
    if not _re.fullmatch(r"Edge[1-9][0-9]*", name) or list(getattr(feature, "FwInnerRimEdges", ())) != [name]:
        return
    if not previous.isValid() or not removed.isValid() or "Touched" in previous.State:
        return
    old, new = removed.Shape, previous.Shape
    saved = dressrepair.stored(feature)
    if set(saved) != {name} or not dressrepair._same(saved[name], dressrepair.signature(old, name), 1):
        return
    # A matching number or even a coincident circle is insufficient without the inherited edge history.
    if int(name[4:]) > new.countElement("Edge"):
        return
    parent = new.getElementMappedName(name)
    selected = old.getElementMappedName(name)
    history = old.getElementHistory(selected) if selected else None
    if not parent or not history or abs(history[0]) != previous.ID or list(history[2]) != [parent]:
        return
    import Part
    edge = old.getElement(name)
    if not edge.isClosed() or not isinstance(edge.Curve, Part.Circle):
        return
    circle = edge.Curve
    matches = []
    for index, candidate in enumerate(new.Edges, 1):
        if candidate.Degenerated:       # the pole of a ball-shaped corner: no length and no curve
            continue
        curve = candidate.Curve
        if isinstance(curve, Part.Circle) and candidate.isClosed() and (curve.Center - circle.Center).Length < 1e-7 \
                and abs(curve.Radius - circle.Radius) < 1e-7 and abs(abs(curve.Axis.dot(circle.Axis)) - 1) < 1e-10:
            matches.append("Edge%d" % index)
    if matches == [name] and name in multiradius._inner_rims(new, [name], {}):
        feature.Base = (previous, [name])


class _Watch:
    def slotDeletedObject(self, obj):
        _ek().forget(obj.Document.Name, obj.Name)
        try:
            _keep_surviving_rim(obj)
        except Exception as err:
            _fw_log("persistrefs:keep_surviving_rim", err)
        try:
            if _between and _pt().on():
                _taken_out(obj)
        except Exception as err:
            _fw_log("persistrefs:taken_out", err)

    def slotActivateDocument(self, doc):
        # (0.5.5 reliable edits) FreeCAD makes a file's document active as the last step of opening it: the picks as
        # saved, before anything can change them. restorehook's timer comes later (a slow PC): a feature touched by
        # then looked as if it had been saved that way, and its picks were marked "select again".
        try:
            if doc.Name not in _learned and not doc.Restoring and doc.Objects and _pt().on():
                _restored(doc)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:activate", _fw_err)

    def slotBeforeChangeObject(self, obj, prop):
        if prop in ("ExternalGeometry", "ExternalGeo"):
            _ek().observe(_ek().before, obj)
        # the same for a file opened without being made active (a drawing's or an assembly's part)
        try:
            doc = obj.Document
            if doc.Name not in _learned and not doc.Restoring and _pt().on():
                _restored(doc)
            if prop == "BaseFeature":
                _base_was[(doc.Name, obj.Name)] = obj.BaseFeature
            elif prop == "Support" and _is_binder(obj):
                _fp().before(obj)
            elif prop == "Shape" and App.isRestoring() and getattr(obj, "BindMode", None) == "Frozen":
                _fp().lock(obj)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:before_change", _fw_err)

    def slotBeforeRecomputeDocument(self, doc):
        if doc.Name not in _busy:
            _forget_moves(doc.Name)
        if doc.Name not in _learned and not doc.Restoring:
            _restored(doc)          # the first rebuild after opening: the picks as saved first
        _fp().settle(doc, rebuilding=True)
        _recomputing.add(doc.Name)

    def slotRecomputedObject(self, obj):
        try:
            if not obj.isDerivedFrom("Part::Feature"):
                return
            for sketch in {o for o in obj.InList if o.TypeId == "Sketcher::SketchObject"}:
                items = next((x for p, x in links(sketch) if p == "ExternalGeometry"), None)
                if items and any(t is obj for t, _subs in items):
                    _ext_ends(sketch, items, {}, obj)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:recomputed_object", _fw_err)

    def slotChangedObject(self, obj, prop):
        try:
            doc = obj.Document.Name
        except Exception:
            return
        if prop in ("ExternalGeometry", "ExternalGeo"):
            _ek().observe(_ek().changed, obj)
        if prop == "BaseFeature":
            try:
                was = _base_was.pop((doc, obj.Name), None)
                if was is not None and doc not in _recomputing and doc not in _busy and _pt().on():
                    _put_between(obj, was)
            except Exception as _fw_err:
                _fw_log("persistrefs.py:put_between", _fw_err)
        if doc in _recomputing or doc in _busy or prop in SKIP_PROPS:
            return
        try:
            if obj.Document.Recomputing:
                # (F12) FreeCAD re-binding a pick's name while it rebuilds, not the user picking again.
                # FreeCAD 1.1.4 never tells Python observers a rebuild starts, so _recomputing stays empty
                # there and this change used to wipe what the pick was (a gone split piece then followed
                # its sibling silently).
                return
            if prop == "Support" and _is_binder(obj):
                from . import lostbind
                if lostbind.elsewhere(obj):
                    return      # (0.5.5) the same, while the other file that is copied from rebuilds
        except Exception as _fw_err:
            _fw_log("persistrefs.py:recomputing", _fw_err)
        try:
            if obj.Document.Transacting:
                _ps().changed(obj, prop)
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
            if prop == "Suppressed" and not obj.Suppressed and step_on():
                _ps().back(obj.Document)        # a feature comes back: so do the picks of before
                return
            if not _link_prop(obj, prop):
                return
            moves = _ps().moves(obj, prop)
            if moves:
                renamed(obj, prop, moves)
            now = [(t.Name, [_short(x) for x in subs]) for t, subs in dict(links(obj)).get(prop, [])]
            had = _picked.get((doc, obj.Name, prop))
            anew = had is not None and had == now and _ps().picked_same_number(obj, prop)
            if had is not None and had == now and not anew:
                return          # FreeCAD only re-marked a name (?Edge35): the same picks
            if not anew and had is not None and [x for _t, x in had] == [x for _t, x in now] and \
                    getattr(obj, "BaseFeature", None) is not None and \
                    [t for t, _x in now] == [obj.BaseFeature.Name] * len(now):
                # a feature went in before this one (rolled back, a cut added): FreeCAD moved the
                # picks onto the new base under the same names. They are still the user's picks:
                # keep what they were, so check() finds them on the new base.
                _picked[(doc, obj.Name, prop)] = now
                return
            forget(obj, prop)
            _ps().picked(obj, prop)
            from . import picksgeo
            picksgeo.picked_anew(obj, prop)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:478", _fw_err)

    def slotRecomputedDocument(self, doc):
        _recomputing.discard(doc.Name)
        if doc.Name in _busy:
            return
        if step_on():
            _ps().rebuilt(doc)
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

    def slotStartSaveDocument(self, doc, *_):
        # (0.5.5 reliable edits) features behind a failed one are saved as not rebuilt: what their picks are goes into
        # the file, or they could not be told from others when the part is repaired after it was opened
        try:
            if doc.Name in _busy or doc.Name not in _learned or not _pt().on():
                return
            cache = {}
            # an edge picked in full, now one piece of it; an element made one with others since it was picked
            whole = set(k[1] for d in (_first_ends, _prior) for k in d if k[0] == doc.Name)
            whole |= set(k[1] for k, rec in _kept_trail.items() if k[0] == doc.Name and rec.get("h"))
            for obj in _owners(doc):
                if LOST_PICKS in obj.PropertiesList or obj.Name in whole or _fp().far(obj) \
                        or any(_behind(items) for _prop, items in links(obj)):
                    _save_lost(obj, cache)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:start_save", _fw_err)

    def slotOpenTransaction(self, doc, *_):
        try:
            _failed_at_open[doc.Name] = _failed_names(doc) if step_on() else None
            _ps().edited(doc)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:open_transaction", _fw_err)

    def slotAbortTransaction(self, doc, *_):
        self._step(doc, True)

    def slotUndoDocument(self, doc, *_):
        self._step(doc, False)

    def slotRedoDocument(self, doc, *_):
        self._step(doc, False)

    def _step(self, doc, cancelled):
        if doc.Name not in _busy:
            _forget_moves(doc.Name)
        try:
            if not step_on() or doc.Name in _busy:
                return
            if cancelled and _failed_at_open.get(doc.Name) is None:
                return
            _busy.add(doc.Name)
            try:
                # now, before anything rebuilds: the shapes that tell which state this is are still the old ones
                for obj in _ps().restore(doc, not cancelled):
                    obj.touch()
                _ext_stepped(doc)
                _ext_links_stepped(doc)
                for sketch in doc.findObjects("Sketcher::SketchObject"):    # the links may stand in another order now
                    _ext_moved(sketch)
                    _ext_note_undone(sketch)
                _ek().observe(_ek().settled, doc)
            finally:
                _busy.discard(doc.Name)
            from PySide import QtCore
            if doc.Name not in _steps:
                _steps.add(doc.Name)
                QtCore.QTimer.singleShot(0, lambda name=doc.Name: _after_step(name))
        except Exception as _fw_err:
            _fw_log("persistrefs.py:step", _fw_err)

    def slotDeletedDocument(self, doc):
        name = doc.Name
        _failed_at_open.pop(name, None)
        _forget_moves(name)
        _steps.discard(name)
        _lost_now.pop(name, None)
        _ps().forget_doc(name)
        _pn().forget_doc(name)
        _fp().closed(doc)
        _en().forget(name)
        _ek().forget(name)
        for d in (_memo, _seen, _picked, _box, _sides, _draft_planes, _was, _kept_trail, _prior, _first_ends, _between):
            for k in [k for k in d if k[0] == name]:
                del d[k]
        for k in [k for k in _rims if k[0] == name]:
            del _rims[k]
        for k in [k for k in _births if k[0] == name]:
            del _births[k]
        for d in (_stale, _gone_links, _doubt):
            for k in [k for k in d if k[0] == name]:
                d.discard(k)
        for d in (_copies, _copygone, _copytip, _cidx, _extref, _grown_rec, _piece_shape, _grow_src, _ranks,
                  _edge_src, _file_lost, _ext_at, _ext_names, _ext_undone, _opened, _rival):    # (F12 r2) a later document may get the same name; (r5, review N1) r4's dicts too
            for k in [k for k in d if k[0] == name]:
                del d[k]
        try:
            _lr().forget_doc(name)
        except Exception as _fw_err:
            _fw_log("persistrefs.py:forget_doc", _fw_err)
        _recomputing.discard(name)
        _learned.discard(name)
        _as_saved.pop(name, None)
        _queued.discard(name)


_failed_at_open = {}    # (0.5.5 reliable edits) document -> its failed features when the running command began
_steps = set()          # documents with a pass queued after Undo, Redo or Cancel


def step_on():
    """Switch Mod/FreeWorks RebuildAfterUndo (default on): after Undo, Redo or a cancelled command the picks are
    looked at again, and a feature FreeCAD still calls failed is rebuilt. FreeCAD puts the values and shapes back but
    not the failed mark, so a cancelled change left errors on a good part, and a repaired pick stayed as it was."""
    try:
        return App.ParamGet(_FW_PARAMS).GetBool("RebuildAfterUndo", True)
    except Exception:
        return True


def _failed_names(doc):
    out = set()
    for o in doc.Objects:
        try:
            if "Invalid" in o.State:
                out.add(o.Name)
        except Exception:
            continue
    return out


def _lost_edge_marks(doc):
    """Sketches not rebuilt since the step, with a model edge FreeCAD marks as lost: the edge is back, the mark is not."""
    out = set()
    try:
        from . import rebuilderrors
        for o in doc.Objects:
            if o.TypeId == "Sketcher::SketchObject" and "Touched" in o.State and rebuilderrors._dangling_ids(o):
                out.add(o.Name)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:lost_edge_marks", _fw_err)
    return out


def _after_step(name):
    _steps.discard(name)
    try:
        doc = App.getDocument(name)
    except Exception:
        return
    try:
        if doc.Recomputing or doc.Transacting or doc.Name in _busy or App.getActiveTransaction():
            return              # another command is running already: its rebuild looks at the picks
        try:
            import FreeCADGui as Gui
            gdoc = Gui.getDocument(name) if App.GuiUp else None
            if gdoc is not None and gdoc.getInEdit() is not None:
                return
        except Exception as _fw_err:
            _fw_log("persistrefs.py:after_step_edit", _fw_err)
        failed = _failed_names(doc) | _lost_edge_marks(doc)
        if failed:
            for n in failed:
                doc.getObject(n).touch()
            doc.recompute()     # its end queues the usual pass
        else:
            after_rebuild(doc)
    except Exception as _fw_err:
        _fw_log("persistrefs.py:after_step", _fw_err)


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
    _fp().follow(doc)


def _restored(doc):
    if doc.Name in _learned:
        return
    _learned.add(doc.Name)
    try:
        _as_saved[doc.Name] = set(o.Name for o in doc.Objects if "Touched" in o.State or "Invalid" in o.State) \
            if doc.FileName else set()      # a new part: nothing was saved
        _ek().observe(_ek().settled, doc)
        _fp().take(doc)
        learn(doc, saved=True)
        if step_on():
            _ps().record(doc)
        _fp().opened(doc)
        _fp().wake(doc)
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
        if r[0] is None or _only_number(r[0]):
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
