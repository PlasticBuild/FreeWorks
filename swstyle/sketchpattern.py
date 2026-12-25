# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Circular Sketch Pattern PropertyManager.

Pick the entities to pattern, set the centre, the number of instances (the
original counts as one), the total angle and Equal spacing; the copies appear
at once and follow every change, the check keeps them (one Undo), the cross
takes them back.

As in SolidWorks the pattern is tied together: a construction line runs from
the centre to each instance, the lines are Equal ("Dimension radius" puts a
length on the first one), the angle between neighbours is one dimension that
the others follow ("Dimension angular spacing"; FreeCAD keeps the others as
angles bound to the first by an expression), each copy is Equal to its
original, and the relations among the picked entities are copied too.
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
import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets
from . import unitbox    # number boxes that take units and arithmetic (SolidWorks)

from . import contextbar, dimtools, relationspm, sketchtoolpm, scratchdoc

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/SketchPattern"
SPACING_NAME = "PatternSpacing"
GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
RIGID_KEY = "FwCircularPatternRigid"      # off: copies keep their turn from their own spokes (0.4.0)
_COPYABLE = ("Coincident", "Horizontal", "Vertical", "Parallel", "Perpendicular", "Tangent", "Equal",
             "PointOnObject", "Symmetric")


DROPPABLE = ("Equal", "Parallel", "Coincident", "PointOnObject", "Perpendicular", "Horizontal", "Vertical")
# a copy held to the seed's turn line by line (RIGID_KEY) needs fewer of the Tangents it was copied with: a polygon
# round its construction circle kept one too many and the sketch was Over Defined
DROPPABLE_RIGID = DROPPABLE + ("Tangent",)
LEARNT = ("Equal", "Parallel")          # what the trial for _drop may leave out
DIMENSIONS = ("Distance", "DistanceX", "DistanceY", "Angle", "Radius", "Diameter")


def _redundant(sketch):
    # two solves: the first one right after a delete can still report the sketch as it was
    # before the delete, redundant relations and DoF both (review 1119 pat1)
    sketch.solve()
    sketch.solve()
    return [i - 1 for i in getattr(sketch, "RedundantConstraints", []) or []]


def _dof(sketch):
    try:
        return int(sketch.DoF)
    except Exception:
        return None


def _delete(sketch, i):
    """delConstraint(i) that keeps the constraint expressions above i on their constraints
    (FreeCAD keys them by index and leaves them where they were)."""
    moved = []
    try:
        for path, expr in list(sketch.ExpressionEngine):
            m = re.match(r"^\.Constraints\[(\d+)\]$", path)
            if m and int(m.group(1)) >= i:
                moved.append((int(m.group(1)), expr))
                sketch.setExpression(path, None)
    except Exception:
        moved = []
    sketch.delConstraint(i)
    for m, expr in moved:
        if m > i:
            try:
                sketch.setExpression(".Constraints[%d]" % (m - 1), expr)
            except Exception as _fw_err:
                _fw_log("sketchpattern.py:78", _fw_err)


def drop_redundant(sketch, start, droppable=DROPPABLE, seeds=()):
    """A fully defined seed gives a fully defined pattern, never an over-defined one (SolidWorks 2025:
    a sketch pattern can fully define the sketch). Of what the pattern added (index >= start), a
    redundant relation goes and a redundant dimension becomes a driven one, as SolidWorks' would.
    When the solver names one of the seed's own relations instead, the pattern's relations are
    tried from the last one back: one whose removal adds no freedom was redundant, and goes."""
    try:
        sketch.RedundantConstraints
    except Exception:
        return
    # the search runs first on a copy in a hidden document: there each switch-off and solve
    # costs no redraw (review 1119 pat2). What it finds is deleted here in one call, and the
    # search then runs here as well, where it normally reads the sketch clean at once.
    driven = []
    first = sorted(set(_offline_search(sketch, start, droppable, seeds, driven)))
    for i in driven:
        sketch.setDriving(i, False)
    _delete_many(sketch, first)
    second = sorted(set(_search(sketch, start, droppable)))
    _delete_many(sketch, second)
    # both lists in the numbering from before the first delete
    import bisect
    survivors = [i for i in range(len(sketch.Constraints) + len(first) + len(second)) if i not in set(first)]
    return first + [survivors[j] for j in second]


def _geos(c):
    """The geometry a relation is said of, without the axes and the edges from outside."""
    return [x for x in (c.First, c.Second, c.Third) if x is not None and x >= 0]


def _reach(constraints, about):
    """The indices of the relations a hidden copy of the sketch needs for a trial: those that hold the geometry about, straight
    or through other geometry (None: all). What nothing ties to the pattern can't change what is spare in it, and every
    solve of the trial had to carry it: a pattern of one rectangle among fifty took 20 s. Relations to edges from outside
    stay out, a copy has none."""
    inside = [i for i, c in enumerate(constraints)
              if not any(x is not None and -2000 < x <= -3 for x in (c.First, c.Second, c.Third))]
    if about is None:
        return inside
    of = {}
    for i in inside:
        for g in _geos(constraints[i]):
            of.setdefault(g, []).append(i)
    found, todo, seen = set(), [g for g in about if g >= 0], set()
    while todo:
        g = todo.pop()
        if g in seen:
            continue
        seen.add(g)
        for i in of.get(g, ()):
            if i not in found:
                found.add(i)
                todo += _geos(constraints[i])
    return sorted(found)


def _learn_template(sketch, trial, about=None):
    """Runs trial(copy) on a copy of the sketch in a hidden document and returns what it
    returns (the template keys of the relations found redundant); empty on any failure.
    about: the geometry the trial is about, see _reach."""
    keep = _reach(sketch.Constraints, about)
    doc = None
    made = []
    active = App.ActiveDocument
    try:
        doc = scratchdoc.new("FwPatternTemplate")
        doc.UndoMode = 0      # not part of the page's undo step (reviewer 11-19)
        tmp = doc.addObject("Sketcher::SketchObject", "Trial")
        made.append(tmp)
        tmp.addGeometry(sketch.Geometry)
        for i, g in enumerate(sketch.Geometry):
            if sketch.getConstruction(i):
                tmp.setConstruction(i, True)
        cons = sketch.Constraints
        tmp.addConstraint([cons[i] for i in keep])
        return set(trial(tmp) or ())
    except Exception as _fw_err:
        _fw_log("sketchpattern.py:_learn_template", _fw_err)
        return set()
    finally:
        if doc is not None:
            try:
                scratchdoc.close_temporary(doc, *made)
            except Exception as _fw_err:
                _fw_log("sketchpattern.py:_learn_template close", _fw_err)
        try:
            scratchdoc.restore_active(active, doc)
        except Exception as _fw_err:
            _fw_log("sketchpattern.py:_learn_template active", _fw_err)


def _offline_search(sketch, start, droppable=DROPPABLE, seeds=(), driven=None):
    """_search on a copy of the sketch in a hidden document; returns the indices found in the
    sketch's own numbering. Constraints on external geometry stay out of the copy (the search
    on the sketch itself then deals with any redundancy they take part in)."""
    cons = sketch.Constraints
    keep = _reach(cons, {x for c in cons[start:] for x in _geos(c)} | set(seeds))
    if not any(i >= start for i in keep):
        return []
    doc = None
    made = []
    active = App.ActiveDocument
    try:
        doc = scratchdoc.new("FwPatternCheck")
        doc.UndoMode = 0      # not part of the page's undo step (reviewer 11-19)
        tmp = doc.addObject("Sketcher::SketchObject", "Check")
        made.append(tmp)
        tmp.addGeometry(sketch.Geometry)
        cons = sketch.Constraints
        tmp.addConstraint([cons[i] for i in keep])
        for j, i in enumerate(keep):
            if not cons[i].IsActive:
                tmp.setActive(j, False)
        start_j = next(j for j, i in enumerate(keep) if i >= start)
        found = _search(tmp, start_j, droppable)
        if seeds:
            found = _search_resized(tmp, start_j, droppable, seeds, found)
            # dimensions that proved spare with another size: the sketch as it lies would not name them
            driven += [i for j, i in enumerate(keep) if j >= start_j and j not in found and cons[i].Driving
                       and not tmp.getDriving(j)]
        return [keep[j] for j in found]
    except Exception as _fw_err:
        _fw_log("sketchpattern.py:_offline_search", _fw_err)
        return []
    finally:
        if doc is not None:
            try:
                scratchdoc.close_temporary(doc, *made)
            except Exception as _fw_err:
                _fw_log("sketchpattern.py:_offline_search close", _fw_err)
        try:
            scratchdoc.restore_active(active, doc)
        except Exception as _fw_err:
            _fw_log("sketchpattern.py:_offline_search active", _fw_err)


def _search_resized(sketch, start, droppable, seeds, found):
    """found, and what else proves spare once the seed gets another size. A level polygon or an arc slot lies so that
    its spare relations do not show until then: the first size change left the sketch Over Defined."""
    other_sizes(sketch, start, seeds, (1.07, 0.95), lambda end, fits: found.extend(
        i for i in (_search(sketch, start, droppable, end) if fits else ()) if i not in found))
    return found


def other_sizes(sketch, start, seeds, factors, visit):
    """Calls visit(end, whether the sketch could take it) at each size of the seed times each of the factors. The relations
    below start are the sketch's own; end is the index of the visit's own dimension, or None."""
    def resize(k, value, end):
        for factor in factors:
            try:
                sketch.setDatum(k, App.Units.Quantity("%.9g mm" % (value * factor)))
            except ValueError:              # a size the sketch cannot have: FreeCAD takes it back
                visit(None, False)
                continue
            visit(end, True)
        sketch.setDatum(k, App.Units.Quantity("%.9g mm" % value))

    from .fwsketch import patternties
    poles = {c.First for c in sketch.Constraints[:start] if patternties.is_pole(c)}     # their circles show a weight, no size
    seeds = [g for g in seeds if g not in poles]
    geometry, own = sketch.Geometry, set(seeds)
    for k, c in enumerate(sketch.Constraints[:start]):          # the sizes the seed has
        if c.Type in ("Distance", "Radius", "Diameter") and c.Driving and c.IsActive and c.First in own \
                and (c.Second in own or c.Second <= -2000) and c.Value > 1e-6:
            resize(k, c.Value, None)
    tried = set()
    for g in seeds:                                             # and one it could get
        kind = dimtools._kind(geometry[g])
        if kind not in ("line", "arc", "circle") or kind in tried:
            continue
        tried.add(kind)
        value = geometry[g].length() if kind == "line" else geometry[g].Radius
        trial = sketch.addConstraint(dimtools._constraint("Distance" if kind == "line" else "Radius", g, value))
        if not _redundant(sketch):          # else the seed's size is given already
            resize(trial, value, trial)
        sketch.delConstraint(trial)
        sketch.solve()


def _search(sketch, start, droppable=DROPPABLE, end=None):
    """The pattern's relations (index >= start, below end when given) that are redundant. They are left switched off
    for the caller to delete. A redundant dimension becomes driven instead."""
    off = []                               # switched off as redundant
    kept = []                              # named by the solver, but switching them off freed the sketch
    fresh = None                           # the reading taken right after the last switch-off
    rigid = droppable is DROPPABLE_RIGID
    # a turn of a copy's line (its other lines hold it as well: a slot has three lines and needs one turn less)
    plain = lambda c: not c.Name or c.Name.startswith("FwPattern")     # the user or a tool gave it no name of its own
    turn = lambda c: rigid and c.Type == "Angle" and c.FirstPos == 0 and plain(c)
    # relations are switched off (setActive), not deleted, while the search runs: a delete shifts
    # every constraint index and each expression above it had to be moved, one recompute each,
    # which made a 12-copy circular pattern take 5 minutes (review 1119 pat2)
    try:
        for _round in range(400):
            red = fresh if fresh is not None else _redundant(sketch)
            fresh = None
            if not red and not (rigid and sketch.PartiallyRedundantConstraints):
                break
            cons = sketch.Constraints
            last = len(cons) if end is None else end
            mine = [i for i in red if start <= i < last and i not in off and i not in kept]
            if mine:
                i = max(mine)
                if cons[i].Type in droppable or turn(cons[i]):
                    before = _dof(sketch)
                    sketch.setActive(i, False)
                    fresh = _redundant(sketch)
                    after = _dof(sketch)
                    if before is not None and after is not None and after > before:
                        # the solver named a relation that was still needed (at an exact
                        # rectangle its rank test is not reliable): it stays
                        sketch.setActive(i, True)
                        kept.append(i)
                        fresh = None
                    else:
                        off.append(i)
                    continue
                if cons[i].Type in DIMENSIONS and cons[i].Driving:
                    sketch.setDriving(i, False)
                    continue
                if droppable != LEARNT:
                    break
            dof = _dof(sketch)
            spare = [i for i in range(last - 1, start - 1, -1) if i not in off and plain(cons[i])]
            types = LEARNT + (("Tangent", "PointOnObject") if rigid else ())
            for i in [i for i in spare if cons[i].Type in types] + [i for i in spare if turn(cons[i])]:
                sketch.setActive(i, False)
                _redundant(sketch)
                if dof is not None and _dof(sketch) == dof:
                    off.append(i)                  # no freedom gained: it was one of the redundant ones
                    break
                sketch.setActive(i, True)          # it was needed: back on
            else:
                break
    except Exception as _fw_err:
        _fw_log("sketchpattern.py:_search", _fw_err)
    return off


def _delete_many(sketch, indices):
    """Deletes these constraints in one call. FreeCAD keys constraint expressions by index and
    leaves them where they were, so the ones above are moved down to their constraints once."""
    import bisect
    gone = sorted(set(indices))
    if not gone:
        return
    moved = []
    try:
        for path, expr in list(sketch.ExpressionEngine):
            m = re.match(r"^\.Constraints\[(\d+)\]$", path)
            if m and int(m.group(1)) >= gone[0]:
                moved.append((int(m.group(1)), expr))
                sketch.setExpression(path, None)
    except Exception:
        moved = []
    sketch.delConstraints(gone)
    for m, expr in moved:
        if m in gone:
            continue
        try:
            sketch.setExpression(".Constraints[%d]" % (m - bisect.bisect_left(gone, m)), expr)
        except Exception as _fw_err:
            _fw_log("sketchpattern.py:_delete_many", _fw_err)


def _params():
    return App.ParamGet(PARAMS)


def anchor(sketch, geo):
    """The point an instance hangs on: a circle's, an ellipse's or an arc's centre, else the start point."""
    kind = dimtools._kind(sketch.Geometry[geo])
    return (geo, 3) if kind in ("circle", "arc", "ellipse", "conic_arc") else (geo, 1)


def _spacing(count, total, equal):
    if count < 2:
        return 0.0
    if not equal:
        return total
    return total / count if abs(abs(total) - 360.0) < 1e-9 else total / (count - 1)


def _free_name(sketch, base):
    names = {c.Name for c in sketch.Constraints}
    name, k = base, 1
    while name in names:
        k += 1
        name = "%s%d" % (base, k)
    return name


def _relations_of(sketch, mapping, original):
    """What a copy gets: (its own relations, as the seed's; its Equals to the seed, last: of a redundant group the newest is
    the one named, so a spare Equal goes and the copy keeps the seed's own relations (review 1119 pat1/pat2);
    [(seed line, its copy)] of the Horizontal and Vertical lines)."""
    from .fwsketch import patternties
    C = dimtools._constraint
    own, lines = [], []
    for c in sketch.Constraints:
        if patternties.is_pole(c) and c.First in mapping and c.Second in mapping:
            own.append(patternties.alignment(c, mapping))
            continue
        if c.Type not in _COPYABLE or (c.Name or "").startswith("SWBlock:"):    # a block's hidden hold (reviewer 11-19)
            continue
        refs = [x for x in (c.First, c.Second, c.Third) if x is not None and x > -2000]
        if not refs or any(x not in mapping for x in refs if x >= 0) or not any(x >= 0 for x in refs):
            continue
        if any(x < 0 for x in refs):
            continue
        touch = patternties.touching(sketch, c, mapping)
        if touch is not None:
            if touch:
                own.append(C(*touch))
            continue
        args = [c.Type, mapping[c.First], c.FirstPos]
        if c.Second is not None and c.Second > -2000:
            args += [mapping[c.Second], c.SecondPos]
        if c.Type == "Symmetric" and c.Third is not None and c.Third > -2000:
            args += [mapping[c.Third], c.ThirdPos]
        if c.Type == "PointOnObject":
            args = args[:4]     # no point of the curve: with one FreeCAD refuses it, and the copy went without
        if c.Type in ("Equal", "Parallel", "Perpendicular", "Tangent") and c.FirstPos == 0 and c.SecondPos == 0:
            args = [c.Type, mapping[c.First], mapping[c.Second]]
        elif c.Type in ("Horizontal", "Vertical"):
            # a rotated copy is no longer horizontal or vertical: it keeps its turn from the
            # seed instead, so a fully defined seed gives fully defined instances (2025)
            if c.Second <= -2000 or c.Second == c.First and original[c.First].TypeId == "Part::GeomLineSegment":
                lines.append((c.First, mapping[c.First]))
            continue
        try:
            own.append(C(*args))
        except Exception as _fw_err:
            _fw_log("sketchpattern.py:220", _fw_err)
    equals = [C("Equal", g, n) for g, n in mapping.items() if patternties.has_equal(original[g])]
    return own, equals, lines


def _turned_by(a, b, degrees):
    """The Angle that holds line b to line a turned by degrees."""
    return dimtools._constraint("Angle", a, b, math.radians(degrees)) if degrees > 0 else \
        dimtools._constraint("Angle", b, a, math.radians(-degrees))


def _add_followers(sketch, angles):
    """Adds [(angle, k)] to the sketch. The first is the one spacing angle SolidWorks shows; the others are hidden followers,
    k times that one (fix305; <name>_t<n>: exprkeep takes them with it when it is deleted). FreeCAD solves the sketch
    several times for each expression it is given, so they go in before the other relations of the copies: 74 of them in a
    pattern of 16 rectangles took 8 s after those."""
    taken = {c.Name for c in sketch.Constraints}
    spacing = _free_name(sketch, SPACING_NAME)
    numbers = (n for n in range(1, len(taken) + len(angles) + 1) if "%s_t%d" % (spacing, n) not in taken)
    first = sketch.ConstraintCount
    for j, (angle, _k) in enumerate(angles):
        angle.Name = "%s_t%d" % (spacing, next(numbers)) if j else spacing
    sketch.addConstraint([angle for angle, _k in angles])
    if len(angles) < 2:
        return
    sketch.setVirtualSpace(list(range(first + 1, sketch.ConstraintCount)), True)
    # an angle that does not come back from radians as it went in is written again with every expression after it: last
    value = sketch.getDatum(first).Value
    order = sorted((sketch.getDatum(first + j).Value != angles[j][1] * value, j) for j in range(1, len(angles)))
    from .fwsketch import holdstill
    with holdstill.at_rest(sketch, len(order) if sketch.ConstraintCount > holdstill.MANY else 0):
        for _again, j in order:
            try:
                sketch.setExpression(".Constraints.%s" % angles[j][0].Name,
                                     ("%d * " % angles[j][1] if angles[j][1] != 1 else "") + ".Constraints.%s" % spacing)
            except Exception as _fw_err:
                _fw_log("sketchpattern.py:follower", _fw_err)


def learn_checked(sketch, trials, about=None):
    """What the first of the trials finds whose copy proves to follow the original. trials: functions of a hidden copy of
    the sketch, as patternties.learn returns. Whether a relation is spare is for FreeCAD's solver to say, and its rank test
    can be wrong for the numbers of one place: then the copy is tried in another place."""
    first = None
    for trial in trials:
        held = []
        drop = _learn_template(sketch, lambda tmp: (lambda found, ok: held.append(ok) or found)(*trial(tmp)), about)
        if held and held[0]:
            return drop
        first = drop if first is None else first
    return first


def _learn_rigid(sketch, entities, centre, step, dim_radius, centre_point):
    """What each copy goes without and the ties it needs (patternties.learn), found on one copy turned by step."""
    import Part
    from .fwsketch import patternties
    C = dimtools._constraint
    cx, cy = centre
    if math.hypot(cx, cy) < 1e-9:
        centre_ref = (-1, 1)
    elif centre_point is not None and centre_point[0] > -3:
        centre_ref = (int(centre_point[0]), int(centre_point[1]))
    else:
        centre_ref = (sketch.addGeometry(Part.Point(App.Vector(cx, cy, 0)), True), 1)

    def skeleton(mapping):
        """The two spokes, the radius and the angle between them."""
        ag, apos = patternties.anchor(sketch, entities, anchor(sketch, entities[0]), centre)
        a0 = sketch.getPoint(ag, apos)
        radius = math.hypot(a0.x - cx, a0.y - cy)
        if radius <= 1e-9:
            return None
        spokes = [sketch.addGeometry(Part.LineSegment(App.Vector(cx, cy, 0), sketch.getPoint(g, apos)), True)
                  for g in (ag, mapping[ag])]
        for line, g in zip(spokes, (ag, mapping[ag])):
            sketch.addConstraint([C("Coincident", line, 1, *centre_ref), C("Coincident", line, 2, g, apos)])
        sketch.addConstraint([C("Equal", *spokes), _turned_by(spokes[0], spokes[1], step)])
        return centre_ref, (ag, apos), int(dim_radius and patternties.takes(sketch, [C("Distance", spokes[0], radius)]))

    return patternties.learn(
        sketch, entities, App.Placement(App.Vector(), App.Rotation(App.Vector(0, 0, 1), step), App.Vector(cx, cy, 0)),
        lambda mapping, original: _relations_of(sketch, mapping, original)[:2], skeleton,
        lambda a, b: _turned_by(a, b, step),
        lambda first: _search_resized(sketch, first, DROPPABLE_RIGID, entities, []),
        lambda: patternties.turned(sketch.getPoint(*centre_ref), step))


def make_pattern(sketch, entities, centre, count, total_deg, equal=True, reverse=False,
                 dim_radius=True, dim_spacing=True, skip=(), centre_point=None, _learn=False, _rigid=None):
    """Adds count-1 rotated copies of entities about centre (sketch x, y); returns the
    new geometry ids per instance ([] for an instance in skip: SolidWorks' Instances to Skip,
    numbered 1 .. count-1 from the original; its site keeps its spoke, so the spacing holds)."""
    C = dimtools._constraint
    import Part
    from .fwsketch import helpers as _helpers, patternties
    entities = _helpers.with_helpers(sketch, [g for g in entities if g >= 0])   # an arc slot's centre line comes along (reviewer 11-19)
    _first_geo = sketch.GeometryCount
    entities = [g for g in sorted(set(entities)) if g >= 0]
    if not entities or count < 2:
        return []
    first_new = len(sketch.Constraints)
    names = patternties.Names(sketch)
    step = _spacing(count, total_deg, equal) * (-1 if reverse else 1)
    skip = {int(k[0] if isinstance(k, (tuple, list)) else k) for k in skip} - {0}
    from . import textwhole
    plain, texts = textwhole.apart(sketch, entities)
    if texts:       # a text's copies are texts: relations between hundreds of letter curves took minutes
        made = make_pattern(sketch, plain, centre, count, total_deg, equal, reverse, dim_radius, dim_spacing, skip,
                            centre_point) if plain else [[] for _k in range(count - 1)]
        for k in range(1, count):
            if k not in skip:
                turn = App.Rotation(App.Vector(0, 0, 1), k * step)
                made[k - 1] = list(made[k - 1]) + textwhole.copies(
                    sketch, texts, App.Placement(App.Vector(), turn, App.Vector(centre[0], centre[1], 0)))
        return made
    rigid = App.ParamGet(GENERAL).GetBool(RIGID_KEY, False) if _rigid is None else _rigid
    rigid = rigid and dim_spacing               # the turns follow the spacing dimension
    if rigid:
        entities = patternties.with_poles(sketch, entities, count - 1 - len(skip))
    drop = set()
    about = list(entities) + ([int(centre_point[0])] if centre_point is not None else [])
    # which relations every copy goes without, and the ties it needs besides, is found once, on a small pattern in a hidden
    # copy of the sketch, before the sketch gets its first copy. The search over the whole pattern was what took minutes
    # (review 1119 pat2)
    if rigid:
        turned = step if 5.0 < abs(step) < 175.0 else math.copysign(60.0, step)      # not on or opposite to the seed
        drop = learn_checked(sketch, [lambda tmp, a=a: _learn_rigid(tmp, entities, centre, a, dim_radius, centre_point)
                                      for a in [turned] + [math.copysign(a, step) for a in (47.0, 71.0, 33.0)]], about)
    elif count > 2 and not _learn:
        drop = _learn_template(sketch, lambda tmp: make_pattern(
            tmp, entities, centre, 3, 2 * abs(step), True, step < 0, dim_radius, dim_spacing, (), None,
            _learn=True, _rigid=False), about)
    tags = []                                    # (index in cons, template key) of the trial's last copy
    learnt = {}                                  # constraint index: template key
    gap_ids = []                                 # gap angles to tie to the spacing, after the clean-up
    followers = []                               # (angle, k): the rigid turns, k times the spacing
    spacing_name = None
    cx, cy = centre
    at_origin = abs(cx) < 1e-9 and abs(cy) < 1e-9
    cons = []
    if at_origin:
        centre_ref = (-1, 1)
    elif centre_point is not None:
        # SolidWorks: the pattern goes round the picked point itself, so it follows that point
        # (fix305: a second point of its own, tied to nothing, let the picked one walk away)
        centre_ref = (int(centre_point[0]), int(centre_point[1]))
    else:
        centre_ref = (sketch.addGeometry(Part.Point(App.Vector(cx, cy, 0)), True), 1)
    ag, apos = anchor(sketch, entities[0])
    if rigid:
        ag, apos = patternties.anchor(sketch, entities, (ag, apos), centre)
    a0 = sketch.getPoint(ag, apos)
    radius = math.hypot(a0.x - cx, a0.y - cy)
    instances = []
    locks = []                                   # (seed line, its copy, k): H/V lines turned
    sites = []                                   # (k, mapping or None)
    original = sketch.Geometry
    for k in range(1, count):
        turn = App.Placement(App.Vector(), App.Rotation(App.Vector(0, 0, 1), step * k), App.Vector(cx, cy, 0))
        if k in skip:
            sites.append((k, None, turn))
            instances.append({})
            continue
        mapping = {}
        for g in entities:
            copy = original[g].copy()
            copy.transform(turn.toMatrix())
            mapping[g] = sketch.addGeometry(copy, sketch.getConstruction(g))
        instances.append(mapping)
        sites.append((k, mapping, turn))
        own, equals, turned_lines = _relations_of(sketch, mapping, original)
        locks += [(g, n, k) for g, n in turned_lines]
        rel = own + equals
        for p, c in enumerate(rel):
            if ("r", p) in drop:
                continue
            if k == count - 1:
                tags.append((len(cons), ("r", p)))
            cons.append(names.copy(c))
    if radius > 1e-9:
        anchors = [(ag, apos)] + [(m[ag], apos) if m else None for _k, m, _t in sites]
        lines = []
        for k, a in enumerate(anchors):
            if a is not None:
                end = sketch.getPoint(*a)
            else:                                # a skipped site: the spoke alone holds it
                end = sites[k - 1][2].multVec(App.Vector(a0.x, a0.y, 0))
            line = sketch.addGeometry(Part.LineSegment(App.Vector(cx, cy, 0), App.Vector(end.x, end.y, 0)), True)
            lines.append(line)
            cons.append(names.line(C("Coincident", line, 1, centre_ref[0], centre_ref[1])))
            if a is not None:
                cons.append(names.line(C("Coincident", line, 2, a[0], a[1])))
        anchors = [(line, 2) for line in lines]      # the spoke ends: skipped sites included
        for line in lines[1:]:
            cons.append(names.line(C("Equal", lines[0], line)))
        if dim_radius:
            cons.append(C("Distance", lines[0], radius))
        base = len(sketch.Constraints)
        if not rigid or len(lines) < 2:          # rigid: after the angles (_add_followers)
            sketch.addConstraint(cons)
            learnt = {base + j: key for j, key in tags}
            tags = []
            cons = []
        if dim_spacing and len(lines) > 1:
            # one spacing dimension, between the first two spokes; the other gaps follow it through
            # Equal construction chords (equal chords on equal spokes are equal angles), and each
            # turned H/V line keeps its angle to its own spoke. No expressions: setting one cost a
            # full redraw each and a 12-copy pattern took minutes (review 1119 pat2)
            gaps = []                            # (index in cons) of the gap angles after the first
            first_angle = len(sketch.Constraints)
            for k in range(1, len(lines)):
                a, b = (lines[k - 1], lines[k]) if step > 0 else (lines[k], lines[k - 1])
                gap = C("Angle", a, 1, b, 1, math.radians(abs(step)))
                if rigid:
                    followers.append((gap, 1))
                    continue
                if k > 1:
                    gaps.append(len(cons))
                cons.append(gap)
            geo = sketch.Geometry
            seen = {}
            if rigid:
                # SolidWorks: each instance is the seed turned, so a copy keeps its turn from the
                # seed, not from its own spoke (a spoke follows the seed about the centre while an
                # H/V seed stays put, and a free seed line turned without its copies). From the seed itself, not from
                # the copy before: a copy deleted later takes nothing from the ones after it
                locks = []
                made = {k: mapping for k, mapping, _t in sites if mapping is not None}
                entity_of = lambda k, q: entities[q] if not k else made[k][entities[q]]

                def turn(a, b, k):
                    followers.append((_turned_by(a, b, step * k), k))

                for k in made:
                    for q, g in enumerate(entities):
                        if dimtools._kind(original[g]) != "line" or ("t", q) in drop:
                            continue
                        turn(g, made[k][g], k)
                ends = patternties.hold(sketch, [key[1] for key in drop if key[0] == "tie"], entity_of, list(made), centre_ref,
                                        lambda a, b: cons.append(names.tie(C("Equal", a, b))), turn, names)
                cons += ends
            for g, n, k in locks:
                q = seen.get(k, 0)
                seen[k] = q + 1
                if ("l", q) in drop:
                    continue
                if k == count - 1:
                    tags.append((len(cons), ("l", q)))
                spoke = lines[k]
                du = geo[spoke].EndPoint - geo[spoke].StartPoint
                dw = geo[n].EndPoint - geo[n].StartPoint
                pos = 1
                if du.x * dw.x + du.y * dw.y < 0:
                    # measured from the line's other end, so the angle stays within 90 degrees:
                    # at 180 FreeCAD's angle wraps and the solver fails on a spacing edit
                    dw, pos = -dw, 2
                between = math.atan2(du.x * dw.y - du.y * dw.x, du.x * dw.x + du.y * dw.y)
                if between >= 0:
                    cons.append(C("Angle", spoke, 1, n, pos, between))
                else:
                    cons.append(C("Angle", n, pos, spoke, 1, -between))
            if rigid:
                _add_followers(sketch, followers)
                sketch.addConstraint(cons)
                cons = []
            else:
                base = len(sketch.Constraints)
                sketch.addConstraint(cons)
                learnt.update({base + j: key for j, key in tags})
                tags = []
                cons = []
                spacing_name = _free_name(sketch, SPACING_NAME)
                sketch.renameConstraint(first_angle, spacing_name)
                # the other gaps follow the named one through expressions, set once the clean-up has
                # run: a delete below an expression meant moving every expression, one recompute each
                # (review 1119 pat2)
                gap_ids = [base + j for j in gaps]
        elif equal and len(anchors) > 2:
            # no spacing dimension, yet the spacing stays equal (tester SK9-08: a radius edit
            # left 42/48 degree gaps): construction chords between neighbours are Equal; on equal
            # spokes, equal chords mean equal angles
            chords = []
            pairs = list(zip(anchors, anchors[1:]))
            if abs(abs(total_deg) - 360.0) < 1e-9:
                pairs.append((anchors[-1], anchors[0]))      # full circle: the closing gap too
            for (g1, p1), (g2, p2) in pairs:
                e1 = sketch.getPoint(g1, p1)
                e2 = sketch.getPoint(g2, p2)
                ch = sketch.addGeometry(Part.LineSegment(App.Vector(e1.x, e1.y, 0), App.Vector(e2.x, e2.y, 0)), True)
                chords.append(ch)
                cons.append(names.line(C("Coincident", ch, 1, g1, p1)))
                cons.append(names.line(C("Coincident", ch, 2, g2, p2)))
            for ch in chords[1:]:
                cons.append(names.line(C("Equal", chords[0], ch)))
            sketch.addConstraint(cons)
            cons = []
    elif cons:
        base = len(sketch.Constraints)
        sketch.addConstraint(cons)
        learnt = {base + j: key for j, key in tags}
    if _learn:
        # on the trial only spare Equals go: a copy that keeps all its corners joined and its turn
        # solves reliably; with a corner left to the lengths the spacing could not be edited
        return {learnt[i] for i in _search(sketch, first_new, LEARNT) if i in learnt}
    gone = drop_redundant(sketch, first_new, DROPPABLE_RIGID if rigid else DROPPABLE) or []
    if spacing_name and gap_ids:
        import bisect
        gone = sorted(gone)
        hidden = []
        for i in gap_ids:
            if i in gone:
                continue
            try:
                j = i - bisect.bisect_left(gone, i)
                # fix305: SolidWorks shows the one spacing angle; the other gaps are hidden followers
                # (<name>_t<k>: exprkeep takes them with it when it is deleted)
                sketch.renameConstraint(j, _free_name(sketch, "%s_t%d" % (spacing_name, j)))
                hidden.append(j)
                sketch.setExpression(".Constraints[%d]" % j, ".Constraints.%s" % spacing_name)
            except Exception as _fw_err:
                _fw_log("sketchpattern.py:gap expression", _fw_err)
        if hidden:
            try:
                sketch.setVirtualSpace(hidden, True)
            except Exception as _fw_err:
                _fw_log("sketchpattern.py:gap hide", _fw_err)
    _helpers.hide_new(sketch, _first_geo)
    patternties.hide(sketch, names)
    sketch.solve()
    if rigid and _redundant(sketch):
        # the turns, now read from the spacing's expression, can show one more relation to be spare
        _delete_many(sketch, _search(sketch, first_new, DROPPABLE_RIGID))
        sketch.solve()
    return [sorted(m.values()) for m in instances]


class CircularPatternPage(sketchtoolpm.ToolPage):
    TITLE = "Circular Pattern"
    ICON = "SKETCH_CIR_PATTERN"
    PIXMAP = "Sketcher_Rotate"
    TRANSACTION = "Circular Sketch Pattern"
    KIND = "circular"
    LOOK_PICKED = LOOK_NEW = True
    STATE = ("cx", "cy", "reverse", "count", "angle", "equal", "dim_radius", "dim_spacing", "show_count")

    def build(self):
        p = _params()
        # the sketch as the page found it: Cancel and every new preview go back to exactly this
        # (an aborted history entry alone left an earlier preview behind, tester SK9-09)
        self._original = (len(self.sketch.Geometry), len(self.sketch.Constraints))
        self.entities = []
        self.instances = []
        self.skip = []                   # [(k,)]: instance k (1 .. count-1) left out
        self.skip_active = False
        self._filling = True
        g = self.group("Parameters")
        # SolidWorks' centre box: click it, then a point (or an arc/circle: its centre) to pattern about
        self.centre_active = False
        self.centre_box = QtWidgets.QListWidget(g.body)
        self.centre_box.setObjectName("SWPatternCentre")
        self.centre_box.setFixedHeight(26)
        self.centre_box.setToolTip("Center: click here, then a point, an arc or a circle to pattern about")
        self.centre_box.addItem("Point1@Origin")
        self.centre_box.installEventFilter(self)
        g.content.addWidget(self.centre_box)
        form = QtWidgets.QFormLayout()
        self.cx = self._number(g, 0.0, " mm", -1e6, 1e6, "Center X")
        self.cy = self._number(g, 0.0, " mm", -1e6, 1e6, "Center Y")
        self.reverse = QtWidgets.QCheckBox("Reverse direction", g.body)
        self.count = QtWidgets.QSpinBox(g.body)
        self.count.setRange(2, 1000)
        self.count.setValue(p.GetInt("Instances", 4))
        self.count.setToolTip("Number of instances, the original included")
        self.angle = self._number(g, p.GetFloat("Angle", 360.0), "°", -360.0, 360.0, "Total angle")
        self.equal = QtWidgets.QCheckBox("Equal spacing", g.body)
        self.equal.setChecked(p.GetBool("EqualSpacing", True))
        # SolidWorks' Radius and Arc Angle: where the centre is, seen from the entities (fix67);
        # changing them moves the centre, moving the centre changes them
        self.radius = self._number(g, 0.0, " mm", 0.0, 1e6, "Radius")
        self.radius.setObjectName("SWCircularPatternRadius")
        self.arc_angle = self._number(g, 0.0, "°", -360.0, 360.0, "Arc Angle")
        self.arc_angle.setObjectName("SWCircularPatternArcAngle")
        form.addRow("Center X:", self.cx)
        form.addRow("Center Y:", self.cy)
        form.addRow("Radius:", self.radius)
        form.addRow("Arc Angle:", self.arc_angle)
        g.content.addLayout(form)
        g.content.addWidget(self.reverse)
        form = QtWidgets.QFormLayout()
        form.addRow("Angle:", self.angle)
        form.addRow("Instances:", self.count)
        g.content.addLayout(form)
        g.content.addWidget(self.equal)
        self.dim_radius = QtWidgets.QCheckBox("Dimension radius", g.body)
        self.dim_radius.setChecked(p.GetBool("DimensionRadius", True))
        self.dim_spacing = QtWidgets.QCheckBox("Dimension angular spacing", g.body)
        self.dim_spacing.setChecked(p.GetBool("DimensionSpacing", True))
        self.show_count = QtWidgets.QCheckBox("Display instance count", g.body)
        self.show_count.setChecked(p.GetBool("DisplayCount", True))
        for box in (self.dim_radius, self.dim_spacing, self.show_count):
            g.content.addWidget(box)
        self.callout = QtWidgets.QLabel("", g.body)
        self.callout.setObjectName("SWToolInfo")
        g.content.addWidget(self.callout)
        self.view_callout = None
        try:                # SolidWorks' callout in the view by the pattern: Instances / Spacing, click to type
            from . import filletpm
            view = filletpm._view_widget()
            if view is not None:
                self.view_callout = filletpm.Callout(self, view)
                self.view_callout.setObjectName("SWPatternCallout")
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: pattern callout: %s\n" % error)
        g = self.group("Entities to Pattern")
        self.list = QtWidgets.QListWidget(g.body)
        self.list.setObjectName("SWSelectedEntities")
        self.list.setFixedHeight(56)
        g.content.addWidget(self.list)
        g = self.group("Instances to Skip")
        self.skip_list = QtWidgets.QListWidget(g.body)
        self.skip_list.setObjectName("SWSkipInstances")
        self.skip_list.setFixedHeight(56)
        self.skip_list.setToolTip("Click here, then click the instances to skip in the view; "
                                  "double-click an entry to bring it back")
        self.skip_list.installEventFilter(self)
        self.list.installEventFilter(self)
        self.skip_list.itemDoubleClicked.connect(self._unskip)
        g.content.addWidget(self.skip_list)
        for w in (self.cx, self.cy, self.angle, self.count):
            w.setKeyboardTracking(False)
            w.valueChanged.connect(self.changed)
        for w in (self.radius, self.arc_angle):
            w.setKeyboardTracking(False)
            w.valueChanged.connect(self._polar_changed)
        for box in (self.reverse, self.equal, self.dim_radius, self.dim_spacing, self.show_count):
            box.toggled.connect(self.changed)
        self._filling = False
        self.observer = sketchtoolpm.PickObserver(self)
        Gui.Selection.addObserver(self.observer)
        self._filling = True        # one preview of all the picks, not one after each
        try:
            for sub in relationspm.picked_subs(self.sketch):
                self.picked(sub)
        finally:
            self._filling = False
        if self.entities:
            self.changed()
        from .sketchmove import _FreeClick
        self.free = _FreeClick(self)          # clicks in the view while Instances to Skip is active
        _from_edit(self)

    def begin(self):
        was = self._open
        super().begin()
        if not was:
            from . import patternedit
            patternedit.take_out(self)

    # --- Instances to Skip (as Linear Pattern) ----------------------------------------------------
    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide can hand a filter a stale wrapper (QLayoutItem) instead of the event
        try:
            return self._fw_filter259(obj, event)
        except Exception as exc:
            import FreeCAD
            FreeCAD.Console.PrintWarning("FreeCAD event filter sketchpattern.py: %s\n" % exc)
            return False

    def _fw_filter259(self, obj, event):
        if event.type() in (QtCore.QEvent.FocusIn, QtCore.QEvent.MouseButtonPress):
            if obj is getattr(self, "centre_box", None):
                self._centre_on(True)
            elif obj is getattr(self, "skip_list", None):
                self._centre_on(False)
                self._skip_box(True)
            elif obj is getattr(self, "list", None):
                self._centre_on(False)
                self._skip_box(False)
        return False

    def _centre_on(self, on):
        self.centre_active = bool(on)
        box = self.centre_box
        box.setProperty("swActive", self.centre_active)
        box.style().unpolish(box)
        box.style().polish(box)

    def _centre_picked(self, item):
        """A point, the origin, or an arc/circle (its centre) becomes the pattern's centre."""
        from . import sketchtoolpm as _stp
        g, pos = item.geo, item.pos
        if g == -1 and pos in (1, relationspm.START):
            q, name = App.Vector(0, 0, 0), "Point1@Origin"
        else:
            if pos not in (1, 2, 3):
                if g >= 0 and dimtools._kind(self.sketch.Geometry[g]) in ("circle", "arc"):
                    pos = 3
                elif g >= 0 and dimtools._kind(self.sketch.Geometry[g]) == "point":
                    pos = 1
                else:
                    return False
            try:
                q = self.sketch.getPoint(g, pos)
            except Exception:
                return False
            name = getattr(item, "name", "") if item.pos in (1, 2, 3) else ""
            if not name.startswith("Point"):
                name = _stp.point_name(self.sketch, g, pos) if g >= 0 else "Point"
        self.centre_box.clear()
        self.centre_box.addItem(name)
        # fix305: known before Center X/Y change, so the pattern their change makes goes round this point
        from . import patternedit
        g = patternedit.outside(self, g)
        self.centre_point = (g, pos, q.x, q.y) if g is not None and (g >= 0 or g <= -3) else None
        self.cx.setValue(q.x)
        self.cy.setValue(q.y)
        self._centre_on(False)
        return True

    def _centre_point(self):
        """(geo, pos) of the picked centre point while Center X/Y still say where it is."""
        cp = getattr(self, "centre_point", None)
        tol = max(1e-6, 0.6 * 10.0 ** -self.cx.decimals())     # fix305: Center X/Y show 3 decimals
        if cp is None or abs(cp[2] - self.cx.value()) > tol or abs(cp[3] - self.cy.value()) > tol:
            return None
        return cp[:2]

    def _skip_box(self, on):
        self.skip_active = bool(on)
        for box, active in ((self.skip_list, self.skip_active), (self.list, not self.skip_active)):
            box.setProperty("swActive", active)
            box.style().unpolish(box)
            box.style().polish(box)

    def wants_point(self):
        return self.skip_active and bool(self.entities)

    def point_picked(self, point, item):
        self._skip_clicked(point.x, point.y)

    def follow(self, point):
        pass

    def sites(self):
        """{k: (x, y)} where instance k's anchor goes (0 = the original)."""
        if not self.entities:
            return {}
        g, pos = anchor(self.sketch, self.entities[0])
        try:
            a0 = self.sketch.getPoint(g, pos)
        except Exception:
            return {}
        cx, cy = self.cx.value(), self.cy.value()
        step = _spacing(self.count.value(), self.angle.value(), self.equal.isChecked()) * \
            (-1 if self.reverse.isChecked() else 1)
        out = {}
        for k in range(self.count.value()):
            t = math.radians(step * k)
            dx, dy = a0.x - cx, a0.y - cy
            out[k] = (cx + dx * math.cos(t) - dy * math.sin(t), cy + dx * math.sin(t) + dy * math.cos(t))
        return out

    def _skip_clicked(self, x, y):
        where = self.sites()
        if len(where) < 2:
            return
        best = min(where, key=lambda k: math.hypot(where[k][0] - x, where[k][1] - y))
        gap = min(math.hypot(where[0][0] - where[k][0], where[0][1] - where[k][1]) for k in where if k) or 1.0
        if best == 0 or math.hypot(where[best][0] - x, where[best][1] - y) > 0.5 * gap:
            return
        key = (best,)
        if key in self.skip:
            self.skip.remove(key)
        else:
            self.skip.append(key)
        self._fill_skip()
        self.changed()

    def _fill_skip(self):
        self.skip_list.clear()
        for (k,) in sorted(self.skip):
            self.skip_list.addItem("Instance %d" % (k + 1))

    def _unskip(self, item):
        row = self.skip_list.row(item)
        keys = sorted(self.skip)
        if 0 <= row < len(keys):
            self.skip.remove(keys[row])
            self._fill_skip()
            self.changed()

    def _number(self, g, value, suffix, low, high, tip):
        box = unitbox.UnitSpinBox(g.body)
        box.setRange(low, high)
        box.setDecimals(3)
        box.setSuffix(suffix)
        box.setValue(value)
        box.setToolTip(tip)
        return box

    def picked(self, sub):
        item = sketchtoolpm.item_of(self.sketch, sub)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("sketchpattern.py:552", _fw_err)
        if item is not None and self.centre_active:
            self._centre_picked(item)
            return
        if item is not None and item.geo >= 0 and self.wants_point():
            g, pos = (item.geo, item.pos) if item.pos in (1, 2, 3) else anchor(self.sketch, item.geo)
            self.point_picked(self.sketch.getPoint(g, pos), item)      # Instances to Skip
            return
        from . import patternedit
        geo = patternedit.outside(self, item.geo) if item is not None else None
        if geo is None or geo < 0 or geo in self.entities:
            return
        if self.instances and item.geo >= self._base:
            return          # a copy: not a pattern entity
        if item.pos not in (relationspm.NONE,) and dimtools._kind(self.sketch.Geometry[item.geo]) != "point":
            return          # an end point: pick the entity itself
        self.entities.append(geo)
        self.list.addItem(_entity_name(self.sketch, item.geo))
        self.changed()

    def selection_changed(self):
        pass

    def undo_work(self, refresh=True):
        super().undo_work(refresh)
        orig = getattr(self, "_original", None)
        if orig is None or getattr(self, "_edit_record", None) is not None:
            return              # (editing: the old pattern is back, see patternedit.take_out)
        sk = self.sketch
        try:
            extra = list(range(orig[0], len(sk.Geometry)))
            if extra:
                sk.delGeometries(extra)
            for i in range(len(sk.Constraints) - 1, orig[1] - 1, -1):
                sk.delConstraint(i)
            if extra or len(sk.Constraints) != orig[1]:
                sk.solve()
                sketchtoolpm._refresh(sk)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Circular Pattern clean-up: %s\n" % error)

    def _anchor_point(self):
        if not self.entities:
            return None
        try:
            g, pos = anchor(self.sketch, sorted(set(self.entities))[0])
            return self.sketch.getPoint(g, pos)
        except Exception:
            return None

    def _show_polar(self):
        """Radius and Arc Angle from the centre boxes."""
        a = self._anchor_point()
        if a is None:
            return
        r = math.hypot(a.x - self.cx.value(), a.y - self.cy.value())
        ang = math.degrees(math.atan2(a.y - self.cy.value(), a.x - self.cx.value())) if r > 1e-9 else 0.0
        self._filling = True
        try:
            self.radius.setValue(r)
            self.arc_angle.setValue(ang)
        finally:
            self._filling = False

    def _polar_changed(self, *args):
        """Radius or Arc Angle typed: the centre moves, the entities stay."""
        if self._filling:
            return
        a = self._anchor_point()
        if a is None:
            return
        r, t = self.radius.value(), math.radians(self.arc_angle.value())
        self._filling = True
        try:
            self.cx.setValue(a.x - r * math.cos(t))
            self.cy.setValue(a.y - r * math.sin(t))
        finally:
            self._filling = False
        self.changed()

    def changed(self, *args):
        if self._filling:
            return
        from . import patternedit
        self.undo_work(refresh=not self.entities or patternedit.unchanged(self))      # else the new preview draws it
        self._show_polar()
        self.instances = []
        if not self.entities:
            self.callout.setText("")
            self._show_view_callout()
            return
        if patternedit.unchanged(self):
            self.show_note("")
            self._show_counts()     # the pattern in the sketch is the one the page shows
            return
        self.begin()
        self._base = len(self.sketch.Geometry)
        try:
            self.instances = make_pattern(self.sketch, self.entities,
                                          (patternedit.value(self, "cx"), patternedit.value(self, "cy")),
                                          self.count.value(), patternedit.value(self, "angle"), self.equal.isChecked(),
                                          self.reverse.isChecked(), self.dim_radius.isChecked(),
                                          self.dim_spacing.isChecked(),
                                          [k for k in self.skip if k[0] < self.count.value()],
                                          self._centre_point())
        except Exception as error:
            self.show_note("Could not pattern: %s" % error, True)
            return
        sketchtoolpm.settle(self.sketch, True)      # make_pattern ends with a solve
        bad = list(self.sketch.ConflictingConstraints) + list(self.sketch.RedundantConstraints)
        self.show_note("The pattern over-defines the sketch." if bad else "", bool(bad))
        self._show_counts()

    def _show_counts(self):
        spacing = _spacing(self.count.value(), self.angle.value(), self.equal.isChecked())
        self.callout.setText("Instances: %d   Spacing: %s°" % (self.count.value(), _num(spacing))
                             if self.show_count.isChecked() else "")
        self._show_view_callout(spacing)

    def _show_view_callout(self, spacing=None):
        c = self.view_callout
        if c is None:
            return
        a = self._anchor_point() if self.entities and self.show_count.isChecked() else None
        if a is None:
            # Detach both setters before hiding the focused editor. A late
            # editingFinished must not apply to a different selection.
            c.set_rows([], None)
            return
        if spacing is None:
            spacing = _spacing(self.count.value(), self.angle.value(), self.equal.isChecked())
        c.set_rows([("Instances", float(self.count.value()), "", self.set_instances),
                    ("Spacing", spacing, "°", self.set_spacing)], self.sketch.getGlobalPlacement().multVec(a))

    def set_instances(self, value):
        """The callout's Instances, typed: the PM's Instances box follows."""
        self.count.setValue(int(round(value)))

    def set_spacing(self, value):
        """The callout's Spacing, typed: the Angle that gives it (with Equal spacing, over the instances)."""
        n, total = self.count.value(), self.angle.value()
        if not self.equal.isChecked() or n < 2:
            self.angle.setValue(value)
        elif abs(abs(total) - 360.0) < 1e-9 and abs(value * n) <= 360.0 + 1e-9:
            self.angle.setValue(value * n)
        else:
            self.angle.setValue(value * (n - 1))

    def accept(self):
        if self._take_pattern_edits([self.view_callout] if self.view_callout is not None else []):
            return super().accept()
        return False

    def finish(self):
        from . import patternedit
        if patternedit.unchanged(self):
            return
        patternedit.remember(self)
        p = _params()
        p.SetInt("Instances", self.count.value())
        p.SetFloat("Angle", self.angle.value())
        p.SetBool("EqualSpacing", self.equal.isChecked())
        p.SetBool("DimensionRadius", self.dim_radius.isChecked())
        p.SetBool("DimensionSpacing", self.dim_spacing.isChecked())
        p.SetBool("DisplayCount", self.show_count.isChecked())

    def closing(self):
        c, self.view_callout = getattr(self, "view_callout", None), None
        if c is not None:
            try:
                c.timer.stop()
                c.set_rows([], None)
                c.deleteLater()
            except Exception as _fw_err:
                _fw_log("sketchpattern.py:707", _fw_err)
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("sketchpattern.py:711", _fw_err)
        self.observer.page = None
        free = getattr(self, "free", None)
        if free is not None:
            try:
                free.detach()
            except Exception as _fw_err:
                _fw_log("sketchpattern.py:718", _fw_err)


def _from_edit(page):
    """Edit Linear/Circular Pattern opened this page: its old settings and seed come back."""
    from . import patternedit
    rec = patternedit._pending
    if rec is None or rec.get("kind") != page.KIND:
        return
    page._filling = True
    try:
        patternedit.apply_state(page, rec)
    finally:
        page._filling = False
    patternedit.opened(page, rec)
    page.changed()


def _entity_name(sketch, geo):
    return relationspm._entity_names(sketch.Geometry)[geo]


def _num(v):
    return ("%.3f" % v).rstrip("0").rstrip(".")


class CircularPatternCommand:
    def GetResources(self):
        return {"Pixmap": "Sketcher_Rotate", "MenuText": "Circular Sketch Pattern",
                "ToolTip": "Copies sketch entities around a center, tied by a radius and an angular spacing",
                "CmdType": "ForEdit"}

    def IsActive(self):
        return contextbar.sketch_in_edit() is not None

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is not None:
            sketchtoolpm.open_page(CircularPatternPage(sketch))


COMMAND = "SWStyle_CircularSketchPattern"


def register():
    try:
        from . import linearpattern, patternedit, ordinatealign
        linearpattern.register()
        ordinatealign.register()        # Tools > Dimensions > Align Ordinate (kept here with the other Tools menu adds)
        from . import sketchchamfer, fitsplinepm
        sketchchamfer.register()
        fitsplinepm.install()           # Constrained fit splines follow their source
        from . import sketchfirstlive
        sketchfirstlive.register()      # Sketch tab tools live with no sketch open
        from . import solidfirstlive
        solidfirstlive.register()       # Features tab buttons live in a part with no solid yet
        from . import sketchrepair
        sketchrepair.register()         # Repair Sketch inside a 2D sketch
        from . import sketchinktab
        sketchinktab.register()         # the Sketch Ink tab's Color flyout
        from . import dimensionpm
        dimensionpm.register()          # the Dimension PropertyManager (Value, Leaders, Other)
        from . import sketchpicture
        sketchpicture.register()        # Sketch Picture with its PropertyManager
        for name, kind, cls, menu in (
                ("SWStyle_EditLinearPattern", "linear", linearpattern.LinearPatternPage, "Edit Linear Pattern..."),
                ("SWStyle_EditCircularPattern", "circular", CircularPatternPage, "Edit Circular Pattern...")):
            if name not in Gui.listCommands():
                Gui.addCommand(name, patternedit.EditCommand(kind, cls, menu))
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Linear Sketch Pattern not added: %s\n" % error)
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, CircularPatternCommand())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (COMMAND, error))
