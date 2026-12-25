# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks Move Face: offset, translate or rotate faces of the part directly.

SolidWorks: Insert > Face > Move. Pick faces; Offset moves each face along its own normal by a
distance (a hole wall offset outwards makes the hole smaller), Translate moves them by
Delta X / Delta Y / Delta Z. Neighbouring faces stretch to follow, and the result is a feature
in the tree.

Here: PartDesign::FeatureAdditivePython. Every picked face is grown (offset) or swept
(translate) into a slab; a slab outside the material is added, one inside is taken away.
A slab goes straight on from the face, so it is right only where the faces round it stand square to
it and stay where they are. Where one of them slants, or is moved too, _carried() is used: the
faces one after the other, each between its old and its new place and the carried on faces round it.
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
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets

from . import bodynames
from . import pickguard
from . import naming
from . import simplefeature as sf
from .facemerge import tidy

TYPE = "PartDesign::FeatureAdditivePython"
COMMAND = "SWStyle_MoveFace"
ICON = "FEATURES_MOVE_FACE"
MODES = ["Offset", "Translate", "Rotate"]
V = App.Vector


def _outside(base, tool):
    try:
        return base.common(tool, 1e-6).Volume < 0.5 * tool.Volume
    except Exception:
        return not base.isInside(tool.CenterOfMass, 1e-6, False)


def axis_of(link):
    """(point, direction) of a picked straight edge, axis or cylindrical face, else None."""
    if not link:
        return None
    src, subs = link
    sub = subs[0] if subs else ""
    if src.isDerivedFrom("App::Line") or src.TypeId == "PartDesign::Line":
        return src.Placement.Base, src.Placement.Rotation.multVec(V(1, 0, 0) if src.isDerivedFrom("App::Line") else V(0, 0, 1))
    try:
        el = src.Shape.getElement(sub)
    except Exception:
        return None
    if el.ShapeType == "Edge" and type(el.Curve).__name__ in ("Line", "LineSegment"):
        a, b = el.Vertexes[0].Point, el.Vertexes[-1].Point
        return a, (b - a)
    if el.ShapeType == "Edge" and type(el.Curve).__name__ == "Circle":
        return el.Curve.Center, el.Curve.Axis
    if el.ShapeType == "Face" and type(el.Surface).__name__ == "Cylinder":
        return el.Surface.Center, el.Surface.Axis
    return None


def slab(base, face, mode, distance=0.0, delta=V(0, 0, 0), axis=None, angle=0.0):
    """(tool, add) for one face: the solid between the face and where it moves to."""
    if mode == "Rotate":
        if axis is None or abs(angle) < 1e-9:
            return None, True
        tool = face.revolve(axis[0], axis[1], angle)       # the wedge the face sweeps as it turns
        if tool.ShapeType != "Solid" and tool.Solids:
            tool = tool.Solids[0]
        return tool, _outside(base, tool)
    if mode == "Offset":
        if abs(distance) < 1e-9:
            return None, True
        grow = distance > 0
        tool = face.makeOffsetShape(abs(distance), 1e-6, False, False, 0, 0, True)
        if _outside(base, tool) != grow:
            tool = face.makeOffsetShape(-abs(distance), 1e-6, False, False, 0, 0, True)
        return tool, grow
    if delta.Length < 1e-9:
        return None, True
    tool = face.extrude(delta)
    return tool, _outside(base, tool)


def _tube(face):
    """(plug solid, its axis) when face is a whole cylinder (a hole wall or a round boss), else None."""
    surf = face.Surface
    if type(surf).__name__ != "Cylinder":
        return None
    u0, u1, _v0, _v1 = face.ParameterRange
    if abs((u1 - u0) - 2 * math.pi) > 1e-6:
        return None
    d = App.Vector(surf.Axis).normalize()
    ts = [(v.Point - surf.Center).dot(d) for v in face.Vertexes] or [0.0]
    lo, hi = min(ts), max(ts)
    if hi - lo < 1e-9:
        return None
    return Part.makeCylinder(surf.Radius, hi - lo, surf.Center + d * lo, d)


def _rigid(base, face, mode, delta, axis, angle):
    """SolidWorks moves a whole hole (or round boss) as one: the old one filled, the new one cut."""
    plug = _tube(face)
    if plug is None:
        return None
    to = plug.copy()
    if mode == "Translate":
        if delta.Length < 1e-9:
            return [], []
        to.translate(delta)
    else:
        if axis is None or abs(angle) < 1e-9:
            return [], []
        to.rotate(axis[0], axis[1], angle)
    hole = not base.isInside(plug.CenterOfMass, 1e-6, False)
    left = plug.cut(to)        # the old place, less where the new one overlaps it
    return ([left], [to]) if hole else ([to], [left])


def _turned_plane(base, face, axis, angle):
    """Rotate a flat face: the faces round it carry on to meet it where it turns out, and are cut
    short where it turns in (the region between the face's old and new planes, over the face)."""
    n = App.Vector(face.normalAt(*face.Surface.parameter(face.CenterOfMass))).normalize()
    rot = App.Rotation(App.Vector(axis[1]).normalize(), angle)
    centre = face.CenterOfMass
    c1 = axis[0] + rot.multVec(centre - axis[0])
    n1 = rot.multVec(n)
    size = base.BoundBox.DiagonalLength * 4 + 10
    inner = Part.makeBox(size, size, size, V(-size / 2, -size / 2, -size))
    inner.Placement = App.Placement(c1, App.Rotation(V(0, 0, 1), n1)).multiply(inner.Placement)
    outer = Part.makeBox(size, size, size, V(-size / 2, -size / 2, 0))
    outer.Placement = App.Placement(c1, App.Rotation(V(0, 0, 1), n1)).multiply(outer.Placement)
    adds = face.extrude(n * size).common(inner)
    cuts = face.extrude(n * -size).common(outer)
    return ([adds] if adds.Volume > 1e-9 else []), ([cuts] if cuts.Volume > 1e-9 else [])


def _round(face):
    """The whole cylinder a face is (a hole wall or a round boss): its surface, else None."""
    surf = face.Surface
    if type(surf).__name__ != "Cylinder":
        return None
    u0, u1, _v0, _v1 = face.ParameterRange
    return surf if abs((u1 - u0) - 2 * math.pi) < 1e-6 else None


def _beside(base, face, wires):
    """[(edge, neighbour)] along wires of face, which is a face of base."""
    out = []
    for edge in [e for wire in wires for e in wire.Edges]:
        out += [(edge, other) for other in base.ancestorsOfType(edge, Part.Face) if not other.isSame(face)]
    return out


def _square(edge, face, other):
    """other carries straight on from face at edge: the slab's own side."""
    ends = edge.ParameterRange
    for part in (0.21, 0.5, 0.83):
        p = edge.valueAt(ends[0] + part * (ends[1] - ends[0]))
        n = face.normalAt(*face.Surface.parameter(p))
        if abs(n.dot(other.normalAt(*other.Surface.parameter(p)))) > 1e-6:
            return False
    kind = type(other.Surface).__name__
    if kind in ("Cone", "Sphere", "Toroid"):
        return False                        # square at the edge only
    if kind == "Cylinder" and type(face.Surface).__name__ == "Plane":
        return V(other.Surface.Axis).cross(face.normalAt(0, 0)).Length < 1e-6
    return True


def _extended(surf, centre, size):
    """surf carried on a long way past centre, as a face, or None where that is not known."""
    kind = type(surf).__name__
    if kind == "Plane":
        n = V(surf.Axis).normalize()
        at = centre - n * (centre - surf.Position).dot(n)
        sheet = Part.makePlane(2 * size, 2 * size, V(-size, -size, 0))
        sheet.Placement = App.Placement(at, App.Rotation(V(0, 0, 1), n))
        return sheet
    if kind == "Cylinder":
        d = V(surf.Axis).normalize()
        at = surf.Center + d * ((centre - surf.Center).dot(d) - size)
        return _side(Part.makeCylinder(surf.Radius, 2 * size, at, d))
    if kind == "Cone":
        d = V(surf.Axis).normalize()
        if (centre - surf.Apex).dot(d) < 0:
            d = d * -1
        return _side(Part.makeCone(0, size * math.tan(abs(surf.SemiAngle)), size, surf.Apex, d))
    if kind == "Sphere":
        return Part.makeSphere(surf.Radius, surf.Center).Faces[0]
    if kind == "Toroid":
        return Part.makeTorus(surf.MajorRadius, surf.MinorRadius, surf.Center, surf.Axis).Faces[0]
    return None


def _side(solid):
    return next(f for f in solid.Faces if type(f.Surface).__name__ != "Plane")


def _half(at, n, size):
    """The half space behind the plane through at with the normal n, as a big box."""
    box = Part.makeBox(2 * size, 2 * size, 2 * size, V(-size, -size, -2 * size))
    box.Placement = App.Placement(at, App.Rotation(V(0, 0, 1), n))
    return box


def _between(face, centre, size, mode, distance, delta, axis, angle):
    """[(solid between where face's surface is and where it goes, add)], unbounded to the sides, or None."""
    if type(face.Surface).__name__ == "Plane":
        n = V(face.normalAt(0, 0)).normalize()
        if mode == "Rotate":
            turn = App.Rotation(V(axis[1]).normalize(), angle)
            to, n1 = axis[0] + turn.multVec(centre - axis[0]), turn.multVec(n)
            old, new = _half(centre, n, size), _half(to, n1, size)
            return [(s, True) for s in new.cut(old).Solids] + [(s, False) for s in old.cut(new).Solids]
        by = distance if mode == "Offset" else delta.dot(n)
        if abs(by) < 1e-9:
            return []
        slab_ = Part.makeBox(2 * size, 2 * size, abs(by), V(-size, -size, min(by, 0.0)))
        slab_.Placement = App.Placement(centre, App.Rotation(V(0, 0, 1), n))
        return [(slab_, by > 0)]
    surf = face.Surface
    if mode != "Offset" or type(surf).__name__ != "Cylinder":
        return None
    if abs(distance) < 1e-9:
        return []
    d = V(surf.Axis).normalize()
    at = surf.Center + d * ((centre - surf.Center).dot(d) - size)
    p = face.valueAt(*face.ParameterRange[::2])
    out = p - surf.Center - d * (p - surf.Center).dot(d)
    radius = surf.Radius + (distance if face.normalAt(*surf.parameter(p)).dot(out) > 0 else -distance)
    if radius < 1e-6:
        raise RuntimeError("The faces could not be moved this far")
    wide, thin = max(radius, surf.Radius), min(radius, surf.Radius)
    tube = Part.makeCylinder(wide, 2 * size, at, d).cut(Part.makeCylinder(thin, 2 * size, at, d))
    return [(s, distance > 0) for s in tube.Solids]


def _within(face):
    """A point inside face, a little way in from one of its edges (a mesh of a plate full of holes takes seconds)."""
    rim = Part.makeCompound(face.Edges)
    for edge in sorted(face.Edges, key=lambda e: -e.Length):
        if edge.Length < 1e-6:
            continue
        ends = edge.ParameterRange
        middle = (ends[0] + ends[1]) / 2
        at = edge.valueAt(middle)
        way = V(face.normalAt(*face.Surface.parameter(at))).cross(V(edge.tangentAt(middle)))
        if way.Length < 1e-6:
            continue
        step = way.normalize() * (edge.Length / 20.0)
        while step.Length > 1e-4:
            for p in (at + step, at - step):
                p = face.Surface.value(*face.Surface.parameter(p))
                # isInside() counts the edges of a face as inside
                if face.isInside(p, 1e-6, True) and rim.distToShape(Part.Vertex(p))[0] > 1e-5:
                    return p
            step = step * 0.5
    return face.CenterOfMass


def _on_face(solid, face):
    """solid stands on face: one of its own faces lies in it, or the other way round."""
    kind, inner = type(face.Surface), _within(face)
    return any(type(other.Surface) is kind and (face.isInside(_within(other), 1e-5, True) or other.isInside(inner, 1e-5, True))
               for other in solid.Faces)


class _Faces:
    """The faces of one shape, to find a picked face again after others were moved."""

    def __init__(self, shape):
        self.shape = shape
        self.all = [[face, face.BoundBox, None] for face in shape.Faces]

    def now(self, face):
        """What face has become: the faces on the same surface that lie over it."""
        kind, room, inner, out = type(face.Surface), face.BoundBox, _within(face), []
        room.enlarge(1e-3)                  # the box of a flat face has no height of its own to meet another one
        for entry in self.all:
            other, box, middle = entry
            if not box.intersect(room) or type(other.Surface) is not kind:
                continue
            if middle is None:
                middle = entry[2] = _within(other)
            same = face.Surface.value(*face.Surface.parameter(middle)).distanceToPoint(middle) < 1e-5
            # (FreeCAD's common of two faces that lie in each other is empty now and then: the points decide first)
            if same and (other.isSame(face) or face.isInside(middle, 1e-6, True) or other.isInside(inner, 1e-6, True)
                         or other.common(face).Area > 1e-6 * min(other.Area, face.Area)):
                out.append(other)
        return out


def _smooth(edge, face, other):
    """other runs on smoothly from face at edge (a fillet)."""
    ends = edge.ParameterRange
    p = edge.valueAt((ends[0] + ends[1]) / 2)
    n = face.normalAt(*face.Surface.parameter(p))
    return n.cross(other.normalAt(*other.Surface.parameter(p))).Length < 1e-5


def _needs_carrying(base, faces, mode, delta):
    """Straight slabs are not enough: a neighbour does not stand square to the face or is moved as well, or
    the face moves to the side too. Whole holes and round bosses always go this way."""
    flat = [type(face.Surface).__name__ == "Plane" for face in faces]
    if mode != "Offset" and not all(f or _round(face) is not None for f, face in zip(flat, faces)):
        return False                        # one outline with rounded corners: the slabs fit together
    known = _Faces(base)
    picked = [f for face in faces for f in known.now(face)]
    for face in picked:
        plane = type(face.Surface).__name__ == "Plane"
        if not plane:
            if _round(face) is not None:
                return True
            if type(face.Surface).__name__ != "Cylinder":
                continue
        elif mode == "Translate" and 1e-9 < abs(delta.dot(face.normalAt(0, 0))) < delta.Length * (1 - 1e-9):
            return True
        for edge, other in _beside(base, face, face.Wires):
            if any(other.isSame(f) for f in picked) or not _square(edge, face, other):
                return True
    return False


def _upright(edge, face, size):
    """The sheet through edge that stands square on face, carried on a long way; None where that is not known."""
    ends = edge.ParameterRange
    p = edge.valueAt((ends[0] + ends[1]) / 2)
    n = V(face.normalAt(*face.Surface.parameter(p))).normalize()
    kind, flat = type(edge.Curve).__name__, type(face.Surface).__name__ == "Plane"
    if kind == "Line":
        return _extended(Part.Plane(p, n.cross(edge.Curve.Direction)), p, size)
    if kind == "Circle" and flat:
        return _extended(Part.Cylinder(edge.Curve), p, size)
    if kind == "Circle":
        return _extended(Part.Plane(edge.Curve.Center, edge.Curve.Axis), p, size)
    if flat:
        sheet = edge.extrude(n * 2 * size)
        sheet.translate(n * -size)
        return sheet
    return None


def _own_side(edge, face, other, size):
    """A fillet that runs on smoothly from face at edge, carried on: its own half only, because the whole
    round closes in again over face. None for other surfaces."""
    surf, ends = other.Surface, edge.ParameterRange
    kind, p = type(surf).__name__, edge.valueAt((ends[0] + ends[1]) / 2)
    if kind not in ("Cylinder", "Toroid") or type(edge.Curve).__name__ != ("Line" if kind == "Cylinder" else "Circle"):
        return None
    d = V(surf.Axis).normalize()
    middle = surf.Center + d * (p - surf.Center).dot(d)
    if kind == "Toroid":
        out = p - middle
        middle = surf.Center + out * (surf.MajorRadius / out.Length)
        way = d.cross(out).normalize()
    else:
        way = d
    side, there = (p - middle).cross(way), _within(other)
    if kind == "Toroid":                    # anywhere round the ring: outside or inside its middle line
        far = there - surf.Center
        outward = (far - d * far.dot(d)).Length > surf.MajorRadius
        side = side if (side.dot(out) > 0) == outward else side * -1
    elif side.dot(there - p) < 0:
        side = side * -1
    half = Part.Arc(p, middle + side, middle * 2 - p).toShape()
    if kind == "Toroid":                    # as far round as the edge goes: its neighbours take over there
        sweep = 360.0 if edge.isClosed() else math.degrees(edge.Length / edge.Curve.Radius)
        return half.rotated(surf.Center, d, -sweep / 2).revolve(surf.Center, d, sweep)
    return half.translated(d * -size).extrude(d * 2 * size)


def _walls(base, face, wires, centre, size, waiting=None, upright=False):
    """The faces beyond the wires of face, carried on, or None where one of them can't be (a free-form face). A
    fillet that is moved as well (waiting) or does not reach (upright) ends the region with a sheet square to face."""
    walls, seen = [], []
    for edge, other in _beside(base, face, wires):
        smooth = _smooth(edge, face, other)
        if smooth and (upright or (waiting is not None and waiting(other))):
            wall = _upright(edge, face, size)
        elif any(other.isSame(f) for f in seen):
            continue
        else:
            seen.append(other)
            wall = (_own_side(edge, face, other, size) if smooth else None) or _extended(other.Surface, centre, size)
        if wall is None:
            return None
        walls.append(wall)
    return walls


def _drilled(base, face, size):
    """(the wires of face that count, what goes straight on through it: holes and bosses square to a flat face)"""
    if type(face.Surface).__name__ != "Plane":
        return face.Wires, []
    wires, through = [], []
    for wire in face.Wires:
        if wire.isSame(face.OuterWire) or not all(_square(e, face, o) for e, o in _beside(base, face, [wire])):
            wires.append(wire)
            continue
        lid = Part.Face(wire)
        n = V(lid.normalAt(0, 0)).normalize()       # along its own normal: the other way it comes out inside out
        plug = lid.extrude(n * 2 * size)
        plug.translate(n * -size)
        through.append(plug)
    return wires, through


def _cells(solid, walls, size, wanted):
    """The pieces of solid between walls that are wanted, or None where the walls leave them open."""
    pieces = solid.generalFuse(walls)[1][0] if walls else [solid]
    pieces = [c for c in pieces if c.ShapeType == "Solid" and wanted(c)]
    return None if any(c.BoundBox.DiagonalLength > size for c in pieces) else pieces


def _region(base, face, mode, distance, delta, axis, angle, waiting, upright=False):
    """(solids to add, solids to take away) between face, its new place and the faces round it carried on.
    None where these do not close."""
    centre = _within(face)
    size = 4 * base.BoundBox.DiagonalLength + 10
    bands = _between(face, centre, size, mode, distance, delta, axis, angle)
    if bands is None:
        return None
    wires, through = _drilled(base, face, size)
    walls = _walls(base, face, wires, centre, size, waiting, upright)
    if walls is None:
        return None
    ground = Part.Face(wires) if through else face
    adds, cuts = [], []
    for band, add in bands:
        cells = _cells(band, walls, size, lambda c: _on_face(c, ground))
        if cells is None:
            return None
        if through:
            cells = [s for c in cells for s in c.cut(through).Solids]
        (adds if add else cuts).extend(cells)
    return (adds, cuts) if adds or cuts or not bands else None


def _tube_region(base, face, mode, delta, axis, angle):
    """The same for a whole hole or round boss that is translated or rotated: it goes as one, from the
    face it starts at to the one it ends at."""
    surf = _round(face)
    if surf is None:
        return None
    d = V(surf.Axis).normalize()
    u0, u1, v0, v1 = face.ParameterRange
    p = surf.value((u0 + u1) / 2, (v0 + v1) / 2)
    centre = surf.Center + d * (p - surf.Center).dot(d)
    size = 4 * base.BoundBox.DiagonalLength + 10
    walls = _walls(base, face, face.Wires, centre, size)
    if walls is None:
        return None
    old = Part.makeCylinder(surf.Radius, 2 * size, centre - d * size, d)
    new, to = old.copy(), App.Vector(centre)
    if mode == "Translate":
        new.translate(delta)
        to = centre + delta
    else:
        new.rotate(axis[0], axis[1], angle)
        to = axis[0] + App.Rotation(V(axis[1]).normalize(), angle).multVec(centre - axis[0])
    here = _cells(old, walls, size, lambda c: _on_face(c, face))
    there = _cells(new, walls, size, lambda c: c.isInside(to, 1e-6, True))
    if not here or not there:
        return None
    gone = [s for c in here for s in c.cut(there).Solids]
    come = [s for c in there for s in c.cut(here).Solids]
    boss = face.normalAt(*surf.parameter(p)).dot(p - centre) > 0
    return (come, gone) if boss else (gone, come)


def _rounds(faces, known, ordered=False):
    """faces in groups that can be moved at the same time: no two of a group stand side by side.
    ordered: and a face waits until the ones beside it that come before it in faces have been moved."""
    items = []
    for picked in faces:
        now = known.now(picked)
        items.append((picked, now, [o for f in now for _e, o in _beside(known.shape, f, f.Wires)]))
    while items:
        group, rest = [], []
        for item in items:
            near = any(o.isSame(f) for _p, now, _b in group + (rest if ordered else []) for f in now for o in item[2])
            (rest if near else group).append(item)
        yield [item[0] for item in group], [item[0] for item in rest]
        items = rest


def _carried(base, faces, mode, distance, delta, axis, angle):
    """(shape, tools) with the faces round each moved face carried on to meet it, or cut short."""
    result, tools, known = base, [], _Faces(base)
    if mode == "Offset":                    # a small corner face moved out first is gone before its neighbours follow
        faces = sorted(faces, key=lambda f: f.Area, reverse=distance > 0)
    for group, later in _rounds(faces, known, mode == "Offset"):
        def waiting(other, known=known, later=later):
            return any(other.isSame(f) for picked in later for f in known.now(picked))
        adds, cuts = [], []
        for face in [f for picked in group for f in known.now(picked)]:
            got = None
            if mode != "Offset":
                got = _tube_region(result, face, mode, delta, axis, angle) or _rigid(result, face, mode, delta, axis, angle)
            for upright in (False, True):
                if got is None:
                    got = _region(result, face, mode, distance, delta, axis, angle, waiting, upright)
            if got is None:                 # a free-form face or neighbour: straight on from the face
                tool, add = slab(result, face, mode, distance, delta, axis, angle)
                got = ([tool], []) if add else ([], [tool])
            for some, new in zip((adds, cuts), got):
                some += [t for t in new if t is not None and not t.isNull() and t.Volume > 1e-9]
        if adds:
            result = result.fuse(adds, 1e-6)
        if cuts:
            result = result.cut(cuts, 1e-6)
        if adds or cuts:
            result = _tidied(result)
            known = _Faces(result)
        tools += adds + cuts
    return result, tools


def _tidied(shape):
    try:
        return tidy(shape)
    except Exception as _fw_err:
        _fw_log("moveface.py:170", _fw_err)
    return shape


def _slides(face, mode, axis):
    """A flat face turned about an axis square to it stays in its own plane: nothing moves."""
    if mode != "Rotate" or axis is None or type(face.Surface).__name__ != "Plane":
        return False
    return V(axis[1]).normalize().cross(face.normalAt(0, 0)).Length < 1e-7


def moved(base, faces, mode, distance=0.0, delta=V(0, 0, 0), axis=None, angle=0.0, carry=True):
    faces = [f for f in faces if not _slides(f, mode, axis)]
    if carry and faces and (mode != "Rotate" or (axis is not None and abs(angle) > 1e-9)) \
            and _needs_carrying(base, faces, mode, delta):
        got = _carried(base, faces, mode, distance, delta, axis, angle)
        if not got[0].isValid() or not got[0].Solids:
            raise RuntimeError("The faces could not be moved this far")
        return got
    adds, cuts = [], []
    for face in faces:
        if mode in ("Translate", "Rotate"):
            got = _rigid(base, face, mode, delta, axis, angle)
            if got is None and mode == "Rotate" and type(face.Surface).__name__ == "Plane" and axis is not None \
                    and abs(angle) > 1e-9:
                got = _turned_plane(base, face, axis, angle)
            if got is not None:
                adds += got[0]
                cuts += got[1]
                continue
        tool, add = slab(base, face, mode, distance, delta, axis, angle)
        if tool is None or tool.isNull() or tool.Volume < 1e-9:
            continue
        (adds if add else cuts).append(tool)
    result = base
    if adds:
        result = result.fuse(adds, 1e-6)
    if cuts:
        result = result.cut(cuts, 1e-6)
    result = _tidied(result)
    if not result.isValid() or not result.Solids:
        raise RuntimeError("The faces could not be moved this far")
    return result, adds + cuts


def _on(face, p):
    """(the point of face's surface nearest to p, the direction square to it there)."""
    u, v = face.Surface.parameter(p)
    return face.Surface.value(u, v), face.normalAt(u, v)


def _same_line(a, b):
    """Two edges lie on one line or circle: either gives the same axis."""
    kind = type(a.Curve).__name__
    if kind != type(b.Curve).__name__ or kind not in ("Line", "Circle"):
        return False
    way = V(a.Curve.Direction if kind == "Line" else a.Curve.Axis)
    if kind == "Circle":
        return a.Curve.Center.distanceToPoint(b.Curve.Center) < 1e-6 and way.cross(V(b.Curve.Axis)).Length < 1e-6
    return all((v.Point - a.Vertexes[0].Point).cross(way).Length < 1e-6 for v in b.Vertexes)


def before(obj, shown, element, point=None):
    """The name of a face or edge clicked on shown (the feature itself while its page is open), on the part before the Move
    Face, or None. The faces have other numbers there, the ones round a moved face grew or shrank, and the moved
    ones stood elsewhere. point: where it was clicked, in the document."""
    from . import ownframe
    base, mine = obj.BaseFeature.Shape, shown.Shape.getElement(element)
    if mine.ShapeType == "Edge":
        return next(("Edge%d" % i for i, e in enumerate(base.Edges, 1) if _same_line(mine, e)), None)
    p = ownframe.holder(shown).inverse().multVec(V(*point)) if point else mine.CenterOfMass
    p = mine.distToShape(Part.Vertex(p))[1][0][0]
    way = mine.normalAt(*mine.Surface.parameter(p))
    found = []
    for i, face in enumerate(base.Faces, 1):
        if type(face.Surface) is type(mine.Surface):
            at, normal = _on(face, p)
            if (at.distanceToPoint(p) < 1e-5 and abs(way.dot(normal)) > 1 - 1e-6
                    and mine.common(face).Area > 1e-6 * min(mine.Area, face.Area)):
                found.append((face.distToShape(Part.Vertex(p))[0], i))
    if not found:
        axis = axis_of(obj.Axis) if obj.Mode == "Rotate" else None
        for name in obj.Faces[1] if obj.Faces else ():
            face = base.getElement(name)
            if type(face.Surface) is not type(mine.Surface):
                continue
            old, by = p, 0.0
            if obj.Mode == "Translate":
                old = p - obj.Delta
            elif obj.Mode == "Offset":
                by = abs(float(obj.Distance))
            elif axis is not None:
                back = App.Rotation(axis[1], float(obj.Angle) * (1 if obj.Reverse else -1))
                old = axis[0] + back.multVec(p - axis[0])
            at = _on(face, old)[0]
            if abs(at.distanceToPoint(old) - by) < 1e-4:
                found.append((face.distToShape(Part.Vertex(at))[0], int(name[4:])))
    return "Face%d" % min(found)[1] if found else None


def carry_on(obj):
    """From now on obj carries the faces round it on. A Move Face saved before this was there keeps its
    shape until it is changed."""
    if "CarryNeighbours" not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", "CarryNeighbours", "Move Face",
                        "The faces round the moved ones carry on to meet them")
        obj.setEditorMode("CarryNeighbours", 2)
    if not obj.CarryNeighbours:
        obj.CarryNeighbours = True


class MoveFaceFeature:
    def __init__(self, obj):
        self.setup(obj)
        carry_on(obj)
        obj.Proxy = self

    def setup(self, obj):
        def add(kind, name, tip):
            if name not in obj.PropertiesList:
                obj.addProperty(kind, name, "Move Face", tip)
        add("App::PropertyLinkSub", "Faces", "Faces to move")
        add("App::PropertyEnumeration", "Mode", "Offset along each face's normal, or Translate by Delta X/Y/Z")
        add("App::PropertyDistance", "Distance", "Offset distance (positive moves the face out of the material)")
        add("App::PropertyBool", "Reverse", "Offset the other way")
        add("App::PropertyVector", "Delta", "Translate by this vector")
        add("App::PropertyLinkSub", "Axis", "Rotate: the axis (an edge, axis or cylindrical face)")
        add("App::PropertyAngle", "Angle", "Rotate: the angle")
        current = getattr(obj, "Mode", None)
        obj.Mode = MODES
        if current in MODES:
            obj.Mode = current
        if float(obj.Distance) == 0 and obj.Delta.Length == 0:
            obj.Distance = 5.0

    def execute(self, obj):
        base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
        if base is None or base.isNull():
            raise RuntimeError("Move Face needs a part")
        if obj.Faces is None or not obj.Faces[1]:
            sf.store(obj, base)
            return
        source, subs = obj.Faces
        from . import stalepicks
        if stalepicks.lost_in_file(obj):        # not moved, as the file was saved
            subs = [sub for sub in subs if "?" not in sub]
        faces = [sf._element(source, source.Shape, sub, (obj, "Faces")) for sub in subs if "Face" in sub.split(".")[-1]]
        distance = -float(obj.Distance) if obj.Reverse else float(obj.Distance)
        axis = axis_of(obj.Axis) if obj.Mode == "Rotate" else None
        if obj.Mode == "Rotate" and axis is None:
            raise RuntimeError("Pick the axis to rotate about: an edge, an axis or a cylindrical face")
        angle = float(obj.Angle) * (-1 if obj.Reverse else 1)
        result, tools = moved(base, faces, obj.Mode, distance, obj.Delta, axis, angle,
                              getattr(obj, "CarryNeighbours", False))
        solids = result.Solids
        sf.store(obj, solids[0] if len(solids) == 1 else bodynames.compound(solids),
                 Part.makeCompound(tools) if tools else None)

    def onDocumentRestored(self, obj):
        self.setup(obj)
        obj.Proxy = self

    def dumps(self):
        return None

    def loads(self, state):
        return None


class MoveFaceView:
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
            _fw_log("moveface.py:243", _fw_err)
        return ":/icons/Part_Offset.svg"

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        Gui.Control.showDialog(MoveFacePanel(vobj.Object))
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


class MoveFacePanel:
    """The Move Face PropertyManager."""

    def __init__(self, obj):
        self.obj = obj
        if not obj.Document.HasPendingTransaction:
            # Edit Feature: without a step of its own Cancel keeps the changes and Undo has nothing to undo
            obj.Document.openTransaction("Edit " + obj.Label)
        self.box = QtWidgets.QWidget()
        self.box.setWindowTitle("Move Face")
        self.box.setProperty("swstyle_pm_title", "Move Face")
        self.box.setProperty("swstyle_pm_icon", ICON)
        form = QtWidgets.QFormLayout(self.box)
        self.offset = QtWidgets.QRadioButton("Offset")
        self.translate = QtWidgets.QRadioButton("Translate")
        self.rotate = QtWidgets.QRadioButton("Rotate")
        {"Translate": self.translate, "Rotate": self.rotate}.get(obj.Mode, self.offset).setChecked(True)
        row = QtWidgets.QVBoxLayout()           # one under the other: the page fits the 300 px pane (look audit AO2)
        row.addWidget(self.offset)
        row.addWidget(self.translate)
        row.addWidget(self.rotate)
        form.addRow(row)
        self.faces = QtWidgets.QListWidget()
        self.faces.setMaximumHeight(64)
        self.faces.setToolTip("Faces to move: pick them in the graphics area (pick again to remove)")
        self.faces.setProperty("swpickbox", True)       # a selection box: SolidWorks' blue strip, as the other pick boxes
        form.addRow(self.faces)
        # SolidWorks: the values sit in their own Parameters group under Move Face
        self.params = QtWidgets.QWidget()
        self.params.setObjectName("SWMoveFaceParameters")
        self.params.setWindowTitle("Parameters")
        form = QtWidgets.QFormLayout(self.params)
        self.distance = self._spin("Distance", abs(float(obj.Distance)))
        form.addRow("Distance", self.distance)
        self.reverse = QtWidgets.QCheckBox("Reverse direction")
        self.reverse.setChecked(obj.Reverse or float(obj.Distance) < 0)
        form.addRow(self.reverse)
        self.axis = QtWidgets.QListWidget()
        self.axis.setObjectName("SWMoveFaceAxis")
        self.axis.setMaximumHeight(26)
        self.axis.setToolTip("Axis: pick an edge, an axis or a cylindrical face (Ctrl+pick when the faces box is filling)")
        form.addRow("Axis", self.axis)
        from .filletpm import _spin
        self.angle = _spin(None, "SWMoveFaceAngle", "deg", 0.0, 360.0)
        self.angle.setDecimals(12)
        angle = abs(float(obj.Angle))
        self.angle.setValue(angle if obj.Mode == "Rotate" else angle or 10.0)
        form.addRow("Angle", self.angle)
        self.dx, self.dy, self.dz = (self._spin("Delta" + name, value, -100000.0)
                                     for name, value in zip("XYZ", (obj.Delta.x, obj.Delta.y, obj.Delta.z)))
        self.delta_rows = []
        for label, spin in (("Delta X", self.dx), ("Delta Y", self.dy), ("Delta Z", self.dz)):
            form.addRow(label, spin)
            self.delta_rows.append((form.labelForField(spin), spin))
        self.error = QtWidgets.QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #c00000;")
        form.addRow(self.error)
        self.form = [self.box, self.params]
        for spin in (self.distance, self.dx, self.dy, self.dz, self.angle):
            spin.valueChanged.connect(self._changed)
        self.reverse.toggled.connect(self._changed)
        for radio in (self.offset, self.translate, self.rotate):
            radio.toggled.connect(lambda checked: self._changed() if checked else None)
        self._show()
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)
        try:
            # Faces to move: a click by a face's edge stays on the face (not while a Rotate still waits
            # for its axis, which may be an edge)
            from . import facehover
            facehover.faces_only(self, lambda me: me.box.isVisible() and not (me.obj.Mode == "Rotate" and not me.obj.Axis))
        except Exception:
            pass

    def _spin(self, name, value, low=0.0):
        # A partially typed "6.35m" would rebuild the part at 6350 mm
        # before the second m arrived. Keep the edit local until commit.
        from .filletpm import _spin
        spin = _spin(None, "SWMoveFace" + name, "mm", low, 100000.0)
        spin.setDecimals(12)
        spin.setValue(float(value))
        return spin

    def addSelection(self, doc, name, sub, point):
        if pickguard.stale(self, self.obj):
            return
        if doc != self.obj.Document.Name:
            return
        QtCore.QTimer.singleShot(0, lambda: self._picked(name, sub, point))

    def _picked(self, name, sub, point):
        obj = self.obj
        if pickguard.stale(self, obj) or obj.BaseFeature is None:
            return
        from . import refplane
        target, element = refplane.resolve(obj.Document.getObject(name), sub)
        if target is not None and target.TypeId == "PartDesign::Body":
            target = target.Tip
        if target is None:
            return
        line = target.isDerivedFrom("App::Line") or target.TypeId == "PartDesign::Line"
        source = target if line else obj.BaseFeature
        if not line and element.startswith(("Face", "Edge")) and target is not obj.BaseFeature:
            ours = target.getParentGeoFeatureGroup() == obj.getParentGeoFeatureGroup()
            if ours and element.startswith("Edge") and not target.isDerivedFrom("PartDesign::Feature"):
                source = target                 # a line of a sketch in this body is an axis as it is
            else:                               # another body's faces have nothing to do with this one's
                element = before(obj, target, element, point) if ours else None
            if not element:
                Gui.Selection.clearSelection()
                Gui.getMainWindow().statusBar().showMessage(
                    "This is not on the part as it was before the Move Face. Select a face of that part.", 4000)
                return
        if obj.Mode == "Rotate" and (not element.startswith("Face") or not obj.Axis):
            if line or element.startswith("Edge") or self._cylinder(element):
                self.set_axis(source, element)
                return
        if element.startswith("Face"):
            self.toggle(element)

    def _cylinder(self, face):
        try:
            return type(self.obj.BaseFeature.Shape.getElement(face).Surface).__name__ == "Cylinder"
        except Exception:
            return False

    def set_axis(self, target, sub):
        self.obj.Axis = (target, [sub] if sub else [])
        Gui.Selection.clearSelection()
        self._changed()

    def toggle(self, face):
        source = self.obj.BaseFeature
        if source is None:
            return
        subs = list(self.obj.Faces[1]) if self.obj.Faces is not None else []
        if face in subs:
            subs.remove(face)
        else:
            subs.append(face)
        self.obj.Faces = (source, subs) if subs else None
        Gui.Selection.clearSelection()
        self._changed()

    def _changed(self, *args):
        obj = self.obj
        carry_on(obj)
        obj.Mode = "Rotate" if self.rotate.isChecked() else "Translate" if self.translate.isChecked() else "Offset"
        # Editing one mode must not write defaults to invisible fields.
        if obj.Mode == "Translate":
            obj.Delta = V(self.dx.value(), self.dy.value(), self.dz.value())
        else:
            obj.Reverse = self.reverse.isChecked()
            if obj.Mode == "Rotate":
                obj.Angle = self.angle.value()
            else:
                obj.Distance = self.distance.value()
        from . import configedits
        configedits.keep(obj)       # a number per configuration stays per configuration
        obj.Document.recompute()
        self._show()

    def _show(self):
        obj = self.obj
        self.faces.clear()
        if obj.Faces is not None:
            self.faces.addItems(list(obj.Faces[1]))
        offset, rotate = obj.Mode == "Offset", obj.Mode == "Rotate"
        lay = self.params.layout()
        for widget in (self.distance, lay.labelForField(self.distance)):
            widget.setVisible(offset)
        self.reverse.setVisible(offset or rotate)
        for widget in (self.axis, lay.labelForField(self.axis), self.angle, lay.labelForField(self.angle)):
            widget.setVisible(rotate)
        self.axis.clear()
        if obj.Axis:
            self.axis.addItem("%s %s" % (obj.Axis[0].Label, ",".join(obj.Axis[1])))
        for label, spin in self.delta_rows:
            label.setVisible(obj.Mode == "Translate")
            spin.setVisible(obj.Mode == "Translate")
        bad = "Invalid" in obj.State
        self.error.setText(obj.getStatusString() if bad else "")
        self.error.setVisible(bad)

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("moveface.py:419", _fw_err)
        Gui.ActiveDocument.resetEdit()
        Gui.Control.closeDialog()

    def accept(self):
        # The confirmation corner can be used without leaving the field.
        for box in (self.distance, self.dx, self.dy, self.dz, self.angle):
            if box.isHidden() or not box.isEnabled():
                continue
            if not box._valid_entry():
                box.setFocus()
                box.selectAll()
                return False
            if box._typed_size or box.lineEdit().isModified():
                box.interpretText()
        doc = self.obj.Document
        doc.recompute()
        if "Invalid" in self.obj.State or self.obj.Faces is None:
            self.error.setText(self.obj.getStatusString() if "Invalid" in self.obj.State else "Pick the faces to move")
            self.error.setVisible(True)
            return False
        doc.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        from . import asmincontext
        asmincontext.cancel(doc)
        doc.recompute()
        self._close()
        return True


def _body(doc):
    try:
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception:
        body = None
    if body is None:
        bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
        body = bodies[0] if len(bodies) == 1 else None
    return body


def make(doc=None, faces=None):
    """A Move Face in the active body with its PropertyManager open; faces = ["Face3", ...] of the tip."""
    doc = doc or App.ActiveDocument
    body = _body(doc) if doc is not None else None
    if body is None or body.Tip is None:
        App.Console.PrintWarning("FreeCAD: Move Face needs a body with a solid\n")
        return None
    from . import asmincontext
    doc = asmincontext.begin(doc)       # the part's own file while it is edited in an assembly
    doc.openTransaction("Move Face")
    try:
        obj = body.newObject(TYPE, "MoveFace")
        MoveFaceFeature(obj)
        if Gui.ActiveDocument is not None:
            MoveFaceView(obj.ViewObject)
        obj.Label = naming.next_label(doc, "Move Face")
        if faces:
            obj.Faces = (obj.BaseFeature, list(faces))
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


def _picked_faces():
    from . import asmincontext
    ctx, out = asmincontext._front(), []
    for sel in Gui.Selection.getSelectionEx("" if ctx is None else "*"):
        if ctx is not None and sel.Object.Document is not ctx[2].Document:
            continue            # a face of another component of the assembly
        out += [sub.split(".")[-1] for sub in sel.SubElementNames if sub.split(".")[-1].startswith("Face")]
    return out


class _Command:
    def GetResources(self):
        return {"MenuText": "Move Face",
                "ToolTip": "Offsets or translates faces of the part; the faces around them follow.",
                "Pixmap": "Part_Offset"}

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
            make(faces=_picked_faces())


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, _Command())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Move Face command not added (%s)\n" % error)
