# SPDX-License-Identifier: LGPL-2.1-or-later
"""chainpattern-050: SolidWorks' Chain Pattern (Insert > Pattern/Mirror > Chain Pattern), which FreeWorks did not have.

SolidWorks' Chain Pattern copies a seed (a chain link, a cable carrier link, a belt tooth) along an open or
closed path, the way a chain runs round its sprockets. Unlike a Curve Driven Pattern it can place each link by
its two pins, so the links stay on the path where it bends: the distance between the pins is a straight line
(a chord), not a length along the curve. FreeWorks had the Curve Driven Pattern only, so a chain round two
sprockets could not be made: its links slid off the path at every bend.

With this on, Insert > Pattern/Mirror > Chain Pattern opens a page with:
- Chain Path: the path (sketch or edges, open or closed), Reverse direction, the chain method and, for the
  linkage methods, Path link 1 and Path link 2 (two points of the seed on the path: a vertex, a sketch point
  or a round edge's centre), and Path plane (a flat face or plane; else the path's own plane);
- Distance: the seed moves along the path, its Path link (else the seed's centre) kept on the path; Spacing
  is the length along the path from one instance to the next; Alignment method Tangent to curve turns each
  copy with the path, Align to seed keeps it as the seed is;
- Distance linkage: each instance's Path link 1 is Spacing further along the path, and Path link 2 is put
  back on the path at the seed's pin distance (a chord), the link turned in the path plane to fit;
- Connected linkage: each link's Path link 1 sits on the last link's Path link 2, a chain of links that
  touch, pin to pin;
- Fill path: as many instances as the path holds (a closed path round once, an open path to its end); off,
  Number of instances (the seed counts as one);
- Features and Faces, Bodies, Instances to Skip (the pink dots), and Options (Geometry pattern, Propagate
  visual properties) as on the other FreeWorks patterns (patterns.py does the copying).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/ChainPattern (bool; read at start-up, when the
command and its Insert menu row are added). Parts that already hold a Chain Pattern still open and rebuild with
the switch off: the feature is always known, only the command is left out.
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

V = App.Vector
PARAM = "ChainPattern"
COMMAND = "SWStyle_ChainPattern"
KEY = "ChainPattern"
ICON = "FEATURES_CURVE_DRIVEN_PATTERN"            # no Chain Pattern picture in the pack: the Curve Driven one
TIP = "Copies a seed along an open or closed path, link by link, like a chain round its sprockets."
DISTANCE, LINKAGE, CONNECTED = "Distance", "Distance linkage", "Connected linkage"
METHODS = [DISTANCE, LINKAGE, CONNECTED]
TANGENT, SEED = "Tangent to curve", "Align to seed"
SAMPLES = 400
MAX_INSTANCES = 2000
EPS = 1e-6


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ---------------------------------------------------------------- the path
class Path:
    """A path walked by its length: at(s) -> (point, unit tangent), s from 0 to length (wrapped when closed)."""

    def __init__(self, length, closed, at):
        self.length, self.closed, self._at = float(length), bool(closed), at

    def wrap(self, s):
        if self.closed:
            return s % self.length
        return s if -EPS <= s <= self.length + EPS else None

    def at(self, s):
        s = self.wrap(s)
        if s is None:
            return None
        return self._at(min(max(s, 0.0), self.length))

    def point(self, s):
        got = self.at(s)
        return got[0] if got is not None else None

    def nearest(self, p):
        """The length along the path of the path point nearest p."""
        n = SAMPLES
        best, best_d = 0.0, None
        for i in range(n + 1):
            s = self.length * i / n
            d = (self.point(s) - p).Length
            if best_d is None or d < best_d:
                best, best_d = s, d
        lo, hi = best - self.length / n, best + self.length / n
        if not self.closed:
            lo, hi = max(lo, 0.0), min(hi, self.length)
        for _ in range(60):                     # golden section on the bracket
            a, b = lo + (hi - lo) * 0.382, lo + (hi - lo) * 0.618
            if (self.point(a) - p).Length < (self.point(b) - p).Length:
                hi = b
            else:
                lo = a
        s = (lo + hi) / 2
        return s % self.length if self.closed else s

    def chord(self, s, d, way=1.0, reach=None):
        """The length along the path, from s in direction way, where the straight distance from the point at s
        first reaches d; None when the path ends first (or, closed, after once round)."""
        p = self.point(s)
        if p is None or d <= EPS:
            return None
        reach = self.length if reach is None else reach
        if not self.closed:                     # up to the open path's end, and no further
            reach = min(reach, max(self.length - s if way > 0 else s, 0.0))
        step = max(min(d / 16.0, self.length / SAMPLES), self.length * 1e-7)
        t, last = 0.0, 0.0
        while t < reach:
            t = min(t + step, reach)
            q = self.point(s + way * t)
            if q is None:
                return None
            if (q - p).Length >= d - 1e-9:
                lo, hi = last, t
                for _ in range(60):
                    mid = (lo + hi) / 2
                    if (self.point(s + way * mid) - p).Length >= d:
                        hi = mid
                    else:
                        lo = mid
                return s + way * hi
            last = t
        return None


def path_of(wire):
    """A Path along a FreeCAD wire (several edges are approximated as one curve, as the Curve Driven Pattern
    does)."""
    import Part
    edge = Part.Edge(wire.approximate(1e-4, 1e-4, 200, 3)) if len(wire.Edges) > 1 else wire.Edges[0]
    length = edge.Length

    def at(s):
        try:
            u = edge.getParameterByLength(min(max(s, 0.0), length * (1 - 1e-9)))
        except Exception:
            u = edge.FirstParameter if s < length / 2 else edge.LastParameter
        return V(edge.valueAt(u)), V(edge.tangentAt(u)).normalize()

    return Path(length, wire.isClosed(), at)


# ---------------------------------------------------------------- the moves
def _turn(normal, u, v):
    """The rotation about normal that takes the direction u to v (both seen in the plane square to normal)."""
    u = u - normal * u.dot(normal)
    v = v - normal * v.dot(normal)
    if u.Length < EPS or v.Length < EPS:
        return App.Rotation()
    cross = V(u.y * v.z - u.z * v.y, u.z * v.x - u.x * v.z, u.x * v.y - u.y * v.x)
    angle = math.degrees(math.atan2(normal.dot(cross), u.dot(v)))
    return App.Rotation(normal, angle)


def _move(from_point, to_point, rotation):
    """The placement that turns about from_point by rotation and takes it to to_point."""
    return App.Placement(to_point, rotation).multiply(App.Placement(from_point * -1, App.Rotation()))


def _ahead(path, a, b):
    """+1 when the length b lies ahead of a along the path (the shorter way round on a closed path), else -1."""
    d = b - a
    if path.closed:
        d = (d + path.length / 2) % path.length - path.length / 2
    return 1.0 if d >= 0 else -1.0


def _room(path, s0, way):
    """Length left along the path from s0 going way (a closed path: once round)."""
    if path.closed:
        return path.length
    return path.length - s0 if way > 0 else s0


def _count(path, s0, way, spacing, fill, count):
    if not fill:
        return max(int(count), 1)
    if spacing <= EPS:
        raise RuntimeError("Spacing must be more than 0")
    room = _room(path, s0, way)
    n = int(math.floor(room / spacing + 1e-9))
    return max(min(n if path.closed else n + 1, MAX_INSTANCES), 1)


def distance_moves(path, normal, anchor, count, spacing, fill=False, reverse=False, tangent=True):
    """Distance: [placement] of each instance after the seed. anchor: the seed's Path link (or centre)."""
    way = -1.0 if reverse else 1.0
    s0 = path.nearest(anchor)
    n = _count(path, s0, way, spacing, fill, count)
    p0, t0 = path.at(s0)
    out = []
    for k in range(1, n):
        got = path.at(s0 + way * k * spacing)
        if got is None:
            break
        p, t = got
        out.append(_move(p0, p, _turn(normal, t0, t) if tangent else App.Rotation()))
    return out


def linkage_moves(path, normal, link1, link2, count, spacing=0.0, fill=False, reverse=False, connected=False):
    """Distance linkage / Connected linkage: [placement] of each link after the seed, each placed by its two pins
    on the path (the pins the seed's Path link 1 and Path link 2 are)."""
    seed_way = link2 - link1
    pin = (seed_way - normal * seed_way.dot(normal)).Length
    if pin <= EPS:
        raise RuntimeError("Path link 1 and Path link 2 must be apart (in the path plane)")
    s1 = path.nearest(link1)
    s2 = path.nearest(link2)
    along = _ahead(path, s1, s2)                       # the seed's own run: link 2 ahead of link 1, or behind
    step = -1.0 if reverse else 1.0                    # which way the chain grows
    p1 = path.point(s1)
    out = []
    if connected:
        # each new link shares a pin with the last one: growing the seed's way, its link 1 sits on the last link 2
        travelled = 0.0
        a = s1
        b = path.chord(a, pin, along)
        if b is None:
            raise RuntimeError("The seed's links do not fit on the path")
        limit = path.length if path.closed else None
        n = MAX_INSTANCES if fill else max(int(count), 1)
        for _k in range(1, n):
            if step == 1.0:
                na = b
                nb = path.chord(na, pin, along)
            else:
                nb = a
                na = path.chord(nb, pin, -along)
            if na is None or nb is None:
                break
            travelled += abs(_gap(path, a, na))
            if limit is not None and travelled + abs(_gap(path, na, nb)) > limit + 1e-6:
                break
            q1, q2 = path.point(na), path.point(nb)
            out.append(_move(p1, q1, _turn(normal, seed_way, q2 - q1)))
            a, b = na, nb
        return out
    way = step * along
    n = _count(path, s1, way, spacing, fill, count)
    for k in range(1, n):
        a = s1 + way * k * spacing
        if path.wrap(a) is None:
            break
        b = path.chord(a, pin, along)
        if b is None:
            break
        q1, q2 = path.point(a), path.point(b)
        out.append(_move(p1, q1, _turn(normal, seed_way, q2 - q1)))
    return out


def _gap(path, a, b):
    d = b - a
    if path.closed:
        d = (d + path.length / 2) % path.length - path.length / 2
    return d


# ---------------------------------------------------------------- the feature
def _patterns():
    from . import patterns
    return patterns


def _normal(obj, wire, path, seed_point):
    """The path plane's normal: the picked plane or flat face, the path's own plane, else square to the path
    and the seed."""
    from . import simplefeature as sf
    for _o, shape in sf.elements(obj, "PathPlane") if "PathPlane" in getattr(obj, "PropertiesList", []) else []:
        try:
            face = shape.Faces[0]
            return V(face.normalAt(*face.Surface.parameter(face.CenterOfMass))).normalize()
        except Exception as _fw_err:
            _fw_log("chainpattern.py:plane", _fw_err)
    try:
        plane = wire.findPlane()
        if plane is not None:
            return V(plane.Axis).normalize()
    except Exception as _fw_err:
        _fw_log("chainpattern.py:findplane", _fw_err)
    s = path.nearest(seed_point)
    p, t = path.at(s)
    off = seed_point - p
    n = V(t.y * off.z - t.z * off.y, t.z * off.x - t.x * off.z, t.x * off.y - t.y * off.x)
    return n.normalize() if n.Length > EPS else V(0, 0, 1)


def compute(obj, base):
    pt = _patterns()
    seeds = pt._seeds(obj, base)
    wire = pt._curve(obj, "Path")
    if pt._nothing(obj, base, seeds) or wire is None:
        return None, None
    path = path_of(wire)
    if path.length <= EPS:
        return None, None
    method = str(getattr(obj, "Method", DISTANCE))
    centre = pt._center(seeds, obj, base)
    link1 = pt._picked_point(obj, "PathLink1")
    link2 = pt._picked_point(obj, "PathLink2")
    normal = _normal(obj, wire, path, link1 if link1 is not None else centre)
    fill = bool(getattr(obj, "FillPath", False))
    count = int(getattr(obj, "Count", 4))
    spacing = float(getattr(obj, "Spacing", 10.0))
    reverse = bool(getattr(obj, "Reverse", False))
    if method in (DISTANCE, LINKAGE) and spacing <= EPS:
        raise RuntimeError("Spacing must be more than 0")
    if method == DISTANCE:
        moves = distance_moves(path, normal, link1 if link1 is not None else centre, count, spacing, fill, reverse,
                               str(getattr(obj, "Alignment", TANGENT)) == TANGENT)
    else:
        if link1 is None or link2 is None:
            raise RuntimeError("Select Path link 1 and Path link 2: two points of the seed on the path")
        moves = linkage_moves(path, normal, link1, link2, count, spacing, fill, reverse, method == CONNECTED)
    return pt._finish(obj, base, seeds, moves)


def _linkage(o):
    return getattr(o, "Method", DISTANCE) in (LINKAGE, CONNECTED)


def _spaced(o):
    return getattr(o, "Method", DISTANCE) in (DISTANCE, LINKAGE)


def fields():
    from .simplefeature import Field
    pt = _patterns()
    box = "Chain Path"
    return [
        Field("Path", "pick", "Chain path", tip="The path the chain runs along: a sketch or edges, open or closed",
              what=("Edge", ""), many=True, box=box, group=True),
        Field("Reverse", "bool", "Reverse direction", False, box=box, flip=True),
        Field("Method", "radio", "Chain method", DISTANCE, values=list(METHODS), box=box,
              tip="Distance: along the path. Distance linkage: each link by its two pins, spaced along the path. "
                  "Connected linkage: links pin to pin"),
        Field("PathLink1", "pick", "Path link 1", what=("Vertex", "Edge"), optional=True, box=box,
              tip="A point of the seed on the path (a vertex, a sketch point or a round edge's centre)"),
        Field("PathLink2", "pick", "Path link 2", what=("Vertex", "Edge"), optional=True, box=box, shown=_linkage,
              tip="The seed's other pin on the path"),
        Field("PathPlane", "pick", "Path plane", what=("Face",), optional=True, box=box,
              tip="The plane the links turn in (else the path's own plane)"),
        Field("FillPath", "bool", "Fill path", False, box=box),
        Field("Count", "int", "Number of instances", 4, low=1, box=box, shown=lambda o: not getattr(o, "FillPath", False)),
        Field("Spacing", "length", "Spacing", 10.0, box=box, shown=_spaced),
        Field("Alignment", "radio", "Alignment method", TANGENT, values=[TANGENT, SEED], box=box,
              shown=lambda o: getattr(o, "Method", DISTANCE) == DISTANCE),
        *pt._what_fields(),
        pt._skip_field(),
    ] + pt._option_fields()


def _route(obj, active, holder, element):
    """A face clicked while Chain path is active is the seed (SolidWorks' next box), not the path."""
    if active == "Path" and element.startswith("Face"):
        return "Features"
    return active


def _make_spec():
    from . import simplefeature as sf
    pt = _patterns()
    spec = sf.Spec(COMMAND, "Chain Pattern", "Chain-Pattern", TIP, ICON, "PartDesign_LinearPattern",
                   fields(), compute, first_pick="Path")
    spec.skip_sites, spec.skip_seed = pt.skip_sites, pt.skip_seed      # Instances to Skip: the pink dots
    spec.need = pt._need_something
    spec.route = _route
    return spec


CHAIN = []          # the Spec, made once (a part holding a Chain Pattern needs it known, switch on or off)


def spec():
    if not CHAIN:
        CHAIN.append(_make_spec())
    return CHAIN[0]


def register():
    """startup: the Spec always (parts that hold a Chain Pattern open with the switch off); the command and its
    catalog entry (the Insert > Pattern/Mirror row) only with the switch on: off, the row is left out, not greyed."""
    s = spec()
    if not enabled():
        return False
    from . import simplefeature as sf
    sf.register(s)
    try:
        from . import catalog
        if KEY not in catalog.BY_KEY:
            catalog.BY_KEY[KEY] = catalog.c(KEY, "Chain Pattern", (COMMAND,), ICON, TIP)
            catalog.ALL = tuple(catalog._ALL)
    except Exception as _fw_err:
        _fw_log("chainpattern.py:catalog", _fw_err)
    return True
