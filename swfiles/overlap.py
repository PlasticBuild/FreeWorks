# SPDX-License-Identifier: LGPL-2.1-or-later
"""The volume two solids share, for the pairs where OCC's common comes out empty: solids that nearly coincide.

Both solids are meshed and cut by the same vertical lines.  Going up a line, each surface crossed switches between
"in one solid only" and "in both or none", so the lengths between the 1st and 2nd crossing, the 3rd and 4th and so
on add up to the volume that only one solid has.  Where the solids coincide the crossings do too and add nothing."""

import math
import os

__all__ = ["common", "same", "volume"]

LINES = 40000                   # lines over the box of both solids
MANY = 100000                   # a mesh of the stored solid with more triangles is made again, twice as coarse
MESH = 4e-3                     # deflection of the meshes, as a share of volume / area
COARSE = 5.0                    # how much coarser the mesh is that is made first
TRIANGLES = 12000               # and the most triangles it may have on one face
BENT = 0.02                     # mm: a ring, a ball or a free surface gets no fewer triangles on a coarser mesh than on this one:
BENT_GROWS = 1.75               # 16,000 for a whole ring groove, whatever its size. On a finer one they grow by this power:
BENT_LIMIT = 100000             # 53,000 at 0.01 mm, 100,000 at 0.007 (4 s), 176,000 at 0.005 (15 s), 313,000 at 0.0035 (no end)
TOGETHER = 4.0                  # the same for all faces: AX-103A 1.8 and phase 1 2.5 (7 s) need the finer mesh, 3d part 6.3
THIN = 1e5                      # a part this many deflections long is some 200 times as long as its walls are thick
CLOSE = 5e-3                    # how well a mesh must have the volume of its solid
HOLES = 2e-3                    # share of the lines that may meet a hole in a mesh: OCC can leave a face without one
MORE_HOLES = 0.03               # the same for solids that differ by HOLED times that share at least
HOLED = 10.0
GOLDEN = 0.6180339887498949
# mm: a mesh closer than this is made on an enlarged copy. FreeCAD's tessellate(d) also turns by no more than 5 d + 0.005
# rad from one triangle to the next, with d in mm and 0.1 at most. A small part has d = 0.004 mm, and every round face got
# far more triangles than d itself asks for: 197,000 on a torus face of 23 mm2 in gear- caddy, 29 s. FW_SMALL_MESH=0: off
ENLARGED = 0.0 if os.environ.get("FW_SMALL_MESH") == "0" else 0.015
ON_FACE = 1e-3                  # mm: how close a point must be to a face to lie on it
THREAD = 0.2                    # rad from one triangle to the next on a part with a modelled thread, see _coarsely
SPOTS = ((0.5, 0.5), (0.2, 0.3), (0.8, 0.7), (0.3, 0.8), (0.7, 0.2))


def _too_bent(solid, deflection):
    """True when one ring, ball or free surface of solid would take OCC more than about four seconds on a mesh this fine
    (long bolt_plunger: for ever), or all of them more than about fifteen. The coarse mesh of _mesh does not show it: their
    triangles are as many at any deflection above BENT."""
    rough = solid.copy(True, False)
    rough.tessellate(BENT)
    grown = (BENT / deflection) ** BENT_GROWS
    many = [grown * len(face.tessellate(BENT)[1]) for face in rough.Faces
            if face.Surface.TypeId not in ("Part::GeomPlane", "Part::GeomCylinder", "Part::GeomCone")]
    return max(many, default=0) > BENT_LIMIT or sum(n * n for n in many) > TOGETHER * BENT_LIMIT ** 2


def _mesh(numpy, solid, deflection, together=False):
    """(points, triangles) or None; made on a copy, so the solid does not keep a mesh this fine for the display. None too
    when a coarse mesh shows that this one would take OCC a minute and more: it does when one face alone gets very many
    triangles (nut_plunger, SyringePart1 to 3: small rings). together: many faces that come near that add up too
    (3d part: 20 rounds). The time of a face grows with the square of its triangles, so these are added."""
    if deflection < ENLARGED:
        big = solid.copy(True, False)
        big.scale(ENLARGED / deflection)
        made = _mesh(numpy, big, ENLARGED, together)
        return made and (made[0] * (deflection / ENLARGED), made[1])
    if COARSE * deflection < BENT and _too_bent(solid, deflection):
        return None                     # a small part: its coarse mesh too can be one that OCC does not end
    if solid.BoundBox.DiagonalLength > THIN * deflection:
        # the coarse mesh of a large thin part can be one that OCC does not end: come to it in steps, and stop where a face
        # has many triangles and still gets more
        old = None
        for wider in (16, 8, 4, 2):
            rough = solid.copy(True, False)
            rough.tessellate(wider * COARSE * deflection)
            new = [len(face.tessellate(wider * COARSE * deflection)[1]) for face in rough.Faces]
            if old and any(n > TRIANGLES and n * (n / max(was, 1)) ** math.log2(COARSE) > COARSE * TRIANGLES
                           for n, was in zip(new, old)):
                return None
            old = new
    coarse = solid.copy(True, False)
    if len(coarse.tessellate(COARSE * deflection)[1]) > TRIANGLES:
        each = [len(face.tessellate(COARSE * deflection)[1]) for face in coarse.Faces]
        if TRIANGLES < max(each) <= COARSE * TRIANGLES:
            # some faces have all their triangles already: the 17,000 of a ring in 1.SLDPRT stay as many on a finer mesh
            wider = solid.copy(True, False)
            wider.tessellate(2 * COARSE * deflection)
            before = [len(face.tessellate(2 * COARSE * deflection)[1]) for face in wider.Faces]
            each = [count * (count / old) ** math.log2(COARSE) / COARSE if old else count
                    for count, old in zip(each, before)]
        if max(each) > TRIANGLES or together and sum(count * count for count in each) > TOGETHER * TRIANGLES ** 2:
            return None
    if COARSE * deflection >= BENT > deflection and _too_bent(solid, deflection):
        return None
    points, triangles = solid.copy(True, False).tessellate(deflection)
    if not triangles:
        return None
    return numpy.array([(p.x, p.y, p.z) for p in points]), numpy.array(triangles, dtype=numpy.int64)


def _coarsely(solid, deflection):
    """The mesh of a solid with a modelled thread. One face runs round the part for all its turns, and FreeCAD's tessellate
    turns by some 0.05 rad at most from one triangle to the next: 40 s for a screw, or no end. With THREAD it takes 3 to
    7 s, and the volume is right to 0.02 %."""
    import MeshPart
    return MeshPart.meshFromShape(Shape=solid.copy(True, False), LinearDeflection=deflection, AngularDeflection=THREAD,
                                  Relative=False)


def _thread_mesh(numpy, solid, deflection, _together=False):
    points, triangles = _coarsely(solid, deflection).Topology
    return numpy.array([(p.x, p.y, p.z) for p in points]), numpy.array(triangles, dtype=numpy.int64)


def volume(solid):
    """The volume of a solid with a modelled thread by its mesh. OCC's own can be wrong for a face that runs round the part
    many times (a set screw: 4,792 mm3 for 4,928)."""
    return abs(_coarsely(solid, MESH * abs(solid.Volume) / max(solid.Area, 1e-12)).Volume)


def _spread(numpy, first, count):
    """(owner, index) of every index first[k] .. first[k] + count[k] - 1."""
    owner = numpy.repeat(numpy.arange(len(count)), count)
    start = numpy.repeat(numpy.cumsum(count) - count, count)
    return owner, numpy.arange(len(owner)) - start + first[owner]


def _crossings(numpy, mesh, low, step):
    """(line, height) wherever a line crosses the mesh. Line (i, j) stands at x = low + (i + 1/2) step and
    y = low + (j + the fractional part of i * GOLDEN) step."""
    points, triangles = mesh
    triangles = numpy.sort(triangles, axis=1)       # two triangles take their common edge in the same direction
    order = numpy.argsort(points[triangles, 0], axis=1, kind="stable")
    x, y, z = (numpy.take_along_axis(points[triangles, k], order, axis=1) for k in range(3))
    first = numpy.ceil((x[:, 0] - low[0]) / step - 0.5).astype(numpy.int64)
    last = numpy.ceil((x[:, 2] - low[0]) / step - 0.5).astype(numpy.int64)
    owner, i = _spread(numpy, first, numpy.maximum(last - first, 0))
    at = low[0] + (i + 0.5) * step
    x, y, z = x[owner], y[owner], z[owner]

    def on_side(p, q):
        with numpy.errstate(divide="ignore", invalid="ignore"):
            part = (at - x[:, p]) / (x[:, q] - x[:, p])
            return y[:, p] + part * (y[:, q] - y[:, p]), z[:, p] + part * (z[:, q] - z[:, p])

    left = at < x[:, 1]                             # past the middle corner the short side is the other one
    long_y, long_z = on_side(0, 2)
    one, two = on_side(0, 1), on_side(1, 2)
    short_y, short_z = numpy.where(left, one[0], two[0]), numpy.where(left, one[1], two[1])
    shift = low[1] + numpy.modf(i * GOLDEN)[0] * step
    bottom, top = numpy.minimum(long_y, short_y), numpy.maximum(long_y, short_y)
    first = numpy.ceil((bottom - shift) / step).astype(numpy.int64)
    last = numpy.ceil((top - shift) / step).astype(numpy.int64)
    row, j = _spread(numpy, first, numpy.maximum(last - first, 0))
    part = (shift[row] + j * step - long_y[row]) / (short_y[row] - long_y[row])
    return i[row] * (1 << 24) + j, long_z[row] + part * (short_z[row] - long_z[row])


def common(solid, other, held=None, finer=1, threaded=0.0):
    """The common volume of two solids, to about a thousandth of the larger one; None when a mesh has too large a hole.

    The lines and the size of the triangles go by other alone, so solids that differ at one place only are measured
    alike everywhere else.  held: a list that keeps the mesh of other for the next call with the same one.
    finer: 4 measures along four times as many lines, on meshes four times as close.
    threaded: the volume of other, which has a modelled thread, see volume."""
    try:
        import numpy
    except ImportError:
        return None
    volumes = abs(solid.Volume), threaded or abs(other.Volume)
    if min(volumes) <= 0.0:
        return None
    deflection = MESH / finer * volumes[1] / max(other.Area, 1e-12)
    held = [] if held is None else held
    mesh_of = _thread_mesh if threaded else _mesh
    if not held or not held[0].isSame(other):
        mesh = mesh_of(numpy, other, deflection, finer > 1)
        if mesh is not None and finer == 1 and len(mesh[1]) > MANY:
            # a thin wall with many small rounds (PIPE CONNECTOR, 300,000 triangles: 4 s for each trial, and a quarter of it
            # like this, with the same common volume to 0.003 %)
            deflection *= 2.0
            mesh = mesh_of(numpy, other, deflection)
        held[:] = [other, mesh, deflection]
    if held[1] is None:
        return None
    meshes = [mesh_of(numpy, solid, held[2], finer > 1), held[1]]
    if meshes[0] is None:
        return None
    low, high = meshes[1][0].min(axis=0), meshes[1][0].max(axis=0)
    # the lines run along the shortest side of the box
    short = int(numpy.argmin(high - low))
    turn = [(short + 1) % 3, (short + 2) % 3, short]
    size = (high - low)[turn]
    step = float((size[0] * size[1] / (LINES * finer)) ** 0.5)
    span = meshes[0][0].max(axis=0) - meshes[0][0].min(axis=0)
    step *= max(1.0, float(span[turn[0]] * span[turn[1]] / (4.0 * size[0] * size[1])) ** 0.5) if step > 0.0 else 0.0
    if step <= 0.0:
        return None
    low = low[turn]
    lines, heights = [], []
    for points, triangles in meshes:
        line, height = _crossings(numpy, (points[:, turn], triangles), low, step)
        lines.append(line)
        heights.append(height)
    every, place = numpy.unique(numpy.concatenate(lines), return_inverse=True)
    places = numpy.split(place, [len(lines[0])])
    # a line that meets a hole in a mesh crosses it an odd number of times: it is left out for both solids
    whole = numpy.ones(len(every), dtype=bool)
    for at in places:
        whole &= numpy.bincount(at, minlength=len(every)) % 2 == 0
    holed = 1.0 - whole.sum() / max(len(every), 1)
    if holed > MORE_HOLES:
        return None
    cell = step * step / (1.0 - holed)

    def length(at, height):
        kept = whole[at]
        height = height[kept][numpy.lexsort((height[kept], at[kept]))]
        return float((height[1::2] - height[::2]).sum()) * cell

    for at, height, volume in zip(places, heights, volumes):
        if abs(length(at, height) - volume) > (CLOSE + 2.0 * holed) * max(volumes):
            return None
    only_one = length(place, numpy.concatenate(heights))
    if holed > HOLES and only_one < HOLED * holed * max(volumes):
        return None
    return max(0.0, 0.5 * (sum(volumes) - only_one))


def _spots(face):
    """Up to three points inside a face; on one that covers little of its own surface a finer search finds one."""
    low_u, high_u, low_v, high_v = face.ParameterRange

    def inside(places, most):
        found = []
        for part_u, part_v in places:
            u, v = low_u + part_u * (high_u - low_u), low_v + part_v * (high_v - low_v)
            if face.isPartOfDomain(u, v):
                found.append(face.valueAt(u, v))
                if len(found) == most:
                    break
        return found

    return inside(SPOTS, 3) or inside((((i + 0.5) / 16, (j + 0.5) / 16) for i in range(16) for j in range(16)), 1)


def same(solid, other):
    """True when the two are the same solid: equal volumes, and points inside every face of each lie on a face of the
    other. A face that only one of them has, or that sits elsewhere, is found by its own points. It answers within a
    second for the pairs that OCC takes minutes over, and at once for two solids of different size."""
    import Part
    if abs(abs(solid.Volume) - abs(other.Volume)) > 2.0 * ON_FACE * other.Area:
        return False
    for one, two in ((solid, other), (other, solid)):
        faces = []
        for face in two.Faces:
            box = face.BoundBox
            box.enlarge(ON_FACE)
            faces.append((box, face))
        for face in one.Faces:
            points = _spots(face)
            if not points and face.Area > ON_FACE * ON_FACE:
                return False
            for point in points:
                spot = Part.Vertex(point)
                if not any(box.isInside(point) and near.distToShape(spot)[0] <= ON_FACE for box, near in faces):
                    return False
    return True
