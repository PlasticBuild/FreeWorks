# SPDX-License-Identifier: LGPL-2.1-or-later
"""drawcopyrefs for FreeWorks' own patterns: Sketch, Table and Curve Driven, Fill, and the Linear and Circular Pattern with
the options FreeCAD's own do not have; and for FreeCAD's own ones that cut a part with several bodies.

Their copies have no history names. But it is known what was copied, and where to (patterns.places). So an element is on
the copy whose material it lies on, and it is told from the others there by the faces of that material and its place."""
import FreeCAD as App
import Part

NEAR = 1e-5
MARK = "@own"           # first in a record of this module
SEED = "seed"


# --------------------------------------------------------------------------- the patterns, what they copy and where to
def _patterns(owner, cache):
    """[(pattern, the matrix from owner's shape to the pattern's coordinates)], the newest first."""
    from . import patterns, persistrefs, threadcopies
    key = "own patterns", owner.Document.Name, owner.Name
    if key not in cache:
        kinds, out = {spec.internal for spec in patterns.ALL} - {patterns.MIRROR.internal}, []
        inner, matrix = persistrefs._unwrap(owner)
        matrix = matrix or App.Matrix()
        f = inner
        if inner is not None and inner.TypeId == "PartDesign::Body":
            f, matrix = inner.Tip, inner.Placement.inverse().toMatrix().multiply(matrix)
        while f is not None:
            if (getattr(f, "SWStyleKind", "") in kinds or f.TypeId in threadcopies.STOCK) and \
                    not getattr(f, "Suppressed", False):
                out.append((f, matrix))
            f = getattr(f, "BaseFeature", None)
        cache[key] = out
    return cache[key]


def _stock_places(f):
    """{copy: where it is (a matrix)} of one of FreeCAD's own patterns. The copies of a MultiTransform are named by the copy of
    each of its steps."""
    from . import refpattern
    if f.TypeId == "PartDesign::MultiTransform":
        every = [("", App.Matrix())]
        for step in f.Transformations:
            every = [("%s %s" % (done, name), m.multiply(was)) for name, m in _stock_steps(step, refpattern)
                     for done, was in every]
    else:
        every = _stock_steps(f, refpattern)
    if "SuppressedPositions" in f.PropertiesList:
        off = {"%d,%d" % (i + 1, j + 1) for i, j in f.SuppressedPositions}
    else:
        off = {name for i, (name, _m) in enumerate(every) if i in f.SuppressedIndices}
    return {name: m for name, m in every[1:] if name not in off}


def _stock_steps(f, refpattern):
    """[(copy, matrix)], the original first, in FreeCAD's order: the second direction's copies follow each other."""
    made = [(name, m if isinstance(m, App.Matrix) else m.toMatrix()) for name, m in refpattern.moves(f)[1]]
    if not made and f.TypeId == "PartDesign::Scaled":
        raise ValueError("copies of other sizes")
    return [("-", App.Matrix())] + made


def _stock_shapes(f):
    from . import threadcopies
    if threadcopies._whole(f):
        return [f.BaseFeature.Shape]
    shapes, nested = threadcopies._tools(f)
    if nested or not shapes:
        raise ValueError("a pattern of a pattern")
    return shapes


class _Copies:
    """What pattern f copies (faces) and its copies ({name: placement}, the seed too)."""

    def __init__(self, f):
        from . import patterns as P
        self.numbered = False
        if not getattr(f, "SWStyleKind", ""):
            self.at = _stock_places(f)
            self.total = len(self.at)
            self.at[SEED] = App.Matrix()
            self._take(_stock_shapes(f))
            return
        base = f.BaseFeature.Shape
        seeds = P._seeds(f, base)
        shapes = [s for s, _cut in seeds] + P._bodies(f, base)
        places = dict(P.places(f))
        if not shapes:
            shapes = _own_seed(f, places)
        self._take(shapes)
        self.names = {key: "%d,%d" % key for key in places}
        self.total = len(places) + len(P.parse_skip(getattr(f, "Skip", "") or ""))
        if f.SWStyleKind == P.SKETCH_DRIVEN.internal and places:
            self.names = _points(f, P, seeds, base)             # by its point: deleting one renumbers those after it
        self.at = {self.names[key]: place for key, place in places.items()}
        self.at[SEED] = App.Placement()
        # a table row or a hole of a fill has no name of its own: by its number while there are as many, else by its place
        self.numbered = f.SWStyleKind in (P.TABLE_DRIVEN.internal, P.FILL.internal)

    def _take(self, shapes):
        self.faces = [face for s in shapes for face in s.Faces]
        self.box = App.BoundBox()
        for s in shapes:
            self.box.add(s.BoundBox)
        self.box.enlarge(NEAR)
        self.middle = App.Vector()
        for face in self.faces:
            self.middle += face.CenterOfMass * (1.0 / len(self.faces))


def _own_seed(f, places):
    """[the hole a Fill Pattern makes itself, where its copies are counted from]: every copy stands on one of its holes."""
    holes = f.AddSubShape.Solids

    def spot(p):
        return round(p.x, 4) + 0.0, round(p.y, 4) + 0.0, round(p.z, 4) + 0.0
    there = {spot(h.CenterOfMass) for h in holes}
    for place in [App.Placement()] + list(places.values()):
        middle = place.inverse().multVec(holes[0].CenterOfMass)
        if all(spot(p.multVec(middle)) in there for p in places.values()):
            seed = holes[0].copy()
            seed.Placement = place.inverse().multiply(seed.Placement)
            return [seed]
    return []


def _points(f, P, seeds, base):
    """{(number, 1): name} of a Sketch Driven Pattern's copies, numbered as patterns._sketch_driven does."""
    sketch, where = f.Sketch, P._placed(f, f.Sketch)
    points = P._sketch_points(sketch, where)
    ids = [g.Id for g in sketch.GeometryFacadeList
           if isinstance(g.Geometry, (Part.Point, Part.Circle, Part.ArcOfCircle)) and not g.Construction]
    origin = P._reference(f, seeds, points[0], base)
    normal = where.Rotation.multVec(App.Vector(0, 0, 1))
    moved = [i for i, p in zip(ids, points) if ((p - origin) - normal * (p - origin).dot(normal)).Length > 1e-7]
    return {(number, 1): "point %d" % i for number, i in enumerate(moved, start=2)}


def _copies(f, cache):
    """None while the pattern can't be worked out: a pick is missing."""
    key = "own copies", f.Document.Name, f.Name
    if key not in cache:
        try:
            cache[key] = _Copies(f)
        except Exception as error:
            App.Console.PrintLog("FreeWorks: drawcopyplaces: %s: %r\n" % (f.Name, error))
            cache[key] = None
    return cache[key]


# --------------------------------------------------------------------------- elements
def _spots(el, matrix):
    """(what it is, points on it, the point it is told by) in the pattern's coordinates."""
    if el.ShapeType == "Vertex":
        kind, points, mid = "Vertex", [], el.Point
    elif el.ShapeType == "Edge":
        a, b = el.ParameterRange
        kind, points, mid = type(el.Curve).__name__, [el.valueAt(a), el.valueAt(a + (b - a) / 3)], el.valueAt((a + b) / 2)
        if kind == "Circle" and el.isClosed():
            points, mid = points + [mid], el.Curve.Center
            return kind, [matrix.multVec(p) for p in points], matrix.multVec(mid)
    else:
        a, b, c, d = el.ParameterRange
        kind, points, mid = type(el.Surface).__name__, [w.Point for w in el.Vertexes], el.valueAt((a + b) / 2, (c + d) / 2)
    return kind, [matrix.multVec(p) for p in points + [mid]], matrix.multVec(mid)


def _on(copies, points, place):
    """The numbers of the copied faces that all of points lie on, on the copy at place."""
    back = place.inverse()
    points = [back.multVec(p) for p in points]
    if not all(copies.box.isInside(p) for p in points):
        return []
    dots = [Part.Vertex(p) for p in points]
    return [i for i, face in enumerate(copies.faces) if all(face.distToShape(dot)[0] < NEAR for dot in dots)]


def identity(owner, name, cache):
    """(record, what it is on its copy) of the model's element name, or None when it is on none or it can't be told."""
    from . import drawcopyrefs
    original = None
    for f, matrix in _patterns(owner, cache):
        if not getattr(f, "SWStyleKind", "") and drawcopyrefs.names_tell(f, cache):
            continue
        copies = _copies(f, cache)
        if copies is None:
            continue
        kind, points, mid = _spots(owner.Shape.getElement(name), matrix)
        hits = [(copy, on) for copy, on in ((c, _on(copies, points, p)) for c, p in copies.at.items()) if on]
        if len(hits) == 1:
            copy, on = hits[0]
            place = copies.at[copy]
            got = [MARK, f.Name, copy, copies.total, list(place.multVec(App.Vector()))], \
                {"kind": kind, "on": on, "faces": len(copies.faces), "at": list(place.inverse().multVec(mid)), "was": list(mid),
                 "middle": list(copies.middle)}
            if copy != SEED:
                return got
            original = original or got          # what this one copies can be another pattern's copy
    return original


def _now(copies, rec):
    """The name of the copy rec is about, or None."""
    _mark, _f, copy, total, move = rec
    if not copies.numbered or copy == SEED or total == copies.total:
        return copy if copy in copies.at else None
    there = [c for c, p in copies.at.items() if c != SEED and (p.Base - App.Vector(*move)).Length < NEAR]
    return there[0] if len(there) == 1 else None


def names(rec, inside, kind, owner, cache):
    """The names in owner's shape of the element that rec and inside (see identity) describe; "gone" when its copy is no
    longer made, or is elsewhere without it; None when it can't be told."""
    found = next(((f, m) for f, m in _patterns(owner, cache) if f.Name == rec[1]), None)
    if found is None:
        return None if rec[2] == SEED else "gone"       # what a pattern copied stays without it
    copies, matrix = _copies(found[0], cache), found[1]
    if copies is None:
        return None
    copy = _now(copies, rec)
    if copy is None:
        return "gone"
    place, at = copies.at[copy], App.Vector(*inside["at"])
    spots = []                                  # (where on its copy, name)
    shape = owner.Shape
    for i, el in enumerate({"Vertex": shape.Vertexes, "Edge": shape.Edges, "Face": shape.Faces}[kind], 1):
        try:
            what, points, mid = _spots(el, matrix)
        except Exception:
            continue                            # an edge without a curve (a cone's tip)
        if what == inside["kind"] and _on(copies, points, place) == inside["on"]:
            spots.append((place.inverse().multVec(mid), "%s%d" % (kind, i)))
    hits = sorted(((p - at).Length, n) for p, n in spots)
    if hits and hits[0][0] > NEAR and "middle" in inside:           # what is copied was moved: the element went with it
        moved = at + copies.middle - App.Vector(*inside["middle"])
        hits = [(0.0, n) for p, n in spots if (p - moved).Length < NEAR] or hits
    if hits and hits[0][0] > NEAR and (len(copies.faces) != inside["faces"] or len(hits) > 1 and hits[1][0] < 2 * hits[0][0]):
        hits = []                               # its size changed, and it is no longer clear which it was
    if not hits:
        return None if (place.multVec(at) - App.Vector(*inside["was"])).Length < NEAR else "gone"
    return [n for far, n in hits if far < hits[0][0] + NEAR]
