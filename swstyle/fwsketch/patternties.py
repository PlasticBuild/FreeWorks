# SPDX-License-Identifier: LGPL-2.1-or-later
"""What holds every copy of a sketch pattern to its original.

SolidWorks' copies are the original moved or turned, always. The relations a copy takes over and its Equals leave some of
it free: the ends of an arc, and every shape after the first when several are patterned at once (two circles: the copies
of the second could be dragged off). Those points get a tie: a hidden line to the point on the original and one on each
copy, the lines turned by the pattern's angle and as long as each other. Which relations and ties a copy needs is found
once, on one copy in a hidden copy of the sketch, from the solver's own count of the freedom left."""

import collections
import math
import re

import FreeCAD as App
import Part

from . import helpers as H

KIND = "pattern"            # the helper lines' tag
TURN, EQUAL, SAME = "turn", "equal", "same"
NEAR = 1e-6
AXIS = 0
# q: the entity's place among the patterned ones; pos: its point, or AXIS: the line is the ellipse's long axis; hub: where
# the line starts, another point (q, pos) or () for the pattern's center; how: TURN, EQUAL or SAME (is the pattern's center);
# order: the tie's place in the list of points
Tie = collections.namedtuple("Tie", "order q pos hub how")


def has_axis(geometry):
    """An ellipse or an arc of one: Equal makes both radii alike, the long axis gives the turn."""
    return geometry.TypeId in ("Part::GeomEllipse", "Part::GeomArcOfEllipse")


# --- splines -----------------------------------------------------------------------------------
SPLINES = "FwPatternSplinePoints"   # Mod/Sketcher/General
MOST_POLES = 100                    # tied control points of one pattern: past that each step of a drag takes the solver long
_INDEX = re.compile(r'InternalAlignmentIndex="(\d+)"')


def is_pole(c):
    """c holds the control point (a circle's center) of a spline. An ellipse's own lines and points have no center there."""
    return c.Type == "InternalAlignment" and int(c.FirstPos) == 3


def with_poles(sketch, entities, copies):
    """entities plus the control points of their splines (FwPatternSplinePoints): a copy that has them is held at all of
    them, not only at its two ends. Not for a pattern with more of them than the solver can drag."""
    if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(SPLINES, False):
        return list(entities)
    own = set(entities)
    poles = [c.First for c in sketch.Constraints if is_pole(c) and c.Second in own and c.First not in own]
    return list(entities) + (poles if len(poles) * copies <= MOST_POLES else [])


def touching(sketch, c, mapping):
    """How a copy takes over a Tangent, Perpendicular or angle at a point of a third entity (an arc that touches a spline on
    its way): the arguments of its relation, None for every other relation, and () for a copied spline that is held at its
    control points. There the solver finds the place on every copy anew and often gives up, and the ties hold the arc."""
    from ..relationspm import via_point
    if c.Third is None or c.Third <= -2000:
        return None
    args = via_point(c.Type, [(mapping[g], int(p)) for g, p in ((c.First, c.FirstPos), (c.Second, c.SecondPos), (c.Third, c.ThirdPos))])
    if args and any(is_pole(x) and x.First in mapping and x.Second in (c.First, c.Second) for x in sketch.Constraints):
        return ()
    return args


def alignment(c, mapping):
    """The relation that makes a copied circle the control point of the copied spline."""
    import Sketcher
    return Sketcher.Constraint("InternalAlignment:Sketcher::BSplineControlPoint", mapping[c.First], 3, mapping[c.Second],
                               int(_INDEX.search(c.Content).group(1)))


def has_equal(geometry):
    from .. import dimtools
    return dimtools._kind(geometry) in ("line", "circle", "arc") or has_axis(geometry)


def points(geometry, entities):
    """[(q, pos)]: the points that may need a tie, each entity's center or start before any other point."""
    from .. import dimtools
    first, rest = [], []
    for q, g in enumerate(entities):
        for n, pos in enumerate(dimtools._positions(dimtools._kind(geometry[g]))):
            (rest if n else first).append((q, pos))
        if has_axis(geometry[g]):
            first.append((q, AXIS))
    return first + rest


def anchor(sketch, entities, first, centre=None):
    """(geometry, position) the pattern's own lines run to: first, or the next point of the entities that is away from
    the center (a curved slot round the pattern's center)."""
    away = lambda ref: centre is None or math.hypot(
        sketch.getPoint(*ref).x - centre[0], sketch.getPoint(*ref).y - centre[1]) > 1e-9
    if away(first):
        return first
    for q, pos in points(sketch.Geometry, entities):
        if pos != AXIS and away((entities[q], pos)):
            return entities[q], pos
    return first


def merged(sketch, a, b):
    """The points a and b ((geometry, position)) are one point through Coincidents."""
    links = {}
    for c in sketch.Constraints:
        if c.Type == "Coincident":
            p, q = (c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))
            links.setdefault(p, []).append(q)
            links.setdefault(q, []).append(p)
    seen, todo = {a}, [a]
    while todo:
        for q in links.get(todo.pop(), ()):
            if q not in seen:
                seen.add(q)
                todo.append(q)
    return b in seen


def lines(sketch, tie, entity_of, sites, centre):
    """The tie's hidden line at each of the sites: ({site: line}, the relations that hold them). entity_of(site, q) is a
    geometry, centre (geometry, position) the pattern's center."""
    import Sketcher
    if tie.pos == AXIS:
        return _axes(sketch, tie, entity_of, sites)
    hub = lambda k: (entity_of(k, tie.hub[0]), tie.hub[1]) if tie.hub else centre
    ends = {k: (sketch.getPoint(*hub(k)), sketch.getPoint(entity_of(k, tie.q), tie.pos)) for k in sites}
    if any((b - a).Length < NEAR for a, b in ends.values()):
        return {}, []
    out, cons = {}, []
    for k, (a, b) in ends.items():
        out[k] = H.add_helper(sketch, Part.LineSegment(a, b), KIND, 3)
        cons += [Sketcher.Constraint("Coincident", out[k], 1, *hub(k)),
                 Sketcher.Constraint("Coincident", out[k], 2, entity_of(k, tie.q), tie.pos)]
    return out, cons


def _axes(sketch, tie, entity_of, sites):
    """The long axis of the ellipse at each site, its own line where it has one."""
    import Sketcher
    from ..paramedit import _ellipse_members
    out, cons = {}, []
    for k in sites:
        g = entity_of(k, tie.q)
        axis = _ellipse_members(sketch, g).get("EllipseMajorDiameter")
        if axis is None:
            curve = getattr(sketch.Geometry[g], "Ellipse", None) or sketch.Geometry[g]
            axis = H.add_helper(sketch, Part.LineSegment(curve.value(0.0), curve.value(math.pi)), "ellsize", 1)
            cons.append(Sketcher.Constraint("InternalAlignment:EllipseMajorDiameter", axis, g))
        out[k] = axis
    return out, cons


def hold(sketch, ties, entity_of, copies, centre, equal, turn, names):
    """The ties of all the copies: calls equal(seed line, copy line) and turn(seed line, copy line, copy) for each and
    returns the relations that hold the lines."""
    import Sketcher
    cons = []
    for tie, hows in groups(ties):
        if hows == [SAME]:
            cons += [names.tie(Sketcher.Constraint("Coincident", entity_of(k, tie.q), tie.pos, *centre)) for k in copies]
            continue
        ends, held = lines(sketch, tie, entity_of, [0] + list(copies), centre)
        cons += [names.tie(c) if c.Type == "Coincident" else c for c in held]
        for k in copies if ends else ():
            if EQUAL in hows:
                equal(ends[0], ends[k])
            if TURN in hows:
                turn(ends[0], ends[k], k)
    return cons


def groups(ties):
    """[(tie, hows)]: the ties that share their hidden lines, in order."""
    out = {}
    for t in sorted(ties):
        out.setdefault(t.order, (t, []))[1].append(t.how)
    return [out[k] for k in sorted(out)]


# --- listed as one Patterned relation ----------------------------------------------------------
ROWS = "FwPatternSwRows"            # Mod/Sketcher/General
COPY, LINE = "FwPattern_", "FwPatternLine_"
_NAME = re.compile(r"(FwPattern_|FwPatternLine_)(\d+)_\d+$")
_DIMENSIONS = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter")


def sw_rows():
    """FwPatternSwRows: SolidWorks relates the copies of a sketch pattern to the original with one Patterned relation. What
    holds them here (Equals, turns, ties, the relations a copy takes over) is named, listed and deleted as that one."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(ROWS, False)
    except Exception:
        return False


class Names:
    """Names the relations of one pattern, before they are added: copy(c) what holds a copy, line(c) what holds the
    pattern's own construction lines. The corners where a copy's lines meet stay as they are: merged points."""

    def __init__(self, sketch):
        self.on = sw_rows()
        used = {int(m.group(2)) for m in (_NAME.match(c.Name) for c in sketch.Constraints if c.Name) if m} if self.on else ()
        self.k = next(k for k in range(len(used) + 1) if k not in used)
        self.n = 0
        self.poles = set()          # the control points of the copied splines

    def _name(self, prefix, c):
        if self.on and not c.Name:
            c.Name = "%s%d_%d" % (prefix, self.k, self.n)
            self.n += 1
        return c

    def copy(self, c):
        if c.Type == "InternalAlignment":
            self.poles.add(c.First)
            return c                # a control point and its weight belong to the copy, not to the pattern
        if c.Type == "Equal" and {c.First, c.Second} <= self.poles:
            return c
        centers = int(c.FirstPos) == int(c.SecondPos) == 3
        return c if c.Type == "Coincident" and not centers else self._name(COPY, c)

    def tie(self, c):
        return self._name(COPY, c)

    def line(self, c):
        return c if c.Type in _DIMENSIONS or c.Type in ("Horizontal", "Vertical") else self._name(LINE, c)


Row = collections.namedtuple("Row", "k indices entities lines")


def rows(constraints, helpers=()):
    """[Row] of the sketch's patterns: indices, the constraints of its Patterned relation; entities, the geometry it
    relates, the pattern's own construction lines (lines) last."""
    members = {}
    for i, c in enumerate(constraints):
        m = _NAME.match(c.Name) if c.Name else None
        if m:
            members.setdefault(int(m.group(2)), []).append((i, m.group(1)))
    if not members:
        return []
    followers = {}                      # name of the spacing dimension: its hidden followers
    for i, c in enumerate(constraints):
        m = re.match(r"(.+)_t\d+$", c.Name) if c.Type == "Angle" and c.Name else None
        if m:
            followers.setdefault(m.group(1), []).append(i)
    helpers, out = set(helpers), []
    spline_of = {c.First: c.Second for c in constraints if is_pole(c)}
    for k, mine in sorted(members.items()):
        indices, copied, lines = [i for i, _p in mine], [], []
        for i, prefix in mine:
            c = constraints[i]
            if prefix == LINE:
                lines += [c.First] + ([c.Second] if c.Type != "Coincident" else [])
            copied += [g for g in (c.First, c.Second, c.Third) if g >= 0]
        lines = set(lines)
        spacing = [c.Name for c in constraints if c.Type == "Angle" and c.Name in followers and {c.First, c.Second} <= lines]
        for i in [i for name in spacing for i in followers[name]] if followers else ():
            indices.append(i)
            copied += [constraints[i].First, constraints[i].Second]
        copied = [spline_of.get(g, g) for g in copied]
        entities = [g for g in dict.fromkeys(copied) if g not in lines and g not in helpers]
        out.append(Row(k, tuple(sorted(indices)), sorted(entities) + sorted(lines), lines))
    return out


def hide(sketch, names):
    """Of the pattern's relations only the Equals between the original and a copy stay in view: they carry the Patterned
    glyph (glyphs.paint_patterned). An angle of 0 between them is no dimension to show either."""
    helpers, out = H.helper_ids(sketch, sketch.Geometry), []
    helpers = set(helpers) | {c.First for c in sketch.Constraints if is_pole(c)}
    for i, c in enumerate(sketch.Constraints):
        if c.Type == "Equal" and {c.First, c.Second} <= names.poles and not c.InVirtualSpace:
            out.append(i)
            continue
        m = _NAME.match(c.Name) if c.Name else None
        if m and int(m.group(2)) == names.k and not c.InVirtualSpace and not (
                m.group(1) == COPY and c.Type == "Equal" and not {c.First, c.Second} & helpers):
            out.append(i)
    if out:
        H._hide_relations(sketch, out)


def deleted_with(sketch, indices):
    """[(Row, [the joints to keep])] of the patterns whose Patterned relation is deleted with these constraints. A Tangent
    from end to end also joins the two ends: they stay one point."""
    import Sketcher
    gone, constraints, out = set(indices), sketch.Constraints, []
    for row in rows(constraints, H.helper_ids(sketch)):
        if set(row.indices) <= gone:
            ends = [constraints[i] for i in row.indices if constraints[i].Type in ("Tangent", "Perpendicular")
                    and int(constraints[i].FirstPos) in (1, 2) and int(constraints[i].SecondPos) in (1, 2)]
            out.append((row, [Sketcher.Constraint("Coincident", c.First, c.FirstPos, c.Second, c.SecondPos) for c in ends]))
    return out


def after_delete(sketch, deleted):
    """The copies are entities of their own now, and Edit Pattern no longer finds them. The pattern's own lines go with
    their dimensions, unless something else in the sketch holds on to them."""
    from .. import patternedit
    for _row, joints in deleted:
        if joints:
            sketch.addConstraint(joints)
    for row, _joints in deleted:
        patternedit.forget(sketch, set(row.entities) - row.lines)
    for row, _joints in sorted(deleted, key=lambda d: -max(d[0].lines or {0})):
        if any(row.lines & {c.First, c.Second, c.Third} and
               {g for g in (c.First, c.Second, c.Third) if g > -2000} - row.lines for c in sketch.Constraints):
            continue
        ids = sorted(g for g in row.lines if g < sketch.GeometryCount)
        if ids:
            sketch.delGeometries(ids)


# --- which ones a copy needs -------------------------------------------------------------------
def freedom(sketch):
    """(degrees of freedom, whether a relation is one too many), from a solve of its own."""
    sketch.solve()
    sketch.solve()          # right after a change the first one can still report the sketch as it was
    return int(sketch.DoF), bool(list(sketch.RedundantConstraints) or list(sketch.ConflictingConstraints))


def takes(sketch, relations):
    """Adds the relations and keeps them when each takes a freedom away and none is one too many."""
    before, first = freedom(sketch)[0], len(sketch.Constraints)
    sketch.addConstraint(relations)
    after, spare = freedom(sketch)
    if not spare and after <= before - len(relations):
        return True
    sketch.delConstraints(list(range(first, len(sketch.Constraints))))
    sketch.solve()
    return False


def turned(centre, degrees):
    """The placement that turns about a point."""
    return App.Placement(App.Vector(), App.Rotation(App.Vector(0, 0, 1), degrees), App.Vector(centre.x, centre.y, 0))


def _apart(sketch, mapping, place):
    """Whether a copy is not the original moved by place, or a relation is one too many."""
    from .. import dimtools
    if list(sketch.RedundantConstraints) or list(sketch.ConflictingConstraints):
        return True
    geometry = sketch.Geometry
    for g, n in mapping.items():
        kind = dimtools._kind(geometry[g])
        for pos in {"line": (1, 2), "arc": (1, 2, 3), "conic_arc": (1, 2, 3), "circle": (3,), "ellipse": (3,), "point": (1,),
                    "spline": (1, 2)}.get(kind, ()):
            if (place.multVec(sketch.getPoint(g, pos)) - sketch.getPoint(n, pos)).Length > SAME_PLACE:
                return True
        if any(abs(getattr(geometry[g], r) - getattr(geometry[n], r)) > SAME_PLACE
               for r in ("Radius", "MajorRadius", "MinorRadius") if hasattr(geometry[g], r)):
            return True
    return False


SAME_PLACE = 1e-4       # mm


def follows(sketch, start, entities, mapping, place):
    """Whether the copy stays the original moved by place() when the original gets other sizes. The relations below start
    are the sketch's own."""
    from ..sketchpattern import other_sizes
    seen = []

    def visit(_end, fits):
        solved = fits and (sketch.solve() == 0 or bool(list(sketch.RedundantConstraints)))
        seen.append(_apart(sketch, mapping, place()) if solved else None)       # None: no solution at that size
    other_sizes(sketch, start, entities, (1.27, 0.83), visit)
    poles = {c.First for c in sketch.Constraints[:start] if is_pole(c)}
    pulled = [g for g in entities if g in poles][1:]
    for g, way in zip((pulled[:1] + pulled[-1:]) if pulled else (), ((0.31, 0.17), (-0.13, 0.29))):
        away = App.Vector(*(w * _size(sketch, entities) for w in way), 0)
        if sketch.moveGeometry(g, 3, away, True) in (0, None):
            visit(None, True)
            sketch.moveGeometry(g, 3, -away, True)
    return not seen or False in seen and True not in seen


def _size(sketch, entities):
    box = App.BoundBox()
    for g in entities:
        box.add(sketch.Geometry[g].toShape().BoundBox)
    return box.DiagonalLength


def two_ways(sketch, entities):
    """The arcs that end on other patterned shapes at both ends, with a corner there. As long as the original's, such an arc
    fits between its ends on either side: Equal alone let a copy turn inside out when a size changed."""
    own, ends, smooth = set(entities), collections.defaultdict(set), set()
    for c in sketch.Constraints:
        if c.First in own and c.Second in own:
            if c.Type == "Coincident":
                ends[c.First].add(int(c.FirstPos))
                ends[c.Second].add(int(c.SecondPos))
            elif c.Type == "PointOnObject":
                ends[c.First].add(int(c.FirstPos))
            elif c.Type in ("Tangent", "Perpendicular"):
                smooth |= {c.First, c.Second}
    from .. import dimtools
    return {g for g in own - smooth if {1, 2} <= ends[g] and dimtools._kind(sketch.Geometry[g]) == "arc"}


def learn(sketch, entities, place, relations_of, skeleton, turn, resized, now):
    """(what each copy of the pattern goes without and the ties it needs, whether a copy held so follows the original).
    The first is a set of keys ("r", relation), ("t", line) and ("tie", Tie). sketch is a hidden copy of the sketch; it gets
    one copy, moved by place, that is by now() once the sketch has changed. The copy's own relations stay, and of the
    pattern's turns and Equals one after the other only what takes a freedom away.
    relations_of(mapping, original): (the copy's own relations, its Equals); skeleton(mapping): adds the pattern's own
    lines and dimensions and returns (its center or None, the anchor, the freedom it took from the original), or None;
    turn(seed line, copy line): holds the one to the other; resized(first): the relations from first on that prove spare
    at another size, left switched off."""
    import Sketcher
    from .. import dimtools
    limit, first = freedom(sketch)[0], len(sketch.Constraints)
    original, mapping, turning = sketch.Geometry, {}, two_ways(sketch, entities)
    for g in entities:
        copy = original[g].copy()
        copy.transform(place.toMatrix())
        mapping[g] = sketch.addGeometry(copy, sketch.getConstruction(g))
    own, equals = relations_of(mapping, original)
    kept = {}                                    # constraint index: its key
    if own:
        sketch.addConstraint(own)
        kept = {first + p: ("r", p) for p in range(len(own))}
        if freedom(sketch)[1]:
            sketch.delConstraints(list(kept))
            kept = {}
            for p, c in enumerate(own):
                if takes(sketch, [c]):
                    kept[len(sketch.Constraints) - 1] = ("r", p)
    found = skeleton(mapping)
    if found is None:
        return set(), True
    centre, held, taken = found
    limit -= taken
    # a line gets its turn and its length, then the next one: in a closed outline the last line goes without both. Without the
    # lengths of two, the corner between them was free where a new size made the two parallel
    lengths = {c.First: (("r", len(own) + p), c) for p, c in enumerate(equals)}
    wanted = []
    for q, g in enumerate(entities):
        if dimtools._kind(original[g]) == "line":
            wanted += [(("t", q), turn(g, mapping[g])), lengths.pop(g)]
    wanted += list(lengths.values())
    late = [w for w in wanted if w[1].Type == "Equal" and w[1].First in turning]       # only where no tie holds it
    entity_of = lambda k, q: mapping[entities[q]] if k else entities[q]
    spare = set()

    def give(some):
        for key, relation in some:
            if freedom(sketch)[0] <= limit:
                break
            if key not in spare and key not in kept.values() and takes(sketch, [relation]):
                kept[len(sketch.Constraints) - 1] = key
    for _round in range(4):
        give([w for w in wanted if w not in late])
        _find(sketch, entities, limit, entity_of, centre, held, lambda how, a, b:
              Sketcher.Constraint("Equal", a, b) if how == EQUAL else turn(a, b), kept, spare)
        give(late)
        # at the size the seed has, the solver can count a spare one as needed. It shows at another size; what it was
        # taken for is still free then, and gets another one
        gone = [i for i in resized(first) if i in kept]
        spare |= {kept.pop(i) for i in gone}
        if not gone or freedom(sketch)[0] <= limit:
            break
    every = {("r", p) for p in range(len(own) + len(equals))} | {key for key, _relation in wanted}
    return (every - set(kept.values())) | {key for key in kept.values() if key[0] == "tie"}, \
        follows(sketch, first, entities, mapping, now)


def _hub(sketch, places, q, pos, entities, centre, held):
    """Where the tie of a point starts: the pattern's center, or without one the pattern's anchor or the next point that
    is not at the same place. None when there is none."""
    if centre is not None:
        return ()
    at = sketch.getPoint(entities[q], pos)
    for hub in [(entities.index(held[0]), held[1])] + [p for p in places if p[1] != AXIS]:
        if (sketch.getPoint(entities[hub[0]], hub[1]) - at).Length >= NEAR:
            return hub
    return None


def _find(sketch, entities, limit, entity_of, centre, held, relation, kept, spare):
    """Gives the one copy in the hidden sketch the ties it needs, and adds them to kept, {constraint index: ("tie", Tie)};
    not those in spare. limit: the freedom of the original and of the pattern itself; relation(how, seed line, copy line)
    makes one."""
    import Sketcher
    from .. import dimtools

    def take(ties, made):
        keys = [("tie", tie) for tie in ties]
        if any(key in spare or key in kept.values() for key in keys) or not takes(sketch, made):
            return False
        kept.update({len(sketch.Constraints) - len(keys) + n: key for n, key in enumerate(keys)})
        return True

    # first the long axes and the points that are free both ways, then the ends of the arcs, each by its angle about the
    # arc's own center. Only then a point that is free one way: a line from the pattern's center meets a circle twice,
    # and after an edit the copy could settle on the other place
    geometry = sketch.Geometry
    places = points(geometry, entities)
    ends_of_arc = lambda q, pos: pos in (1, 2) and dimtools._kind(geometry[entities[q]]) in ("arc", "conic_arc")
    stages = []
    for order, (q, pos) in enumerate(places):
        if pos == AXIS:
            stages.append((-1, order, q, pos, (), [(TURN,)]))
            continue
        if (entities[q], pos) == held:
            continue
        hub = _hub(sketch, places, q, pos, entities, centre, held)
        if ends_of_arc(q, pos):
            stages.append((1, order, q, pos, (q, 3), [(TURN,)]))
            stages.append((2, order, q, pos, (q, 3), [(TURN,), (EQUAL,)]))
        elif hub is not None:
            stages.append((0, order, q, pos, hub, [(TURN, EQUAL)]))
            stages.append((2, order, q, pos, hub, [(TURN,), (EQUAL,)]))
    for _stage, order, q, pos, hub, some in sorted(stages, key=lambda s: s[:2]):
        if freedom(sketch)[0] <= limit:
            break
        seed = (entities[q], pos)
        if pos != AXIS and hub == () and (sketch.getPoint(*seed) - sketch.getPoint(*centre)).Length < NEAR:
            if merged(sketch, seed, centre):
                take([Tie(order, q, pos, (), SAME)], [Sketcher.Constraint("Coincident", entity_of(1, q), pos, *centre)])
            continue
        start, before = sketch.GeometryCount, len(kept)
        ends, cons = lines(sketch, Tie(order, q, pos, hub, TURN), entity_of, (0, 1), centre)
        if not ends:
            continue
        if cons:
            sketch.addConstraint(cons)
        for hows in some:
            take([Tie(order, q, pos, hub, how) for how in hows], [relation(how, ends[0], ends[1]) for how in hows])
        if len(kept) == before and sketch.GeometryCount > start:
            sketch.delGeometries(list(range(start, sketch.GeometryCount)))
