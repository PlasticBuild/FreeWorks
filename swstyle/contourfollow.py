# SPDX-License-Identifier: LGPL-2.1-or-later
"""A picked area of a sketch (Selected Contours) stays the same area when a size changes.

An area pick is kept as a point in the sketch ("R:x,y"). When a size moves the area away from that point, another area
can lie there, and the feature was made from that one without a word: a connecting rod got its bore filled and lost the
ring round it. SOLIDWORKS knows a contour by the sketch entities around it.

So the area of each pick is remembered by its border: the sketch's lines and arcs (by their geometry id) and the side
of each on which the area lies. After a change the area with the same border is the picked one, and the point of the
pick moves into it. When no area has that border any more (a line that ended on a circle now cuts a sliver off it), the
areas that were beside the picked one, and those on the other side of one of its lines, are left out. So are those that
lie in other closed outlines of the sketch than the picked one: "in the plate and the slot, not in the bore" stays what it
is, whatever the sizes. Of the others the picked one is the one that is clearly most like it, by the length of the lines
around it. When none is, as when a new line cuts the area in two halves, or the area is gone, the person is asked. The
point decides only when all the lines are new.

The points are right for the sketch they are saved with, so the borders are read again from the sketch as it was opened.
Only when a picked area is missing are the borders saved with the file (saved(), in the Proxy): its point then lies in
some other area, which must not be taken for it at the next rebuild. The borders are kept with the helper's Proxy, by the text of the pick, so that Undo and
Cancel, which put an old point back, find the same area. An area can also become another one round the same point (a line
beside it is deleted): so when a drawing comes back as it was, its picks have the borders they had in it.

Switch: Mod/FreeWorks ContourAreasFollow (default on); FW_CONTOUR_FOLLOW=0/1 wins.
"""
import os

import FreeCAD as App
import Part

V = App.Vector
_FW_SEEN = set()
MOST = 400          # lines and arcs in the sketch: with more, the point decides
KEEP = 64           # picks remembered for one feature
STATES = 24         # drawings remembered for one feature: Undo, Redo and Cancel bring one of them back
ALIKE = 0.5         # how much of the border, by length, must be the same when lines were added or taken away
CLEAR = 0.15        # and how much more of it than in the next best area
GONE = "The sketch no longer has one of the picked contours. Edit the feature and pick the contour again."


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def on():
    flag = os.environ.get("FW_CONTOUR_FOLLOW")
    if flag in ("0", "1"):
        return flag == "1"
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ContourAreasFollow", True)


class _Drawn:
    """The curves of a sketch at one moment: [(id, curve)], in its own plane."""

    def __init__(self, sketch):
        self.curves = [("g%d" % sketch.getGeometryId(i), g) for i, g in enumerate(sketch.Geometry)
                       if not sketch.getConstruction(i) and g.TypeId != "Part::GeomPoint"]
        self.curves += [("x%d" % i, g) for i, g in enumerate(list(sketch.ExternalGeo)[2:])]
        self.text = [(name, g.TypeId, g.Content) for name, g in self.curves]
        self.loops = None

    def same(self, other):
        return self.text == other.text

    def areas(self):
        """[_Area] the sketch's lines enclose (the same ones as contours.regions)."""
        edges, ids = [], []
        for name, curve in self.curves:
            try:
                found = curve.toShape().Edges
            except Exception:
                continue
            if name[0] == "x":
                found = [e for e in found if e.BoundBox.ZLength < 1e-7 and abs(e.BoundBox.ZMin) < 1e-7]
            edges += found
            ids += [name] * len(found)
        if not edges or len(edges) > MOST:
            return []
        box = App.BoundBox()
        for e in edges:
            box.add(e.BoundBox)
        m = max(box.DiagonalLength * 0.1, 1.0)
        big = Part.makePlane(box.XLength + 2 * m, box.YLength + 2 * m, V(box.XMin - m, box.YMin - m, 0))
        pieces, images = big.generalFuse(edges)
        owner = {}
        for name, made in zip(ids, images[1:]):
            for piece in made:
                for e in piece.Edges:
                    owner.setdefault(e.hashCode(), []).append((e, name))
        faces = pieces.Faces
        beside = {}                     # how many pieces an edge has: one when a line only sticks into a piece
        for f in faces:
            for e in f.Edges:
                beside[e.hashCode()] = beside.get(e.hashCode(), 0) + 1
        corners = [v.Point for v in big.Vertexes]
        return [_Area(f, owner, beside, self) for f in faces
                if not any(v.Point.distanceToPoint(c) < 1e-7 for v in f.Vertexes for c in corners)]

    def outlines(self):
        """{ids of its curves: (face, box)} of each closed outline in the sketch. Not the ones that branch or cross themselves."""
        if self.loops is None:
            self.loops, ends, open_ones = {}, {}, {}
            for name, curve in self.curves:
                try:
                    shape = curve.toShape()
                    if shape.isClosed():
                        self._closed(frozenset((name,)), Part.Face(Part.Wire(shape)))
                        continue
                    open_ones[name] = shape
                    for v in shape.Vertexes:
                        x, y = round(v.Point.x * 1e5), round(v.Point.y * 1e5)
                        near = (row for i in (x, x - 1, x + 1) for j in (y, y - 1, y + 1) for row in ends.get((i, j), ()))
                        names = next((names for at, names in near if at.distanceToPoint(v.Point) < 1e-6), None)
                        if names is None:
                            names = []
                            ends.setdefault((x, y), []).append((V(v.Point), names))
                        names.append(name)
                except Exception:
                    continue
            meet = [names for rows in ends.values() for _at, names in rows]
            beside = {name: set() for name in open_ones}
            for names in meet:
                for name in names:
                    beside[name].update(names)
            branched = {name for names in meet if len(names) != 2 for name in names}
            left = set(open_ones)
            while left:
                loop, more = set(), [next(iter(left))]
                while more:
                    name = more.pop()
                    if name not in loop:
                        loop.add(name)
                        more += beside[name]
                left -= loop
                if loop & branched:
                    continue
                try:
                    face = Part.Face(Part.Wire(Part.__sortEdges__([open_ones[name] for name in loop])))
                    if face.isValid():
                        self._closed(frozenset(loop), face)
                except Exception:
                    continue
        return self.loops

    def _closed(self, loop, face):
        box = face.BoundBox
        box.enlarge(1e-6)
        self.loops[loop] = face, box


class _Kept:
    """What the file says of a picked area that was missing when it was saved: as an _Area, for _elsewhere() only."""

    def __init__(self, lies):
        self.lies = lies

    def within(self):
        return self.lies


class _Area:
    """One area. border: {(id of the curve, True when the area is to the left of it): its share of the whole length}."""

    def __init__(self, face, owner, beside, drawn):
        self.face = face
        self.drawn = drawn
        self.lies = None
        self.box = face.BoundBox
        ahead = face.Orientation
        self.border = {}
        for e in face.Edges:
            if beside[e.hashCode()] > 1:
                for side in {(name, e.Orientation == ahead) for x, name in owner.get(e.hashCode(), ()) if x.isSame(e)}:
                    self.border[side] = self.border.get(side, 0.0) + e.Length
        whole = sum(self.border.values()) or 1.0
        for side in self.border:
            self.border[side] /= whole

    def within(self):
        """{ids of a closed outline: True when the area lies in it}."""
        if self.lies is None:
            spot = _spot(self)
            self.lies = {} if spot is None else {
                loop: box.isInside(spot) and face.isInside(spot, 1e-9, True)
                for loop, (face, box) in self.drawn.outlines().items()}
        return self.lies

    def holds(self, point):
        box = self.box
        return (box.XMin - 1e-6 <= point.x <= box.XMax + 1e-6 and box.YMin - 1e-6 <= point.y <= box.YMax + 1e-6
                and self.face.isInside(point, 1e-6, True))


def _point(pick):
    kind, _, rest = pick.partition(":")
    if kind != "R":
        return None
    x, y = (float(t) for t in rest.split(","))
    return V(x, y, 0)


def _area_at(areas, point):
    hits = [a for a in areas if a.holds(point)]
    return min(hits, key=lambda a: a.face.Area) if hits else None


def _near(areas, point):
    return min(areas, key=lambda a: (not a.holds(point), a.face.distToShape(Part.Vertex(point))[0]))


def _elsewhere(area, picked):
    """area lies in other outlines than the picked one did, of those that both sketches have."""
    was, now = picked.within(), area.within()
    return any(now[loop] != inside for loop, inside in was.items() if loop in now)


def _find(areas, border, others, point, picked):
    """The area with this border now, or None. others: the borders of the areas that were beside it."""
    def of_another(area):
        # more of its sides were around another area than around the picked one: what an edit left of a neighbour
        sides = frozenset(area.border)
        return any(len(sides & other) > len(sides & border.keys()) for other in others)

    def a_larger_piece(area, areas):
        # the picked area is in pieces now, and this one is not the largest
        return any(a.face.Area > area.face.Area and not of_another(a) and a.within() == area.within() for a in areas)

    same = [a for a in areas if a.border.keys() == border.keys()]
    if same and all(_elsewhere(a, picked) for a in same) and any(
            not _elsewhere(a, picked) and a.border.keys() & border.keys() for a in areas):
        same = []                       # its lines go around another area now, and its own one has got a line more or less
    if same:
        area = same[0] if len(same) == 1 else _near(same, point)
        return None if a_larger_piece(area, areas) else area

    def across(area):
        return any((name, not left) in border and (name, left) not in border for name, left in area.border)

    here = _area_at(areas, point)
    alike = []
    for area in areas:
        if frozenset(area.border) in others or across(area) or _elsewhere(area, picked):
            here = None if area is here else here
        else:
            alike.append((sum(min(share, border.get(side, 0.0)) for side, share in area.border.items()), area))
    alike = sorted((row for row in alike if row[0] > 0), key=lambda row: -row[0])
    if not alike:
        return here
    best, area = alike[0]
    clear = len(alike) == 1 or best - alike[1][0] >= CLEAR
    if a_larger_piece(area, [row[1] for row in alike]):
        return None
    return area if clear and (best >= ALIKE or area is here) else None


def _inside(area, point, old_box):
    """A point well inside the area: the old one moved along with it when that fits, else one far from its border."""
    box, enough = area.box, 1e-3 * area.box.DiagonalLength

    def room(p):
        return min(w.distToShape(Part.Vertex(p))[0] for w in area.face.Wires) if area.holds(p) else -1.0

    if old_box.XLength > 1e-9 and old_box.YLength > 1e-9:
        moved = V(box.XMin + (point.x - old_box.XMin) / old_box.XLength * box.XLength,
                  box.YMin + (point.y - old_box.YMin) / old_box.YLength * box.YLength, 0)
        if room(moved) > enough:
            return moved
    n = 14
    grid = [V(box.XMin + (i + 0.5) / n * box.XLength, box.YMin + (k + 0.5) / n * box.YLength, 0)
            for i in range(n) for k in range(n)]
    if len(area.face.Edges) > 40:       # any good point will do
        best = next((p for p in grid if room(p) > enough), grid[0])
    else:
        best = max(grid, key=room)
    return best if room(best) > 0 else _spot(area)


def _spot(area):
    """A point in the area, close to its border."""
    def room(p):
        return min(w.distToShape(Part.Vertex(p))[0] for w in area.face.Wires) if area.holds(p) else -1.0

    box = area.box
    for e in area.face.Edges:           # also in a thin sliver
        middle = (e.FirstParameter + e.LastParameter) / 2
        at, way = e.valueAt(middle), e.tangentAt(middle)
        for side in (V(-way.y, way.x, 0), V(way.y, -way.x, 0)):
            for part in (1e-2, 1e-3, 1e-4):
                p = at + side * (box.DiagonalLength * part)
                if room(p) > 0:
                    return p
    return None


class _Seen:
    """What a helper's Proxy remembers: the sketch as last used, its areas, and the border of each pick."""

    def __init__(self, drawn, opened_with=()):
        self.drawn = drawn
        self.areas = None
        self.borders = {}               # text of the pick -> (border, box of the area, borders of the other areas, the area)
        self.done = None                # the picks as last looked up in this drawing
        self.states = []                # [(drawing, {text of the pick: as in borders})], the last one first
        self.opened_with = [p for p in opened_with if _point(p) is not None]
        self.missing = None             # the picks, while one of them is missing
        self.unsure = None              # the same for a file that does not hold the borders: (drawing, picks) as opened

    def learn(self, pick, areas):
        area = _area_at(areas, _point(pick))
        if area is not None:
            self.keep(pick, area, {frozenset(a.border) for a in areas})

    def keep(self, pick, area, every):
        self.borders.pop(pick, None)
        self.borders[pick] = (area.border, App.BoundBox(area.box), every, area)
        while len(self.borders) > KEEP:
            self.borders.pop(next(iter(self.borders)))

    def note(self, drawn, picks):
        """These picks have these borders in this drawing."""
        known = {pick: self.borders[pick] for pick in picks if pick in self.borders}
        for state in [s for s in self.states if s[0].same(drawn)]:
            self.states.remove(state)
            known = dict(state[1], **known)
        self.states = [(drawn, known)] + self.states[:STATES - 1]

    def back(self, drawn, picks):
        """A drawing that was there before (Undo, Redo, Cancel): its picks have the borders they had in it."""
        for then, known in self.states:
            if then.same(drawn):
                self.borders.update((pick, known[pick]) for pick in picks if pick in known)
                return

    def follow(self, drawn, picks):
        same = drawn.same(self.drawn)
        if same and self.done == picks:
            self.missing = None
            return picks
        if self.unsure:
            if self.unsure[0].same(drawn) and self.unsure[1] == picks:
                raise RuntimeError(GONE)
            self.unsure = None
        if self.opened_with:            # the file's points belong to the sketch as it was opened
            old = self.drawn.areas()
            for pick in self.opened_with:
                self.learn(pick, old)
            self.note(self.drawn, self.opened_with)
            self.opened_with = []
        self.back(drawn, picks)
        now = self.areas if same and self.areas is not None else drawn.areas()
        every = {frozenset(a.border) for a in now}
        out, taken = [], []
        for pick in picks if now else ():
            point = _point(pick)
            if point is None:
                out.append(pick)
                continue
            if pick not in self.borders:
                self.learn(pick, now)
                out.append(pick)
                continue
            border, box, others, picked = self.borders[pick]
            area = _find([a for a in now if a not in taken], border, others, point, picked)
            if area is None:
                self.note(drawn, picks)         # back in this drawing it is missing again, not found by what came later
                self.missing = picks
                raise RuntimeError(GONE)
            taken.append(area)
            if _area_at(now, point) is not area:
                point = _inside(area, point, box) or point
                pick = "R:%.9g,%.9g" % (point.x, point.y)
            self.keep(pick, area, every)
            out.append(pick)
        self.drawn, self.areas, self.done, self.missing = drawn, now, out if now else picks, None
        self.note(drawn, self.done)
        return self.done


def saved(proxy):
    """What the file has to hold: the borders of the picks while one of them is missing, else None."""
    try:
        seen = getattr(proxy, "areas_seen", None)
        if seen is None or not seen.missing:
            return None
        rows = []
        for pick in seen.missing:
            if pick in seen.borders:
                border, box, others, area = seen.borders[pick]
                rows.append([pick, [[name, left, share] for (name, left), share in border.items()],
                             [box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax],
                             [[list(side) for side in other] for other in others],
                             [[sorted(loop), inside] for loop, inside in area.within().items()]])
        return {"missing": rows}
    except Exception as err:
        _fw_log("contourfollow.saved", err)
        return None


def _saved_borders(state):
    return {pick: ({(name, left): share for name, left, share in border}, App.BoundBox(*box),
                   {frozenset((name, left) for name, left in other) for other in others},
                   _Kept({frozenset(loop): inside for loop, inside in lies}))
            for pick, border, box, others, lies in state["missing"]}


def remember(helper, state=None):
    """Called when a file was opened: its picks belong to the sketch as it is now, or one of them was missing (state, from saved())."""
    try:
        if on() and helper.Sketch is not None and any(p.startswith("R:") for p in helper.Picks):
            drawn = _Drawn(helper.Sketch)
            if isinstance(state, dict) and state.get("missing"):
                helper.Proxy.areas_seen = seen = _Seen(drawn)
                seen.borders = _saved_borders(state)
                seen.missing = list(helper.Picks)
            elif "Invalid" in helper.State and GONE in helper.getStatusString():
                helper.Proxy.areas_seen = seen = _Seen(drawn)
                seen.unsure = drawn, list(helper.Picks)
            else:
                helper.Proxy.areas_seen = _Seen(drawn, helper.Picks)
    except Exception as err:
        _fw_log("contourfollow.remember", err)


def follow(helper, sketch, picks):
    """The picks for the sketch as it is now. Those whose area moved away get a new point, also in the helper itself."""
    picks = list(picks)
    proxy = getattr(helper, "Proxy", None)
    if (not on() or not any(p.startswith("R:") for p in picks) or not hasattr(proxy, "__dict__")
            or list(getattr(helper, "Picks", ())) != picks):
        return picks
    try:
        drawn = _Drawn(sketch)
        if getattr(proxy, "areas_seen", None) is None:
            proxy.areas_seen = _Seen(drawn)
        out = proxy.areas_seen.follow(drawn, picks)
    except RuntimeError as err:
        if str(err) == GONE:
            raise
        _fw_log("contourfollow.follow", err)
        return picks
    except Exception as err:
        _fw_log("contourfollow.follow", err)
        return picks
    if out != picks:
        helper.Picks = out
    return out


__all__ = ["on", "remember", "follow"]
