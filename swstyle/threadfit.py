# SPDX-License-Identifier: LGPL-2.1-or-later
"""A thread that doesn't fit its hole or shaft any more says so.

When a hole became wider than its thread, the Thread feature cut nothing and the part had no thread, without a word. When it
became too narrow, or the thread ran into a flange, the thread was cut hidden inside the solid. A Cosmetic Thread went on
saying M10 on a hole of 20 mm. Such a thread has the yellow mark now, a Warning row in What's Wrong, a tooltip and a line on its
page. It stays as it is otherwise: no part changes its shape by this.

Thread: looked at when it is built, and kept in the hidden property FitNote. Cosmetic Thread: read from what it shows."""
import functools
import json
import math

import FreeCAD as App
import Part

NOTE = "FitNote"
TOL = 0.01                      # mm. The Hole Wizard's Remove thread makes the hole as wide as the thread
NOTHING = "This thread cuts nothing: %s doesn't reach the material. Edit the thread and pick a size that fits the hole or shaft, or reverse it."
HIDDEN = "This thread is cut inside the solid, where nobody sees it: %s. Edit the thread and pick a size that fits, or reverse it."
WIDE = "The hole is as wide as the thread %s or wider. Edit the thread and pick a size that fits the hole."
PARTLY = "Some turns of this thread are missing or wrong. Edit the thread and try a slightly different length or start angle."
THIN = "The shaft is thinner than the thread %s is at its root. Edit the thread and pick a size that fits the shaft."
THICK = "The shaft is thicker than the thread %s. Edit the thread and pick a size that fits the shaft."
NARROW = "The hole is narrower than the thread %s is at its root. Edit the thread and pick a size that fits the hole."

_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD threadfit %s: %s\n" % (site, err))


# --------------------------------------------------------------------------- Thread
def _around(center, way, radius, far, turns=6):
    """Points at this radius round the axis, at each of the distances far along it."""
    turn = App.Rotation(App.Vector(0, 0, 1), way)
    for i in range(turns):
        a = 2 * math.pi * (i + 0.37) / turns
        side = turn.multVec(App.Vector(math.cos(a), math.sin(a), 0)) * radius
        for t in far:
            yield center + way * t + side


def reach(base, center, way):
    """How far the solid goes from center along way."""
    box = base.BoundBox
    return max((box.getPoint(i) - center).dot(way) for i in range(8))


def nothing(base, result, tool):
    """The groove tool took no material away from base."""
    return base.Volume - result.Volume < 1e-4 * tool.Volume


def _meets(box, at, way, room):
    """The endless line through at along way comes within room of the box."""
    low, high = -math.inf, math.inf
    for a, w, least, most in ((at.x, way.x, box.XMin, box.XMax), (at.y, way.y, box.YMin, box.YMax), (at.z, way.z, box.ZMin, box.ZMax)):
        least, most = least - room, most + room
        if abs(w) < 1e-9:
            if not least <= a <= most:
                return False
        else:
            low, high = max(low, min((least - a) / w, (most - a) / w)), min(high, max((least - a) / w, (most - a) / w))
    return low <= high


class Lines:
    """Where a shape has material along a few lines beside an axis: (angle in degrees, distance along the axis). Asking the shape
    itself takes 50 ms a point with a thread in it; its triangles are run through once instead. What they say is only taken when
    it is what the caller hopes for, else the shape is asked."""

    def __init__(self, shape, placement, radius, angles, fine):
        self.shape, self.placement, self.radius = shape, placement, radius
        self.found = {a: [] for a in angles}
        lines = [(self.found[a], radius * math.cos(math.radians(a)), radius * math.sin(math.radians(a))) for a in angles]
        o, turn = placement.Base, placement.Rotation
        # only the faces the lines go through: a part with hundreds of faces has millions of triangles that small. Of a copy,
        # because the triangles stay with a shape, and the view would draw them all
        way = turn.multVec(App.Vector(0, 0, 1))
        starts = [o + turn.multVec(App.Vector(x, y, 0)) for _found, x, y in lines]
        met = [face for face in shape.Faces if any(_meets(face.BoundBox, at, way, 2 * fine) for at in starts)]
        points, triangles = Part.makeCompound(met).copy().tessellate(fine) if met else ((), ())
        (ux, uy, uz), (vx, vy, vz), (wx, wy, wz) = (tuple(turn.multVec(App.Vector(*e))) for e in ((1, 0, 0), (0, 1, 0), (0, 0, 1)))
        flat = []
        for p in points:
            x, y, z = p.x - o.x, p.y - o.y, p.z - o.z
            flat.append((x * ux + y * uy + z * uz, x * vx + y * vy + z * vz, x * wx + y * wy + z * wz))
        for i, j, k in triangles:
            (ax, ay, az), (bx, by, bz), (cx, cy, cz) = flat[i], flat[j], flat[k]
            low, high, left, right = min(ax, bx, cx), max(ax, bx, cx), min(ay, by, cy), max(ay, by, cy)
            for found, x, y in lines:
                if low <= x <= high and left <= y <= right:
                    d = (bx - ax) * (cy - ay) - (cx - ax) * (by - ay)
                    if abs(d) > 1e-14:
                        s = ((x - ax) * (cy - ay) - (cx - ax) * (y - ay)) / d
                        t = ((bx - ax) * (y - ay) - (x - ax) * (by - ay)) / d
                        if s >= 0 and t >= 0 and s + t <= 1:
                            found.append(az + s * (bz - az) + t * (cz - az))

    def inside(self, point, hoped=None):
        """There is material at the point. hoped: what the caller hopes for (None: no answer is better than the other)."""
        angle, z = point
        said = sum(1 for other in self.found[angle] if other < z) % 2 == 1
        if hoped is None or said == hoped:
            return said
        a = math.radians(angle)
        at = App.Vector(self.radius * math.cos(a), self.radius * math.sin(a), z)
        return self.shape.isInside(self.placement.multVec(at), 1e-6, False)


def with_room(base, tool, center, way, start, length, radius, internal):
    """The cut again for a groove that took nothing away, or None. Where a groove runs all the way through a hole, or along a whole
    shaft, FreeCAD often keeps the groove's side of the wall in place of the other (M6 through 5 or 10 mm did). It cuts right when the
    room in the hole, or round the shaft, is cut with it: there is no material in that room, so the shape is the same."""
    import Part
    try:
        ends = 0.05 * length
        room = Part.makeCylinder(radius, length + 2 * ends, center + way * (start - ends), way)
        if not internal:
            room = Part.makeCylinder(1.5 * radius, length + 2 * ends, center + way * (start - ends), way).cut(room)
        if base.common(room).Volume > 1e-6 * room.Volume:       # a step, a flange, another wall
            room = room.cut(base)
        result = base.cut(tool.fuse(room), 1e-4)
        gone = base.Volume - result.Volume
        if result.isValid() and result.Solids and 1e-4 * tool.Volume < gone < 1.001 * tool.Volume:
            return result
    except Exception as error:
        _fw_log("with room", error)
    return None


def cut_note(base, center, way, start, length, inner, outer, internal, size, empty):
    """What is wrong with a groove from the radius inner to outer, cut into base from start along way, or "". empty: it took no
    material away."""
    if empty:
        return NOTHING % size
    far = [start + length * k for k in (0.15, 0.5, 0.85)]
    if all(base.isInside(p, 1e-6, False) for p in _around(center, way, inner if internal else outer, far)):
        return HIDDEN % size                            # the groove's open side is in the material everywhere
    return ""


def keep(obj, text):
    """Called while the thread is built."""
    if NOTE not in obj.PropertiesList:
        if not text:
            return
        obj.addProperty("App::PropertyString", NOTE, "Base", "Why this thread doesn't fit", 0, False, True)
    if getattr(obj, NOTE) != text:
        setattr(obj, NOTE, text)


def in_hole(shape, center, axis, radius):
    """An edge is a hole's (True) or a shaft's (False), by where the material is right beside it; None when that says nothing.
    (The middle of the edge says nothing: a tube has none there.)"""
    votes = 0
    step = max(0.02 * radius, 0.02)
    for way in (axis, -axis):
        for small, large in zip(_around(center, way, radius - step, [step]), _around(center, way, radius + step, [step])):
            votes += shape.isInside(large, 1e-6, False) - shape.isInside(small, 1e-6, False)
    return votes > 0 if votes else None


# --------------------------------------------------------------------------- Cosmetic Thread
@functools.lru_cache(maxsize=512)
def _cosmetic(line, name):
    info = json.loads(line)
    if info.get("taper"):
        return ""
    # other is the thread's major radius in a hole and its root on a shaft. A size of one's own has no pitch and so no second bound.
    pitch, wall = info.get("pitch") or 0.0, info["radius"]
    deep, spare = 0.5413 * pitch, 0.125 * pitch + TOL
    if info["internal"]:
        return WIDE % name if info["other"] < wall - TOL else NARROW % name if pitch and wall < info["other"] - deep - spare else ""
    return THIN % name if info["other"] > wall + TOL else THICK % name if pitch and wall > info["other"] + deep + spare else ""


def text(obj):
    """What the thread's yellow mark says, "" for one that fits and for every other feature."""
    try:
        if obj is None or not obj.TypeId.endswith("Python"):
            return ""
        said = getattr(obj, NOTE, "")
        if said:
            return "" if "Invalid" in obj.State or getattr(obj, "Suppressed", False) else said
        line = getattr(obj, "ThreadInfo", "")
        if not line or not isinstance(line, str) or "Invalid" in obj.State or getattr(obj, "Suppressed", False):
            return ""
        return _cosmetic(line, obj.Size if getattr(obj, "Standard", "None") != "None" else "")
    except Exception as error:
        _fw_log("text", error)
        return ""


def _patch():
    from . import fmtree, rebuilderrors, whatswrong
    if getattr(whatswrong, "_fw_threadfit", False):
        return
    whatswrong._fw_threadfit = True

    def like(new, old):
        new.__dict__.update(old.__dict__)       # the marks by which the others know that they are in
        return new
    old_warned, old_warnings, old_tooltip = fmtree._warned, whatswrong.warnings, rebuilderrors.tooltip

    def warned(obj):
        return old_warned(obj) or bool(text(obj))

    def warnings(doc):
        found = list(old_warnings(doc))
        have = {o.Name for o, _t in found}
        more = [(o, text(o)) for o in doc.Objects if o.Name not in have and text(o)]
        if more:
            order = {o.Name: i for i, o in enumerate(doc.Objects)}
            found = sorted(found + more, key=lambda row: order.get(row[0].Name, 0))
        return found

    def tooltip(obj):
        said = old_tooltip(obj)
        words = "" if said else text(obj)
        return "Warning: " + words if words else said
    fmtree._warned = like(warned, old_warned)
    whatswrong.warnings = like(warnings, old_warnings)
    rebuilderrors.tooltip = like(tooltip, old_tooltip)


def install():
    _patch()
