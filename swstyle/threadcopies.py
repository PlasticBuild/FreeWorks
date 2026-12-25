# SPDX-License-Identifier: LGPL-2.1-or-later
"""The cosmetic threads of the copies a pattern or a mirror makes.

A tapped hole shows its thread, and in SOLIDWORKS so does every copy of it: Propagate visual properties, on in every
pattern and in Mirror, carries the "cosmetic thread data" to the copies. Here only the seed showed one. The threads of
the copies are worked out from the seed's when they are asked for. Nothing is added to the tree or written to the file,
so they follow every edit, Undo and Redo by themselves, and show in parts saved before this too.

A thread goes along when its wall is one that a feature to pattern made (or stands on a body to pattern). Each copy is
looked up in the finished shape: only where the pattern left a round wall of that size is there a thread, so a skipped
instance, one off the part and one whose size varies have none, and where the part ends sooner or later the thread does
too. A thread that is already there (a Cosmetic Thread put on a copy by hand) stays the only one.

holethreads.of(pattern), every() and find() give these threads, named "LinearPattern:3,1/CosmeticThread", so the model,
section views, drawings and interference checks draw them like any other. Only the seed has the callout.
Switch Mod/FreeWorks PatternThreads (default on).
"""
import json
import math
from contextlib import contextmanager

import FreeCAD as App

from . import holethreads

V = App.Vector
PARAM = "PatternThreads"
STOCK = ("PartDesign::LinearPattern", "PartDesign::PolarPattern", "PartDesign::Mirrored", "PartDesign::MultiTransform")
TOL = holethreads.TOL
CELL = 0.05                     # mm: the grid the axes are looked up in
ENDS_WITH_WALL = ("Through", "Up to Next")
_done = {}                      # (document, body) -> (what it was worked out from, {pattern: [CopyThread]})
_look = None                    # while one_look() runs: {(document, body): what in_body gave}
_own = set()                    # the SWStyleKind of FreeWorks' own patterns
_fw_log = holethreads._fw_log


def enabled():
    try:
        return App.ParamGet(holethreads.PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return True


class CopyThread(holethreads.HoleThread):
    """The thread of one copy: hole is the pattern, seed the thread it is a copy of. What it says of itself (standard,
    size, class, end) is the seed's, its place its own. The callout stays with the seed."""
    WithCallout = False
    Callout = ""

    def __init__(self, pattern, key, line, seed):
        self.hole, self.key, self.ThreadInfo, self.seed = pattern, key, line, seed

    Standard = property(lambda self: self.seed.Standard)
    Size = property(lambda self: self.seed.Size)
    EndCondition = property(lambda self: self.seed.EndCondition)
    Diameter = property(lambda self: self.seed.Diameter)
    ThreadClass = property(lambda self: getattr(self.seed, "ThreadClass", ""))


# --------------------------------------------------------------------------- where the copies are
def is_pattern(obj):
    if obj.TypeId in STOCK:
        return True
    kind = getattr(obj, "SWStyleKind", "")
    if not kind:
        return False
    if not _own:
        from . import chainpattern, patterns
        _own.update(spec.internal for spec in patterns.ALL)
        _own.add(chainpattern.KEY)
    return kind in _own


def _matrices(pattern):
    """[(instance, Matrix)] of the copies, in the body's coordinates."""
    from . import patterns, refpattern
    if pattern.TypeId == "PartDesign::MultiTransform":
        out = [App.Matrix()]
        for step in pattern.Transformations:
            out += [m.multiply(done) for _key, m in _matrices(step) for done in out]
        return [(str(number), m) for number, m in enumerate(out[1:], start=2)]
    if pattern.TypeId in STOCK or pattern.SWStyleKind == patterns.MIRROR.internal:
        found = refpattern.moves(pattern)[1]
    else:
        found = [("%d,%d" % key, place) for key, place in patterns.places(pattern)]
    return [(key, m if isinstance(m, App.Matrix) else m.toMatrix()) for key, m in found]


def _whole(pattern):
    return getattr(pattern, "TransformMode", "") == "Whole shape" or bool(getattr(pattern, "Whole", False))


def _tools(pattern):
    """(the shapes of what is patterned, [the patterns and mirrors among it])."""
    from . import patterns
    shapes, nested = [], []
    todo = patterns.with_own_ends(list(getattr(pattern, "Originals", None) or []) +
                                  list(getattr(pattern, "Features", None) or []))
    for feature in todo:
        if patterns.is_copier(feature):
            nested.append(feature)
            todo += [f for f in getattr(feature, "Originals", None) or getattr(feature, "Features", None) or []
                     if f not in todo]
        elif hasattr(feature, "AddSubShape"):
            # (a fillet's is the whole part)
            if not patterns.is_dressup(feature) and not feature.AddSubShape.isNull():
                shapes.append(patterns._tool_shape(feature))
    base = pattern.BaseFeature
    if base is not None:
        shapes += patterns._bodies(pattern, base.Shape)
    return shapes, nested


# --------------------------------------------------------------------------- the round walls
class _Lines:
    """Things on straight lines in space, found again by the line."""

    def __init__(self):
        self.cells = {}

    @staticmethod
    def _foot(point, axis):
        """The point of the line nearest the origin, the same for every point and either way along it."""
        return point - axis * point.dot(axis)

    def add(self, point, axis, thing):
        foot = self._foot(point, axis)
        cell = tuple(math.floor(x / CELL) for x in foot)
        self.cells.setdefault(cell, []).append((foot, axis, thing))

    def on(self, point, axis):
        foot = self._foot(point, axis)
        cells = [()]
        for x in foot:
            low, high = math.floor((x - 10 * TOL) / CELL), math.floor((x + 10 * TOL) / CELL)
            cells = [c + (i,) for c in cells for i in range(low, high + 1)]
        return [thing for cell in cells for at, way, thing in self.cells.get(cell, ())
                if abs(abs(way.dot(axis)) - 1.0) < 1e-7 and (at - foot).Length < 10 * TOL]


class _Walls(_Lines):
    """The cylinders and cones of some shapes."""

    def __init__(self, shapes, radii, cones):
        _Lines.__init__(self)
        for shape in shapes:
            for face in shape.Faces:
                surface = face.Surface
                kind = type(surface).__name__
                if kind == "Cylinder" and any(abs(surface.Radius - r) < TOL for r in radii):
                    self.add(V(surface.Center), V(surface.Axis), (surface.Radius, face))
                elif kind == "Cone" and cones:
                    self.add(V(surface.Apex), V(surface.Axis), (None, face))

    def runs(self, start, direction, radius, apex):
        """[[from, to]] of the walls along the thread, measured from its start. Walls that carry on from each other are
        one."""
        spans = sorted(holethreads._span(face, start, direction) for r, face in self.on(start, direction)
                       if (r is None) == (apex is not None) and
                       (abs(r - radius) < TOL if apex is None else
                        holethreads.same_apex((V(face.Surface.Apex) - start).dot(direction), apex)))
        out = []
        for low, high in spans:
            if out and low <= out[-1][1] + TOL:
                out[-1][1] = max(out[-1][1], high)
            else:
                out.append([low, high])
        return out


def _reached(runs, length):
    return [run for run in runs if run[0] < length - TOL and run[1] > TOL]


def _place(info):
    """(where the thread starts, which way it runs, its radius there, how far from there it closes or None)."""
    return V(*info["centre"]), V(*info["direction"]), info["radius"], \
        holethreads.apex_of(info["radius"], info.get("taper"))


def _fitted(info, seed_runs, runs):
    """(from, to) of a copy's thread along the seed's, for the wall the copy has. None: it has none."""
    length = info["length"]
    here, there = _reached(seed_runs, length), _reached(runs, length)
    if not there:
        return None
    if not here:
        return max(0.0, there[0][0]), min(length, there[-1][1])
    low, high = 0.0, length
    if abs(there[0][0] - here[0][0]) > TOL:
        # the thread starts where the wall does; a wall that starts further out takes it along when the seed's did
        starts_with_wall = here[0][0] > -TOL and info["end"] in ENDS_WITH_WALL
        low = there[0][0] if starts_with_wall else max(0.0, there[0][0])
    if info["end"] in ENDS_WITH_WALL:
        if abs(there[0][1] - here[0][1]) > TOL:
            high = there[0][1]
    elif there[-1][1] < length - TOL and abs(there[-1][1] - here[-1][1]) > TOL:
        high = there[-1][1]
    return (low, high) if high - low > TOL else None


# --------------------------------------------------------------------------- the threads
def _read(thread):
    info = json.loads(thread.ThreadInfo)
    info["end"] = str(thread.EndCondition)
    return info


def _copies(pattern, threads, taken):
    """The threads of a pattern's copies. threads: [(thread, its info)] of the body, the ones of the patterns before
    this one too; taken: the lines that have a thread already."""
    shapes, nested = _tools(pattern)
    radii = {round(info["radius"], 6) for _t, info in threads}
    cones = any(info.get("taper") for _t, info in threads)
    mine = threads
    if not _whole(pattern):
        made = _Walls(shapes, radii, cones)
        mine = [(t, info) for t, info in threads
                if holethreads.feature_of(t) in nested or _reached(made.runs(*_place(info)), info["length"])] if shapes or nested else []
    if not mine:
        return []
    walls = _Walls([pattern.Shape], {round(info["radius"], 6) for _t, info in mine}, cones)
    seeds = [(t, info, walls.runs(*_place(info))) for t, info in mine]
    out = []
    for key, matrix in _matrices(pattern):
        turn = App.Matrix(matrix)
        turn.A14 = turn.A24 = turn.A34 = 0.0
        for thread, info, seed_runs in seeds:
            centre, direction, radius, apex = _place(info)
            centre, direction = matrix.multVec(centre), turn.multVec(direction).normalize()
            fit = _fitted(info, seed_runs, walls.runs(centre, direction, radius, apex))
            if fit is None:
                continue
            low, high = fit
            start = centre + direction * low
            if any(_same_wall(start, direction, high - low, radius, other) for other in taken.on(start, direction)):
                continue
            taper = info.get("taper", 0.0)
            copy = dict(info, centre=holethreads._round(start), direction=holethreads._round(direction),
                        radius=round(radius + taper * low, 9), other=round(info["other"] + taper * low, 9),
                        length=round(high - low, 9))
            taken.add(start, direction, (start, direction, high - low, radius))
            out.append((CopyThread(pattern, "%s/%s" % (key, thread.Name), json.dumps(copy), thread), copy))
    return out


def _same_wall(start, direction, length, radius, other):
    """Whether another thread is on the same stretch of the same wall."""
    start2, direction2, length2, radius2 = other
    a = (start2 - start).dot(direction)
    b = a + length2 * (1 if direction2.dot(direction) > 0 else -1)
    return abs(radius2 - radius) < TOL and min(a, b) < length - TOL and max(a, b) > TOL


@contextmanager
def one_look():
    """Each body is read once in here, for code that asks every object for its threads and changes nothing meanwhile.
    Without it each pattern reads the whole body again: 0.2 s with 300 features and 50 patterns, and the model view
    looks every 0.4 s."""
    global _look
    if _look is not None:
        yield
        return
    _look = {}
    try:
        yield
    finally:
        _look = None


def in_body(body):
    """{pattern's name: its copies' threads} of the patterns and mirrors in a body."""
    key = (body.Document.Name, body.Name)
    if _look is None:
        return _in_body(body, key)
    if key not in _look:
        _look[key] = _in_body(body, key)
    return _look[key]


def _in_body(body, key):
    threads, made = [], []
    if enabled():
        group = list(body.Group)
        tip = group.index(body.Tip) if body.Tip in group else len(group)
        for index, obj in enumerate(group):
            if index > tip:
                break
            if getattr(obj, "Suppressed", False) or "Invalid" in obj.State:
                continue
            if getattr(obj, "SWStyleKind", "") in ("CosmeticThread", holethreads.KIND):
                threads += holethreads.of(obj)
            elif is_pattern(obj) and getattr(obj, "Propagate", True):
                made.append(obj)
    if not threads or not made:
        _done.pop(key, None)
        return {}
    now = ([(t.Name, t.ThreadInfo, str(t.EndCondition)) for t in threads],
           [(p, p.Shape.hashCode(), group.index(p)) for p in made])
    last = _done.get(key)
    if last is not None and last[0] == now:
        return last[1]
    for old in [k for k in _done if k[0] not in App.listDocuments()]:
        del _done[old]
    order = {obj: index for index, obj in enumerate(group)}
    known, taken, found = [(t, _read(t)) for t in threads], _Lines(), {}
    for _thread, info in known:
        start, direction, radius, _apex = _place(info)
        taken.add(start, direction, (start, direction, info["length"], radius))
    for pattern in made:
        try:
            # a body is copied as it stands before the pattern; a thread put on a seed later is the seed's all the same
            before = [(t, info) for t, info in known
                      if order[holethreads.feature_of(t)] < order[pattern]] if _whole(pattern) else known
            copies = _copies(pattern, before, taken)
        except Exception as error:
            holethreads._fw_log("threadcopies.py:%s" % pattern.TypeId, error)
            copies = []
        known += copies
        found[pattern.Name] = [thread for thread, _info in copies]
    _done[key] = (now, found)
    return found


def of(pattern):
    """The threads of the copies of a pattern or mirror ([] for any other object)."""
    if not is_pattern(pattern):
        return []
    body = pattern.getParentGeoFeatureGroup()
    if getattr(body, "TypeId", "") != "PartDesign::Body":
        return []
    return list(in_body(body).get(pattern.Name, ()))
