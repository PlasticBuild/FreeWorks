# SPDX-License-Identifier: LGPL-2.1-or-later
"""Offsetting surfaces of several faces, for Offset Surface and Thicken.

At an outer corner the offset faces are carried on until they meet, so a sharp corner stays sharp; FreeCAD's plain
offset puts a round strip there. When the kernel cannot do that the round corner is used, and when it cannot close a
slab by itself (an open box thickened inwards, a box with a fillet) the slab is built here: the surface, its offset,
and a strip along each open edge."""

import math

import FreeCAD as App
import Part

from . import aside

TOL = 1e-6
ARC, SHARP = 0, 2       # how the kernel joins two faces that part at a corner
LOOSE = 0.01            # mm; offsets of 90 random groups of faces had 0.0001 or less, or 0.5 to 14
PIECES = 40             # faces: with more, joining slabs of single faces takes too long
ENDLESS = ("FreeCAD finds no end offsetting this surface by this much. Try another distance, the other side "
           "or fewer faces")


class Endless(RuntimeError):
    """The call was not made: it would never have come back, or would have closed FreeCAD."""


def tried(shape, distance, *how, least=None):
    """shape.makeOffsetShape(distance, *how), after a trial in another FreeCAD. About one whole body in
    400 stands still or takes minutes, also with flat and round faces alone, and now and then an open surface, with sharp and with
    round corners. Two flat faces side by side can do it too. Only a single face is not tried first.
    least: seconds, where the person waits and a longer trial follows."""
    faces = shape.Faces
    if len(faces) > 1 and not aside.comes_back(shape, "makeOffsetShape", distance, *how, least=least):
        raise Endless(ENDLESS)
    # a copy: FreeCAD loosens the corners of what it is given, by up to some centimetres where it doesn't get the corners of
    # the wall right, and later cuts and bosses on the part that the faces are from lose a piece of it
    given = shape.copy() if len(faces) > 1 else shape
    return given.makeOffsetShape(distance, *how)


def hollowed(solid, open_faces, thickness, *how):
    """solid.makeThickness(open_faces, thickness, *how), after a trial in another FreeCAD: with sharp corners about one lofted solid
    in ten never comes back."""
    places = [next(i for i, f in enumerate(solid.Faces) if f.isSame(face)) for face in open_faces]
    if not aside.comes_back(solid, "makeThickness", places, thickness, *how):
        raise Endless("FreeCAD finds no end making a wall of this thickness here. Try another thickness or the other side")
    return solid.makeThickness(open_faces, thickness, *how)


def _good(shape, of=None, distance=0.0):
    """of: what the shape was made from. FreeCAD calls an offset valid whose edges miss each other by millimetres."""
    return shape is not None and not shape.isNull() and shape.isValid() and bool(shape.Faces) and \
        (of is None or not loose(shape, of, distance))


def loose(shape, of, distance):
    """Whether the corners of an offset or a wall stand open (right ones are as tight as what they were made from), or it goes
    on without end."""
    return shape.getTolerance(1) > max(LOOSE, 10 * of.getTolerance(1)) or _endless(shape, of, distance)


def _endless(shape, of, distance):
    box = of.BoundBox
    box.enlarge(10 * abs(distance) + box.DiagonalLength)        # (the box of a free-form face is larger than the face)
    return not box.isInside(shape.BoundBox) or bool(shape.Solids) and \
        not 1e-9 < abs(shape.Volume) <= box.XLength * box.YLength * box.ZLength


def offset(shape, distance, sharp=True):
    """shape (a face or a shell) offset by distance."""
    near = None
    if sharp and len(shape.Faces) > 1:
        try:
            got = tried(shape, distance, TOL, False, False, 0, SHARP, False)
            whole = _good(got) and len(got.Faces) == len(shape.Faces) and not _cut_short(got, shape, distance)
            if whole and _good(got, shape, distance):
                return got
            if whole and not _endless(got, shape, distance):
                near = _near(shape, distance) or got
            got = _far_side(shape, distance)
            if got is not None:
                return got
        except Exception as error:
            App.Console.PrintLog("FreeCAD offsetjoin: %s\n" % error)
        if near is not None and not all(map(_simple, map(_flat, shape.Faces))):
            return near         # twisted faces can't meet exactly over their edge: FreeCAD closes that corner by its tolerance
    got = tried(shape, distance, TOL, False, False, 0, ARC, False)
    if near is not None and (not _good(got, shape, distance) or len(_groups(got.Faces)) != len(_groups(shape.Faces))):
        return near             # (at an inner corner the round way's faces run past each other)
    return got


def _near(shape, distance):
    """The sharp offset of flat free-form faces, as the sides of a loft, made from their planes, or None. Made from the
    free-form faces it is up to some per cent too large."""
    from . import sewtol
    flat = [_flat(face) for face in shape.Faces]
    if all(map(_simple, shape.Faces)) or not all(map(_simple, flat)):
        return None
    try:
        plain = sewtol.sewn(flat, 1e-6)
        got = tried(plain, distance, TOL, False, False, 0, SHARP, False)
        if len(plain.Faces) == len(got.Faces) == len(flat) and _good(got) and not _endless(got, shape, distance):
            return got
    except Exception as error:
        App.Console.PrintLog("FreeCAD offsetjoin: %s\n" % error)
    return None


def folds(face, distance, n=5):
    """True when the whole face turns inside out over this distance: a round face whose radius is smaller. The kernel
    still makes a shape then, and it is a wrong one."""
    u0, u1, v0, v1 = face.ParameterRange
    for i in range(n):
        for j in range(n):
            u, v = u0 + (u1 - u0) * (i + 0.5) / n, v0 + (v1 - v0) * (j + 0.5) / n
            p = face.valueAt(u, v)
            q = p + face.normalAt(u, v) * distance
            for a, b in ((u + (u1 - u0) * 1e-3, v), (u, v + (v1 - v0) * 1e-3)):
                step = face.valueAt(a, b) - p
                if (face.valueAt(a, b) + face.normalAt(a, b) * distance - q).dot(step) < 0:
                    break
            else:
                return False
    return True


def slab(shape, distance, sharp=True):
    """The solid between shape and its offset. The kernel's own slab comes second: its flat sides are splines that
    only look flat, so no sketch and no mate would take them."""
    got = _walled(shape, distance, sharp) if sharp else None
    if got is not None:
        return got
    stood = open_ = False
    rough = None
    for join in (SHARP, ARC) if sharp and len(shape.Faces) > 1 else (ARC, SHARP):
        try:
            got = tried(shape, distance, TOL, False, False, 0, join, True)
            if _good(got, shape, distance) and got.Solids:
                return got
            open_ = open_ or _good(got)
            if rough is None and _good(got) and got.Solids and not _endless(got, shape, distance):
                rough = got
        except Endless:
            stood = True
        except Exception as error:
            App.Console.PrintLog("FreeCAD offsetjoin: %s\n" % error)
    got = pieced(shape, distance) if sharp else _walled(shape, distance, sharp)
    if got is None and not all(map(_simple, map(_flat, shape.Faces))):
        # twisted faces, as the sides of a loft from a square to a turned square: the ends of their walls, square to each face,
        # can't meet at the rim, and FreeCAD closes that corner by its tolerance
        got = (_walled(shape, distance, sharp, False) if sharp else None) or rough
    if got is None and stood:
        raise RuntimeError("FreeCAD finds no end thickening this surface by this much. Try another thickness, the other side "
                           "or fewer faces")
    if got is None and open_:
        raise RuntimeError("FreeCAD leaves the corners of this wall open. Try fewer faces, another thickness or the other side")
    if got is None:
        raise RuntimeError("The surface cannot be thickened by this much: it would run into itself. Try a smaller "
                           "thickness or the other side")
    return got


def _open_wires(shape):
    """The open edges of a shell or a face, each run of them as edges in order."""
    shell = shape if shape.ShapeType == "Shell" else Part.Shell(shape.Faces)
    return [list(run) for run in Part.sortEdges(shell.getFreeEdges().Edges)]


def _walk(run):
    """(start, middle, end) of each edge, all along the way the run goes."""
    out = []
    for k, edge in enumerate(run):
        a, b = edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)
        if out:
            back = (b - out[-1][2]).Length < (a - out[-1][2]).Length
        elif len(run) > 1:
            other = run[1]
            nxt = other.valueAt(other.FirstParameter), other.valueAt(other.LastParameter)
            back = min((a - q).Length for q in nxt) < min((b - q).Length for q in nxt)
        else:
            back = False
        out.append((b, _middle(edge), a) if back else (a, _middle(edge), b))
    return out


def _middle(edge):
    return edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)


def _runs_back(a, b):
    """True when edge b runs the other way than edge a beside it."""
    if a.isClosed() and b.isClosed():
        return a.tangentAt(a.FirstParameter).dot(b.tangentAt(b.FirstParameter)) < 0
    p, q = a.valueAt(a.FirstParameter), a.valueAt(a.LastParameter)
    r, s = b.valueAt(b.FirstParameter), b.valueAt(b.LastParameter)
    return (p - s).Length + (q - r).Length < (p - r).Length + (q - s).Length


def _turned(a, b, back):
    """The strip between two arcs or circles about one axis: part of a cylinder, a cone or a flat ring. Else None."""
    one, two = a.Curve, b.Curve
    if not (isinstance(one, Part.Circle) and isinstance(two, Part.Circle)):
        return None
    axis = App.Vector(one.Axis)
    if two.Axis.cross(axis).Length > 1e-7 or (two.Center - one.Center).cross(axis).Length > 1e-6:
        return None
    start = a.valueAt(a.FirstParameter)
    to, end = (b.LastParameter, b.FirstParameter) if back else (b.FirstParameter, b.LastParameter)
    to, end = b.valueAt(to), b.valueAt(end)
    if (to - start).Length < 1e-9:
        return None
    if a.isClosed() and abs((two.Center - one.Center).dot(axis)) < 1e-7:
        outer, inner = (a, b) if one.Radius > two.Radius else (b, a)
        return Part.Face([Part.Wire(outer), Part.Wire(inner)], "Part::FaceMakerBullseye")
    angle = math.degrees(a.LastParameter - a.FirstParameter)
    turn = App.Rotation(axis, angle)
    if (one.Center + turn.multVec(start - one.Center) - a.valueAt(a.LastParameter)).Length > 1e-6:
        return None
    if (one.Center + turn.multVec(to - one.Center) - end).Length > 1e-6:
        return None
    return Part.makeLine(start, to).revolve(one.Center, axis, angle)


def strip(a, b):
    """The strip of surface between two edges: flat, cylindrical or conical when they allow it."""
    back = _runs_back(a, b)
    try:
        face = _turned(a, b, back)
        if face is not None and face.isValid():
            return face
    except Exception as error:
        App.Console.PrintLog("FreeCAD offsetjoin: %s\n" % error)
    if back:
        curve = b.Curve.toBSpline(b.FirstParameter, b.LastParameter)
        curve.reverse()
        b = curve.toShape()
    face = Part.makeRuledSurface(a, b).Faces[0]
    if face.findPlane() is None:
        return face
    try:
        flat = Part.Face(Part.Wire(Part.sortEdges(face.OuterWire.Edges)[0]))
        if flat.isValid() and abs(flat.Area - face.Area) < 1e-6 * max(1.0, face.Area):
            return flat
    except Exception as error:
        App.Console.PrintLog("FreeCAD offsetjoin: %s\n" % error)
    return face


def _match(run, runs):
    """The run of open edges of the offset that belongs to run: (edges in the same order, how far apart)."""
    best = None
    n = len(run)
    mine = _walk(run)
    for other in runs:
        if len(other) != n:
            continue
        theirs = _walk(other)
        flipped = [(b, m, a) for a, m, b in reversed(theirs)]
        for edges, points in ((other, theirs), (list(reversed(other)), flipped)):
            for k in range(n):
                far = sum((p - q).Length for ps, qs in zip(mine, points[k:] + points[:k]) for p, q in zip(ps, qs))
                if best is None or far < best[1]:
                    best = (edges[k:] + edges[:k], far)
    return best


def _fuse_ends(faces, tol):
    """False: FreeCAD finds no end joining these faces by a boolean, as happens now and then with free-form ones. slab then goes another way."""
    return all(map(_simple, faces)) or aside.comes_back(Part.makeCompound(faces), "fuse", tol, most=3)


def _simple(face):
    try:
        return isinstance(face.Surface, (Part.Plane, Part.Cylinder, Part.Cone, Part.Sphere, Part.Toroid))
    except TypeError:       # a kind of surface that FreeCAD has no name for
        return False


def _flat(face):
    """The face, on a plane if it is a free-form face that is flat, as the sides of a loft are."""
    if _simple(face):
        return face
    plane = face.findPlane(1e-6)
    if plane is None:
        return face
    try:
        flat = Part.Face(plane, face.Wires) if len(face.Wires) == 1 else Part.Face(face.Wires, "Part::FaceMakerBullseye")
    except Exception:
        return face
    u, v = face.Surface.parameter(face.Vertexes[0].Point)
    if flat.normalAt(0, 0).dot(face.normalAt(u, v)) < 0:
        flat.reverse()
    return flat if flat.isValid() and abs(flat.Area - face.Area) <= 1e-6 * face.Area else face


def _walled(shape, distance, sharp, tight=True):
    """The slab built from the surface, its offset and a strip along each open edge, or None."""
    from . import sewtol
    try:
        shape = shape.copy()            # the strips are drawn from its edges, which changes them
        top = offset(shape, distance, sharp)
        if (loose if tight else _endless)(top, shape, distance):
            return None
        runs, others = _open_wires(shape), _open_wires(top) if top.ShapeType != "Compound" else []
        if not runs or len(others) != len(runs):
            return None
        faces = [f.copy() for f in shape.Faces] + [f.copy() for f in top.Faces]
        for run in runs:
            found = _match(run, others)
            if found is None:
                return None
            faces.extend(strip(a, b) for a, b in zip(run, found[0]))
        sewn = sewtol.sewn(faces, 1e-5, ends=_fuse_ends)
        shells = [s for s in sewn.Shells if s.isClosed()]
        if len(shells) != 1 or len(shells[0].Faces) != len(faces):
            return None
        solid = Part.Solid(shells[0])
        if solid.Volume < 0:
            solid.reverse()
        return solid if solid.isValid() and not (loose if tight else _endless)(solid, shape, distance) else None
    except Exception as error:
        App.Console.PrintLog("FreeCAD offsetjoin: %s\n" % error)
        return None


def _wedge(one, two, edge, distance):
    """What the slabs of two faces leave open between them along their common edge when the wall is on the outside of the
    corner: a solid, False when they leave nothing open, None when it isn't known how to fill it."""
    def normal(face, at):
        return face.normalAt(*face.Surface.parameter(at)) * (1 if distance > 0 else -1)
    start = edge.valueAt(edge.FirstParameter)
    a, b = normal(one, start), normal(two, start)
    if a.cross(b).Length < 1e-4 and a.dot(b) > 0:
        return False                                        # the faces run on smoothly
    middle = _middle(edge)
    u, v = one.Surface.parameter(middle)
    along = edge.tangentAt((edge.FirstParameter + edge.LastParameter) / 2)
    across = normal(one, middle).cross(along).normalize()
    step = 1e-3 * min(1.0, edge.Length)
    if not one.isPartOfDomain(*one.Surface.parameter(middle + across * step)):
        across = across * -1                                # now it points into the first face
    if across.dot(normal(two, middle)) > 0:
        return False                                        # an inner corner: the slabs overlap
    if a.dot(b) < -0.9:
        return None                                         # too sharp a corner
    size = abs(distance)
    tip = start + (a + b) * (size / (1 + a.dot(b)))
    return _swept([start, start + a * size, tip, start + b * size, start], one, two, edge)


def _straight(edge):
    if isinstance(edge.Curve, (Part.Line, Part.LineSegment)):
        return True
    a, b = (edge.valueAt(t) for t in (edge.FirstParameter, edge.LastParameter))
    return all(q.distanceToLine(a, b - a) < TOL for q in edge.discretize(7))


def _swept(corners, one, two, edge):
    """The solid with this section all along the edge between two faces, or None: along a line between flat faces, or an arc
    between faces about one axis."""
    flat, start = Part.Face(Part.makePolygon(corners)), corners[0]
    curve, round_ = edge.Curve, (Part.Plane, Part.Cylinder, Part.Cone)
    if _straight(edge) and all(isinstance(f.Surface, Part.Plane) for f in (one, two)):
        return flat.extrude(edge.valueAt(edge.LastParameter) - start)
    if isinstance(curve, Part.Circle) and all(isinstance(f.Surface, round_) for f in (one, two)):
        for face in (one, two):
            axis = face.Surface.Axis
            if axis.cross(curve.Axis).Length > 1e-7 or not isinstance(face.Surface, Part.Plane) and \
                    (face.Surface.Center - curve.Center).cross(curve.Axis).Length > 1e-6:
                return None
        return flat.revolve(curve.Center, curve.Axis, math.degrees(edge.LastParameter - edge.FirstParameter))
    return None


def _beyond(one, two, edge, distance):
    """[(0 or 1, solid)]: what the slab of one of the faces has on the far side of the other one, where the wall is on the
    inside of a corner sharper than square: the ends of the slabs are square to their faces. None when it isn't known."""
    middle = _middle(edge)
    places = edge.FirstParameter, (edge.FirstParameter + edge.LastParameter) / 2
    ways = []
    for face in (one, two):
        normals = [face.normalAt(*face.Surface.parameter(at)) * (1 if distance > 0 else -1)
                   for at in (edge.valueAt(places[0]), middle)]
        into = [n.cross(edge.tangentAt(t)).normalize() for n, t in zip(normals, places)]
        step = into[1] * (1e-3 * min(1.0, edge.Length))
        ways.append((normals[0], into[0] * (1 if face.isPartOfDomain(*face.Surface.parameter(middle + step)) else -1)))
    (a, u), (b, v) = ways
    if a.cross(b).Length < 1e-4 and a.dot(b) > 0 or u.dot(b) <= 0 or a.dot(b) > -1e-6:
        return []                                           # smooth, an outer corner, or not sharper than square
    out, start, size = [], edge.valueAt(edge.FirstParameter), abs(distance)
    for k, (up, along) in enumerate(((a, v), (b, u))):
        if along.dot(up) < 0.1:
            return None
        solid = _swept([start, start + up * size, start + along * (size / along.dot(up)), start], one, two, edge)
        if solid is None:
            return None
        out.append((k, solid))
    return out


def pieced(shape, distance):
    """The slab as the slabs of the single faces, joined, with sharp outer corners; None when that doesn't work. For faces
    whose open edges run smoothly into the edge between them, as at the ends of a slot: FreeCAD leaves their corners open."""
    try:
        faces, parts, outer = [_flat(face) for face in shape.Faces], [], []
        if not 1 < len(faces) <= PIECES or not all(map(_simple, faces)):
            return None
        for face in faces:
            part = _walled(face.copy(), distance, True)
            if part is None:
                return None
            parts.append(part)
        for i, one in enumerate(faces):
            for edge in one.Edges:
                for j, two in enumerate(faces[i + 1:], i + 1):
                    if edge.Degenerated or not any(edge.isSame(e) for e in two.Edges):
                        continue
                    wedge = _wedge(one, two, edge, distance)
                    if wedge is None:
                        return None
                    over = _beyond(one, two, edge, distance) if wedge is False else []
                    if over is None:
                        return None
                    for k, solid in over:
                        n = (i, j)[k]
                        parts[n] = parts[n].cut(solid)
                        if len(parts[n].Solids) != 1 or not parts[n].isValid():
                            return None
                    if wedge:
                        if any((p.Point - q.Point).Length < 1e-6 for e in outer for p in e.Vertexes for q in edge.Vertexes):
                            return None                     # two of them meet at a corner: it would stay open
                        outer.append(edge)
                        parts.append(wedge)
        parts = [part.copy() for part in parts]
        got = parts[0].fuse(parts[1:], TOL).removeSplitter()
        if len(got.Solids) != 1 or not got.isValid() or loose(got, shape, distance):
            return None
        got, volumes = got.Solids[0], [abs(part.Volume) for part in parts]
        return got if max(volumes) - 1e-6 <= got.Volume <= sum(volumes) * (1 + 1e-6) else None
    except Exception as error:
        App.Console.PrintLog("FreeCAD offsetjoin: %s\n" % error)
        return None


def _cut_short(got, shape, distance):
    """Whether got, FreeCAD's sharp offset, lacks a piece of a face that its round one has: it takes a wrong outline now and
    then, as for a flat face with arcs about it, and calls the shape valid."""
    lost = [p for face in shape.Faces for p in _across(face, distance) if not _holds(got, p)]
    lost = [p for p in lost if shape.distToShape(Part.Vertex(p))[0] > abs(distance) - 1e-3]     # nearer: cut off at an inner corner
    if not lost:
        return False
    other = tried(shape, distance, TOL, False, False, 0, ARC, False)
    return any(_holds(other, p) for p in lost)


def _across(face, distance):
    """Points all over the face, moved by distance."""
    u0, u1, v0, v1 = face.ParameterRange
    places = [(u0 + (u1 - u0) * a, v0 + (v1 - v0) * b) for a in (0.13, 0.37, 0.5, 0.71, 0.93) for b in (0.09, 0.5, 0.83)]
    return [face.valueAt(u, v) + face.normalAt(u, v) * distance for u, v in places if face.isPartOfDomain(u, v)]


def _holds(shape, point):
    """Whether the point lies on the shape."""
    near = max(1e-4, 2 * shape.getTolerance(1))
    for face in shape.Faces:
        box = face.BoundBox
        box.enlarge(near)
        if box.isInside(point):
            at = face.Surface.parameter(point)
            if (face.valueAt(*at) - point).Length < near and face.isPartOfDomain(*at):
                return True
    return shape.distToShape(Part.Vertex(point))[0] < near


def _far_side(shape, distance):
    """The offset of several faces, taken from the wall that pieced makes: its faces over there, one for each face of
    shape, or None. FreeCAD's own leaves corners open there, or a flat face without end."""
    wall = pieced(shape, distance)
    if wall is None:
        return None
    wall = wall.copy()
    found, over = [], 1 if distance > 0 else -1
    for face in shape.Faces:
        mine = [far for far in wall.Faces if _over(_flat(face), far, distance)]
        if len(mine) != 1 or any(mine[0].isSame(far) for far in found):
            return None
        found += mine
    shell = Part.Shell(found)
    if over < 0:
        shell.reverse()                 # it faces the way the picked faces do
    joined = len(_groups(found)) == len(_groups(shape.Faces))
    return shell if joined and shell.isValid() and not loose(shell, shape, distance) else None


def _groups(faces):
    """Faces that hang together by their edges, as lists."""
    groups = []
    for face in faces:
        near = [g for g in groups if any(e.isSame(x) for other in g for x in other.Edges for e in face.Edges)]
        groups = [g for g in groups if g not in near] + [sum(near, [face])]
    return groups


def _over(face, far, distance):
    """Whether far, a face of a wall on face, is its other side: everywhere that far from the surface of face, and facing away."""
    u0, u1, v0, v1 = far.ParameterRange
    seen = 0
    for a in (0.13, 0.37, 0.5, 0.71, 0.93):
        for b in (0.09, 0.5, 0.83):
            u, v = u0 + (u1 - u0) * a, v0 + (v1 - v0) * b
            if not far.isPartOfDomain(u, v):
                continue
            seen += 1
            point = far.valueAt(u, v)
            s, t = face.Surface.parameter(point)
            normal = face.normalAt(s, t)
            if (face.valueAt(s, t) + normal * distance - point).Length > 1e-5 or \
                    far.normalAt(u, v).dot(normal) * distance < 0:
                return False
    return seen > 0
