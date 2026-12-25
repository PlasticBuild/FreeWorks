# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Offset Entities PropertyManager.

Pick sketch entities, type the distance; the offset appears at once and
follows every change, the check keeps it (one Undo), the cross takes it back.

Parameters, as in SolidWorks:
- the distance, Reverse (the other side), Select chain (one pick takes every
  entity joined end to end), Bi-directional (both sides) and Cap ends (with
  Bi-directional on an open chain: arcs or lines close the ends);
- Add dimensions: the offset is tied to its base and one dimension drives it;
- Construction geometry: the base and/or the offset become construction.

Corners join as SolidWorks joins them: tangent joints stay tangent, sharp
corners are extended or trimmed to meet. A closed chain offsets outwards
unless Reverse is checked.

The offset is tied to its base (SolidWorks' Offset relation): an offset line
is Parallel to its base line, an offset arc or circle shares its centre. With
Add dimensions each offset entity also keeps its distance: the first distance
is the dimension shown, the others are hidden and follow it by an expression,
and a short construction line holds each open end square to its base end.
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
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets
from . import unitbox    # number boxes that take units and arithmetic (SolidWorks)

from . import contextbar, dimtools, relationspm, sketchtoolpm

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/OffsetEntities"
DIMENSION_NAME = "Offset"
CAP_KINDS = ("Arcs", "Lines")
TOL = 1e-7


class OffsetError(Exception):
    pass


HIDDEN_ENDS = "FwOffsetEndsHidden"     # Sketcher/General, on by default (SW_GENERAL_ON)


def hidden_ends():
    """SolidWorks' Offset Entities on an open chain adds the offset and nothing else (featcap-sk051c OF-1:
    no joining lines, with or without Cap ends). On: the construction line that holds each open end
    square to its base end is a hidden helper. Off: a visible construction line, as before."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(HIDDEN_ENDS, False)
    except Exception:
        return False


def _params():
    return App.ParamGet(PARAMS)


def _kind(geo):
    name = type(geo).__name__
    return {"LineSegment": "line", "ArcOfCircle": "arc", "Circle": "circle"}.get(name)


def _v(x, y):
    return App.Vector(x, y, 0)


def _cross(a, b):
    return a.x * b.y - a.y * b.x


def _left(t):
    return _v(-t.y, t.x)


# --------------------------------------------------------------------------- chains
def _ends(geo):
    return geo.StartPoint, geo.EndPoint


def _geo(sketch, g):
    """The sketch's own geometry g, or for a model edge (external geometry, g <= -3) its copy in
    the sketch plane."""
    return _turned(sketch.Geometry[g] if g >= 0 else sketch.ExternalGeo[-g - 1])


def _turned(geo):
    """An arc of a model edge can run clockwise. The sketch numbers its ends the other way round then, so
    this is the same arc running counter-clockwise."""
    if _kind(geo) != "arc" or geo.Axis.z >= 0:
        return geo
    import Part
    c = geo.Center
    first, last = (math.atan2(p.y - c.y, p.x - c.x) for p in (geo.EndPoint, geo.StartPoint))
    return Part.ArcOfCircle(Part.Circle(c, App.Vector(0, 0, 1), geo.Radius), first,
                            last if last > first else last + math.tau)


RELATION_PREFIX = "FWOffset_"   # the relation that holds an offset entity: one SolidWorks Offset Entities row


def _name_relation(sketch, index):
    """Names the relation holding an offset entity, so that Existing Relations shows it as
    SolidWorks' "Offset Entities" (relationspm)."""
    if index is None:
        return
    names = {c.Name for c in sketch.Constraints}
    k = 0
    while "%s%d" % (RELATION_PREFIX, k) in names:
        k += 1
    try:
        sketch.renameConstraint(index, "%s%d" % (RELATION_PREFIX, k))
    except Exception as _fw_err:
        _fw_log("offsetentities.py:102", _fw_err)


def _same(a, b):
    return (a - b).Length < 1e-6


def _endpoint_lookup(geometry, ids):
    """Preserve pick order at branches. Cells only narrow the exact 3D test."""
    ends = {g: _ends(geometry[g]) for g in ids}
    if len(ends) <= 8:
        def nearby(p, skip):
            return [g for g, (a, b) in ends.items()
                    if g not in skip and (_same(p, a) or _same(p, b))]
        return nearby

    def cell(p):
        return math.floor(p.x * 5e5), math.floor(p.y * 5e5)

    cells = {}
    for rank, (g, pair) in enumerate(ends.items()):
        for q in pair:
            cells.setdefault(cell(q), []).append((rank, g, q))

    def nearby(p, skip):
        x, y = cell(p)
        hits = set()
        for i in (x-1, x, x+1):
            for j in (y-1, y, y+1):
                for rank, g, q in cells.get((i, j), ()):
                    if g not in skip and _same(p, q):
                        hits.add((rank, g))
        return [g for _, g in sorted(hits)]
    return nearby


def connected(sketch, geos):
    """Select chain: the picked entities and every line or arc joined to them end to end."""
    geometry = sketch.Geometry
    out = list(dict.fromkeys(geos))
    # Model edges come as whole loops. Only sketch entities grow here.
    todo = [g for g in out if g >= 0 and _kind(geometry[g]) in ("line", "arc")]
    if not todo:
        return out
    nearby = _endpoint_lookup(geometry, (i for i, geo in enumerate(geometry)
                                        if _kind(geo) in ("line", "arc")))
    seen = set(out)
    while todo:
        g = todo.pop()
        for p in _ends(geometry[g]):
            for h in nearby(p, seen):
                if sketch.getConstruction(h) == sketch.getConstruction(g):
                    out.append(h)
                    seen.add(h)
                    todo.append(h)
    return out


def chains(sketch, geos):
    """The picked entities as chains: [(items, closed)], items [(geo, reversed)] in walking order."""
    geometry = sketch if isinstance(sketch, _Geometry) else _Geometry(sketch)
    out = []
    rest = []
    for g in dict.fromkeys(geos):
        kind = _kind(geometry[g])
        if kind == "circle":
            out.append(([(g, False)], True))
        elif kind in ("line", "arc"):
            rest.append(g)

    neighbours = _endpoint_lookup(geometry, rest)
    used = set()
    while len(used) < len(rest):
        left = [g for g in rest if g not in used]
        start, rev = left[0], False
        for g in left:      # start at an open end when there is one
            s, e = _ends(geometry[g])
            if not neighbours(s, {g}):
                start, rev = g, False
                break
            if not neighbours(e, {g}):
                start, rev = g, True
                break
        items = [(start, rev)]
        used.add(start)
        first = _ends(geometry[start])[1 if rev else 0]
        here = _ends(geometry[start])[0 if rev else 1]
        while True:
            nxt = neighbours(here, used)
            if not nxt:
                break
            h = nxt[0]
            s, e = _ends(geometry[h])
            r = not _same(s, here)
            items.append((h, r))
            used.add(h)
            here = s if r else e
        closed = len(items) > 1 and _same(here, first)
        out.append((items, closed))
    return out


class _Geometry:
    """sketch.Geometry indexed by geo id, model edges (negative ids) included."""

    def __init__(self, sketch):
        # Each access to Sketch.Geometry copies every entity. Keep a
        # snapshot for this read-only plan, never across sketch edits.
        self.Geometry = sketch.Geometry
        self.sketch = sketch

    @property
    def ExternalGeo(self):
        if not hasattr(self, "_external"):
            self._external = self.sketch.ExternalGeo
        return self._external

    def __getitem__(self, g):
        return _geo(self, g)


# --------------------------------------------------------------------------- offset curves
def _tangent(geo, rev, at_end):
    """The walking direction at the start (at_end False) or the end of an entity."""
    if _kind(geo) == "line":
        t = geo.EndPoint - geo.StartPoint
    else:
        p = (geo.EndPoint if at_end != rev else geo.StartPoint) - geo.Center
        t = _v(-p.y, p.x)
    t = _v(t.x, t.y)
    t.normalize()
    return -t if rev else t


def _point_at_start(geo, rev):
    return geo.EndPoint if rev else geo.StartPoint


def _point_at_end(geo, rev):
    return geo.StartPoint if rev else geo.EndPoint


def _offset_curve(geo, rev, d):
    """('line', point, direction) or ('circle', centre, radius) at d to the left of the walk."""
    if _kind(geo) == "line":
        t = _tangent(geo, rev, False)
        return ("line", _point_at_start(geo, rev) + _left(t) * d, t)
    r = geo.Radius + (d if rev else -d)
    if r <= TOL:
        raise OffsetError("The offset distance is too large for the arc's radius.")
    return ("circle", geo.Center, r)


def _same_side(roots, corner, centre, axis):
    """Of the two places where an offset arc meets the next curve, the one on the corner's side of the axis they mirror
    about. A corner stays on its side while the distance grows, so this is where it really gets to. The nearest one can
    be the other one."""
    side = _cross(axis, corner - centre)
    if abs(side) < 1e-7 * axis.Length:
        return roots            # a cusp: both start in the same place
    return [q for q in roots if _cross(axis, q - centre) * side >= 0] or roots


def _meet(c1, c2, near, corner):
    """Where two offset curves meet: where the corner between them moves to, near `near`."""
    roots = []
    if c1[0] == "line" and c2[0] == "line":
        den = _cross(c1[2], c2[2])
        if abs(den) > 1e-12:
            s = _cross(c2[1] - c1[1], c2[2]) / den
            roots.append(c1[1] + c1[2] * s)
    elif c1[0] == "circle" and c2[0] == "circle":
        d = c2[1] - c1[1]
        L = d.Length
        if L > TOL and abs(c1[2] - c2[2]) <= L <= c1[2] + c2[2] + 1e-9:
            a = (c1[2] ** 2 - c2[2] ** 2 + L * L) / (2 * L)
            h = math.sqrt(max(c1[2] ** 2 - a * a, 0.0))
            m = c1[1] + d * (a / L)
            n = _left(d * (1.0 / L))
            roots += _same_side([m + n * h, m - n * h], corner, c1[1], d)
    else:
        line, circle = (c1, c2) if c1[0] == "line" else (c2, c1)
        p, t = line[1], line[2]
        f = p - circle[1]
        b = f.dot(t)
        disc = b * b - (f.dot(f) - circle[2] ** 2)
        if disc >= -1e-9:
            s = math.sqrt(max(disc, 0.0))
            roots += _same_side([p + t * (-b + s), p + t * (-b - s)], corner, circle[1], _left(t))
    if not roots:
        return None
    return min(roots, key=lambda q: (q - near).Length)


def offset_chain(sketch, items, closed, d):
    """The offset of one chain at d (positive: left of the walk): a list of
    (Part geometry, base geo, reversed, tangent-joined-to-next)."""
    import Part
    geos = [_geo(sketch, g) for g, _r in items]
    if len(items) == 1 and _kind(geos[0]) == "circle":
        c = geos[0]
        r = c.Radius - d
        if r <= TOL:
            raise OffsetError("The offset distance is too large for the circle's radius.")
        return [(Part.Circle(c.Center, App.Vector(0, 0, 1), r), items[0][0], False, False)]
    curves = [_offset_curve(geo, rev, d) for geo, (_g, rev) in zip(geos, items)]
    n = len(items)
    joints = n if closed else n - 1
    starts = [None] * n
    ends = [None] * n
    tangent = [False] * n
    for k in range(joints):
        j = (k + 1) % n
        q = _point_at_end(geos[k], items[k][1])
        t1 = _tangent(geos[k], items[k][1], True)
        t2 = _tangent(geos[j], items[j][1], False)
        if abs(_cross(t1, t2)) < 1e-9 and t1.dot(t2) > 0:
            p = q + _left(t1) * d
            tangent[k] = True
        else:
            p = _meet(curves[k], curves[j], q + (_left(t1) + _left(t2)) * (0.5 * d), q)
            if p is None:
                raise OffsetError("The offset of two joined entities does not meet: try a smaller distance.")
        ends[k] = p
        starts[j] = p
    if not closed:
        starts[0] = _point_at_start(geos[0], items[0][1]) + _left(_tangent(geos[0], items[0][1], False)) * d
        ends[-1] = _point_at_end(geos[-1], items[-1][1]) + _left(_tangent(geos[-1], items[-1][1], True)) * d
    out = []
    for k, (geo, (g, rev)) in enumerate(zip(geos, items)):
        ps, pe = starts[k], ends[k]
        if _kind(geo) == "line":
            t = _tangent(geo, rev, False)
            if (pe - ps).Length < 1e-6 or (pe - ps).dot(t) <= 0:
                raise OffsetError("The offset distance is too large: a line would turn back.")
            out.append((Part.LineSegment(ps, pe), g, False, tangent[k]))
        else:
            c, r = curves[k][1], curves[k][2]
            # each end turns by less than half a turn on the way, so what is left of the arc is known exactly
            lo_at, hi_at = (pe, ps) if rev else (ps, pe)
            angle = lambda q: math.atan2(q.y - c.y, q.x - c.x)
            first = angle(geo.StartPoint)
            lo, hi = (u + math.remainder(angle(q) - u, math.tau)
                      for u, q in ((first, lo_at), (first + geo.LastParameter - geo.FirstParameter, hi_at)))
            if (hi - lo) * r < 1e-6:
                raise OffsetError("The offset distance is too large: an arc would turn inside out.")
            if hi - lo > math.tau - 1e-6:
                raise OffsetError("The offset distance is too large: an arc would run into itself.")
            out.append((Part.ArcOfCircle(Part.Circle(c, App.Vector(0, 0, 1), r), lo, hi), g, rev, tangent[k]))
    return out


def _area(sketch, items):
    """Signed area inside a closed chain (positive: the walk runs anticlockwise)."""
    pts = []
    for g, rev in items:
        geo = _geo(sketch, g)
        ps = [geo.value(geo.FirstParameter + (geo.LastParameter - geo.FirstParameter) * i / 8.0)
              for i in range(9)] if _kind(geo) == "arc" else [geo.StartPoint, geo.EndPoint]
        pts += list(reversed(ps)) if rev else ps
    return 0.5 * sum(_cross(a, b) for a, b in zip(pts, pts[1:] + pts[:1]))


def side(sketch, items, closed, reverse):
    """+1: offset to the left of the walk, -1: to the right. Closed chains go outwards
    unless reversed; circles count as walked anticlockwise."""
    if closed:
        ccw = True if len(items) == 1 and _kind(_geo(sketch, items[0][0])) == "circle" \
            else _area(sketch, items) > 0
        s = -1 if ccw else 1
    else:
        s = 1
    return -s if reverse else s


# --------------------------------------------------------------------------- making it
def _pos(geo, rev, at_end):
    """The sketch point id of a new entity's walking start or end."""
    if _kind(geo) == "line":
        return 2 if at_end else 1
    return (1 if at_end else 2) if rev else (2 if at_end else 1)


def _free_name(sketch, base):
    names = {c.Name for c in sketch.Constraints}
    name, k = base, 1
    while name in names:
        k += 1
        name = "%s%d" % (base, k)
    return name


def _tie_dimensions(sketch, distances):
    """The first distance is the dimension shown; the others are hidden and follow it."""
    distances = [i for i in distances if i is not None]
    if not distances:
        return None
    name = _free_name(sketch, DIMENSION_NAME)
    sketch.renameConstraint(distances[0], name)
    _follow(sketch, name, distances[1:])
    return distances[0]


def _follow(sketch, name, distances):
    """Hides the distances and ties each to the one called name."""
    if not distances:
        return
    from .fwsketch import holdstill
    sketch.setVirtualSpace(distances, True)
    taken, k = {c.Name for c in sketch.Constraints}, 0
    for i in distances:
        # named after the shown one, so they can go with it (FollowerWatch)
        k += 1
        while "%s_t%d" % (name, k) in taken:
            k += 1
        sketch.renameConstraint(i, "%s_t%d" % (name, k))
    with holdstill.at_rest(sketch, len(distances)):
        for i in distances:
            sketch.setExpression(".Constraints[%d]" % i, ".Constraints.%s" % name)


class FollowerWatch:
    """Deleting the shown Offset dimension left its hidden followers bound to a name that is gone:
    the sketch could not recompute ("No attribute named 'Offset'", Invalid). SolidWorks: the offset
    entities just lose the distance (under defined). Here the dangling bindings go, and the hidden
    followers made for that dimension go with them, in the same step (fix154). App observer only."""

    def __init__(self):
        self.busy = False

    def slotChangedObject(self, obj, prop):
        if prop != "Constraints" or self.busy or getattr(obj, "TypeId", "") != "Sketcher::SketchObject":
            return
        try:
            engine = obj.ExpressionEngine
        except Exception:
            return
        if not engine:
            return
        # Only _tie_dimensions creates these direct, hidden distance links.
        # A formula starting with .Constraints.Offset can be a user expression.
        prefix = ".Constraints."
        links = {}
        for path, expr in engine:
            if not path.startswith(prefix + DIMENSION_NAME) or not expr.startswith(prefix):
                continue
            # Renaming the visible dimension updates the expression but
            # leaves the hidden follower's Offset[digits]_t[digits] name.
            name = path[len(prefix):]
            group, marker, number = name[len(DIMENSION_NAME):].partition("_t")
            if not marker or not number.isdecimal() or (group and not group.isdecimal()):
                continue
            master = expr[len(prefix):]
            # Accept a plain dimension name only, never a calculation.
            if master.replace(" ", "_").isidentifier():
                links[name] = (path, master)
        if not links:
            return
        constraints = obj.Constraints
        names = {c.Name for c in constraints if c.Name}
        if all(master in names for _, master in links.values()):
            return
        mine = [i for i, c in enumerate(constraints)
                if c.Name in links and links[c.Name][1] not in names
                and c.Type in ("Distance", "DistanceX", "DistanceY")
                and c.Second is not None and c.Second > -2000
                and getattr(c, "InVirtualSpace", False)]
        if not mine:
            return
        self.busy = True
        try:
            mine.reverse()
            for i in mine:
                obj.setExpression(links[constraints[i].Name][0], None)
            if hasattr(obj, "delConstraints"):
                obj.delConstraints(mine)
            else:
                for i in mine:
                    obj.delConstraint(i)
        except Exception as error:
            App.Console.PrintLog("FreeCAD offset followers: %s\n" % error)
        finally:
            self.busy = False


_WATCH = None


def _held(sketch, geo):
    """'Horizontal' or 'Vertical' when a relation holds the line so, else None."""
    for c in sketch.Constraints:
        if c.Type in ("Horizontal", "Vertical") and c.First == geo and c.Second in (None, -2000) \
                and getattr(c, "Driving", True):
            return c.Type
    return None


def copies_hv():
    """Mod/Sketcher/General FwOffsetCopiesHV (default on): an offset of a Horizontal or Vertical line gets the
    same Horizontal or Vertical relation instead of Parallel (SolidWorks read 98: Horizontal, Vertical, the corner
    Coincident and one Offset relation on the new chain)."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool("FwOffsetCopiesHV", True)
    except Exception:
        return True


def _keep_direction(sketch, C, g, base):
    """The relation that keeps the offset line g along its base line: Parallel, or the base's own
    Horizontal / Vertical (same freedom removed, SolidWorks' list)."""
    if base >= 0 and copies_hv():
        held = _held(sketch, base)
        if held is not None:
            return C(held, g)
    return C("Parallel", g, base)


def _distance(sketch, base, g, d, start=1):
    """The offset's distance from its base. A point-to-line or circle-to-circle distance has no
    side, so a big change to the base can flip the offset across it; for a base line held
    horizontal or vertical a DistanceY or DistanceX between the start points keeps the side.
    An arc's is measured at the end of the base arc (start: 1 or 2). FreeCAD draws a distance between
    two arcs to the right of their centre, where there may be no arc: as two circles, with the value on
    the far side."""
    C = dimtools._constraint
    geo = sketch.Geometry[g]
    if _kind(geo) == "arc":
        return C("Distance", base, start, g, d)
    if _kind(geo) != "line":
        return C("Distance", base, g, d)
    held = _held(sketch, base)
    if held:
        a, b = sketch.getPoint(base, 1), sketch.getPoint(g, 1)
        kind, delta = ("DistanceY", b.y - a.y) if held == "Horizontal" else ("DistanceX", b.x - a.x)
        return C(kind, base, 1, g, 1, d) if delta > 0 else C(kind, g, 1, base, 1, d)
    return C("Distance", g, 1, base, d)


def plan_offset(sketch, geos, distance, reverse=False, bidirectional=False, select_chain=True):
    """Works out every offset without touching the sketch, so that a distance that is too large
    adds nothing: [(items, closed, [(d, parts)])]. Raises OffsetError with the reason."""
    if distance <= TOL:
        raise OffsetError("The offset distance must be more than zero.")
    picked = connected(sketch, geos) if select_chain else list(geos)
    sketch = _Geometry(sketch)
    groups = chains(sketch, picked)
    if not groups:
        raise OffsetError("Select lines, arcs or circles to offset.")
    plans = []
    for items, closed in groups:
        s = side(sketch, items, closed, reverse)
        sides = [s * distance] + ([-s * distance] if bidirectional else [])
        plans.append((items, closed, [(d, offset_chain(sketch, items, closed, d)) for d in sides]))
    return plans


def _line_constraints(sketch, constraints, solved=False):
    # Parallel and point-to-line dimensions each remove one degree of
    # freedom. Keep a group only when every member was independent.
    # solved: the caller's last step was a solve, which need not be made again.
    before, bad = (sketch.DoF, bool(dimtools._flagged(sketch)[0])) if solved else dimtools.state(sketch)
    if not bad and before >= len(constraints):
        start = len(sketch.Constraints)
        try:
            ids = list(sketch.addConstraint(constraints))
            if (sketch.solve() == 0 and not dimtools._flagged(sketch)[0]
                    and before - sketch.DoF == len(constraints)
                    and ids == list(range(start, start + len(constraints)))):
                return ids
        except Exception as error:
            _fw_log("offsetentities.batch", error)
        # Restore the original order of individual attempts on a conflict.
        dimtools._drop(sketch, range(start, len(sketch.Constraints)))
        sketch.solve()
    return [dimtools.attempt(sketch, c) for c in constraints]


def _on_one_circle(sketch, parts, closed):
    """The joints (k: between piece k and the next) of two arcs of one circle, where Tangent is one relation too much:
    the second piece then got neither its centre nor its distance, and stayed behind when the distance was
    changed, or the sketch was over-defined. A whole circle in pieces keeps Tangent at its last joint, for the last
    piece's centre."""
    n, out = len(parts), set()
    for k in range(n if closed and n > 1 else n - 1):
        (p, a, _r, _t), (q, b, _r2, _t2) = parts[k], parts[(k + 1) % n]
        if _kind(p) == "line" or _kind(q) == "line" or a == b:
            continue
        one, two = _geo(sketch, a), _geo(sketch, b)
        if (one.Center - two.Center).Length < 1e-6 and abs(one.Radius - two.Radius) < 1e-6:
            out.add(k)
    if closed and n > 1 and len(out) == n:
        out.discard(n - 1)
    return out


def make_offset(sketch, geos, distance, reverse=False, bidirectional=False, cap=None,
                select_chain=True, base_construction=False, offset_construction=False, dimensions=True,
                plans=None):
    """Adds the offset of the entities; returns the new geo ids and the dimensions shown."""
    import Part
    C = dimtools._constraint
    if plans is None:
        plans = plan_offset(sketch, geos, distance, reverse, bidirectional, select_chain)
    new, shown = [], []
    for items, closed, sides in plans:
        made, dim = [], None
        # with arc caps on an open chain the caps hold the second side (Tangent at both ends, round
        # the base ends): its own distances would make the cap ends redundant, so the solver dropped
        # them and a later distance edit opened the outline (tester SK9-03). One dimension drives both.
        arc_caps = cap == "Arcs" and bidirectional and not closed and len(sides) == 2
        for side_index, (d, parts) in enumerate(sides):
            ids = [sketch.addGeometry(p, offset_construction) for p, _b, _r, _t in parts]
            new += ids
            made.append((d, parts, ids))
            n = len(parts)
            cons = []
            one_circle = _on_one_circle(sketch, parts, closed)
            for k in range(n if closed and n > 1 else n - 1):
                j = (k + 1) % n
                a = (ids[k], _pos(parts[k][0], parts[k][2], True))
                b = (ids[j], _pos(parts[j][0], parts[j][2], False))
                cons.append(C("Tangent" if parts[k][3] and k not in one_circle else "Coincident", a[0], a[1], b[0], b[1]))
            if cons:
                sketch.addConstraint(cons)
            # SolidWorks' Offset relation: parallel lines, shared centres
            batch = n >= 4 and all(base >= 0 and _kind(p) == "line" and not tangent
                                   for p, base, _, tangent in parts)
            if batch:
                _line_constraints(sketch, [_keep_direction(sketch, C, g, part[1]) for part, g in zip(parts, ids)])
            else:
                free = None         # the freedom left as of the last solve: each attempt ends with one
                for (p, base, _r, _t), g in zip(parts, ids):
                    if _kind(p) == "line":
                        held = dimtools.attempt(sketch, _keep_direction(sketch, C, g, base), free)
                    else:
                        held = dimtools.attempt(sketch, C("Coincident", g, 3, base, 3), free)
                    free = sketch.DoF
                    if base < 0:        # offset from a model edge: SolidWorks' one Offset Entities relation
                        _name_relation(sketch, held)
            if not dimensions or (arc_caps and side_index == 1):
                continue
            if batch:
                dists = _line_constraints(sketch, [_distance(sketch, part[1], g, abs(d))
                                                   for part, g in zip(parts, ids)], True)
            else:
                dists = []
                for (p, base, rev, _t), g in sorted(zip(parts, ids), key=lambda x: _kind(x[0][0]) != "line"):
                    dists.append(dimtools.attempt(sketch, _distance(sketch, base, g, abs(d), 2 if rev else 1), sketch.DoF))
            if not closed:
                for k, at_end in ((0, False), (n - 1, True)):
                    base, rev = items[k]
                    bgeo = _geo(sketch, base)
                    bpos = (2 if at_end else 1) if not rev else (1 if at_end else 2)
                    bp = bgeo.EndPoint if bpos == 2 else bgeo.StartPoint
                    opos = _pos(parts[k][0], parts[k][2], at_end)
                    op = sketch.getPoint(ids[k], opos)
                    if hidden_ends():
                        # SolidWorks shows only the offset entity (featcap-sk051c OF-1): the line holding
                        # the end square is a hidden helper (not drawn, not picked, deleted with its owner)
                        from .fwsketch import helpers as _helpers
                        line = _helpers.add_helper(sketch, Part.LineSegment(bp, op), "offsetend", 3)
                    else:
                        line = sketch.addGeometry(Part.LineSegment(bp, op), True)
                    first = len(sketch.Constraints)
                    sketch.addConstraint([C("Coincident", line, 1, base, bpos), C("Coincident", line, 2, ids[k], opos)])
                    square = C("Perpendicular", line, base) if _kind(bgeo) == "line" else C("PointOnObject", base, 3, line)
                    if dimtools.attempt(sketch, square) is None:
                        sketch.delGeometry(line)
                    else:
                        sketch.setVirtualSpace(list(range(first, len(sketch.Constraints))), True)
            dim = _tie_dimensions(sketch, dists)
            if dim is not None:
                shown.append(dim)
        if cap and len(made) == 2 and not closed:
            (d1, p1, i1), (d2, p2, i2) = made
            n = len(items)
            for k, at_end in ((0, False), (n - 1, True)):
                base, rev = items[k]
                bgeo = _geo(sketch, base)
                bpos = (2 if at_end else 1) if not rev else (1 if at_end else 2)
                centre = bgeo.EndPoint if bpos == 2 else bgeo.StartPoint
                pos1 = _pos(p1[k][0], p1[k][2], at_end)
                pos2 = _pos(p2[k][0], p2[k][2], at_end)
                a, b = sketch.getPoint(i1[k], pos1), sketch.getPoint(i2[k], pos2)
                if cap == "Lines":
                    g = sketch.addGeometry(Part.LineSegment(a, b), offset_construction)
                    ends = ((g, 1, i1[k], pos1), (g, 2, i2[k], pos2))
                else:
                    t = _tangent(bgeo, rev, at_end)
                    away = centre + (t if at_end else -t) * distance
                    a1 = math.atan2(a.y - centre.y, a.x - centre.x)
                    a2 = math.atan2(b.y - centre.y, b.x - centre.x)
                    mid = math.atan2(away.y - centre.y, away.x - centre.x)
                    lo, hi = a1, a2
                    while hi <= lo:
                        hi += 2 * math.pi
                    m = mid
                    while m < lo:
                        m += 2 * math.pi
                    flipped = m > hi
                    if flipped:
                        lo, hi = a2, a1
                        while hi <= lo:
                            hi += 2 * math.pi
                    g = sketch.addGeometry(Part.ArcOfCircle(Part.Circle(centre, App.Vector(0, 0, 1), distance), lo, hi),
                                           offset_construction)
                    ends = ((g, 2 if flipped else 1, i1[k], pos1), (g, 1 if flipped else 2, i2[k], pos2))
                    dimtools.attempt(sketch, C("Coincident", g, 3, base, bpos))
                new.append(g)
                for k_end, c in enumerate(ends):
                    if cap != "Lines" and k_end == 1:
                        # the second side meets the cap tangent, as SolidWorks' capped offset
                        if dimtools.attempt(sketch, C("Tangent", *c)) is not None:
                            continue
                    dimtools.attempt(sketch, C("Coincident", *c))
            if arc_caps and dimensions and dim is not None and n > 2:
                # the caps hold the first and the last piece of the second side, nothing the ones between
                held = [dimtools.attempt(sketch, _distance(sketch, base, g, abs(d2), 2 if rev else 1))
                        for (_p, base, rev, _t), g in list(zip(p2, i2))[1:-1]]
                _follow(sketch, sketch.Constraints[dim].Name, [i for i in held if i is not None])
    if base_construction:
        for g in dict.fromkeys(g for items, _c, _s in plans for g, _r in items):
            if g >= 0 and not sketch.getConstruction(g):
                sketch.toggleConstruction(g)
    sketch.solve()
    return new, shown


# --------------------------------------------------------------------------- a new distance
def _alike(one, two):
    """Two curves in the same place, whichever way round."""
    if _kind(one) != _kind(two):
        return False
    if _kind(one) == "circle":
        return (one.Center - two.Center).Length < 1e-5 and abs(one.Radius - two.Radius) < 1e-5
    middle = [g.value((g.FirstParameter + g.LastParameter) / 2) for g in (one, two)]
    return (middle[0] - middle[1]).Length < 1e-5 and min(
        (one.StartPoint - two.StartPoint).Length + (one.EndPoint - two.EndPoint).Length,
        (one.StartPoint - two.EndPoint).Length + (one.EndPoint - two.StartPoint).Length) < 1e-5


def moves_to(sketch, value, was, bases, drawn, piece):
    """{(curve, point): new place} for an offset of the curves bases whose distance goes from was to value: exactly
    where Offset Entities would draw it. drawn: the curves that can be pieces of it, piece: one that is (Bi-directional
    draws a second offset on the other side, with a distance of its own). None when it isn't found as Offset
    Entities drew it, {} when it is and there is no room for the new distance."""
    geometry = _Geometry(sketch)
    groups = chains(geometry, bases)
    if len(groups) != 1:
        return None
    items, closed = groups[0]
    try:
        for way in (1, -1):
            pieces = []
            for new, _base, _rev, _tangent in offset_chain(geometry, items, closed, way * was):
                found = [g for g in drawn if _alike(new, geometry[g])]
                if len(found) != 1:
                    break
                pieces += found
            if len(pieces) == len(items) and piece in pieces:
                break
        else:
            return None
        ends = [_point_at_start(geometry[items[0][0]], items[0][1]), _point_at_end(geometry[items[-1][0]], items[-1][1])]
        both = [(way, pieces)]
        if not closed and any(_kind(geometry[g]) == "arc" and abs(geometry[g].Radius - was) < 1e-5
                              and any((geometry[g].Center - p).Length < 1e-5 for p in ends)
                              for g in drawn if g not in pieces):
            # round caps: the one distance is that of both sides
            other = []
            for new, _base, _rev, _tangent in offset_chain(geometry, items, closed, -way * was):
                other += [g for g in drawn if _alike(new, geometry[g])]
            if len(other) != len(items):
                return None
            both.append((-way, other))
    except OffsetError:
        return None
    moves = {}
    try:
        for to, some in both:
            for g, (new, _base, _rev, _tangent) in zip(some, offset_chain(geometry, items, closed, to * value)):
                if _kind(new) == "circle":
                    return None         # the centre stays: nothing for the solver to get wrong
                ends = [new.StartPoint, new.EndPoint]
                if _kind(new) == "line" and (new.EndPoint - new.StartPoint).dot(
                        geometry[g].EndPoint - geometry[g].StartPoint) < 0:
                    ends.reverse()
                moves[(g, 1)], moves[(g, 2)] = ends     # an arc's centre stays
        return moves
    except OffsetError:
        return {}


# --------------------------------------------------------------------------- the page
class OffsetPage(sketchtoolpm.ToolPage):
    TITLE = "Offset Entities"
    ICON = "SKETCH_OFFSET_ENTITIES"
    PIXMAP = "Sketcher_Offset"
    TRANSACTION = "Offset Entities"
    LOOK_PICKED = LOOK_NEW = True

    def build(self):
        p = _params()
        self.entities = []
        self.model_picks = []       # model edges and faces, (object, element): SolidWorks offsets those too
        self.made = []
        self._filling = True
        g = self.group("Parameters")
        self.distance = unitbox.UnitSpinBox(g.body)
        self.distance.setObjectName("SWOffsetDistance")
        self.distance.setRange(0.001, 1e6)
        self.distance.setDecimals(3)
        self.distance.setSuffix(" mm")
        self.distance.setValue(p.GetFloat("Distance", 10.0))
        self.distance.setToolTip("Offset distance")
        self.distance.setKeyboardTracking(False)
        g.content.addWidget(self.distance)

        def box(name, text, value):
            b = QtWidgets.QCheckBox(text, g.body)
            b.setObjectName(name)
            b.setChecked(value)
            g.content.addWidget(b)
            b.toggled.connect(self.changed)
            return b

        self.dims = box("SWOffsetAddDimensions", "Add dimensions", p.GetBool("AddDimensions", True))
        self.reverse = box("SWOffsetReverse", "Reverse", False)
        self.chain = box("SWOffsetSelectChain", "Select chain", p.GetBool("SelectChain", True))
        self.bidir = box("SWOffsetBidirectional", "Bi-directional", p.GetBool("Bidirectional", False))
        self.cap = box("SWOffsetCapEnds", "Cap ends", p.GetBool("CapEnds", False))
        self.cap_kind = QtWidgets.QButtonGroup(g.body)
        chosen = p.GetString("CapKind", CAP_KINDS[1])
        for i, name in enumerate(CAP_KINDS):
            b = QtWidgets.QRadioButton(name, g.body)
            b.setObjectName("SWOffsetCap" + name)
            b.setChecked(name == chosen)
            self.cap_kind.addButton(b, i)
            row = QtWidgets.QHBoxLayout()
            row.setContentsMargins(20, 0, 0, 0)     # under Cap ends, as in SolidWorks
            row.addWidget(b)
            row.addStretch(1)
            g.content.addLayout(row)
        if self.cap_kind.checkedButton() is None:
            self.cap_kind.button(0).setChecked(True)
        self.cap_kind.buttonClicked.connect(self.changed)
        label = QtWidgets.QLabel("Construction geometry:", g.body)
        g.content.addWidget(label)
        self.base_c = box("SWOffsetBaseConstruction", "Base geometry", p.GetBool("BaseConstruction", False))
        self.offset_c = box("SWOffsetOffsetConstruction", "Offset geometry", p.GetBool("OffsetConstruction", False))
        self.distance.valueChanged.connect(self.changed)
        self._filling = False
        self._enable()
        self.observer = sketchtoolpm.PickObserver(self)
        Gui.Selection.addObserver(self.observer)
        # a click on a model edge or face goes to the page (Convert Entities' picker)
        from . import convertentities
        self.model_picker = convertentities._Picker(self)
        self.model_picker.install()
        self.show_note("Select the sketch entities to offset.")
        # entities picked before the command: taken once the command has returned, as
        # FreeCAD commits a history entry opened while a command runs
        QtCore.QTimer.singleShot(0, self._picked_before)

    def _picked_before(self):
        if not sketchtoolpm.alive(self):
            return
        from . import convertentities
        filling, self._filling = self._filling, True        # one preview of all the picks, not one after each
        try:
            subs, model = relationspm.picked_subs(self.sketch), convertentities._picks_before(self.sketch)
            for sub in subs:
                self.picked(sub)
            for obj, sub in model:
                if sub.startswith(("Edge", "Face")):
                    self.picked_model(obj, sub)
        finally:
            self._filling = filling
        if self.entities or self.model_picks:
            self.changed()

    def source_of(self, sub):
        """For the model picker: a click on the sketch's own geometry stays the sketch's."""
        return None

    def picked_model(self, obj, sub):
        """A model edge or face: offset from it, as SolidWorks (the face: its loops)."""
        if not sub.startswith(("Edge", "Face")):
            return
        if (obj, sub) in self.model_picks:
            self.model_picks.remove((obj, sub))     # a second pick takes it out
        else:
            self.model_picks.append((obj, sub))
        self.changed()

    def _model_geos(self):
        """External geometry for the model picks (in the open history step): their geo ids."""
        from . import convertentities
        from .fwsketch import frames
        out = []
        items = [(obj, name) for obj, sub in self.model_picks
                 for name in convertentities.expand(self.sketch, obj, sub, self.chain.isChecked()) if name.startswith("Edge")]
        try:        # another component's, while this part is edited in the assembly: through a reference, as Convert
            from . import asmextref
            items = asmextref.in_context_many(self.sketch, items) or items
        except Exception as _fw_err:
            _fw_log("offsetentities.py:in context", _fw_err)
        for obj, name in items:
            before = len(self.sketch.ExternalGeo)
            try:
                if obj.Document is not self.sketch.Document or convertentities.reads_off(self.sketch, obj):
                    raise ValueError
                self.sketch.addExternal(obj.Name, name)
            except ValueError:
                if convertentities.add_external_linked(self.sketch, obj, name) is not None:
                    self.sketch.solve()
                    for k in range(before, len(self.sketch.ExternalGeo)):
                        if _kind(self.sketch.ExternalGeo[k]) is not None:
                            out.append(-(k + 1))
                    continue
                # no binder: a construction copy to offset from
                try:
                    edge = frames.in_document(obj, obj.Shape.getElement(name))
                    out += convertentities.add_plain(self.sketch, edge.Edges, True)
                except Exception as _fw_err:
                    _fw_log("offsetentities.py:675", _fw_err)
                continue
            except Exception:
                continue
            self.sketch.solve()
            for k in range(before, len(self.sketch.ExternalGeo)):
                if _kind(self.sketch.ExternalGeo[k]) is not None:
                    out.append(-(k + 1))
        return out

    def _enable(self):
        # no greyed choices: Cap ends shows with Bi-directional, Arcs/Lines with Cap ends
        self.cap.setEnabled(True)
        self.cap.setVisible(self.bidir.isChecked())
        for b in self.cap_kind.buttons():
            b.setEnabled(True)
            b.setVisible(self.bidir.isChecked() and self.cap.isChecked())

    def picked(self, sub):
        item = sketchtoolpm.item_of(self.sketch, sub)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("offsetentities.py:695", _fw_err)
        if item is None or item.geo < 0 or item.geo in self.made:
            return
        if _kind(self.sketch.Geometry[item.geo]) is None:
            return
        if item.geo in self.entities:
            self.entities.remove(item.geo)      # a second pick takes it out, as in SolidWorks
        else:
            self.entities.append(item.geo)
        self.changed()

    def selection_changed(self):
        pass

    def changed(self, *args):
        if self._filling:
            return
        self._enable()
        again = self._open
        self.undo_work(refresh=False)
        self.made = []
        if self._preview():
            sketchtoolpm.settle(self.sketch, True)      # make_offset ends with a solve
            bad = list(self.sketch.ConflictingConstraints) + list(self.sketch.RedundantConstraints)
            self.show_note("The offset over-defines the sketch." if bad else "", bool(bad))
        elif again:
            sketchtoolpm._refresh(self.sketch)

    def _preview(self):
        """Makes the offset of what is picked; False when there is nothing to make or it can't be made."""
        if not self.entities and not self.model_picks:
            self.show_note("Select the sketch entities to offset.")
            return False
        cap = self.cap_kind.checkedButton().text() if self.bidir.isChecked() and self.cap.isChecked() else None
        entities = list(self.entities)
        if self.model_picks:
            # model edges are taken in as external geometry first, in the same history step
            self.begin()
            entities += self._model_geos()
        try:
            # worked out before the history entry opens: FreeCAD keeps an entry that was opened
            # and aborted with nothing in it
            plans = plan_offset(self.sketch, entities, self.distance.value(), self.reverse.isChecked(),
                                self.bidir.isChecked(), self.chain.isChecked())
        except OffsetError as error:
            if self.model_picks:
                self.undo_work()
            self.show_note(str(error), True)
            return False
        except Exception as error:
            if self.model_picks:
                self.undo_work()
            self.show_note("Could not offset: %s" % error, True)
            return False
        if not self.model_picks:
            self.begin()
        try:
            self.made, _shown = make_offset(self.sketch, entities, self.distance.value(),
                                            self.reverse.isChecked(), self.bidir.isChecked(), cap,
                                            self.chain.isChecked(), self.base_c.isChecked(),
                                            self.offset_c.isChecked(), self.dims.isChecked(), plans)
        except Exception as error:
            self.undo_work()
            self.show_note("Could not offset: %s" % error, True)
            return False
        return True

    def finish(self):
        if (self.entities or self.model_picks) and not self.made:
            return False            # refused (too large a distance): the page stays open with the reason, nothing was made
        p = _params()
        p.SetFloat("Distance", self.distance.value())
        p.SetBool("AddDimensions", self.dims.isChecked())
        p.SetBool("SelectChain", self.chain.isChecked())
        p.SetBool("Bidirectional", self.bidir.isChecked())
        p.SetBool("CapEnds", self.cap.isChecked())
        p.SetString("CapKind", self.cap_kind.checkedButton().text())
        p.SetBool("BaseConstruction", self.base_c.isChecked())
        p.SetBool("OffsetConstruction", self.offset_c.isChecked())

    def closing(self):
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("offsetentities.py:769", _fw_err)
        self.observer.page = None
        picker = getattr(self, "model_picker", None)
        if picker is not None:
            picker.remove()


class OffsetCommand:
    def GetResources(self):
        return {"Pixmap": "Sketcher_Offset", "MenuText": "Offset Entities",
                "ToolTip": "Adds sketch entities by offsetting sketch entities by a distance",
                "CmdType": "ForEdit"}

    def IsActive(self):
        return contextbar.sketch_in_edit() is not None

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is not None:
            sketchtoolpm.open_page(OffsetPage(sketch))


COMMAND = "SWStyle_OffsetEntities"


def register():
    global _WATCH
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, OffsetCommand())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (COMMAND, error))
    if _WATCH is None:
        _WATCH = FollowerWatch()
        App.addDocumentObserver(_WATCH)
