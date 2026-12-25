# SPDX-License-Identifier: LGPL-2.1-or-later
"""Point inference for sketch snapping: the best point near the pointer.

An existing vertex, the midpoint of a line or arc, a quadrant of a circle or arc, or the crossing
of two curves. Pure 2D geometry in sketch coordinates with no view access, so the tests can drive
it directly. Same rules as the FreeWorks Sketcher C++ (SnapInference) it replaces.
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

import Part

from .vec import add, sub, mul, dot, cross, length, dist, perp, xy, FLAT

H_AXIS, V_AXIS, ROOT = -1, -2, -1   # GeoEnum: HAxis, VAxis; the origin is RtPnt = -1 at start
GEO_UNDEF = -2000
NONE, START, END, MID = 0, 1, 2, 3  # PointPos

# Candidate kinds
VERTEX, MIDPOINT, QUADRANT, INTERSECTION, CURVE = "vertex", "midpoint", "quadrant", "intersection", "curve"
_RANK = {VERTEX: 0, MIDPOINT: 1, INTERSECTION: 2, QUADRANT: 3}

MAX_NEAR_CURVES = 24
TWO_PI = 2 * math.pi


class Candidate:
    __slots__ = ("kind", "position", "geo", "pos", "geo2", "distance")

    def __init__(self, kind=None, position=(0.0, 0.0), geo=GEO_UNDEF, pos=NONE, geo2=GEO_UNDEF):
        self.kind, self.position, self.geo, self.pos, self.geo2 = kind, position, geo, pos, geo2
        self.distance = 0.0

    def valid(self):
        return self.kind is not None

    def __repr__(self):
        return "Candidate(%s, (%.6g, %.6g), geo=%s, pos=%s, geo2=%s)" % (
            self.kind, self.position[0], self.position[1], self.geo, self.pos, self.geo2)


class Filter:
    __slots__ = ("vertices", "midpoints", "quadrants", "intersections")

    def __init__(self, vertices=True, midpoints=True, quadrants=True, intersections=True):
        self.vertices, self.midpoints, self.quadrants, self.intersections = \
            vertices, midpoints, quadrants, intersections


class Query:
    def __init__(self, cursor, radius, woken=(), include_axes=True, filter=None, gauge=FLAT):
        self.cursor = cursor
        self.radius = radius             # sketch units
        self.woken = list(woken)         # geo ids of the curves hovered recently
        self.include_axes = include_axes
        self.filter = filter or Filter()
        self.gauge = gauge              # distances as they look in the view


def is_axis(geo):
    return geo in (H_AXIS, V_AXIS)


class Shape:
    """Analytic form of the curve types the engine intersects: 'line' or 'circle'."""
    __slots__ = ("type", "p0", "p1", "infinite", "center", "radius", "full", "a0", "a1", "box", "strip")

    def __init__(self):
        self.type = None
        self.p0 = self.p1 = self.center = (0.0, 0.0)
        self.infinite = False
        self.radius = 0.0
        self.full = True
        self.a0, self.a1 = 0.0, TWO_PI
        self.box = 0            # other curves' bounding box, worked out on first use


def _is(geo, cls):
    return type(geo) is cls


_SHAPES = {}


def shape_of(geo_id, geometry):
    """The Shape of a geometry, read once per geometry object (callers only read it)."""
    if geometry is None or is_axis(geo_id):
        return _shape_of(geo_id, geometry)
    hit = _SHAPES.get(id(geometry))
    if hit is not None and hit[0] is geometry:
        return hit[1]
    if len(_SHAPES) > 8192:
        _SHAPES.clear()
    s = _shape_of(geo_id, geometry)
    _SHAPES[id(geometry)] = (geometry, s)
    return s


def _shape_of(geo_id, geometry):
    s = Shape()
    if is_axis(geo_id):
        s.type = "line"
        s.p0 = (0.0, 0.0)
        s.p1 = (1.0, 0.0) if geo_id == H_AXIS else (0.0, 1.0)
        s.infinite = True
        return s
    g = geometry
    if g is None:
        return s
    if _is(g, Part.LineSegment):
        s.type = "line"
        s.p0, s.p1 = xy(g.StartPoint), xy(g.EndPoint)
        if length(sub(s.p1, s.p0)) <= 0.0:
            s.type = None
    elif _is(g, Part.Circle):
        s.type = "circle"
        s.center, s.radius = xy(g.Center), g.Radius
    elif _is(g, Part.ArcOfCircle):
        s.type = "circle"
        s.center, s.radius = xy(g.Center), g.Radius
        s.full = False
        a, b = arc_ends_ccw(g)
        start, end = sub(a, s.center), sub(b, s.center)
        s.a0 = math.atan2(start[1], start[0])
        s.a1 = math.atan2(end[1], end[0])
        while s.a1 <= s.a0:
            s.a1 += TWO_PI
    if s.type == "circle" and not s.radius > 0.0:
        s.type = None
    return s


def arc_ends_ccw(arc):
    """Start and end of an arc as if it ran counter-clockwise (emulateCCW)."""
    a, b = xy(arc.StartPoint), xy(arc.EndPoint)
    if arc.Axis.z < 0:
        a, b = b, a
    return a, b


def _tol(scale):
    return 1e-9 * (1.0 + abs(scale))


def angle_in_arc(c, angle, angular_tolerance):
    if c.full:
        return True
    offset = math.fmod(angle - c.a0, TWO_PI)
    if offset < 0.0:
        offset += TWO_PI
    return offset <= (c.a1 - c.a0) + angular_tolerance or offset >= TWO_PI - angular_tolerance


def point_on_arc(c, p, tolerance):
    v = sub(p, c.center)
    return angle_in_arc(c, math.atan2(v[1], v[0]), tolerance / c.radius)


def _on_line(line, t, tolerance):
    return line.infinite or (-tolerance <= t <= 1.0 + tolerance)


def _lines(a, b, out):
    da, db = sub(a.p1, a.p0), sub(b.p1, b.p0)
    den = cross(da, db)
    if abs(den) <= 1e-12 * length(da) * length(db):
        return
    w = sub(b.p0, a.p0)
    t = cross(w, db) / den
    u = cross(w, da) / den
    if _on_line(a, t, 1e-9) and _on_line(b, u, 1e-9):
        out.append(add(a.p0, mul(da, t)))


def _line_circle(line, c, out):
    d = sub(line.p1, line.p0)
    n = length(d)
    u = mul(d, 1.0 / n)
    tol = _tol(max(c.radius, length(c.center), length(line.p0), length(line.p1)))
    foot = add(line.p0, mul(u, dot(sub(c.center, line.p0), u)))
    distance = dist(foot, c.center)
    if distance > c.radius + tol:
        return
    if distance >= c.radius - tol:
        points = [foot]
    else:
        h = math.sqrt(c.radius * c.radius - distance * distance)
        points = [sub(foot, mul(u, h)), add(foot, mul(u, h))]
    for p in points:
        t = dot(sub(p, line.p0), u) / n
        if _on_line(line, t, tol / n) and point_on_arc(c, p, tol):
            out.append(p)


def _circles(a, b, out):
    d = sub(b.center, a.center)
    distance = length(d)
    tol = _tol(max(a.radius, b.radius, length(a.center), length(b.center)))
    if distance <= tol:
        return
    if distance > a.radius + b.radius + tol or distance < abs(a.radius - b.radius) - tol:
        return
    along = (a.radius ** 2 - b.radius ** 2 + distance ** 2) / (2 * distance)
    h2 = a.radius ** 2 - along ** 2
    h = math.sqrt(h2) if h2 > 0.0 else 0.0
    base = add(a.center, mul(d, along / distance))
    normal = (-d[1] / distance, d[0] / distance)
    points = [base] if h <= tol else [add(base, mul(normal, h)), sub(base, mul(normal, h))]
    for p in points:
        if point_on_arc(a, p, tol) and point_on_arc(b, p, tol):
            out.append(p)


def _rank(kind):
    return _RANK.get(kind, 4)


def vertex_positions(g):
    if _is(g, Part.Point):
        return [START]
    if _is(g, Part.LineSegment) or _is(g, Part.BSplineCurve):
        return [START, END]
    if _is(g, Part.Circle) or _is(g, Part.Ellipse):
        return [MID]
    if isinstance(g, (Part.ArcOfCircle, Part.ArcOfEllipse, Part.ArcOfHyperbola, Part.ArcOfParabola)):
        return [START, END, MID]
    return []


def point_of(g, pos):
    """SketchObject::getPoint for one geometry."""
    if _is(g, Part.Point):
        return (g.X, g.Y)
    if pos == MID:
        c = g.Center if hasattr(g, "Center") else g.Location
        return xy(c)
    if isinstance(g, Part.ArcOfCircle) or isinstance(g, (Part.ArcOfEllipse, Part.ArcOfHyperbola, Part.ArcOfParabola)):
        # the Sketcher swaps the ends of a circular or elliptical arc whose axis points down
        a, b = arc_ends_ccw(g) if isinstance(g, (Part.ArcOfCircle, Part.ArcOfEllipse)) \
            else (xy(g.StartPoint), xy(g.EndPoint))
        return a if pos == START else b
    return xy(g.StartPoint) if pos == START else xy(g.EndPoint)


def is_vertical_quadrant(q, center):
    return abs(q[0] - center[0]) < abs(q[1] - center[1])


def closest_point(geo_id, geometry, p):
    """Point of a supported curve closest to p, or None."""
    s = shape_of(geo_id, geometry)
    if s.type == "line":
        d = sub(s.p1, s.p0)
        dd = dot(d, d)
        if not dd > 0.0:
            return s.p0
        t = dot(sub(p, s.p0), d) / dd
        if not s.infinite:
            t = min(max(t, 0.0), 1.0)
        return add(s.p0, mul(d, t))
    if s.type == "circle":
        v = sub(p, s.center)
        if point_on_arc(s, p, 0.0):
            n = length(v)
            return add(s.center, mul(v, s.radius / n) if n > 0.0 else (s.radius, 0.0))
        start = add(s.center, (math.cos(s.a0) * s.radius, math.sin(s.a0) * s.radius))
        end = add(s.center, (math.cos(s.a1) * s.radius, math.sin(s.a1) * s.radius))
        return start if dist(p, start) <= dist(p, end) else end
    if s.type is None and geometry is not None and not is_axis(geo_id):
        return _projected(geometry, p)
    return None


def nearest_seen(geo_id, geometry, p, gauge):
    """The point of the curve that looks nearest to p in the view (closest_point when the view is square)."""
    best = closest_point(geo_id, geometry, p)
    if gauge.flat or best is None:
        return best
    s = shape_of(geo_id, geometry)
    if s.type == "line":
        d = sub(s.p1, s.p0)
        if not dot(d, d) > 0.0:
            return best
        t = gauge.along(d, sub(p, s.p0))
        return add(s.p0, mul(d, t if s.infinite else min(max(t, 0.0), 1.0)))
    gap = gauge.gap(best, p)
    at = best
    for _k in range(6):         # along the tangent to where it looks nearest, and back onto the curve
        if s.type == "circle":
            d = perp(sub(at, s.center))
        else:
            try:
                import FreeCAD as App
                v = geometry.tangent(geometry.parameter(App.Vector(at[0], at[1], 0)))[0]
                d = (v.x, v.y)
            except Exception:
                break
        if not dot(d, d) > 0.0:
            break
        at = closest_point(geo_id, geometry, add(at, mul(d, gauge.along(d, sub(p, at)))))
        now = gauge.gap(at, p) if at is not None else gap
        if at is None or now >= gap - 1e-9 * (1.0 + gap):
            break
        best, gap = at, now
    return best


def _projected(g, p):
    """The point of any other curve (ellipse, elliptical arc, spline, parabola, hyperbola) nearest
    to p: SolidWorks snaps to these and puts the point on them as it does on lines and arcs."""
    if _is(g, Part.Point):
        return None
    try:
        import FreeCAD as App
        cursor = App.Vector(p[0], p[1], 0)
        q = g.value(g.parameter(cursor))
        if type(g) in (Part.ArcOfEllipse, Part.BSplineCurve, Part.ArcOfHyperbola, Part.ArcOfParabola):
            # A projected stationary point need not be the closest point
            # on a bounded curve. Include both ends of the sketch entity.
            q = min(q, g.StartPoint, g.EndPoint, key=cursor.distanceToPoint)
        return (q.x, q.y)
    except Exception:
        return None


def beyond(geo_id, geometry, p, r):
    """True when the curve is surely farther than r from p (a box test before the exact one)."""
    s = shape_of(geo_id, geometry)
    if s.type == "line" and not s.infinite:
        (x0, y0), (x1, y1) = s.p0, s.p1
        return p[0] < min(x0, x1) - r or p[0] > max(x0, x1) + r or p[1] < min(y0, y1) - r or p[1] > max(y0, y1) + r
    if s.type == "circle":
        dx, dy = p[0] - s.center[0], p[1] - s.center[1]
        reach = s.radius + r
        return dx * dx + dy * dy > reach * reach
    if s.type is None and geometry is not None and not is_axis(geo_id):
        b = getattr(s, "box", 0)
        if b == 0:
            b = s.box = _box(geo_id, geometry)
        return b is not None and (p[0] < b[0] - r or p[0] > b[2] + r or p[1] < b[1] - r or p[1] > b[3] + r)
    return False


def distance_to_curve(geo_id, geometry, p):
    c = closest_point(geo_id, geometry, p)
    return -1.0 if c is None else dist(c, p)


def intersections(a, b):
    """Crossings of two (geo_id, geometry) entries."""
    out = []
    sa, sb = shape_of(*a), shape_of(*b)
    if sa.type == "line" and sb.type == "line":
        _lines(sa, sb, out)
    elif sa.type == "line" and sb.type == "circle":
        _line_circle(sa, sb, out)
    elif sa.type == "circle" and sb.type == "line":
        _line_circle(sb, sa, out)
    elif sa.type == "circle" and sb.type == "circle":
        _circles(sa, sb, out)
    elif (sa.type is None or sb.type is None) and all(
            is_axis(e[0]) or (e[1] is not None and not _is(e[1], Part.Point)) for e in (a, b)):
        _general(a, b, out)
    return out


def _general(a, b, out):
    """Crossings where one curve is an ellipse, spline or conic (OpenCascade finds them)."""
    try:
        if is_axis(a[0]) or is_axis(b[0]):
            ax, other = (a, b) if is_axis(a[0]) else (b, a)
            d = (1, 0) if ax[0] == H_AXIS else (0, 1)
            out.extend(intersect_line((0, 0), d, other))
            return
        pts = a[1].intersectCC(b[1])
        for q in pts:
            out.append((q.X, q.Y) if hasattr(q, "X") else (q.x, q.y))
    except Exception as _fw_err:
        _fw_log("fwsketch/inference.py:352", _fw_err)


def intersect_line(origin, direction, entry):
    """Crossings of the infinite line through origin along direction with a curve entry."""
    out = []
    if not length(direction) > 0.0:
        return out
    line = Shape()
    line.type, line.p0, line.p1, line.infinite = "line", origin, add(origin, direction), True
    other = shape_of(*entry)
    if other.type == "line":
        _lines(line, other, out)
    elif other.type == "circle":
        _line_circle(line, other, out)
    elif entry[1] is not None and not _is(entry[1], Part.Point):
        # Keep the sketch curve trimmed, extending only the guide. Use
        # a unit step so short direction vectors still define a line.
        try:
            import FreeCAD as App
            # An infinite OCC line can lose later spline crossings.
            # Span the curve's bounds with a finite segment instead.
            unit = mul(direction, 1.0 / length(direction))
            x0, y0, x1, y1 = _box(*entry)
            center = ((x0 + x1) * .5, (y0 + y1) * .5)
            foot = add(origin, mul(unit, dot(sub(center, origin), unit)))
            span = mul(unit, max(1.0, math.hypot(x1 - x0, y1 - y0)))
            guide = Part.LineSegment(App.Vector(*sub(foot, span)), App.Vector(*add(foot, span)))
            for p in entry[1].intersectCC(guide):
                out.append((p.X, p.Y) if hasattr(p, "X") else (p.x, p.y))
        except Exception as error:
            _fw_log("fwsketch/inference.py:guide intersection", error)
    return out


def virtual_points(entry, filt=None):
    filt = filt or Filter()
    geo_id = entry[0]
    points = []
    if is_axis(geo_id):
        return points
    s = shape_of(*entry)
    if s.type == "line":
        if filt.midpoints:
            points.append(Candidate(MIDPOINT, mul(add(s.p0, s.p1), 0.5), geo_id))
    elif s.type == "circle":
        on = lambda a: add(s.center, (math.cos(a) * s.radius, math.sin(a) * s.radius))
        tol = 1e-9 * (1.0 + s.radius + length(s.center))
        is_end = lambda p: (not s.full) and (dist(p, on(s.a0)) <= tol or dist(p, on(s.a1)) <= tol)
        quadrants = []
        if filt.quadrants:
            r = s.radius
            for quarter, off in enumerate(((r, 0.0), (0.0, r), (-r, 0.0), (0.0, -r))):
                if not angle_in_arc(s, quarter * math.pi / 2, 1e-12):
                    continue
                q = add(s.center, off)
                if not is_end(q):
                    quadrants.append(q)
                    points.append(Candidate(QUADRANT, q, geo_id))
        if filt.midpoints and not s.full:
            m = on((s.a0 + s.a1) / 2)
            if not any(dist(q, m) <= tol for q in quadrants):
                points.append(Candidate(MIDPOINT, m, geo_id))
    elif filt.quadrants and _is(entry[1], Part.ArcOfEllipse):
        # An elliptical arc uses the parent ellipse's parameter axes. Keep
        # only interior quadrants, leaving both ends to endpoint snapping.
        g = entry[1]
        step = math.pi / 2
        start, stop = g.FirstParameter, g.LastParameter
        for k in range(math.floor(start / step) + 1, math.ceil(stop / step)):
            t = k * step
            if start + 1e-12 < t < stop - 1e-12:
                points.append(Candidate(QUADRANT, xy(g.value(t)), geo_id))
    elif filt.quadrants and _is(entry[1], Part.Ellipse):
        # an ellipse's major and minor axis ends: SolidWorks shows them as points to snap to
        g = entry[1]
        c, u = xy(g.Center), xy(g.XAxis)
        n = length(u)
        if n > 0.0:
            u = mul(u, 1.0 / n)
            v = (-u[1], u[0])
            for vec, r in ((u, g.MajorRadius), (v, g.MinorRadius)):
                for sign in (1.0, -1.0):
                    points.append(Candidate(QUADRANT, add(c, mul(vec, sign * r)), geo_id))
    return points


NEARBY_MIN = 16          # amortize the index over successive pointer moves
_GRID = [None]           # (entries list, cell, {cell: [index]}, [index always looked at], by_id, long lines, large circles, large ellipses, crossings, large splines)


def _box(geo_id, g):
    """(x0, y0, x1, y1) holding the curve and all its points (an arc's centre too), or None."""
    s = shape_of(geo_id, g)
    if s.type == "line" and not s.infinite:
        (x0, y0), (x1, y1) = s.p0, s.p1
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)
    if s.type == "circle":
        (cx, cy), r = s.center, s.radius
        return cx - r, cy - r, cx + r, cy + r
    if _is(g, Part.Point):
        return g.X, g.Y, g.X, g.Y
    if _is(g, Part.BSplineCurve):
        if s.box:
            return s.box
        try:
            # With positive weights the entire spline is in its poles'
            # convex hull. Bound it along the axes and across its chord.
            if not g.isRational() or all(w > 0 for w in g.getWeights()):
                poles = [(v.x, v.y) for v in g.getPoles()]
                xs, ys = zip(*poles)
                box = min(xs), min(ys), max(xs), max(ys)
                pad = 1e-12 * max(1., *(abs(v) for v in box))
                dx, dy = xs[-1]-xs[0], ys[-1]-ys[0]
                size = math.hypot(dx, dy)
                if size > pad:
                    nx, ny = -dy/size, dx/size
                    distances = [x*nx+y*ny for x,y in poles]
                    s.strip = nx, ny, min(distances)-pad, max(distances)+pad
                s.box = box[0]-pad, box[1]-pad, box[2]+pad, box[3]+pad
                return s.box
        except (AttributeError, RuntimeError, ValueError, TypeError):
            pass
    try:
        if hasattr(g, "MajorRadius") and not isinstance(g, Part.ArcOfHyperbola):   # a hyperbola runs outside it
            c, r = g.Center, g.MajorRadius
            return c.x - r, c.y - r, c.x + r, c.y + r
        b = g.toShape().BoundBox
        if isinstance(g, (Part.ArcOfHyperbola, Part.ArcOfParabola)):
            # The trimmed edge need not contain its selectable reference point.
            x, y = point_of(g, MID)
            return min(x, b.XMin), min(y, b.YMin), max(x, b.XMax), max(y, b.YMax)
        return b.XMin, b.YMin, b.XMax, b.YMax
    except Exception:
        return None


def _grid(entries):
    hit = _GRID[0]
    if hit is not None and hit[0] is entries:
        return hit
    boxes, always = [], []
    for i, (geo_id, g) in enumerate(entries):
        b = None if g is None or is_axis(geo_id) else _box(geo_id, g)
        if b is None:
            always.append(i)
        boxes.append(b)
    known = [b for b in boxes if b is not None]
    if not known:
        hit = (entries, 1.0, {}, always, dict(entries), [], [], [], {}, [])
        _GRID[0] = hit
        return hit
    w = max(max(b[2] for b in known) - min(b[0] for b in known), max(b[3] for b in known) - min(b[1] for b in known))
    cell = max(w / 128.0, 1e-9)
    cells = {}
    lines, circles, ellipses, splines = [], [], [], []
    for i, b in enumerate(boxes):
        if b is None:
            continue
        i0, j0, i1, j1 = (int(math.floor(b[0] / cell)), int(math.floor(b[1] / cell)),
                          int(math.floor(b[2] / cell)), int(math.floor(b[3] / cell)))
        if (i1 - i0 + 1) * (j1 - j0 + 1) > 256:
            # Avoid filling thousands of cells. Keep a cheap distance bound
            # for long lines and circular curves in the sketch plane.
            geo_id, g = entries[i]
            s = shape_of(geo_id, g)
            pad = 1e-12 * max(1.0, *(abs(v) for v in b))
            if s.type == "line" and not s.infinite:
                x, y = s.p0
                dx, dy = s.p1[0] - x, s.p1[1] - y
                size = math.hypot(dx, dy)
                if size > 0:
                    lines.append((i, x, y, dy / size, dx / size, pad))
                    continue
            elif s.type == "circle" and (s.full or (g.Axis.x == 0 and g.Axis.y == 0)):
                circles.append((i, *s.center, s.radius, pad))
                continue
            elif _is(g, Part.BSplineCurve) and s.box:
                splines.append((i, *b, getattr(s, "strip", None)))
                continue
            elif isinstance(g, (Part.Ellipse, Part.ArcOfEllipse)):
                axis = g.Axis
                if axis.x == 0 and axis.y == 0 and g.MinorRadius > 0:
                    c = g.Location if hasattr(g, "Location") else g.Center
                    u = g.XAxis
                    ellipses.append((i, c.x, c.y, u.x, u.y, g.MinorRadius / g.MajorRadius, g.MinorRadius, pad))
                    continue
            always.append(i)
            continue
        for ci in range(i0, i1 + 1):
            for cj in range(j0, j1 + 1):
                cells.setdefault((ci, cj), []).append(i)
    hit = (entries, cell, cells, always, dict(entries), lines, circles, ellipses, {}, splines)
    _GRID[0] = hit
    return hit


def nearby(entries, p, r):
    """Potential curve and vertex hits within r of p, in their own order: a grid index over the
    sketch, built once per entries list, so a pointer move in a sketch of thousands of entities
    looks at the few near it."""
    if len(entries) < NEARBY_MIN or not r > 0.0:
        return entries
    _e, cell, cells, always, _by_id, lines, circles, ellipses, _crossings, splines = _grid(entries)
    if (2.0 * r / cell + 1) ** 2 > 4096:
        return entries
    i0, j0 = int(math.floor((p[0] - r) / cell)), int(math.floor((p[1] - r) / cell))
    i1, j1 = int(math.floor((p[0] + r) / cell)), int(math.floor((p[1] + r) / cell))
    found = set(always)
    x, y = p[0], p[1]
    for i, x0, y0, nx, ny, pad in lines:
        if abs((x - x0) * nx - (y - y0) * ny) <= r + pad:
            found.add(i)
    for i, cx, cy, radius, pad in circles:
        d = math.hypot(x - cx, y - cy)
        # Centres are selectable vertices even far from the perimeter.
        if d <= r + pad or abs(d - radius) <= r + pad:
            found.add(i)
    for i, left, bottom, right, top, strip in splines:
        if left-r <= x <= right+r and bottom-r <= y <= top+r:
            if strip is not None:
                nx, ny, lo, hi = strip
                if not lo-r <= x*nx+y*ny <= hi+r:
                    continue
            found.add(i)
    for i, cx, cy, ux, uy, ratio, minor, pad in ellipses:
        # Compress the major direction until the ellipse is a circle.
        # This cannot increase distances, so a miss here is a true miss.
        # Keep the selectable center as well as the complete parent curve.
        dx, dy = x - cx, y - cy
        reach = r + pad
        if ((abs(dx) <= reach and abs(dy) <= reach) or
                abs(math.hypot((dx*ux + dy*uy)*ratio, dy*ux - dx*uy) - minor) <= reach):
            found.add(i)
    for ci in range(i0, i1 + 1):
        for cj in range(j0, j1 + 1):
            found.update(cells.get((ci, cj), ()))
    return [entries[i] for i in sorted(found)]


def _strip_overlap(strip, other, margin):
    """Test the other spline's pole bounds along this spline's normal."""
    if not _is(other[1], Part.BSplineCurve):
        return True
    shape = shape_of(*other)
    second = getattr(shape, "strip", None)
    if not second or not shape.box:
        return True
    nx, ny, low, high = strip
    ux, uy, a, b = second
    if nx * ux + ny * uy < 0:
        ux, uy, a, b = -ux, -uy, -b, -a
    # n dot point = u dot point + (n - u) dot point. Bound the
    # second term using the axis-aligned box even for unequal slopes.
    x0, y0, x1, y1 = shape.box
    dx, dy = nx - ux, ny - uy
    left = a + min(dx*x0, dx*x1) + min(dy*y0, dy*y1)
    right = b + max(dx*x0, dx*x1) + max(dy*y0, dy*y1)
    return left <= high + margin and right >= low - margin


def crossing_candidates(entries, entry):
    """Conservatively query the full hovered curve, not the pointer radius."""
    if len(entries) < NEARBY_MIN:
        return entries
    try:
        bounds = _box(*entry)
        if bounds is None:
            return entries
        left, bottom, right, top = bounds
        center = ((left + right) * .5, (bottom + top) * .5)
        radius = math.hypot(right - left, top - bottom) * .5
        # The grid spans the sketch in 128 cells. Cover analytic intersection
        # tolerances even when the other curve is much longer than this one.
        extent = 128. * _grid(entries)[1]
        margin = max(1e-6, 4. * _tol(max(map(abs, bounds)) + extent))
        nearby_entries = nearby(entries, center, radius + margin)
        if _is(entry[1], Part.BSplineCurve):
            strip = getattr(shape_of(*entry), "strip", None)
            if strip:
                return [other for other in nearby_entries if _strip_overlap(strip, other, margin)]
        return nearby_entries
    except (AttributeError, RuntimeError, TypeError, ValueError, OverflowError):
        return entries


def _near_crossings(entries, a, b):
    # Only the kernel-based pairs need caching. Tie their lifetime to the
    # exact same geometry snapshot as the grid, including empty results.
    hit = _GRID[0]
    if (len(entries) < NEARBY_MIN or hit is None or hit[0] is not entries or
            (shape_of(*a).type is not None and shape_of(*b).type is not None)):
        return intersections(a, b)
    cache = hit[8]
    key = a[0], id(a[1]), b[0], id(b[1])
    if key not in cache:
        if len(cache) >= 512:
            cache.clear()
        cache[key] = tuple(intersections(a, b))
    return cache[key]


def find_point_candidate(entries, query, *, vertex_allowed=None, near_curves=None, candidates=None):
    """entries: list of (geo_id, geometry). Best point within query.radius, or an invalid candidate.
    Nearest first; at equal distance Vertex > Midpoint > Intersection > Quadrant. An end point
    within query.radius of the nearest midpoint, quadrant or intersection wins over it."""
    best = [Candidate()]
    vertex = [Candidate()]      # the nearest end point in reach (fix65)
    on_axis = [Candidate()]     # the nearest crossing with a hidden origin axis
    if not query.radius > 0.0:
        return best[0]
    tie = 1e-6 * query.radius

    gauge = query.gauge
    around = query.radius * gauge.reach

    def consider(c):
        c.distance = gauge.gap(c.position, query.cursor)
        if c.distance > query.radius:
            return
        if c.kind == VERTEX and (not vertex[0].valid() or c.distance < vertex[0].distance - tie):
            vertex[0] = c
        if c.kind == INTERSECTION and (is_axis(c.geo) or is_axis(c.geo2)):
            if not on_axis[0].valid() or c.distance < on_axis[0].distance - tie:
                on_axis[0] = c
            return
        b = best[0]
        if (not b.valid() or c.distance < b.distance - tie
                or (abs(c.distance - b.distance) <= tie and _rank(c.kind) < _rank(b.kind))):
            best[0] = c

    f = query.filter
    every = entries
    # Virtual points use woken IDs, and a supplied intersection list has
    # already been projected. Only the other cases need a local search.
    if f.vertices or (f.intersections and near_curves is None):
        entries = nearby(entries, query.cursor, around) if candidates is None else candidates
    if f.vertices:
        if query.include_axes and (vertex_allowed is None or vertex_allowed(ROOT, None, START)):
            consider(Candidate(VERTEX, (0.0, 0.0), ROOT, START))
        for geo_id, g in entries:
            if g is None or is_axis(geo_id):
                continue
            for pos in vertex_positions(g):
                # Apply tool and snap switches before ranking. A disabled
                # vertex must not displace an enabled point or midpoint.
                if vertex_allowed is not None and not vertex_allowed(geo_id, g, pos):
                    continue
                consider(Candidate(VERTEX, point_of(g, pos), geo_id, pos))
    if query.woken and (f.midpoints or f.quadrants):
        # Use the same geometry snapshot as the spatial index.
        by_id = _grid(every)[4] if len(every) >= NEARBY_MIN else dict(every)
        for geo_id in query.woken:
            if geo_id in by_id:
                for c in virtual_points((geo_id, by_id[geo_id]), f):
                    consider(c)
    if f.intersections:
        near = []
        if query.include_axes:
            for axis in (H_AXIS, V_AXIS):
                if gauge.beside((1.0, 0.0) if axis == H_AXIS else (0.0, 1.0), query.cursor) <= query.radius:
                    near.append((axis, None))
        if near_curves is not None:
            near.extend(near_curves[:MAX_NEAR_CURVES-len(near)])
        else:
            for e in entries:
                if len(near) >= MAX_NEAR_CURVES:
                    break
                if is_axis(e[0]) or beyond(e[0], e[1], query.cursor, around):
                    continue
                c = nearest_seen(e[0], e[1], query.cursor, gauge)
                d = -1.0 if c is None else gauge.gap(c, query.cursor)
                if 0.0 <= d <= query.radius:
                    near.append(e)
        for i in range(len(near)):
            for j in range(i + 1, len(near)):
                for p in _near_crossings(every, near[i], near[j]):
                    consider(Candidate(INTERSECTION, p, near[i][0], NONE, near[j][0]))
    if not best[0].valid():
        # the sketch shows no axis lines: level with (or plumb over) the origin on a curve is only an
        # inference, so any real point in reach (a midpoint, a quadrant, a crossing) comes first
        return on_axis[0]
    b, v = best[0], vertex[0]
    if b.valid() and b.kind != VERTEX and v.valid() and gauge.gap(v.position, b.position) <= query.radius:
        # SolidWorks: where an end point's marker overlaps a midpoint, quadrant or intersection
        # (a short entity, or the view zoomed out on small geometry) the end point is taken
        return v
    return b


def find_curve_candidate(entries, query, *, near_curves=None, candidates=None):
    best = Candidate()
    if not query.radius > 0.0:
        return best
    gauge = query.gauge
    around = query.radius * gauge.reach
    if candidates is None:
        candidates = nearby(entries, query.cursor, around)
    for geo_id, g in candidates:
        if g is None or is_axis(geo_id) or beyond(geo_id, g, query.cursor, around):
            continue
        c = nearest_seen(geo_id, g, query.cursor, gauge)
        if c is None:
            continue
        d = gauge.gap(c, query.cursor)
        if near_curves is not None and len(near_curves) < MAX_NEAR_CURVES and d <= query.radius:
            near_curves.append((geo_id, g))
        if d <= query.radius and (not best.valid() or d < best.distance):
            best = Candidate(CURVE, c, geo_id)
            best.distance = d
    return best
