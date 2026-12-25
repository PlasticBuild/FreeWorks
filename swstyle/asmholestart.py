# SPDX-License-Identifier: LGPL-2.1-or-later
"""An assembly hole that no longer starts on a face: a warning in What's Wrong and on the hole's row in the tree.

An assembly hole (Simple Hole, Hole Wizard, Hole Series) keeps its place in the assembly. When the part it was placed on
gets thicker, the hole stays where it was, closed off inside the material; when the part gets thinner, it starts in the
air and is not as deep in the part as it says. This looks only: it changes no shape, no property and no file. In doubt
nothing is said: a hole is all right when its start lies on a face of any component, with or without the cuts."""
import json

import FreeCAD as App

from . import asmcore as ac

KINDS = ("Hole", "Wizard", "Series")
TEXT = "The face this hole starts on has moved away from it. Edit the hole and place it again."
MANY = "The face has moved away from %d of the %d holes. Edit the feature and place them again."
NEAR = 1e-3         # mm: a mate holds far closer than this
PLAIN = ("Part::GeomPlane", "Part::GeomCylinder", "Part::GeomCone", "Part::GeomSphere", "Part::GeomToroid")
_KEPT = {}          # document -> {hole feature: (what the answer depends on, the text or "", the shapes it depends on)}
_BOXES = {}         # document -> [_Part] of the last look
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def forget(doc=None):
    for kept in (_KEPT, _BOXES):
        if doc is None:
            kept.clear()
        else:
            kept.pop(doc.Name, None)


class _Part:
    """A part of the assembly: comp the component, shape, shown True: as it shows, False: as its part is, None: both.
    to: from the assembly to the shape. What is worked out of the shape is kept for as long as it is in use, once for
    all the components that show it."""

    def __init__(self, comp, shape, shown, to, pool, way=()):
        self.comp, self.name, self.shape, self.shown, self.to, self.way = comp, comp.Name, shape, shown, to, way
        alike = pool.setdefault(shape.hashCode(), [])
        self.known = next((known for other, known in alike if other.isSame(shape)), None)
        if self.known is None:
            self.known = {}
            alike.append((shape, self.known))

    def _once(self, key, make):
        if key not in self.known:
            self.known[key] = make()
        return self.known[key]

    def box(self):
        return self._once("box", lambda: self.shape.BoundBox)

    def faces(self):
        return self._once("faces", lambda: [(f, f.BoundBox) for f in self.shape.Faces])

    def circles(self):
        return self._once("circles", lambda: [(c.Center, c.Axis, c.Radius) for c in (e.Curve for e in self.shape.Edges)
                                              if c.TypeId == "Part::GeomCircle"])


def warnings(asm):
    """{name of a hole feature: text} for the holes of asm that no longer start on a face."""
    from . import asmexplode, asmfeature as af
    feats = [f for f in af.features(asm) if getattr(f, af.FEATURE_PROP) in KINDS and not af.is_suppressed(f)]
    if not feats:
        forget(asm.Document)
        return {}
    kept = _KEPT.setdefault(asm.Document.Name, {})
    if asmexplode.exploded_view(asm) is None:       # exploded, the parts are away from their holes for show only
        now = {}
        try:
            shapes = _shapes(asm)
        except Exception as err:                    # a part that is not there: the hole can start on that one
            _fw_log("asmholestart shapes", err)
            forget(asm.Document)
            return {}
        for f in feats:
            try:
                now[f.Name] = _look(f, shapes, kept.get(f.Name))
            except Exception as err:
                _fw_log("asmholestart look", err)
        _KEPT[asm.Document.Name] = kept = now
    return {f.Name: kept[f.Name][1] for f in feats if kept.get(f.Name, ("", ""))[1]}


def _parts(comps, place, way=()):
    """[(component, where it stands in the assembly, the names on the way to it)] of all parts, also those in
    subassemblies."""
    out = []
    for comp in comps:
        at, there = place.multiply(comp.Placement), way + (comp.Name,)
        out += _parts(ac.sub_components(comp), at, there) if ac.is_subassembly(comp) else [(comp, at, there)]
    return out


def _shapes(asm):
    """[_Part] of all parts of asm; a part with an assembly cut comes twice, without and with it."""
    from . import asmfeature as af
    pool = {}
    for part in _BOXES.get(asm.Document.Name, ()):
        alike = pool.setdefault(part.shape.hashCode(), [])
        if not any(known is part.known for _shape, known in alike):
            alike.append((part.shape, part.known))
    out = []
    for comp, at, way in _parts(ac.components(asm), App.Placement()):
        own = af.own_part(comp)
        target = comp.LinkedObject if comp.TypeId == "App::Link" else comp
        for obj, shown in ((own, False), (target, True)) if af.cut_body(comp) is not None else ((own, None),):
            shape = obj.Shape
            if not shape.isNull():
                out.append(_Part(comp, shape, shown, shape.Placement.multiply(at.inverse()), pool, way))
    _BOXES[asm.Document.Name] = out
    return out


def _spec(feat):
    try:
        return json.loads(getattr(feat, "Spec", "") or "{}")
    except ValueError:
        return {}


def _starts(feat, kind):
    """[(point, the way out of the part)] of the feature's holes."""
    normal = App.Vector(feat.Normal)
    if kind == "Hole":
        points, normals = [App.Vector(feat.Point)], [normal]
    else:
        points = [App.Vector(p) for p in feat.Points]
        normals = [App.Vector(*n) for n in _spec(feat).get("normals") or []] if kind == "Wizard" else []
        if len(normals) != len(points):
            normals = [normal] * len(points)
    out = []
    for p, n in zip(points, normals):
        if n.Length > 1e-9:
            n = App.Vector(n).normalize()
            out.append((p, n * -1 if feat.Reversed and kind != "Series" else n))
    return out


def _look(feat, parts, before):
    """(what the answer depends on, the text or "", the shapes it depends on)"""
    from . import asmfeature as af
    kind = getattr(feat, af.FEATURE_PROP)
    starts = _starts(feat, kind)
    near = [q for q in parts if any(_hits(q.box(), q.to.multVec(p), q.to.Rotation.multVec(n)) for p, n in starts)]
    depends = (kind, feat.EndCondition, bool(feat.Reversed), bool(getattr(feat, "Propagate", False)),
               getattr(feat, "Spec", ""), tuple(tuple(round(x, 7) for x in tuple(p) + tuple(n)) for p, n in starts),
               tuple((q.name, q.shown, tuple(round(x, 7) for x in q.to.toMatrix().A)) for q in near))
    if before is not None and before[0] == depends and all(q.shape.isSame(s) for q, s in zip(near, before[2])):
        return before
    # a hole that is also in the part itself (Propagate, Hole Series): the part as it is has the hole in it too
    inside = kind == "Series" or bool(getattr(feat, "Propagate", False))
    bad = 0 if inside and feat.Reversed else sum(_moved(p, n, near, inside, not inside and _by_depth(feat, kind))
                                                 for p, n in starts)
    return (depends, "" if not bad else TEXT if len(starts) == 1 else MANY % (bad, len(starts)),
            [q.shape for q in near])


def _by_depth(feat, kind):
    """The hole is another one when it starts too high: it has a depth or a head (a plain one through all is not)."""
    if kind == "Hole":
        return feat.EndCondition == "Blind"
    spec = _spec(feat)
    return spec.get("end") == "Blind" or str(spec.get("kind", "")).startswith("Counter")


def _hits(box, p, n):
    """The hole's axis comes near a shape's box."""
    if not box.isValid():
        return False
    box = App.BoundBox(box)
    box.enlarge(NEAR)
    return box.isInside(p) or box.intersect(p, n) or box.intersect(p, n * -1)


def _in(box, p, more):
    return box.XMin - more <= p.x <= box.XMax + more and box.YMin - more <= p.y <= box.YMax + more and \
        box.ZMin - more <= p.z <= box.ZMax + more


def _moved(p, out, parts, inside, by_depth):
    """True when the hole that starts at p starts on no face, but closed off in the material or in the air above it."""
    import Part
    radius = max([0.0] + [_radius(q, q.to.multVec(p), q.to.Rotation.multVec(out))
                          for q in parts if q.shown or inside])
    capped = False
    for q in parts:
        at, way = q.to.multVec(p), q.to.Rotation.multVec(out)
        if not _in(q.box(), at, radius + NEAR):
            continue
        own_end = q.shown or inside      # the hole itself is in this shape
        vertex = Part.Vertex(at)
        for face, box in q.faces():
            if not _in(box, at, radius + NEAR):
                continue
            away = face.distToShape(vertex)[0]
            if face.Surface.TypeId == "Part::GeomPlane":
                normal = face.normalAt(0, 0)
                level = normal.cross(way).Length < 1e-5 and abs((face.Surface.Position - at).dot(way)) < NEAR
                if level and normal.dot(way) < 0 and own_end:
                    capped = capped or away < radius + NEAR     # the closed end of the hole
                    continue
                if level and away < radius + NEAR:
                    return False
            if away < NEAR:
                return False
    if capped:
        return True
    if not by_depth:
        return False
    if any(solid.isInside(q.to.multVec(p), 1e-6, True) for q in parts
           if not q.shown and _in(q.box(), q.to.multVec(p), NEAR) for solid in q.shape.Solids):
        return False
    if any(_still_there(q, q.to.multVec(p), q.to.Rotation.multVec(out)) for q in parts
           if not q.shown and _in(q.box(), q.to.multVec(p), radius + NEAR)):
        return False                # a pocket, a wider bore, a chamfer or a flat was made where the hole starts
    for q in parts:                 # in the air: straight below it is a part
        at, way, box = q.to.multVec(p), q.to.Rotation.multVec(out), q.box()
        if not q.shown and box.intersect(at, way * -1):
            line = Part.makeLine(at, at - way * (2 * box.DiagonalLength + (box.Center - at).Length))
            if line.common(q.shape).Edges:
                return True
    return False


def _still_there(part, at, way):
    """A face of the part goes on through at, facing the way out: it has not moved, only its material is gone there."""
    for face, _box in part.faces():
        surface = face.Surface
        if surface.TypeId in PLAIN:
            u, v = surface.parameter(at)
            if (surface.value(u, v) - at).Length < NEAR and face.normalAt(u, v).dot(way) > 1 - 1e-6:
                return True
    return False


def _radius(part, at, way):
    """How wide the hole is, with its head: the widest circle round its axis."""
    return max([r for centre, axis, r in part.circles() if axis.cross(way).Length < 1e-5 and
                (centre - at).cross(way).Length < NEAR] or [0.0])
