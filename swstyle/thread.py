# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks Thread: a real helical thread on a cylinder or in a hole.

SolidWorks: Insert > Features > Thread. Pick the circular edge where the thread starts; the
PropertyManager has Thread Location (edge, offset, reverse), End Condition (Blind length or
Revolutions), Specification (Metric Die for a shaft, Metric Tap for a hole, size and pitch),
the thread method (Cut thread / Extrude thread) and the hand.

Here it is a PartDesign feature of its own (PartDesign::FeatureSubtractivePython): an ISO 60
degree profile swept along a helix, cut from (or, Extrude thread, added to) the part.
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

import functools
import math

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets

from . import bodynames
from . import naming
from . import simplefeature as sf

TYPE = "PartDesign::FeatureSubtractivePython"
COMMAND = "SWStyle_Thread"
ICON = "FEATURES_THREAD"
# ISO metric coarse: size -> (nominal diameter, pitch)
SIZES = [("M1.6", 1.6, 0.35), ("M2", 2.0, 0.4), ("M2.5", 2.5, 0.45), ("M3", 3.0, 0.5), ("M4", 4.0, 0.7),
         ("M5", 5.0, 0.8), ("M6", 6.0, 1.0), ("M8", 8.0, 1.25), ("M10", 10.0, 1.5), ("M12", 12.0, 1.75),
         ("M14", 14.0, 2.0), ("M16", 16.0, 2.0), ("M18", 18.0, 2.5), ("M20", 20.0, 2.5), ("M22", 22.0, 2.5),
         ("M24", 24.0, 3.0), ("M27", 27.0, 3.0), ("M30", 30.0, 3.5), ("M36", 36.0, 4.0), ("M42", 42.0, 4.5),
         ("M48", 48.0, 5.0), ("M56", 56.0, 5.5), ("M64", 64.0, 6.0)]
KINDS = ["Inch Die", "Inch Tap", "Metric Die", "Metric Tap", "SP4xx Bottle"]
BOTTLE = "SP4xx Bottle"
# SPI bottle neck finishes (SP400 / SP410 / SP415): finish mm -> (T thread diameter in, E root diameter in,
# threads per inch). SP400 has about one turn, SP410 one and a half, SP415 two (the H height grows).
SPI = {18: (0.698, 0.638, 8), 20: (0.776, 0.716, 8), 22: (0.852, 0.792, 8), 24: (0.930, 0.870, 8),
       28: (1.071, 1.000, 6), 30: (1.138, 1.069, 6), 33: (1.245, 1.175, 6), 35: (1.315, 1.245, 6),
       38: (1.460, 1.390, 6), 40: (1.535, 1.465, 6), 43: (1.630, 1.560, 6), 45: (1.720, 1.650, 6),
       48: (1.845, 1.775, 6), 51: (1.960, 1.890, 6), 53: (2.032, 1.962, 6), 58: (2.189, 2.119, 6),
       60: (2.288, 2.218, 6), 63: (2.400, 2.330, 6), 66: (2.531, 2.461, 6), 70: (2.681, 2.611, 6),
       75: (2.869, 2.799, 6), 77: (2.948, 2.878, 6), 83: (3.183, 3.093, 5), 89: (3.417, 3.327, 5),
       100: (3.815, 3.725, 5), 110: (4.252, 4.162, 5), 120: (4.567, 4.477, 5)}
SPI_SERIES = {"SP400": (1.0, None), "SP410": (1.5, 28), "SP415": (2.0, 33)}   # turns, largest finish


def _inch_sizes():
    from . import holedata
    rows = []
    for series, table in (("UNC", holedata.UNC), ("UNF", holedata.UNF)):
        for name, tpi in table.items():
            rows.append(("%s-%d %s" % (name, tpi, series), holedata._inch_d(name) * holedata.INCH,
                         holedata.INCH / tpi))
    return sorted(rows, key=lambda r: (r[1], -r[2]))


INCH_SIZES = _inch_sizes()


def _bottle_sizes():
    rows = []
    for series, (_turns, largest) in SPI_SERIES.items():
        for finish, (t, _e, tpi) in sorted(SPI.items()):
            if largest is None or finish <= largest:
                rows.append(("%s-%d" % (series, finish), t * 25.4, 25.4 / tpi))
    return rows


BOTTLE_SIZES = _bottle_sizes()


def bottle(size):
    """(thread diameter, root diameter, pitch, turns) of an SP4xx size such as "SP400-28", or None."""
    try:
        series, finish = size.split("-")
        t, e, tpi = SPI[int(finish)]
        return t * 25.4, e * 25.4, 25.4 / tpi, SPI_SERIES[series][0]
    except (ValueError, KeyError):
        return None


def sizes(kind):
    """[(name, major diameter mm, pitch mm)] for a thread type."""
    if kind == BOTTLE:
        return BOTTLE_SIZES
    return INCH_SIZES if kind.startswith("Inch") else SIZES


def spec(kind, size):
    return next((r for r in sizes(kind) if r[0] == size), None)
METHODS = ["Cut thread", "Extrude thread"]
ENDS = ["Blind", "Revolutions", "Up To Selection"]
V = App.Vector


# --------------------------------------------------------------------------- geometry
def _shape_profile(points, mirror=None, tilt=0.0):
    """SolidWorks' Mirror Profile (Horizontal: across the profile's own line along the axis;
    Vertical: across its radial middle) and Rotation Angle (turned about its centre)."""
    if not mirror and not tilt:
        return points
    xs = [p.x for p in points]; zs = [p.z for p in points]
    cx, cz = (min(xs) + max(xs)) / 2.0, (min(zs) + max(zs)) / 2.0
    out = []
    for p in points:
        x, z = p.x, p.z
        if mirror == "Horizontal":
            z = 2 * cz - z
        elif mirror == "Vertical":
            x = 2 * cx - x
        if tilt:
            a = math.radians(tilt)
            dx, dz = x - cx, z - cz
            x, z = cx + dx * math.cos(a) - dz * math.sin(a), cz + dx * math.sin(a) + dz * math.cos(a)
        out.append(V(x, 0, z))
    if mirror:
        out.reverse()                   # keep the polygon's winding
    return out


def _starts(make, starts, apart=False):
    """Multiple Start: the same thread turned round by 360/starts, starts times, as one tool. apart: they are not made one
    (they never touch), which takes many seconds for a long thread."""
    tool = make()
    tools = [tool]
    for i in range(1, int(starts)):
        other = make()
        other.rotate(V(0, 0, 0), V(0, 0, 1), 360.0 * i / starts)
        if not apart:
            tool = tool.fuse(other)
        tools.append(other)
    return Part.makeCompound(tools) if apart and len(tools) > 1 else tool


def groove(radius, pitch, length, internal=False, left=False, depth=None, lead=None, mirror=None, tilt=0.0):
    """Helical groove along +Z from z=0 to z=length. External: radius is the major radius and
    the groove cuts inwards; internal: radius is the minor radius and it cuts outwards. depth: the
    thread depth when not the ISO 60 degree one (an SPI bottle thread is shallower)."""
    depth = depth or (0.61343 if not internal else 0.54127) * pitch
    over = 0.15 * pitch
    lead = lead or pitch
    helix = Part.makeHelix(lead, length + 2 * lead, radius, 0, left)
    helix.translate(V(0, 0, -lead))
    if internal:
        ro, ri = radius - over, radius + depth
    else:
        ro, ri = radius + over, radius - depth
    tip = pitch / 8.0                                  # flat at the bottom of the groove
    wide = tip + depth * math.tan(math.radians(30))    # < pitch / 2: turns never touch
    if wide >= pitch / 2.0:
        wide = pitch / 2.0 - 1e-3
    z = -lead
    points = [V(ro, 0, z - wide), V(radius, 0, z - wide), V(ri, 0, z - tip),
              V(ri, 0, z + tip), V(radius, 0, z + wide), V(ro, 0, z + wide)]
    points = _shape_profile(points, mirror, tilt)
    profile = Part.makePolygon(points + [points[0]])
    solid = Part.Wire(helix).makePipeShell([profile], True, True)
    if solid.Volume < 0:
        solid.reverse()
    big = radius + 3 * lead
    ends = Part.makeBox(2 * big, 2 * big, 3 * lead, V(-big, -big, -3 * lead)).fuse(
        Part.makeBox(2 * big, 2 * big, 3 * lead, V(-big, -big, length)))
    return solid.cut(ends)


def _whole(obj, base, shape):
    """The new solid with its faces made one, and mended where that is needed. None stays None."""
    if shape is None:
        return None
    apart = shape.copy() if shape.isValid() else None       # merging changes the shape itself
    result = sf.merged(obj, base, shape)
    if not result.isValid():
        # (making the faces of two slices one can break a sound solid: then they stay two)
        result = sf.mended(obj, result) or apart or result
    return result


ANGLES = 17.0, 131.0, 253.0     # degrees round the axis at which a thread is looked at


def _along(pitch, lead, left, starts, tilt, low, high):
    """([points in the middle of the groove], [points between two turns]) of a thread from low to high, for threadfit.Lines:
    three on every turn."""
    low, high = low + 0.15 * pitch, high - 0.15 * pitch
    cut, stay = [], []
    for angle in ANGLES:
        for i in range(starts):
            first = lead * (((-angle if left else angle) + (1 if left else -1) * 360.0 * i / starts) % 360.0) / 360.0
            for k in range(int((low - first) / lead) - 1, int((high - first) / lead) + 2):
                z = first + k * lead
                if low < z < high:
                    cut.append((angle, z))
                if low < z + 0.5 * pitch < high and not tilt:
                    stay.append((angle, z + 0.5 * pitch))
    return cut, stay


def _cut_right(base, result, points, look):
    """The cut is sound, every turn is there, and nothing between the turns is gone."""
    if not result.isValid() or not result.Solids:
        return False
    cut, stay = points
    old, new = look(base), look(result)
    return not any(new.inside(p, False) for p in cut) and all(new.inside(p, True) or not old.inside(p, True) for p in stay)


def _raised_right(base, result, points, look):
    """An extruded thread is sound, every turn stands there, and the room between the turns is empty."""
    if not result.isValid() or not result.Solids:
        return False
    empty, turns = points
    old, new = look(base), look(result)
    return all(new.inside(p, True) for p in turns) and not any(new.inside(p, False) and not old.inside(p, False) for p in empty)


SLICE = 6           # turns
LONG, VERY_LONG = 12, 30
BESIDE = 0.002      # mm


def _slices(base, make, length, pitch, lead, left, placement, ways, turns=SLICE):
    """base with the thread cut (or raised) in slices of a few turns, one after the other, or None. FreeCAD's cut of a groove of
    more than about twenty turns fails, or takes nothing away. make(length): the thread from z = 0 on. ways: functions of (the part
    so far, the slice, from, to) for one slice; the first one that is right is taken. They give (shape, whether it is right)."""
    count = max(1, math.ceil(length / (turns * pitch) - 0.3))
    if count < 2:
        return None
    result, step = base, length / count
    try:
        for i in range(count):
            piece = make(step)
            piece.rotate(V(0, 0, 0), V(0, 0, 1), (-360.0 if left else 360.0) * (i * step / lead))
            piece.translate(V(0, 0, i * step))
            piece.Placement = placement.multiply(piece.Placement)
            first = None
            for way in ways:
                shape, good = way(result, piece, i * step, step)
                first = first or shape
                if good:
                    first = shape
                    break
            result = first
        return result if result.isValid() and result.Solids else None
    except Exception as err:
        _fw_log("thread.slices", err)
        return None


def _tooth(major, depth, pitch, length, left=False, lead=None, mirror=None, tilt=0.0):
    """A raised helical tooth from radius major - depth out to major, z 0..length (an SPI bottle
    thread on its neck: a narrow rounded tooth, wide land between the turns)."""
    root = major - depth
    lead = lead or pitch
    helix = Part.makeHelix(lead, length + 2 * lead, root - 0.05 * depth, 0, left)
    helix.translate(V(0, 0, -lead))
    half_root = min(0.3 * pitch, depth * 1.2)
    half_top = half_root * 0.45
    z = -lead
    pts = [V(root - 0.05 * depth, 0, z - half_root), V(major, 0, z - half_top),
           V(major, 0, z + half_top), V(root - 0.05 * depth, 0, z + half_root)]
    pts = _shape_profile(pts, mirror, tilt)
    solid = Part.Wire(helix).makePipeShell([Part.makePolygon(pts + [pts[0]])], True, True)
    if solid.Volume < 0:
        solid.reverse()
    big = major + 3 * lead
    ends = Part.makeBox(2 * big, 2 * big, 3 * lead, V(-big, -big, -3 * lead)).fuse(
        Part.makeBox(2 * big, 2 * big, 3 * lead, V(-big, -big, length)))
    return solid.cut(ends)


def _circle(edge):
    curve = getattr(edge, "Curve", None)
    if not isinstance(curve, Part.Circle):
        return None
    return curve.Center, curve.Axis.normalize(), curve.Radius


def _in_hole(shape, center, axis, radius):
    """The edge is a hole's, not a shaft's."""
    from . import threadfit
    found = threadfit.in_hole(shape, center, axis, radius)
    return not shape.isInside(center, 1e-6, True) if found is None else found


def _own_wall(base, edge, center, axis, radius):
    """The direction from the edge along the shaft's or hole's own round face, or None: it has one on neither side or as much on both."""
    first, last = edge.ParameterRange
    places = [edge.valueAt(first + (k + 0.5) / 12 * (last - first)) for k in range(12)]
    sides = {1: 0, -1: 0}       # how much of the edge has the face on that side: a cut across the shaft can take a part of it
    for face in base.Faces:
        wall = face.Surface
        if not isinstance(wall, Part.Cylinder) or abs(wall.Radius - radius) > 1e-5 or wall.Axis.cross(axis).Length > 1e-6 \
                or (wall.Center - center).cross(axis).Length > 1e-5 or face.distToShape(edge)[0] > 1e-5:
            continue
        for side in sides:
            sides[side] += sum(face.isInside(place + axis * (side * 0.01), 1e-4, True) for place in places)
    if sides[1] == sides[-1]:
        return None
    return axis if sides[1] > sides[-1] else -axis


def _into_material(base, center, axis, radius, internal, edge=None):
    """The direction along the axis that runs into the part from the edge. edge: go along the round face that ends there, if one
    does: what else lies beside the axis changes with every cut near it, and at a shoulder there is as much on the other side."""
    own = _own_wall(base, edge, center, axis, radius) if edge is not None else None
    if own is not None:
        return own
    probe = radius * (0.9 if not internal else 1.1)
    side = V(1, 0, 0) if abs(axis.x) < 0.9 else V(0, 1, 0)
    radial = axis.cross(side).normalize()
    step = max(radius * 0.05, 0.05)
    # the side with more material along the axis: just past a chamfer at the shaft's end both sides are
    # solid near the edge, so look further along (up to a radius) and count
    for turn in range(0, 360, 45):
        # (a keyway, a flat or another hole can lie at one side of the axis: then the next side tells)
        at = center + App.Rotation(axis, turn).multVec(radial) * probe
        with_it, against = (sum(1 for k in range(1, 21) if base.isInside(at + way * (step * k), 1e-6, True)) for way in (axis, -axis))
        if with_it or against:      # (as much both ways, at a shoulder: along the axis, as ever)
            return axis if with_it >= against else -axis
    return axis


def up_to_length(base, edge, up_to, kind, reverse=False, feature=None):
    """Up To Selection: how far along the thread's way the picked face, plane or vertex is from the
    start edge. feature: the thread, so that a pick on another body counts where it stands."""
    if up_to is None or not up_to[1] and not hasattr(up_to[0], "Shape"):
        raise RuntimeError("Up To Selection: pick a face, plane or vertex")
    circle = _circle(edge)
    if circle is None:
        raise RuntimeError("Pick a circular edge of a shaft or a hole")
    center, axis, radius = circle
    direction = _into_material(base, center, axis, radius, kind.endswith("Tap"), edge if getattr(feature, "OwnWall", False) else None)
    if reverse:
        direction = -direction
    obj, subs = up_to
    sub = subs[0] if subs else ""
    try:
        if feature is not None:
            from . import holeends
            target = holeends._local_target(feature, obj, sub)
            if obj.TypeId in ("PartDesign::Plane", "App::Plane") and not sub:
                target = target.Faces[0]
        else:
            target = obj.Shape.getElement(sub) if sub else obj.Shape
    except Exception:
        raise RuntimeError("The face, plane or vertex picked for this thread is gone. Edit the thread and pick it again.")
    if hasattr(target, "Surface") and isinstance(getattr(target, "Surface", None), Part.Plane):
        n = V(target.Surface.Axis)
        if abs(n.dot(direction)) > 1e-9:
            return (target.Surface.Position - center).dot(n) / n.dot(direction)
    if obj.TypeId in ("PartDesign::Plane", "App::Plane"):
        raise RuntimeError("The picked face or plane runs along the thread. Pick one across it.")
    pts = [v.Point for v in target.Vertexes] or [target.BoundBox.Center]
    return max((p - center).dot(direction) for p in pts)


def size_for(diameter, internal, kind=None):
    """The standard size that fits a shaft (die) or tap drill hole of this diameter."""
    best = None
    for name, nominal, pitch in sizes(kind or ("Metric Tap" if internal else "Metric Die")):
        fit = nominal if not internal else nominal - 1.0825 * pitch
        error = abs(fit - diameter)
        if best is None or error < best[0]:
            best = (error, name)
    return best[1]


def thread_shape(base, edge, kind, size, length, offset=0.0, reverse=False, left=False, extrude=False,
                 diameter=None, pitch=None, angle=0.0, trim_start=True, trim_end=True,
                 starts=1, mirror=None, tilt=0.0, obj=None):
    """(result, tool) for a thread on base starting at the circular edge. diameter / pitch
    override the size's (SolidWorks' Override Diameter / Override Pitch); angle is the start
    angle round the axis. obj is the feature it is built for."""
    circle = _circle(edge)
    if circle is None:
        raise RuntimeError("Pick a circular edge of a shaft or a hole")
    center, axis, radius = circle
    internal = kind.endswith("Tap")
    found = spec(kind, size)
    if found is None:
        raise RuntimeError("Unknown thread size %s" % size)
    _, nominal, size_pitch = found
    nominal = float(diameter) if diameter else nominal
    pitch = float(pitch) if pitch else size_pitch
    depth = None
    if kind == BOTTLE:
        # SPI bottle neck: the thread stands from the root (E) to the thread diameter (T); the land
        # between turns is wide (a short rounded tooth, not a 60 degree V)
        t_d, e_d, _p, _turns = bottle(size)
        depth = (t_d - e_d) / 2.0
    direction = _into_material(base, center, axis, radius, internal, edge if getattr(obj, "OwnWall", False) else None)
    if reverse:
        direction = -direction
    if not extrude:
        # far past the end of the part FreeCAD's cut breaks or leaves turns out, and there is nothing to cut
        from . import threadfit
        end = threadfit.reach(base, center, direction) - float(offset or 0.0)
        if 0 < end + 2 * pitch < length:
            length = end + pitch
    major = nominal / 2.0
    if extrude and not internal:
        # SolidWorks builds an extruded thread outwards: the shaft is the root, the teeth stand on it
        major = radius + (depth or 0.61343 * pitch)
    if extrude and internal:
        # Extrude thread in a hole: the hole wall is the root, the teeth stand inwards from it
        major = radius
    # SolidWorks' Trim with start face / Trim with end face: the thread is cut flush at that end. Not
    # trimmed, the thread's last turn runs on half a pitch past it (an extruded thread stands out there)
    before = 0.0 if trim_start else 0.5 * pitch
    after = 0.0 if trim_end else 0.5 * pitch
    starts = max(1, int(starts or 1))
    lead = pitch * starts
    span = length + before + after

    corner = major if not internal else major - 0.54127 * pitch         # where the groove comes out of the wall of the right size

    def make(long, corner=corner):
        """The groove, or the raised thread itself, from z = 0 on."""
        if depth and extrude and not internal:
            return _starts(lambda: _tooth(major, depth, pitch, long, left, lead, mirror, tilt), starts)
        tool = _starts(lambda: groove(corner, pitch, long, internal, left, depth, lead, mirror, tilt), starts, span > LONG * pitch)
        if extrude and not internal:
            return Part.makeCylinder(major, long).cut(tool, 1e-4)
        if extrude:
            return Part.makeCylinder(radius + 1e-3, long).cut(Part.makeCylinder(radius - 0.54127 * pitch, long)).cut(tool, 1e-4)
        return tool

    # FreeCAD can't cut a groove whose corner runs a ten-thousandth of a millimetre beside the wall, as in a hole of 8.376 for an
    # M10, the tables' inner diameter: it raises an error, takes nothing away or takes too much. As a last try the corner lies on the wall then. (Last: a thread
    # that comes out right without it keeps its shape.) A cut that fails leaves its traces in the part, also for the next rebuild,
    # so the tries before it are made on a copy too.
    beside = not extrude and not mirror and not tilt and 1e-7 < abs(corner - radius) < BESIDE
    if beside:
        base, clean, on_wall = base.copy(), base.copy(), functools.partial(make, corner=radius)

        def moved():
            piece = on_wall(span)
            piece.Placement = tool.Placement
            return clean.cut(piece, 1e-4)
    tool = make(span)
    rotation = App.Rotation(V(0, 0, 1), direction).multiply(App.Rotation(V(0, 0, 1), float(angle or 0.0)))
    tool.Placement = App.Placement(center + direction * offset, rotation)
    from . import threadfit
    looks = []
    deep = depth or (0.61343 if not internal else 0.54127) * pitch
    middle = major - 0.5 * deep + (0.075 if not internal else -0.075) * pitch       # of the profile: a turned one keeps it

    def look(shape):
        """The shape along the lines; the last two are kept, because a slice starts from the result of the one before."""
        for known in looks:
            if known.shape is shape:
                return known
        looks[:] = looks[-1:] + [threadfit.Lines(shape, tool.Placement, middle, ANGLES, 0.05 * pitch)]
        return looks[-1]

    def right(part, shape, start=0.0, long=span):
        """Whether shape is part with the thread from start on, long along the axis."""
        if depth and extrude:
            return shape.isValid() and bool(shape.Solids) and shape.Volume > part.Volume
        # (volumes: something far from the thread may have gone too)
        most = math.pi * (deep + 0.2 * pitch) * (2.0 * major + deep) * long
        if not -1e-6 * part.Volume <= (1.0 if extrude else -1.0) * (shape.Volume - part.Volume) <= most + 1e-6 * part.Volume:
            return False
        return (_raised_right if extrude else _cut_right)(part, shape, _along(pitch, lead, left, starts, tilt, start, start + long), look)

    def once(part, piece, start, long, close=False):
        """One slice, cut or raised: (shape, whether it is right)."""
        if extrude:
            shape = part.fuse(piece, 1e-4)
        elif close:
            shape = threadfit.with_room(part, piece, center, direction, offset + start, long, radius, internal)
        else:
            shape = part.cut(piece, 1e-4)
        return shape, shape is not None and right(part, shape, start, long)
    # what the groove takes away at most, when its open side lies in the air
    wide = min(pitch / 4.0 + deep * math.tan(math.radians(30)), 5.0 * pitch / 8.0)
    most = 1.03 * deep * wide * 2.0 * math.pi * (corner + 0.5 * deep if internal else corner - deep / 3.0) * span / pitch
    whole = lambda: base.fuse(tool, 1e-4) if extrude else base.cut(tool, 1e-4)
    room = None if extrude else lambda: threadfit.with_room(base, tool, center, direction, offset - before, span, radius, internal)
    slices, thinner = (lambda turns=turns, base=base, make=make: _slices(base, make, span, pitch, lead, left, tool.Placement, (
        once, functools.partial(once, close=True)) if not extrude else (once,), turns) for turns in (SLICE, 0.6 * SLICE))
    if span <= LONG * pitch:
        ways = whole, room, slices, thinner
    elif starts > 1 or span > VERY_LONG * pitch:
        ways = slices, thinner, whole                    # the whole groove hardly ever works then, and takes up to a minute to fail
    else:
        ways = whole, slices, thinner
    last = ()
    if beside:
        last = (moved, functools.partial(slices, base=clean, make=on_wall)) if span <= LONG * pitch else (
            functools.partial(slices, base=clean, make=on_wall),)
    result, good, loose = None, False, None
    for way in ways + last:
        try:
            shape = _whole(obj, clean if way in last else base, way()) if way is not None else None
        except Exception as err:            # (FreeCAD's cut raises "Null shape" now and then: the next try can be right)
            _fw_log("thread.try", err)
            shape = None
        good = shape is not None and right(base, shape)
        if good and beside and not 0.7 * most <= base.Volume - shape.Volume <= most:
            # more is gone than the groove holds, or less (the turns stand in the part and the wall is closed over them). Kept when no
            # other try is better: another wall can stand in the groove's way, or a part of it runs through the air
            good, loose = False, loose or shape
        if good or result is None:
            result = shape
        if good:
            break
    if loose is not None and not good:
        result, good = loose, True
    if result is None or not result.isValid() or not result.Solids:
        raise RuntimeError("The thread could not be made on this edge")
    if obj is not None:
        inner, outer = (major - deep, major + 0.15 * pitch) if not internal else (major - deep - 0.15 * pitch, major)
        said = "" if extrude else threadfit.cut_note(base, center, direction, offset, length, inner, outer, internal, size,
                                                     threadfit.nothing(base, result, tool))
        threadfit.keep(obj, said or ("" if good else threadfit.PARTLY))
    return result, tool


# --------------------------------------------------------------------------- feature
PREVIEWS = ("Shaded preview", "Wireframe preview", "Partial preview")


class ThreadFeature:
    def __init__(self, obj):
        self.setup(obj)
        obj.Proxy = self

    def setup(self, obj):
        def add(kind, name, tip):
            if name not in obj.PropertiesList:
                obj.addProperty(kind, name, "Thread", tip)
        add("App::PropertyLinkSub", "Edge", "Circular edge where the thread starts")
        add("App::PropertyEnumeration", "Kind", "Metric Die (shaft) or Metric Tap (hole)")
        add("App::PropertyEnumeration", "Size", "ISO metric coarse size")
        add("App::PropertyEnumeration", "Method", "Cut thread or Extrude thread")
        add("App::PropertyEnumeration", "EndCondition", "Blind length or a number of revolutions")
        add("App::PropertyLength", "Length", "Thread length (Blind)")
        add("App::PropertyFloat", "Revolutions", "Number of turns (Revolutions)")
        add("App::PropertyDistance", "Offset", "Start the thread this far from the edge")
        add("App::PropertyBool", "Reverse", "Run the thread the other way along the axis")
        add("App::PropertyBool", "LeftHand", "Left-hand thread")
        add("App::PropertyBool", "OverrideDiameter", "Use Diameter instead of the size's")
        add("App::PropertyLength", "Diameter", "Thread diameter (Override diameter)")
        add("App::PropertyBool", "OverridePitch", "Use PitchValue instead of the size's")
        add("App::PropertyLength", "PitchValue", "Thread pitch (Override pitch)")
        add("App::PropertyAngle", "StartAngle", "Where round the axis the thread starts")
        add("App::PropertyLinkSub", "UpTo", "Face, plane or vertex the thread runs up to (Up To Selection)")
        for name, tip in (("TrimStart", "Trim with start face: the thread cut flush at the start face"),
                          ("TrimEnd", "Trim with end face: the thread cut flush at its end")):
            if name not in obj.PropertiesList:
                add("App::PropertyBool", name, tip)
                setattr(obj, name, True)        # FreeWorks' threads were always cut flush
        if "Starts" not in obj.PropertiesList:
            add("App::PropertyBool", "MultipleStart", "Multiple Start: several threads side by side (lead = pitch x starts)")
            add("App::PropertyInteger", "Starts", "Number of starts (Multiple Start)")
            obj.Starts = 2
            add("App::PropertyBool", "MirrorProfile", "Mirror the thread profile")
            add("App::PropertyEnumeration", "MirrorAxis", "Mirror horizontally or vertically")
            obj.MirrorAxis = ["Horizontal", "Vertical"]
            add("App::PropertyAngle", "ProfileAngle", "Rotation Angle: the profile turned about its center")
            add("App::PropertyEnumeration", "PreviewMode", "Preview Options while the PropertyManager is open")
            obj.PreviewMode = list(PREVIEWS)
        if "UseOffset" not in obj.PropertiesList:
            # SolidWorks' Thread Location: Optional start location and the Offset check box
            add("App::PropertyLinkSub", "StartAt", "Optional start location: a vertex, edge, plane or flat face the thread starts at")
            add("App::PropertyBool", "UseOffset", "Offset: start the thread Offset away from the edge (or the start location)")
            obj.UseOffset = abs(float(obj.Offset)) > 1e-9      # a thread made before kept its offset
        if "MaintainLength" not in obj.PropertiesList:
            add("App::PropertyBool", "MaintainLength", "Maintain thread length: with an Offset the thread keeps its length")
            obj.MaintainLength = True
        if "UseEndOffset" not in obj.PropertiesList:
            add("App::PropertyBool", "UseEndOffset", "Up To Selection: end the thread EndOffset away from the selection")
            add("App::PropertyLength", "EndOffset", "How far past the selection the thread ends")
            add("App::PropertyBool", "ReverseEndOffset", "End the thread before the selection instead of past it")
        kind = getattr(obj, "Kind", None) or "Metric Die"
        for name, values in (("Kind", KINDS), ("Size", [s[0] for s in sizes(str(kind))]), ("Method", METHODS),
                             ("EndCondition", ENDS)):
            current = getattr(obj, name, None)
            setattr(obj, name, values)
            if current in values:
                setattr(obj, name, current)
            elif name == "Kind":
                obj.Kind = "Metric Die"         # SolidWorks lists Inch first; a new thread starts metric
        if float(obj.Length) == 0:
            obj.Length = 10.0
        if not obj.Revolutions:
            obj.Revolutions = 8.0

    def own_wall(self, obj):
        """A new thread runs along the round face that ends at its edge. One made before goes the way it always went."""
        if "OwnWall" not in obj.PropertiesList:
            obj.addProperty("App::PropertyBool", "OwnWall", "Thread", "", 4)
        obj.OwnWall = True

    def onChanged(self, obj, prop):
        if prop == "Kind" and "Size" in obj.PropertiesList:
            names = [r[0] for r in sizes(str(obj.Kind))]
            if list(obj.getEnumerationsOfProperty("Size")) != names:
                current = obj.Size
                obj.Size = names
                if current in names:
                    obj.Size = current

    def pitch(self, obj):
        if obj.OverridePitch and float(obj.PitchValue) > 0:
            return float(obj.PitchValue)
        found = spec(obj.Kind, obj.Size)
        return found[2] if found else 1.0

    def execute(self, obj):
        base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
        if base is None or base.isNull():
            raise RuntimeError("Thread needs a part")
        if obj.Edge is None or not obj.Edge[1]:
            sf.store(obj, base)
            return
        source, subs = obj.Edge
        try:
            edge = source.Shape.getElement(subs[0])
        except Exception:
            raise RuntimeError("The edge this thread starts on is gone. Edit the thread and pick it again.")
        offset = float(obj.Offset) if getattr(obj, "UseOffset", True) else 0.0
        start = 0.0
        if getattr(obj, "StartAt", None) is not None:
            start = up_to_length(base, edge, obj.StartAt, obj.Kind, obj.Reverse, obj)
        if obj.EndCondition == "Up To Selection":
            length = up_to_length(base, edge, obj.UpTo, obj.Kind, obj.Reverse, obj) - offset
            if getattr(obj, "UseEndOffset", False):
                length += -float(obj.EndOffset) if obj.ReverseEndOffset else float(obj.EndOffset)
        else:
            length = float(obj.Length) if obj.EndCondition == "Blind" else obj.Revolutions * self.pitch(obj)
            if offset and not getattr(obj, "MaintainLength", True):
                length -= offset            # the end stays where it was; the offset start shortens it
        if start and obj.EndCondition == "Up To Selection":
            length -= start
        offset += start
        if length <= 1e-6:
            raise RuntimeError("The thread has no length (check the end condition and the offset)")
        starts = int(obj.Starts) if getattr(obj, "MultipleStart", False) else 1
        if getattr(self, "partial", False):          # Partial preview: one turn while the PM is open
            length = min(length, self.pitch(obj) * starts)
        result, tool = thread_shape(base, edge, obj.Kind, obj.Size, length, offset, obj.Reverse,
                                    obj.LeftHand, obj.Method == "Extrude thread",
                                    float(obj.Diameter) if obj.OverrideDiameter else None,
                                    self.pitch(obj) if obj.OverridePitch else None, float(obj.StartAngle),
                                    bool(getattr(obj, "TrimStart", True)), bool(getattr(obj, "TrimEnd", True)),
                                    starts, str(obj.MirrorAxis) if getattr(obj, "MirrorProfile", False) else None,
                                    float(getattr(obj, "ProfileAngle", 0.0)), obj)
        solids = result.Solids
        sf.store(obj, solids[0] if len(solids) == 1 else bodynames.compound(solids), tool)

    def onDocumentRestored(self, obj):
        self.setup(obj)
        obj.Proxy = self

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ThreadView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            from . import icons
            icon = icons.family(ICON)
            if not icon.isNull():
                return icon         # a QIcon: FreeCAD reads a returned QPixmap as a QIcon
        except Exception as _fw_err:
            _fw_log("thread.py:454", _fw_err)
        return ":/icons/PartDesign_SubtractiveHelix.svg"

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        Gui.Selection.clearSelection()      # picked in the tree, the thread lights up the whole part
        Gui.Control.showDialog(ThreadPanel(vobj.Object, new=False))
        return True

    def unsetEdit(self, vobj, mode=0):
        Gui.Control.closeDialog()
        return True

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


# --------------------------------------------------------------------------- PropertyManager
class _BoxClick(QtCore.QObject):
    """A click in a pick box makes it the one the next pick goes to."""

    def __init__(self, panel, key):
        super().__init__(panel.start_at)
        self.panel, self.key = panel, key

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.MouseButtonPress:
            self.panel.active = self.key
            self.panel._show()
        return False


class ThreadPanel:
    """The Thread PropertyManager."""

    def __init__(self, obj, new):
        self.obj = obj
        self.new = new
        self.busy = False
        self.form = []
        self.location = self._box("Thread Location")
        form = self.location.layout()
        self.edge = QtWidgets.QListWidget()
        self.edge.setMaximumHeight(48)
        self.edge.setToolTip("Pick the circular edge of a shaft or a hole where the thread starts")
        form.addRow(self.edge)
        self.start_at = QtWidgets.QListWidget()
        self.start_at.setObjectName("SWThreadStartAt")
        self.start_at.setMaximumHeight(40)
        self.start_at.setToolTip("Optional start location: click here, then pick a vertex, edge, plane or flat face")
        self.start_at.viewport().installEventFilter(_BoxClick(self, "start"))
        form.addRow("Optional start location", self.start_at)
        self.active = None
        self.use_offset = QtWidgets.QCheckBox("Offset")
        self.use_offset.setObjectName("SWThreadUseOffset")
        self.use_offset.setChecked(bool(getattr(obj, "UseOffset", abs(float(obj.Offset)) > 1e-9)))
        self.offset = self._length(obj.Offset, -10000)
        form.addRow(self.use_offset, self.offset)
        self.reverse = QtWidgets.QCheckBox("Reverse direction")
        self.reverse.setChecked(obj.Reverse)
        form.addRow(self.reverse)
        self.angle = QtWidgets.QDoubleSpinBox()
        self.angle.setRange(-360.0, 360.0)
        self.angle.setSuffix(" \u00b0")
        self.angle.setValue(float(obj.StartAngle))
        form.addRow("Start angle", self.angle)

        self.ending = self._box("End Condition")
        form = self.ending.layout()
        self.end = QtWidgets.QComboBox()
        self.end.addItems(ENDS)
        self.end.setCurrentText(obj.EndCondition)
        form.addRow(self.end)
        self.length = self._length(obj.Length, 0.01)
        form.addRow("Depth", self.length)
        self.turns = QtWidgets.QDoubleSpinBox()
        self.turns.setRange(0.25, 10000)
        self.turns.setValue(obj.Revolutions)
        form.addRow("Revolutions", self.turns)
        self.up_to = QtWidgets.QListWidget()
        self.up_to.setObjectName("SWThreadUpTo")
        self.up_to.setMaximumHeight(40)
        self.up_to.setToolTip("Up To Selection: pick the face, plane or vertex the thread runs to")
        form.addRow(self.up_to)
        self.use_end_offset = QtWidgets.QCheckBox("Offset")
        self.use_end_offset.setObjectName("SWThreadUseEndOffset")
        self.use_end_offset.setChecked(bool(obj.UseEndOffset))
        self.use_end_offset.setToolTip("Ends the thread a distance past the selection")
        self.end_offset = self._length(obj.EndOffset, 0.0)
        self.end_offset.setObjectName("SWThreadEndOffset")
        form.addRow(self.use_end_offset, self.end_offset)
        self.end_offset_back = QtWidgets.QCheckBox("Reverse offset")
        self.end_offset_back.setObjectName("SWThreadReverseEndOffset")
        self.end_offset_back.setChecked(bool(obj.ReverseEndOffset))
        self.end_offset_back.setToolTip("Ends the thread before the selection instead of past it")
        form.addRow(self.end_offset_back)
        self.maintain = QtWidgets.QCheckBox("Maintain thread length")
        self.maintain.setObjectName("SWThreadMaintain")
        self.maintain.setChecked(bool(getattr(obj, "MaintainLength", True)))
        form.addRow(self.maintain)

        self.spec = self._box("Specification")
        form = self.spec.layout()
        self.kind = QtWidgets.QComboBox()
        self.kind.addItems(KINDS)
        self.kind.setCurrentText(obj.Kind)
        form.addRow("Type", self.kind)
        self.size = QtWidgets.QComboBox()
        self.size.addItems([s[0] for s in sizes(obj.Kind)])
        self.size.setCurrentText(obj.Size)
        form.addRow("Size", self.size)
        self.over_d = QtWidgets.QCheckBox("Override diameter")
        self.over_d.setChecked(obj.OverrideDiameter)
        self.diameter = self._length(obj.Diameter if float(obj.Diameter) else 6.0, 0.1)
        form.addRow(self.over_d, self.diameter)
        self.over_p = QtWidgets.QCheckBox("Override pitch")
        self.over_p.setChecked(obj.OverridePitch)
        self.pitch_value = self._length(obj.PitchValue if float(obj.PitchValue) else 1.0, 0.05)
        form.addRow(self.over_p, self.pitch_value)
        self.pitch = QtWidgets.QLabel()
        form.addRow("Pitch", self.pitch)
        self.cut = QtWidgets.QRadioButton("Cut thread")
        self.extrude = QtWidgets.QRadioButton("Extrude thread")
        (self.extrude if obj.Method == "Extrude thread" else self.cut).setChecked(True)
        form.addRow(self.cut)
        form.addRow(self.extrude)
        self.mirror = QtWidgets.QCheckBox("Mirror Profile")
        self.mirror.setObjectName("SWThreadMirror")
        self.mirror.setChecked(bool(obj.MirrorProfile))
        form.addRow(self.mirror)
        self.mirror_h = QtWidgets.QRadioButton("Mirror horizontally")
        self.mirror_v = QtWidgets.QRadioButton("Mirror vertically")
        (self.mirror_v if obj.MirrorAxis == "Vertical" else self.mirror_h).setChecked(True)
        self._mirror_group = QtWidgets.QButtonGroup(self.spec)
        for b in (self.mirror_h, self.mirror_v):
            self._mirror_group.addButton(b)
            form.addRow(b)
        self.tilt = QtWidgets.QDoubleSpinBox()
        self.tilt.setObjectName("SWThreadProfileAngle")
        self.tilt.setRange(-360.0, 360.0)
        self.tilt.setSuffix(" \u00b0")
        self.tilt.setValue(float(obj.ProfileAngle))
        self.tilt.setToolTip("Turns the thread profile about its center")
        form.addRow("Rotation Angle", self.tilt)
        self.locate = QtWidgets.QPushButton("Locate Profile")
        self.locate.setObjectName("SWThreadLocateProfile")
        self.locate.setToolTip("Zooms to the start of the thread, where the profile sits")
        self.locate.clicked.connect(self.locate_profile)
        form.addRow(self.locate)

        self.options = self._box("Thread Options")
        form = self.options.layout()
        self.right = QtWidgets.QRadioButton("Right-hand thread")
        self.left = QtWidgets.QRadioButton("Left-hand thread")
        (self.left if obj.LeftHand else self.right).setChecked(True)
        form.addRow(self.right)
        form.addRow(self.left)
        self.trim_start = QtWidgets.QCheckBox("Trim with start face")
        self.trim_start.setObjectName("SWThreadTrimStart")
        self.trim_start.setChecked(bool(getattr(obj, "TrimStart", True)))
        form.addRow(self.trim_start)
        self.trim_end = QtWidgets.QCheckBox("Trim with end face")
        self.trim_end.setObjectName("SWThreadTrimEnd")
        self.trim_end.setChecked(bool(getattr(obj, "TrimEnd", True)))
        form.addRow(self.trim_end)
        self.multi = QtWidgets.QCheckBox("Multiple Start")
        self.multi.setObjectName("SWThreadMultiStart")
        self.multi.setChecked(bool(obj.MultipleStart))
        self.starts = QtWidgets.QSpinBox()
        self.starts.setObjectName("SWThreadStarts")
        self.starts.setRange(2, 10)
        self.starts.setValue(max(2, int(obj.Starts)))
        self.starts.setToolTip("Number of starts")
        form.addRow(self.multi, self.starts)
        self.error = QtWidgets.QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #c00000;")
        form.addRow(self.error)

        self.preview = self._box("Preview Options")
        self.preview_buttons = []
        self._preview_group = QtWidgets.QButtonGroup(self.preview)
        for text in PREVIEWS:
            b = QtWidgets.QRadioButton(text)
            b.setChecked(obj.PreviewMode == text)
            self._preview_group.addButton(b)
            self.preview.layout().addRow(b)
            self.preview_buttons.append(b)
            b.toggled.connect(lambda on: self._changed() if on else None)      # one change, not off and on
        self._display = getattr(obj.ViewObject, "DisplayMode", None) if obj.ViewObject is not None else None
        self.form = [self.location, self.ending, self.spec, self.options, self.preview]
        # pkg241: editing a thread opened no undo step, so Cancel kept the page's changes (Revolutions
        # stayed on after Cancel). An edit is one undo step now, and Cancel puts the values back.
        self._saved = None
        if not new:
            self._saved = [(p, getattr(obj, p)) for p in obj.PropertiesList
                           if obj.getGroupOfProperty(p) == "Thread" and p not in ("Edge", "UpTo")]
            self._saved += [(p, getattr(obj, p)) for p in ("Edge", "UpTo") if p in obj.PropertiesList]
            self._saved.sort(key=lambda kv: 0 if kv[0] == "Kind" else 1)
            try:
                if not obj.Document.HasPendingTransaction:
                    obj.Document.openTransaction("Edit Thread")
            except Exception as _fw_err:
                _fw_log("thread.py:623", _fw_err)
        self.location.setProperty("swstyle_pm_title", "Thread")
        self.location.setProperty("swstyle_pm_icon", ICON)
        self.spins = (self.offset, self.length, self.turns, self.end_offset, self.diameter, self.pitch_value, self.angle,
                      self.tilt, self.starts)
        for widget in self.spins:
            widget.setKeyboardTracking(False)       # the thread is built once for a typed value, not at every key
            widget.valueChanged.connect(self._changed)
        for widget in (self.over_d, self.over_p):
            widget.toggled.connect(self._changed)
        for widget in (self.end, self.kind, self.size):
            widget.currentIndexChanged.connect(self._changed)
        for widget in (self.use_offset, self.reverse, self.extrude, self.left, self.maintain, self.trim_start, self.trim_end,
                       self.use_end_offset, self.end_offset_back,
                       self.mirror, self.mirror_v, self.multi):
            widget.toggled.connect(self._changed)
        self._show()
        Gui.Selection.addObserver(self)
        try:
            from . import pmboxes          # right-click Delete / Clear Selections on the pick boxes
            pmboxes.bind(self.start_at, lambda row: self.clear_start(), self.clear_start)
            pmboxes.bind(self.up_to, lambda row: self._clear("UpTo"), lambda: self._clear("UpTo"))
            pmboxes.bind(self.edge, lambda row: self._clear("Edge"), lambda: self._clear("Edge"))
        except Exception as _fw_err:
            _fw_log("thread.py:bind boxes", _fw_err)

    def _box(self, title):
        box = QtWidgets.QWidget()
        box.setWindowTitle(title)
        QtWidgets.QFormLayout(box)
        return box

    def _length(self, value, low):
        spin = QtWidgets.QDoubleSpinBox()
        spin.setProperty("fw_typed_length", True)       # takes a typed unit (1/4 in); pmlength writes the digits
        spin.setRange(low, 100000.0)
        spin.setDecimals(10)            # a 1/20 in pitch is 1.27, a 1/18 in one 1.4111: two places cut another thread
        spin.setSuffix(" mm")
        spin.setValue(float(value))
        return spin

    # selection: a circular edge of the part
    def addSelection(self, doc, name, sub, point):
        if doc != self.obj.Document.Name:
            return
        # The part on screen is the thread's own result: a click on it is the same place of the part before the thread.
        from . import advends, safe_later as _sl
        if self.active == "start":
            found = advends.pick(self.obj, ("Vertex", "Edge", "Face"), name, sub, point)
            if found is not None:
                if found[1].startswith("Face"):
                    try:
                        if not isinstance(found[0].Shape.getElement(found[1]).Surface, Part.Plane):
                            return          # SolidWorks takes a flat face only
                    except Exception:
                        return
                _sl.later(0, lambda: self.set_start(*found), self, "kind")
            return
        if self.obj.EndCondition == "Up To Selection" and self.obj.Edge is not None and self.obj.Edge[1]:
            found = advends.pick(self.obj, ("Face", "Vertex"), name, sub, point)
            if found is not None:
                _sl.later(0, lambda: self.set_up_to(*found), self, "kind")
            return
        if self.obj.BaseFeature is None:
            return
        found = advends.pick(self.obj, ("Edge",), name, sub, point)
        if found is None or found[0] != self.obj.BaseFeature:
            return
        try:
            if _circle(found[0].Shape.getElement(found[1])) is None:
                return
        except Exception:
            return
        _sl.later(0, lambda: self.set_edge(found[1]), self, "kind")

    def set_start(self, obj, sub):
        self.obj.StartAt = (obj, [sub] if sub else [])
        self.active = None
        Gui.Selection.clearSelection()
        self._changed()

    def clear_start(self):
        self._clear("StartAt")

    def _clear(self, prop):
        setattr(self.obj, prop, None)
        self._changed()

    def locate_profile(self):
        """SolidWorks' Locate Profile: the view zooms to where the thread starts."""
        try:
            source, subs = self.obj.Edge
            center, axis, radius = _circle(source.Shape.getElement(subs[0]))
            view = Gui.ActiveDocument.ActiveView
            cam = view.getCameraNode()
            d = view.getViewDirection()
            far = max(radius * 20.0, 20.0)
            p = center - V(d) * far
            cam.position.setValue(p.x, p.y, p.z)
            cam.focalDistance.setValue(far)
            if hasattr(cam, "height"):
                cam.height.setValue(max(radius * 8.0, 2.0))
            elif hasattr(cam, "heightAngle"):
                cam.position.setValue(*(center - V(d) * max(radius * 10.0, 10.0)))
        except Exception as error:
            _fw_log("thread.py:locate", error)

    def set_up_to(self, obj, sub):
        self.obj.UpTo = (obj, [sub] if sub else [])
        Gui.Selection.clearSelection()
        self._changed()

    def set_edge(self, sub):
        source = self.obj.BaseFeature
        edge = source.Shape.getElement(sub)
        center, axis, radius = _circle(edge)
        internal = _in_hole(source.Shape, center, axis, radius)
        self.busy = True
        family = "Inch" if self.kind.currentText().startswith("Inch") else "Metric"
        kind = "%s %s" % (family, "Tap" if internal else "Die")
        if self.kind.currentText() == BOTTLE and not internal:
            kind = BOTTLE                       # a bottle neck stays SP4xx
        self.kind.setCurrentText(kind)
        self._fill_sizes(kind)
        self.size.setCurrentText(size_for(2 * radius, internal, kind))
        self.busy = False
        self.obj.Edge = (source, [sub])
        Gui.Selection.clearSelection()
        self._changed()
        if getattr(self.obj, "FitNote", ""):        # it ran into a flange, or away from a thin tube
            self.reverse.toggle()
            if getattr(self.obj, "FitNote", "") or "Invalid" in self.obj.State:
                self.reverse.toggle()

    def _changed(self, *args):
        if self.busy:
            return
        obj = self.obj
        obj.UseOffset = self.use_offset.isChecked()
        obj.Offset = self.offset.value()
        obj.Reverse = self.reverse.isChecked()
        obj.EndCondition = self.end.currentText()
        obj.UseEndOffset = self.use_end_offset.isChecked()
        obj.EndOffset = self.end_offset.value()
        obj.ReverseEndOffset = self.end_offset_back.isChecked()
        obj.Length = self.length.value()
        obj.Revolutions = self.turns.value()
        new_kind = obj.Kind != self.kind.currentText()
        if new_kind:
            obj.Kind = self.kind.currentText()
            obj.Size = [r[0] for r in sizes(obj.Kind)]
            self.busy = True
            self._fill_sizes(obj.Kind)
            try:                    # the new type's size that fits the picked edge, else it may cut nothing
                source, subs = obj.Edge
                self.size.setCurrentText(size_for(2 * _circle(source.Shape.getElement(subs[0]))[2],
                                                  obj.Kind.endswith("Tap"), obj.Kind))
            except Exception as _fw_err:
                _fw_log("thread.py:size for type", _fw_err)
            if obj.Kind == BOTTLE:
                # SolidWorks' SP4xx Bottle: an extruded thread on the neck, the finish's turns long
                self.extrude.setChecked(True)
                self.end.setCurrentText("Revolutions")
            self.busy = False
        if self.size.currentText() in obj.getEnumerationsOfProperty("Size"):
            new_size = new_kind or obj.Size != self.size.currentText()
            obj.Size = self.size.currentText()
            b = bottle(obj.Size) if obj.Kind == BOTTLE else None
            if b is not None and (new_size or obj.EndCondition == "Revolutions"):
                self.busy = True
                self.turns.setValue(b[3])
                self.busy = False
                obj.Revolutions = b[3]
                obj.EndCondition = self.end.currentText()
                obj.Method = "Extrude thread" if self.extrude.isChecked() else "Cut thread"
        obj.OverrideDiameter = self.over_d.isChecked()
        obj.Diameter = self.diameter.value()
        obj.OverridePitch = self.over_p.isChecked()
        obj.PitchValue = self.pitch_value.value()
        obj.StartAngle = self.angle.value()
        obj.Method = "Extrude thread" if self.extrude.isChecked() else "Cut thread"
        obj.LeftHand = self.left.isChecked()
        obj.MaintainLength = self.maintain.isChecked()
        obj.TrimStart = self.trim_start.isChecked()
        obj.TrimEnd = self.trim_end.isChecked()
        obj.MirrorProfile = self.mirror.isChecked()
        obj.MirrorAxis = "Vertical" if self.mirror_v.isChecked() else "Horizontal"
        obj.ProfileAngle = self.tilt.value()
        obj.MultipleStart = self.multi.isChecked()
        obj.Starts = self.starts.value()
        obj.PreviewMode = next((b.text() for b in self.preview_buttons if b.isChecked()), PREVIEWS[0])
        self._apply_preview()
        from . import configedits
        configedits.keep(obj)       # a number per configuration stays per configuration
        obj.Document.recompute()
        self._show()

    def _length_text(self, value):
        try:
            from . import pmlength
            symbol, factor = pmlength.unit(self.obj.Document)
            return "%s %s" % (pmlength._shown(value / factor, 4, converted=True).rstrip("0").rstrip("."), symbol)
        except Exception as _fw_err:
            _fw_log("thread.py:pitch text", _fw_err)
            return "%g mm" % value

    def _show_size_values(self, obj):
        """The greyed Override diameter / Override pitch fields and the greyed Revolutions show the
        values the thread is built with (the size's diameter and pitch, the turns of the Blind
        length), so ticking an override starts from them, as in SolidWorks; they showed 6 mm and
        1 mm for every size."""
        found = spec(obj.Kind, obj.Size)
        pairs = []
        if found and not obj.OverrideDiameter:
            pairs.append((self.diameter, float(found[1])))
        if found and not obj.OverridePitch:
            pairs.append((self.pitch_value, float(found[2])))
        if obj.EndCondition == "Blind":
            p = obj.Proxy.pitch(obj)
            if p > 0:
                pairs.append((self.turns, float(obj.Length) / p))
        for box, value in pairs:
            if abs(box.value() - value) > 1e-9:
                box.blockSignals(True)
                box.setValue(value)
                box.blockSignals(False)

    def _fill_sizes(self, kind):
        current = self.size.currentText()
        names = [r[0] for r in sizes(kind)]
        self.size.blockSignals(True)
        self.size.clear()
        self.size.addItems(names)
        self.size.setCurrentText(current if current in names else names[len(names) // 3])
        self.size.blockSignals(False)

    def _show(self):
        obj = self.obj
        self.edge.clear()
        if obj.Edge is not None and obj.Edge[1]:
            self.edge.addItem(obj.Edge[1][0])
        self.length.setEnabled(obj.EndCondition == "Blind")
        self.turns.setEnabled(obj.EndCondition == "Revolutions")
        self.up_to.clear()
        if obj.UpTo is not None:
            self.up_to.addItem("%s %s" % (obj.UpTo[0].Label, (obj.UpTo[1] or [""])[0]))
        for widget in (self.up_to, self.use_end_offset, self.end_offset, self.end_offset_back):
            widget.setVisible(obj.EndCondition == "Up To Selection")
        self.end_offset.setEnabled(bool(obj.UseEndOffset))
        self.end_offset_back.setEnabled(bool(obj.UseEndOffset))
        self.start_at.clear()
        if getattr(obj, "StartAt", None) is not None:
            self.start_at.addItem("%s %s" % (obj.StartAt[0].Label, (obj.StartAt[1] or [""])[0]))
        try:
            from . import pmboxes
            pmboxes.mark(self.start_at, self.active == "start")
        except Exception as _fw_err:
            _fw_log("thread.py:start mark", _fw_err)
        self.offset.setEnabled(bool(obj.UseOffset))
        self.maintain.setEnabled(obj.EndCondition != "Up To Selection" and bool(obj.UseOffset) and abs(float(obj.Offset)) > 1e-9)
        self.pitch.setText(self._length_text(obj.Proxy.pitch(obj)))
        self.diameter.setEnabled(obj.OverrideDiameter)
        self.pitch_value.setEnabled(obj.OverridePitch)
        self._show_size_values(obj)
        self.mirror_h.setEnabled(bool(obj.MirrorProfile))
        self.mirror_v.setEnabled(bool(obj.MirrorProfile))
        self.starts.setEnabled(bool(obj.MultipleStart))
        self.extrude.setEnabled(True)               # SolidWorks offers Extrude thread for shafts and holes
        bad = "Invalid" in obj.State
        said = obj.getStatusString() if bad else getattr(obj, "FitNote", "")
        self.error.setText(said)
        self.error.setVisible(bool(said))

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _apply_preview(self, closing=False):
        obj = self.obj
        mode = PREVIEWS[0] if closing else obj.PreviewMode
        partial = mode == "Partial preview"
        if partial != bool(getattr(obj.Proxy, "partial", False)):
            obj.Proxy.partial = partial
            obj.touch()             # one turn or the whole thread: built again either way
        vobj = obj.ViewObject
        if vobj is not None and self._display:
            want = "Wireframe" if mode == "Wireframe preview" else self._display
            if vobj.DisplayMode != want and want in vobj.listDisplayModes():
                vobj.DisplayMode = want

    def _close(self):
        try:
            self._apply_preview(closing=True)
        except Exception as _fw_err:
            _fw_log("thread.py:798", _fw_err)
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("thread.py:802", _fw_err)
        Gui.ActiveDocument.resetEdit()
        Gui.Control.closeDialog()

    def accept(self):
        doc = self.obj.Document
        for spin in self.spins:
            spin.interpretText()                # a value typed just before OK
        if getattr(self.obj.Proxy, "partial", False):
            self.obj.Proxy.partial = False      # OK builds the whole thread
            self.obj.touch()
        doc.recompute()
        if "Invalid" in self.obj.State or self.obj.Edge is None or not self.obj.Edge[1]:
            self.error.setText(self.obj.getStatusString() if "Invalid" in self.obj.State
                               else "Pick the circular edge where the thread starts")
            self.error.setVisible(True)
            return False
        doc.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        from . import asmincontext
        asmincontext.cancel(doc)
        try:
            if getattr(self.obj.Proxy, "partial", False):
                self.obj.Proxy.partial = False      # the one turn of Partial preview is not the thread
                self.obj.touch()
        except ReferenceError:
            self._saved = None                      # a new thread: it went with its undo step
        for name, value in (self._saved or []):
            try:
                if name == "Size" and value not in self.obj.getEnumerationsOfProperty("Size"):
                    continue
                if getattr(self.obj, name) != value:
                    setattr(self.obj, name, value)
            except Exception as error:
                App.Console.PrintLog("FreeCAD Thread: Cancel kept %s: %s\n" % (name, error))
        doc.recompute()
        self._close()
        return True


# --------------------------------------------------------------------------- command
def _body(doc):
    try:
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception:
        body = None
    if body is None:
        bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
        body = bodies[0] if len(bodies) == 1 else None
    return body


def make(doc=None, edge=None):
    """A Thread in the active body, with its PropertyManager open; edge = (object, "EdgeN")."""
    doc = doc or App.ActiveDocument
    body = _body(doc) if doc is not None else None
    if body is None or body.Tip is None:
        App.Console.PrintWarning("FreeCAD: Thread needs a body with a solid\n")
        return None
    from . import asmincontext
    doc = asmincontext.begin(doc)       # the part's own file while it is edited in an assembly
    doc.openTransaction("Thread")
    try:
        obj = body.newObject(TYPE, "Thread")
        ThreadFeature(obj).own_wall(obj)
        if Gui.ActiveDocument is not None:
            ThreadView(obj.ViewObject)
        obj.Label = naming.next_label(doc, "Thread")
        circle = None
        if edge is not None:
            base = obj.BaseFeature
            shape_edge = base.Shape.getElement(edge[1])
            circle = _circle(shape_edge)
            if circle is not None:
                internal = _in_hole(base.Shape, *circle)
                obj.Kind = "Metric Tap" if internal else "Metric Die"
                obj.Size = size_for(2 * circle[2], internal)
                obj.Edge = (base, [edge[1]])
        doc.recompute()
        if getattr(obj, "FitNote", "") and circle is not None and _own_wall(base.Shape, shape_edge, *circle) is None:
            # it ran into a flange. (Along a round face of its own it goes the right way: there the note is about the length or
            # the size, which the user has not set yet, and the other way only a chamfer would be cut)
            obj.Reverse = True
            doc.recompute()
            if getattr(obj, "FitNote", "") or "Invalid" in obj.State:
                obj.Reverse = False
                doc.recompute()
        Gui.Selection.clearSelection()
        asmincontext.open_page(obj)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    return obj


def _picked_edge():
    for sel in Gui.Selection.getSelectionEx():
        for sub in sel.SubElementNames:
            if sub.startswith("Edge"):
                try:
                    if _circle(sel.Object.Shape.getElement(sub)) is not None:
                        return sel.Object, sub
                except Exception as _fw_err:
                    _fw_log("thread.py:884", _fw_err)
    return None


class _Command:
    def GetResources(self):
        return {"MenuText": "Thread",
                "ToolTip": "Cuts or adds a helical thread on a shaft or in a hole, from a circular edge.",
                "Pixmap": "PartDesign_SubtractiveHelix"}

    def IsActive(self):
        doc = App.ActiveDocument
        if doc is None or Gui.Control.activeDialog():
            return False
        from . import simplefeature as _sf
        body = _sf.body_of(doc)
        from . import sketchstart       # greyed in an empty part, as SolidWorks
        return (body is not None and _sf.has_solid(body)) or sketchstart.import_waits(doc)

    def Activated(self):
        from . import sketchstart
        if not sketchstart.take_imported(COMMAND):
            make(edge=_picked_edge())


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, _Command())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Thread command not added (%s)\n" % error)
