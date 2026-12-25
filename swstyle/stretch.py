# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Stretch Entities PropertyManager.

Pick the sketch entities and points to stretch, usually with a box. Entities picked whole move;
an entity with only some of its points picked stretches: those points move and the others stay
where they are. Relations are kept. Dimensions that the stretch changes take their new values,
as in SolidWorks. Parameters: From/To (pick a base point, then the point to send it to) or X/Y
(the distances), and Repeat stretches the same distance again. The check keeps it, one Undo;
the cross takes it back.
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

import FreeCAD as App
import FreeCADGui as Gui

from . import contextbar, dimtools, relationspm, sketchmove, sketchtoolpm

START, END, MID = 1, 2, 3
TOLERANCE = 1e-4


def _points_of(geo):
    """The points that move a whole entity: a circle or an ellipse by its centre (its edge
    would change the size), a line by its ends, an arc by its ends and centre."""
    kind = dimtools._kind(geo)
    if kind in ("circle", "ellipse"):
        return (MID,)
    if kind == "point":
        return (START,)
    if kind in ("arc", "conic_arc"):
        return (START, END, MID)
    return (START, END)


def moving_points(sketch, entities, points):
    """{(geo, pos)} that move: every point of the entities picked whole, the points picked, and
    all of an entity whose ends are both picked."""
    out = set()
    geometry = sketch.Geometry
    for g in entities:
        if 0 <= g < len(geometry):
            out.update((g, p) for p in _points_of(geometry[g]))
    out.update((g, p) for g, p in points if g >= 0)
    for g, geo in enumerate(geometry):
        ends = _points_of(geo)
        if START in ends and END in ends and (g, START) in out and (g, END) in out:
            out.update((g, p) for p in ends)
    return out


def _joined(c):
    """The relation holds two points together: Coincident, and Tangent or Perpendicular between two ends."""
    return c.Type == "Coincident" or c.Type in ("Tangent", "Perpendicular") and c.FirstPos and c.SecondPos


def _with_coincident(sketch, moving):
    """The moving points and every point coincident with one: the same point to SolidWorks."""
    pairs = [((c.First, c.FirstPos), (c.Second, c.SecondPos)) for c in sketch.Constraints
             if _joined(c)]
    out = set(moving)
    grown = True
    while grown:
        grown = False
        for a, b in pairs:
            if (a in out) != (b in out):
                out.add(b if a in out else a)
                grown = True
    return out


_LINES = (("DistanceX", "Vertical"), ("DistanceY", "Horizontal"))


def _together(sketch, kind, line):
    """find((geometry, point)): the same answer for points that Coincident, and level or upright lines, keep at one x
    (kind DistanceX, line Vertical) or one y (DistanceY, Horizontal). None stands for what can't move: origin and model."""
    up = {}

    def find(p):
        while p in up:
            p = up[p]
        return p

    def join(p, q):
        p, q = [None if x is not None and x[0] < 0 else x for x in (p, q)]
        p, q = find(p), find(q)
        if p != q:
            up[q if p is None else p] = p if p is None else q
    for c in sketch.Constraints:
        first, second = (c.First, c.FirstPos), (c.Second, c.SecondPos)
        if _joined(c) and first[1] and second[1]:
            join(first, second)
        elif c.Type == line and first[1] == 0 and c.Second <= -2000:
            join((c.First, START), (c.First, END))
        elif c.Type == line and first[1] and second[1]:
            join(first, second)
    return find


def _go_along(sketch, moving, offset):
    """The points that a level or upright line takes along with the moving ones."""
    out = set()
    points = [(g, p) for g, geo in enumerate(sketch.Geometry) for p in _points_of(geo)]
    for (kind, line), way in zip(_LINES, (offset.x, offset.y)):
        if abs(way) > 1e-9:
            find = _together(sketch, kind, line)
            groups = {find(gp) for gp in moving} - {None}
            out.update(gp for gp in points if find(gp) in groups)
    return out


def _linked(sketch, moving):
    """The geometries that relations tie to the moving points, straight or through others. Nothing else can move."""
    beside = {}
    for c in sketch.Constraints:
        refs = [g for g in sketchmove._refs(c) if g >= 0]
        for g in refs:
            beside.setdefault(g, set()).update(refs)
    todo = [g for g, _p in moving]
    out = set(todo)
    while todo:
        new = beside.get(todo.pop(), set()) - out
        out |= new
        todo += new
    return out


def _sizes(sketch, moving):
    """What must not shrink to nothing: the radius of an arc, the length of a line that is not itself stretched."""
    own = {g for g, _p in moving}
    return {g: geo.Radius if hasattr(geo, "Radius") else (geo.EndPoint - geo.StartPoint).Length
            for g, geo in enumerate(sketch.Geometry)
            if hasattr(geo, "Radius") or g not in own and geo.TypeId == "Part::GeomLineSegment"}


def _mirror_lines(sketch, moving):
    """The mirror lines with a point that is stretched on one side only: its partner on the other side follows."""
    own = {g for g, _p in moving}
    return {c.Third for c in sketch.Constraints if c.Type == "Symmetric" and c.ThirdPos == 0 and c.Third not in own
            and ((c.First, c.FirstPos) in moving) != ((c.Second, c.SecondPos) in moving)}


def _add_all(sketch, wanted, moving=()):
    """Adds the temporary distances that hold: several at once, fewer when they don't all fit, down to one.
    FreeCAD's solver may also meet them with arcs of no size (a slot shrunk to a line) or a mirror line of no
    length, where nothing solves afterwards: the sketch then goes back to how it was, and they don't fit."""
    from . import geomkeep
    free, bad = dimtools.state(sketch)
    if bad:
        return
    at, many, stale, sizes = 0, max(1, len(wanted)), False, _sizes(sketch, moving)
    while at < len(wanted) and free > 0:
        some = wanted[at:at + many]
        first = len(sketch.Constraints)
        shape = geomkeep.read(sketch) if sizes else None
        try:
            sketch.addConstraint(some)
            after, bad = dimtools.state(sketch)
            good = not bad and sketch.solve() == 0 and free - after == len(some)
        except Exception as _fw_err:
            _fw_log("stretch.py:add", _fw_err)
            good = False
        lost = any(now < 1e-3 * sizes[g] for g, now in _sizes(sketch, moving).items())
        if good and not lost:
            free, stale = after, False
            at += len(some)
            many *= 2
            continue
        dimtools._drop(sketch, range(first, len(sketch.Constraints)))
        if lost:
            sketch.Geometry = shape
        stale = True
        if len(some) > 1:
            many = max(1, len(some) // 2)
        else:
            at += 1         # the sketch's own relations say it already, or forbid it
    if stale:
        sketch.solve()


def _send(sketch, moving, offset):
    """The moving points go to their new places and every other point stays (SOLIDWORKS' Stretch leaves what was not
    picked where it is): temporary horizontal and vertical distances from the origin, first for a mirror line (a free
    one could go far away while the copy on its other side follows), next for the points that move, then for the ends
    of the rest, last for the centres of arcs that keep both ends. What goes along by a relation needs none, and one
    that the relations forbid is left out."""
    import Sketcher
    geometry = sketch.Geometry
    places = {(g, p): App.Vector(sketch.getPoint(g, p)) for g, geo in enumerate(geometry) for p in _points_of(geo)}
    find = {kind: _together(sketch, kind, line) for kind, line in _LINES}
    done = {kind: {None} for kind in find}
    arcs = {g for g, geo in enumerate(geometry) if len(_points_of(geo)) == 3}
    bent = {g for g, p in moving if g in arcs}
    linked = _linked(sketch, moving)
    rest = [gp for gp in places if gp not in moving and gp[0] in linked]
    sent = [gp for gp in sorted(moving) if gp in places]
    first = len(sketch.Constraints)
    mirrors = _mirror_lines(sketch, moving)
    for points, by in (([gp for gp in rest if gp[0] in mirrors], App.Vector()), (sent, offset),
                       ([gp for gp in rest if gp[1] != MID or gp[0] not in arcs], App.Vector()),
                       ([gp for gp in rest if gp[1] == MID and gp[0] in arcs - bent], App.Vector())):
        wanted = []
        for gp in points:
            p = places[gp] + by
            for kind, value in (("DistanceX", p.x), ("DistanceY", p.y)):
                group = find[kind](gp)
                if group in done[kind]:
                    continue
                done[kind].add(group)
                wanted.append(Sketcher.Constraint(kind, -1, 1, gp[0], gp[1], value))
        _add_all(sketch, wanted, moving)
    dimtools._drop(sketch, range(first, len(sketch.Constraints)))


def stretch(sketch, entities, points, offset):
    """Moves the points by offset (sketch coordinates) with the relations kept; dimensions that
    the stretch changes take their new values. Returns the points that could not follow."""
    moving = moving_points(sketch, entities, points)
    if not moving:
        return []
    moving_too = _with_coincident(sketch, moving)
    touched = {g for g, _p in moving_too | _go_along(sketch, moving_too, offset) if g >= 0}
    toggled = []
    for i, c in enumerate(sketch.Constraints):
        if c.Type not in relationspm.DIMENSIONS or not c.Driving:
            continue
        if any(r in touched for r in sketchmove._refs(c)):
            toggled.append(i)
    before = {gp: App.Vector(sketch.getPoint(*gp)) for gp in moving}
    sizes, formulas = sketch.Constraints, {path.lstrip("."): text for path, text in sketch.ExpressionEngine}
    for i in toggled:
        sketch.setDriving(i, False)         # its equation goes with that
    sketch.solve()
    _send(sketch, moving_too, App.Vector(offset.x, offset.y, 0))
    for i in toggled:
        sketch.setDriving(i, True)
    for i in toggled:                       # a size that is what it was keeps its equation
        text = formulas.get("Constraints.%s" % sizes[i].Name if sizes[i].Name else "Constraints[%d]" % i)
        if text is not None and abs(sketch.Constraints[i].Value - sizes[i].Value) < 1e-6:
            sketch.setExpression("Constraints[%d]" % i, text)
    sketch.solve()
    stuck = []
    for gp, p in before.items():
        if (App.Vector(sketch.getPoint(*gp)) - (p + offset)).Length > TOLERANCE:
            stuck.append(gp)
    return stuck


class StretchPage(sketchmove.MovePage):
    TITLE = "Stretch"
    VERB = "Stretch"
    ICON = "SKETCH_STRETCH_ENTITIES"
    PIXMAP = "Sketcher_Translate"
    TRANSACTION = "Stretch Entities"
    POINT = "Base point"

    def build(self):
        self.points_picked = []          # (geo, pos)
        self._rows = []                  # the list's rows: a geometry number, or (geo, pos)
        super().build()
        self.keep.hide()                 # SolidWorks' Stretch always keeps the relations
        if self.entities or self.points_picked:
            self.activate("base")        # picked before the command: the base point comes next
        self.show_note("" if self.entities or self.points_picked else
                       "Pick the entities and points to stretch, or drag a box round them.")

    def _activate(self, base):
        self.activate("base" if base else "entities")

    # only the Base point box takes the point here: a click on a point is one more point to stretch
    base_active = property(lambda self: self.active == "base" and self.from_to.isChecked())

    def adds(self, item):
        return self.active == "entities"

    def _take_out(self, row):
        """The rows are the entities and the points in the order they were picked."""
        rows = getattr(self, "_rows", [])
        if 0 <= row < len(rows):
            what = rows.pop(row)
            (self.points_picked if isinstance(what, tuple) else self.entities).remove(what)
            self.list.takeItem(row)
            self.activate("entities")
            self.changed()

    def _take_all_out(self):
        self.points_picked, self._rows = [], []
        super()._take_all_out()

    def picked(self, sub):
        item = sketchtoolpm.item_of(self.sketch, sub)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("stretch.py:176", _fw_err)
        if item is None or getattr(self, "_point_click", False):
            return
        if self.wants_point():
            if item.pos in (START, END, MID) or item.geo < 0 or dimtools._kind(self.sketch.Geometry[item.geo]) == "point":
                self.point_picked(self.sketch.getPoint(item.geo, item.pos if item.pos else START), item)
            # fix288: a click on a line gives the point under the pointer (as Move), not the line's start
            return
        if item.geo < 0:
            return
        if item.pos in (START, END, MID):
            if dimtools._kind(self.sketch.Geometry[item.geo]) == "point":
                if item.geo in self.entities:
                    return
                self.entities.append(item.geo)
                self._rows.append(item.geo)
                self.list.addItem(relationspm._entity_names(self.sketch.Geometry)[item.geo])
            else:
                key = (item.geo, item.pos)
                if key in self.points_picked:
                    return
                self.points_picked.append(key)
                self._rows.append(key)
                self.list.addItem(sketchtoolpm.point_name(self.sketch, *key))
        else:
            if item.geo in self.entities:
                return
            self.entities.append(item.geo)
            self._rows.append(item.geo)
            self.list.addItem(relationspm._entity_names(self.sketch.Geometry)[item.geo])
        self.show_note("")
        self.changed()

    def _after_kept(self):
        super()._after_kept()       # the next stretch starts at its base point

    def wants_point(self):
        return self.base_active and self.from_to.isChecked() and self._to_point is None

    def point_picked(self, point, item):
        super().point_picked(point, item)
        self.activate("base" if self._to_point is None else "entities")

    def changed(self, *args):
        if self._filling:
            return
        self.undo_work()
        if not (self.entities or self.points_picked) or not self.ready():
            return
        offset = self.placement().Base * self.times
        if offset.Length < 1e-9:
            return                       # nothing to do: an empty history entry would stay behind
        self.begin()
        try:
            stuck = stretch(self.sketch, self.entities, self.points_picked, offset)
        except Exception as error:
            self.show_note("Could not stretch: %s" % error, True)
            return
        sketchtoolpm._refresh(self.sketch)
        bad = list(self.sketch.ConflictingConstraints) + list(self.sketch.RedundantConstraints)
        if bad:
            self.show_note("This over-defines the sketch.", True)
        elif stuck:
            self.show_note("Some points could not move: relations hold them.", True)
        else:
            self.show_note("")


class _Command:
    def GetResources(self):
        return {"Pixmap": "Sketcher_Translate", "MenuText": "Stretch Entities",
                "ToolTip": "Stretches sketch entities: the points picked move, the rest stay, relations kept",
                "CmdType": "ForEdit"}

    def IsActive(self):
        return contextbar.sketch_in_edit() is not None

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is not None:
            sketchtoolpm.open_page(StretchPage(sketch))


def register():
    if "SWStyle_StretchEntities" not in Gui.listCommands():
        Gui.addCommand("SWStyle_StretchEntities", _Command())
