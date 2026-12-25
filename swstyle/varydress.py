# SPDX-License-Identifier: LGPL-2.1-or-later
"""Fillets, chamfers, drafts and domes on the features to pattern, where every instance has other dimensions.

A copy of a rounded boss can't follow a changed size: the rounding has to be made again on the instance. The edges of the fillet are
looked up once on the seed made again as it is, by the names of its elements. The same steps make the changed seed, so the
edge of that name is the same one there, also when the sketch's order of size changes.

A rounding on the boss's own corners is made on the instance alone. One where it stands on the part, or at the rim of a hole, needs
the part: the instance is joined to it, rounded, and what the part got and lost by that is the copy.

A draft leans walls of the instance: it is made first, by FreeCAD in a hidden document, and the fillets find their edges on
what comes out. A dome is made on the face of the instance that has the name of the one it is on.
"""
import hashlib

import FreeCAD as App
import Part

from . import filletrescue

V = App.Vector
DRAFT = "PartDesign::Draft"
SIZE = {"PartDesign::Fillet": "Radius", "PartDesign::Chamfer": "Size", DRAFT: "Angle"}
NEAR = 1e-5


def _is_dome(feature):
    return getattr(feature, "SWStyleKind", "") == "Dome"


def size(feature):
    """The name of its one dimension, None for a feature of another kind."""
    return "Distance" if _is_dome(feature) else SIZE.get(feature.TypeId)


def takes(feature):
    """A fillet with one radius, a chamfer with one distance (the Chamfer page makes those as a distance and 45 degrees), a
    draft from a neutral plane, a dome with a distance."""
    if _is_dome(feature):
        return not feature.Constraint and not feature.Direction
    if feature.TypeId == DRAFT:
        return bool(feature.NeutralPlane) and not feature.PullDirection and not any(
            sub and not sub.rsplit(".", 1)[-1].lstrip("?").startswith("Face") for sub in feature.NeutralPlane[1])
    if feature.TypeId != "PartDesign::Chamfer":
        return feature.TypeId in SIZE
    kind = str(feature.ChamferType)
    return kind == "Equal distance" or kind == "Distance and Angle" and abs(float(feature.Angle) - 45.0) < 1e-6


def _spots(edge):
    first, last = edge.ParameterRange
    return [edge.valueAt(first + (last - first) * k) for k in (0.08, 0.31, 0.5, 0.74, 0.92)]


def _lies_on(spots, shape):
    return all(shape.distToShape(Part.Vertex(p))[0] < NEAR for p in spots)


def _boxed(shapes):
    """[(face or edge, its box)]: in a big part only those are measured whose box holds the place."""
    out = []
    for shape in shapes:
        box = shape.BoundBox            # of its display mesh when it has one, which cuts curves short (0.8 mm seen)
        box.enlarge(1e-3 + 0.5 * box.DiagonalLength)
        out.append((shape, box))
    return out


def _near(boxed, spots):
    return [shape for shape, box in boxed if all(box.isInside(p) for p in spots)]


def _outside(shape, edge):
    """True for an outside edge, False for an inside one, None when that cannot be told: whether each face goes down from the
    other one's plane there. (filletrescue.convex asks the whole part, which takes long in a big one.)"""
    faces, votes = shape.ancestorsOfType(edge, Part.Face), set()
    if len(faces) != 2:
        return None
    try:
        for k in (0.25, 0.5, 0.75):
            at = edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * k
            p, along, sides = edge.valueAt(at), edge.tangentAt(at), []
            for face in faces:
                normal = face.normalAt(*face.Surface.parameter(p))
                way = normal.cross(along).normalize()
                step = min(1e-3, 0.01 * edge.Length)
                if face.distToShape(Part.Vertex(p + way * step))[0] > 0.01 * step:
                    way = -way
                    if face.distToShape(Part.Vertex(p + way * step))[0] > 0.01 * step:
                        return filletrescue.convex(shape, edge)
                sides.append((normal, way))
            (n1, w1), (n2, w2) = sides
            lean = w1.dot(n2) + w2.dot(n1)
            if abs(lean) < 1e-4:
                return None
            votes.add(lean < 0)
    except Exception:
        return filletrescue.convex(shape, edge)
    return votes.pop() if len(votes) == 1 else None


def _on_surface(spots, surface):
    try:
        return all((surface.projectPoint(p, "NearestPoint") - p).Length < NEAR for p in spots)
    except Exception:
        return False


def _runs_on(a, b):
    """The edges meet, and one goes on in the other's direction."""
    for p in a.ParameterRange:
        for q in b.ParameterRange:
            if (a.valueAt(p) - b.valueAt(q)).Length < NEAR and a.tangentAt(p).cross(b.tangentAt(q)).Length < 1e-4:
                return True
    return False


def _name(shape, element):
    names = shape.ElementReverseMap.get(element)
    return names if isinstance(names, str) or not names else names[0]


def _cut_edges(dress, shape, edges, value):
    """shape with these edges rounded or cut off as dress does it."""
    if value <= 1e-7:
        raise RuntimeError("the size would be %.4g mm" % value)
    if len(shape.Solids) == 1:
        shape = shape.Solids[0]
        all_ = {}
        for e in shape.Edges:
            all_.setdefault(e.hashCode(), []).append(e)
        edges = [next((e for e in all_.get(edge.hashCode(), ()) if e.isSame(edge)), edge) for edge in edges]
    from . import arcfillet         # its guard: at some corners OpenCascade's fillet ends FreeCAD
    try:
        made = arcfillet.make(shape, value, edges) if dress.TypeId == "PartDesign::Fillet" else \
            arcfillet.chamfer(shape, value, edges)
    except Exception:
        made = None
    if made is None or made.isNull() or not made.Solids or not made.isValid():
        raise RuntimeError("%g mm does not fit there" % value)
    return made


def _below(dress):
    """The part that a dress was made on."""
    base = dress.BaseFeature if _is_dome(dress) else dress.Base[0]
    return base.Shape


def _own_face(face, seeds, plain):
    """(seed, name of its face that this face of the part is a piece of), None when it is on none."""
    from . import skinnames
    inside = [skinnames.inner_point(face)]
    for seed in reversed(seeds):
        tool = plain[seed.Name]
        for i, own in enumerate(tool.Faces):
            if _lies_on(inside, own) and _on_wall(face, own):
                name = _name(tool, "Face%d" % (i + 1))
                if name:
                    return seed.Name, name
    return None


class _Dome:
    """The dome feature with another height; on the solid of a cut it goes the other way."""

    def __init__(self, feature, height, turned):
        self.__dict__.update(_feature=feature, Distance=height, Reverse=bool(feature.Reverse) != turned)

    def __getattr__(self, name):
        return getattr(self._feature, name)


def _domed(dress, shape, faces, height, turned):
    """shape with the dome on these faces of it."""
    from . import directfeatures
    if height < 0 or height == 0 and float(dress.Distance):
        raise RuntimeError("the size would be %.4g mm" % height)
    try:
        made = directfeatures.dome_on(_Dome(dress, height, turned), shape, [(dress, face) for face in faces])[0]
    except (ValueError, Part.OCCError):
        made = None
    if made is None or made.isNull() or not made.Solids or not made.isValid():
        raise RuntimeError("a dome of %g mm does not fit there" % height)
    return made


def _outward(face):
    """The way out of the solid at a flat face. (The axis of its surface can go either way on a copy.)"""
    u0, u1, v0, v1 = face.ParameterRange
    return face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)


def _short_names(shape):
    """shape with a short name for each of its names, the same one each time. FreeCAD would number the long ones, anew for each
    draft."""
    out = shape.copy()
    names = {"N" + hashlib.md5(name.encode()).hexdigest()[:12]: element for name, element in shape.ElementMap.items()}
    out.ElementMap = {}
    out.Hasher = None
    out.Tag = 0
    out.ElementMap = names
    return out


def _within(tool, walls, part, axis):
    """(tool, the names of these faces of it) between the ends of the part along axis. A hole through all is much longer than the part, and walls
    that lean would meet each other out there."""
    def ends(shape):
        box = shape.BoundBox
        at = [box.getPoint(i).dot(axis) for i in range(8)]
        return min(at), max(at)
    (low, high), (first, last) = ends(part), ends(tool)
    low, high = low - 0.05, high + 0.05
    if first > low - 1e-3 and last < high + 1e-3:
        return tool, walls
    middle, size = tool.BoundBox.Center, 2.0 * tool.BoundBox.DiagonalLength
    first, last = max(first - 1.0, low), min(last + 1.0, high)
    if last - first < 1e-3:
        return tool, walls
    slab = Part.makeCylinder(size, last - first, middle + axis * (first - middle.dot(axis)), axis)
    short = tool.common(slab)
    if len(short.Solids) != 1 or not short.isValid():
        return tool, walls
    short, found = short.Solids[0], []
    for wall in (tool.getElement(name) for name in walls):
        own = ["Face%d" % (i + 1) for i, f in enumerate(short.Faces) if _on_wall(f, wall) and _lies_on(_wall_spots(f)[:1], wall)]
        if len(own) != 1:
            return tool, walls
        found += own
    return short, found


def _drafted(tool, names, plane, angle, turned, part=None):
    """tool with these faces of it leaning by angle from plane (a point, its axis), with names that stay. part: what the tool
    of a cut is taken from."""
    from . import varyswept
    if abs(angle) < 1e-9:
        raise RuntimeError("the angle would be 0")
    held, walls = _short_names(tool), [tool.ElementMap[name] for name in names]
    if part is not None:
        held, walls = _within(held, walls, part, V(plane[1]).normalize())
    doc = varyswept._document()
    doc.UseHasher = False           # names that can be read, see varyswept._steady
    try:
        source = doc.addObject("Part::Feature", "Source")
        source.Shape = held
        neutral = doc.addObject("Part::Feature", "Neutral")
        neutral.Shape = Part.Face(Part.Plane(*plane), Part.Wire(Part.makeCircle(1.0, *plane)))
        draft = doc.addObject(DRAFT, "Again")
        draft.Refine = False
        draft.Base = source, walls
        draft.NeutralPlane = neutral, ["Face1"]
        draft.Reversed = turned
        draft.Angle = angle
        if abs(float(draft.Angle) - angle) > 1e-9:
            raise RuntimeError("the angle would be %.4g degrees" % angle)
        doc.recompute()
        if "Invalid" in draft.State or draft.Shape.isNull() or not draft.Shape.Solids or not draft.Shape.isValid():
            raise RuntimeError("%g degrees does not fit there" % angle)
        return varyswept._steady(draft.Shape.copy(), source.ID)
    finally:
        varyswept._close(doc)


class Dressing:
    """The fillets, chamfers, drafts and domes among the features to pattern."""

    def __init__(self, seeds, dresses, plain):
        """plain: {seed's name: the seed made again with nothing changed, with its names}."""
        from . import patterns
        self.made = {}                  # a dress -> the faces it made in the part
        self.outer = {}                 # a dress -> {True for an outside edge, False for an inside one}
        order = {f.Name: i for i, f in enumerate(dresses[0].getParentGeoFeatureGroup().Group)}
        self.features = sorted(list(seeds) + list(dresses), key=lambda f: order.get(f.Name, len(order)))
        self.dresses, self.marks = {f.Name for f in dresses}, {}
        self.on_part = False            # a rounding needs the part
        self.of = {}                    # a dress -> the names of the seeds it is on
        self.drafts = []                # (draft, {seed's name: its walls}, its plane, whether it is turned round)
        self.cuts = {f.Name for f in seeds if patterns._subtractive(f)}
        plain = dict(plain)
        for dress in [f for f in self.features if f.Name in self.dresses]:
            if not takes(dress):
                raise RuntimeError("%s: only a fillet with one radius, a chamfer with one distance, a draft from a neutral plane and "
                                   "a dome with a distance can follow the changed dimensions. Take it out of Features to Pattern"
                                   % dress.Label)
            before = [f for f in self.features[:self.features.index(dress)] if f.Name in plain]
            if dress.TypeId == DRAFT:
                self._read_draft(dress, before, plain)
                continue
            if _is_dome(dress):
                self._read_dome(dress, before, plain)
                continue
            below, edges = self._picked(dress)
            marks = [self._own_edge(edge, below, before, plain, patterns) for edge in edges]
            while True:             # the arc between two sides that are rounded already: the fillet runs on along it by itself
                more = [i for i, mark in enumerate(marks) if mark is None and any(
                    other is not None and _runs_on(edges[i], edges[k]) for k, other in enumerate(marks))]
                if not more:
                    break
                for i in more:
                    marks[i] = ()
            earlier = [f for f in self.features[:self.features.index(dress)] if f.Name in self.dresses and f.TypeId != DRAFT]
            marks = [self._rim(edge, below, before, plain, earlier) if mark is None else mark for edge, mark in zip(edges, marks)]
            if not marks or None in marks:
                raise self._elsewhere(dress, "edges")
            self._same(dress, below, edges)
            self.outer[dress.Name] = {_outside(below, edge) for edge in edges}
            marks = [mark for mark in marks if mark]
            self.marks[dress.Name] = marks
            self.of[dress.Name] = {mark[0] for mark in marks} | {mark[2][0] for mark in marks if isinstance(mark[2], tuple)}

    def _elsewhere(self, dress, what):
        return RuntimeError("%s is also on %s that the features to pattern don't have. Add the feature it is on, or "
                            "take %s out" % (dress.Label, what, dress.Label))

    def _not_again(self, dress):
        return RuntimeError("%s can't be made again with other dimensions. Take it out of Features to Pattern" % dress.Label)

    def _read_draft(self, dress, seeds, plain):
        """Looks up the walls and the neutral plane on the seeds, which lean from then on."""
        below, walls = _below(dress), {}
        for sub in dress.Base[1]:
            mark = _own_face(below.getElement(sub.rsplit(".", 1)[-1]), seeds, plain)
            if mark is None:
                raise self._elsewhere(dress, "faces")
            walls.setdefault(mark[0], []).append(mark[1])
        for other, on in self.of.items():
            if on & set(walls):
                raise RuntimeError("%s comes after %s and can't follow the changed dimensions. Take it out of Features to Pattern"
                                   % (dress.Label, next(f.Label for f in self.features if f.Name == other)))
        plane = self._neutral(dress, seeds, plain)
        angle, change = float(dress.Angle), dress.Shape.Volume - below.Volume
        near, tried = 1e-3 * abs(change) + 1e-9 * abs(below.Volume), []
        # (the way the draft itself goes comes first: from a neutral plane half way up both ways give the same volume)
        for turned in (bool(dress.Reversed), not dress.Reversed):
            row = dress, walls, plane, turned
            try:
                now = {name: self._lean(row, name, plain, angle, below) for name in walls}
            except RuntimeError:
                continue
            got = sum((now[name].Volume - plain[name].Volume) * (-1 if name in self.cuts else 1) for name in walls)
            if abs(got - change) <= near:
                break
            tried.append((row, now))
        else:           # a seed that goes out of the part, a hole through all, or stands in it: what the part got tells
            without = self._volume(seeds, plain) if tried else 0.0
            row, now = next(((row, now) for row, now in tried
                             if abs(self._volume(seeds, dict(plain, **now)) - without - change) <= near), (None, None))
            if row is None:
                raise self._not_again(dress)
        plain.update(now)
        self.drafts.append(row)

    def _volume(self, seeds, tools):
        """The volume of the part before the first seed with these seeds put in, one after the other."""
        from . import patterns
        before = getattr(seeds[0], "BaseFeature", None)
        result = before.Shape if before is not None and before.Shape.Solids else None
        for seed in seeds:
            if result is None:
                result = tools[seed.Name]
            else:
                result = patterns._boolean("cut" if seed.Name in self.cuts else "fuse", result, [tools[seed.Name]], once=True)
        return result.Volume

    def _neutral(self, dress, seeds, plain):
        """(seed's name, name of its flat face, 1 or -1 for the way the draft goes from it), or the plane itself: (a point, its axis)."""
        from . import ownframe
        source, subs = dress.NeutralPlane
        if subs and subs[0]:
            face = ownframe.shape(source, dress).getElement(subs[0].rsplit(".", 1)[-1].lstrip("?"))
            if not isinstance(face.Surface, Part.Plane):
                raise self._not_again(dress)
            point, axis = V(face.Surface.Position), V(face.Surface.Axis)
            mark = _own_face(face, seeds, plain)
            if mark is not None:
                tool = plain[mark[0]]
                return mark + (1 if _outward(tool.getElement(tool.ElementMap[mark[1]])).dot(axis) > 0 else -1,)
            return point, axis
        place = ownframe.placement(source, dress)
        return V(place.Base), place.Rotation.multVec(V(0, 0, 1))

    def _lean(self, row, name, tools, angle, part, placement=None):
        """The seed of that name with the draft's walls leaning."""
        _dress, walls, plane, turned = row
        if len(plane) == 3:
            tool = tools[plane[0]]
            if plane[1] not in tool.ElementMap:
                raise RuntimeError("its neutral plane is gone there")
            face = tool.getElement(tool.ElementMap[plane[1]])
            plane = V(face.Surface.Position), _outward(face) * plane[2]
        elif placement is not None:
            plane = placement.multVec(plane[0]), placement.Rotation.multVec(plane[1])
        if any(wall not in tools[name].ElementMap for wall in walls[name]):
            raise RuntimeError("a wall it is on is gone there")
        cut = name in self.cuts             # (its solid leans the other way)
        return _drafted(tools[name], walls[name], plane, angle, turned != cut, part if cut else None)

    def _leaning(self, base, made, change, placement):
        """made with the drafts in it."""
        made = dict(made)
        for row in self.drafts:
            dress, walls, plane, _turned = row
            if not set(walls) <= set(made) or len(plane) == 3 and plane[0] not in made:
                continue
            tools = {name: solid for name, (solid, _cut) in made.items()}
            try:
                for name in walls:
                    made[name] = (self._lean(row, name, tools, float(dress.Angle) + change.get(dress.Name, 0.0), base, placement),
                                  made[name][1])
            except RuntimeError as error:
                raise RuntimeError("%s: %s" % (dress.Label, error))
        return made

    def _read_dome(self, dress, seeds, plain):
        from . import simplefeature as sf
        below, marks = _below(dress), []
        for _source, face in sf.elements(dress, "Faces"):
            marks.append(_own_face(face, seeds, plain))
        if not marks or None in marks:
            raise self._elsewhere(dress, "faces")
        self.marks[dress.Name], self.of[dress.Name] = marks, {mark[0] for mark in marks}
        change, height, got = dress.Shape.Volume - below.Volume, float(dress.Distance), 0.0
        try:
            for name in self.of[dress.Name]:        # on the seed alone it is the same dome: no wall beside it is in its way
                tool, cut = plain[name], name in self.cuts
                faces = [tool.getElement(tool.ElementMap[mark[1]]) for mark in marks if mark[0] == name]
                got += (_domed(dress, tool, faces, height, cut).Volume - tool.Volume) * (-1 if cut else 1)
        except RuntimeError:
            got = None
        if got is None or abs(got - change) > 1e-3 * abs(change) + 1e-9 * abs(below.Volume):
            self.on_part = True

    def _dome(self, dress, shape, made, height, alone):
        """shape, the instance so far, with the dome."""
        faces = []
        for seed, name in self.marks[dress.Name]:
            tool = made[seed][0]
            own = tool.getElement(tool.ElementMap[name]) if name in tool.ElementMap else None
            found = [] if own is None else [f for f, _box in _boxed(shape.Faces) if self._piece_of(f, own)]
            if len(found) != 1:
                raise RuntimeError("%s finds no face there" % dress.Label)
            faces.append(found[0])
        return _domed(dress, shape, faces, height, alone and next(iter(self.of[dress.Name])) in self.cuts)

    def _piece_of(self, face, own):
        from . import skinnames
        return isinstance(face.Surface, Part.Plane) and _on_wall(face, own) and _lies_on([skinnames.inner_point(face)], own)

    def _picked(self, dress):
        """(the part it was made on, the edges)."""
        below, names = dress.Base
        shape, edges = below.Shape, []
        if getattr(dress, "UseAllEdges", False):
            names = ["Edge%d" % (i + 1) for i in range(len(shape.Edges))]
        for name in names:
            element = shape.getElement(name.rsplit(".", 1)[-1])
            for edge in ([element] if element.ShapeType == "Edge" else element.Edges):
                if not edge.Degenerated and not any(edge.isSame(e) for e in edges):
                    edges.append(edge)
        return shape, edges

    def _same(self, dress, below, edges):
        """Made again as it is, it is the fillet in the part: a kind that isn't known here would be copied wrong."""
        try:
            made = _cut_edges(dress, below, edges, float(getattr(dress, SIZE[dress.TypeId])))
        except RuntimeError:
            made = None
        change = abs(dress.Shape.Volume - below.Volume)
        if made is None or abs(made.Volume - dress.Shape.Volume) > 1e-3 * change + 1e-9 * abs(below.Volume):
            raise self._not_again(dress)

    def _own_edge(self, edge, below, seeds, plain, patterns):
        """(seed, name of its edge, None), None when it is not an edge of one."""
        spots = _spots(edge)
        for seed in reversed(seeds):
            tool = plain[seed.Name]
            own = [i for i, e in enumerate(tool.Edges) if not e.Degenerated and _lies_on(spots, e)]
            name = _name(tool, "Edge%d" % (own[0] + 1)) if len(own) == 1 else None
            if name:
                if not patterns._same_corner(tool, _around(below, edge), edge, patterns._subtractive(seed)):
                    self.on_part = True
                return seed.Name, name, None
        return None

    def _rim(self, edge, below, seeds, plain, dresses):
        """Where a seed's wall comes out of the part, the rim of a hole through all: (seed, name of the wall, what ends it there: a
        surface of the part, the (seed, name) of another one's face, or the name of the fillet or chamfer that made the face there).
        None: it is not that."""
        spots, beside = _spots(edge), below.ancestorsOfType(edge, Part.Face)
        for seed in reversed(seeds):
            tool = plain[seed.Name]
            for i in [i for i, f in enumerate(tool.Faces) if _lies_on(spots, f)]:
                name = _name(tool, "Face%d" % (i + 1))
                others = [f for f in beside if not _on_wall(f, tool.Faces[i])]
                if not name or len(beside) != 2 or len(others) != 1:
                    continue
                self.on_part = True
                for earlier in reversed(dresses):
                    if earlier.Name not in self.made:
                        self.made[earlier.Name] = _new_faces(earlier.Shape, _below(earlier))
                    if any(_on_wall(others[0], f) for f in self.made[earlier.Name]):
                        return seed.Name, name, earlier.Name
                for other in reversed(seeds):
                    for k, f in enumerate(plain[other.Name].Faces if other is not seed else ()):
                        end = _name(plain[other.Name], "Face%d" % (k + 1)) if _lies_on(spots, f) and _on_wall(others[0], f) else None
                        if end:
                            return seed.Name, name, (other.Name, end)
                return seed.Name, name, others[0].Surface
        return None

    def _edges(self, dress, shape, made, new):
        """The edges of dress on shape, the instance so far. new: {earlier dress's name: the faces it made there}."""
        out, every = [], [(e, _spots(e)) for e in shape.Edges if not e.Degenerated]
        for seed, name, surface in self.marks[dress.Name]:
            tool = made[seed][0]
            element = tool.ElementMap.get(name)
            if isinstance(surface, tuple):
                end = made[surface[0]][0] if surface[0] in made else None
                end = end.getElement(end.ElementMap[surface[1]]) if end is not None and surface[1] in end.ElementMap else None
                element, surface = element if end is not None else None, end.Surface if end is not None else None
            among, found = every, []
            if isinstance(surface, str):
                there = {o.hashCode() for f in new.get(surface, ()) for o in f.Edges}
                among = [row for row in every if row[0].hashCode() in there]
                surface = None
            if element:
                own = tool.getElement(element)
                box = _boxed([own])[0][1]
                for edge, spots in among:
                    if all(box.isInside(p) for p in spots) and _lies_on(spots, own) and (surface is None or _on_surface(spots, surface)):
                        found.append(edge)
            kinds = self.outer[dress.Name]
            if len(found) > 1 and len(kinds) == 1:      # a boss half over the part's border: the foot is there on one side only
                found = [e for e in found if _outside(shape, e) in kinds]
            if not found:
                raise RuntimeError("%s finds no edge there" % dress.Label)
            out += [e for e in found if not any(e.isSame(o) for o in out)]
        return out

    def pieces(self, base, made, change, placement=None):
        """[(solid, subtractive)] of one instance. made: {seed's name: (its solid, subtractive)}, change: {dress's name: by how
        much its size changes}, placement: where the instance is, from the seed."""
        from . import patterns
        made = self._leaning(base, made, change, placement)
        new, later = {}, {mark[2] for name, marks in self.marks.items() if name in self.outer for mark in marks if isinstance(mark[2], str)}

        def cut(dress, shape, alone=False):
            value = float(getattr(dress, size(dress))) + change.get(dress.Name, 0.0)
            try:
                if _is_dome(dress):
                    out = self._dome(dress, shape, made, value, alone)
                else:
                    out = _cut_edges(dress, shape, self._edges(dress, shape, made, new), value)
                if dress.Name in later:
                    new[dress.Name] = _new_faces(out, shape)
                return out
            except RuntimeError as error:
                text = str(error)
                raise RuntimeError(text if text.startswith(dress.Label) else "%s: %s" % (dress.Label, text))

        used = [f for f in self.features if f.Name in made or f.Name in self.of and self.of[f.Name] <= set(made)]
        if not self.on_part and all(len(self.of[f.Name]) == 1 for f in used if f.Name in self.dresses):
            now = {name: solid for name, (solid, _cut) in made.items()}
            try:
                for f in used:
                    if f.Name in self.dresses:
                        seed = next(iter(self.of[f.Name]))
                        now[seed] = cut(f, now[seed], True)
                return patterns._in_order([patterns._tool(now[f.Name], made[f.Name][1], f) for f in used if f.Name in made])
            except RuntimeError:        # on the top of a loft FreeCAD can round the part and not the loft alone
                new.clear()
        result = base
        for f in used:
            if f.Name in made:
                solid, subtractive = made[f.Name]
                result = patterns._boolean("cut" if subtractive else "fuse", result, [solid], once=True)
            else:
                result = cut(f, result)
        gained = patterns._boolean("cut", result, [base], once=True)
        lost = patterns._boolean("cut", base, [result], once=True)
        more, less = (shape.Volume if shape.Solids else 0.0 for shape in (gained, lost))
        if abs(more - less - (result.Volume - base.Volume)) > 1e-3 * (more + less) + 1e-7 * base.Volume:
            raise RuntimeError("FreeCAD cannot tell what the part gets there")
        return [(shape, subtractive) for shape, subtractive in ((gained, False), (lost, True)) if shape.Solids and shape.Volume > 1e-9]


def _around(part, edge):
    """The piece of a big part round the middle of edge."""
    if len(part.Faces) < 50:
        return part
    middle, size = edge.valueAt(edge.FirstParameter + 0.47 * (edge.LastParameter - edge.FirstParameter)), 1.0
    try:
        piece = part.common(Part.makeBox(2 * size, 2 * size, 2 * size, middle - V(size, size, size)))
        return piece if piece.Solids and piece.isValid() else part
    except Exception:
        return part


def _new_faces(shape, before):
    """The faces of shape on none of the surfaces that before has."""
    old, out = {f.hashCode() for f in before.Faces}, []
    faces = _boxed(before.Faces)
    for face in shape.Faces:
        if face.hashCode() not in old:
            spots = _wall_spots(face)
            if not any(_on_surface(spots, f.Surface) for f in _near(faces, spots)):
                out.append(face)
    return out


def _wall_spots(face):
    u0, u1, v0, v1 = face.ParameterRange
    return [face.valueAt(u0 + (u1 - u0) * a, v0 + (v1 - v0) * b) for a, b in ((.3, .4), (.6, .7), (.45, .2))]


def _on_wall(face, wall):
    """face is a piece of the seed's wall."""
    return _on_surface(_wall_spots(face), wall.Surface)
