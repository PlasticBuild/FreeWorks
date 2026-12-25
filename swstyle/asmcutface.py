# SPDX-License-Identifier: LGPL-2.1-or-later
"""The flat faces that a cut or hole of the assembly made: the floor of a pocket, the shoulder of a counterbore, a flat
wall. A hole or a sketch on one goes with it when that cut gets deeper or goes somewhere else.

The part has no such face, and the shape with the cuts has no history. But the solid that the cut takes away has the
same face, looking the other way. So what is kept is the cut, the way the face looks (in the cut's own axes), and which
one it is of all that look this way, counted from the lowest. If the cut has more or fewer of them than it had, there is
no telling which it is: then the face counts as gone, and what stands on it stays where it is and says so."""
import FreeCAD as App

from . import asmcore as ac
from . import asmholestart as start

NEAR = 1e-4         # mm: how far from a face a point is still taken for one on it
SAME = 1e-6         # mm: two faces this close are at one height


class Solids:
    """What the cuts of an assembly take away, each worked out once: only for as long as no cut changes."""

    def __init__(self, asm):
        from . import asmfeature as af
        self.asm, self.cuts, self._made, self._boxes = asm, af.features(asm), {}, None

    def of(self, cut):
        from . import asmfeature as af
        if cut.Name not in self._made:
            none = af.is_suppressed(cut) or getattr(cut, af.FEATURE_PROP) == "Series"       # (that one is in the parts)
            self._made[cut.Name] = None if none else af.tool(cut, self.asm)
        return self._made[cut.Name]

    def before(self, feat):
        """The cuts made before a feature; before a sketch: before the first feature that is made with it."""
        for i, cut in enumerate(self.cuts):
            if cut is feat or feat in cut.OutListRecursive:
                return self.cuts[:i]
        return self.cuts

    def in_part(self, faces, normal):
        """Some part has material under one of the faces, as far as its box tells."""
        from . import asmfeature as af
        if self._boxes is None:
            self._boxes = []
            for comp, at, _way in start._parts(ac.components(self.asm), App.Placement()):
                own = af.own_part(comp)
                if own is not None and own.Shape.BoundBox.isValid():
                    to = at.multiply(own.Shape.Placement.inverse())
                    self._boxes.append(own.Shape.BoundBox.transformed(to.toMatrix()))
        return any(box.intersect(face.BoundBox) and
                   min((box.getPoint(i) - face.Surface.Position).dot(normal) for i in range(8)) < -NEAR
                   for box in self._boxes for face in faces)


def _frames(cut):
    """([where the cut is]: one for each of its holes, or the sketch's; whether it is round about its axis)."""
    from . import asmfeature as af, asmfpattern, asmitemface
    seed, seen = cut, []
    while asmfpattern.is_pattern(seed) and seed.Sources and seed not in seen:       # its copies count from the first
        seen.append(seed)
        seed = seed.Sources[0]
    frames = asmitemface._frames(seed)
    return (frames[:1], False) if seen else (frames, getattr(seed, af.FEATURE_PROP) in start.KINDS)


def _levels(solids, cut, frame, round_, way):
    """[[how far along way, [the faces]]] of all flat faces that look along way (in the cut's axes), lowest first."""
    solid = solids.of(cut)
    normal, axis, out = frame.Rotation.multVec(way), frame.Rotation.multVec(App.Vector(0, 0, 1)), []
    for face in solid.Faces if solid is not None else ():
        if face.Surface.TypeId != "Part::GeomPlane" or face.normalAt(0, 0).dot(normal) > -1 + 1e-9 or \
                round_ and (face.CenterOfMass - frame.Base).cross(axis).Length > NEAR:
            continue
        at = (face.Surface.Position - frame.Base).dot(normal)
        level = next((x for x in out if abs(x[0] - at) < SAME), None)
        if level is None:
            out.append([at, [face]])
        else:
            level[1].append(face)
    return sorted(out, key=lambda x: x[0])


def _on(faces, p):
    import Part
    vertex = Part.Vertex(p)
    return any(start._in(face.BoundBox, p, NEAR) and face.distToShape(vertex)[0] < NEAR for face in faces)


def learn(solids, feat, plane, points):
    """[{"cut", "n": which of its holes, "way", "rank", "of"}] of the cuts that made the face at plane, on which feat
    stands; points lie on it. One that has all the points, else several that have them together; [] when it is not
    theirs. Without points: the only cut that has a face there."""
    point, normal = plane
    found = []
    for cut in solids.before(feat):
        if solids.of(cut) is None:
            continue
        frames, round_ = _frames(cut)
        p = points[0] if points else point
        if not frames or round_ and not points:
            continue
        n = min(range(len(frames)), key=lambda i: frames[i].inverse().multVec(p).cross(App.Vector(0, 0, 1)).Length) \
            if round_ else 0
        way = frames[n].Rotation.inverted().multVec(normal)
        levels = _levels(solids, cut, frames[n], round_, way)
        height = (point - frames[n].Base).dot(normal)
        rank = next((i for i, x in enumerate(levels) if abs(x[0] - height) < NEAR), None)
        if rank is None:
            continue
        has = {i for i, q in enumerate(points) if _on(levels[rank][1], q)}
        if has or not points:
            found.append((has, {"cut": cut.Name, "id": cut.ID, "n": n, "way": list(way), "rank": rank, "of": len(levels)}))
    if not points:
        return [found[0][1]] if len(found) == 1 else []
    whole = [kept for has, kept in found if len(has) == len(points)]
    if whole or len(set().union(*(has for has, _kept in found))) < len(points):
        return whole
    return [kept for _has, kept in found]


def _now(solids, kept):
    """(a point of the face as the cut is now, its normal, the faces), or None: it is gone."""
    # (a cut made after this one was deleted can have its name, not its ID)
    cut = next((c for c in solids.cuts if c.Name == kept["cut"] and c.ID == kept["id"]), None)
    if cut is None or solids.of(cut) is None:
        return None
    frames, round_ = _frames(cut)
    if kept["n"] >= len(frames):
        return None
    frame, way = frames[kept["n"]], App.Vector(*kept["way"])
    levels = _levels(solids, cut, frame, round_, way)
    if len(levels) != kept["of"]:
        return None
    at, faces = levels[kept["rank"]]
    normal = frame.Rotation.multVec(way)
    return (frame.Base + normal * at, normal, faces) if solids.in_part(faces, normal) else None


def agreed(solids, cuts):
    """(point, normal) of the face that the cuts have together, or None: it is gone, or they are apart now."""
    planes = [_now(solids, kept) for kept in cuts]
    if None in planes or not planes:
        return None
    point, normal, _faces = planes[0]
    if any((n - normal).Length > 1e-9 or abs((p - point).dot(normal)) > SAME for p, n, _f in planes[1:]):
        return None
    return point, normal


def lowest(solids, cuts, to):
    """(point, normal) of the floor under a hole, or None. to(plane): where the hole's point comes to on it. Where
    several cuts had one floor there, it is that of the deepest one now."""
    planes = [plane[:2] for kept in cuts for plane in (_now(solids, kept),)
              if plane and (len(cuts) == 1 or _on(plane[2], to(plane[:2])))]
    if not planes or any((n - planes[0][1]).Length > 1e-9 for _p, n in planes[1:]):
        return None
    return min(planes, key=lambda plane: plane[0].dot(planes[0][1]))


def shift(was, now):
    """How what stands on a flat face goes with it, was and now as (point, normal). Its place in the face is counted
    from the assembly's origin, as SolidWorks does."""
    from . import asmholeface
    if (was[1] - now[1]).Length < 1e-9:         # not turned: straight up or down, to the last digit
        return App.Placement(was[1] * (now[0] - was[0]).dot(was[1]), App.Rotation())
    turn = App.Rotation(was[1], now[1])
    return App.Placement(asmholeface._foot(now) - turn.multVec(asmholeface._foot(was)), turn)


def place(asm):
    """Before the cuts are made again, and after what stands on the parts' own faces: the holes and sketches on faces
    that cuts made, each one after those cuts and before the next cut that is made with it."""
    from . import asmcutsketch, asmholeface
    sketches, holes = asmcutsketch.on_cuts(asm), asmholeface.on_cuts(asm)
    if not sketches and not holes:
        return
    solids, passed = Solids(asm), set()
    for cut in solids.cuts:
        if cut in holes:
            asmholeface.place_on_cuts(cut, solids)
        passed.add(cut.Name)
        for item in [s for s in sketches if passed.issuperset(k["cut"] for k in s[1]["cuts"])]:
            sketches.remove(item)
            asmcutsketch.place_on_cuts(*item, solids)
