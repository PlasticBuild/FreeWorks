# SPDX-License-Identifier: LGPL-2.1-or-later
"""What two components have in common, right for components of several bodies too.

FreeCAD's own common() takes a compound whose solids overlap each other (a part with a press fit or a screw in its
thread, a subassembly as one component) for one tangled shape and answers "nothing", without an error: Interference
Detection, Collision Detection, envelopes and the sensors then missed every clash of that component. Here each solid
is taken by itself, and what lies in two of the pieces counts once."""

import time

import FreeCAD as App

SLIVER = 1e-6           # mm^3: a smaller common volume is none
PATIENCE = 3.0          # s for other ways to ask about one pair; then it is said about how much they overlap


class NotFound(RuntimeError):
    """Two solids overlap and FreeCAD can't work out where. volume: about how much, from points in both."""
    def __init__(self, volume):
        super().__init__("they overlap by about %.4g mm^3, but FreeCAD can't work out where" % volume)
        self.volume = volume


class Unplaced:
    """Stands for the common shape of a NotFound pair in a list of clashes: no shape to show, about: its volume."""
    def __init__(self, volume):
        self.about = self.Volume = volume

    def isNull(self):
        return True


def solids(shape):
    """The solids of a shape. One that FreeCAD itself built wrong, without a volume, would seem to clash with all there is."""
    every = [] if shape is None or shape.isNull() else list(shape.Solids)
    good = [solid for solid in every if solid.Volume > max(SLIVER, solid.Area * 5e-5)]      # (thinner than 0.0001 mm)
    if len(good) < len(every):
        App.Console.PrintWarning("FreeCAD: a body has faces but no volume and was left out of the comparison. "
                                 "Check its last feature.\n")
    return good


def _curved(solid):
    return any(face.Surface.TypeId != "Part::GeomPlane" for face in solid.Faces)


def _points(box, count):
    """Points spread evenly in a box, the same ones each time."""
    def part(i, base):
        value, step = 0.0, 1.0
        while i:
            step /= base
            value += step * (i % base)
            i //= base
        return value
    return [App.Vector(box.XMin + box.XLength * part(i, 2), box.YMin + box.YLength * part(i, 3),
                       box.ZMin + box.ZLength * part(i, 5)) for i in range(1, count + 1)]


_MESHES = []            # [(solid, its triangles)] of the last ones asked: a plate meets each of its hundred screws


def _triangles(solid):
    import numpy
    for k, (known, triangles) in enumerate(_MESHES):
        if known.isSame(solid):
            _MESHES.insert(0, _MESHES.pop(k))
            return triangles
    corners, facets = solid.tessellate(max(solid.BoundBox.DiagonalLength * 2e-3, 1e-3))
    triangles = numpy.array([tuple(c) for c in corners], float).reshape(-1, 3)[numpy.array(facets, int).reshape(-1, 3)]
    _MESHES.insert(0, (solid, triangles))
    del _MESHES[100:]
    return triangles


def _within(solid, points):
    """Those of points that lie in the solid, roughly: how many of its triangles are above each is odd."""
    import numpy
    if not points:
        return []
    some, triangles = numpy.array([tuple(p) for p in points], float), _triangles(solid)
    low, high = triangles.min(1), triangles.max(1)
    near = ((low[:, :2] <= some[:, :2].max(0)) & (high[:, :2] >= some[:, :2].min(0))).all(1) & (high[:, 2] >= some[:, 2].min())
    triangles, out = triangles[near], []
    a, b, c = (triangles[:, k] for k in range(3))
    area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    keep = numpy.abs(area) > 1e-12          # (one that stands upright is not above anything)
    a, b, c, area = a[keep], b[keep], c[keep], area[keep]
    for point, (x, y, z) in zip(points, some):
        u = ((b[:, 0] - x) * (c[:, 1] - y) - (b[:, 1] - y) * (c[:, 0] - x)) / area
        v = ((c[:, 0] - x) * (a[:, 1] - y) - (c[:, 1] - y) * (a[:, 0] - x)) / area
        w = 1.0 - u - v
        over = (u >= 0) & (v >= 0) & (w > 0) & (u * a[:, 2] + v * b[:, 2] + w * c[:, 2] > z)
        if int(over.sum()) % 2:
            out.append(point)
    return out


def _in_both(a, b, points):
    """How many of points lie in both solids. FreeCAD's isInside is exact and slow: only for those that seem to."""
    first, second = sorted((a, b), key=lambda solid: len(solid.Faces))
    try:
        points = _within(second, _within(first, points))
    except Exception as error:
        App.Console.PrintLog("FreeCAD commonvolume: %s\n" % error)
    return sum(1 for p in points if first.isInside(p, 1e-5, False) and second.isInside(p, 1e-5, False))


def _estimate(a, b):
    """(volume, how far off it can be) that a and b share, from points in both; (0, 0) when none is."""
    box = a.BoundBox.intersected(b.BoundBox)
    room = box.XLength * box.YLength * box.ZLength
    if room < 1e-3:
        return 0.0, 0.0
    for count in (125, 2000):           # (a closer look only when there is something)
        hits = _in_both(a, b, _points(box, count))
        if not hits:
            return 0.0, 0.0
    n = float(count)
    return room * hits / n, room * (5 * max(hits * (1 - hits / n), 1.0) ** 0.5 + 2) / n


def _tries(a, b):
    """The common of a and b, asked in other ways: FreeCAD answers "nothing" for some rings, cylinders and balls that
    plainly overlap, and gets the same ones right as splines, by cutting twice, or with one a hair to the side."""
    def moved(shift):
        other = b.copy()
        other.translate(App.Vector(shift, 0.7 * shift, -0.4 * shift))
        other.rotate(other.BoundBox.Center, App.Vector(0.3, 0.5, 0.8), shift * 10)
        return a.common(other)
    begun = time.time()
    if len(a.Faces) + len(b.Faces) < 16:        # (as splines: the surest, and slow for a shape of many faces)
        yield lambda: a.common(b.toNurbs())
        yield lambda: a.toNurbs().common(b.toNurbs())
    for ask in (lambda: a.common(b, 1e-2), lambda: a.cut(a.cut(b)), lambda: b.cut(b.cut(a)),
                lambda: moved(1e-4), lambda: moved(1e-3)):
        if time.time() - begun > PATIENCE:
            return
        yield ask


def _pair(a, b):
    """The common of two solids or None."""
    failed = None
    try:
        shape = a.common(b)
        if not shape.isNull() and shape.Volume > SLIVER and shape.isValid():
            return shape
    except Exception as error:
        failed = error
    if failed is None and not (_curved(a) and _curved(b)):
        return None if shape.isNull() or shape.Volume <= SLIVER else shape
    want, off = _estimate(a, b)
    if not want:
        if failed is not None:
            raise failed
        return None if shape.isNull() or shape.Volume <= SLIVER else shape
    for ask in _tries(a, b):
        try:
            again = ask()
            if not again.isNull() and again.isValid() and again.Volume > SLIVER and abs(again.Volume - want) <= off:
                return again
        except Exception as error:
            App.Console.PrintLog("FreeCAD commonvolume: %s\n" % error)
    raise NotFound(want)


def common(a, b):
    """The common shape of a and b, None when they have no volume in common. Raises NotFound, or what FreeCAD raises."""
    import Part
    mine, theirs = solids(a), solids(b)
    boxes = [s.BoundBox for s in theirs]
    pieces, failed, rough = [], None, 0.0
    for one in mine:
        box = one.BoundBox
        for other, its in zip(theirs, boxes):
            if not box.intersect(its):
                continue
            try:
                piece = _pair(one, other)
            except Exception as error:
                failed, rough = error, rough + getattr(error, "volume", 0.0)
                continue
            if piece is not None:
                pieces.append(piece)
    if rough:           # a part of it is missing: about right is better than too little
        raise NotFound(rough + sum(piece.Volume for piece in pieces))
    if not pieces:
        if failed is not None:
            raise failed
        return None
    if len(pieces) == 1:
        return pieces[0]
    if len(mine) > 1 or len(theirs) > 1:
        pieces = _apart(pieces)
    return pieces[0] if len(pieces) == 1 else Part.Compound(pieces)


def _apart(pieces):
    """The pieces with those that overlap made one: a place that lies in two bodies of a component is one clash."""
    done = []
    for piece in pieces:
        again = True
        while again:
            again = False
            for other in done:
                if not piece.BoundBox.intersect(other.BoundBox):
                    continue
                both = sum(s.common(t).Volume for s in piece.Solids for t in other.Solids
                           if s.BoundBox.intersect(t.BoundBox))
                if both <= SLIVER:
                    continue
                one = piece.fuse(other)
                want = piece.Volume + other.Volume - both
                if one.isNull() or abs(one.Volume - want) > 1e-3 * want + SLIVER:
                    one = other.fuse(piece, 1e-5)
                done.remove(other)
                piece, again = one, True
                break
        done.append(piece)
    return done


def volume(a, b):
    """mm^3 that a and b have in common."""
    from . import exactmass
    try:
        shape = common(a, b)
    except NotFound as about:
        return about.volume
    return 0.0 if shape is None else exactmass.volume(shape)
