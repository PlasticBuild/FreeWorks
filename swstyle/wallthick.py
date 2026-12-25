# SPDX-License-Identifier: LGPL-2.1-or-later
"""Wall thickness as SolidWorks' Thickness Analysis reads it: the diameter of the biggest ball that
touches the surface at a point and stays inside the part."""
import FreeCAD as App
import Part

_shells = {}


class _Skin:
    """A solid's faces with the box around each. A ball that touches the surface can only be stopped by a
    face it could reach, so the distance is measured to those faces: the same number as to all of them."""

    def __init__(self, solid):
        self.solid = solid
        self.shell = solid.Shells[0] if len(solid.Shells) == 1 else Part.Compound(solid.Faces)
        self.box = solid.BoundBox
        self.size = self.box.DiagonalLength
        self.spare = 1e-3 * max(1.0, self.size)
        self.boxes = None
        self.parts = {}

    def every(self, tick=None):
        if self.boxes is None:
            rows = []
            for i, f in enumerate(self.solid.Faces):
                if tick is not None:
                    tick()
                b, s = f.BoundBox, self.spare
                rows.append((b.XMin - s, b.YMin - s, b.ZMin - s, b.XMax + s, b.YMax + s, b.ZMax + s, i, f))
            self.boxes = rows
        return self.boxes

    def near(self, centre, radius, among):
        """The faces of among a ball could touch."""
        x, y, z = centre
        r2 = radius * radius
        out = []
        for row in among:
            dx = row[0] - x if x < row[0] else x - row[3] if x > row[3] else 0.0
            dy = row[1] - y if y < row[1] else y - row[4] if y > row[4] else 0.0
            dz = row[2] - z if z < row[2] else z - row[5] if z > row[5] else 0.0
            if dx * dx + dy * dy + dz * dz <= r2:
                out.append(row)
        return out

    def shape(self, rows):
        """The faces of rows as one shape to measure to."""
        if len(rows) == len(self.boxes):
            return self.shell
        key = tuple(row[6] for row in rows)
        got = self.parts.get(key)
        if got is None:
            if len(self.parts) > 256:
                self.parts.clear()
            got = self.parts[key] = Part.Compound([row[7] for row in rows])
        return got


def _skin(solid):
    key = id(solid)
    got = _shells.get(key)
    if got is None or got.solid is not solid:
        got = _shells[key] = _Skin(solid)
        if len(_shells) > 16:
            _shells.pop(next(iter(_shells)))
    return got


def forget():
    """Lets go of the solids kept for the next point."""
    _shells.clear()


def boxes(solid, tick=None):
    """A row for each face of solid: the box around it (its low x, y, z, then its high ones, with a little
    to spare), its number and the face."""
    return _skin(solid).every(tick)


def faces_shape(solid, rows):
    """The faces of rows (from boxes) as one shape."""
    return _skin(solid).shape(rows)


def pairs(shape):
    """[(face, the solid it bounds)] for the faces of shape, in their order."""
    solids = shape.Solids or [shape]
    faces = shape.Faces
    if len(solids) == 1:
        return [(f, solids[0]) for f in faces]
    owner = {}
    for s in solids:
        for f in s.Faces:
            owner.setdefault(f.hashCode(), []).append((f, s))
    return [(f, next((s for g, s in owner.get(f.hashCode(), ()) if g.isSame(f)), solids[0])) for f in faces]


def thickness_at(solid, point, normal, limit=None, on_surface=False, tick=None, side=None):
    """The diameter of the biggest ball touching the surface at point (normal: the surface's normal
    there, either way) inside solid, at most limit; None off the surface. on_surface: the point is
    known to be on it (a face's own sample), so that is not checked again. tick is called between
    the measurements (calcprogress.py). side: an empty dict shared by the points of one face, to
    remember which way is in (looking a point up in the solid is the slowest step on some parts)."""
    try:
        point, n = App.Vector(point), App.Vector(normal)
        if n.Length < 1e-12:
            return None
        n.normalize()
        skin = _skin(solid)
        skin.every(tick)
        size = skin.size
        tol = 1e-6 * max(1.0, size)
        if not on_surface and skin.shell.distToShape(Part.Vertex(point))[0] > 1e-4 * max(1.0, size):
            return None
        step = 1e-3 * max(1.0, size)

        def open_to(way):
            """Nothing but this face is within a step of the point one step that way."""
            q = point + n * (way * step)
            return skin.shape(skin.near(q, step, skin.every())).distToShape(Part.Vertex(q))[0] >= step - tol
        way = side.get("in") if side else None
        if way is None or not open_to(way):
            for way in (-1.0, 1.0):
                if solid.isInside(point + n * (way * step), tol, False):
                    break
            else:
                return None
            if side is not None and not side and open_to(way):
                side["in"] = way        # a face has the solid on one side only
        inward = n * way
        bb = skin.box
        hi = min(bb.XLength, bb.YLength, bb.ZLength) / 2.0      # no ball is wider than the part
        if limit is not None:
            hi = min(hi, max(0.0, float(limit)) / 2.0)
        if hi <= 0:
            return 0.0

        def room(r):
            """How far the ball of radius r clears the surface (below zero: it does not fit)."""
            if tick is not None:
                tick()
            c = point + inward * r
            gap = skin.shape(skin.near(c, r, rows)).distToShape(Part.Vertex(c))[0] - r
            # a clear ball holds the point one step in, which is inside: so is its centre. Only a ball
            # too small to reach that point is looked up
            if gap >= -tol and 2.0 * r - tol <= step and not solid.isInside(c, tol, False):
                return -max(1.0, r)
            return gap
        # every smaller ball lies in this one, so a face it cannot reach stops none of them
        rows = skin.near(point + inward * hi, hi, skin.every())
        hi_room = room(hi)
        if hi_room >= -tol:
            return 2.0 * hi
        lo, lo_room = 0.0, 0.0
        close = max(5e-4 * hi, tol)     # to 0.05 % of the widest ball the part could hold
        # secant steps on the clearance, halving when they stall (Kimi's search, 2-3x fewer probes)
        for _k in range(40):
            if hi - lo <= close:
                break
            mid = (lo * hi_room - hi * lo_room) / (hi_room - lo_room) if lo_room > 0.0 else (lo + hi) / 2.0
            if not lo < mid < hi:
                mid = (lo + hi) / 2.0
            value = room(mid)
            if value >= -tol:
                lo, lo_room = mid, max(0.0, value)
            else:
                hi, hi_room = mid, value
                rows = skin.near(point + inward * hi, hi, rows)
        return lo + hi
    except Exception:
        return None


def face_thickness(solid, face, n=5, corners_zero=False, tick=None):
    """A face's thickness from n x n samples. A sample whose ball reaches the face's own edge
    (thickness = twice its distance to the edge, within 5 %) is limited by the corner, not by the
    wall. corners_zero (SolidWorks' Treat corners as zero thickness): the thinnest sample of all.
    Otherwise the thinnest sample not limited by a corner; when every sample is, the face lies in a
    wall no thicker than its thickest sample (a sheet's end face), so that one."""
    try:
        u0, u1, v0, v1 = face.ParameterRange
        edges = Part.Compound(face.Edges)
        margin = 1e-4 * max(1.0, face.BoundBox.DiagonalLength)
        walls, corner, side = [], [], {}
        for i in range(n):
            for j in range(n):
                u = u0 + (u1 - u0) * (i + 0.5) / n
                v = v0 + (v1 - v0) * (j + 0.5) / n
                if not face.isPartOfDomain(u, v):      # a hole in the face (2D test: quick)
                    continue
                p = face.valueAt(u, v)
                d = edges.distToShape(Part.Vertex(p))[0]
                if d < margin:
                    continue
                w = thickness_at(solid, p, face.normalAt(u, v), on_surface=True, tick=tick, side=side)
                if w is None:
                    continue
                (corner if abs(w - 2.0 * d) <= 0.05 * w else walls).append(w)
        if corners_zero:
            every = walls + corner
            return min(every) if every else None
        if walls:
            return min(walls)
        return max(corner) if corner else None
    except Exception:
        return None
