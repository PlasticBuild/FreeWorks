# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Move, Copy and Rotate Entities PropertyManagers.

Entities to Move/Copy/Rotate: the picked sketch entities. "Keep relations":
off (SolidWorks' default) breaks the relations and dimensions that tie the
entities to the rest of the sketch, so they really go where they are sent; on
keeps them and lets the sketch follow. Move and Copy take From/To (pick a base
point, then the point to send it to) or X/Y (the distances); Rotate takes a
centre (pick a point, or Centre X/Y: SolidWorks' "Rotate Point Defined") and
an angle. Every change shows at once; Repeat sends the entities the same
distance again (Copy: one more copy). The check keeps it, one Undo; the cross
takes it back.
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
import time

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets
from . import unitbox    # number boxes that take units and arithmetic (SolidWorks)

from . import contextbar, dimtools, relationspm, sketchtoolpm
from .widgets import alive
from . import geomkeep, textwhole

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/SketchMove"
GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
FOLLOW_KEY = "FwMoveKeepFollows"     # off: only Coincident ends follow (fix302); the solver settles the rest
_POSITION_DIMENSIONS = ("DistanceX", "DistanceY")


def _params():
    return App.ParamGet(PARAMS)


def rotate_follows_pointer():
    """Rotate Entities: once the centre is in, the entities turn with the pointer and a click sets the
    angle (SOLIDWORKS: set Angle, or drag in the graphics area). Off by default: User parameter
    .../Sketcher/General, FwRotateFollowPointer."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(
            "FwRotateFollowPointer", False)
    except Exception:
        return False


def _refs(c):
    if c.Type in ("Group", "Text"):
        try:
            from .fwsketch import groups263
            if groups263.carry_on():
                return groups263.refs(c)        # 26.3: every entity of the group, not only the first three
        except Exception as _fw_err:
            _fw_log("sketchmove.py:group refs", _fw_err)
    return [x for x in (c.First, c.Second, c.Third) if x is not None and x > -2000]


def _spell_out(sketch, entities):
    """A horizontal or vertical size of a whole line (a macro or an older file has it) is said between its two ends, as
    Smart Dimension says it: with one entity alone it looked like a point's distance from the origin, and went away."""
    constraints, found = sketch.Constraints, False
    for c in constraints:
        if c.Type in _POSITION_DIMENSIONS and c.First in entities and not c.FirstPos and c.Second <= _UNDEF:
            (c.First, c.FirstPos), (c.Second, c.SecondPos) = (c.First, 1), (c.First, 2)
            found = True
    if found:
        sketch.Constraints = constraints


def break_outside_relations(sketch, entities):
    """Deletes the constraints that tie entities to anything not in entities (origin and axes count
    as outside), and the position dimensions of single entity points; how many went."""
    inside = set(entities)
    doomed = []
    for i, c in enumerate(sketch.Constraints):
        refs = _refs(c)
        if not any(r in inside for r in refs):
            continue
        outside = any(r not in inside for r in refs)
        lone_position = c.Type in _POSITION_DIMENSIONS and len(refs) == 1
        lock = c.Type == "Block"
        if outside or lone_position or lock:
            doomed.append(i)
    for i in reversed(doomed):
        sketch.delConstraint(i)
    return len(doomed)


def _turned(sketch, entities, placement, in_place=False):
    """The entities moved by placement. in_place: for putting back over the originals, so each keeps
    its sketch state and Tag; otherwise plain copies, for adding as new geometry."""
    out = {}
    have = geomkeep.read(sketch) if in_place else sketch.Geometry
    for g in entities:
        geo = have[g].clone() if in_place else have[g].copy()
        geo.transform(placement.toMatrix())
        out[g] = geo
    return out


_UNDEF = -2000


def _quarter(placement):
    """(quarter turns 0-3 or None for another angle, the turn in radians) of placement about z."""
    import math
    r = placement.Rotation
    turn = r.Angle * (1.0 if r.Axis.z >= 0 else -1.0)
    q = math.degrees(turn) / 90.0
    return (int(round(q)) % 4 if abs(q - round(q)) < 1e-7 else None), turn


def _geo_point(geo, pos):
    if pos == 1:
        return geo.StartPoint
    if pos == 2:
        return geo.EndPoint
    if pos == 3:
        return geo.Center if hasattr(geo, "Center") else App.Vector(geo.X, geo.Y, 0)
    return None


def _turned_relations(items, placement, point):
    """The relations among turned entities, made to follow the turn (dimension review 11-19):
    items are (constraint, driving, name); point(geo, pos) gives a point where it is after the turn.
    A quarter turn swaps Horizontal/Vertical and DistanceX/DistanceY; another angle drops H/V,
    makes a DistanceX/Y an aligned Distance of the same size and turns a line's Angle."""
    C = dimtools._constraint
    k, turn = _quarter(placement)
    if k == 0:
        return list(items)
    out = []
    level = []      # (geo, "Horizontal"/"Vertical") of lines whose H/V another angle drops
    for c, driving, name in items:
        t, two = c.Type, c.Second not in (None, _UNDEF)
        if t in ("Horizontal", "Vertical"):
            if k is None or k == 2:
                if k == 2:
                    out.append((c, driving, name))
                elif not two:
                    level.append((c.First, t))
                continue
            n = "Vertical" if t == "Horizontal" else "Horizontal"
            c = C(n, c.First, c.FirstPos, c.Second, c.SecondPos) if two else C(n, c.First)
        elif t in ("DistanceX", "DistanceY") and two:
            a, b = point(c.First, c.FirstPos), point(c.Second, c.SecondPos)
            if a is None or b is None:
                continue
            if k is None:
                c = C("Distance", c.First, c.FirstPos, c.Second, c.SecondPos, (b - a).Length)
            else:
                n = t if k % 2 == 0 else ("DistanceY" if t == "DistanceX" else "DistanceX")
                v = (b.x - a.x) if n == "DistanceX" else (b.y - a.y)
                c = C(n, c.First, c.FirstPos, c.Second, c.SecondPos, v) if v >= 0 else \
                    C(n, c.Second, c.SecondPos, c.First, c.FirstPos, -v)
        elif t == "Angle" and not two and c.FirstPos == 0:
            c = C("Angle", c.First, c.Value + turn)       # a line's angle to the X axis turns with it
        out.append((c, driving, name))
    # the lines that were level or plumb keep their angles to each other: the first one is the
    # reference, the others are Parallel or Perpendicular to it, so a rotated rectangle stays a
    # rectangle (edit review 11-19 owner call; SolidWorks keeps the shape and turns it)
    seen = []
    for geo, t in level:
        if any(g == geo for g, _t in seen):
            continue
        if seen:
            ref, rt = seen[0]
            out.append((C("Parallel" if t == rt else "Perpendicular", ref, geo), True, ""))
        seen.append((geo, t))
    return out


def _add_relations(sketch, items):
    """Adds (constraint, driving, name) in one go, then sets the driven ones and the names."""
    if not items:
        return
    n0 = sketch.ConstraintCount
    sketch.addConstraint([c for c, _d, _n in items])
    for k, (_c, driving, name) in enumerate(items):
        try:
            if not driving:
                sketch.setDriving(n0 + k, False)
            if name:
                sketch.renameConstraint(n0 + k, name)
        except Exception as _fw_err:
            _fw_log("sketchmove.py:relations", _fw_err)


_TURNING = ("Horizontal", "Vertical", "DistanceX", "DistanceY", "Angle")


def move(sketch, entities, placement, keep_relations=False):
    """Moves entities by placement (sketch coordinates); their own relations follow a turn. True when they got all the
    way, False when the relations that are kept held them back; ValueError when these don't let them move at all."""
    from .fwsketch import helpers as _helpers
    entities = _helpers.with_all(sketch, entities)
    unmet = _unmet(sketch)
    was = _places(sketch.Geometry, entities)
    if not keep_relations:
        _spell_out(sketch, entities)
        break_outside_relations(sketch, entities)
    new = _turned(sketch, entities, placement, in_place=True)
    turned = []
    if _quarter(placement)[0] != 0:
        inside = set(entities)
        own = [i for i, c in enumerate(sketch.Constraints)
               if c.Type in _TURNING and _refs(c) and all(r in inside for r in _refs(c))]
        items = [(sketch.Constraints[i], sketch.Constraints[i].Driving, sketch.Constraints[i].Name) for i in own]
        turned = _turned_relations(items, placement,
                                   lambda g, pos: _geo_point(new[g], pos) if g in new else None)
        for i in reversed(own):
            sketch.delConstraint(i)
    ties = _outside_ties(sketch, entities) if keep_relations else []
    geos = geomkeep.read(sketch)
    for g, geo in new.items():
        geos[g] = geo
    sketch.Geometry = geos
    _add_relations(sketch, turned)
    _follow_ties(sketch, new, ties)
    if keep_relations and follows():
        _settle_outside(sketch, list(new))
    textwhole.moved(sketch, entities, placement)
    failed = sketch.solve() != 0
    if not keep_relations:
        return True
    # solved can also mean that the solver put everything back: held by its sizes to the origin, a shape stayed where
    # it was without a word
    wanted, now = _places(new, entities), _places(sketch.Geometry, entities)
    asked = _apart(was, wanted) > HELD
    broken = not unmet and (failed or _unmet(sketch))
    if asked and not unmet and (broken or _apart(now, wanted) > HELD) and _further(sketch, new, placement):
        return True
    if broken or asked and _apart(was, now) < HELD:
        raise ValueError("The relations and dimensions that are kept hold these entities where they are.")
    return _apart(now, wanted) < HELD


HELD = 1e-4      # mm: nearer than this is the same place
FURTHER = 0.4    # seconds for the second and third try


def _further(sketch, new, placement):
    """The solver looks for the rest of the sketch from where that rest is now, and gives up when it is far away: one side of
    a rounded rectangle, or a rectangle symmetric about a line that is not picked, stayed behind although nothing holds it.
    So the rest that hangs on the moved entities goes along first; then the entities are put on their places again and
    again. True when all are where they were sent and every relation is met; otherwise the sketch is as it was."""
    before = geomkeep.read(sketch)
    wanted = _places(new, new)
    end = time.monotonic() + FURTHER

    def there():
        return (sketch.solve() == 0 and _apart(_places(sketch.Geometry, new), wanted) < HELD and not _unmet(sketch))

    rest = _hanging_on(sketch, new)
    geos = geomkeep.read(sketch)
    for g in rest:
        geos[g].transform(placement.toMatrix())
    for k in range(60):
        for g, geo in new.items():
            geos[g] = geo
        sketch.Geometry = geos
        if there():
            return True
        if time.monotonic() > end:
            break
        geos = geomkeep.read(sketch)
    sketch.Geometry = before
    sketch.solve()
    return False


_JOINING = ("Coincident", "PointOnObject", "Tangent", "Symmetric", "InternalAlignment")


def _hanging_on(sketch, moved):
    """The entities that are joined to the moved ones where they touch, also over others; not what is fixed. Equal,
    Parallel or a dimension join nothing: a circle elsewhere with the same radius has no reason to go along."""
    groups = [[r for r in _refs(c) if r >= 0] for c in sketch.Constraints
              if c.Type in _JOINING or c.Type == "Perpendicular" and int(c.FirstPos)]
    fixed = {c.First for c in sketch.Constraints if c.Type == "Block"}
    seen, more = set(moved), True
    while more:
        more = False
        for group in groups:
            if any(r in seen for r in group) and not all(r in seen for r in group):
                seen.update(group)
                more = True
    return seen - set(moved) - fixed


def _places(geometry, entities):
    """The ends and centres of entities, and three points of a curve that has none."""
    out = []
    for g in entities:
        geo = geometry[g]
        ends = [p for p in _ends(geo) if p is not None]
        out += ends or [geo.value(geo.FirstParameter + (geo.LastParameter - geo.FirstParameter) * t) for t in (0, .3, .6)]
    return [App.Vector(p) for p in out]


def _apart(a, b):
    return max(((p - q).Length for p, q in zip(a, b)), default=0.0)


def _unmet(sketch):
    """How many relations and dimensions are not met: FreeCAD also calls a sketch solved whose solution only stopped
    getting better, and a spline with a relation or two to the rest was left out of shape then."""
    return sum(1 for i, c in enumerate(sketch.Constraints) if c.Driving and abs(sketch.calculateConstraintError(i)) > 1e-5)


def follows():
    try:
        return App.ParamGet(GENERAL).GetBool(FOLLOW_KEY, False)
    except Exception:
        return False


def _settle_outside(sketch, entities):
    """SolidWorks: with Keep relations the moved (or rotated) entities go exactly where they are sent and
    the rest of the sketch follows them through the kept relations and dimensions (On, Tangent, Parallel,
    a dimension to an unpicked point...). Without this the solver met them halfway: a rectangle On an
    outside line, moved 20 mm, stopped at 5 mm and tilted the line. Every point of the moved entities is
    held by temporary horizontal and vertical distances from the origin while the sketch solves; a hold
    the relations already give is dropped; if the rest cannot follow (fully defined, fixed), the holds
    all go and the solver settles it as before. Returns True when the moved entities stayed put."""
    import Sketcher
    from . import stretch
    geos = sketch.Geometry
    start = geomkeep.read(sketch)
    count = len(sketch.Constraints)
    same = {}                                    # point: the points Coincident with it
    for c in sketch.Constraints:
        if c.Type == "Coincident" and c.First is not None and c.Second is not None:
            a, b = (c.First, c.FirstPos), (c.Second, c.SecondPos)
            same.setdefault(a, set()).add(b)
            same.setdefault(b, set()).add(a)
    done = set()
    holds = []
    for g in entities:
        if not 0 <= g < len(geos):
            continue
        for pos in stretch._points_of(geos[g]):
            if (g, pos) in done:
                continue                         # one hold per point: two on a shared corner are redundant
            stack = [(g, pos)]
            while stack:
                q = stack.pop()
                if q not in done:
                    done.add(q)
                    stack.extend(same.get(q, ()))
            p = sketch.getPoint(g, pos)
            for kind, value in (("DistanceX", p.x), ("DistanceY", p.y)):
                holds.append(Sketcher.Constraint(kind, -1, 1, g, pos, value))
        if dimtools._kind(geos[g]) == "circle":
            # a circle is held by its centre alone: its size could give way instead of the rest following
            holds.append(Sketcher.Constraint("Radius", g, geos[g].Radius))
    # read every point first and add the holds in one go: each add solves, and a solve with only some
    # of them in pulled the rest back halfway before they were read
    if holds:
        try:
            sketch.addConstraint(holds)
        except Exception as _fw_err:
            _fw_log("sketchmove.py:hold", _fw_err)
    temp = list(range(count, len(sketch.Constraints)))
    blocked = {c.First for c in sketch.Constraints if c.Type == "Block" and c.First is not None and c.First >= 0}
    locked = {g: _ends(geos[g]) for g in blocked if 0 <= g < len(geos)}
    ok = False
    try:
        for _round in range(min(len(temp) + 1, 80)):    # a huge pick: settled as before past 80 solves
            result = sketch.solve()
            redundant = {i - 1 for i in sketch.RedundantConstraints}
            conflicting = {i - 1 for i in sketch.ConflictingConstraints}
            if result == 0 and not redundant and not conflicting:
                settled = geomkeep.read(sketch)
                # a Blocked (Fix) entity never follows: FreeCAD's solver let one slide here
                ok = all(_same(_ends(settled[g]), e) for g, e in locked.items())
                break
            if conflicting:
                break                            # the rest cannot follow
            drop = [i for i in temp if i in redundant]
            if not drop:
                break
            # one at a time: of two holds that say the same, dropping both leaves the point free
            for i in drop[-1:]:
                sketch.delConstraint(i)
                temp = [t - (t > i) for t in temp if t != i]
    finally:
        for i in sorted(temp, reverse=True):
            try:
                sketch.delConstraint(i)
            except Exception as _fw_err:
                _fw_log("sketchmove.py:unhold", _fw_err)
    if ok:
        # a delete re-solves from the geometry before the holds: the settled one goes back in
        sketch.Geometry = settled
    else:
        sketch.Geometry = start
    return ok


def _ends(geo):
    return [getattr(geo, n, None) for n in ("StartPoint", "EndPoint", "Center")] + \
        [App.Vector(geo.X, geo.Y, 0) if hasattr(geo, "X") else None]


def _same(a, b):
    return all((x is None) == (y is None) and (x is None or (x - y).Length < 1e-7) for x, y in zip(a, b))


def _outside_ties(sketch, entities):
    """fix302: (inside geo, pos, outside geo, pos) for each Coincident from a moved entity's point to an
    entity not moved (the origin and axes stay put)."""
    inside, out = set(entities), []
    for c in sketch.Constraints:
        if c.Type != "Coincident" or c.First is None or c.Second is None:
            continue
        a, b = (c.First, c.FirstPos), (c.Second, c.SecondPos)
        if a[0] in inside and b[0] not in inside and b[0] >= 0:
            out.append(a + b)
        elif b[0] in inside and a[0] not in inside and a[0] >= 0:
            out.append(b + a)
    return out


def _follow_ties(sketch, new, ties):
    """fix302: Keep relations on: an entity tied to the moved ones follows them (SolidWorks), instead of
    the solver pulling the moved entities back towards it (a 30 mm rectangle became a 50 mm one)."""
    if not ties:
        return
    geos = geomkeep.read(sketch)
    moved = False
    for g_in, p_in, g_out, p_out in ties:
        try:
            at = _geo_point(new[g_in], p_in) if g_in in new else None
            geo = geos[g_out]
            if at is None:
                continue
            at = App.Vector(at.x, at.y, 0)
            if isinstance(geo, Part.LineSegment) and p_out in (1, 2):
                a, b = (at, geo.EndPoint) if p_out == 1 else (geo.StartPoint, at)
                if (a - b).Length > 1e-9:
                    geo = geo.clone()
                    if p_out == 1:
                        geo.StartPoint = at
                    else:
                        geo.EndPoint = at
                    geos[g_out] = geo
                    moved = True
            elif isinstance(geo, Part.Point):
                geo = geo.clone(); geo.X, geo.Y = at.x, at.y
                geos[g_out] = geo
                moved = True
        except Exception as _fw_err:
            _fw_log("sketchmove.py: follow", _fw_err)
    if moved:
        sketch.Geometry = geos


def copy(sketch, entities, placement, keep_relations=False):
    """Adds moved copies of entities; returns {original: copy}. As SolidWorks' Copy Entities (fix310,
    coordinator 11-27, replaces 11-19): the relations among the copied entities always come along (SW
    Help: clearing Keep relations breaks only relations between selected and unselected items); with
    keep_relations the copy also keeps its relations to the rest of the sketch, but only those that move
    the copy: one that would move an unpicked entity (a fixed or fully defined neighbour never moves) is
    left out."""
    C = dimtools._constraint
    from .fwsketch import helpers as _helpers
    entities = _helpers.with_all(sketch, entities)
    _spell_out(sketch, entities)
    first_geo = sketch.GeometryCount
    new = _turned(sketch, entities, placement)
    mapping = {g: sketch.addGeometry(geo, sketch.getConstruction(g)) for g, geo in new.items()}
    cons = []
    outside = []
    own = []
    for c in list(sketch.Constraints):
        if c.Type in ("Group", "Text"):
            try:
                from .fwsketch import groups263
                if groups263.carry_on():
                    # 26.3 Text / Group: the copy's letters stay one text (only when the whole group is copied)
                    carried = groups263.carry(c, mapping)
                    if carried is not None:
                        cons.append((carried, True, ""))
                    continue
            except Exception as _fw_err:
                _fw_log("sketchmove.py:group carry", _fw_err)
        refs = _refs(c)
        if not refs or not any(r in mapping for r in refs) or c.Type == "Block":
            continue
        if c.Type == "InternalAlignment":
            if c.First in mapping and c.Second in mapping:      # the copied spline's own points, the ellipse's axes
                c.First, c.Second = mapping[c.First], mapping[c.Second]
                cons.append((c, True, ""))
            continue
        if any(r not in mapping for r in refs):
            if keep_relations and c.Type in _OUTSIDE_KEEP and not (c.Name or "").startswith("SWBlock:"):
                args = [c.Type]
                for geo, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos), (c.Third, c.ThirdPos)):
                    if geo is None or geo <= -2000:
                        break
                    args += [mapping.get(geo, geo), pos]
                try:
                    outside.append(C(*_tidy(args)))
                except Exception as _fw_err:
                    _fw_log("sketchmove.py:copy outside", _fw_err)
            continue
        if (c.Name or "").startswith("SWBlock:"):      # a block's hidden hold: not the copy's (reviewer 11-19)
            continue
        if c.Type in _POSITION_DIMENSIONS and len(refs) == 1:
            continue
        args = [c.Type]
        for geo, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos), (c.Third, c.ThirdPos)):
            if geo is None or geo <= -2000:
                break
            args += [mapping.get(geo, geo), pos]
        if c.Type in relationspm.DIMENSIONS:
            args.append(c.Value)
        try:
            cons.append((C(*_tidy(args)), c.Driving, ""))
            own.append((c, cons[-1][0]))
        except Exception as _fw_err:
            _fw_log("sketchmove.py:115", _fw_err)
    hidden = _helpers.carry_tool_names(sketch, own)     # a polygon's, slot's or fillet's own relations
    cons += _block_hv(sketch, mapping)
    if cons and _quarter(placement)[0] != 0:
        copies = set(mapping.values())
        turning = [x for x in cons if x[0].Type in _TURNING and all(r in copies for r in _refs(x[0]))]
        rest = [x for x in cons if x not in turning]
        cons = rest + _turned_relations(turning, placement, sketch.getPoint)
    first_new = sketch.ConstraintCount
    _add_relations(sketch, cons)
    if hidden:
        sketch.setVirtualSpace([first_new + i for i, x in enumerate(cons) if any(x[0] is h for h in hidden)], True)
    _helpers.hide_new(sketch, first_geo)
    textwhole.copied(sketch, mapping, placement)
    sketch.solve()
    if outside:
        _add_if_copy_only(sketch, outside, mapping)
    return mapping


_OUTSIDE_KEEP = ("Coincident", "PointOnObject", "Tangent", "Parallel", "Perpendicular", "Equal", "Collinear",
                 "Horizontal", "Vertical", "Symmetric")


def _where(geo):
    out = []
    for name in ("StartPoint", "EndPoint", "Center"):
        v = getattr(geo, name, None)
        if v is not None:
            out += [v.x, v.y]
    for name in ("X", "Y", "Radius", "MajorRadius", "MinorRadius"):
        v = getattr(geo, name, None)
        if isinstance(v, float):
            out.append(v)
    return out


def _add_if_copy_only(sketch, items, mapping):
    """fix310: each relation from the copy to the rest of the sketch stays only when, solved, nothing but
    the copy moved (and the sketch still solves)."""
    def bad():
        return len(sketch.ConflictingConstraints) + len(sketch.RedundantConstraints)

    def same(coords, geo):
        other = _where(geo)
        return len(coords) == len(other) and all(abs(a-b) < 1e-6 for a, b in zip(coords, other))

    copies = set(mapping.values())
    sketch.solve()
    base, unmet = bad(), _unmet(sketch)
    for c in items:
        # Trial solving may already have moved the source and its neighbours.
        # Removing a rejected relation does not put their coordinates back.
        # Save each trial separately so earlier valid relations survive.
        saved = [geo.clone() for geo in geomkeep.read(sketch)]
        before = {g: _where(geo) for g, geo in enumerate(saved) if g not in copies}
        try:
            i = sketch.addConstraint(c)
        except Exception as _fw_err:
            _fw_log("sketchmove.py:copy keep", _fw_err)
            continue
        ok = sketch.solve() == 0 and bad() <= base and _unmet(sketch) <= unmet
        if ok:
            geos = sketch.Geometry
            ok = all(same(v, geos[g]) for g, v in before.items())
            # The solver can also leave the originals alone by collapsing a
            # translated line back onto its source. Reject only new overlaps.
            if ok:
                ok = not any(isinstance(saved[src], Part.LineSegment)
                             and same(before[src], geos[dst]) and not same(before[src], saved[dst])
                             for src, dst in mapping.items())
        if not ok:
            sketch.delConstraint(i)
            sketch.Geometry = saved
            sketch.solve()


def _block_hv(sketch, mapping):
    """The Horizontal and Vertical a block keeps in its record while it holds its shape, for the
    copies of its entities (a copy is plain entities: they would be lost)."""
    import Sketcher
    out = []
    try:
        from . import blocks
        recs = blocks.records(sketch)
        ids = blocks._ids(sketch) if recs else {}
        for rec in recs:
            angle = float(rec.get("angle", 0.0))
            for h in rec.get("hv") or []:
                t = blocks._hv_at(h[0], angle - h[5])
                f = ids.get(h[1])
                s = ids.get(h[3]) if h[3] is not None else None
                if t is None or f not in mapping or (h[3] is not None and s not in mapping):
                    continue
                c = Sketcher.Constraint(t, mapping[f]) if s is None else \
                    Sketcher.Constraint(t, mapping[f], h[2], mapping[s], h[4])
                out.append((c, True, ""))
    except Exception as _fw_err:
        _fw_log("sketchmove.py:block hv", _fw_err)
    return out


def _tidy(args):
    """Constraint() wants edge-to-edge relations without positions (Equal, Parallel...)."""
    kind = args[0]
    rest = args[1:]
    if len(rest) >= 6:
        via = relationspm.via_point(kind, list(zip(rest[0:6:2], rest[1:6:2])))
        if via:
            return via + rest[6:]
    if kind in ("Equal", "Parallel", "Perpendicular", "Horizontal", "Vertical", "Block") and all(
            p == 0 for p in rest[1::2][:2]):
        return [kind] + rest[0::2][:2] if len(rest) >= 4 else [kind, rest[0]]
    if kind == "Tangent" and len(rest) >= 4 and rest[1] == 0 and rest[3] == 0:
        return [kind, rest[0], rest[2]]
    if kind in ("Distance", "Radius", "Diameter", "Angle", "Weight") and len(rest) == 3 and rest[1] == 0:
        return [kind, rest[0], rest[2]]
    if kind == "Angle" and len(rest) == 5 and rest[1] == 0 and rest[3] == 0:
        return [kind, rest[0], rest[2], rest[4]]
    if kind == "PointOnObject" and len(rest) >= 4:
        return [kind, rest[0], rest[1], rest[2]]
    return args


class _DeltaBox(unitbox.UnitSpinBox):
    """Show mm in the editable value. A fixed Qt suffix is reinserted
    after each keystroke, so entering units manually produced 10mmmm.
    """
    def textFromValue(self, value):
        return super().textFromValue(value) + "mm"

    def _value_of(self, text):
        return unitbox.parse(text, unit="mm")


class _EntitiesPage(sketchtoolpm.ToolPage):
    """Shared by Move, Copy and Rotate."""
    COPY = False
    LOOK_PICKED = "until"       # they move themselves: marked until then

    def build(self):
        p = _params()
        self.entities = []
        self._filling = True
        self._base_point = None
        self._to_point = None
        self.times = 1
        self.active = "entities"        # the box the next click goes to: "entities" or "base"
        self.base_box = self.base_label = None
        g = self.group("Entities to %s" % self.VERB)
        self.list = QtWidgets.QListWidget(g.body)
        self.list.setObjectName("SWSelectedEntities")
        self.list.setFixedHeight(90)
        # movepm-1121: a plain white selection box with the command's glyph at its left (2025 video),
        # not the Properties page's boxed rows
        self.list.setStyleSheet("QListWidget { background: %s; color: %s; border: 1px solid %s; }"
                                " QListWidget::item { border: none; margin: 0px; }"
                                " QListWidget[swActive=\"true\"] { background: #cce4f7; color: #000000; border: 1px solid #7eb4ea; }" % (
                                    relationspm._field("field", "#ffffff").name(),
                                    relationspm._field("field_text", "#000000").name(),
                                    relationspm._field("field_line", "#a9a9a9").name()))
        box_row = QtWidgets.QHBoxLayout()
        box_row.setSpacing(6)
        glyph = QtWidgets.QLabel(g.body)
        glyph.setObjectName("SWStyle_BoxGlyph")
        glyph.setFixedWidth(20)
        glyph.setAlignment(QtCore.Qt.AlignHCenter | QtCore.Qt.AlignTop)
        icon = self.title_icon()
        if icon is not None:
            glyph.setPixmap(icon.pixmap(16, 16))
        glyph.setToolTip("Entities to %s" % self.VERB)
        box_row.addWidget(glyph)
        box_row.addWidget(self.list, 1)
        g.content.addLayout(box_row)
        self.keep = QtWidgets.QCheckBox("Keep relations", g.body)
        self.keep.setChecked(p.GetBool("KeepRelations", False))
        self.keep.setToolTip("Off: the relations and dimensions to the rest of the sketch are broken")
        g.content.addWidget(self.keep)
        self.list.viewport().installEventFilter(self)
        from . import pmboxes
        pmboxes.bind(self.list, remove=self._take_out, clear=self._take_all_out)
        g = self.group("Parameters")
        self.parameters(g)
        self.repeat = QtWidgets.QPushButton("Repeat", g.body)
        self.repeat.setToolTip("%s the same again" % self.VERB)
        self.repeat.clicked.connect(self.again)
        # movepm-1121: Repeat at its own width, centred under the fields
        self.repeat.setMinimumWidth(max(self.repeat.sizeHint().width() + 16, 80))
        self.repeat.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        repeat_row = QtWidgets.QHBoxLayout()
        repeat_row.addStretch(1)
        repeat_row.addWidget(self.repeat)
        repeat_row.addStretch(1)
        g.content.addLayout(repeat_row)
        self.keep.toggled.connect(self.changed)
        self._filling = False
        self.observer = sketchtoolpm.PickObserver(self)
        Gui.Selection.addObserver(self.observer)
        self._bulk_on = True
        for sub in relationspm.picked_subs(self.sketch):
            self.picked(sub)
        self._bulk_on = False
        self.activate("base" if self.entities else "entities")      # picked before the command: the point comes next
        self.free = _FreeClick(self)

    # The point the page works from (Start point, Center of rotation, Scale about) has a box of its own below the
    # entities. While Entities is the active box, lines clicked one after the other all go into it; a click on a point
    # or on empty space gives the point. While the point's box is active, any click does, on a line too.
    def point_row(self, g, caption, tip):
        self.base_label = QtWidgets.QLabel(caption + ":", g.body)
        self.base_box = QtWidgets.QListWidget(g.body)
        self.base_box.setObjectName("SWBasePoint")
        self.base_box.setFixedHeight(26)
        self.base_box.setToolTip(tip)
        self.base_box.viewport().installEventFilter(self)
        g.content.addWidget(self.base_label)
        g.content.addWidget(self.base_box)

    def activate(self, which):
        self.active = which if self.base_box is not None else "entities"
        for box, name in ((self.list, "entities"), (self.base_box, "base")):
            if box is None:
                continue
            box.setProperty("swActive", "true" if name == self.active else "")
            box.style().unpolish(box)
            box.style().polish(box)

    def point_text(self, text):
        if self.base_box is not None:
            self.base_box.clear()
            if text:
                self.base_box.addItem(text)

    def drop_point(self):
        """The box of the point clicked again: the next click gives a new one."""

    def eventFilter(self, obj, event):
        try:
            if isinstance(event, QtCore.QEvent) and event.type() == QtCore.QEvent.MouseButtonPress \
                    and event.button() == QtCore.Qt.LeftButton and getattr(self, "base_box", None) is not None:
                if obj is self.list.viewport():
                    self.activate("entities")
                elif obj is self.base_box.viewport():
                    self.drop_point()
                    self.activate("base")
        except Exception as err:
            _fw_log("sketchmove.py:boxes", err)
        return False

    def _in_preview(self, item):
        """True for a line of the copies the preview made: it is made anew with every change, so it is no entity."""
        snap = getattr(self, "_snapshot", None)
        return snap is not None and item.geo >= len(snap[0])

    def adds(self, item):
        """True when a click on this item is one more entity, not the point the page waits for."""
        return self.active == "entities" and item is not None and item.geo >= 0 and item.pos == relationspm.NONE \
            and item.geo not in self.entities and not self._in_preview(item) \
            and dimtools._kind(self.sketch.Geometry[item.geo]) != "point"

    def _take_out(self, row):
        if 0 <= row < len(self.entities):
            del self.entities[row]
            self.list.takeItem(row)
            self.activate("entities")
            self.changed()

    def _take_all_out(self):
        self.entities = []
        self.list.clear()
        self.activate("entities")
        self.changed()

    def follow(self, point):
        pass

    def number(self, g, value, suffix, low, high, tip, box_type=unitbox.UnitSpinBox):
        box = box_type(g.body)
        box.setRange(low, high)
        box.setDecimals(3)
        box.setSuffix(suffix)
        box.setValue(value)
        box.setToolTip(tip)
        box.setKeyboardTracking(False)
        box.valueChanged.connect(self.changed)
        return box

    def _bulk(self):
        """Several sketch elements picked at once (a box, or picked before the command): they are
        the entities, and the ends of those segments are not From/To points (tester run 4: the
        polygon moved as the page opened)."""
        if getattr(self, "_bulk_on", False):
            return True
        try:
            many = len(relationspm.picked_subs(self.sketch)) > 1
        except Exception:
            many = False
        if many:
            self._bulk_on = True
            QtCore.QTimer.singleShot(0, lambda: setattr(self, "_bulk_on", False))
        return many

    def picked(self, sub):
        item = sketchtoolpm.item_of(self.sketch, sub)
        bulk = self._bulk()
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("sketchmove.py:211", _fw_err)
        if item is None or getattr(self, "_point_click", None):
            return
        if bulk:
            # a box or a pick made before the command: entities only, never a From/To point
            if item.geo < 0 or item.pos in (1, 2, 3) and dimtools._kind(self.sketch.Geometry[item.geo]) != "point":
                return
        else:
            if self.wants_point() and item.pos in (1, 2, 3) or (self.wants_point() and item.geo < 0):
                self.point_picked(self.sketch.getPoint(item.geo, item.pos if item.pos else 1), item)
                return
            if self.wants_point() and dimtools._kind(self.sketch.Geometry[item.geo]) != "point" and not self.adds(item):
                return      # a click on a line gives the point under the pointer (_FreeClick)
        if item.geo < 0 or item.geo in self.entities or self._in_preview(item) or item.pos not in (relationspm.NONE,) and \
                dimtools._kind(self.sketch.Geometry[item.geo]) != "point":
            return
        self.entities.append(item.geo)
        self.list.addItem(relationspm._entity_names(self.sketch.Geometry)[item.geo])
        self.changed()

    def wants_point(self):
        return False

    def point_picked(self, point, item):
        pass

    def selection_changed(self):
        pass

    def again(self):
        # only once there is a move to repeat (not while From/To still waits for its points)
        if self.entities and self.ready() and self._open and self.placed():
            self.times += 1
            self.changed()

    def changed(self, *args):
        if self._filling:
            return
        # Between From and To the next preview immediately replaces the
        # previous one. Recompute once at its new location, without pumping
        # another mouse event in the middle of the current event handler.
        tracking = getattr(self, "_hover", None) is not None and self._follows()
        self.undo_work(refresh=not tracking)
        if not self.entities or not self.ready():
            return
        try:
            placement = self.placement()
            # Opening X/Y, choosing the same point twice or typing zero
            # must not detach neighbours or add a coincident duplicate.
            # Test after undo_work so resetting a nonzero preview restores
            # the original constraints and does not create an Undo entry.
            target = placement if self.COPY else _power(placement, self.times)
            if target.Base.Length < 1e-9 and abs(math.remainder(target.Rotation.Angle, 2*math.pi)) < 1e-12:
                if tracking:
                    sketchtoolpm._refresh(self.sketch, update_gui=False)
                self.show_note("", False)
                return
            self.begin()
            arrived = True
            if self.COPY:
                for k in range(1, self.times + 1):
                    copy(self.sketch, self.entities, _power(placement, k), self.keep.isChecked())
            else:
                arrived = move(self.sketch, self.entities, target, self.keep.isChecked())
        except Exception as error:
            if tracking:
                sketchtoolpm._refresh(self.sketch, update_gui=False)
            self.undo_work()
            self.show_note("Could not %s: %s" % (self.VERB.lower(), error), True)
            return
        sketchtoolpm._refresh(self.sketch, update_gui=not tracking)
        bad = list(self.sketch.ConflictingConstraints) + list(self.sketch.RedundantConstraints)
        self.show_note("This over-defines the sketch." if bad else "" if arrived else
                       "The relations and dimensions that are kept did not let these entities go all the way.",
                       bool(bad) or not arrived)

    # snapread04 (SOLIDWORKS 2024 reads MK-1 and 04b): Move, Copy, Rotate and Stretch keep their result on the
    # check and stay open for the next one; the check with nothing done closes the page. Mod/FreeWorks
    # MoveStaysOpenSW (default on).
    STAYS_OPEN = False

    def accept(self):
        picked = bool(self.entities) or bool(getattr(self, "points_picked", None))
        if not self.STAYS_OPEN or not move_stays_open() or not picked or not self._moved():
            return super().accept()
        if not self._take_active_spin():
            return False
        self._deferred_commit()
        try:
            if self.finish() is False:
                return False
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s: %s\n" % (self.TITLE, error))
        if self._open:
            self.doc.commitTransaction()
            try:
                App.closeActiveTransaction()
            except Exception as _fw_err:
                _fw_log("sketchmove.py:stay-commit", _fw_err)
            self._open = False
        self._snapshot = None
        self._filling = True
        try:
            self.times = 1
            self._reset_kept()
        finally:
            self._filling = False
        self._after_kept()
        self.show_note("", False)
        return False

    def _reset_kept(self):
        """The page's values back at their start for the next one (called while _filling)."""

    def _after_kept(self):
        pass

    def _moved(self):
        try:
            if not self._open or not self.ready() or not self.placed():
                return False
            t = self.placement() if self.COPY else _power(self.placement(), self.times)
            return t.Base.Length >= 1e-9 or abs(math.remainder(t.Rotation.Angle, 2 * math.pi)) >= 1e-12
        except Exception as _fw_err:
            _fw_log("sketchmove.py:moved", _fw_err)
            return False

    def ready(self):
        return True

    def placed(self):
        """The move is set (Move/Copy From/To: the To point is in, not just followed)."""
        return True

    def finish(self):
        _params().SetBool("KeepRelations", self.keep.isChecked())

    def closing(self):
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("sketchmove.py:281", _fw_err)
        self.observer.page = None
        free = getattr(self, "free", None)
        if free is not None:
            free.detach()
            free.page = None


class _FreeClick(QtCore.QObject):
    """SolidWorks takes the From/To points and the rotation centre anywhere in the graphics area,
    not only on sketch points: a click on empty space (or on a line) gives the point under the
    pointer. While the page waits for the To point, the entities follow the pointer."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.press = None
        self.widgets = []
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.attach)
        self.timer.start()
        self.attach()

    def attach(self):
        shell = sketchtoolpm._shell()
        view = shell.view_widget() if shell is not None else None
        want = []
        if view is not None and alive(view):
            want = [view.viewport()] if hasattr(view, "viewport") and view.viewport() else [view]
        if want == self.widgets:
            return
        self.detach(stop=False)
        self.widgets = want
        for w in want:
            w.installEventFilter(self)

    def detach(self, stop=True):
        if stop:
            self.timer.stop()
        for w in self.widgets:
            if alive(w):
                w.removeEventFilter(self)
        self.widgets = []

    def _sketch_point(self, widget, pos):
        view = Gui.ActiveDocument.ActiveView
        ratio = widget.devicePixelRatioF() if hasattr(widget, "devicePixelRatioF") else 1.0
        x, y = int(round(pos.x() * ratio)), int(round((widget.height() - pos.y()) * ratio))
        from .fwsketch.toolbase import sketch_point
        return self._snapped(sketch_point(self.page.sketch, view, x, y), x, y)

    def _snapped(self, point, x, y):
        """The point snapped as sketching snaps it (ends, centres, midpoints, edges, alignments;
        tester SK9-11: a Copy To click near a cap centre landed 0.44 mm off it). For the To point
        the entities riding with the pointer (and a Copy's preview copies) are no target."""
        page = self.page
        try:
            from .fwsketch import snap as S
            from .fwsketch.toolbase import ViewMath
            vm = ViewMath()
            vm.setup_view(Gui.ActiveDocument, page.sketch)
            snapper = S.Snapper(page.sketch, grid_size=vm._grid_size, view_box=vm._view_box)
            base = getattr(page, "_base_point", None)
            if base is not None:
                snap = getattr(page, "_snapshot", None)
                count = len(snap[0]) if snap else len(page.sketch.Geometry)
                skip = set(getattr(page, "entities", ()))
                skip.update(g for g, _p in getattr(page, "points_picked", ()))
                skip.update(range(count, len(page.sketch.Geometry)))
                snapper.excluded.update(skip)
                snapper.set_reference((base.x, base.y))
            d = snapper.snap((point.x, point.y), vm.pixel_size(x, y), gauge=vm.gauge(x, y))
            return App.Vector(d.position[0], d.position[1], 0)
        except Exception:
            return point

    @staticmethod
    def _take(page, point, click):
        if not alive(page):
            return
        # the pick of a line under the same click is handed over right after this: only then may picks count again
        # (and only if no other click has come in meanwhile, as two do that waited while FreeCAD was busy)
        QtCore.QTimer.singleShot(0, lambda: page._point_click is click and setattr(page, "_point_click", None))
        if page.wants_point():
            page.point_picked(point, None)

    def _on_point(self):
        """The pointer is over a sketch point: the selection hands that one over exactly."""
        try:
            pre = Gui.Selection.getPreselection()
            subs = [sub.split(".")[-1] for sub in getattr(pre, "SubElementNames", ())]
        except Exception:
            return False
        # fix288: a line under the pointer gives the point under the pointer on every page (Stretch
        # took the line's start for its base point)
        if any(sub.startswith("Vertex") or sub == "RootPoint" for sub in subs):
            return True
        adds = getattr(self.page, "adds", None)     # one more line for the entities (Move, Copy, Rotate, Scale)
        return adds is not None and any(adds(sketchtoolpm.item_of(self.page.sketch, sub)) for sub in subs if sub)

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide can hand a filter a stale wrapper (QLayoutItem) instead of the event
        try:
            return self._fw_filter354(obj, event)
        except Exception as exc:
            import FreeCAD
            FreeCAD.Console.PrintWarning("FreeCAD event filter sketchmove.py: %s\n" % exc)
            return False

    def _fw_filter354(self, obj, event):
        page = self.page
        if page is None or not alive(page):
            return False
        t = event.type()
        try:
            if t == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
                self.press = (event.pos(), self._on_point()) if page.wants_point() else None
            elif t == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
                press, self.press = self.press, None
                if press is not None and not press[1] and page.wants_point() \
                        and (event.pos() - press[0]).manhattanLength() < 5:
                    point = self._sketch_point(obj, event.pos())
                    click = page._point_click = object()    # this click is a point: a line under it is no entity (see picked)
                    QtCore.QTimer.singleShot(0, lambda: self._take(page, point, click))
            elif t == QtCore.QEvent.MouseMove and not event.buttons():
                # Rotation and From/To are the only pages with live
                # pointer previews. Click-only pages still snap on release.
                if hasattr(page, "_follows") and page._follows():
                    page.follow(self._sketch_point(obj, event.pos()))
        except Exception as _fw_err:
            _fw_log("sketchmove.py:399", _fw_err)
        return False


def _power(placement, k):
    out = App.Placement()
    for _ in range(k):
        out = placement.multiply(out)
    return out


class MovePage(_EntitiesPage):
    TITLE = "Move"
    VERB = "Move"
    ICON = "SKETCH_MOVE_ENTITIES"
    PIXMAP = "Sketcher_Translate"
    TRANSACTION = "Move Entities"
    _outline = None

    STAYS_OPEN = True
    POINT = "Start point"

    def activate(self, which):
        super().activate(which if self.from_to.isChecked() else "entities")

    def _reset_kept(self):
        self.dx.setValue(0.0)
        self.dy.setValue(0.0)
        self._base_point = self._to_point = self._hover = None

    def _after_kept(self):
        self._remove_outline()
        self._show_points()
        self.activate("base" if self.from_to.isChecked() else "entities")

    def _remove_outline(self):
        entry, self._outline = self._outline, None
        if entry is not None:
            try:
                graph, node, _ = entry
                if graph.findChild(node) >= 0:
                    graph.removeChild(node)
            except Exception as err:
                _fw_log("sketchmove.py:remove outline", err)

    def closing(self):
        self._remove_outline()
        super().closing()

    def changed(self, *args):
        super().changed(*args)
        if self._filling or self.COPY:
            return
        try:
            if self._open and self._snapshot is not None:
                self._show_origin()
            else:
                self._remove_outline()
        except Exception as err:
            self._remove_outline()
            _fw_log("sketchmove.py:preview outline", err)

    def _show_origin(self):
        """Faint original curves during Move, including joined ends that follow."""
        from .fwsketch.dragwatch import outline, drag_ghost_wanted
        if not drag_ghost_wanted():
            self._remove_outline()
            return
        before = self._snapshot[0]
        after = self.sketch.Geometry
        candidates = set(self.entities)
        if self.keep.isChecked():
            candidates.update(tie[2] for tie in _outside_ties(self.sketch, self.entities))
        curves = {}
        for i in sorted(candidates):
            original = outline(before[i])
            current = outline(after[i])
            if original and len(original) == len(current) and any(
                    math.dist(p, q) > 1e-7 for p, q in zip(original, current)):
                curves[i] = original
        ids = tuple(curves)
        # During pointer follow the originals stay in the same place.
        if self._outline is not None and self._outline[2] == ids:
            return
        self._remove_outline()
        if not curves:
            return
        from pivy import coin
        gui = Gui.getDocument(self.doc.Name)
        graph = gui.activeView().getSceneGraph()
        matrix = gui.EditingTransform
        pts = [tuple(matrix.multVec(App.Vector(x, y, 0))) for line in curves.values() for x, y in line]
        node = coin.SoSeparator()
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        color = coin.SoBaseColor()
        color.rgb = (0.71, 0.70, 0.94)
        style = coin.SoDrawStyle()
        style.lineWidth = 1.5
        xyz = coin.SoCoordinate3()
        xyz.point.setValues(0, len(pts), pts)
        lines = coin.SoLineSet()
        lines.numVertices.setValues(0, len(ids), [len(line) for line in curves.values()])
        for child in (pick, light, color, style, xyz, lines):
            node.addChild(child)
        graph.addChild(node)
        self._outline = graph, node, ids

    def parameters(self, g):
        self.from_to = QtWidgets.QRadioButton("From/To", g.body)
        self.by_xy = QtWidgets.QRadioButton("X/Y", g.body)
        group = QtWidgets.QButtonGroup(g.body)
        group.addButton(self.from_to)
        group.addButton(self.by_xy)
        (self.by_xy if _params().GetBool("ByXY", False) else self.from_to).setChecked(True)
        self.mode_group = group
        self._hover = None
        g.content.addWidget(self.from_to)
        self.point_row(g, self.POINT, "The point the distance is measured from: click here, then the point")
        self.points = QtWidgets.QLabel("", g.body)
        self.points.setWordWrap(True)
        g.content.addWidget(self.points)
        g.content.addWidget(self.by_xy)
        form = QtWidgets.QFormLayout()
        self.dx = self.number(g, 0.0, "", -1e6, 1e6, "Distance along X", _DeltaBox)
        self.dy = self.number(g, 0.0, "", -1e6, 1e6, "Distance along Y", _DeltaBox)
        form.addRow("ΔX:", self.dx)
        form.addRow("ΔY:", self.dy)
        g.content.addLayout(form)
        self._delta_form = form
        self.from_to.toggled.connect(self._mode)
        self._mode()

    def _mode(self, *args):
        ft = self.from_to.isChecked()
        # SolidWorks swaps the boxes: ΔX/ΔY only with X/Y (no greyed boxes under From/To)
        for box in (self.dx, self.dy):
            box.setEnabled(True)
            box.setVisible(not ft)
            label = self._delta_form.labelForField(box)
            if label is not None:
                label.setVisible(not ft)
        for w in (self.base_label, self.base_box):
            w.setVisible(ft)
        if not ft:
            self.activate("entities")
        self._show_points()
        self.changed()
        if not ft:
            QtCore.QTimer.singleShot(0, self._focus_x)

    def _focus_x(self):
        if alive(self.dx) and self.dx.isVisible() and self.entities and not self._filling:
            self.dx.setFocus(QtCore.Qt.OtherFocusReason)
            self.dx.lineEdit().selectAll()

    def _show_points(self):
        self.point_text("Base point defined" if self._base_point is not None else "")
        if not self.from_to.isChecked():
            self.points.setText("")
        elif self._base_point is None:
            self.points.setText("")
        elif self._to_point is None:
            self.points.setText("Pick the point to move it to.")
        else:
            self.points.setText("From (%s, %s) to (%s, %s)" % tuple(_num(v) for v in (
                self._base_point.x, self._base_point.y, self._to_point.x, self._to_point.y)))
        # no empty line between From/To and X/Y (the SolidWorks page has them together)
        self.points.setVisible(bool(self.points.text()))

    def wants_point(self):
        return self.from_to.isChecked() and self._to_point is None and (
            bool(self.entities) or self.active == "base" and self._base_point is None)

    def point_picked(self, point, item):
        self._hover = None
        if self._base_point is None:
            self._base_point = App.Vector(point)
            self.activate("base" if self.entities else "entities")
        else:
            self._to_point = App.Vector(point)
            self.activate("entities")
        self._show_points()
        self.changed()

    def drop_point(self):
        self._base_point = self._to_point = self._hover = None
        self._show_points()
        self.changed()

    def placed(self):
        return not self.from_to.isChecked() or self._to_point is not None

    def _follows(self):
        return (bool(self.entities) and self.from_to.isChecked() and self._base_point is not None
                and self._to_point is None)

    def follow(self, point):
        """After the base point, the entities ride with the pointer until the To click."""
        if self._follows():
            if self._hover is not None and (self._hover - point).Length < 1e-9:
                return
            self._hover = point
            self.changed()

    def ready(self):
        if self.from_to.isChecked() and self._base_point is not None and self._to_point is None:
            return getattr(self, "_hover", None) is not None
        return not self.from_to.isChecked() or (self._base_point is not None and self._to_point is not None)

    def placement(self):
        if self.from_to.isChecked():
            d = (self._to_point if self._to_point is not None else self._hover) - self._base_point
        else:
            d = App.Vector(self.dx.value(), self.dy.value(), 0)
        return App.Placement(App.Vector(d.x, d.y, 0), App.Rotation())

    def finish(self):
        super().finish()
        _params().SetBool("ByXY", self.by_xy.isChecked())

def move_stays_open():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("MoveStaysOpenSW", True)


class CopyPage(MovePage):
    TITLE = "Copy"
    VERB = "Copy"
    ICON = "SKETCH_COPY_ENTITIES"
    PIXMAP = "Sketcher_Clone"
    TRANSACTION = "Copy Entities"
    COPY = True
    LOOK_PICKED = True

    def build(self):
        super().build()
        # SolidWorks' Copy (fix310): the relations among the copied entities always come along; on, also
        # those to the rest of the sketch that move only the copy
        self.keep.setToolTip("On: the copy also keeps its relations to the rest of the sketch that move only the copy. "
                             "Off: only the relations among the copied entities are copied")


class RotatePage(_EntitiesPage):
    TITLE = "Rotate"
    VERB = "Rotate"
    ICON = "SKETCH_ROTATE_ENTITIES"
    PIXMAP = "Sketcher_Rotate"
    TRANSACTION = "Rotate Entities"

    STAYS_OPEN = True

    def build(self):
        super().build()
        if move_stays_open():
            self.repeat.hide()      # SOLIDWORKS 2024's Rotate page has no Repeat (read 04b)

    def _reset_kept(self):
        # the centre stays; the angle starts again at 0 for the next turn
        self.angle.setValue(0.0)
        self._turn_ref = None
        self._turn_set = False

    def parameters(self, g):
        self.point_row(g, "Center of rotation", "The point to rotate about: click here, then the point")
        form = QtWidgets.QFormLayout()
        # fix277: SolidWorks' Rotate has Center of rotation (picked) and Angle only, the Angle
        # starting at 0 (16-minute guide 8:20); the centre boxes stay as hidden holders
        self.cx = self.number(g, 0.0, " mm", -1e6, 1e6, "Center X")
        self.cy = self.number(g, 0.0, " mm", -1e6, 1e6, "Center Y")
        self.cx.hide()
        self.cy.hide()
        self.angle = self.number(g, 0.0, "°", -360.0, 360.0, "Angle")
        form.addRow("Angle:", self.angle)
        g.content.addLayout(form)
        self._centre_picked = False
        for box in (self.cx, self.cy):           # a typed centre counts as picked
            box.valueChanged.connect(self._typed_point)
        self._turn_ref = None        # pointer direction (degrees) less the angle when the turning started
        self._turn_set = False       # the angle is set (a click, or typed): the pointer no longer turns
        self._turning = False        # the angle box is being set by the pointer
        self.angle.valueChanged.connect(self._angle_typed)

    def _follows(self):
        return rotate_follows_pointer() and bool(self.entities) and self._centre_picked and not self._turn_set

    def wants_point(self):
        return bool(self.entities or self.active == "base") and not self._centre_picked or self._follows()

    def drop_point(self):
        self._centre_picked = False
        self._turn_ref = None
        self.point_text("")
        self.changed()

    def _angle_typed(self, *args):
        if not self._turning and not self._filling and self._centre_picked:
            last = getattr(self, "_pointer_value", None)
            if last is not None and abs(self.angle.value() - last) < 1e-3:
                return      # the box echoing the pointer's own value later (unit box reformat): still turning
            self._turn_set = True

    def _pointer_angle(self, point):
        return math.degrees(math.atan2(point.y - self.cy.value(), point.x - self.cx.value()))

    def follow(self, point):
        """After the centre: the entities turn with the pointer (whole degrees) until a click."""
        if not self._follows():
            return
        if math.hypot(point.x - self.cx.value(), point.y - self.cy.value()) < 1e-6:
            return
        a = self._pointer_angle(point)
        if self._turn_ref is None:
            self._turn_ref = a - self.angle.value()
            return
        turn = float(round((a - self._turn_ref + 180.0) % 360.0 - 180.0))
        if abs(turn - self.angle.value()) < 1e-9:
            return
        self._turning = True
        self._pointer_value = turn
        try:
            self.angle.setValue(turn)
        finally:
            self._turning = False

    def ready(self):
        # no preview about the origin before the centre is in (tester SK9-12: a live 90 degree
        # preview at the origin as the page opened)
        return self._centre_picked

    def _typed_point(self, *args):
        if not self._filling and not self._centre_picked:
            self._centre_picked = True
            self.point_text("Rotate Point Defined")
            self.changed()

    def point_picked(self, point, item):
        if self._centre_picked:
            # the click that ends the turning (option on): the angle where the pointer is
            self.follow(point)
            self._turn_set = True
            self.activate("entities")
            self.changed()
            return
        self._centre_picked = True
        self._filling = True
        self.cx.setValue(point.x)
        self.cy.setValue(point.y)
        self._filling = False
        self.point_text("Rotate Point Defined")
        self.activate("base" if self._follows() else "entities")
        self.changed()
        # fix277: the Angle takes the keys next, its value selected, as in SolidWorks
        QtCore.QTimer.singleShot(0, self._angle_focus)

    def _angle_focus(self):
        if alive(self.angle):
            self.angle.setFocus(QtCore.Qt.OtherFocusReason)
            self.angle.selectAll()

    def placement(self):
        return App.Placement(App.Vector(), App.Rotation(App.Vector(0, 0, 1), self.angle.value()),
                             App.Vector(self.cx.value(), self.cy.value(), 0))

    def finish(self):
        super().finish()
        _params().SetFloat("Angle", self.angle.value())


_LENGTHS = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter")


def _weights(sketch):
    """The circles on a spline's control points: their radius is the point's weight, no length. Scaled with the rest, the
    spline came out about 0.01 mm beside its place."""
    try:
        return {i for i, f in enumerate(sketch.GeometryFacadeList) if f.InternalType == "BSplineControlPoint"}
    except Exception as _fw_err:
        _fw_log("sketchmove.py:weights", _fw_err)
        return set()


def _scaled_geo(geo, c, f, weight=False):
    """geo scaled by f about c (weight: its radius stays). Not Geometry.scale(): on a line segment it scales the parameter
    range as well and returns a segment of the wrong length."""
    import Part

    def at(p):
        return c + (App.Vector(p) - c) * f
    t = geo.TypeId
    # clones changed in place where FreeCAD allows it: the entity keeps its Tag (what Sketch Text and
    # Fit Spline find it by) and its sketch state
    try:
        out = geo.clone()
        if t == "Part::GeomLineSegment":
            a, b = at(geo.StartPoint), at(geo.EndPoint)
            out.StartPoint = a
            out.EndPoint = b
            if (out.StartPoint - a).Length > 1e-9 or (out.EndPoint - b).Length > 1e-9:
                raise ValueError("line ends")
            return out
        if t == "Part::GeomPoint":
            p = at(App.Vector(geo.X, geo.Y, geo.Z))
            out.X, out.Y, out.Z = p.x, p.y, p.z
            return out
        if t in ("Part::GeomCircle", "Part::GeomArcOfCircle"):
            out.Center = at(geo.Center)
            if not weight:
                out.Radius = geo.Radius * f
            return out
    except Exception as _fw_err:
        _fw_log("sketchmove.py:595", _fw_err)
    t = geo.TypeId
    if t == "Part::GeomLineSegment":
        out = Part.LineSegment(at(geo.StartPoint), at(geo.EndPoint))
    elif t == "Part::GeomPoint":
        out = Part.Point(at(App.Vector(geo.X, geo.Y, geo.Z)))
    elif t == "Part::GeomCircle":
        out = Part.Circle(at(geo.Center), geo.Axis, geo.Radius * f)
    elif t == "Part::GeomArcOfCircle":
        out = Part.ArcOfCircle(Part.Circle(at(geo.Center), geo.Axis, geo.Radius * f),
                               geo.FirstParameter, geo.LastParameter)
    else:
        out = geo.clone()
        m = App.Matrix()
        m.move(c * -1)
        s = App.Matrix()
        s.scale(f, f, f)
        m = s.multiply(m)
        back = App.Matrix()
        back.move(c)
        out.transform(back.multiply(m))
        return out
    geomkeep.like(geo, out)
    for name in ("Construction",):
        try:
            setattr(out, name, getattr(geo, name))
        except Exception as _fw_err:
            _fw_log("sketchmove.py:622", _fw_err)
    return out


def scale_in_place(sketch, geos, centre, factor):
    """Scales geos about centre (sketch x, y); the length dimensions among them scale too."""
    inside = set(geos)
    c = App.Vector(centre[0], centre[1], 0)
    out = geomkeep.read(sketch)
    weights = _weights(sketch)
    for g in geos:
        out[g] = _scaled_geo(out[g], c, factor, g in weights)
    dims = [(i, k.Value) for i, k in enumerate(sketch.Constraints)
            if k.Type in _LENGTHS and k.Driving and _refs(k) and all(r in inside for r in _refs(k))]
    _write_scaled(sketch, out, [(i, value * factor) for i, value in dims])


def _write_scaled(sketch, out, dims):
    """The dimensions [(number, value)] take their scaled values first, then the scaled geometry goes in over whatever the
    solver made of the old one: the two agree and nothing slides. A value that the old geometry has no way to (a rounded
    corner whose radius did not scale yet) is refused; that dimension measures while the scaled geometry goes in."""
    def off():
        return [(i, value) for i, value in dims if abs(sketch.Constraints[i].Value - value) > 1e-9]

    def put(i, value):
        try:
            sketch.setDatum(i, App.Units.Quantity(value, App.Units.Length))
        except Exception as _fw_err:
            _fw_log("sketchmove.py:scale dimension", _fw_err)

    for i, value in dims:
        put(i, value)
    left = off()
    if left:
        tied = {path.strip(".") for path, _text in sketch.ExpressionEngine}
        for i, _value in left:          # (an equation would be gone)
            if not tied & {"Constraints[%d]" % i, "Constraints." + (sketch.Constraints[i].Name or "?")}:
                sketch.setDriving(i, False)
        sketch.Geometry = out
        sketch.solve()
        for i, value in left:
            if not sketch.Constraints[i].Driving:
                sketch.setDriving(i, True)
            put(i, value)
    sketch.Geometry = out
    sketch.solve()


def scale(sketch, entities, centre, factor, copies=0):
    """SolidWorks' Scale Entities: the entities scale about centre; with copies, that many scaled
    copies are added instead (the n-th at factor**n) and the originals stay."""
    if copies <= 0:
        from .fwsketch import helpers as _helpers
        entities = _helpers.with_all(sketch, entities)
        _spell_out(sketch, entities)
        break_outside_relations(sketch, entities)
        scale_in_place(sketch, list(entities), centre, factor)
        textwhole.moved(sketch, entities, factor=factor, centre=centre)
        return {}
    # every copy first, then all of them scaled in one Geometry write: a Geometry write reads back
    # stale until the next recompute, so scaling copy by copy put the first copy back at full size
    # (fix282: Scale Copy x0.5, 2 copies gave R10 and R2.5)
    made = {k: copy(sketch, entities, App.Placement(), False) for k in range(1, copies + 1)}
    c = App.Vector(centre[0], centre[1], 0)
    out, dims, weights = geomkeep.read(sketch), [], _weights(sketch)
    for k, mapping in made.items():
        for g in mapping.values():
            out[g] = _scaled_geo(out[g], c, factor ** k, g in weights)
        # fix310: the copy keeps its own relations; its length dimensions scale with it (as scale_in_place)
        mine = set(mapping.values())
        for i, d in enumerate(sketch.Constraints):
            if d.Type in _LENGTHS and d.Driving and _refs(d) and all(r in mine for r in _refs(d)):
                dims.append((i, d.Value * factor ** k))
    _write_scaled(sketch, out, dims)
    for k, mapping in made.items():
        textwhole.moved(sketch, list(mapping.values()), factor=factor ** k, centre=centre)
    return made


class ScalePage(_EntitiesPage):
    """SolidWorks' Scale PropertyManager: Entities to Scale; Scale about (pick a point, or type it),
    Scale Factor, Copy and Number of copies (tester SK9-13: the ribbon opened stock Scale, with no
    factor field)."""
    TITLE = "Scale"
    VERB = "Scale"
    ICON = "SKETCH_SCALE_ENTITIES"
    PIXMAP = "Sketcher_Scale"
    TRANSACTION = "Scale Entities"

    def build(self):
        super().build()
        self.keep.hide()                 # SolidWorks' Scale has no Keep relations
        self.repeat.hide()

    def parameters(self, g):
        p = _params()
        self.point_row(g, "Scale about", "The point that stays: click here, then the point, or type it below")
        form = QtWidgets.QFormLayout()
        self.cx = self.number(g, 0.0, " mm", -1e6, 1e6, "Scale about X")
        self.cy = self.number(g, 0.0, " mm", -1e6, 1e6, "Scale about Y")
        self.factor = self.number(g, p.GetFloat("ScaleFactor", 1.0), "", 0.001, 1e4, "Scale Factor")
        for box in (self.cx, self.cy):           # a typed point counts as picked
            box.valueChanged.connect(self._typed_point)
        form.addRow("X:", self.cx)
        form.addRow("Y:", self.cy)
        form.addRow("Scale Factor:", self.factor)
        g.content.addLayout(form)
        self.copy_box = QtWidgets.QCheckBox("Copy", g.body)
        self.copy_box.setChecked(p.GetBool("ScaleCopy", False))
        g.content.addWidget(self.copy_box)
        form = QtWidgets.QFormLayout()
        self.copies = QtWidgets.QSpinBox(g.body)
        self.copies.setRange(1, 100)
        self.copies.setValue(max(1, p.GetInt("ScaleCopies", 1)))
        self.copies.setToolTip("Number of copies")
        self.copies.setKeyboardTracking(False)
        form.addRow("Copies:", self.copies)
        g.content.addLayout(form)
        self._copies_form = form
        self._show_copies(self.copy_box.isChecked())
        self.copy_box.toggled.connect(self._show_copies)
        self.copy_box.toggled.connect(self.changed)
        self.copies.valueChanged.connect(self.changed)
        self._centre_picked = False

    def _show_copies(self, on):
        # no greyed box: Copies shows while Copy is ticked
        self.copies.setEnabled(True)
        self.copies.setVisible(bool(on))
        label = self._copies_form.labelForField(self.copies)
        if label is not None:
            label.setVisible(bool(on))

    def wants_point(self):
        return bool(self.entities or self.active == "base") and not self._centre_picked

    def drop_point(self):
        self._centre_picked = False
        self.point_text("")
        self.changed()

    def _typed_point(self, *args):
        if not self._filling and not self._centre_picked:
            self._centre_picked = True
            self.point_text("Scale Point Defined")
            self.changed()

    def point_picked(self, point, item):
        self._centre_picked = True
        self._filling = True
        self.cx.setValue(point.x)
        self.cy.setValue(point.y)
        self._filling = False
        self.point_text("Scale Point Defined")
        self.activate("entities")
        self.changed()

    def changed(self, *args):
        if self._filling or not hasattr(self, "factor"):
            return
        self.undo_work()
        if not self._centre_picked:
            return                       # the preview waits for the Scale about point
        if not self.entities or abs(self.factor.value() - 1.0) < 1e-12 and not self.copy_box.isChecked():
            return
        self.begin()
        try:
            scale(self.sketch, self.entities, (self.cx.value(), self.cy.value()), self.factor.value(),
                  self.copies.value() if self.copy_box.isChecked() else 0)
        except Exception as error:
            self.show_note("Could not scale: %s" % error, True)
            return
        sketchtoolpm._refresh(self.sketch)
        bad = list(self.sketch.ConflictingConstraints) + list(self.sketch.RedundantConstraints)
        self.show_note("This over-defines the sketch." if bad else "", bool(bad))

    def finish(self):
        super().finish()
        p = _params()
        p.SetFloat("ScaleFactor", self.factor.value())
        p.SetBool("ScaleCopy", self.copy_box.isChecked())
        p.SetInt("ScaleCopies", self.copies.value())


def _num(v):
    return ("%.3f" % v).rstrip("0").rstrip(".")


class _PageCommand:
    def __init__(self, page, menu, tip, pixmap):
        self.page, self.menu, self.tip, self.pixmap = page, menu, tip, pixmap

    def GetResources(self):
        return {"Pixmap": self.pixmap, "MenuText": self.menu, "ToolTip": self.tip, "CmdType": "ForEdit"}

    def IsActive(self):
        return contextbar.sketch_in_edit() is not None

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is not None:
            sketchtoolpm.open_page(self.page(sketch))


COMMANDS = {
    "SWStyle_MoveEntities": (MovePage, "Move Entities", "Moves sketch entities: From/To or X/Y", "Sketcher_Translate"),
    "SWStyle_CopyEntities": (CopyPage, "Copy Entities", "Copies sketch entities: From/To or X/Y", "Sketcher_Clone"),
    "SWStyle_RotateEntities": (RotatePage, "Rotate Entities", "Turns sketch entities about a center",
                               "Sketcher_Rotate"),
    "SWStyle_ScaleEntities": (ScalePage, "Scale Entities", "Scales sketch entities about a point by a factor",
                              "Sketcher_Scale"),
}


def register():
    for name, args in COMMANDS.items():
        try:
            if name not in Gui.listCommands():
                Gui.addCommand(name, _PageCommand(*args))
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (name, error))
