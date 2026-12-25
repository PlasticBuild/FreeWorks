"""Volume, surface area, center of mass and moments of inertia of a solid, right for every kind of face.

FreeCAD measures a face with one row of points across it and one along each of its edges, 61 at the most, whatever runs
over it. Where a face or an edge is a spline of several pieces, as the one side a loft gets with Merge tangent faces, the
curvature jumps between them and the numbers are off: up to 9 % for a rectangle with rounded corners.

Here each face is measured piece by piece, between the knots. By Green's theorem the area inside the edges is a sum along
them, so faces cut in any way are measured as well as whole ones. The faces of a closed solid have to balance each other
(their normals add up to nothing): where they do not, FreeCAD's own numbers are kept."""
import math

import FreeCAD as App
import numpy as np
import Part

V = App.Vector
FLAT, ROUND = 0, 1                  # how a form runs in a direction: straight, or round about an axis
STEP = math.pi / 4.0                # a round face is measured in pieces of this angle
CLOSED = 1e-4                       # how far the sums of the normals may be off, by the whole surface
MOST = 5e6                          # points on one face: beyond that FreeCAD's numbers are kept,
MANY = 2000                         # and beyond so many faces


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeWorks %s: %r\n" % (site, err))
    except Exception:
        pass


_RULES = {}


def _rule(n):
    """The points and weights of a Gauss rule from 0 to 1."""
    if n not in _RULES:
        x, w = np.polynomial.legendre.leggauss(n)
        _RULES[n] = (0.5 * (x + 1.0), 0.5 * w)
    return _RULES[n]


def _most(pieces):
    """The most points worth taking on each of so many pieces: many short ones need fewer."""
    return 24 if pieces <= 4 else 12 if pieces <= 16 else 8 if pieces <= 64 else 6 if pieces <= 256 else 4


class _Knots:
    """One direction of a spline: its base functions and their slopes at any parameters."""

    def __init__(self, knots, mults, degree):
        self.flat = np.repeat(np.array(knots, float), mults)
        self.degree, self.count = degree, len(self.flat) - degree - 1
        self.stops = np.array(knots, float)

    def at(self, x):
        """(index of the first pole, values, slopes): a row for each parameter."""
        p, flat = self.degree, self.flat
        k = np.clip(np.searchsorted(flat, x, "right") - 1, p, self.count - 1)
        value, below = np.ones((len(x), 1)), None
        for j in range(1, p + 1):
            low = flat[k[:, None] + np.arange(1 - j, 1)]
            high = flat[k[:, None] + np.arange(1, j + 1)]
            part = value / (high - low)
            below, value = value, np.zeros((len(x), j + 1))
            value[:, :-1] = part * (high - x[:, None])
            value[:, 1:] += part * (x[:, None] - low)
        slope = np.zeros((len(x), p + 1))
        if p:
            part = p * below / (flat[k[:, None] + np.arange(1, p + 1)] - flat[k[:, None] + np.arange(1 - p, 1)])
            slope[:, :-1] -= part
            slope[:, 1:] += part
        return k - p, value, slope


class _Spline:
    """A spline surface."""

    def __init__(self, u, v, poles, weights):
        self.u, self.v = u, v
        weights = np.array(weights, float)
        self.poles = np.concatenate([np.array(poles, float) * weights[..., None], weights[..., None]], 2)
        self.rational = bool(np.ptp(weights) > 1e-12 * abs(weights).max())
        self.points = [min(_most(len(k.stops) - 1), (5 * k.degree + 2) // 2 + (3 if self.rational else 0)) for k in (u, v)]

    def stops(self, way):
        return (self.u, self.v)[way].stops

    def turn(self):
        self.u, self.v, self.poles, self.points = self.v, self.u, self.poles.swapaxes(0, 1), self.points[::-1]

    def _done(self, a, au, av):
        if not self.rational:
            return a[..., :3], au[..., :3], av[..., :3]
        w = a[..., 3:]
        p = a[..., :3] / w
        return p, (au[..., :3] - p * au[..., 3:]) / w, (av[..., :3] - p * av[..., 3:]) / w

    def runs(self, u, v):
        """The points u[k, :], v[k]: each row lies between two knots."""
        i, nu, du = self.u.at(u.ravel())
        nu, du = nu.reshape(u.shape + (-1,)), du.reshape(u.shape + (-1,))
        i = i.reshape(u.shape)[:, 0]
        j, nv, dv = self.v.at(v)
        near = self.poles[(i[:, None] + np.arange(nu.shape[2]))[:, :, None], (j[:, None] + np.arange(nv.shape[1]))[:, None, :]]
        flat, lean = (np.einsum("nb,nabk->nak", x, near) for x in (nv, dv))
        return self._done(nu @ flat, du @ flat, nu @ lean)

    def grid(self, u, v):
        """The points u[:], v[:] each with each."""
        j, nv, dv = self.v.at(v)
        near = self.poles[:, j[:, None] + np.arange(nv.shape[1])]
        flat, lean = (np.einsum("mb,ambk->mak", x, near) for x in (nv, dv))
        i, *shares = self.u.at(u)
        full = np.zeros((2, len(u), self.u.count))      # the shares of all poles across: few, as it is the shorter way
        for k, share in enumerate(shares):
            full[k][np.arange(len(u))[:, None], i[:, None] + np.arange(share.shape[1])] = share
        return [x.swapaxes(0, 1) for x in self._done(full[0] @ flat, full[1] @ flat, full[0] @ lean)]


# A straight direction is known from two places, a round one from three. BACK leads from the places there to what stands
# before 1 and x, or before 1, cos x and sin x.
TRIES = {FLAT: (0.0, 1.0), ROUND: (0.0, math.pi / 2.0, math.pi)}
BACK = {FLAT: np.array([[1.0, 0.0], [-1.0, 1.0]]), ROUND: np.array([[0.5, 0.0, 0.5], [0.5, 0.0, -0.5], [-0.5, 1.0, -0.5]])}


def _shares(kind, x):
    """(1 and x, or 1, cos x and sin x; their slopes)"""
    one, none = np.ones_like(x), np.zeros_like(x)
    if kind == FLAT:
        return np.stack([one, x], -1), np.stack([none, one], -1)
    return np.stack([one, np.cos(x), np.sin(x)], -1), np.stack([none, -np.sin(x), np.cos(x)], -1)


class _Form:
    """A plane, cylinder, cone, ball or ring: in each direction either straight or round about an axis."""
    KINDS = {"Plane": (FLAT, FLAT), "Cylinder": (ROUND, FLAT), "Cone": (ROUND, FLAT), "Sphere": (ROUND, ROUND),
             "Toroid": (ROUND, ROUND)}

    def __init__(self, surface, kinds):
        self.kinds = kinds
        self.poles = np.array([[list(surface.value(u, v)) for v in TRIES[kinds[1]]] for u in TRIES[kinds[0]]])
        for way, kind in enumerate(kinds):
            self.poles = np.moveaxis(np.tensordot(BACK[kind], self.poles, (1, way)), 0, way)
        self.points = [4 if k == FLAT else 9 for k in kinds]

    def stops(self, way):
        return None if self.kinds[way] == ROUND else np.array([])

    def turn(self):
        self.kinds, self.poles, self.points = self.kinds[::-1], self.poles.swapaxes(0, 1), self.points[::-1]

    def runs(self, u, v):
        (nu, du), (nv, dv) = _shares(self.kinds[0], u), _shares(self.kinds[1], v)
        flat, lean = (np.einsum("nb,abk->nak", x, self.poles) for x in (nv, dv))
        return nu @ flat, du @ flat, nu @ lean

    def grid(self, u, v):
        (nu, du), (nv, dv) = _shares(self.kinds[0], u), _shares(self.kinds[1], v)
        return [np.einsum("na,mb,abk->nmk", a, b, self.poles) for a, b in ((nu, nv), (du, nv), (nu, dv))]


class _Swept:
    """A curve drawn out along a line (way 1) or round an axis (way 0): asked along the curve only."""

    def __init__(self, face, way, stops):
        self.face, self.way, self.kind, self._stops, self.points = face, way, (ROUND, FLAT)[way], stops, [9, 9]
        self.points[way] = 9 if way == 0 else 4
        self.turned = False

    def stops(self, way):
        return self._stops[1 - way if self.turned else way]

    def turn(self):
        self.turned, self.points = not self.turned, self.points[::-1]

    def _curve(self, x):
        """What stands before the shares of the drawn direction at the places x of the curve, and its slopes."""
        there, ways = [], []
        for t in TRIES[self.kind]:
            spots = [(t, a) if self.way == 0 else (a, t) for a in x.tolist()]
            there.append([list(self.face.valueAt(*spot)) for spot in spots])
            ways.append([list(self.face.derivative1At(*spot)[1 - self.way]) for spot in spots])
        return [np.einsum("ab,bnk->nak", BACK[self.kind], np.array(rows).reshape(len(rows), -1, 3)) for rows in (there, ways)]

    def runs(self, u, v):                               # u is the drawn direction: _measure sees to it
        n, d = _shares(self.kind, u)
        q, lean = self._curve(v)
        return n @ q, d @ q, n @ lean

    def grid(self, u, v):
        n, d = _shares(self.kind, u)
        q, lean = self._curve(v)
        return [np.einsum("na,mak->nmk", a, b) for a, b in ((n, q), (d, q), (n, lean))]


class _Offset:
    """A surface at a distance from another one, as the inner side of a thin feature."""

    def __init__(self, base, distance, stops):
        self.base, self.distance, self.points = base, distance, [max(n, 6) if n > 4 else n for n in base.points]
        # the normal's slopes come from its values a little to both sides, never across a knot
        self.steps = [1e-4 * (STEP if k is None else float(np.diff(k).min()) if len(k) > 1 else 1.0) for k in stops]

    def stops(self, way):
        return self.base.stops(way)

    def turn(self):
        self.base.turn()
        self.points, self.steps, self.distance = self.points[::-1], self.steps[::-1], -self.distance

    def _away(self, ask, u, v):
        def normal(pu, pv):
            n = np.cross(pu, pv)
            return n / np.sqrt((n * n).sum(-1))[..., None]
        hu, hv = self.steps
        p, pu, pv = ask(u, v)
        lean_u = (normal(*ask(u + hu, v)[1:]) - normal(*ask(u - hu, v)[1:])) / (2 * hu)
        lean_v = (normal(*ask(u, v + hv)[1:]) - normal(*ask(u, v - hv)[1:])) / (2 * hv)
        return p + self.distance * normal(pu, pv), pu + self.distance * lean_u, pv + self.distance * lean_v

    def runs(self, u, v):
        return self._away(self.base.runs, u, v)

    def grid(self, u, v):
        return self._away(self.base.grid, u, v)


class _Other:
    """Any other surface, asked point by point."""

    def __init__(self, face, stops):
        self.face, self._stops, self.points, self.turned = face, stops, [9, 9], False

    def stops(self, way):
        return self._stops[1 - way if self.turned else way]

    def turn(self):
        self.turned = not self.turned

    def _ask(self, u, v):
        if len(u) > 30000:
            raise ValueError("too much to ask")
        if self.turned:
            u, v = v, u
        rows = [(self.face.valueAt(a, b),) + self.face.derivative1At(a, b) for a, b in zip(u.tolist(), v.tolist())]
        p, pu, pv = [np.array([list(r[k]) for r in rows]).reshape(-1, 3) for k in range(3)]
        return (p, pv, pu) if self.turned else (p, pu, pv)

    def runs(self, u, v):
        return [x.reshape(u.shape + (3,)) for x in self._ask(u.ravel(), np.repeat(v, u.shape[1]))]

    def grid(self, u, v):
        a, b = np.meshgrid(u, v, indexing="ij")
        return [x.reshape(a.shape + (3,)) for x in self._ask(a.ravel(), b.ravel())]


def _bends(shape):
    """The knots of a curve or, in both directions, of a surface that is asked point by point: None where it bends evenly,
    an empty row where it runs straight."""
    kind = type(shape).__name__
    if kind in ("RectangularTrimmedSurface", "OffsetSurface"):
        return _bends(shape.BasisSurface)
    if kind in ("TrimmedCurve", "OffsetCurve"):
        return _bends(shape.BasisCurve)
    if kind == "BSplineCurve":
        return np.array(shape.getKnots())
    if kind == "BSplineSurface":
        return np.array(shape.getUKnots()), np.array(shape.getVKnots())
    if kind == "SurfaceOfExtrusion":
        return _bends(shape.BasisCurve), np.array([])
    if kind == "SurfaceOfRevolution":
        return None, _bends(shape.BasisCurve)
    if hasattr(shape, "UPeriod"):
        return tuple(np.array([]) if way == FLAT else None for way in _Form.KINDS.get(kind, (ROUND, ROUND)))
    return np.array([]) if kind == "Line" else None


def _surface(face, s):
    """How the face's surface s, or the one s is an offset of, is asked for its points."""
    kind = type(s).__name__
    if kind in _Form.KINDS:
        return _Form(s, _Form.KINDS[kind])
    if kind == "BSplineSurface":
        if s.isUPeriodic() or s.isVPeriodic():
            s = s.copy()
            if s.isUPeriodic():
                s.setUNotPeriodic()
            if s.isVPeriodic():
                s.setVNotPeriodic()
        return _Spline(_Knots(s.getUKnots(), s.getUMultiplicities(), s.UDegree),
                       _Knots(s.getVKnots(), s.getVMultiplicities(), s.VDegree),
                       [[list(p) for p in row] for row in s.getPoles()], s.getWeights())
    if kind == "BezierSurface":
        return _Spline(_Knots([0.0, 1.0], [s.UDegree + 1] * 2, s.UDegree), _Knots([0.0, 1.0], [s.VDegree + 1] * 2, s.VDegree),
                       [[list(p) for p in row] for row in s.getPoles()], s.getWeights())
    if kind in ("SurfaceOfExtrusion", "SurfaceOfRevolution"):
        return _Swept(face, 1 if kind == "SurfaceOfExtrusion" else 0, _bends(s))
    if kind == "OffsetSurface" and type(s.BasisSurface).__name__ in ("BSplineSurface", "BezierSurface"):
        return _Offset(_surface(face, s.BasisSurface), s.OffsetValue, _bends(s) or ((), ()))
    return _Other(face, _bends(s))


def _cuts(stops, low, high):
    """The knots between low and high, with both; pieces of STEP where there are none."""
    if stops is None:
        n = max(1, int(math.ceil((high - low) / STEP - 1e-9)))
        return np.linspace(low, high, n + 1)
    room = 1e-12 * max(1.0, abs(low), abs(high))
    return np.array([low] + [x for x in stops if low + room < x < high - room] + [high])


class _Line:
    """An edge in the face's own two parameters."""

    def __init__(self, curve, first, last):
        self.straight = type(curve).__name__ == "Line2d"
        if self.straight:
            a, b = curve.value(first), curve.value(last)
            self.a, self.way = np.array([a.x, a.y]), np.array([b.x - a.x, b.y - a.y])
            self.stops, self.points = np.array([0.0, 1.0]), 1
            return
        s = curve if type(curve).__name__ == "BSplineCurve2d" else curve.toBSpline(first, last)
        if s.isPeriodic():
            s = s.copy()
            s.setNotPeriodic()
        self.knots = _Knots(s.getKnots(), s.getMultiplicities(), s.Degree)
        weights = np.array(s.getWeights(), float)
        self.poles = np.concatenate([np.array([[p.x, p.y] for p in s.getPoles()]) * weights[:, None], weights[:, None]], 1)
        self.stops, self.points = _cuts(self.knots.stops, first, last), s.Degree

    def at(self, t):
        """(the points, the slopes)"""
        if self.straight:
            return self.a + t[:, None] * self.way, np.repeat(self.way[None], len(t), 0)
        i, n, d = self.knots.at(t)
        near = self.poles[i[:, None] + np.arange(n.shape[1])]
        a, s = np.einsum("na,nak->nk", n, near), np.einsum("na,nak->nk", d, near)
        p = a[:, :2] / a[:, 2:]
        return p, (s[:, :2] - p * s[:, 2:]) / a[:, 2:]

    def pieces(self, cuts):
        """The stops of the edge, and where it crosses one of the face's cuts in either direction."""
        tries = np.unique(np.linspace(self.stops[:-1], self.stops[1:], 2 if self.straight else 9))
        found = [self.stops]
        points = self.at(tries)[0]
        for way in (0, 1):
            inner = cuts[way][1:-1]
            if not len(inner):
                continue
            side = np.searchsorted(inner, points[:, way])
            jumps = np.nonzero(side[1:] != side[:-1])[0]
            if not len(jumps):
                continue
            rows = [np.arange(min(side[k], side[k + 1]), max(side[k], side[k + 1])) for k in jumps]
            at, k = inner[np.concatenate(rows)], np.repeat(jumps, [len(r) for r in rows])
            if self.straight:
                found.append((at - self.a[way]) / self.way[way])
                continue
            a, b, rising = tries[k], tries[k + 1], side[k + 1] > side[k]
            t = 0.5 * (a + b)
            for _round in range(48):                    # Newton's way, kept between a and b
                spot, slope = self.at(t)
                off = spot[:, way] - at
                past = (off > 0) == rising
                a, b = np.where(past, a, t), np.where(past, t, b)
                with np.errstate(divide="ignore", invalid="ignore"):
                    new = t - off / slope[:, way]
                new = np.where((new > a) & (new < b), new, 0.5 * (a + b))
                done = abs(new - t).max() <= 1e-13 * max(1.0, abs(t).max())
                t = new
                if done:
                    break
            found.append(t)
        out = np.unique(np.concatenate(found))
        return out[np.concatenate([[True], np.diff(out) > 1e-13 * max(1.0, abs(out).max())])]


def _parts(p, pu, pv, turned):
    """What is added up at each point: the surface, its normal, the place times the normal, and the first and second moments
    of the cone from the origin to it."""
    n = np.cross(pv, pu) if turned else np.cross(pu, pv)
    room = (p * n).sum(-1)
    out = np.empty(p.shape[:-1] + (22,))
    out[..., 0] = np.sqrt((n * n).sum(-1))
    out[..., 1:4] = n
    for k in range(3):
        out[..., 4 + 3 * k:7 + 3 * k] = p[..., k:k + 1] * n
    out[..., 13:16] = p * (room / 4.0)[..., None]
    for k, (a, b) in enumerate(((0, 0), (1, 1), (2, 2), (0, 1), (0, 2), (1, 2))):
        out[..., 16 + k] = p[..., a] * p[..., b] * room / 5.0
    return out


def _measure(face, about):
    """The 22 sums of _parts for the face, seen from the point about."""
    surface = _surface(face, face.Surface)
    low_u, high_u, low_v, high_v = face.ParameterRange
    lines = []
    for wire in face.childShapes():
        edges, order = wire.childShapes(), None
        for edge in edges:
            if edge.Orientation not in ("Forward", "Reversed"):
                continue                                # lies in the face without bounding it
            sides = [edge]
            if edge.isSeam(face):                       # listed once, also where the face lies on both sides of it
                order = wire.OrderedEdges if order is None else order
                if len(order) < len(edges) or sum(x.isSame(edge) for x in order) > 1:
                    sides.append(edge.reversed())
            for side in sides:
                curve = face.curveOnSurface(side)
                if curve is None:
                    raise ValueError("an edge without a line on its face")
                lines.append((_Line(*curve[:3]), 1.0 if side.Orientation == face.Orientation else -1.0))
    ends = np.concatenate([line.at(np.array([line.stops[0], line.stops[-1]]))[0] for line, _s in lines])
    low, high = ends.min(0), ends.max(0)
    cuts = [_cuts(surface.stops(0), min(low_u, low[0]), max(high_u, high[0])),
            _cuts(surface.stops(1), min(low_v, low[1]), max(high_v, high[1]))]
    # each face is measured across, from its low side to its edges, in the direction with fewer pieces: u from here on
    across = surface.way if isinstance(surface, _Swept) else int(len(cuts[1]) < len(cuts[0]))
    if across:
        surface.turn()
    along = 1 - across
    spots, weights = [], []
    for line, sign in lines:
        if line.straight and abs(line.way[along]) < 1e-14 * max(1.0, abs(cuts[along]).max()):
            continue                                    # runs across: adds nothing
        t = line.pieces(cuts)
        x, w = _rule(min(_most(len(t) - 1),
                         surface.points[1] + (0 if line.straight and not line.way[across] else surface.points[0] + line.points)))
        size = np.diff(t)
        t = (t[:-1, None] + size[:, None] * x).ravel()
        p, slope = line.at(t)
        spots.append(p[:, (across, along)])
        weights.append(sign * (size[:, None] * w).ravel() * slope[:, along])
    spots, weights = np.concatenate(spots), np.concatenate(weights)
    about = np.array(list(about))
    x, w = _rule(min(24, surface.points[0]))
    cuts = cuts[across]
    start, stop = cuts[:-1], cuts[1:]
    # whole pieces from the face's low side up to the one each spot stands in
    inside = np.clip(np.searchsorted(cuts, spots[:, 0], "right") - 1, 0, len(start) - 1)
    total = np.zeros(22)
    whole = np.nonzero(np.bincount(inside, minlength=len(start))[::-1].cumsum()[::-1] > 0)[0]
    last = int(whole.max()) if len(whole) else 0
    if last:
        rows = (start[:last, None] + (stop - start)[:last, None] * x).ravel()
        weigh = ((stop - start)[:last, None] * w).ravel()
        heights, which = np.unique(spots[:, 1], return_inverse=True)
        if len(heights) * len(rows) > MOST:
            raise ValueError("too much to measure")
        share = np.zeros((last, len(heights)))          # how much of each piece counts at each height
        for piece in range(last):
            past = inside > piece
            share[piece] = np.bincount(which[past], weights[past], len(heights))
        block = max(1, 150000 // len(rows))
        for k in range(0, len(heights), block):
            p, pu, pv = surface.grid(rows, heights[k:k + block])
            total += np.einsum("nm,nmk->k", weigh[:, None] * np.repeat(share[:, k:k + block], len(x), 0),
                               _parts(p - about, pu, pv, across))
    size = spots[:, 0] - start[inside]
    some = np.nonzero(abs(size) > 0)[0]
    for k in range(0, len(some), 20000):
        pick = some[k:k + 20000]
        p, pu, pv = surface.runs(start[inside[pick], None] + size[pick, None] * x, spots[pick, 1])
        total += np.einsum("nm,nmk->k", (weights[pick] * size[pick])[:, None] * w, _parts(p - about, pu, pv, across))
    if total[0] < 0:                                    # the edges run round the face the other way
        total = -total
    if face.Orientation == "Reversed":
        total[1:] = -total[1:]
    return total


class Measured:
    """The numbers of a solid under the names FreeCAD gives them, from its faces."""

    def __init__(self, faces, box):
        about, size = box.Center, max(box.DiagonalLength, 1e-9)
        sums = sum(_measure(face, about) for face in faces)
        area = float(sums[0])
        places = sums[4:13].reshape(3, 3)               # place times normal: the volume three times over, and six zeros
        volume = float(np.trace(places)) / 3.0
        self.miss = max(float(abs(sums[1:4]).max()) / area, float(abs(places - volume * np.eye(3)).max()) / (area * size))
        if not self.miss <= CLOSED:
            raise ValueError("the faces do not close: %g" % self.miss)
        if abs(volume) < 1e-12 * size ** 3:
            raise ValueError("no volume")
        c = sums[13:16] / volume
        self.Volume, self.Area = volume, area
        self.CenterOfMass = about + V(*c.tolist())
        xx, yy, zz, xy, xz, yz = (sums[16:22] - volume * np.array(
            [c[0] * c[0], c[1] * c[1], c[2] * c[2], c[0] * c[1], c[0] * c[2], c[1] * c[2]])).tolist()
        self._turning = np.array([[yy + zz, -xy, -xz], [-xy, xx + zz, -yz], [-xz, -yz, xx + yy]])

    @property
    def MatrixOfInertia(self):
        (a, b, c), (d, e, f), (g, h, i) = self._turning.tolist()
        return App.Matrix(a, b, c, 0.0, d, e, f, 0.0, g, h, i, 0.0, 0.0, 0.0, 0.0, 1.0)

    def placed(self, placement, sign):
        """The same solid somewhere else, or inside out (sign -1)."""
        out = Measured.__new__(Measured)
        m = placement.Rotation.toMatrix()
        turn = np.array([[m.A11, m.A12, m.A13], [m.A21, m.A22, m.A23], [m.A31, m.A32, m.A33]])
        out.miss, out.Area, out.Volume = self.miss, self.Area, sign * self.Volume
        out.CenterOfMass = placement.multVec(self.CenterOfMass)
        out._turning = sign * (turn @ self._turning @ turn.T)
        return out


def _pieced(surface):
    """Whether a face on it is a spline of several pieces."""
    kind = type(surface).__name__
    if kind in _Form.KINDS:
        return False
    if kind == "BSplineSurface":
        return surface.NbUKnots > 2 or surface.NbVKnots > 2
    ways = _bends(surface)
    return any(k is not None and len(k) > 2 for k in (ways if isinstance(ways, tuple) else (ways,)))


# What was measured last: a page asks for the same solids again and again. The shells are kept with their measure: a shape made
# after another one is gone can get its place in memory, and with it the same hash code.
_kept = {}
KEEP = 100


def of(solid):
    """What to read Volume, Area, CenterOfMass and MatrixOfInertia from: the solid itself, or its own measure here where a
    face is a spline of several pieces."""
    try:
        shells = solid.childShapes(False, False)        # where the solid was made: the same for all of its copies
        faces = [face for shell in shells for face in shell.Faces]
        if len(faces) > MANY or not any(_pieced(face.Surface) for face in faces):
            return solid
        key = tuple(shell.hashCode() for shell in shells)
        before, measure = _kept.get(key, ((), None))
        if len(before) != len(shells) or not all(a.isEqual(b) for a, b in zip(before, shells)):
            _kept.pop(key, None)
            while len(_kept) >= KEEP:
                _kept.pop(next(iter(_kept)))
            measure = None
            _kept[key] = shells, measure                # FreeCAD's numbers, where the measure fails
            box = App.BoundBox()
            for shell in shells:
                box.add(shell.BoundBox)
            measure = Measured(faces, box)
            _kept[key] = shells, measure
        if measure is not None:
            return measure.placed(solid.Placement, -1.0 if solid.Orientation == "Reversed" else 1.0)
    except Exception as err:
        _fw_log("exactmass.of", err)
    return solid


def _outline(face):
    """Half the sum of place times way along the face's edges: as much as its normals add up to, whatever lies between."""
    total, about = np.zeros(3), np.array(list(face.BoundBox.Center))
    for wire in face.Wires:
        for edge in wire.childShapes():
            if edge.Orientation not in ("Forward", "Reversed") or edge.Degenerated or edge.isSeam(face):
                continue                                # both ways along a seam cancel each other
            t = _cuts(_bends(edge.Curve), edge.FirstParameter, edge.LastParameter)
            x, w = _rule(min(24, 2 * _most(len(t) - 1)))
            size = np.diff(t)
            spots, share = (t[:-1, None] + size[:, None] * x).ravel(), (size[:, None] * w).ravel()
            p = np.array([list(edge.valueAt(a)) for a in spots.tolist()]) - about
            way = np.array([list(edge.derivative1At(a)) for a in spots.tolist()])
            total += (0.5 if edge.Orientation == "Forward" else -0.5) * (share[:, None] * np.cross(p, way)).sum(0)
    return total


def _uneven(face):
    """Whether the face or one of its edges is a spline of several pieces."""
    if _pieced(face.Surface):
        return True
    for edge in face.Edges:
        if not edge.Degenerated:
            stops = _bends(edge.Curve)
            if stops is not None and len(stops) > 2:
                return True
    return False


def _face_area(face):
    """The area of one face. Alone it has nothing to balance it, so its normals are held against its edges."""
    try:
        if not _uneven(face):
            return face.Area
        sums = _measure(face, face.BoundBox.Center)
        area, edges = float(sums[0]), _outline(face)
        miss = abs(sums[1:4] - edges).max()             # with the other sign it is the rest of a ring or ball that was measured
        if not miss <= CLOSED * area:
            raise ValueError("the face does not fit its edges: %g" % (miss / area))
        return area
    except Exception as err:
        _fw_log("exactmass.area", err)
    return face.Area


class _Flat:
    """The Area, CenterOfMass and MatrixOfInertia of a flat face, from the solid it makes when drawn out both ways: what the
    height adds to the solid's numbers is taken off again."""

    def __init__(self, face):
        n = face.normalAt(*face.Surface.parameter(face.Vertexes[0].Point)).normalize()
        height = max(face.BoundBox.DiagonalLength, 1e-3) / 8.0
        low = face.copy()
        low.translate(n * (-0.5 * height))
        drawn = low.extrude(n * height).Solids[0]
        solid = of(drawn)
        if solid is drawn:
            raise ValueError("not measured")            # FreeCAD's numbers of the solid are worse than those of the face
        self.Area = abs(solid.Volume) / height
        self.CenterOfMass = solid.CenterOfMass
        m, sign = solid.MatrixOfInertia.A, 1.0 if solid.Volume > 0 else -1.0
        added, way = self.Area * height ** 3 / 12.0, (n.x, n.y, n.z)
        own = [[(sign * m[4 * i + j] - added * ((i == j) - way[i] * way[j])) / height for j in range(3)] for i in range(3)]
        self.MatrixOfInertia = App.Matrix(*own[0], 0.0, *own[1], 0.0, *own[2], 0.0, 0.0, 0.0, 0.0, 1.0)


def flat(face):
    """What to read a flat face's Area, CenterOfMass and MatrixOfInertia from: the face itself, or its own measure here
    where an edge is a spline of several pieces."""
    try:
        if _uneven(face):
            return _Flat(face)
    except Exception as err:
        _fw_log("exactmass.flat", err)
    return face


def total(shape):
    """(volume, surface area) of a shape, its solids measured as in of(); of faces without a solid the area."""
    solids = shape.Solids
    if not solids:
        return shape.Volume, area(shape)
    own = [of(solid) for solid in solids]
    if all(a is b for a, b in zip(own, solids)):
        return shape.Volume, shape.Area
    return sum(a.Volume for a in own), sum(a.Area for a in own)


def volume(shape):
    """The volume of a shape's solids."""
    return total(shape)[0] if shape.Solids else shape.Volume


def area(shape):
    """The area of a face, or of all the faces of a shape."""
    if shape.Solids:
        return total(shape)[1]
    faces = shape.Faces
    if len(faces) > MANY:
        return shape.Area
    return sum(_face_area(face) for face in faces)
