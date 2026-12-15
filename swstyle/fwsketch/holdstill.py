# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move as little as SolidWorks does when a dimension value changes (featcapr5, chain 132).

SolidWorks keeps the start of the dimensioned line where it is and moves its end: a free line 30 long set to 49
moved one point in SolidWorks (the end, along the line: the direction kept) and both ends in FreeCAD's solver,
which spreads the change over every free point. With the setting Sketcher/General FwSolveMoveLeast (off by default)
the start point (and a free line's direction) is held for that one solve with temporary constraints, deleted again at
once; when that cannot be met, the start alone; failing that, the value is set the usual way.
"""
import FreeCAD as App
import Sketcher

GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
OPTION = "FwSolveMoveLeast"


def enabled():
    try:
        return App.ParamGet(GENERAL).GetBool(OPTION, False)
    except Exception:
        return False


def resize_free_arc(sketch, index, quantity):
    """Seed the new radius before solving so a free arc keeps both end angles.

    Only handle an independent arc, optionally tied at its centre. A joined
    endpoint, tangent, equality, block or other relation needs the native
    solve. Never add temporary relations or replace the stored constraint.
    """
    import math
    from .. import geomkeep

    if getattr(sketch, "TypeId", "") != "Sketcher::SketchObject" or getattr(quantity, "Unit", None) != App.Units.Length:
        return False
    cons = sketch.Constraints
    c = cons[index]
    if c.Type not in ("Radius", "Diameter") or not c.Driving or not c.IsActive or c.First < 0:
        return False
    # Equations set their own starting geometry during recompute.
    for path, _ in sketch.ExpressionEngine:
        key = path.lstrip(".")
        if key == "Constraints[%d]" % index or (c.Name and key == "Constraints." + c.Name):
            return False
    geo = c.First
    radius = quantity.Value * (0.5 if c.Type == "Diameter" else 1.)
    if not math.isfinite(radius) or radius <= 1e-7:
        return False
    for k, other in enumerate(cons):
        if k == index or geo not in (other.First, other.Second, other.Third):
            continue
        if other.Type != "Coincident" or not ((other.First == geo and other.FirstPos == 3)
                                               or (other.Second == geo and other.SecondPos == 3)):
            return False
    geos = geomkeep.read(sketch)
    arc = geos[geo]
    if arc.TypeId != "Part::GeomArcOfCircle" or abs(arc.Radius - radius) < 1e-10:
        return False

    if any(g.TypeId == "Part::GeomPoint" and not g.hasExtensionOfType(geomkeep.EXTENSION) for g in geos):
        return False
    # Geometry contains copies. Editing the copy retains its sketch id,
    # construction status, axis, and parameter interval even across 2 pi.
    old = arc.Radius
    arc.Radius = radius
    sketch.Geometry = geos
    try:
        sketch.setDatum(index, quantity)
    except Exception:
        arc.Radius = old
        sketch.Geometry = geos
        raise
    return True


_ROUND = ("Part::GeomCircle", "Part::GeomArcOfCircle")


def _drive_free_circle(sketch, index, quantity, cons, geo, ref, rim, anchor, target, direction):
    """Pin the reference and one center coordinate during a clearance edit.

    Avoid rewriting every geometry when the moving edge is an independent
    circle. An arc needs both end angles preserved, so translate it instead.
    """
    if rim.TypeId != "Part::GeomCircle":
        return False
    if any(j != index and any(i in (other.First, other.Second, other.Third) for i in (geo, ref))
           for j, other in enumerate(cons)):
        return False
    C = Sketcher.Constraint
    # Fix the coordinate transverse to the dominant motion. Otherwise an
    # oblique clearance lets the center drift sideways along the reference.
    transverse = (C("DistanceY", geo, 3, target.y) if abs(direction.x) > abs(direction.y)
                  else C("DistanceX", geo, 3, target.x))
    # A temporary Block can survive abort in the geometry extension.
    # Pin each independent coordinate instead.
    holds = [C("Radius", geo, rim.Radius), transverse]
    if anchor.TypeId == "Part::GeomCircle":
        holds.append(C("Radius", ref, anchor.Radius))
        points = (3,)
    else:
        points = (1, 2) if anchor.TypeId == "Part::GeomLineSegment" else (1,)
    for at in points:
        p = sketch.getPoint(ref, at)
        holds.extend((C("DistanceX", ref, at, p.x), C("DistanceY", ref, at, p.y)))
    added = sketch.addConstraint(holds)
    try:
        sketch.setDatum(index, quantity)
    finally:
        sketch.delConstraints(list(added))
        sketch.solve()
    return (sketch.getPoint(geo, 3)-target).Length < 1e-6


def _translate_free_rim(sketch, index, quantity, cons, geos):
    """Seed a clearance edit by moving a free rim along the measurement line.

    Changing only the datum lets the solver resize the hole, even when
    translation alone would satisfy it. Never detach a related endpoint.
    """
    c = cons[index]
    ends = ((c.First, c.FirstPos), (c.Second, c.SecondPos))
    for moving, fixed in (ends[::-1], ends):
        g, pos = moving
        ref, at = fixed
        rim, anchor = geos[g], geos[ref]
        if pos or rim.TypeId not in _ROUND:
            continue
        if any(j != index and other.IsActive and g in (other.First, other.Second, other.Third)
               and other.Type not in ("Radius", "Diameter") for j, other in enumerate(cons)):
            continue
        center = rim.Location
        if at:
            base = sketch.getPoint(ref, at)
        elif anchor.TypeId == "Part::GeomLineSegment":
            edge = anchor.EndPoint - anchor.StartPoint
            if edge.Length < 1e-7:
                return False
            edge.normalize()
            base = anchor.StartPoint + edge * (center-anchor.StartPoint).dot(edge)
        elif anchor.TypeId in _ROUND:
            base = anchor.Location
        else:
            return False
        direction = center - base
        distance = direction.Length
        if distance < 1e-7:
            return False
        if not at and anchor.TypeId in _ROUND:
            outside = distance - rim.Radius - anchor.Radius
            inside = abs(rim.Radius - anchor.Radius) - distance
        else:
            outside = distance - rim.Radius
            inside = -outside
        if max(outside, inside) < 1e-7 or abs(c.Value - max(outside, inside)) > 1e-6:
            return False
        step = (quantity.Value-c.Value) * (1 if outside > inside else -1)
        if distance + step < 1e-7:
            raise ValueError("This gap reaches or crosses the center. Set the radius or center distance first.")
        if step == 0:
            return True
        delta = direction * (step / distance)
        if (anchor.TypeId in ("Part::GeomCircle", "Part::GeomLineSegment", "Part::GeomPoint")
                and _drive_free_circle(sketch, index, quantity, cons, g, ref, rim, anchor, center+delta, direction)):
            return True
        rim.translate(delta)
        sketch.Geometry = geos
        try:
            sketch.setDatum(index, quantity)
        except Exception:
            rim.translate(-delta)
            sketch.Geometry = geos
            raise
        return True
    return False


def resize_free_gap(sketch, index, quantity):
    """Translate a free rim, or resize one independent rim of a concentric pair."""
    import math
    from .. import geomkeep

    if getattr(sketch, "TypeId", "") != "Sketcher::SketchObject" or getattr(quantity, "Unit", None) != App.Units.Length:
        return False
    cons = sketch.Constraints
    c = cons[index]
    if (c.Type != "Distance" or (c.FirstPos and c.SecondPos) or min(c.First, c.Second) < 0
            or c.First == c.Second or not c.Driving or not c.IsActive):
        return False
    gap = quantity.Value
    if not math.isfinite(gap) or gap <= 1e-7:
        return False
    geos = geomkeep.read(sketch)
    pair = (c.First, c.Second)
    if not any(geos[i].TypeId in _ROUND for i in pair):
        return False
    if any(g.TypeId == "Part::GeomPoint" and not g.hasExtensionOfType(geomkeep.EXTENSION) for g in geos):
        return False
    for path, _ in sketch.ExpressionEngine:
        key = path.lstrip(".")
        if key == "Constraints[%d]" % index or (c.Name and key == "Constraints." + c.Name):
            return False

    if (c.FirstPos or c.SecondPos or not all(geos[i].TypeId in _ROUND for i in pair)
            or (geos[c.First].Location-geos[c.Second].Location).Length > 1e-9):
        return _translate_free_rim(sketch, index, quantity, cons, geos)
    inner, outer = sorted(pair, key=lambda g: geos[g].Radius)

    def independent(geo):
        for k, other in enumerate(cons):
            if k == index or geo not in (other.First, other.Second, other.Third):
                continue
            if other.Type == "Coincident" and ((other.First == geo and other.FirstPos == 3)
                                                or (other.Second == geo and other.SecondPos == 3)):
                continue
            return False
        return True

    # Prefer changing the outer rim. If only the bore is free, keep
    # the located outer rim. Leave linked profiles to the regular solver.
    if independent(outer):
        rim, radius = geos[outer], geos[inner].Radius + gap
    elif independent(inner):
        rim, radius = geos[inner], geos[outer].Radius - gap
    else:
        return False
    if not math.isfinite(radius) or radius <= 1e-7:
        return False
    old = rim.Radius
    if gap == c.Value and radius == old:
        return True
    rim.Radius = radius
    sketch.Geometry = geos
    try:
        sketch.setDatum(index, quantity)
    except Exception:
        rim.Radius = old
        sketch.Geometry = geos
        raise
    return True


def _free(sketch):
    try:
        return {(int(g), int(p)) for g, p in sketch.getGeometryWithDependentParameters()}
    except Exception:
        return None


def held_points(sketch, index):
    """What SolidWorks keeps when constraint index changes value: ([points], [lines]). The points: the dimensioned
    line's start, the first point of a point-to-point dimension, the centre of a circle or arc, when still free. The
    lines: a line whose own length is set keeps its direction."""
    try:
        c = sketch.Constraints[index]
    except Exception:
        return [], []
    if c.Type not in ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter"):
        return [], []
    g, pos = c.First, int(c.FirstPos)
    if g is None or g < 0:
        return [], []
    try:
        kind = type(sketch.Geometry[g]).__name__
    except Exception:
        return [], []
    lines = [g] if (c.Type == "Distance" and pos == 0 and c.Second in (None, -2000)
                    and kind == "LineSegment") else []
    if pos == 0:
        if kind == "LineSegment":
            pos = 1
        elif kind in ("Circle", "ArcOfCircle"):
            pos = 3
        else:
            return [], lines
    free = _free(sketch)
    points = [(g, pos)] if free is not None and (g, pos) in free else []
    return points, lines


class _Holds(list):
    """Indices at insertion time and the names owned by this one solve."""
    def __init__(self, sketch):
        super().__init__()
        self.sketch = sketch
        self.names = set()


def _hold(sketch, points, lines=()):
    import uuid
    prefix = "FwHoldStill" + uuid.uuid4().hex + "_"
    temps = _Holds(sketch)

    def add(constraint):
        index = sketch.addConstraint(constraint)
        temps.append(index)
        name = prefix + str(len(temps))
        sketch.renameConstraint(index, name)
        temps.names.add(name)

    try:
        for g, pos in points:
            p = sketch.getPoint(g, pos)
            add(Sketcher.Constraint("DistanceX", g, pos, p.x))
            add(Sketcher.Constraint("DistanceY", g, pos, p.y))
        for g in lines:
            d = sketch.getPoint(g, 2) - sketch.getPoint(g, 1)
            import math
            add(Sketcher.Constraint("Angle", g, math.atan2(d.y, d.x)))
    except Exception:
        # Still in setup. No relation has run, so even a row we failed
        # to name can be removed by the index returned by addConstraint.
        for index in reversed(temps):
            sketch.delConstraint(index)
        raise
    return temps


def _try(sketch, index, quantity, points, lines):
    temps = []
    try:
        temps = _hold(sketch, points, lines)
        sketch.setDatum(index, quantity)
        ok = sketch.solve() == 0
    except Exception:
        ok = False
    _release(sketch, temps)
    return ok


def _release(sketch, temps):
    """A relation can drop earlier rows. Never use stale indices or a name prefix."""
    if not isinstance(temps, _Holds) or temps.sketch is not sketch or not temps.names:
        return
    rows = [(i, c.Name) for i, c in enumerate(sketch.Constraints) if c.Name in temps.names]
    for i, name in reversed(rows):
        sketch.delConstraint(i)
        temps.names.remove(name)
    temps.names.clear()


def set_datum(sketch, index, quantity):
    """sketch.setDatum(index, quantity), with the SolidWorks hold when the setting is on."""
    points, lines = held_points(sketch, index) if enabled() else ([], [])
    tries = [t for t in ((points, lines), (points, []), ([], lines)) if t[0] or t[1]]
    for held_points_, held_lines in tries:
        if _try(sketch, index, quantity, held_points_, held_lines):
            sketch.solve()
            return None
    return sketch.setDatum(index, quantity)


def _curve_points(sketch, g):
    kind = type(sketch.Geometry[g]).__name__
    if kind == "LineSegment":
        return [(g, 1), (g, 2)]
    if kind == "Circle":
        return [(g, 3)]
    if kind == "Point":
        return [(g, 1)]
    return [(g, 1), (g, 2), (g, 3)]


def relation_tiers(sketch, items):
    """What to hold while a relation is added, best first (featcapr5 100-102, SolidWorks): the entity drawn first
    stays (the same line stays whatever the pick order); of the newest line its start stays too where it can
    (Parallel and Equal moved one point in SolidWorks); picked points move before curves (Midpoint moved only the
    point). [[(geo, pos)]]; only points that are still free."""
    if not enabled():
        return []
    free = _free(sketch)
    if not free:
        return []
    curves = sorted({e.geo for e in items if getattr(e, "kind", "") != "point" and e.geo >= 0})
    pts = [(e.geo, int(e.pos)) for e in items if getattr(e, "kind", "") == "point" and e.geo >= 0]
    if pts:
        held = [p for g in curves for p in _curve_points(sketch, g)] + pts[:-1]
        newest = None
    elif len(curves) >= 2:
        held = [p for g in curves[:-1] for p in _curve_points(sketch, g)]
        newest = curves[-1]
    else:
        return []
    base = [p for p in held if p in free]
    tiers = []
    if newest is not None and type(sketch.Geometry[newest]).__name__ == "LineSegment" and (newest, 1) in free:
        tiers.append(base + [(newest, 1)])
    if base:
        tiers.append(base)
    return tiers


def hold(sketch, points):
    """Temporary constraints holding points where they are: their indices (release() deletes them)."""
    return _hold(sketch, points)


def release(sketch, temps):
    _release(sketch, temps)
