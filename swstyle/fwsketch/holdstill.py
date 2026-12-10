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


def _hold(sketch, points, lines=()):
    n0 = len(sketch.Constraints)
    for g, pos in points:
        p = sketch.getPoint(g, pos)
        sketch.addConstraint(Sketcher.Constraint("DistanceX", g, pos, p.x))
        sketch.addConstraint(Sketcher.Constraint("DistanceY", g, pos, p.y))
    for g in lines:
        d = sketch.getPoint(g, 2) - sketch.getPoint(g, 1)
        import math
        sketch.addConstraint(Sketcher.Constraint("Angle", g, math.atan2(d.y, d.x)))
    temps = list(range(n0, len(sketch.Constraints)))
    for k, i in enumerate(temps):
        sketch.renameConstraint(i, "FwHoldStill%d" % k)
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
    """Delete the holds (found by name: a relation that dropped a row before them moved their indices)."""
    mine = [i for i, c in enumerate(sketch.Constraints) if (c.Name or "").startswith("FwHoldStill")]
    for i in sorted(mine or temps, reverse=True):
        try:
            sketch.delConstraint(i)
        except Exception:
            pass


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
