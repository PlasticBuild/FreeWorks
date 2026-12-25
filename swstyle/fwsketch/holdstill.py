# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move as little as SolidWorks does when a dimension value changes (featcapr5, chain 132).

SolidWorks keeps the start of the dimensioned line where it is and moves its end: a free line 30 long set to 49
moved one point in SolidWorks (the end, along the line: the direction kept) and both ends in FreeCAD's solver,
which spreads the change over every free point. With the setting Sketcher/General FwSolveMoveLeast (on by default)
the start point (and a free line's direction) is held for that one solve with temporary constraints, deleted again at
once; when that cannot be met, the start alone; failing that, the value is set the usual way.
"""
import contextlib

import FreeCAD as App
import Sketcher

GENERAL = "User parameter:BaseApp/Preferences/Mod/Sketcher/General"
OPTION = "FwSolveMoveLeast"

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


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


def resize_floating_rectangle(sketch, index, quantity):
    """Keep the left side still for one width edit of a free, axis-aligned rectangle."""
    if getattr(sketch, "TypeId", "") != "Sketcher::SketchObject" or getattr(sketch, "GeometryCount", 0) != 4 \
            or sketch.ConstraintCount != 10 or getattr(quantity, "Unit", None) != App.Units.Length:
        return False
    if not App.ParamGet(GENERAL).GetBool(OPTION, True) or App.ParamGet(
            "User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeSketchDimHold", False):
        return False
    rows = sketch.Constraints
    width = rows[index]
    if width.Type != "DistanceX" or quantity.Value <= 0 or width.Value <= 0 or sketch.ExpressionEngine:
        return False
    if any(type(g).__name__ != "LineSegment" or sketch.getConstruction(i) for i, g in enumerate(sketch.Geometry)):
        return False
    if any(not c.IsActive or not c.Driving for c in rows):
        return False
    horizontal = {c.First for c in rows if c.Type == "Horizontal" and c.FirstPos == 0}
    vertical = {c.First for c in rows if c.Type == "Vertical" and c.FirstPos == 0}
    if len(horizontal) != 2 or len(vertical) != 2 or horizontal | vertical != set(range(4)):
        return False
    joins = [c for c in rows if c.Type == "Coincident"]
    corners = {(c.First, c.FirstPos) for c in joins} | {(c.Second, c.SecondPos) for c in joins}
    if len(joins) != 4 or corners != {(g, pos) for g in range(4) for pos in (1, 2)}:
        return False
    if {(min(c.First, c.Second), max(c.First, c.Second)) for c in joins} != {
            (min(h, v), max(h, v)) for h in horizontal for v in vertical}:
        return False
    height = next((c for c in rows if c.Type == "DistanceY"), None)
    if height is None:
        return False
    for c, axes in ((width, horizontal), (height, vertical)):
        if c.First not in axes or c.Second != c.First or {c.FirstPos, c.SecondPos} != {1, 2}:
            return False
    if sketch.getPoint(width.First, width.FirstPos).x >= sketch.getPoint(width.Second, width.SecondPos).x:
        return False
    points, _ = held_points(sketch, index)
    if not points:
        # Sketcher can list only the coincident neighbour as free. Use that
        # endpoint only when the existing join proves it is the same corner.
        left = (width.First, width.FirstPos)
        available = _free(sketch)
        if not available:
            return False
        for join in joins:
            pair = {(join.First, join.FirstPos), (join.Second, join.SecondPos)}
            if left in pair:
                points = list((pair - {left}) & available)
                break
        if len(points) != 1:
            return False
    if sketch.solve() != 0:
        return False
    temps = _hold(sketch, points)
    try:
        sketch.setDatum(index, quantity)
    finally:
        _release(sketch, temps)
    sketch.solve()
    return True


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
    if offset_group(sketch, index) is not None:
        return False            # an offset's own size: set_datum keeps the curves it was made from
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


def still(sketch, points):
    """The points worth holding, of those given: on geometry that has some freedom left. FreeCAD's list of free
    points names the start of a line for both ends and never a circle's centre, so it can't say more; _try leaves
    out what is fixed already."""
    free = {g for g, _pos in _free(sketch) or ()}
    return [q for k, q in enumerate(points) if q[0] in free and q not in points[:k]]


def held_points(sketch, index):
    """What SolidWorks keeps when constraint index changes value: ([points], [lines]). The points: the dimensioned
    line's start, the first point of a point-to-point dimension, the centre of a circle or arc, when still free. The
    lines: a line whose own length is set keeps its direction. An angle keeps the line drawn first; a circle's centre
    set from a line keeps the line (a point moves before a curve does)."""
    try:
        c = sketch.Constraints[index]
    except Exception:
        return [], []
    if c.Type == "Angle":
        return _first_line(sketch, c), []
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
    if pos == 3:
        if (c.Type == "Distance" and int(c.SecondPos) == 0 and c.Second >= 0
                and type(sketch.Geometry[c.Second]).__name__ == "LineSegment"):
            return still(sketch, [(c.Second, 1), (c.Second, 2)]), lines
        return still(sketch, [(g, pos)]), lines
    if _round_gap(sketch, c, g):
        return still(sketch, _curve_points(sketch, g)), lines
    free = _free(sketch)
    points = [(g, pos)] if free is not None and (g, pos) in free else []
    return points, lines


def offset_group(sketch, index):
    """(its followers, [base curves]) when constraint index is the dimension of Offset Entities (offsetentities.py), else
    None. The followers are the hidden distances of the other pieces, tied to it by an expression. The size of an equal
    Sketch Chamfer has a follower too, but stands on nothing that must stay: (its follower, None)."""
    constraints = sketch.Constraints
    name = constraints[index].Name
    if not name:
        return None
    prefix = ".Constraints."
    tied = {path[len(prefix):] for path, expression in sketch.ExpressionEngine
            if path.startswith(prefix) and "_t" in path and expression == prefix + name}
    followers = [i for i, c in enumerate(constraints) if c.Name in tied and c.InVirtualSpace]
    if not followers and not (name.startswith("Offset") and (name[6:] or "0").isdigit()):
        return None
    if followers and any(g is not None and g >= 0 and type(sketch.Geometry[g]).__name__ == "Point"
                         for g in (constraints[index].First, constraints[index].Second)):
        return followers, None                  # from the corner the chamfer cut off
    bases, drawn = [], []
    for i in [index] + followers:
        pair = (constraints[i].First, constraints[i].Second)
        if constraints[i].Type not in ("Distance", "DistanceX", "DistanceY") or None in pair or -2000 in pair:
            return None
        if min(pair) not in bases:
            bases.append(min(pair))             # the offset is drawn after its base
        drawn.append(max(pair))
    # The curves joined end to end with these. A piece that is tangent to the next needs no distance of its own.
    first, chain = min(drawn), [g for g in bases if g >= 0]
    joined = {}
    for c in constraints:
        if c.Type in ("Coincident", "Tangent", "Perpendicular") and 0 <= c.First < first and 0 <= c.Second < first \
                and int(c.FirstPos) in (1, 2) and int(c.SecondPos) in (1, 2):
            joined.setdefault(c.First, {})[c.Second] = True
            joined.setdefault(c.Second, {})[c.First] = True
    for g in chain:                             # grows while it is read
        if len(chain) > 60:
            break
        chain += [k for k in joined.get(g, ()) if k not in chain]
    # Only the name says Offset, and the two curves are parts of one outline: a size somebody gave that name.
    if not followers and any(c.Type in ("Coincident", "Tangent", "Perpendicular") and drawn[0] in (c.First, c.Second)
                             and (c.First in chain or c.Second in chain) and int(c.FirstPos) in (1, 2)
                             and int(c.SecondPos) in (1, 2) for c in constraints):
        return None
    return followers, chain


def _round_gap(sketch, c, g):
    """The distance from the end of arc g to a curve round the same centre: an offset arc's (offsetentities.py). The whole
    arc stays, not only the end the distance is measured at."""
    if c.Type != "Distance" or c.Second is None or c.Second < 0 or int(c.SecondPos) != 0:
        return False
    first, second = sketch.Geometry[g], sketch.Geometry[c.Second]
    return (type(first).__name__ == "ArcOfCircle" and type(second).__name__ in ("ArcOfCircle", "Circle")
            and (first.Center - second.Center).Length < 1e-6)


def _first_line(sketch, c):
    """Both ends of the older one of the two lines an angle is between."""
    pair = [g for g in (c.First, c.Second) if g is not None and g >= 0]
    if len(pair) != 2 or getattr(c, "Third", -2000) != -2000 or any(
            type(sketch.Geometry[g]).__name__ != "LineSegment" for g in pair):
        return []
    return still(sketch, [(min(pair), 1), (min(pair), 2)])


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

    rows = []

    def add(constraint):
        constraint.Name = prefix + str(len(rows) + 1)
        rows.append(constraint)

    try:
        for g, pos in points:
            p = sketch.getPoint(g, pos)
            add(Sketcher.Constraint("DistanceX", g, pos, p.x))
            add(Sketcher.Constraint("DistanceY", g, pos, p.y))
        for g in lines:
            if type(sketch.Geometry[g]).__name__ == "Circle":
                add(Sketcher.Constraint("Radius", g, sketch.Geometry[g].Radius))
                continue
            d = sketch.getPoint(g, 2) - sketch.getPoint(g, 1)
            import math
            add(Sketcher.Constraint("Angle", g, math.atan2(d.y, d.x)))
        if rows:                    # all together: one by one FreeCAD solves the sketch for each
            temps.extend(sketch.addConstraint(rows))
            temps.names.update(c.Name for c in rows)
            sketch.solve()          # it does not after a list; _drop_fixed() asks what is redundant
    except Exception:
        # Still in setup. No relation has run, so even a row we failed
        # to name can be removed by the index returned by addConstraint.
        for index in reversed(temps):
            sketch.delConstraint(index)
        raise
    return temps


def _ends(geometry):
    return [p for g in geometry for p in (getattr(g, "StartPoint", None), getattr(g, "EndPoint", None),
                                          getattr(g, "Center", None)) if p is not None]


def _thrown(before, after, change):
    """The solver met the value by sending a point far outside the sketch (a held direction it could not keep)."""
    old, new = _ends(before), _ends(after)
    if not old or len(old) != len(new):
        return False
    box = App.BoundBox()
    for p in old:
        box.add(p)
    return max(a.distanceToPoint(b) for a, b in zip(old, new)) > 2 * box.DiagonalLength + 10 * change


def _turned(before, after):
    """A line points the other way now, or an arc has become the other part of its circle: an outline that folds over
    or turns inside out."""
    import math
    for old, new in zip(before, after):
        kind = type(old).__name__
        if kind != type(new).__name__:
            return False                        # not the same curves: nothing to compare
        if kind == "LineSegment":
            was, now = old.EndPoint - old.StartPoint, new.EndPoint - new.StartPoint
            if was.Length > 1e-2 and now.Length > 1e-7 and was.dot(now) < 0.0:
                return True
        elif kind == "ArcOfCircle":
            if abs((new.LastParameter - new.FirstParameter) - (old.LastParameter - old.FirstParameter)) > math.pi:
                return True
    return False


def _try(sketch, index, quantity, points, lines, followers=(), steps=1, late=0.0, turns=None):
    """True when the value could be set with these held. When not, the sketch is as it was: the next try must not
    start from where a failed solve left the points (it could refuse the value, or throw the sketch far away).
    followers: the constraints whose expression gives them the same value at the next rebuild; they get it now, while
    the points are held. steps: the value goes there in so many steps, as a dragged arrow would take it, until the clock
    says late. turns: a list that gets an entry when the value was met but a line turned round; that counts as a refusal
    then."""
    import time
    from .. import geomkeep
    from . import bigstep
    temps = []
    was, sound, odd = _kept(sketch, (index, *followers)), not _spare(sketch), _odd(sketch)
    geometry, dim = geomkeep.read(sketch), sketch.Constraints[index]
    value = dim.Value
    change = 0.0 if dim.Type == "Angle" else abs(quantity.Value - value)       # a turn needs no more room
    straight = _straight(sketch, dim, points)
    try:
        temps = _hold(sketch, points, lines)
        _drop_fixed(sketch, temps)
        for k in range(1, steps):
            part = value + (_kept_unit(dim, quantity) - value) * k / steps
            for i in (index, *followers):
                sketch.setDatum(i, part)
            if time.monotonic() > late:
                raise ValueError("a large sketch: no time for steps")
        sketch.setDatum(index, quantity)
        for i in followers:
            sketch.setDatum(i, quantity)
        # FreeCAD can keep the old value without an error: when what is held fixes the size already
        ok = sketch.solve() == 0 and _took(sketch.Constraints[index], quantity)
        if ok and straight is not None:
            _pull(sketch, temps, straight, quantity.Value)
    except Exception:
        ok = False
    _release(sketch, temps)
    if ok:
        bigstep.mend(sketch, geometry)
        ok = _sound(sketch, sound, odd) and not _thrown(geometry, sketch.Geometry, change) and not _flat(sketch, geometry)
        if ok and turns is not None and _turned(geometry, sketch.Geometry):
            turns.append(True)
            ok = False
    if not ok:
        _give_back(sketch, was, geometry)
    return ok


def _try_cut(sketch, index, quantity, followers, bases=None):
    """True when dimension index is the size of a fillet or chamfer, or the distance of an offset of the curves bases,
    and has its new value with nothing else moved."""
    from . import cutsize
    from .. import geomkeep
    new = cutsize.shape(sketch, index, quantity.Value, followers) if bases is None else \
        cutsize.offset_shape(sketch, index, quantity.Value, followers, bases)
    if new is None:
        return False
    before, sound, odd, geometry = sketch.Constraints, not _spare(sketch), _odd(sketch), geomkeep.read(sketch)
    was = _kept(sketch, (index, *followers))
    try:
        if bases is not None and followers:
            # All at once: setDatum solves, and one new distance beside the old ones can leave the corners nowhere to be.
            # A long offset has many as well.
            sketch.Constraints = [altered(c, Value=float(quantity.Value)) if i == index or i in followers else c
                                  for i, c in enumerate(sketch.Constraints)]
        else:
            for i in (index, *followers):
                sketch.setDatum(i, quantity)
        sketch.Geometry = new
        ok = sketch.solve() == 0 and _took(sketch.Constraints[index], quantity)
    except Exception:
        ok = False
    # Something else is tied to the corner when the solver still had to move points: that is for the usual way.
    ok = ok and all((p - q).Length < 1e-5 for p, q in zip(_ends(new), _ends(sketch.Geometry))) and _sound(sketch, sound, odd)
    if not ok:
        if bases is not None and followers:
            sketch.Constraints = before
        _give_back(sketch, was, geometry)
    return ok


def altered(constraint, **attributes):
    """The relation with other attributes of its XML (Value, IsActive), everything else of it as it is: Python can't
    write them. Many at once go into the sketch with sketch.Constraints = [...], where setDatum and setActive draw or
    solve the sketch for each."""
    import io
    import re
    import zipfile
    packed, out = zipfile.ZipFile(io.BytesIO(bytes(constraint.dumpContent()))), io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name in packed.namelist():
            text = packed.read(name)
            if name == "Persistence.xml":
                for key, value in attributes.items():
                    text = re.sub(b' %s="[^"]*"' % key.encode(), b' %s="%s"' % (key.encode(), repr(value).encode()), text, count=1)
            z.writestr(name, text)
    constraint.restoreContent(bytearray(out.getvalue()))
    return constraint


MANY = 150      # relations and sizes: from here on a solve is felt


@contextlib.contextmanager
def at_rest(sketch, steps):
    """Around that many steps after each of which FreeCAD solves an open sketch, as setExpression: with its relations off
    for so long they cost next to nothing. Only where that is worth it; nothing else may change inside."""
    if steps < 2 or steps < 4 and len(sketch.Constraints) <= MANY:
        yield
        return
    constraints = sketch.Constraints
    sketch.Constraints = [altered(c, IsActive=0) for c in sketch.Constraints]
    try:
        yield
    finally:
        sketch.Constraints = constraints


def _kept_unit(c, quantity):
    """The number as the constraint keeps it: an angle in radians, a length in mm."""
    import math
    return math.radians(quantity.Value) if c.Type == "Angle" else quantity.Value


def _took(c, quantity):
    want = _kept_unit(c, quantity)
    return abs(c.Value - want) <= 1e-6 * max(1.0, abs(want))


def _spare(sketch):
    """The relations FreeCAD calls spare or at odds, as of the last solve."""
    return [i for name in ("RedundantConstraints", "ConflictingConstraints", "PartiallyRedundantConstraints")
            for i in getattr(sketch, name, None) or ()]


def _flat(sketch, before):
    """A line has shrunk to a point (under a thousandth of a millimetre), or two lines that meet in a corner lie in line
    now and did not before. The relations of such a shape (an offset's distances, a mirror) can say the same thing
    twice, and FreeCAD's rank test then calls the sketch over-defined in one solve and sound in the next."""
    after = sketch.Geometry
    lines = {i for i, g in enumerate(after) if type(g).__name__ == "LineSegment" and i < len(before)}

    def sine(geometry, a, b):
        u, v = (geometry[i].EndPoint - geometry[i].StartPoint for i in (a, b))
        size = u.Length * v.Length
        return abs(u.x * v.y - u.y * v.x) / size if size > 0.0 else 0.0
    if any(after[i].length() < 1e-3 < before[i].length() for i in lines):
        return True
    return any(c.Type == "Coincident" and c.First in lines and c.Second in lines and c.First != c.Second
               and sine(after, c.First, c.Second) < 1e-4 < 1e-2 < sine(before, c.First, c.Second)
               for c in sketch.Constraints)


def _sound(sketch, was_sound=True, odd=(), asked=2):
    """Solved, with nothing newly spare, and every size there but those in odd. Asked more than once: see _flat."""
    for _pass in range(asked):
        if sketch.solve() != 0 or (was_sound and _spare(sketch)):
            return False
    return not was_sound or all(i in odd for i, _value, _there in unmet(sketch))


def unmet(sketch):
    """The driving sizes the drawing does not have: [(index, its value, what is there)]. FreeCAD's solver can end between
    two sizes that cannot both be (a line 25 long that is to rise 28), report success, and show both numbers beside a line
    that has neither."""
    import math
    geometry, out = sketch.Geometry, []

    def curve(g):
        return geometry[g] if g >= 0 else sketch.ExternalGeo[-g - 1]

    def way_of(g, pos):
        """Along line g, away from the end that is named."""
        way = curve(g).EndPoint - curve(g).StartPoint
        return way * -1.0 if pos == 2 else way

    def turn(c):
        """The angle of a line, or from one line to another, nearest to the value."""
        pairs = [(c.First, int(c.FirstPos))] + ([(c.Second, int(c.SecondPos))] if c.Second != -2000 else [])
        if c.Third != -2000 or any(type(curve(g)).__name__ != "LineSegment" for g, _pos in pairs):
            return None                         # at a point of a curve, or along an arc
        u, v = (way_of(*pairs[0]), way_of(*pairs[1])) if len(pairs) == 2 else (App.Vector(1, 0, 0), way_of(*pairs[0]))
        if u.Length < 1e-7 or v.Length < 1e-7:
            return None
        off = math.atan2(u.x * v.y - u.y * v.x, u.x * v.x + u.y * v.y) - c.Value
        return c.Value + math.remainder(off, 2.0 * math.pi)

    def size(c):
        if c.Type == "Angle":
            return turn(c)
        a, pa, b, pb = c.First, int(c.FirstPos), c.Second, int(c.SecondPos)
        if c.Type in ("Radius", "Diameter"):
            return getattr(curve(a), "Radius", None) and curve(a).Radius * (2.0 if c.Type == "Diameter" else 1.0)
        if not pa:
            if b != -2000 or type(curve(a)).__name__ != "LineSegment":
                return None                     # between two curves, or along an arc
            way = curve(a).EndPoint - curve(a).StartPoint
        elif b == -2000:
            way = sketch.getPoint(a, pa)
        elif pb:
            way = sketch.getPoint(b, pb) - sketch.getPoint(a, pa)
        elif c.Type == "Distance" and type(curve(b)).__name__ == "LineSegment":
            start, end = curve(b).StartPoint, curve(b).EndPoint
            along, to = end - start, sketch.getPoint(a, pa) - start
            return abs(along.x * to.y - along.y * to.x) / along.Length if along.Length > 1e-9 else None
        else:
            return None
        return {"DistanceX": way.x, "DistanceY": way.y, "Distance": way.Length}.get(c.Type)

    for i, c in enumerate(sketch.Constraints):
        if c.Driving and c.IsActive and c.Type in ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle"):
            try:
                there = size(c)
            except Exception as _fw_err:
                _fw_log("fwsketch/holdstill.py:size", _fw_err)
                continue
            if there is not None and abs(there - c.Value) > 1e-4 * max(1.0, abs(c.Value)):
                out.append((i, c.Value, there))
    return out


def _odd(sketch):
    """The sizes that are not there before the change: they are no reason to refuse it."""
    return {i for i, _value, _there in unmet(sketch)}


def _kept(sketch, indices):
    return [(i, sketch.Constraints[i].Value) for i in indices]


def _give_back(sketch, was, geometry):
    """The values and the shape from before. The shape first: setDatum solves, and from where a failed solve left the
    points the old value may not solve either; FreeCAD then keeps the new one."""
    for _pass in range(2):          # a size and its followers: the first can wait for the others
        sketch.Geometry = geometry
        for i, value in was:
            try:
                if sketch.Constraints[i].Value != value:
                    sketch.setDatum(i, value)       # as it is kept: an angle in radians, a length in mm
            except Exception as _fw_err:
                _fw_log("fwsketch/holdstill.py:value", _fw_err)
        if all(sketch.Constraints[i].Value == value for i, value in was):
            break
    sketch.Geometry = geometry
    sketch.solve()


def _set_free(sketch, index, quantity, turns=None, followers=()):
    """The value with nothing held. FreeCAD's solver takes the whole change in one go and can stop in a shape that has
    fallen flat (three corners in line), where a relation the sketch needs counts as spare: over-defined for good. Then
    the value goes there in small steps, each from the shape of the one before, as a dragged arrow would take it. A
    value that cannot be met raises FreeCAD's own error (invalid.value_error) and leaves the sketch as it was. So does,
    with turns, one that is only met with a line turned round (see _try)."""
    import time
    from .. import geomkeep
    from . import bigstep
    if _spare(sketch):
        return sketch.setDatum(index, quantity)     # over-defined already: nothing to keep sound
    geometry, was = geomkeep.read(sketch), _kept(sketch, (index, *followers))
    dim, error, fell, words = sketch.Constraints[index], None, False, "Invalid constraint index: %d" % index
    goal, odd = _kept_unit(dim, quantity), _odd(sketch)
    late = time.monotonic() + 2.0           # a large sketch: a solve can take 0.3 s
    for steps in (1, 8, 40, 0):         # the last: a flat shape is taken when there is no other and it holds
        last = steps == 0
        if last and not fell:
            break
        try:
            for k in range(1, steps):
                for i in (index, *followers):
                    sketch.setDatum(i, dim.Value + (goal - dim.Value) * k / steps)
                if _spare(sketch) or time.monotonic() > late:
                    raise ValueError(words)
            for i in (index, *followers):
                sketch.setDatum(i, quantity)
            if not _took(sketch.Constraints[index], quantity):
                raise ValueError(words)
            bigstep.mend(sketch, geometry)
            if not _flat(sketch, geometry):
                if _sound(sketch, True, odd):
                    if turns is None or not _turned(geometry, sketch.Geometry):
                        return None
                    turns.append(True)
            else:
                fell = True
                if last and _sound(sketch, True, odd, asked=8):
                    return None
        except Exception as err:
            error = error or err
        _give_back(sketch, was, geometry)
    raise error or ValueError(words)


def _straight(sketch, c, points):
    """(moving point, start, direction) when a distance between two points is set with one of them held: the other
    one goes straight away from it, as a line keeps its direction. None for anything else."""
    if c.Type != "Distance" or c.Second < 0 or not (c.FirstPos and c.SecondPos) or c.First == c.Second or len(points) != 1:
        return None
    ends = [(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))]
    if points[0] not in ends:
        return None
    mover = ends[1 - ends.index(points[0])]
    start = sketch.getPoint(*points[0])
    way = sketch.getPoint(*mover) - start
    if way.Length < 1e-7:
        return None
    return mover, start, way * (1.0 / way.Length)


def _pull(sketch, temps, straight, value):
    """The moving point onto the line it was on; it stays where the solver left it when something else holds it."""
    from .. import geomkeep
    (g, pos), start, way = straight
    to = start + way * value
    if (sketch.getPoint(g, pos) - to).Length < 1e-9:
        return
    before = geomkeep.read(sketch)
    # one coordinate, the one across the way it moves: the distance gives the other
    kind, at = ("DistanceY", to.y) if abs(way.x) > abs(way.y) else ("DistanceX", to.x)
    index = sketch.addConstraint(Sketcher.Constraint(kind, g, pos, at))
    ok = sketch.solve() == 0 and (sketch.getPoint(g, pos) - to).Length < 1e-6
    sketch.delConstraint(index)
    if not ok:
        sketch.Geometry = before
    sketch.solve()


def _drop_fixed(sketch, temps):
    """Take away the holds on what other relations fix already: the solver refuses a relation said twice. It can name
    more of them once the first are gone, or say of a hold that only a part of it is spare."""
    for _pass in range(6):
        spare = set(sketch.RedundantConstraints) | set(sketch.PartiallyRedundantConstraints)
        ours = [i for i, c in enumerate(sketch.Constraints) if i + 1 in spare and c.Name in temps.names]
        if not ours:
            return
        for i in reversed(ours):
            temps.names.remove(sketch.Constraints[i].Name)
            sketch.delConstraint(i)
        sketch.solve()


def _release(sketch, temps):
    """A relation can drop earlier rows. Never use stale indices or a name prefix."""
    if not isinstance(temps, _Holds) or temps.sketch is not sketch or not temps.names:
        return
    rows = [(i, c.Name) for i, c in enumerate(sketch.Constraints) if c.Name in temps.names]
    for i, name in reversed(rows):
        sketch.delConstraint(i)
        temps.names.remove(name)
    temps.names.clear()


def set_datum(sketch, index, quantity, hold=None):
    """sketch.setDatum(index, quantity), with the SolidWorks hold when the setting is on. hold: ([points], [lines])
    to keep still instead of the usual ones (the end across from the one that is dragged). A shape that would fold
    over (a line turned round) is taken only when there is no other."""
    import time
    if enabled() and not _free(sketch):
        sketch.solve()              # not solved since the file was opened: FreeCAD can't say yet what is free
    if enabled():
        from . import patternturn
        if patternturn.set_spacing(sketch, index, quantity):
            return None
    points, lines = (hold if hold is not None else held_points(sketch, index)) if enabled() else ([], [])
    group = offset_group(sketch, index) if enabled() else None
    followers = ()
    if enabled() and (group is None or group[1] is None) and _try_cut(sketch, index, quantity, group[0] if group else ()):
        return None
    if group is not None:           # an offset moves, whichever arrow is dragged: what it was made from stays
        followers, bases = group
    if group is not None and bases is not None:
        # the solver can lose its way with arcs: first the shape Offset Entities would draw
        if _try_cut(sketch, index, quantity, followers, bases):
            return None
        points, at = [], []
        for q in still(sketch, [q for g in bases for q in _curve_points(sketch, g)]):
            p = sketch.getPoint(*q)
            if all((p - o).Length > 1e-6 for o in at):          # a corner once
                points.append(q)
                at.append(p)
        lines = [g for g in bases if type(sketch.Geometry[g]).__name__ == "Circle"]
    cut = followers if group is not None and bases is None else ()      # an offset's followers wait for the rebuild
    tries = [t for t in ((points, lines), (points, []), ([], lines)) if t[0] or t[1]]
    # Not for a size below zero, which is meant to turn the line. Nor where what is held must stay in any case: what an
    # offset was made from, the end across from a dragged arrow.
    turns = [] if quantity.Value > 0 and (group is None or cut) and hold is None else None
    late = time.monotonic() + 1.5
    for held in tries:
        before = len(turns or ())
        if _try(sketch, index, quantity, *held, followers, turns=turns):
            return None
        if len(turns or ()) > before and time.monotonic() < late and \
                _try(sketch, index, quantity, *held, followers, steps=24, late=late, turns=[]):
            return None
    try:
        return _set_free(sketch, index, quantity, turns, cut)
    except Exception:
        if not turns:
            raise
    # There is no way without a line that turns round: the first one that met the value.
    for held in tries:
        if _try(sketch, index, quantity, *held, followers):
            return None
    return _set_free(sketch, index, quantity, None, cut)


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
