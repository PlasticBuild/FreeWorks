# -*- coding: utf-8 -*-
"""SolidWorks' editable Parameters boxes for FreeWorks' sketch tool pages (fix57).

In SolidWorks the Parameters of the Circle, Arc, Rectangle, Slot, Polygon, Ellipse and Point
PropertyManagers show the entity being placed and, once it is placed, the last one: a value
typed there changes that entity at once (the tool stays on). Here each box is wired to the
last placement of the running FreeWorks tool (toolbase.Tool.placements): centres and corners
are dragged by the solver (Sketch.movePoint, so relations hold), sizes are set on the geometry.
A value held by a dimension does not change, as in SolidWorks.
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
from . import geomkeep
from .fwsketch.geom import slot_ends_overlap

V = App.Vector
EDGE, START, END, MID = 0, 1, 2, 3


def _blocked(sketch, index, geo):
    """FreeCAD can leave the Blocked extension true after deactivation."""
    if not (geo.hasExtensionOfType(geomkeep.EXTENSION)
            and geo.getExtensionOfType(geomkeep.EXTENSION).Blocked):
        return False
    blocks = [c for c in sketch.Constraints if c.Type == "Block" and c.First == index]
    # Honor a fixed extension without an explicit toggle as before.
    return not blocks or any(c.IsActive and c.Driving for c in blocks)


def _parse(text):
    t = (text or "").strip().replace(",", ".")
    for unit in ("mm", "°", "deg"):
        t = t.replace(unit, "")
    return float(t.strip())


class Placement(list):
    """Sketch indices plus their stable FreeCAD geometry IDs at creation."""

    def __init__(self, sketch, ids):
        super().__init__(ids)
        self.geometry_ids = None
        if hasattr(sketch, "getGeometryId"):
            try:
                self.geometry_ids = tuple(sketch.getGeometryId(i) for i in self)
            except Exception:
                # A removed or invalid member makes the whole group unsafe.
                self.geometry_ids = ()


def last_group(tool, sketch):
    """The geo ids of the tool's last placement that are still in the sketch, else []."""
    groups = getattr(tool, "placements", None) or []
    n = sketch.GeometryCount if hasattr(sketch, "GeometryCount") else len(sketch.Geometry)
    for ids in reversed(groups):
        valid = [g for g in ids if 0 <= g < n]
        if not valid:
            continue
        if len(valid) != len(ids):
            return []
        expected = getattr(ids, "geometry_ids", None)
        if expected is not None and tuple(sketch.getGeometryId(i) for i in valid) != expected:
            return []
        return valid
    return []


def _type(geo):
    return type(geo).__name__


def _of(sketch, ids, name, construction=None, geometry=None):
    if geometry is None:
        geometry = sketch.Geometry
    out = []
    for g in ids:
        if _type(geometry[g]) != name:
            continue
        if construction is not None and bool(sketch.getConstruction(g)) != construction:
            continue
        out.append(g)
    return out


def _arc_angles(geo):
    a0, a1 = geo.FirstParameter, geo.LastParameter
    return a0, a1


# --------------------------------------------------------------------------- reading
def read(kind, sketch, ids, geometry=None):
    """The Parameters of the placed entity, by key, or {}."""
    G = sketch.Geometry if geometry is None else geometry
    try:
        if kind == "point":
            p = _of(sketch, ids, "Point", geometry=G)
            return {"x": G[p[-1]].X, "y": G[p[-1]].Y} if p else {}
        if kind == "circle":
            c = _of(sketch, ids, "Circle", geometry=G)
            if not c:
                return {}
            g = G[c[-1]]
            return {"cx": g.Location.x, "cy": g.Location.y, "radius": g.Radius, "diameter": 2*g.Radius}
        if kind == "arc":
            a = _of(sketch, ids, "ArcOfCircle", geometry=G)
            if not a:
                return {}
            g = G[a[-1]]
            a0, a1 = _arc_angles(g)
            return {"cx": g.Center.x, "cy": g.Center.y, "sx": g.StartPoint.x, "sy": g.StartPoint.y,
                    "ex": g.EndPoint.x, "ey": g.EndPoint.y, "radius": g.Radius, "angle": a1 - a0}
        if kind == "ellipse":
            e = _of(sketch, ids, "ArcOfEllipse", geometry=G) or _of(sketch, ids, "Ellipse", geometry=G)
            if not e:
                return {}
            g = G[e[-1]]
            ell = g if _type(g) == "Ellipse" else g.Ellipse
            ax = ell.MajorAxis if hasattr(ell, "MajorAxis") else (ell.XAxis)
            out = {"cx": ell.Center.x, "cy": ell.Center.y, "a": ell.MajorRadius, "b": ell.MinorRadius,
                   "phi": math.degrees(math.atan2(ax.y, ax.x)) % 360.0}
            if _type(g) == "ArcOfEllipse":
                out["sweep"] = math.degrees(abs(g.LastParameter - g.FirstParameter))
            return out
        if kind == "slot":
            caps = _caps(sketch, ids, G)
            if len(caps) < 2:
                return {}
            c1, c2 = G[caps[0]].Center, G[caps[1]].Center
            return {"sx": c1.x, "sy": c1.y, "ex": c2.x, "ey": c2.y, "length": (c2 - c1).Length,
                    "width": 2.0 * G[caps[0]].Radius, "cx": 0.5 * (c1.x + c2.x), "cy": 0.5 * (c1.y + c2.y),
                    "clength": (c2 - c1).Length}
        if kind == "rect":
            sides = _of(sketch, ids, "LineSegment", geometry=G)[:4]
            if len(sides) < 4:
                return {}
            out = {}
            for i, s in enumerate(sides):
                p = G[s].StartPoint
                out["x%d" % (i + 1)], out["y%d" % (i + 1)] = p.x, p.y
            c = _rect_centre(sketch, ids, sides, G)
            out["cx"], out["cy"] = c.x, c.y
            return out
        if kind == "polygon":
            circle = _of(sketch, ids, "Circle", True, geometry=G)
            lines = _of(sketch, ids, "LineSegment", geometry=G)
            if not circle or not lines:
                return {}
            g = G[circle[-1]]
            v = G[lines[0]].StartPoint - g.Center
            return {"cx": g.Center.x, "cy": g.Center.y, "diameter": 2.0 * g.Radius,
                    "angle": math.degrees(math.atan2(v.y, v.x))}
    except Exception:
        return {}
    return {}


def _caps(sketch, ids, G=None):
    if G is None:
        G = sketch.Geometry
    # SlotTool emits both caps first. Arc slots emit the outer arc, then
    # the two caps. Radius sorting can select the inner arc on wide slots.
    if len(ids) >= 4:
        kinds = [_type(G[i]) for i in ids[:4]]
        if kinds == ["ArcOfCircle", "ArcOfCircle", "LineSegment", "LineSegment"]:
            return list(ids[:2])
        if kinds[:3] == ["ArcOfCircle"] * 3:
            return list(ids[1:3])
    arcs = _of(sketch, ids, "ArcOfCircle", False, geometry=G)
    arcs.sort(key=lambda g: G[g].Radius)
    caps = arcs[:2]
    caps.sort()
    return caps


def _rect_centre(sketch, ids, sides, G=None):
    if G is None:
        G = sketch.Geometry
    pts = _of(sketch, ids, "Point", geometry=G)
    if pts:
        p = G[pts[-1]]
        return V(p.X, p.Y, 0)
    c = V()
    for s in sides:
        c = c + G[s].StartPoint
    return c * 0.25


# --------------------------------------------------------------------------- writing
def _solve_with(sketch, extra):
    """_try_with, and again without the pins that hold a coordinate where it already is (a
    relation may hold it there already: an end on an axis, a centre on the origin)."""
    if _try_with(sketch, extra):
        return True
    keep = []
    for a in extra:
        if a[0] in ("DistanceX", "DistanceY") and len(a) == 4:
            p = sketch.getPoint(a[1], a[2])
            now = p.x if a[0] == "DistanceX" else p.y
            if abs(now - a[3]) < 1e-7:
                continue
        keep.append(a)
    if len(keep) == len(extra) or not keep:
        return False
    return _try_with(sketch, keep)


def _try_with(sketch, extra):
    """Solve the sketch with the temporary constraints extra, then take them off: the geometry
    stays where the solver put it and keeps its own relations. False (nothing changed) when the
    sketch cannot take them (a dimension already holds that value)."""
    import Sketcher
    saved = [g.clone() for g in geomkeep.read(sketch)]
    n = len(sketch.Constraints)
    try:
        sketch.addConstraint([Sketcher.Constraint(*a) for a in extra])
        r = sketch.solve()
    except Exception:
        r = -1
    for k in range(len(sketch.Constraints) - 1, n - 1, -1):
        sketch.delConstraint(k)
    if r != 0:
        sketch.Geometry = saved
    sketch.solve()
    return r == 0


def _pins(points):
    out = []
    for geo, pos, x, y in points:
        out += [("DistanceX", geo, pos, float(x)), ("DistanceY", geo, pos, float(y))]
    return out


def _move(sketch, geo, pos, x, y):
    return _solve_with(sketch, _pins([(geo, pos, x, y)]))


def _set_radius(sketch, geo, r):
    """A circle's or arc's radius (its centre stays put when it can)."""
    if r <= 1e-9:
        return False
    c = sketch.Geometry[geo].Center
    return (_solve_with(sketch, [("Radius", geo, float(r))] + _pins([(geo, MID, c.x, c.y)]))
            or _solve_with(sketch, [("Radius", geo, float(r))]))


def _slot_locks(ids, constraints):
    # A cap centre and the corresponding end of its centreline coincide.
    # Adding another DistanceX/Y on an already fixed coordinate is redundant.
    ends = {(ids[0], MID): ids[0], (ids[1], MID): ids[1]}
    if len(ids) > 4:
        ends.update({(ids[4], START): ids[0], (ids[4], END): ids[1]})
    locks = set()
    for c in constraints:
        if not c.IsActive or not c.Driving:
            continue
        a, b = (c.First, c.FirstPos), (c.Second, c.SecondPos)
        if c.Type in ("DistanceX", "DistanceY"):
            if b == (-1, START) or c.Second == -2000:
                locks.add((c.Type, ends.get(a)))
            elif a == (-1, START):
                locks.add((c.Type, ends.get(b)))
        elif c.Type == "Coincident" and (-1, START) in (a, b):
            cap = ends.get(b if a == (-1, START) else a)
            locks.update((axis, cap) for axis in ("DistanceX", "DistanceY"))
        elif c.Type == "PointOnObject" and c.Second in (-1, -2):
            locks.add(("DistanceY" if c.Second == -1 else "DistanceX", ends.get(a)))
    return locks


def _full_width_slot(sketch, geometry, ids):
    # With both caps meeting at the path center there is no inner edge.
    # The fourth arc is the construction path, not a fourth contour edge.
    if len(ids) != 4 or not sketch.getConstruction(ids[3]):
        return False
    ring, first, last, path = (geometry[i] for i in ids)
    return ((path.Location - ring.Location).Length < 1e-7
            and abs(ring.Radius - 2 * path.Radius) < 1e-7
            and all(abs(g.Radius - path.Radius) < 1e-7 for g in (first, last)))


def _arc_slot_endpoint(sketch, geometry, ids, key, value):
    """Move a cap at fixed path radius, width and opposite cap."""
    if not math.isfinite(value) or sketch.solve() != 0:
        raise ValueError("Check the coordinate and resolve any sketch conflicts.")
    outer, first, last, inner = ids[:4]
    ring = geometry[outer]
    old = [geometry[i].Location for i in (first, last)]
    ends = [V(p.x, p.y) for p in old]
    setattr(ends[0 if key[0] == "s" else 1], key[1], value)
    chord = ends[1] - ends[0]
    length = chord.Length
    radius = (old[0] - ring.Location).Length
    half = geometry[first].Radius
    full = _full_width_slot(sketch, geometry, ids)
    if length <= 1e-7 or length > 2 * radius + 1e-8 or (radius <= half and not full):
        raise ValueError("Choose distinct ends within the path diameter.")
    a, b = ring.FirstParameter, ring.LastParameter
    reverse = (ring.EndPoint - old[0]).Length < (ring.StartPoint - old[0]).Length
    major = b - a > math.pi + 1e-8
    if slot_ends_overlap(b - a, length, half):
        raise ValueError("The slot ends would overlap.")
    # Two possible centres. Preserve clockwise sense and the major/minor branch.
    height = math.sqrt(max(0., radius * radius - .25 * length * length))
    normal = V(-chord.y, chord.x) * (1. / length)
    center = (ends[0] + ends[1]) * .5 + normal * (-height if reverse != major else height)
    shifts = []
    for index, prev, new in zip((first, last), old, ends):
        before, after = prev - ring.Location, new - center
        shift = math.atan2(before.cross(after).z, before.dot(after))
        shifts.append(shift)
        cap = geometry[index]
        cap.Location = new
        cap.setParameterRange(cap.FirstParameter + shift, cap.LastParameter + shift)
    sweep = 2. * math.asin(min(1., length / (2. * radius)))
    if major:
        sweep = 2. * math.pi - sweep
    start = a + shifts[int(reverse)]
    for i in ids:
        g = geometry[i]
        if _blocked(sketch, i, g):
            raise ValueError("The slot is fixed.")
        if i not in (first, last):
            g.Location = center
            g.setParameterRange(start, start + sweep)
    # The radial construction line is outside the placement. Seed it
    # only when its two constraints identify this slot's centre and cap.
    if len(ids) == 5 or full:
        import Part
        hits = {(c.First, c.FirstPos, c.Second, c.SecondPos) for c in sketch.Constraints
                if c.Type == "Coincident" and c.IsActive}
        for i, pos, target, endpoint in hits:
            if (pos == START and target == outer and endpoint == MID
                    and (i, END, first, MID) in hits and i >= 0
                    and _type(geometry[i]) == "LineSegment" and sketch.getConstruction(i)):
                geometry[i] = geomkeep.like(geometry[i], Part.LineSegment(center, ends[0]))
    sketch.Geometry = geometry
    if sketch.solve() == 0:
        actual = sketch.Geometry
        if all((actual[i].Location - geometry[i].Location).Length < 1e-6
               and (actual[i].StartPoint - geometry[i].StartPoint).Length < 1e-6
               and (actual[i].EndPoint - geometry[i].EndPoint).Length < 1e-6 for i in ids):
            return True
    raise ValueError("The arc slot is held by its relations.")


def _arc_slot_size(sketch, geometry, ids, key, value):
    """Edit a round-ended arc slot, keeping the first cap and the centre of curvature fixed."""
    if not math.isfinite(value) or value <= 1e-9:
        raise ValueError("Enter a positive slot size.")
    if sketch.solve() != 0:
        raise ValueError("Resolve the sketch conflicts before resizing the slot.")
    outer, first, last, inner = ids[:4]
    ring = geometry[outer]
    origin = ring.Location
    cap = geometry[first]
    radius = (cap.Location - origin).Length
    half = value * .5 if key == "width" else cap.Radius
    full = _full_width_slot(sketch, geometry, ids)
    if full and key == "width":
        raise ValueError("This slot has no inner arc. Draw a new slot to change its width.")
    if (not full and half >= radius - 1e-7) or (geometry[inner].Location - origin).Length > 1e-6:
        raise ValueError("The slot needs a positive inner radius.")
    a, b = ring.FirstParameter, ring.LastParameter
    sweep = b - a
    # A clockwise placement puts the first cap at the end of the stored arc.
    reverse = (ring.EndPoint - cap.Location).Length < (ring.StartPoint - cap.Location).Length
    if key == "length":
        if value > 2 * radius + 1e-8:
            raise ValueError("The centre spacing cannot exceed the path diameter.")
        sweep = 2 * math.asin(min(1., value / (2 * radius)))
        if b - a > math.pi + 1e-8:
            sweep = 2 * math.pi - sweep
    if slot_ends_overlap(sweep, 2 * radius * math.sin(.5 * sweep), half):
        raise ValueError("The slot ends would overlap.")
    turn = (sweep - (b - a)) * (-1 if reverse else 1)
    if reverse:
        a += turn
    else:
        b += turn
    for i in ids:
        g = geometry[i]
        if _blocked(sketch, i, g):
            raise ValueError("The slot is fixed.")
    if key == "width":
        for i, c in enumerate(sketch.Constraints):
            if not c.Driving or not c.IsActive or c.Type != "Distance":
                continue
            if c.First == c.Second == first and {c.FirstPos, c.SecondPos} == {START, END}:
                paths = {"Constraints[%d]" % i, "Constraints." + c.Name}
                if any(path.lstrip(".") in paths for path, _ in sketch.ExpressionEngine):
                    raise ValueError("Edit the equation that controls this slot.")
                sketch.setDatum(i, App.Units.Quantity("%.15g mm" % value))
                break
    for i in ids:
        g = geometry[i]
        if i in (first, last):
            g.Radius = half
            if i == last:
                d = g.Location - origin
                u, v = math.cos(turn), math.sin(turn)
                g.Location = origin + V(u*d.x - v*d.y, v*d.x + u*d.y)
                g.setParameterRange(g.FirstParameter + turn, g.LastParameter + turn)
        else:
            g.Radius = radius + half if i == outer else radius - half if i == inner and not full else radius
            g.setParameterRange(a, b)
    sketch.Geometry = geometry
    if sketch.solve() == 0:
        actual = sketch.Geometry
        if all((actual[i].Location - geometry[i].Location).Length < 1e-6
               and (actual[i].StartPoint - geometry[i].StartPoint).Length < 1e-6
               and (actual[i].EndPoint - geometry[i].EndPoint).Length < 1e-6 for i in ids):
            return True
    raise ValueError("The arc slot is held by its relations.")


def _straight_coordinate(sketch, geometry, ids, key, value):
    """Keep width and the opposite end, translating when the length is driven."""
    import Part
    if not math.isfinite(value) or sketch.solve() != 0:
        raise ValueError("Check the coordinate and resolve any sketch conflicts.")
    first, last = ids[:2]
    a, b = geometry[first].Location, geometry[last].Location
    d = b - a
    axis = ids[4] if len(ids) > 4 else None
    cs = sketch.Constraints
    hits = {(c.First, c.FirstPos, c.Second) for c in cs if c.Type == "PointOnObject" and c.IsActive}
    driven = False
    helpers = []
    for c in cs:
        if not c.IsActive or not c.Driving or c.Type != "Distance":
            continue
        if (c.First, c.FirstPos, c.Second, c.SecondPos) == (first, MID, last, MID):
            driven = True
        if c.FirstPos != EDGE or c.Second >= 0 or c.First < 0:
            continue
        i = c.First
        if i == axis:
            driven = True
        elif {(i, START, first), (i, END, last), (first, MID, i), (last, MID, i)} <= hits and sketch.getConstruction(i):
            helpers.append(i)
            driven = True
    reference = a if key[0] == "s" else b if key[0] == "e" else (a + b) * .5
    delta = V(value - reference.x, 0) if key[1] == "x" else V(0, value - reference.y)
    start = a + delta if driven or key[0] != "e" else a
    end = b + delta if driven or key[0] != "s" else b
    new = end - start
    if new.Length <= 1e-7 or d.Length <= 1e-7:
        raise ValueError("The slot ends must be distinct.")
    turn = math.atan2(d.cross(new).z, d.dot(new))
    for i in ids:
        g = geometry[i]
        if _blocked(sketch, i, g):
            raise ValueError("The slot is fixed.")
    left, right = geometry[first], geometry[last]
    for g, pos in ((left, start), (right, end)):
        g.Location = pos
        g.setParameterRange(g.FirstParameter + turn, g.LastParameter + turn)
    def line(i, p, q):
        geometry[i] = geomkeep.like(geometry[i], Part.LineSegment(p, q))
    line(ids[2], left.StartPoint, right.EndPoint)
    line(ids[3], left.EndPoint, right.StartPoint)
    if axis is not None:
        line(axis, start, end)
    if len(ids) == 6:
        point = geometry[ids[5]]
        point.translate((start + end) * .5 - V(point.X, point.Y))
    for i in helpers:
        geometry[i].translate(delta)
    sketch.Geometry = geometry
    if sketch.solve() == 0:
        actual = sketch.Geometry
        if all((actual[i].Location - geometry[i].Location).Length < 1e-6
               and (actual[i].StartPoint - geometry[i].StartPoint).Length < 1e-6
               and (actual[i].EndPoint - geometry[i].EndPoint).Length < 1e-6 for i in (first, last)):
            return True
    raise ValueError("The slot is held by its relations.")


def _straight_size(sketch, ids, c1, c2, width, key, value):
    # A radius alone lets the solver move the ends. Pin both ends and
    # the radius together so editing one size preserves the other.
    d = c2 - c1
    if not math.isfinite(value) or value <= 1e-9 or d.Length <= 1e-9:
        raise ValueError("Enter a positive slot size.")
    if sketch.solve() != 0:
        raise ValueError("Resolve the sketch conflicts before resizing the slot.")
    cs = sketch.Constraints
    length_dim = width_dim = overall_dim = None
    # The optional overall line is outside the placement list. Identify
    # it through both endpoints and both centre incidences.
    hits = {(c.First, c.FirstPos, c.Second) for c in cs if c.Type == "PointOnObject" and c.IsActive}
    for i, c in enumerate(cs):
        if not c.IsActive or not c.Driving:
            continue
        pair = (c.First, c.FirstPos, c.Second, c.SecondPos)
        if c.Type == "Distance":
            if ((len(ids) > 4 and c.First == ids[4] and c.FirstPos == EDGE and c.Second < 0)
                    or pair == (ids[0], MID, ids[1], MID)):
                length_dim = i
            elif pair == (ids[2], START, ids[3], START):
                width_dim = i
            elif c.FirstPos == EDGE and c.Second < 0 and c.First >= 0:
                outer = c.First
                if {(outer, START, ids[0]), (outer, END, ids[1]),
                    (ids[0], MID, outer), (ids[1], MID, outer)} <= hits and sketch.getConstruction(outer):
                    overall_dim = i
        elif c.Type == "Diameter" and c.First == ids[0]:
            width_dim = i
    overall = overall_dim is not None and length_dim is None
    target = width_dim if key == "width" else overall_dim if overall else length_dim
    if target is not None:
        paths = {"Constraints[%d]" % target, "Constraints." + cs[target].Name}
        if any(path.lstrip(".") in paths for path, _ in sketch.ExpressionEngine):
            raise ValueError("Edit the equation that controls this slot.")
    length = d.Length
    if key == "width":
        if overall:
            if any(c.Type == "Block" and c.IsActive and c.Driving and c.First in ids[4:] for c in cs):
                raise ValueError("The fixed axis and overall length hold the width.")
            length += width - value
            if length <= 1e-9:
                raise ValueError("Width must be smaller than the overall length.")
        width = value
    else:
        length = value
    if target is not None:
        datum = value + width if overall and key != "width" else value
        sketch.setDatum(target, App.Units.Quantity("%.15g mm" % datum))
    if length != d.Length:
        delta = d * (length / d.Length - 1.)
        if key == "clength" or (len(ids) >= 6 and _type(sketch.Geometry[ids[5]]) == "Point"):
            c1, c2 = c1 - delta * .5, c2 + delta * .5
        else:
            c2 = c2 + delta
    pins = _pins([(ids[0], MID, c1.x, c1.y), (ids[1], MID, c2.x, c2.y)])
    # Skip the redundant coordinate when a side or the axis is aligned.
    aligned = False
    for c in cs:
        if c.First in ids[2:5] and c.IsActive and c.Type in ("Horizontal", "Vertical") and c.Second < 0:
            aligned = True
            pins.pop(3 if c.Type == "Horizontal" else 2)
            break
    if length_dim is not None or overall:
        pins = pins[:2]
        if not aligned:
            pins.append(("Angle", ids[4] if len(ids) > 4 else ids[2], math.atan2(d.y, d.x)))
    if key == "width" and len(ids) >= 5 and any(
            c.Type == "Block" and c.First == ids[4] and c.IsActive and c.Driving for c in cs):
        # The blocked construction line already fixes both cap centres.
        pins = []
    if width_dim is None:
        pins.append(("Radius", ids[0], float(width * .5)))
    locks = _slot_locks(ids, cs)
    pins = [p for p in pins if (p[0], p[1]) not in locks]
    if (not pins or _try_with(sketch, pins)) and sketch.solve() == 0:
        result = sketch.Geometry
        if ((result[ids[0]].Location - c1).Length < 1e-6 and
                (result[ids[1]].Location - c2).Length < 1e-6 and
                abs(2 * result[ids[0]].Radius - width) < 1e-6):
            return True
    raise ValueError("The slot is held by its relations.")


def _ellipse_size_error(a, b):
    """Keep the ellipse editable. Coincident foci leave the solver
    without an axis direction, and a partial ellipse can lose its shape."""
    if not (math.isfinite(a) and math.isfinite(b) and min(a, b) > 1.e-9):
        return "Enter two positive radii."
    if abs(a - b) <= 1.e-9:
        return "Enter different radii. Use Circle or Centerpoint Arc for equal radii."
    return ""


def _check_ellipse_edit(sizes):
    a, b = sizes["a"], sizes["b"]
    note = _ellipse_size_error(a, b)
    if note:
        raise ValueError(note)
    if b > a:
        raise ValueError("Radius 1 must be larger than Radius 2.")


def _ellipse_members(sketch, owner):
    """Return active native diameter lines and focus points for this ellipse only."""
    if not sketch.ConstraintCount:
        return {}
    linked = [c.First for c in sketch.Constraints if c.Type == "InternalAlignment"
              and c.Second == owner and c.First >= 0 and c.IsActive and c.Driving]
    if not linked:
        return {}
    facades = sketch.GeometryFacadeList
    return {facades[i].InternalType: i for i in linked if i < len(facades)}


def _ellipse_datum(sketch, members, key):
    role = {"a": "EllipseMajorDiameter", "b": "EllipseMinorDiameter"}.get(key)
    axis = members.get(role)
    if axis is None:
        return None
    for i, c in enumerate(sketch.Constraints):
        if (c.First == axis and c.Type == "Distance" and c.FirstPos == EDGE
                and c.Second == -2000 and c.IsActive and c.Driving):
            paths = {"Constraints[%d]" % i, "Constraints." + c.Name}
            if any(path.lstrip(".") in paths for path, _ in sketch.ExpressionEngine):
                raise ValueError("Edit the equation that controls this ellipse.")
            return i
    return None


def _ellipse_axes(sketch, geometry, owner, updated, key, value):
    """Seed all aligned geometry together. Solving a diameter alone can shift
    the center, rotate the axes and change the ends of a partial ellipse."""
    members = _ellipse_members(sketch, owner)
    if not members:
        return
    old = getattr(geometry[owner], "Ellipse", geometry[owner])
    new = getattr(updated, "Ellipse", updated)
    for role, i in members.items():
        item = geometry[i]
        if role in ("EllipseMajorDiameter", "EllipseMinorDiameter"):
            # Keep the existing endpoint order, including reversed sketch normals.
            u = 0.0 if role == "EllipseMajorDiameter" else math.pi / 2
            if (item.StartPoint - old.Center).dot(old.value(u) - old.Center) < 0:
                u += math.pi
            a, b = new.value(u), new.value(u + math.pi)
            if (item.StartPoint - a).Length < 1.e-10 and (item.EndPoint - b).Length < 1.e-10:
                continue
            if _blocked(sketch, i, item):
                raise ValueError("The ellipse axis is fixed.")
            item.StartPoint, item.EndPoint = a, b
        elif role in ("EllipseFocus1", "EllipseFocus2"):
            point = new.Focus1 if role == "EllipseFocus1" else new.Focus2
            if math.hypot(item.X - point.x, item.Y - point.y) < 1.e-10:
                continue
            if _blocked(sketch, i, item):
                raise ValueError("The ellipse focus is fixed.")
            item.X, item.Y = point.x, point.y
    index = _ellipse_datum(sketch, members, key)
    if index is not None:
        sketch.setDatum(index, App.Units.Quantity("%.15g mm" % (2 * value)))


def _arc_joint(constraints, index, key):
    """Which endpoint must stay on its neighbour while changing size?"""
    anchors = set()
    protected = (START, END, MID) if key == "radius" else (START, END)
    for c in constraints:
        if not c.IsActive or not c.Driving or c.Type not in ("Tangent", "Coincident", "Perpendicular"):
            continue
        if c.First == index and c.FirstPos in protected:
            anchors.add(c.FirstPos)
        if c.Second == index and c.SecondPos in protected:
            anchors.add(c.SecondPos)
    if len(anchors) > 1:
        raise ValueError("The arc is attached at multiple points. Edit its relations first.")
    return next(iter(anchors), None)


def _arc_size(sketch, geometry, index, key, value):
    """Seed the solver with the intended arc. The caller owns the undo transaction."""
    if not math.isfinite(value):
        raise ValueError("Enter a finite value.")
    if (key == "radius" and value <= 1e-9) or (key == "angle" and not 0 < value < 360):
        raise ValueError("Enter an angle between 0 and 360 degrees." if key == "angle"
                         else "Enter a positive radius.")
    if sketch.solve() != 0:
        raise ValueError("Resolve the sketch conflicts before resizing the arc.")
    g = geometry[index].clone()
    if _blocked(sketch, index, g):
        raise ValueError("The arc is fixed.")
    constraints = sketch.Constraints
    anchor = _arc_joint(constraints, index, key) if key in ("radius", "angle") else None
    start = g.FirstParameter
    sweep = math.radians(value) if key == "angle" else g.LastParameter - start
    radius = value if key == "radius" else g.Radius
    if anchor in (START, END):
        # Keep the joint and its tangent in place. Clockwise arcs are
        # stored backwards, so the attached point can be the stored end.
        if key == "radius":
            joint = g.StartPoint if anchor == START else g.EndPoint
            g.Location = joint + (g.Location - joint) * (radius / g.Radius)
        elif anchor == END:
            start = g.LastParameter - sweep
    if key in ("cx", "cy"):
        old = g.Location
        g.Location = V(value, old.y) if key == "cx" else V(old.x, value)
    center = g.Location
    if key == "angle":
        g.setParameterRange(start, start + sweep)
    else:
        g.Radius = radius
    first = g.StartPoint
    kinds = {"angle": ("Angle",), "radius": ("Radius", "Diameter")}.get(key, ())
    for i, c in enumerate(constraints):
        if (c.First != index or c.Type not in kinds or c.Second != -2000 or c.FirstPos != EDGE
                or not c.IsActive or not c.Driving):
            continue
        paths = {"Constraints[%d]" % i, "Constraints." + c.Name}
        if any(path.lstrip(".") in paths for path, _ in sketch.ExpressionEngine):
            raise ValueError("Edit the equation that controls this arc.")
        datum = 2 * value if c.Type == "Diameter" else value
        unit = "deg" if key == "angle" else "mm"
        sketch.setDatum(i, App.Units.Quantity("%.15g %s" % (datum, unit)))
        break
    geometry[index] = g
    sketch.Geometry = geometry
    if sketch.solve() == 0:
        actual = sketch.Geometry[index]
        if ((actual.Location - center).Length < 1e-6 and (actual.StartPoint - first).Length < 1e-6
                and abs(actual.Radius - radius) < 1e-6
                and abs(actual.LastParameter - actual.FirstParameter - sweep) < 1e-7):
            return True
    raise ValueError("The arc is held by its relations.")


def _corner_mapping(G, sides, key, value):
    i = int(key[1:]) - 1
    p = G[sides[i]].StartPoint
    q = G[sides[(i + 2) % 4]].StartPoint
    x, y = (value, p.y) if key[0] == "x" else (p.x, value)
    # Express the target diagonal in the rectangle's own two directions.
    # This also handles a skew parallelogram without assuming a right angle.
    u = G[sides[(i + 1) % 4]].StartPoint - q
    v = G[sides[(i + 3) % 4]].StartPoint - q
    det = u.x * v.y - u.y * v.x
    if abs(det) < 1e-12 or not math.isfinite(value):
        raise ValueError("Resolve the rectangle before moving this corner.")
    def components(point):
        d = point - q
        return (d.x * v.y - d.y * v.x) / det, (u.x * d.y - u.y * d.x) / det
    sx, sy = components(V(x, y))
    if min(abs(sx) * u.Length, abs(sy) * v.Length) <= 1e-7:
        raise ValueError("This coordinate would collapse a rectangle side.")
    return q, u, v, sx, sy, components


def _move_free_circle(sketch, index, geometry, key, value):
    # A circle without any relations can go straight to the requested
    # point. Verify both size and centre before accepting the drag.
    circle = geometry[index]
    centre, radius = circle.Location, circle.Radius
    if key in ("radius", "diameter"):
        radius = value if key == "radius" else value * .5
        pos, target = EDGE, centre + V(0, radius, 0)
    else:
        centre = V(value, centre.y, 0) if key == "cx" else V(centre.x, value, 0)
        pos, target = MID, centre
    try:
        sketch.moveGeometry(index, pos, target, False)
        actual = sketch.Geometry[index]
        if (abs(actual.Radius - radius) <= 1e-9 and
                (actual.Location - centre).Length <= 1e-9):
            return True
    except Exception as error:
        _fw_log("paramedit.py:circle-drag", error)
    # A failed drag may have moved the centre. Restore the original
    # snapshot before trying the existing temporary constraint route.
    sketch.Geometry = geometry
    return False


def write(kind, sketch, ids, key, value, values=None):
    """Type value into box key of the placed entity ids; returns True when it changed."""
    G = geomkeep.read(sketch)
    vals = values if values is not None else read(kind, sketch, ids)
    if not vals:
        return False
    if kind == "point":
        p = _of(sketch, ids, "Point", geometry=G)[-1]
        x, y = (value, vals["y"]) if key == "x" else (vals["x"], value)
        return _move(sketch, p, START, x, y)
    if kind == "circle":
        c = _of(sketch, ids, "Circle", geometry=G)[-1]
        if not math.isfinite(value):
            return False
        size = key in ("radius", "diameter")
        if size:
            r = value if key == "radius" else value * .5
            if r <= 1e-9:
                return False
        constraints = sketch.Constraints
        if ((size or key in ("cx", "cy")) and not _blocked(sketch, c, G[c])
                and not any(c in (rel.First, rel.Second, rel.Third) for rel in constraints)
                and _move_free_circle(sketch, c, G, key, value)):
            return True
        if size:
            for i, constraint in enumerate(constraints):
                if (constraint.First == c and constraint.Type in ("Radius", "Diameter")
                        and constraint.IsActive and constraint.Driving):
                    targets = {"Constraints[%d]" % i, "Constraints." + constraint.Name}
                    if any(path.lstrip(".") in targets for path, _ in sketch.ExpressionEngine):
                        raise ValueError("Edit the equation that controls this circle.")
                    size = r if constraint.Type == "Radius" else 2*r
                    sketch.setDatum(i, App.Units.Quantity("%.15g mm" % size))
                    return True
            return _set_radius(sketch, c, r)
        x, y = (value, vals["cy"]) if key == "cx" else (vals["cx"], value)
        return _move(sketch, c, MID, x, y)
    if kind == "arc":
        a = _of(sketch, ids, "ArcOfCircle", geometry=G)[-1]
        if key in ("cx", "cy"):
            return _arc_size(sketch, G, a, key, value)
        if key in ("sx", "sy"):
            x, y = (value, vals["sy"]) if key == "sx" else (vals["sx"], value)
            return _move(sketch, a, START, x, y)
        if key in ("ex", "ey"):
            x, y = (value, vals["ey"]) if key == "ex" else (vals["ex"], value)
            return _move(sketch, a, END, x, y)
        if key in ("radius", "angle"):
            return _arc_size(sketch, G, a, key, value)
        return False
    if kind == "ellipse":
        e = (_of(sketch, ids, "ArcOfEllipse", geometry=G) or _of(sketch, ids, "Ellipse", geometry=G))[-1]
        if key not in vals:
            return False
        if sketch.solve() != 0:
            raise ValueError("Resolve the sketch conflicts before editing the ellipse.")
        g = G[e].clone()
        if _blocked(sketch, e, g):
            raise ValueError("The ellipse is fixed.")
        desired = dict(vals)
        desired[key] = value
        if not math.isfinite(value):
            raise ValueError("Enter a finite value.")
        if key in ("a", "b"):
            _check_ellipse_edit(desired)
        start = g.FirstParameter
        if key in ("cx", "cy"):
            g.Location = V(desired["cx"], desired["cy"])
        elif key == "a":
            g.MajorRadius = value
        elif key == "b":
            g.MinorRadius = value
        elif key == "phi":
            angle = math.radians(value % 360.)
            g.XAxis = V(math.cos(angle), math.sin(angle))
        elif key == "sweep":
            if not 0 < value < 360:
                raise ValueError("Enter an arc angle between 0 and 360 degrees.")
            g.setParameterRange(start, start + math.radians(value))
        _ellipse_axes(sketch, G, e, g, key, value)
        G[e] = g
        sketch.Geometry = G
        if sketch.solve() == 0:
            actual = read(kind, sketch, ids)
            if actual and all(abs(math.remainder(actual[k] - v, 360.) if k == "phi" else actual[k] - v)
                              < 1e-6 for k, v in desired.items()):
                if "sweep" not in vals or abs(math.remainder(
                        sketch.Geometry[e].FirstParameter - start, 2 * math.pi)) < 1e-7:
                    return True
        raise ValueError("The ellipse is held by its relations.")
    if kind == "slot":
        caps = _caps(sketch, ids, G)
        c1, c2 = G[caps[0]].Center, G[caps[1]].Center
        if (caps == list(ids[1:3]) and len(ids) in (4, 5)
                and all(_type(G[i]) == "ArcOfCircle" for i in ids)):
            if key in ("sx", "sy", "ex", "ey"):
                return _arc_slot_endpoint(sketch, G, ids, key, value)
            if key in ("length", "width"):
                return _arc_slot_size(sketch, G, ids, key, value)
        if (key in ("sx", "sy", "ex", "ey", "cx", "cy") and caps == list(ids[:2])
                and 4 <= len(ids) <= 6 and all(_type(G[i]) == "LineSegment" for i in ids[2:5])
                and (len(ids) < 6 or _type(G[ids[5]]) == "Point")):
            return _straight_coordinate(sketch, G, ids, key, value)
        if key in ("length", "clength", "width") and caps == list(ids[:2]) and len(ids) >= 4:
            return _straight_size(sketch, ids, c1, c2, vals["width"], key, value)
        if key in ("sx", "sy"):
            x, y = (value, vals["sy"]) if key == "sx" else (vals["sx"], value)
            return _move(sketch, caps[0], MID, x, y)
        if key in ("ex", "ey"):
            x, y = (value, vals["ey"]) if key == "ex" else (vals["ex"], value)
            return _move(sketch, caps[1], MID, x, y)
        if key == "length":
            d = c2 - c1
            if d.Length < 1e-9 or value <= 1e-9:
                return False
            p = c1 + d * (value / d.Length)
            return (_solve_with(sketch, _pins([(caps[1], MID, p.x, p.y), (caps[0], MID, c1.x, c1.y)]))
                    or _move(sketch, caps[1], MID, p.x, p.y))
        if key in ("cx", "cy"):      # the slot moves as a whole (ShapeRelations' centre Parameters)
            dx = value - 0.5 * (c1.x + c2.x) if key == "cx" else 0.0
            dy = value - 0.5 * (c1.y + c2.y) if key == "cy" else 0.0
            return _solve_with(sketch, _pins([(caps[0], MID, c1.x + dx, c1.y + dy),
                                              (caps[1], MID, c2.x + dx, c2.y + dy)]))
        if key == "clength":        # longer or shorter about the centre
            d = c2 - c1
            if d.Length < 1e-9 or value <= 1e-9:
                return False
            m = (c1 + c2) * 0.5
            half = d * (0.5 * value / d.Length)
            a, b = m - half, m + half
            return _solve_with(sketch, _pins([(caps[0], MID, a.x, a.y), (caps[1], MID, b.x, b.y)]))
        if key == "width":
            return _set_radius(sketch, caps[0], 0.5 * value)
        return False
    if kind == "rect":
        sides = _of(sketch, ids, "LineSegment", geometry=G)[:4]
        if key in ("cx", "cy"):
            c = _rect_centre(sketch, ids, sides, G)
            dx, dy = (value - c.x, 0.0) if key == "cx" else (0.0, value - c.y)
            # A centre edit translates all sides and construction geometry together.
            # Temporary corner pins can leave a rotated rectangle free to change size.
            if not math.isfinite(value) or sketch.solve() != 0:
                raise ValueError("Resolve the sketch or enter a finite coordinate.")
            delta = V(dx, dy)
            for i in ids:
                if _blocked(sketch, i, G[i]):
                    raise ValueError("The rectangle is fixed.")
                G[i].translate(delta)
            sketch.Geometry = G
            if sketch.solve() == 0:
                result = sketch.Geometry
                if all((result[i].StartPoint - G[i].StartPoint).Length < 1e-6 and
                       (result[i].EndPoint - G[i].EndPoint).Length < 1e-6 for i in sides):
                    return True
            raise ValueError("The rectangle is held by its relations.")
        import Part
        q, u, v, sx, sy, components = _corner_mapping(G, sides, key, value)
        if sketch.solve() != 0:
            raise ValueError("Resolve the rectangle before moving this corner.")
        def mapped(point):
            a, b = components(point)
            return q + u * (a * sx) + v * (b * sy)
        for j in ids:
            g = G[j]
            if _blocked(sketch, j, g):
                raise ValueError("The rectangle is fixed.")
            if _type(g) == "LineSegment":
                G[j] = geomkeep.like(g, Part.LineSegment(mapped(g.StartPoint), mapped(g.EndPoint)))
            elif _type(g) == "Point":
                point = V(g.X, g.Y)
                g.translate(mapped(point) - point)
        sketch.Geometry = G
        if sketch.solve() == 0:
            result = sketch.Geometry
            if all((result[j].StartPoint - G[j].StartPoint).Length < 1e-6 and
                   (result[j].EndPoint - G[j].EndPoint).Length < 1e-6 and
                   result[j].length() > 1e-7 for j in sides):
                return True
        raise ValueError("The rectangle is held by its relations.")
    if kind == "polygon":
        circle = _of(sketch, ids, "Circle", True, geometry=G)[-1]
        lines = _of(sketch, ids, "LineSegment", geometry=G)
        if key not in vals or len(lines) < 3:
            return False
        if not math.isfinite(value) or (key == "diameter" and value <= 1e-9):
            raise ValueError("Enter a positive polygon diameter.")
        # A clean sketch has already been solved. Recheck only pending changes.
        if (sketch.ConflictingConstraints or sketch.RedundantConstraints or
                (sketch.State != ["Up-to-date"] and sketch.solve() != 0)):
            raise ValueError("Resolve the sketch conflicts before editing the polygon.")
        for i in lines + [circle]:
            if _blocked(sketch, i, G[i]):
                raise ValueError("The polygon is fixed.")
        target = dict(vals)
        target[key] = value
        if key == "diameter":
            for i, c in enumerate(sketch.Constraints):
                if c.First != circle or c.Type not in ("Diameter", "Radius") or not c.IsActive or not c.Driving:
                    continue
                paths = {"Constraints[%d]" % i, "Constraints." + c.Name}
                if any(path.lstrip(".") in paths for path, _ in sketch.ExpressionEngine):
                    raise ValueError("Edit the equation that controls this polygon.")
                datum = value if c.Type == "Diameter" else value * .5
                sketch.setDatum(i, App.Units.Quantity("%.15g mm" % datum))
                break
        # Transform every vertex with the guide circle. Moving only one
        # point lets the solver translate, rotate and scale the polygon.
        import Part
        origin = G[circle].Location
        centre = V(target["cx"], target["cy"])
        scale = target["diameter"] / vals["diameter"]
        turn = math.radians((target["angle"] - vals["angle"]) % 360.)
        u, v = scale * math.cos(turn), scale * math.sin(turn)
        def transform(point):
            d = point - origin
            return centre + V(u * d.x - v * d.y, v * d.x + u * d.y)
        for i in lines:
            segment = Part.LineSegment(transform(G[i].StartPoint), transform(G[i].EndPoint))
            G[i] = geomkeep.like(G[i], segment)
        G[circle].Location = centre
        G[circle].Radius = target["diameter"] * .5
        sketch.Geometry = G
        if sketch.solve() == 0:
            result = sketch.Geometry
            if ((result[circle].Location - centre).Length < 1e-6
                    and abs(2 * result[circle].Radius - target["diameter"]) < 1e-6
                    and all((result[i].StartPoint - G[i].StartPoint).Length < 1e-6
                            and (result[i].EndPoint - G[i].EndPoint).Length < 1e-6 for i in lines)):
                return True
        raise ValueError("The polygon is held by its relations.")
    return False


# --------------------------------------------------------------------------- the boxes
def _display_units(page, unit):
    # A pending bare number can still be in inches after changing to mm.
    # Leave only its own label in the starting unit.
    def symbol(label):
        edit = label.buddy()
        pending = edit is not None and edit.isModified() and getattr(edit, "_fw_input_unit", None)
        return (pending or unit)[0]
    return unit, tuple(symbol(label) for label, _ in page._length_labels)


def display_values(page, values):
    """Project raw lengths into the document unit only when formatting a panel."""
    from . import unitbox
    symbol, scale = unitbox.sketch_unit(getattr(page, "sketch", None))
    if getattr(page, "_length_labels", None):
        units = _display_units(page, (symbol, scale))
        previous = getattr(page, "_fw_display_units", None)
        if units != previous:
            page._fw_display_units = units
            for (label, name), sym in zip(page._length_labels, units[1]):
                # A bare mm entry started before switching the document to
                # inches. Keep its original unit visible until it is replaced.
                if sym != "mm":
                    shown = "%s (%s)" % (name, sym)
                elif symbol == "mm":
                    shown = name
                else:
                    # Leave space for all eight decimal places in a narrow panel.
                    shown = ("Dia." if name == "Diameter" else name) + " (mm)"
                if label.text() != shown:
                    label.setText(shown)
            if (previous and previous[0] != units[0]
                    and getattr(page, "_param_kind", "") == "circle"):
                for key, other, ratio in (("diameter", "radius", .5), ("radius", "diameter", 2.)):
                    src, dst = page.fields.get(key), page.fields.get(other)
                    if src and dst and src.isModified() and not dst.isModified():
                        _show_circle_size(src.text(), dst, ratio, src, page.sketch)
                        break
    if scale == 1.:
        return values
    return {key: v if v is None or key in ("angle", "phi", "sweep") else v / scale
            for key, v in values.items()}


def _show_circle_size(text, sibling, factor, source=None, sketch=None):
    """Reflect the pending size in the other box without applying a second edit."""
    from . import unitbox
    from .pmspin import trim
    value = unitbox.sketch_length(source, sketch) if source is not None else unitbox.parse(text, unit="mm")
    preview = ""
    if value is not None and value > 1e-9 and math.isfinite(value * factor):
        size = value * factor / unitbox.sketch_unit(sketch)[1]
        preview = trim("%.8f" % size, ".") if size >= 1e-8 else "%.9g" % size
    sibling.setModified(False)
    if sibling.text() != preview:
        sibling.setText(preview)


def _edit_target(page):
    # A valid last placement after Undo may be a completely different
    # entity. Remember what the field described when typing started.
    tool = _tool(page)
    sketch = getattr(tool, "sketch", None)
    if sketch is None:
        return None
    try:
        doc = sketch.Document
        state = tool.state
        ids = last_group(tool, sketch) if state == tool.FIRST else ()
        identity = tuple((g, sketch.getGeometryId(g)) for g in ids)
        center = getattr(tool, "center", None) if page._param_kind == "circle" else None
        if page._param_kind == "slot" and state != tool.FIRST:
            # A cancelled slot may restart at the same step without an Undo.
            identity = (getattr(tool, "_width_token", None), sketch.GeometryCount)
        return (id(tool), state, identity, center, doc.UndoCount, doc.RedoCount)
    except (AttributeError, RuntimeError, IndexError, ReferenceError):
        return None


def _begin_edit(page, widget):
    if not hasattr(widget, "_fw_edit_target"):
        widget._fw_edit_target = _edit_target(page)


def _clear_edit(widget):
    if not widget.isModified() and hasattr(widget, "_fw_edit_target"):
        del widget._fw_edit_target


def wire(page, fields, kind):
    """Make the page's Parameters boxes (key -> QLineEdit) editable: Enter or leaving a box
    changes the tool's last placed entity."""
    from . import unitbox
    page._param_kind = kind
    sketch = getattr(page, "sketch", None)
    for key, f in fields.items():
        # All editable Parameters use the same field palette and height,
        # whether the caption is a glyph or includes a document unit.
        f.setProperty("swParamField", True)
        if key not in ("angle", "phi", "sweep"):
            unitbox.bind_sketch_unit(f, sketch)
        f.setReadOnly(False)
        f.setToolTip("Type a value to change the last %s placed" % _NAMES.get(kind, kind))
        if kind == "slot" and key in ("length", "clength") and "Straight" in getattr(page, "KIND", ""):
            f.setToolTip("Pick the first point and indicate a direction, then enter the length between cap centers.")
        if kind == "slot" and key == "width":
            f.setToolTip("Pick the slot path, then enter its width in document units or include a unit.")
        if kind == "circle" and key in ("radius", "diameter"):
            f.setToolTip("Enter the %s in document units or include a unit. Pick the centre first or edit the last circle." % key)
            # Radius and diameter edit one size. Correcting either replaces the rejected entry.
            other = fields.get("radius" if key == "diameter" else "diameter")
            if other is not None:
                factor = 2.0 if key == "radius" else .5
                f.textEdited.connect(lambda text, sibling=other, scale=factor, source=f:
                                     _show_circle_size(text, sibling, scale, source, sketch))
        f.textEdited.connect(lambda text, w=f: _begin_edit(page, w))
        f.textChanged.connect(lambda text, w=f: _clear_edit(w))
        f.editingFinished.connect(lambda k=key, w=f: _finish_field(page, k, w))
    if kind in ("rect", "slot"):
        _grey_until_started(page, list(fields.values()))


def _grey_until_started(page, fields):
    """sketchmsg2 (SOLIDWORKS 2024 shots 04, 43a): the Rectangle and Slot Parameters are greyed until the
    first point is clicked; then they show the entity being placed and, between placements, the last one."""
    try:
        from . import sketchdetails
        if not sketchdetails.on():
            return
        from PySide import QtCore
    except Exception:
        return

    def started():
        t = _tool(page)
        if t is None:
            return False
        try:
            return bool(getattr(t, "placements", None)) or not t.is_first_state()
        except Exception:
            return True

    def tick():
        try:
            want = started()
            for f in fields:
                if f.isEnabled() != want:
                    f.setEnabled(want)
        except RuntimeError:
            timer.stop()

    for f in fields:
        f.setProperty("fw_keep_grey", True)      # greyed, as SOLIDWORKS shows them, not hidden (pmnogrey)
    timer = QtCore.QTimer(page)
    timer.setInterval(120)
    timer.timeout.connect(tick)
    timer.start()
    page._fw_grey_timer = timer
    tick()


def _finish_field(page, key, widget):
    if not widget.isModified():
        return
    defer = getattr(page, "_defer_view_edit", None)
    if defer is None or not defer(key):
        _typed(page, key, widget)


_NAMES = {"rect": "rectangle", "arc": "arc", "circle": "circle", "point": "point", "slot": "slot",
          "ellipse": "ellipse", "polygon": "polygon"}


def _tool(page):
    try:
        t = page._own_tool()
    except Exception:
        t = None
    if t is None:
        from .fwsketch import toolbase
        t = toolbase.active()
    return t


def document_ready(sketch):
    # Focus loss on a document switch can deliver editingFinished to a
    # still-live tool. Never start another operation inside a pending edit.
    try:
        from .fwsketch import placepick
        doc = sketch.Document
        # An open operation has an ID before its first write. At that
        # point HasPendingTransaction is still false, but opening another
        # transaction would close it and steal its caller's undo boundary.
        return (doc is not None and placepick.in_front(doc) and not doc.HasPendingTransaction
                and App.getActiveTransaction() is None)
    except (AttributeError, ReferenceError, RuntimeError):
        return False


def _placement_lock(kind, sketch, ids, key):
    """Check explicit locks before temporary solver pins can move fixed geometry."""
    if not sketch.ConstraintCount:
        return ""
    fixed = set()
    links = {}
    absolute = {(-1, START)}
    axis = key[-1].upper()
    coordinate = axis in ("X", "Y") and kind in ("point", "arc", "ellipse", "circle", "slot")
    for c in sketch.Constraints:
        if not c.IsActive or not c.Driving:
            continue
        if c.Type == "Block":
            fixed.add(c.First)
        if not coordinate:
            continue
        a, b = (c.First, c.FirstPos), (c.Second, c.SecondPos)
        if c.Type == "Coincident":
            links.setdefault(a, []).append(b)
            links.setdefault(b, []).append(a)
        elif c.Type == "Distance" + axis:
            if c.Second == -2000 or b == (-1, START):
                absolute.add(a)
            elif a == (-1, START):
                absolute.add(b)
        elif c.Type == "PointOnObject" and c.Second == (-2 if axis == "X" else -1):
            absolute.add(a)
    held = fixed.intersection(ids)
    if held:
        # A straight slot's construction axis and midpoint do not change
        # on a width edit. Keep the caps and physical sides protected.
        if (kind == "slot" and key == "width" and len(ids) in (5, 6)
                and held.issubset(ids[4:]) and sketch.getConstruction(ids[4])
                and _type(sketch.Geometry[ids[4]]) == "LineSegment"):
            return ""
        return "The %s is fixed." % _NAMES.get(kind, kind)
    if not coordinate:
        return ""
    if kind == "slot":
        if key[0] not in ("s", "e"):
            return ""
        caps = _caps(sketch, ids)
        if len(caps) != 2:
            return ""
        target = (caps[int(key[0] == "e")], MID)
    else:
        pos = START if kind == "point" or key[0] == "s" else END if key[0] == "e" else MID
        target = (ids[0], pos)
    pending, seen = [target], set()
    while pending:
        point = pending.pop()
        if point in seen:
            continue
        seen.add(point)
        if point in absolute or point[0] in fixed:
            return "The %s is held by its relations." % _NAMES.get(kind, kind)
        pending.extend(links.get(point, ()))
    return ""


def _validate_before_redo_loss(kind, sketch, ids, key, value):
    """Opening a transaction discards Redo, even if it is immediately aborted.
    Check size limits that can be decided without invoking the solver first.
    """
    if kind == "ellipse":
        if key == "sweep" and not 0 < value < 360:
            raise ValueError("Enter an arc angle between 0 and 360 degrees.")
        if key in ("a", "b"):
            geometry = sketch.Geometry
            sizes = read(kind, sketch, ids, geometry=geometry)
            owners = (_of(sketch, ids, "ArcOfEllipse", geometry=geometry)
                      or _of(sketch, ids, "Ellipse", geometry=geometry))
            _ellipse_datum(sketch, _ellipse_members(sketch, owners[-1]), key)
            sizes[key] = value
            _check_ellipse_edit(sizes)
    elif kind == "arc":
        if key == "radius" and value <= 1e-9:
            raise ValueError("Enter a positive radius.")
        if key == "angle" and not 0 < value < 360:
            raise ValueError("Enter an angle between 0 and 360 degrees.")
        if key in ("radius", "angle"):
            index = _of(sketch, ids, "ArcOfCircle")[-1]
            _arc_joint(sketch.Constraints, index, key)
    elif kind == "rect" and key not in ("cx", "cy"):
        geometry = sketch.Geometry
        sides = _of(sketch, ids, "LineSegment", geometry=geometry)[:4]
        _corner_mapping(geometry, sides, key, value)
    elif kind == "polygon" and key == "diameter" and value <= 1e-9:
        raise ValueError("Enter a positive polygon diameter.")
    elif kind == "slot" and key in ("width", "length", "clength", "sx", "sy", "ex", "ey"):
        if key in ("width", "length", "clength") and value <= 1e-9:
            raise ValueError("Enter a positive slot size.")
        geometry = sketch.Geometry
        if (len(ids) in (4, 5) and all(_type(geometry[i]) == "ArcOfCircle" for i in ids)):
            radius = (geometry[ids[1]].Location - geometry[ids[0]].Location).Length
            if key == "width" and _full_width_slot(sketch, geometry, ids):
                raise ValueError("This slot has no inner arc. Draw a new slot to change its width.")
            if key == "width" and value * .5 >= radius - 1e-7:
                raise ValueError("The slot needs a positive inner radius.")
            ring, first, last = (geometry[i] for i in ids[:3])
            ends = [V(p.x, p.y) for p in (first.Location, last.Location)]
            if key in ("sx", "sy", "ex", "ey"):
                setattr(ends[0 if key[0] == "s" else 1], key[1], value)
            spacing = value if key == "length" else (ends[1] - ends[0]).Length
            if spacing > radius * 2 + 1e-8 or spacing <= 1e-7:
                raise ValueError("Choose distinct ends within the path diameter.")
            half = value * .5 if key == "width" else first.Radius
            if slot_ends_overlap(ring.LastParameter - ring.FirstParameter, spacing, half):
                raise ValueError("The slot ends would overlap.")


def _typed(page, key, widget):
    if not widget.isModified():
        return
    expected = getattr(widget, "_fw_edit_target", None)
    widget.setModified(False)
    _clear_edit(widget)
    from .fwsketch import toolbase
    tool = _tool(page)
    sketch = getattr(page, "sketch", None) or getattr(tool, "sketch", None)
    if (tool is None or sketch is None or toolbase.active() is not tool
            or getattr(tool, "sketch", None) is not sketch):
        return
    if not document_ready(sketch):
        widget.setText("")
        page.show_note("Return to the sketch and finish any other edit before entering a value.", warning=True)
        return False
    if expected is not None and expected != _edit_target(page):
        widget.setText("")
        page.show_note("The sketch changed. Check the current entity before entering a value.", warning=True)
        return
    kind = page._param_kind
    slot_width = (kind == "slot" and key == "width" and tool.state != tool.FIRST
                  and hasattr(tool, "pending_width_target") and tool.pending_width_target() is not None)
    slot_length = (kind == "slot" and key in ("length", "clength") and tool.state != tool.FIRST
                   and hasattr(tool, "pending_length_target") and tool.pending_length_target() is not None)
    if not (slot_width or slot_length) and kind != "circle" and tool.state != tool.FIRST:
        # The fields now describe the preview. The last placement is a
        # different entity and must never receive this edit.
        page.show_note("Finish placing the %s before editing its parameters." % _NAMES.get(kind, kind),
                       warning=True)
        return False
    if kind in ("circle", "slot", "arc", "ellipse", "polygon", "rect", "point"):
        from . import unitbox
        angle = key in ("angle", "phi", "sweep")
        value = unitbox.parse(widget.text(), unit="deg") if angle else unitbox.sketch_length(widget, sketch)
        if value is None or not math.isfinite(value):
            widget._fw_edit_target = _edit_target(page)
            page.show_note("Enter an angle in degrees." if angle else "Enter a length, for example 12 mm.", warning=True)
            widget.setModified(True)
            widget.selectAll()
            return False
    else:
        try:
            value = _parse(widget.text())
        except ValueError:
            page.show_note("Enter a number.", warning=True)
            return False
        if not math.isfinite(value):
            page.show_note("Enter a finite number.", warning=True)
            return False
    if slot_width or slot_length:
        try:
            if value <= 2e-7:
                raise ValueError("Enter a positive slot size above the sketch tolerance.")
            page.show_note("")
            if slot_length:
                tool.accept_length(value)
                page._slot_length_prompt = True
                page.show_note("Pick or enter the slot width.")
            else:
                tool.accept_width(value)
        except ValueError as error:
            widget._fw_edit_target = _edit_target(page)
            widget.setModified(True)
            widget.selectAll()
            page.show_note(str(error), warning=True)
            return False
        return True
    if kind == "circle":
        from .fwsketch import circle
        if not math.isfinite(value) or (key in ("radius", "diameter") and value <= 1e-9):
            widget._fw_edit_target = _edit_target(page)
            page.show_note("Enter a positive circle size.", warning=True)
            widget.setModified(True)
            widget.selectAll()
            return False
        if getattr(tool, "state", None) in (circle.CircleTool.SECOND, circle.CircleTool.THIRD):
            # Never send a pending circle's parameters to the preceding one.
            if getattr(tool, "method", None) != circle.CENTER or tool.center is None:
                page.show_note("Finish picking the perimeter before editing its size.", warning=True)
                return False
            if key in ("cx", "cy"):
                x, y = tool.center
                # Entering the same coordinate in another unit is not a
                # new centre pick. Keep the exact point and its relations.
                previous = x if key == "cx" else y
                page.show_note("")
                if abs(value - previous) <= max(1e-12, 4 * math.ulp(previous)):
                    return
                tool.center = (value, y) if key == "cx" else (x, value)
                tool.points = [tool.center]
                tool.sug[0] = []
                return
            try:
                page.show_note("")
                tool._typed_radius(value if key == "radius" else value * .5)
            except Exception as error:
                page.show_note(str(error), warning=True)
                return False
            return
    ids = last_group(tool, sketch)
    if not ids:
        page.show_note("Pick the circle centre first." if kind == "circle" else
                       "Place the %s first." % _NAMES.get(kind, kind), warning=True)
        return False
    # Re-entering the same length in another unit must not replace
    # the next Redo step or run the solver on an unchanged placement.
    current = read(kind, sketch, ids)
    previous = current.get(key)
    if previous is not None:
        if kind == "arc" and key == "angle":
            previous = math.degrees(previous)
        difference = value - previous
        if (kind, key) in (("ellipse", "phi"), ("polygon", "angle")):
            difference = math.remainder(difference, 360.)
        if abs(difference) <= 1e-12:
            page.show_note("")
            return True
    lock = _placement_lock(kind, sketch, ids, key)
    if lock:
        page.show_note(lock, warning=True)
        return False
    doc = sketch.Document
    if doc.RedoCount:
        try:
            _validate_before_redo_loss(kind, sketch, ids, key, value)
        except (ValueError, KeyError, IndexError) as e:
            widget._fw_edit_target = _edit_target(page)
            widget.setModified(True)
            widget.selectAll()
            page.show_note(str(e) if isinstance(e, ValueError) else "Check the current placement.", warning=True)
            return False
    doc.openTransaction("Edit %s" % _NAMES.get(kind, kind))
    try:
        changed = write(kind, sketch, ids, key, value, values=current)
        if changed:
            doc.commitTransaction()
        else:
            doc.abortTransaction()
    except Exception as e:
        doc.abortTransaction()
        if kind in ("slot", "ellipse", "arc", "polygon", "rect") and isinstance(e, ValueError):
            widget._fw_edit_target = _edit_target(page)
            widget.setModified(True)
            widget.selectAll()
        if kind in ("circle", "slot", "arc", "ellipse", "polygon", "rect"):
            page.show_note(str(e), warning=True)
        App.Console.PrintWarning("FreeCAD: %s %s not changed (%s)\n" % (kind, key, e))
        return False
    # Each writer has already solved or verified its edit. Match the
    # creation tools and Line Properties: in manual mode the part waits
    # for a rebuild or sketch exit. Keep the sketch preview live below.
    if App.ParamGet(toolbase.SKETCHER_GROUP).GetBool("AutoRecompute", False):
        doc.recompute()
    try:
        tool.snapper.sketch_changed()
    except Exception as _fw_err:
        _fw_log("paramedit.py:400", _fw_err)
    page._param_edited = True
    if kind in ("point", "slot", "ellipse", "arc", "polygon", "rect"):
        name = _NAMES.get(kind, kind)
        page.show_note("" if changed else "The %s is held by its relations." % name, warning=not changed)
    if kind == "circle":
        page.show_note("" if changed else "The circle is held by its relations.", warning=not changed)
    if not changed:
        App.Console.PrintMessage("FreeCAD: the %s's %s is held by its relations\n" % (_NAMES.get(kind, kind), key))
    return changed


def refreshing(page):
    """Pause updates during typing and discard rejected input on placement changes."""
    if editing(page.fields):
        if not getattr(page, "_length_labels", None):
            return False
        # Allow one refresh of the untouched fields after switching units.
        from . import unitbox
        unit = unitbox.sketch_unit(getattr(page, "sketch", None))
        return _display_units(page, unit) != getattr(page, "_fw_display_units", None)
    for item in page.fields.values():
        field = item[0] if isinstance(item, tuple) else item
        if (field.isModified() and hasattr(field, "_fw_edit_target")
                and field._fw_edit_target != _edit_target(page)):
            field.setModified(False)
            _clear_edit(field)
            field.setText("")
            page.show_note("")
    return True


def editing(fields):
    """True while a box has the keyboard (the live values then wait)."""
    for f in fields.values():
        w = f[0] if isinstance(f, tuple) else f
        try:
            if w.hasFocus() and w.isModified():
                return True
        except RuntimeError as _fw_err:
            _fw_log("paramedit.py:414", _fw_err)
    return False


def display_geometry(page, sketch, ids):
    '''Share only the last placement between display polls. Edits read live geometry.'''
    if getattr(sketch, "GeometryCount", 0) < 128:
        return sketch.Geometry
    import time
    from .fwsketch import snap
    if not snap.geometry_cache_on() or not snap.watch_changes():
        page._fw_display = None
        return sketch.Geometry
    doc = sketch.Document
    key = (id(sketch), tuple(ids), snap._CHANGES[0], sketch.GeometryCount,
           sketch.ConstraintCount, doc.UndoCount, doc.RedoCount)
    now = time.monotonic()
    previous = getattr(page, "_fw_display", None)
    if previous and previous[0] == key and now - previous[1] < 1.0:
        return previous[2]
    geometry = sketch.Geometry
    subset = {i: geometry[i] for i in ids}
    page._fw_display = (key, now, subset)
    return subset


def placed_values(page, kind):
    """The last placed entity's Parameters (shown between placements, as SolidWorks does)."""
    tool = _tool(page)
    sketch = getattr(page, "sketch", None) or getattr(tool, "sketch", None)
    if tool is None or sketch is None:
        return {}
    ids = last_group(tool, sketch)
    return read(kind, sketch, ids, display_geometry(page, sketch, ids)) if ids else {}
