# SPDX-License-Identifier: LGPL-2.1-or-later
"""Moves a B-spline curve or surface by a field of displacements.

Moving the control points themselves gives less than what was asked for: a curved patch does not
pass through its control points, a flat face (degree 1) turns into facets, and a deform smaller than
the spacing of the control points is missed. Here the degree is raised to 3 and the displacement is
fitted, so the result passes through the moved points; where it is still off by more than the
tolerance between them, control points are added and it is fitted again."""
import numpy as np
import FreeCAD as App

V = App.Vector
DEGREE = 3
ROUNDS = 7              # each round halves the spans that are still off
MOST = 90               # control points in one direction
NEAR = 32               # of them, the ones put near the picks at the start


def _flat(knots, multiplicities):
    return np.repeat(np.array(knots, float), multiplicities)


def _basis(flat, degree, at):
    """The matrix of the B-spline basis: one row for each value, one column for each control point."""
    n = len(flat) - degree - 1
    at = np.clip(np.asarray(at, float), flat[degree], flat[n])
    span = np.clip(np.searchsorted(flat, at, "right") - 1, degree, n - 1)
    rows = np.arange(len(at))
    table = np.zeros((len(at), degree + 1))
    table[:, 0] = 1.0
    for d in range(1, degree + 1):
        saved = np.zeros(len(at))
        for k in range(d):
            right, left = flat[span + k + 1], flat[span + k + 1 - d]
            part = table[:, k] / (right - left)
            table[:, k] = saved + (right - at) * part
            saved = (at - left) * part
        table[:, d] = saved
    out = np.zeros((len(at), n))
    for k in range(degree + 1):
        out[rows, span - degree + k] = table[:, k]
    return out


def _places(flat, degree):
    """One value for each control point where the fit is made (Greville's)."""
    n = len(flat) - degree - 1
    return np.array([flat[i + 1:i + degree + 1].mean() for i in range(n)])


def _between(knots):
    """Two values to check in each span, a third of the way from its ends."""
    knots = np.asarray(knots, float)
    width = np.diff(knots)
    return np.stack([knots[:-1] + width / 3, knots[1:] - width / 3], 1).ravel()


def _added(knots, wanted):
    """The wanted values that are not (nearly) a knot already."""
    have, out, low, high = list(knots), [], knots[0], knots[-1]
    least = 1e-4 * (high - low)
    for value in sorted(wanted):
        if low + least < value < high - least and min(abs(value - k) for k in have) > least:
            have.append(value)
            out.append(value)
    return out


def _even(knots, spans):
    """Values that give the even spans of the Shape accuracy."""
    width = (knots[-1] - knots[0]) / spans
    evens = [knots[0] + width * k for k in range(1, spans)]
    return [e for e in evens if min(abs(e - k) for k in knots) > 0.05 * width]


def round_about(centre, radius, steps=2):
    """Points round a place where the field is strong (and how near the face has to be to count): control
    points go there from the start, or a small deform on a big face would be missed."""
    out = [(centre, radius)]
    for d in (V(1, 0, 0), V(0, 1, 0), V(0, 0, 1)):
        for k in range(1, steps + 1):
            out += [(centre + d * (radius * k / steps), radius), (centre - d * (radius * k / steps), radius)]
    return out


def _near(values):
    """At most NEAR of the values, spread evenly over them."""
    values = sorted({round(v, 9) for v in values})
    if len(values) <= NEAR:
        return values
    return [values[round(k * (len(values) - 1) / (NEAR - 1))] for k in range(NEAR)]


def curve(c, field, spans, tol, spots=()):
    """c (a Part.BSplineCurve) moved by field(point), within tol. With tol None the field may jump (the rim of
    a tool pushed in): the control points themselves follow it then, which never overshoots."""
    if c.isPeriodic():
        c.segment(c.FirstParameter, c.LastParameter)
    if c.Degree < DEGREE:
        c.increaseDegree(DEGREE)
    near = [t for t, p, r in ((c.parameter(p), p, r) for p, r in spots) if (c.value(t) - p).Length < r]
    for value in _added(c.getKnots(), _even(c.getKnots(), spans) + _near(near)):
        c.insertKnot(value, 1, 1e-12)
    for turn in range(ROUNDS):
        flat, weights = _flat(c.getKnots(), c.getMultiplicities()), np.array(c.getWeights())
        places = _places(flat, c.Degree)
        basis = _basis(flat, c.Degree, places)
        moves = np.array([tuple(field(c.value(u))) for u in places])
        if tol is None:
            fitted = moves * weights[:, None]
            break
        fitted = np.linalg.solve(basis, moves * (basis @ weights)[:, None])
        knots = c.getKnots()
        checks = _between(knots)
        basis = _basis(flat, c.Degree, checks)
        got = (basis @ fitted) / (basis @ weights)[:, None]
        wrong = np.linalg.norm(got - np.array([tuple(field(c.value(u))) for u in checks]), axis=1) > tol
        spans_off = [k for k in range(len(knots) - 1) if wrong[2 * k] or wrong[2 * k + 1]]
        if not spans_off or turn == ROUNDS - 1 or c.NbPoles + len(spans_off) > MOST:
            break
        for k in spans_off:
            c.insertKnot(0.5 * (knots[k] + knots[k + 1]), 1, 1e-12)
    for i, (p, d) in enumerate(zip(c.getPoles(), fitted / weights[:, None])):
        c.setPole(i + 1, p + V(*d))
    return c


def surface(s, field, spans, tol, spots=()):
    """s (a Part.BSplineSurface) moved by field(point), within tol; tol None: see curve."""
    if s.isUPeriodic() or s.isVPeriodic():
        s.segment(*s.bounds())
    if min(s.UDegree, s.VDegree) < DEGREE:
        s.increaseDegree(max(DEGREE, s.UDegree), max(DEGREE, s.VDegree))
    near = [q for q, p, r in ((s.parameter(p), p, r) for p, r in spots) if (s.value(*q) - p).Length < r]
    for value in _added(s.getUKnots(), _even(s.getUKnots(), spans) + _near(q[0] for q in near)):
        s.insertUKnot(value, 1, 1e-12)
    for value in _added(s.getVKnots(), _even(s.getVKnots(), spans) + _near(q[1] for q in near)):
        s.insertVKnot(value, 1, 1e-12)
    known = {}

    def asked(u, v):
        if (u, v) not in known:
            known[u, v] = tuple(field(s.value(u, v)))
        return known[u, v]

    fresh = None                    # the spans to check: all of them, then only the ones just halved
    for turn in range(ROUNDS):
        weights = np.array(s.getWeights())
        fu, fv = _flat(s.getUKnots(), s.getUMultiplicities()), _flat(s.getVKnots(), s.getVMultiplicities())
        pu, pv = _places(fu, s.UDegree), _places(fv, s.VDegree)
        bu, bv = _basis(fu, s.UDegree, pu), _basis(fv, s.VDegree, pv)
        moves = np.array([[asked(u, v) for v in pv] for u in pu])
        if tol is None:
            fitted = moves * weights[:, :, None]
            break
        moves = moves * (bu @ weights @ bv.T)[:, :, None]
        half = np.linalg.solve(bu, moves.reshape(len(pu), -1)).reshape(moves.shape)
        fitted = np.stack([np.linalg.solve(bv, half[:, :, k].T).T for k in range(3)], 2)
        ku, kv = s.getUKnots(), s.getVKnots()
        cu, cv = _between(ku), _between(kv)
        bu, bv = _basis(fu, s.UDegree, cu), _basis(fv, s.VDegree, cv)
        got = np.stack([bu @ fitted[:, :, k] @ bv.T for k in range(3)], 2) / (bu @ weights @ bv.T)[:, :, None]
        spans_now = [(i, j) for i in range(len(ku) - 1) for j in range(len(kv) - 1)]
        if fresh is not None:
            old_u, old_v, halved = fresh
            iu, iv = np.searchsorted(old_u, cu[::2]) - 1, np.searchsorted(old_v, cv[::2]) - 1
            spans_now = [(i, j) for i, j in spans_now if (iu[i], iv[j]) in halved]
        off = {(i, j) for i, j in spans_now
               if any(max(abs(x - y) for x, y in zip(asked(cu[a], cv[b]), got[a, b])) > tol
                      for a in (2 * i, 2 * i + 1) for b in (2 * j, 2 * j + 1))}
        us, vs = sorted({i for i, _ in off}), sorted({j for _, j in off})
        if not off or turn == ROUNDS - 1 or max(s.NbUPoles + len(us), s.NbVPoles + len(vs)) > MOST:
            break
        fresh = (ku, kv, off)
        for i in us:
            s.insertUKnot(0.5 * (ku[i] + ku[i + 1]), 1, 1e-12)
        for j in vs:
            s.insertVKnot(0.5 * (kv[j] + kv[j + 1]), 1, 1e-12)
    moved = fitted / weights[:, :, None]
    for i, row in enumerate(s.getPoles()):
        for j, p in enumerate(row):
            if moved[i, j].any():
                s.setPole(i + 1, j + 1, p + V(*moved[i, j]))
    return s
