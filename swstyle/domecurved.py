# SPDX-License-Identifier: LGPL-2.1-or-later
"""domecurved-050: Dome on faces that are not flat.

SolidWorks' Dome goes on planar AND non-planar faces (a patch of a cylinder wall, a cone, a
freeform face), with Elliptical dome offered "for cylindrical or curved models". FreeWorks' Dome
took flat faces only: "Dome needs a flat face".

With this on, a curved face gets a dome too. The dome rises along the Direction (when empty: the
face's normal at the point of the face nearest its centroid). Seen along that direction, the dome
has the same shape as on a flat face: a sphere cap (or the half ellipsoid, or the Continuous
pillow) over the face's outline, its Distance high over that point and down to nothing at the
outline point furthest out. Each point of the face is lifted along the direction by the dome's
height over it, so the dome follows the curve of the face underneath. A Constraint point sets the
height as before; Reverse Direction cuts the dome into the face. Flat faces go to the old code.

On unless User parameter:BaseApp/Preferences/Mod/FreeWorks/DomeCurvedFaces is off (bool; read at start-up).
The Dome Spec's compute is wrapped at start-up.

Constrained (used for flat faces too) is a dome through the points of its Constraint Point or Sketch.
"""
import math

import FreeCAD as App
from .facemerge import tidy

PARAM = "DomeCurvedFaces"
ORIGINAL = {}
V = App.Vector
GRID = 49


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return False


# --------------------------------------------------------------------------- plain math
def sphere_height(h, rho):
    """The dome's height over a point r from its centre (sphere cap: h at the centre, 0 at rho). Past the sphere's
    edge it carries on falling (a smooth surface to cut back)."""
    big = (rho * rho + h * h) / (2.0 * h)

    def f(x, y):
        r2 = x * x + y * y
        if r2 <= big * big:
            return math.sqrt(big * big - r2) - (big - h)
        return -(big - h) - (math.sqrt(r2) - big)
    return f


def ellipse_height(h, rho):
    """Half ellipsoid of revolution: h at the centre, 0 at rho (falls on below past rho)."""
    def f(x, y):
        s = (x * x + y * y) / (rho * rho)
        return h * math.sqrt(1.0 - s) if s <= 1.0 else -h * math.sqrt(s - 1.0)
    return f


def pillow_height(h, a, b, x0=0.0, y0=0.0):
    """Continuous dome: h at the middle of the a x b half-extents, 0 along their edges."""
    def f(x, y):
        return h * (1 - ((x - x0) / a) ** 2) * (1 - ((y - y0) / b) ** 2)
    return f


def cap_volume_sphere(h, rho):
    """Volume of a sphere cap of height h over a circle of radius rho (for the tests)."""
    return math.pi * h / 6.0 * (3 * rho * rho + h * h)


# --------------------------------------------------------------------------- the part
def frame(face, direction=None):
    """(centre point on the face, unit direction, u, v): the face's normal at the point nearest its centroid."""
    import Part
    com = face.CenterOfMass
    if isinstance(face.Surface, Part.Plane):
        c0 = V(com)                     # the middle of a ring is in its hole
    else:
        try:
            _dist, pairs, _info = face.distToShape(Part.Vertex(com))
            c0 = V(pairs[0][0])
        except Exception:
            c0 = face.Surface.value(*face.Surface.parameter(com))
    if direction is None:
        u, v = face.Surface.parameter(c0)
        d = V(face.normalAt(u, v))
    else:
        d = V(direction)
    d.normalize()
    ax = V(1, 0, 0) if abs(d.x) < 0.9 else V(0, 1, 0)
    ex = ax - d * ax.dot(d)
    ex.normalize()
    ey = d.cross(ex)
    ey.normalize()
    return c0, d, ex, ey


def _outline_xy(face, c0, ex, ey):
    pts = [v.Point for v in face.Vertexes]
    for e in face.Edges:
        if not e.Degenerated:           # a sphere's pole
            pts += e.discretize(Number=65)
    return [((p - c0).dot(ex), (p - c0).dot(ey)) for p in pts]


def height_fn(obj, face, c0, ex, ey, h):
    xy = _outline_xy(face, c0, ex, ey)
    if getattr(obj, "Continuous", False):
        xs, ys = [p[0] for p in xy], [p[1] for p in xy]
        a, b = (max(xs) - min(xs)) / 2 * 1.02, (max(ys) - min(ys)) / 2 * 1.02
        if a > 1e-6 and b > 1e-6:
            return pillow_height(h, a, b, (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2)
    rho = max(math.hypot(x, y) for x, y in xy)
    if rho < 1e-9:
        raise RuntimeError("The face is too small for a dome")
    return ellipse_height(h, rho) if getattr(obj, "Elliptical", False) else sphere_height(h, rho)


def _spline(count, closed):
    """The cubic spline through count evenly spaced points: (matrix from the points to its poles, knots,
    multiplicities)."""
    import numpy
    a = numpy.zeros((count, count))
    if closed:
        for i in range(count):
            for k, w in enumerate((1 / 6.0, 4 / 6.0, 1 / 6.0)):
                a[i][(i + k) % count] += w
        return numpy.linalg.inv(a), [float(i) for i in range(count + 1)], [1] * (count + 1)
    end = float(count - 1)
    inner = [float(i) for i in range(2, count - 2)]
    knots = [0.0] * 4 + inner + [end] * 4

    def basis(i, k, t):
        if k == 0:
            return 1.0 if knots[i] <= t < knots[i + 1] or knots[i] < t == knots[i + 1] == end else 0.0
        left, right = knots[i + k] - knots[i], knots[i + k + 1] - knots[i + 1]
        return ((t - knots[i]) / left * basis(i, k - 1, t) if left else 0.0) + \
            ((knots[i + k + 1] - t) / right * basis(i + 1, k - 1, t) if right else 0.0)
    for j in range(count):
        for i in range(count):
            a[j][i] = basis(i, 3, float(j))
    return numpy.linalg.inv(a), [0.0] + inner + [end], [4] + [1] * len(inner) + [4]


def sheet(rows, closed=False):
    """The smooth surface through a grid of points, closed round each row or not. (BSplineSurface.interpolate
    goes near them only: its waves crossed a dome's outline again and again and the solids failed.)"""
    import numpy
    import Part
    mu, ku, cu = _spline(len(rows), False)
    mv, kv, cv = _spline(len(rows[0]), closed)
    poles = numpy.einsum("ij,jkc,lk->ilc", mu, numpy.array([[tuple(p) for p in row] for row in rows]), mv)
    out = Part.BSplineSurface()
    out.buildFromPolesMultsKnots([[V(*(float(x) for x in p)) for p in row] for row in poles],
                                 cu, cv, ku, kv, False, closed, 3, 3)
    return out


def _volume_under(face, c0, d, ex, ey, f):
    """The volume a dome of height f has over the face, added up from small triangles."""
    size = face.BoundBox.DiagonalLength
    points, triangles = face.tessellate(size * 5e-4)
    total = 0.0
    for corners in triangles:
        a, b, c = (points[i] for i in corners)
        area = (b - a).cross(c - a).dot(d) / 2.0
        n = max(1, int(max((b - a).Length, (c - a).Length, (c - b).Length) / size * 32))
        for i in range(n):
            for j in range(n - i):
                spots = [(i + 1 / 3.0, j + 1 / 3.0)] + ([(i + 2 / 3.0, j + 2 / 3.0)] if i + j < n - 1 else [])
                for s, t in spots:
                    q = a + (b - a) * (s / n) + (c - a) * (t / n) - c0
                    total += abs(area) / (n * n) * f(q.dot(ex), q.dot(ey))
    return total


def lifted(face, c0, d, ex, ey, f, sign):
    """The solid between the face and the face lifted along sign * d by f (its dome)."""
    import Part
    s = face.Surface
    u0, u1, v0, v1 = face.ParameterRange
    if any(abs(V(face.normalAt(*s.parameter(q))).dot(d)) < 0.02 for e in face.Edges if not e.Degenerated
           for q in e.discretize(Number=9)):
        raise RuntimeError("The face goes too far round for a dome along this direction. Split it into smaller faces")
    want = _volume_under(face, c0, d, ex, ey, f)
    if want <= 1e-9:
        raise RuntimeError("Dome height must be more than 0")

    def build(grid, tol):
        du, dv = (u1 - u0) * 0.02, (v1 - v0) * 0.02
        rows, top = [], 0.0
        for i in range(grid):
            u = u0 - du + (u1 - u0 + 2 * du) * i / (grid - 1.0)
            row = []
            for j in range(grid):
                v = v0 - dv + (v1 - v0 + 2 * dv) * j / (grid - 1.0)
                p = s.value(u, v)
                q = p - c0
                z = f(q.dot(ex), q.dot(ey))
                top = max(top, z)
                row.append(p + d * (sign * z))
            rows.append(row)
        reach = face.BoundBox.DiagonalLength + 4 * top + 10.0
        under = Part.Face(sheet(rows)).extrude(d * (-sign * reach))     # everything below the dome's surface
        over = face.extrude(d * (sign * (top * 1.5 + 1.0)))             # everything over the face, along d
        return under.common(over, tol)

    # where the dome runs out into the face's outline the common part can fail or keep the wrong side: the volume tells
    for grid, tol in ((GRID, 1e-6), (GRID, 1e-4), (33, 1e-4), (25, 1e-6), (61, 1e-6)):
        try:
            cap = build(grid, tol)
            if cap.isNull() or not cap.Solids or not cap.isValid() or abs(cap.Volume - want) > 0.01 * want:
                continue
            return cap.Solids[0] if len(cap.Solids) == 1 else cap.Solids[0].fuse(cap.Solids[1:])
        except Exception as error:
            App.Console.PrintLog("FreeCAD: dome with %d points: %s\n" % (grid, error))
    raise RuntimeError("The dome could not be made on this face")


class Constrained:
    """A dome through constraint points. One point (or several on one dome) sets the height of the usual shape;
    points that no such dome goes through bend it (free)."""

    def __init__(self, obj, face, points, direction=None):
        from . import directfeatures as df
        self.face = face
        self.c0, self.d, self.ex, self.ey = frame(face, direction)
        self.circle = df._round_edge(face)
        if self.circle is not None:
            self.c0 = V(self.circle.Center)
        rho = max(math.hypot(x, y) for x, y in _outline_xy(face, self.c0, self.ex, self.ey))
        round_ = ellipse_height if getattr(obj, "Elliptical", False) else sphere_height
        over = [q for q in (self._over(p) for p in points) if q is not None and math.hypot(q[0], q[1]) < rho * (1 - 1e-6)]
        if not over:
            # no point over the face itself: the furthest one from it gives the height in the middle
            over = [(0.0, 0.0, max(((p - self.c0).dot(self.d) for p in points), key=abs))]
        self.sign = 1.0 if over[0][2] > 0 else -1.0
        over = [(x, y, z * self.sign) for x, y, z in over]
        if min(z for _x, _y, z in over) < 1e-7:
            raise RuntimeError("The constraint points have to be on one side of the face")
        heights = [self._top(math.hypot(x, y), z, rho, round_ is ellipse_height) for x, y, z in over]
        self.height = sum(heights) / len(heights)
        self.free = max(heights) - min(heights) > 1e-7
        self.f = round_(self.height, rho)
        if self.free:
            self.f = self._bent(over, rho)
        elif getattr(obj, "Continuous", False):
            self.f = height_fn(obj, face, self.c0, self.ex, self.ey, self.height)

    def _over(self, point):
        """(x, y, height over the face along the direction) of a point, None when it is not over the face."""
        import Part
        reach = (point - self.c0).Length + self.face.BoundBox.DiagonalLength + 1.0
        line = Part.makeLine(point - self.d * reach, point + self.d * reach)
        gap, pairs, _info = line.distToShape(self.face)
        if gap > 1e-6:
            return None
        foot = min((b for _a, b in pairs), key=lambda q: abs((point - q).dot(self.d)))
        q = point - self.c0
        return q.dot(self.ex), q.dot(self.ey), (point - foot).dot(self.d)

    @staticmethod
    def _top(r, z, rho, ellipse):
        """The height in the middle of the dome that is z high at r from it and ends at rho."""
        if ellipse:
            return z / math.sqrt(1.0 - (r / rho) ** 2)
        c = (r * r + z * z - rho * rho) / (2.0 * z)
        return c + math.hypot(rho, c)

    def _bent(self, over, rho):
        """The mean dome plus a smooth bend that takes it through every point and dies out at the outline."""
        import numpy
        f, reach = self.f, (0.6 * rho) ** 2
        fade = lambda x, y: max(0.0, 1.0 - (x * x + y * y) / (rho * rho))
        pull = lambda x, y, p: fade(x, y) * math.exp(-((x - p[0]) ** 2 + (y - p[1]) ** 2) / reach)
        spots = [p for i, p in enumerate(over) if not any(math.hypot(p[0] - q[0], p[1] - q[1]) < 1e-6 for q in over[:i])]
        weights = numpy.linalg.solve(numpy.array([[pull(p[0], p[1], q) for q in spots] for p in spots]),
                                     numpy.array([p[2] - f(p[0], p[1]) for p in spots]))
        return lambda x, y: float(f(x, y) + sum(w * pull(x, y, q) for w, q in zip(weights, spots)))

    def solid(self):
        if self.circle is not None and abs(abs(self.circle.Axis.dot(self.d)) - 1.0) < 1e-9:
            return self._round_solid(self.circle.Radius)
        return lifted(self.face, self.c0, self.d, self.ex, self.ey, self.f, self.sign)

    def _round_solid(self, rho, rings=25, spokes=144):
        """The dome on a round flat face, made in rings so that it ends on the circle (144 points round it: within
        2e-8 of its radius)."""
        import Part
        turns = [2 * math.pi * j / spokes for j in range(spokes)]
        rows = []
        for i in range(rings):
            r = rho * math.sin(i / (rings - 1.0) * math.pi / 2)
            rows.append([self.c0 + self.ex * (r * math.cos(t)) + self.ey * (r * math.sin(t)) +
                         self.d * (self.sign * self.f(r * math.cos(t), r * math.sin(t)) if i < rings - 1 else 0.0)
                         for t in turns])
        top = Part.Face(sheet(rows, True))
        rim = next(e for e in top.Edges if e.Closed and abs(e.Length - 2 * math.pi * rho) < 1e-3 * rho)
        shell = Part.Shell([top, Part.Face(Part.Wire([rim]))])
        shell.sewShape()
        from . import safesolid
        out = safesolid.solid(shell)
        if out.Volume < 0:
            out.reverse()
        if len(self.face.Wires) > 1:
            out = out.common(self.face.extrude(self.d * (self.sign * out.BoundBox.DiagonalLength)), 1e-6)
        if not out.isValid():
            raise RuntimeError("The dome could not be made on this face")
        return out


def joined(base, domes):
    """base with the freeform domes on it: (the face, the dome's solid, 1 or -1 for a dome cut into the part)."""
    adds, cuts = [c for _f, c, sign in domes if sign > 0], [c for _f, c, sign in domes if sign < 0]
    size = max(c.BoundBox.DiagonalLength for c in adds + cuts)
    most, least = sum(c.Volume for c in adds), -sum(c.Volume for c in cuts)
    slack = 1e-3 * (most - least)
    for tol in (1e-5 * max(1.0, size / 20.0), 1e-4, 1e-6):
        result = base
        if adds:
            result = result.fuse(adds, tol)
        if cuts:
            result = result.cut(cuts, tol)
        if result.isNull() or not result.Solids or not result.isValid():
            continue
        grown = result.Volume - base.Volume
        if least - slack <= grown <= most + slack and (adds and grown > slack or cuts and grown < -slack):
            return result
    # a cut can also leave the part as it was: put the dome's faces in place of the face
    result = _in_place(base, domes)
    if result is None or abs(result.Volume - base.Volume - most - least) > slack:
        raise RuntimeError("The dome could not be joined to the part. Does it reach through to another face?")
    return result


def _in_place(base, domes):
    """base with the domed faces swapped for their domes, None when a dome meets the rest of the part."""
    import Part
    if len(base.Solids) != 1 or len(base.Shells) != 1:
        return None
    faces = [g for g in base.Faces if not any(g.isSame(f) for f, _c, _s in domes)]
    for face, cap, sign in domes:
        size = face.BoundBox.DiagonalLength
        surface = face.Surface
        for g in cap.Faces:
            away = [q for q in g.tessellate(size * 2e-3)[0]
                    if (q - surface.value(*surface.parameter(q))).Length > 1e-4 * size]
            if not away:
                continue                # the dome's copy of the face
            if any(base.isInside(q, 1e-6, False) != (sign < 0) for q in away):
                return None
            faces.append(g)
    shell = Part.Shell(faces)
    shell.sewShape()
    from . import safesolid
    result = safesolid.solid(shell)
    if result.Volume < 0:
        result.reverse()
    return result if shell.isClosed() and result.isValid() else None


def compute(obj, base):
    from . import directfeatures as df
    import Part
    picked = df.sf.elements(obj, "Faces")
    if not picked or all(isinstance(face.Surface, Part.Plane) for _, face in picked):
        return ORIGINAL["compute"](obj, base)
    point = df._constraint_point(obj)
    chosen = df._pick_direction(obj)
    points = df._constraint_points(obj) if getattr(obj, "ThroughPoints", False) else []
    domes = []
    for _, face in picked:
        c0, d, ex, ey = frame(face)
        if chosen is not None:
            c0, d, ex, ey = frame(face, chosen if chosen.dot(d) >= 0 else chosen * -1)
        if points:
            dome = Constrained(obj, face, points, d)
            domes.append((face, df.name_dome(obj, face, dome.solid()), dome.sign))
            continue
        height, reverse = float(obj.Distance), bool(obj.Reverse)
        if point is not None:
            signed = (point - c0).dot(d)
            height, reverse = abs(signed), signed < 0
        if height <= 0:
            raise RuntimeError("Dome height must be more than 0")
        f = height_fn(obj, face, c0, ex, ey, height)
        sign = -1.0 if reverse else 1.0
        domes.append((face, df.name_dome(obj, face, lifted(face, c0, d, ex, ey, f, sign)), sign))
    result = joined(base, domes)
    try:
        clean = tidy(result)
        if clean.isValid():
            result = clean
    except Exception:
        pass
    return result, Part.makeCompound([cap for _face, cap, _sign in domes])


TIP = "Faces to put a dome on: flat or curved (the dome rises along the Direction, the face's normal when empty)"


def install():
    """Wrap directfeatures.DOME.compute; True when on."""
    if not enabled():
        return False
    from . import directfeatures as df
    if df.DOME.compute is not compute:
        ORIGINAL.setdefault("compute", df.DOME.compute)
        df.DOME.compute = compute
    for fl in df.DOME.fields:
        if fl.name == "Faces":
            fl.tip = TIP
    return True
