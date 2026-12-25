# SPDX-License-Identifier: LGPL-2.1-or-later
"""What was picked on a member, after the member changed.

The later weldment features (Gusset, Weld Bead, Chamfer, the cuts' ends, connection elements) keep a point of the
face or edge picked, in the document's coordinates, and take the nearest face or edge there when they rebuild. A
frame made narrower, a member moved, turned or given another size left that point behind: the nearest face was then
the tube's inside, or there was none.

So the pick is also kept as it lies on the member ("on"): how far along the path, from the end it is near to, where
in the profile, and its direction there. now() gives the point and the direction on the member as it is now.
"""
import json
import math
import re

import FreeCAD as App

REF = re.compile(r"\w+:\d+$")
PLACES, DIRECTIONS = ("point", "center"), ("normal", "dir")
TOL = 1e-9


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


def _legs(body):
    """[(profile, how Move/Copy Body moved it)] of the FrameForge profiles a member's shape grows from: more than one for
    a merged chain."""
    move = App.Placement()
    while body is not None:
        if hasattr(body, "Target"):
            return [(body, move)]
        if hasattr(body, "MovedBy"):
            move = move.multiply(body.Proxy.step(body))
        parts = getattr(body, "Parts", None)
        if parts:
            return [(b, move.multiply(m)) for p in parts for b, m in _legs(p)]
        if body.TypeId == "Part::Mirroring":
            return []           # it does not stand on its member's path
        body = getattr(body, "TrimmedBody", None) or getattr(body, "Source", None)
    return []


def _bases(body):
    return [b for b, _move in _legs(body)]


class _Path:
    """A profile's path (a line or an arc), in the coordinates of the part it was made on."""

    def __init__(self, base, move):
        from . import weplace
        target, subs = base.Target
        edge = target.getSubObject(subs[0])
        kind = edge.Curve.TypeId
        if kind not in ("Part::GeomLine", "Part::GeomCircle"):
            raise ValueError("a path of type " + kind)
        self.place = weplace.path_place(base)
        self.profile, self.stands = base, self.place.inverse().multiply(base.Placement)
        self.place = move.multiply(self.place)
        self.length = edge.Length
        self.start, end = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
        self.along = edge.tangentAt(edge.FirstParameter).normalize()
        self.arc = kind == "Part::GeomCircle"
        self.at_end = 0.0
        if self.arc:
            self.middle, self.radius = edge.Curve.Center, edge.Curve.Radius
            self.axis = (self.start - self.middle).cross(self.along).normalize()
            # the profile stands square to the arc at one of its ends
            z = self.stands.Rotation.multVec(App.Vector(0, 0, 1))
            off = [(round(1 - abs(z.dot(self.tangent(s))), 6), (self.stands.Base - p).Length, s)
                   for s, p in ((0.0, self.start), (self.length, end))]
            self.at_end = min(off)[2]

    def turn(self, s):
        """How the path has turned at the length s from its start."""
        return App.Rotation(self.axis, math.degrees(s / self.radius)) if self.arc else App.Rotation()

    def tangent(self, s):
        return self.turn(s).multVec(self.along)

    def foot(self, s):
        """The path's point at the length s."""
        if self.arc:
            return self.middle + self.turn(s).multVec(self.start - self.middle)
        return self.start + self.along * s

    def length_at(self, point):
        """The length along the path nearest to point (past its ends too)."""
        if not self.arc:
            return (point - self.start).dot(self.along)
        a, p = self.start - self.middle, point - self.middle
        s = math.atan2(self.axis.dot(a.cross(p)), a.dot(p)) * self.radius
        around = 2 * math.pi * self.radius
        return s + around if s < (self.length - around) / 2 else s      # nearer to the end, the other way round

    def across(self, s):
        """The profile's own horizontal direction at s."""
        x = self.stands.Rotation.multVec(App.Vector(1, 0, 0))
        return self.turn(s).multiply(self.turn(self.at_end).inverted()).multVec(x)

    def box(self, x, s):
        """How far the profile reaches from the path along x and square to it, at s."""
        back = self.turn(self.at_end).multiply(self.turn(s).inverted())
        x, z = back.multVec(x), self.tangent(self.at_end)
        frame = App.Placement(self.foot(self.at_end), App.Rotation(x, z.cross(x), z, "ZXY"))
        shape = self.profile.Shape.copy()
        shape.Placement = frame.inverse().multiply(self.stands)
        box = shape.BoundBox
        return [box.XMin, box.XMax, box.YMin, box.YMax]


def _new_length(s, old, new, near):
    """Where s of a path of length old is on one of length new: as far from the end it is near to, else in proportion."""
    if s <= near and s <= old / 2:
        return s
    if old - s <= near:
        return new - (old - s)
    return s * new / old


def _scaled(x, old, new):
    if old[1] - old[0] < TOL:
        return x
    return new[0] + (x - old[0]) * (new[1] - new[0]) / (old[1] - old[0])


def keep(item, body):
    """item (a pick with its "point") with the place it has on the member body."""
    try:
        paths = [_Path(*leg) for leg in _legs(body)]
        if not paths:           # an end cap that was cut, a copy: they have no path
            sub = _which(body.Shape, item)
            return dict(item, on={"sub": sub}) if sub is not None else item
        k = min(range(len(paths)), key=lambda i: _off(paths[i], App.Vector(*item["point"])))
        path = paths[k]
        home = path.place.inverse()
        s = path.length_at(home.multVec(App.Vector(*item["point"])))
        x = path.across(s)
        on = {"part": k, "length": path.length, "s": s, "along": list(path.tangent(s)), "across": list(x),
              "box": path.box(x, s)}
        for name in PLACES:
            if item.get(name):
                p = home.multVec(App.Vector(*item[name]))
                t = path.length_at(p)
                z = path.tangent(t)
                x1 = path.across(t)
                w = p - path.foot(t)
                on["at " + name] = [w.dot(x1), w.dot(z.cross(x1)), w.dot(z), t]
        sub = None if path.arc else _which(body.Shape, item)
        if sub is not None:
            on["sub"] = sub
        for name in DIRECTIONS:
            if item.get(name):
                on["to " + name] = list(home.Rotation.multVec(App.Vector(*item[name])))
        item["on"] = on
    except Exception as _fw_err:
        _fw_log("wepick.py:keep", _fw_err)
    return item


def _marks(e):
    """The points a face or an edge may be kept by: its middle, its centre of mass."""
    if e.ShapeType == "Edge":
        return [e.valueAt((e.FirstParameter + e.LastParameter) / 2), e.CenterOfMass]
    u0, u1, v0, v1 = e.ParameterRange
    return [e.valueAt((u0 + u1) / 2, (v0 + v1) / 2), e.CenterOfMass]


def _surface(e):
    return e.Surface.TypeId if e.ShapeType == "Face" else e.Curve.TypeId


def _which(shape, item):
    """[kind, index, how many there are, which of its marks, type]: the one face or edge of shape that item is, or
    None."""
    p = App.Vector(*item["point"])
    found = []
    for kind in ("Edges",) if item.get("edge") else ("Faces",) if item.get("normal") else ("Faces", "Edges"):
        for i, e in enumerate(getattr(shape, kind)):
            if not e.BoundBox.isInside(p) and e.BoundBox.isValid() and _box_off(e.BoundBox, p) > 1e-3:
                continue
            marks = [k for k, q in enumerate(_marks(e)) if (q - p).Length < 1e-6]
            if marks:
                found.append([kind, i, len(getattr(shape, kind)), marks[0], _surface(e)])
    return found[0] if len(found) == 1 else None


def _box_off(box, p):
    return max(box.XMin - p.x, p.x - box.XMax, box.YMin - p.y, p.y - box.YMax, box.ZMin - p.z, p.z - box.ZMax)


def _same_one(shape, sub, path, x, z, t, a, b, box):
    """The mark of the face or edge that was sub on the member before its profile got another size, or None. The corners
    of a tube do not grow with it, and a mitred end moves along the path: the nearest edge to where the pick would be can
    be another one. The faces and edges of a profile of the same kind keep their order; the place has to fit too."""
    kind, i, count, mark, surface = sub
    subs = getattr(shape, kind)
    if len(subs) != count or _surface(subs[i]) != surface:
        return None
    q = _marks(subs[i])[mark]
    w = path.place.inverse().multVec(q) - path.foot(t)
    wide, high = box[1] - box[0], box[3] - box[2]
    if abs(w.dot(x) - a) > 0.3 * wide or abs(w.dot(z.cross(x)) - b) > 0.3 * high or abs(w.dot(z)) > wide + high:
        return None
    return q


def _by_number(item, shape):
    """item where the face or edge with its number is now, while shape has as many of them."""
    kind, i, count, mark, surface = item["on"]["sub"]
    subs = getattr(shape, kind)
    if len(subs) != count or _surface(subs[i]) != surface:
        return item
    e, out = subs[i], dict(item, point=list(_marks(subs[i])[mark]))
    if item.get("normal"):
        u0, u1, v0, v1 = e.ParameterRange
        out["normal"] = list(e.normalAt((u0 + u1) / 2, (v0 + v1) / 2))
    if item.get("dir") and kind == "Edges":
        out["dir"] = list(e.tangentAt(e.FirstParameter))
    return out


def _off(path, point):
    point = path.place.inverse().multVec(point)
    s = path.length_at(point)
    return (point - path.foot(s)).Length + max(-s, s - path.length, 0.0)


def now(item, body, hold=None):
    """item as it is on the member body today. One without its place on the member stays as it was kept. hold: "start" or
    "end", what it stays as far away from as it was when the member gets longer (else _new_length)."""
    on = item.get("on")
    if not on or body is None:
        return item
    if "s" not in on:
        return _by_number(item, body.Shape)
    try:
        path = _Path(*_legs(body)[on["part"]])
        old = on["box"]
        near = 3 * max(old[1] - old[0], old[3] - old[2])

        def length(s):
            return s if hold == "start" else path.length - (on["length"] - s) if hold == "end" else \
                _new_length(s, on["length"], path.length, near)
        s = length(on["s"])
        # the member's new direction, by the shortest way: its profile may stand turned on it now, the pick stays on
        # the side it was on
        turn = App.Rotation(App.Vector(*on["along"]), path.tangent(s))
        x = turn.multVec(App.Vector(*on["across"]))
        new = path.box(x, s)
        sized = any(abs(u - v) > 1e-6 for u, v in zip(old, new))
        out = dict(item, sized=True) if sized else dict(item)
        for name in PLACES:
            if "at " + name not in on:
                continue
            a, b, c, t = on["at " + name]
            t = length(t)
            z = path.tangent(t)
            x1 = path.turn(t).multiply(path.turn(s).inverted()).multVec(x)
            a, b = _scaled(a, old[:2], new[:2]), _scaled(b, old[2:], new[2:])
            q = None
            if name == "point" and "sub" in on and sized:
                q = _same_one(body.Shape, on["sub"], path, x1, z, t, a, b, new)
            out[name] = list(q or path.place.multVec(path.foot(t) + x1 * a + z.cross(x1) * b + z * c))
        if item.get("radius") and old[1] - old[0] > TOL:
            out["radius"] = item["radius"] * (new[1] - new[0]) / (old[1] - old[0])
        for name in DIRECTIONS:
            if "to " + name in on:
                out[name] = list(path.place.Rotation.multVec(turn.multVec(App.Vector(*on["to " + name]))))
        return out
    except Exception as _fw_err:
        _fw_log("wepick.py:now", _fw_err)
        return item


def facing(faces, normal):
    """The flat faces that look along normal. A member that leans another way may have none: then those that look
    that way most."""
    return _most([(f.normalAt(0, 0).dot(normal), f) for f in faces if f.Surface.TypeId == "Part::GeomPlane"])


def along(edges, way):
    """The straight edges that run along way, or that do most."""
    return _most([(abs(e.tangentAt(e.FirstParameter).dot(way)), e) for e in edges
                  if e.Curve.TypeId == "Part::GeomLine"])


def _most(looks):
    most = max((d for d, _x in looks), default=0.0)
    limit = 1 - 1e-6 if most > 1 - 1e-6 else max(most - 1e-6, 0.7)
    return [x for d, x in looks if d >= limit]


def known(items, item, tip):
    """True when item is among items already, perhaps picked before the member changed. tip(ref): the member's shape."""
    def place(it):
        it = now(it, tip(it["ref"])) if it.get("ref") and it.get("point") else it
        return {k: v for k, v in it.items() if k != "on" and not (k == "dir" and it.get("edge"))}    # (older ones have none)

    def equal(a, b):
        if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            return all(equal(x, y) for x, y in zip(a, b))
        if isinstance(a, float) or isinstance(b, float):
            return isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(a - b) < 1e-6
        return a == b
    new = place(item)
    for it in items:
        old = place(it)
        if old.keys() == new.keys() and all(equal(old[k], new[k]) for k in old):
            return True
    return False


def restored(obj):
    """The picks of a file made before this get their place on the member when it is opened, while they still fit."""
    from . import wetrim

    def add(value):
        if isinstance(value, dict):
            ref = value.get("ref")
            if isinstance(ref, str) and REF.match(ref) and value.get("point") and "on" not in value:
                return keep(dict(value), wetrim.current_tip(obj.Document, ref, obj))
            return {k: add(v) for k, v in value.items()}
        if prop == "Picks" and isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
            return add({"ref": value[0], "point": value[1]})        # a weldment's Chamfer
        return [add(v) for v in value] if isinstance(value, list) else value
    for prop in obj.PropertiesList:
        try:
            text = getattr(obj, prop) if obj.getTypeIdOfProperty(prop) == "App::PropertyString" else ""
            if text[:1] in ("[", "{") and ('"point"' in text or prop == "Picks"):
                old = json.loads(text)
                new = add(old)
                if new != old:
                    setattr(obj, prop, json.dumps(new))
        except Exception as _fw_err:
            _fw_log("wepick.py:restored", _fw_err)
