# SPDX-License-Identifier: LGPL-2.1-or-later
"""Tie sketches to the model edges SOLIDWORKS relates them to.

The file names such an edge by its faces, and names the sketch entity and the relation between the two
(sldtree/outside_edges.py). The edge is looked up on the body as it was before the sketch's feature
(fwedges.decode). The relation is made only when it already holds with the geometry as it is, so nothing moves
on opening, and afterwards the sketch follows the edge. Anything that does not come out exactly, or that the
sketch solver does not take, is left as it was.
Param Mod/FreeWorks/SolidWorksFiles EdgeTies (default on), env FW_EDGE_TIES=0 turns it off.
"""
import os

import FreeCAD as App
import Part
import Sketcher

from . import fwedges

NEAR = 1e-6


def enabled():
    env = os.environ.get("FW_EDGE_TIES")
    if env is not None:
        return env == "1"
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool("EdgeTies", True)


def _users(sketch):
    return [o for o in sketch.InList if o.isDerivedFrom("PartDesign::ProfileBased")
            and getattr(o, "BaseFeature", None) is not None and o.Profile and o.Profile[0] is sketch]


def _at(point, xy):
    return abs(point.x - xy[0]) < NEAR and abs(point.y - xy[1]) < NEAR


def _point(sketch, xy):
    """(geometry number, position) of the sketch point at xy: an end first, else a centre."""
    for positions in (("StartPoint", 1), ("EndPoint", 2)), (("Center", 3),):
        for i, g in enumerate(sketch.Geometry):
            for name, pos in positions:
                if hasattr(g, name) and _at(getattr(g, name), xy):
                    return i, pos
    for i, g in enumerate(sketch.Geometry):
        if g.TypeId == "Part::GeomPoint" and _at(App.Vector(g.X, g.Y, 0), xy):
            return i, 1
    return None


def _curve(sketch, drawn):
    """The number of the line, circle or arc of the sketch that drawn = (kind, points) means, or None."""
    kind, points = drawn
    found = []
    for i, g in enumerate(sketch.Geometry):
        if kind == "line":
            if g.TypeId == "Part::GeomLineSegment" and (
                    _at(g.StartPoint, points[0]) and _at(g.EndPoint, points[1])
                    or _at(g.StartPoint, points[1]) and _at(g.EndPoint, points[0])):
                found.append(i)
        elif g.TypeId in ("Part::GeomCircle", "Part::GeomArcOfCircle") and (
                any(_at(g.Center, p) for p in points)       # its centre, or two points on it
                or all(abs(((p[0] - g.Center.x) ** 2 + (p[1] - g.Center.y) ** 2) ** 0.5 - g.Radius) < NEAR for p in points)):
            ends = [getattr(g, n) for n in ("StartPoint", "EndPoint") if g.TypeId == "Part::GeomArcOfCircle"]
            if all(any(_at(e, p) for p in points) for e in ends):
                found.append(i)
    return found[0] if len(found) == 1 else None


def _outer(sketch, base, name, made):
    """(geometry id, geometry) of the external reference to base's edge name."""
    if name not in made:
        sketch.addExternal(base.Name, name)
        made[name] = -len(sketch.ExternalGeo)
    return made[name], sketch.ExternalGeo[-made[name] - 1]


def _off_line(outer, point):
    """How far point is from the unbounded curve of the external geometry, in the sketch plane."""
    if outer.TypeId == "Part::GeomLineSegment":
        a, b = outer.StartPoint, outer.EndPoint
        length = (b - a).Length
        return abs((point.x - a.x) * (b.y - a.y) - (point.y - a.y) * (b.x - a.x)) / length if length > NEAR else 1e9
    if hasattr(outer, "Radius"):
        return abs(((point.x - outer.Center.x) ** 2 + (point.y - outer.Center.y) ** 2) ** 0.5 - outer.Radius)
    return 1e9


def _touches(g, outer):
    """Whether the circle of g is tangent to the outside edge now. If not, the solver would pull the sketch there, and it
    stays there when the tie is refused after that."""
    if outer.TypeId == "Part::GeomLineSegment":
        return abs(_off_line(outer, g.Center) - g.Radius) < NEAR
    if hasattr(outer, "Radius"):
        apart = ((g.Center.x - outer.Center.x) ** 2 + (g.Center.y - outer.Center.y) ** 2) ** 0.5
        return apart > NEAR and min(abs(apart - g.Radius - outer.Radius), abs(apart - abs(g.Radius - outer.Radius))) < NEAR
    return False


def _constraints(sketch, relation, ext, outer):
    """The constraints that say this relation, or [] when it does not hold as the sketch is."""
    number, drawn = relation["type"], relation["drawn"]
    line = outer.TypeId == "Part::GeomLineSegment"
    ring = outer.TypeId in ("Part::GeomCircle", "Part::GeomArcOfCircle")
    C = Sketcher.Constraint
    if drawn[0] == "point":
        hit = _point(sketch, drawn[1])
        if not hit:
            return []
        i, pos = hit
        g = sketch.Geometry[i]
        where = g.Center if pos == 3 else (g.StartPoint if pos == 1 else g.EndPoint) if hasattr(g, "StartPoint") else App.Vector(g.X, g.Y, 0)
        if number == 9 and _off_line(outer, where) < NEAR:
            return [C("PointOnObject", i, pos, ext)]
        if number == 12 and line and _at((outer.StartPoint + outer.EndPoint) * 0.5, (where.x, where.y)):
            return [C("Symmetric", ext, 1, ext, 2, i, pos)]
        return []
    i = _curve(sketch, drawn)
    if i is None:
        return []
    g = sketch.Geometry[i]
    if drawn[0] == "line" and line:
        ends = (g.StartPoint, g.EndPoint)
        if number == 32:
            if _at(outer.StartPoint, (ends[0].x, ends[0].y)) and _at(outer.EndPoint, (ends[1].x, ends[1].y)):
                return [C("Coincident", i, 1, ext, 1), C("Coincident", i, 2, ext, 2)]
            if _at(outer.StartPoint, (ends[1].x, ends[1].y)) and _at(outer.EndPoint, (ends[0].x, ends[0].y)):
                return [C("Coincident", i, 1, ext, 2), C("Coincident", i, 2, ext, 1)]
        if number in (27, 32) and max(_off_line(outer, p) for p in ends) < NEAR:
            return [C("PointOnObject", i, 1, ext), C("PointOnObject", i, 2, ext)]
        if number == 7:
            a, b = ends[1] - ends[0], outer.EndPoint - outer.StartPoint
            if a.cross(b).Length < NEAR * a.Length * b.Length:
                return [C("Parallel", i, ext)]
        return []
    if drawn[0] == "arc" and ring:
        centred = _at(g.Center, (outer.Center.x, outer.Center.y))
        same = abs(g.Radius - outer.Radius) < NEAR
        if number in (28, 32) and centred and same:
            return [C("Coincident", i, 3, ext, 3), C("Equal", i, ext)]
        if number == 10 and centred:
            return [C("Coincident", i, 3, ext, 3)]
    if drawn[0] == "arc" and number == 6 and _touches(g, outer):
        return [C("Tangent", i, ext)]
    return []


def _geometry(sketch):
    return [(g.TypeId, [round(c, 7) for p in ("StartPoint", "EndPoint", "Center") if hasattr(g, p)
                        for c in getattr(g, p)[:2]] + ([round(g.Radius, 7)] if hasattr(g, "Radius") else []))
            for g in sketch.Geometry]


def _twice(sketch):
    return bool(sketch.RedundantConstraints or sketch.PartiallyRedundantConstraints)


def _fine(sketch, before):
    if sketch.solve() != 0 or sketch.ConflictingConstraints or sketch.MalformedConstraints:
        return False
    return _geometry(sketch) == before


_MAKER = [None]     # the rebuilder of the part being tied, and all face names of the file


class _At:
    """The rebuilder as it was with this shape as its tip, for named_faces.find."""

    def __init__(self, rebuilder, shape):
        self.__dict__.update(_rebuilder=rebuilder, _shape=shape)

    def __getattr__(self, name):
        return getattr(self._rebuilder, name)

    def tip_shape(self):
        return self._shape


def _faces_by_maker(shape):
    """A function for fwedges.decode: the faces a name means by the feature that made them, or None."""
    rebuilder = _MAKER[0][0] if _MAKER[0] else None
    if rebuilder is None or not rebuilder.tree.get("named_faces"):
        return None
    from . import named_faces
    at = _At(rebuilder, shape)

    def made(name):
        try:
            return named_faces.find(at, name)
        except Exception as error:
            App.Console.PrintLog("edge tie: face not found by its maker: %s\n" % error)
            return set()
    return made


def _shorten(sketch, count):
    while sketch.ConstraintCount > count:
        sketch.delConstraint(sketch.ConstraintCount - 1)


def _add(sketch, new):
    """Add new; what the sketch says already is not said twice: then a new one goes, never one the sketch had,
    whichever of the two the solver names. True when all of new is there."""
    count = sketch.ConstraintCount
    for constraint in new:
        sketch.addConstraint(constraint)
    sketch.solve()
    while sketch.ConstraintCount > count and _twice(sketch):
        sketch.delConstraint(sketch.ConstraintCount - 1)
        sketch.solve()
    return sketch.ConstraintCount == count + len(new)


def _level(sketch, new, count):
    """The numbers of the line's own Horizontal or Vertical when new ties both its ends to ends of the edge."""
    if [c.Type for c in new] != ["Coincident", "Coincident"]:
        return []
    line = new[0].First
    return [i for i, c in enumerate(sketch.Constraints[:count]) if c.Type in ("Horizontal", "Vertical")
            and c.First == line and (c.FirstPos == 0 or c.Second == line)]


def _tie(sketch, base, path, relations, gone):
    """The number of relations made in sketch. gone takes the old relations that had to go for one of them."""
    made, done = {}, 0
    # a whole curve on the edge first: a point of it on the edge says less, and would make the whole one redundant
    order = {32: 0, 28: 0, 10: 1, 27: 1, 7: 2, 6: 3}
    for relation in sorted(relations, key=lambda r: order.get(r["type"], 4)):
        edge = relation["edge"]
        names = fwedges.decode(base.Shape, path, [[tuple(c) for c in edge["faces"]]], made=_faces_by_maker(base.Shape),
                               names=_MAKER[0][1] if _MAKER[0] else ())
        if not names or len(names) != 1 or not _same_copy(sketch, edge.get("copy"), base.Shape.getElement(names[0])):
            continue
        count, externals = sketch.ConstraintCount, len(sketch.ExternalGeo)
        before = _geometry(sketch)
        had, aside = dict(made), []
        try:
            ext, outer = _outer(sketch, base, names[0], made)
            new = _constraints(sketch, relation, ext, outer)
            if new:
                whole = _add(sketch, new)
                level = [] if whole else _level(sketch, new, count)
                if level:       # both ends on the edge's ends say the line's direction too: its own one makes room
                    _shorten(sketch, count)
                    aside = [sketch.Constraints[i] for i in level]
                    for i in reversed(level):
                        sketch.delConstraint(i)
                    count -= len(level)
                    if _add(sketch, new) and _fine(sketch, before):
                        gone.extend(aside)
                    else:
                        _shorten(sketch, count)
                        sketch.addConstraint(aside)
                        count += len(aside)
                        _add(sketch, new)
                    aside = []
            if new and sketch.ConstraintCount > count and _fine(sketch, before) and not _twice(sketch):
                done += 1
                continue
        except Exception as error:
            App.Console.PrintLog("edge tie left out of %s: %s\n" % (sketch.Label, error))
        _shorten(sketch, count)
        if aside:
            sketch.addConstraint(aside)
        while len(sketch.ExternalGeo) > externals:
            sketch.delExternal(len(sketch.ExternalGeo) - 3)
        made = had
    return done


def _take_back(sketch, gone):
    """The sketch without its ties and outside edges, with the relations that had made room for one."""
    for i in reversed(range(sketch.ConstraintCount)):
        c = sketch.Constraints[i]
        if any(-2000 < n <= -3 for n in (c.First, c.Second, c.Third)):
            sketch.delConstraint(i)
    while sketch.ExternalGeometry:
        sketch.delExternal(len(sketch.ExternalGeo) - 3)
    if gone:
        sketch.addConstraint(gone)


def _same_copy(sketch, copy, edge):
    """The copy of the curve the record keeps agrees with the edge."""
    if not copy:
        return True
    inverse = sketch.Placement.inverse()
    if copy["kind"] == "line" and not hasattr(edge.Curve, "Radius"):
        if type(edge.Curve).__name__ != "Line" or len(edge.Vertexes) != 2:
            return False
        a, b = [inverse.multVec(v.Point) for v in edge.Vertexes]
        near = lambda u, v: abs(u.x - v[0]) < 1e-4 and abs(u.y - v[1]) < 1e-4
        p, q = copy["start"], copy["end"]
        return (near(a, p) and near(b, q)) or (near(a, q) and near(b, p))
    if not hasattr(edge.Curve, "Radius"):
        return False
    if copy["kind"] == "line":      # a full circle seen edge-on is its diameter
        axis = inverse.Rotation.multVec(edge.Curve.Axis)
        if len(edge.Vertexes) > 1 or abs(axis.z) > 1e-9:
            return False
        middle = inverse.multVec(edge.Curve.Center)
        reach = App.Vector(-axis.y, axis.x, 0).normalize() * edge.Curve.Radius
        near = lambda u, v: abs(u.x - v[0]) < 1e-4 and abs(u.y - v[1]) < 1e-4
        p, q = copy["start"], copy["end"]
        a, b = middle - reach, middle + reach
        return (near(a, p) and near(b, q)) or (near(a, q) and near(b, p))
    middle = inverse.multVec(edge.Curve.Center)
    return (abs(middle.x - copy["center"][0]) < 1e-4 and abs(middle.y - copy["center"][1]) < 1e-4
            and abs(edge.Curve.Radius - copy["radius"]) < 1e-4)


def _state(doc):
    """What the ties must not change: the shape of every body, and which objects have errors."""
    shapes = {o.Name: (o.Shape.Volume, len(o.Shape.Faces)) for o in doc.Objects
              if o.TypeId == "PartDesign::Body" and not o.Shape.isNull()}
    return shapes, sorted(o.Name for o in doc.Objects if "Invalid" in o.State or "Error" in o.State)


def _same_state(a, b):
    """A recompute gives a volume back to about one part in ten million, not to the last figure, and can clear an
    error flag that was left standing: neither is a change the ties made."""
    return (set(b[1]) <= set(a[1]) and a[0].keys() == b[0].keys()
            and all(n == b[0][k][1] and abs(v - b[0][k][0]) <= max(1e-6 * abs(v), 1e-4) for k, (v, n) in a[0].items()))


def _loose(sketch):
    """Whether two ends of the outline that meet, one of them on a tied curve, are held together by nothing: neither by
    a relation between them nor by the same end of an outside edge. The outline comes apart there when an edge moves."""
    held, tied, ends = {}, set(), []

    def root(end):
        while held.get(end, end) != end:
            end = held[end]
        return end
    for c in sketch.Constraints:
        if c.Type in ("Coincident", "Tangent", "Perpendicular") and c.FirstPos and c.SecondPos:
            held[root((c.First, int(c.FirstPos)))] = root((c.Second, int(c.SecondPos)))
        if min(c.First, c.Second) <= -3 and c.Second > -2000:
            tied.update(n for n in (c.First, c.Second, c.Third) if n >= 0)
    for i, g in enumerate(sketch.Geometry):
        if hasattr(g, "StartPoint") and not sketch.getConstruction(i):
            ends += [(i, pos, sketch.getPoint(i, pos)) for pos in (1, 2)]
    return any((p - q).Length < 1e-4 and (i in tied or j in tied) and root((i, m)) != root((j, n))
               for k, (i, m, p) in enumerate(ends) for j, n, q in ends[:k] if i != j)


def tie(doc, tree, rebuilder=None):
    """{sketch name: number of relations made} for the sketches of tree."""
    path = tree.get("source_path")
    if not path or not enabled():
        return {}
    wanted = {f["name"]: f["sketch"]["edge_relations"] for f in tree.get("features", [])
              if f.get("type") == "ProfileFeature" and (f.get("sketch") or {}).get("edge_relations")}
    tied, undo, before = {}, [], None
    names = {tuple(name) for other in tree["features"] for one in other.get("edge_paths") or () for name in one}
    names |= {tuple(c) for f in tree["features"] for r in (f.get("sketch") or {}).get("edge_relations") or ()
              for c in r["edge"]["faces"]}
    _MAKER[0] = (rebuilder, names)
    for sketch in [o for o in doc.Objects if o.isDerivedFrom("Sketcher::SketchObject")]:
        name = next((n for n in wanted if sketch.Label == n or sketch.Label.startswith(n + " (")), None)
        users = _users(sketch) if name else []
        if not users or sketch.ExternalGeometry:
            continue
        body = users[0].getParentGeoFeatureGroup()
        first = min(users, key=lambda o: body.Group.index(o) if body and o in body.Group else 0)
        if before is None:
            before = _state(doc)
        gone = []
        number = _tie(sketch, first.BaseFeature, path, wanted[name], gone)
        # A copy of a sketch's areas holds no constraints: when one of its curves moves with an edge, nothing takes
        # the others along and the outline comes apart. It is tied only when its corners hold.
        if number and _loose(sketch):
            _take_back(sketch, gone)
            number = 0
        if number:
            tied[name] = tied.get(name, 0) + number
            undo.append((sketch, gone))
    if tied:
        doc.recompute()
        if not _same_state(before, _state(doc)):    # something came out another way: all ties go again
            for sketch, gone in undo:
                _take_back(sketch, gone)
            doc.recompute()
            App.Console.PrintLog("edge ties left out: they changed the result\n")
            return {}
    _MAKER[0] = None
    return tied
