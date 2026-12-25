# SPDX-License-Identifier: LGPL-2.1-or-later
"""Asymmetric, conic and curvature continuous fillets on round edges and round corners (conicfillet.py makes
the straight ones).

A round edge is a circle or an arc between two faces that turn about its axis: a flat face square to it, a cylinder,
a cone. Its section through the axis is the same all along, and both faces are straight lines there, so the
profile is worked out as on a straight edge and turned round the axis. Where a round edge runs into a straight one
(the rounded corner of a plate) both have the same section, so the pieces meet without a step.

With Tangent propagation on, the picked edges run on into the edges tangent to them, as FreeCAD's own fillet does.
"""
import math

import FreeCAD as App

V = App.Vector
KINDS = "Asymmetric and conic fillets are made on straight edges between flat faces and on round edges between " \
        "faces that turn about the same axis, for now."
HAIR = 0.02     # mm: a cut goes this far past a wall. OpenCascade loses pieces that end on it at a sharp corner with another


def _vertex(p):
    import Part
    return Part.Vertex(p)


def _turns(face, centre, axis):
    """The face turns about this axis and is straight in a section through it."""
    s = face.Surface
    kind = type(s).__name__
    if kind not in ("Plane", "Cylinder", "Cone") or s.Axis.cross(axis).Length > 1e-7:
        return False
    return kind == "Plane" or (s.Center if kind == "Cylinder" else s.Apex).distanceToLine(centre, axis) < 1e-6


def turned(edge, faces):
    """(centre, axis) of a round edge between two faces that turn about its axis, else None."""
    if type(edge.Curve).__name__ != "Circle":
        return None
    centre, axis = V(edge.Curve.Center), V(edge.Curve.Axis).normalize()
    return (centre, axis) if len(faces) == 2 and all(_turns(f, centre, axis) for f in faces) else None


def can(shape, edge):
    """An edge that this profile can be made on: a straight one between flat faces or a round one as above."""
    import Part
    from . import conicfillet
    return conicfillet.supported(shape, [edge]) or bool(turned(edge, shape.ancestorsOfType(edge, Part.Face)))


def _into(face, point, along):
    """The unit direction in the face, square to the edge, from this point of the edge into the face."""
    way = face.normalAt(*face.Surface.parameter(point)).cross(along).normalize()
    for step in (1e-3, 1e-4):
        a, b = (face.distToShape(_vertex(point + way * s))[0] for s in (step, -step))
        if abs(a - b) > step * 1e-2:
            return way if a < b else way * -1
    raise RuntimeError("The faces beside a round edge could not be read.")


def side_at(face, edge, point):
    """The unit direction from the round edge into the flat face, square to the edge at this point of it."""
    first, last = edge.ParameterRange
    middle, there = edge.valueAt((first + last) / 2.0), edge.Curve.parameter(point)
    if there < first - 1e-6:
        there += 2 * math.pi
    way = _into(face, middle, edge.tangentAt((first + last) / 2.0))
    return App.Rotation(edge.Curve.Axis, math.degrees(there - (first + last) / 2.0)).multVec(way)


def _width(face, edge, way, centre, axis):
    """How far the face reaches from the round edge, square to it (None: no other edge there)."""
    import Part
    first, last = edge.ParameterRange
    middle = edge.valueAt((first + last) / 2.0)
    reach, best = face.BoundBox.DiagonalLength + 1.0, None
    if type(face.Surface).__name__ == "Plane" and way.dot(middle - centre) < 0:
        reach = middle.distanceToPoint(centre)
    for k in (0.02, 0.25, 0.5, 0.75, 0.98):
        ray = Part.LineSegment(middle, middle + way * reach).toShape()
        ray.rotate(centre, axis, math.degrees((last - first) * (k - 0.5)))
        start = ray.Vertexes[0].Point
        for other in face.Edges:
            if not other.isSame(edge):
                gap, pairs, _info = ray.distToShape(other)
                widths = [p.distanceToPoint(start) for p, _q in pairs if gap < 1e-6 and p.distanceToPoint(start) > 1e-6]
                best = min(widths + ([best] if best is not None else []), default=None)
    return best


def piece(solid, edge, faces, d_first, d_second, profile, rho, conic_radius, symmetric_radius=None,
          overflow="Default", past=0.0):
    """(the solid between the profile and the edge, True if it is cut away / False if added), as conicfillet.piece().
    past: run on past both ends, by this length."""
    import Part
    from . import conicfillet
    ring = turned(edge, faces)
    if ring is None:
        raise RuntimeError(KINDS)
    centre, axis = ring
    first, last = edge.ParameterRange
    whole = edge.isClosed() or last - first > 2 * math.pi - 1e-7
    middle, along = edge.valueAt((first + last) / 2.0), edge.tangentAt((first + last) / 2.0)
    a, b = (_into(f, middle, along) for f in faces)
    theta = a.getAngle(b)
    if theta < math.radians(1) or theta > math.radians(179):
        raise RuntimeError("An edge between (almost) flat faces cannot be filleted.")
    if symmetric_radius is not None:
        d_first = d_second = symmetric_radius / math.tan(theta / 2.0)
    if overflow == "Keep edge":
        d_first, d_second = (d if w is None else min(d, w) for d, w in (
            (d_first, _width(faces[0], edge, a, centre, axis)), (d_second, _width(faces[1], edge, b, centre, axis))))
    p0, p2 = middle + a * d_first, middle + b * d_second
    out = (middle - centre) - axis * (middle - centre).dot(axis)
    radius = out.Length
    out.normalize()
    if min((p - centre).dot(out) for p in (p0, p2)) < -1e-6:
        raise RuntimeError("The fillet is wider than a round corner on its way. Try a smaller size.")
    curve = conicfillet._curve(p0, middle, p2, profile, rho, conic_radius, theta)
    if isinstance(curve, Part.BezierCurve):
        curve = conicfillet._sweep_conic(curve) if profile in ("Conic Rho", "Conic Radius") else curve.toBSpline()
    wire = Part.Wire(Part.__sortEdges__([Part.LineSegment(p0, middle).toShape(), Part.LineSegment(middle, p2).toShape(),
                                         curve.toShape()]))
    turn = math.degrees(last - first)
    way = axis if axis.cross(out).dot(along) > 0 else axis * -1      # the edge runs this way round

    def tool(before, after):
        section = wire.copy()
        section.rotate(centre, way, -turn / 2.0 - before)
        made = Part.Face(section).revolve(centre, way, 360.0 if whole else turn + before + after)
        made = made.Solids[0] if made.Solids else Part.makeSolid(made)
        if made.Volume < 0:
            made.reverse()
        return made
    cut = solid.isInside(middle + (a + b).normalize() * (min(d_first, d_second) * 0.05), 1e-7, True)
    if whole or past:
        done = tool(*[min(math.degrees(past / radius), (359.0 - turn) / 2.0, 90.0)] * 2)
    else:
        done = _ended(solid, edge, faces, centre, way, (p0, p2), turn, tool, cut)
    if overflow == "Keep surface":
        done = conicfillet._clip(done, solid, faces, edge)
    return done, cut


def _ended(solid, edge, faces, centre, way, corners, turn, tool, cut):
    """The tool with its two ends: square to the edge, or run on to a flat wall that stands slanted there."""
    import Part
    from . import conicfillet
    ends = []
    for sign in (-1.0, 1.0):
        p = App.Rotation(way, sign * turn / 2.0).multVec(edge.valueAt(sum(edge.ParameterRange) / 2.0) - centre) + centre
        vertex = next(v for v in edge.Vertexes if v.Point.distanceToPoint(p) < 1e-5)
        others = [f for f in solid.ancestorsOfType(vertex, Part.Face) if not any(f.isSame(x) for x in faces)]
        ends.append((0.0, None, None, None, 1.0))
        if len(others) != 1 or _tangent_at(solid, edge, vertex):
            continue
        t = way.cross(p - centre).normalize() * sign        # past the end
        inner = edge.valueAt(sum(edge.ParameterRange) / 2.0)
        if type(others[0].Surface).__name__ != "Plane":
            if cut and not solid.isInside(p + t * HAIR + sum((App.Rotation(way, sign * turn / 2.0).multVec(q - inner)
                                                              for q in corners), V()) * 0.05, 1e-7, True):
                ends[-1] = (math.degrees(HAIR / p.distanceToLine(centre, way)),) + ends[-1][1:]
            continue
        n = others[0].normalAt(0, 0)
        if abs(n.dot(t)) > 1.0 - 1e-9 or abs(n.dot(t)) < 0.02:
            continue
        # how far round each corner of the section has to go to reach the wall
        steps = []
        for q in corners:
            q = App.Rotation(way, sign * turn / 2.0).multVec(q - centre)
            up = way * q.dot(way)
            u = q - up
            w = way.cross(u) * sign
            c, amount = n.dot(centre + up - p), math.hypot(n.dot(u), n.dot(w))
            if abs(c) > amount:
                break
            at, half = math.atan2(n.dot(w), n.dot(u)), math.acos(max(-1.0, min(1.0, -c / amount)))
            steps.append(min((math.degrees((at + s * half + math.pi) % (2 * math.pi) - math.pi) for s in (1, -1)), key=abs))
        if len(steps) != 2 or min(steps) < -turn / 2.0 or max(steps) > 90.0 or turn + max(steps) > 350.0:
            conicfillet._say_square(p)
            continue
        if n.dot(inner - p) < 0:
            n = n * -1
        ends[-1] = (max(0.0, *steps), others[0], n, p, min(turn / 2.0, 10.0 - min(0.0, *steps)))
    size = solid.BoundBox.DiagonalLength * 2.0 + 1.0

    def clip(piece, k, more=0.0):
        """The piece cut off at the wall of end k. A long arc can reach that wall's plane once more, so only its end is cut."""
        _past, _wall, n, p, span = ends[k]
        half = Part.makePlane(2 * size, 2 * size, V(0, 0, 0), n)
        half.translate(p - n * more - half.CenterOfMass)
        half = half.extrude(n * size)
        if turn > span + ends[1 - k][-1] + 1.0:
            rest = tool(*[-e[-1] for e in ends])
            if rest.common(half).Volume < rest.Volume * (1.0 - 1e-6):
                return piece.cut(tool(*[e[0] if i == k else span - turn for i, e in enumerate(ends)]).cut(half))
        return piece.common(half)
    made = tool(ends[0][0], ends[1][0])
    for i in (0, 1):
        if ends[i][1] is None:
            continue
        _past, wall, n, p, _span = ends[i]
        clipped = clip(made, i)
        cap = [f for f in clipped.Faces if type(f.Surface).__name__ == "Plane" and
               abs(f.Surface.Axis.dot(n)) > 1.0 - 1e-9 and abs((f.CenterOfMass - p).dot(n)) < 1e-6 and
               f.distToShape(_vertex(p))[0] < 1e-6]
        if len(clipped.Solids) == 1 and cap and sum(wall.common(f).Area for f in cap) > sum(f.Area for f in cap) * 0.9999:
            past = clip(made, i, HAIR) if cut else clipped
            made = past.Solids[0] if len(past.Solids) == 1 else clipped.Solids[0]
        else:                       # the wall ends before the fillet does
            conicfillet._say_square(p)
            ends[i] = (0.0, None, None, None, 1.0)
            made = tool(ends[0][0], ends[1][0])
            if i == 1 and ends[0][1] is not None:
                made = clip(made, 0, HAIR if cut else 0.0)
    return made


def chained(solid, edges, pieces):
    """The pieces, those of a run of tangent edges made into one: without the end faces that two of them share. Cut one after
    the other, OpenCascade can leave one of them out."""
    import Part
    caps, group = {}, list(range(len(edges)))
    joints = {}
    for i, edge in enumerate(edges):
        for vertex in edge.Vertexes if len(edge.Vertexes) == 2 else ():
            for other in _tangent_at(solid, edge, vertex):
                j = next((n for n in range(i + 1, len(edges)) if edges[n].isSame(other)), None)
                if j is not None and pieces[i][1] == pieces[j][1]:
                    joints.setdefault((i, j), []).append(vertex)

    def root(k):
        while group[k] != k:
            k = group[k]
        return k
    for (i, j), vertices in joints.items():
        a, b = ([n for n in range(len(edges)) if root(n) == root(k)] for k in (i, j))
        if a != b and any((min(n, m), max(n, m)) not in joints and edges[n].distToShape(edges[m])[0] < 1e-6
                          for n in a for m in b):
            continue            # they meet once more, at a sharp corner, where the two overlap
        for vertex in vertices:
            along = edges[i].tangentAt(min(edges[i].ParameterRange, key=lambda u: edges[i].valueAt(u).distanceToPoint(vertex.Point)))
            ends = [[n for n, f in enumerate(pieces[k][0].Faces) if type(f.Surface).__name__ == "Plane" and
                     abs(f.Surface.Axis.dot(along)) > 1.0 - 1e-6 and f.distToShape(vertex)[0] < 1e-6] for k in (i, j)]
            if all(len(e) == 1 for e in ends):
                for k, e in zip((i, j), ends):
                    caps.setdefault(k, set()).update(e)
                group[root(j)] = root(i)
    out = []
    for k in sorted({root(k) for k in range(len(edges))}):
        run = [i for i in range(len(edges)) if root(i) == k]
        if len(run) > 1:
            shell = Part.makeShell([f for i in run for n, f in enumerate(pieces[i][0].Faces) if n not in caps[i]])
            shell.sewShape()
            try:
                tool = Part.makeSolid(shell)
                box = tool.BoundBox
                if tool.isInside(box.Center + V(box.DiagonalLength, 0, 0), 1e-7, False):
                    tool.reverse()
                want = sum(pieces[i][0].Volume for i in run)
                if tool.isValid() and abs(tool.Volume - want) < 1e-6 * want:
                    out.append((tool, pieces[k][1]))
                    continue
            except Exception:       # not closed: the pieces do not have the same end there
                pass
        out += [pieces[i] for i in run]
    return out


def run_outs(solid, edges, cuts, longer, reach):
    """The pieces that take a cut on to a round wall leaning away from the edge's end, where a square end would leave a tip
    standing. A flat wall there is met by the edge's own piece. longer(k, past): edge k's piece, run on past both ends by
    this length; reach: how far a piece reaches from its edge."""
    import Part
    out = []
    for k, edge in enumerate(edges):
        if not cuts[k] or len(edge.Vertexes) != 2:
            continue
        for vertex in edge.Vertexes:
            faces = solid.ancestorsOfType(edge, Part.Face)
            others = [f for f in solid.ancestorsOfType(vertex, Part.Face) if not any(f.isSame(x) for x in faces)]
            if len(others) != 1 or type(others[0].Surface).__name__ == "Plane" or _tangent_at(solid, edge, vertex):
                continue
            p = vertex.Point
            first, last = edge.ParameterRange
            away = edge.tangentAt(first) * -1 if edge.valueAt(first).distanceToPoint(p) < 1e-6 else edge.tangentAt(last)
            past = 2.0 * reach
            size = 4.0 * (past + reach)
            half = Part.makeBox(size, size, size, p, away)
            half.translate(p + away * (size / 2.0) - half.CenterOfMass)
            whole = longer(k, past).common(half)
            took = [x for x in whole.common(solid).Solids if x.distToShape(vertex)[0] < 1e-6]
            if not took or len(took) > 1 or not _open(took[0], faces, p + away * past, away):
                continue
            out.append(took[0])
    return out


def _open(took, faces, end, away):
    """True when the material past the edge's end lies under the edge's own two faces only, and stops before the piece does."""
    for face in took.Faces:
        _points, triangles = face.tessellate(0.1)
        if not triangles:
            return False
        middle = sum((_points[i] for i in triangles[0]), V()) * (1.0 / 3.0)
        middle = face.Surface.value(*face.Surface.parameter(middle))
        if (middle - end).dot(away) > -1e-6:
            return False
        for own in faces:
            on = own.Surface.value(*own.Surface.parameter(middle))
            if on.distanceToPoint(middle) < 1e-6 and own.distToShape(_vertex(middle))[0] > 1e-5:
                return False
    return True


def sound(solid, out):
    return not out.isNull() and out.isValid() and len(out.Solids) == len(solid.Solids)


def made(solid, out, edges):
    """True when no edge is left. OpenCascade can leave out a piece that meets another one at a sharp corner, or keep what it
    cut off as a solid of its own, and call the result valid."""
    if not sound(solid, out):
        return False
    for edge in edges:
        first, last = edge.ParameterRange
        for k in (0.1, 0.5, 0.9):
            point = edge.valueAt(first + (last - first) * k)
            if any(_near(e.BoundBox, point) and e.distToShape(_vertex(point))[0] < 1e-6 for e in out.Edges):
                return False
    return True


def _near(box, p):
    return all(a - 1e-5 < c < b + 1e-5 for a, c, b in (
        (box.XMin, p.x, box.XMax), (box.YMin, p.y, box.YMax), (box.ZMin, p.z, box.ZMax)))


def by_chamfer(solid, edges, pieces, flats, corners=(), flat_corners=()):
    """Another way to the same shape: a chamfer of the same size, then what lies between its flat and the profile. Curvature
    Continuous runs so close to the two faces at its borders that OpenCascade often misses where it leaves them. With the
    chamfer the faces end there already. None where that does not work out. flats: the pieces of that chamfer. corners and
    flat_corners: what takes the two on past a sharp corner."""
    try:
        if len(corners) != len(flat_corners):
            return None
        tools, flats = chained(solid, edges, pieces) + list(corners), chained(solid, edges, flats) + list(flat_corners)
        if len(tools) != len(flats):
            return None
        put = []
        out = solid
        for kind in (True, False):
            some = [flat for flat, cut in flats if cut == kind]
            if some:
                out = out.cut(some) if kind else out.fuse(some)
        whole = sum(flat.Volume for flat, cut in flats if cut)
        short = whole - solid.cut(out).Volume > 1e-4 * whole        # pieces that overlap, or a slot in the way
        for i, ((tool, cut), (flat, _cut)) in enumerate(zip(tools, flats)):
            between, want = flat.cut(tool), flat.Volume - tool.Volume
            if abs(between.Volume - want) > 1e-4 * want:
                return None
            for j, (other, kind) in enumerate(tools):
                if j != i and kind == cut and other.distToShape(flat)[0] < 1e-6:
                    between = between.cut(other)        # at a sharp corner the other profile ends this one
            if cut and any(solid.distToShape(_vertex(p))[0] > 1e-5 for p in [v.Point for v in between.Vertexes] + [
                    e.valueAt(sum(e.ParameterRange) / 2.0) for e in between.Edges if not e.Degenerated]):
                between = between.common(solid)             # the piece goes on past the end of the edge
            elif cut and short:
                air = flat.cut(solid)
                if air.Volume > 1e-4 * between.Volume:
                    between = between.cut(air)              # the slot stays open
            if corners:
                for other, kind in put:
                    if kind == cut and other.distToShape(between)[0] < 1e-6:
                        between = between.cut(other)
                if between.Volume < 1e-9:
                    continue
                put.append((between, cut))
            for tolerance in (0.0, 1e-6, 1e-5, 1e-4, None):
                if tolerance is None:
                    done = between.fuse(out) if cut else out.cut(between.Solids)
                else:
                    done = out.fuse([between], tolerance) if cut else out.cut([between], tolerance)
                if abs(abs(done.Volume - out.Volume) - between.Volume) < 1e-4 * between.Volume and \
                        len(done.Solids) == len(solid.Solids):
                    break
            else:
                return None
            out = done
        return out if made(solid, out, edges) and (not corners or follows(solid, out, tools, corners)) else None
    except Exception:
        return None


def follows(solid, out, tools, look=None):
    """True when out is the solid without the pieces that are cut off and with those that are added, looked at close to both
    sides of every rounded face (look: of these pieces only): a corner where OpenCascade left something out or in can have a
    believable volume, and none of the edges left."""
    def within(shape, point):
        return any(_near(s.BoundBox, point) and s.isInside(point, 1e-7, True) for s in shape.Solids)

    def off(shell, point):
        try:
            return shell.distToShape(_vertex(point))[0] > 1e-4
        except Exception:           # "BRepExtrema_DistShapeShape failed"
            return True
    around = [shell for s in [solid, out] + [tool for tool, _cut in tools] for shell in s.Shells]
    for tool, _cut in tools if look is None else look:
        for face in tool.Faces:
            if type(face.Surface).__name__ == "Plane":
                continue
            u0, u1, v0, v1 = face.ParameterRange
            for i in range(1, 8):
                for j in range(1, 16):
                    u, v = u0 + (u1 - u0) * i / 8.0, v0 + (v1 - v0) * j / 16.0
                    if not face.isPartOfDomain(u, v):
                        continue
                    point, normal = face.valueAt(u, v), face.normalAt(u, v)
                    for step in (0.002, -0.002):
                        p = point + normal * step
                        want = (within(solid, p) and not any(cut and within(t, p) for t, cut in tools)
                                or any(not cut and within(t, p) for t, cut in tools))
                        if within(out, p) != want and all(off(shell, p) for shell in around):
                            return False
    return True


def again(solid, edges, pieces, corners):
    """The same with the pieces of a run of tangent edges joined first, with a little tolerance, then one piece at a time. None when no
    way does it.
    pieces: each edge's; corners: the others, that take them on past a corner."""
    for way, tolerance in ((chained(solid, edges, pieces), 0.0), (pieces, 1e-6), (pieces, 1e-5), (pieces, None)):
        cuts, adds = ([p for p, cut in way + corners if cut == kind] for kind in (True, False))
        out = solid
        try:
            if tolerance == 0.0:
                out = out.cut(cuts) if cuts else out
                out = out.fuse(adds) if adds else out
            elif tolerance:
                out = out.cut(cuts, tolerance) if cuts else out
                out = out.fuse(adds, tolerance) if adds else out
            else:
                for tool in cuts:
                    out = out.cut(tool)
                for tool in adds:
                    out = out.fuse(tool)
            if made(solid, out, edges):
                return out
        except Exception:           # "Null shape": this way made nothing
            continue
    return None


def rims(shape, part):
    """The edges of a picked face (or of the whole part) that can be filleted: not the line where a round face starts,
    nor where two faces run on into each other."""
    import Part
    from .conicfillet import _sharp
    edges = part.Edges
    if all(type(f.Surface).__name__ == "Plane" for e in edges for f in shape.ancestorsOfType(e, Part.Face)):
        return edges
    return [e for e in edges if not e.Degenerated and _sharp(shape, e)]


def _tangent_at(shape, edge, vertex):
    """The sharp edges that go on from this end of the edge without a corner."""
    from . import arcfillet, conicfillet
    return [o for o in arcfillet._next(shape, edge, vertex, 1e-3) if conicfillet._sharp(shape, o)]


def run_on(shape, edges):
    """The edges, and those tangent to them that a fillet runs on into, the picked ones first."""
    out, seen = list(edges), {e.hashCode() for e in edges}
    for edge in out:                    # grows on the way
        for vertex in edge.Vertexes if len(edge.Vertexes) == 2 else ():
            for other in _tangent_at(shape, edge, vertex):
                if other.hashCode() not in seen:
                    seen.add(other.hashCode())
                    out.append(other)
    return out


def sides(shape, edges):
    """[(point of the edge, normal there of the face that Distance 1 is measured on)]. In a run of tangent edges it stays on the
    faces that go on from the first face of the first one, whatever order the shape lists them in."""
    import Part
    out, seen = [], set()
    known = {e.hashCode(): e for e in edges}

    def add(edge, face):
        m = edge.valueAt(sum(edge.ParameterRange) / 2.0)
        out.append((m, face.normalAt(*face.Surface.parameter(m))))
    for start in edges:
        if start.hashCode() in seen:
            continue
        seen.add(start.hashCode())
        faces = shape.ancestorsOfType(start, Part.Face)
        if len(faces) != 2:
            continue
        run = [(start, faces[0], faces[1])]
        while run:
            edge, one, two = run.pop()
            add(edge, one)
            for vertex in edge.Vertexes if len(edge.Vertexes) == 2 else ():
                for other in _tangent_at(shape, edge, vertex):
                    if other.hashCode() in seen or other.hashCode() not in known:
                        continue
                    pair = shape.ancestorsOfType(other, Part.Face)
                    if len(pair) != 2:
                        continue
                    seen.add(other.hashCode())
                    p = vertex.Point
                    n = one.normalAt(*one.Surface.parameter(p))
                    m = two.normalAt(*two.Surface.parameter(p))
                    c, d = (f.normalAt(*f.Surface.parameter(p)) for f in pair)
                    run.append((other, *(pair if n.dot(c) + m.dot(d) >= n.dot(d) + m.dot(c) else pair[::-1])))
    return out


def ordered(edge, faces, firsts):
    """The edge's two faces, the one that Distance 1 is measured on first."""
    m = edge.valueAt(sum(edge.ParameterRange) / 2.0)
    for point, normal in firsts:
        if point.distanceToPoint(m) < 1e-6 or edge.distToShape(_vertex(point))[0] < 1e-6:
            a, b = (f.normalAt(*f.Surface.parameter(m)).dot(normal) for f in faces)
            return list(faces) if a >= b else [faces[1], faces[0]]
    return list(faces)
