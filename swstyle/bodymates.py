# SPDX-License-Identifier: LGPL-2.1-or-later
"""The mates of a Move/Copy Body (Constraints): where the moving bodies go so that every mate holds.

The mates used to be met one after the other, each without regard for those before it, so the second of two
could undo the first and nothing said so. Here each mate takes the shortest way as before, turning about what
the earlier ones left free, and what is still off is closed for all of them together. Mates that cannot all
hold fail the feature, with words, instead of leaving a body in a wrong place.

A mate is (kind, moving, fixed, value, alignment): moving and fixed as multibody.entity gives them, moving
where the part before the feature has it; alignment "aligned", "anti" or "" (older files: faces against each
other). A negative value is the other side (Flip dimension).
"""

import math

import FreeCAD as App

CONFLICT = "The mates cannot all be met. Delete or change one of them."


def _unit(v):
    return v * (1.0 / v.Length)


def _across(d):
    """A direction square to d; for a level d the upright one, so a body turned right round stays upright."""
    other = App.Vector(0, 0, 1) if abs(d.z) < 0.9 else App.Vector(1, 0, 0)
    return _unit(other - d * other.dot(d))


def round_(e):
    return e[0] == "axis" and e[3] > 0


def fits(kind, a, b):
    """Whether this kind of mate can join the two picks."""
    kinds = {a[0], b[0]}
    if kind == "Tangent":
        return kinds == {"plane", "axis"} and (round_(a) or round_(b)) or kinds == {"axis"} and round_(a) and round_(b)
    if kind == "Concentric":
        return "plane" not in kinds and "axis" in kinds or kinds == {"point"}
    if kind in ("Parallel", "Perpendicular", "Angle"):
        return "point" not in kinds
    if kind == "Coincident":
        return not round_(a) and not round_(b)
    return kind == "Distance" and not ("plane" in kinds and (round_(a) or round_(b)))


def has_sides(kind, a, b):
    """Whether Aligned / Anti-Aligned makes a difference for this mate."""
    if a[0] == "point" or b[0] == "point" or kind in ("Tangent", "Angle"):
        return False
    return (a[0] != b[0]) if kind == "Perpendicular" else (a[0] == b[0])


def nearest(moving, fixed):
    """The alignment the body has to turn least for."""
    if moving[0] == "point" or fixed[0] == "point":
        return "aligned"
    return "aligned" if moving[2].dot(fixed[2]) >= -1e-9 else "anti"


def _want(mate, m):
    """(direction the moving pick has to get, whether that fixes it), or (None, False)."""
    kind, _mov, fix, value, align = mate
    if m[0] == "point" or fix[0] == "point":
        return None, False
    same = m[0] == fix[0]
    if kind == "Angle":
        side = fix[2].cross(m[2])
        side = _unit(side) if side.Length > 1e-9 else _across(fix[2])
        return App.Rotation(side, value).multVec(fix[2]), False
    if (kind == "Perpendicular") == same:       # square to each other
        flat = m[2] - fix[2] * m[2].dot(fix[2])
        return (_unit(flat) if flat.Length > 1e-9 else _across(fix[2])), False
    if not align or kind == "Tangent":
        against = kind in ("Coincident", "Distance") and m[0] == "plane" and not align
        align = "anti" if against or m[2].dot(fix[2]) < 0 else "aligned"
    return fix[2] * (-1 if align == "anti" else 1), True


def _turned(place, have, want, about, held):
    if held:
        d = held[0]
        if any(d.cross(h).Length > 1e-6 for h in held[1:]):
            return place                    # two directions fixed: nothing is left to turn
        a, b = have - d * have.dot(d), want - d * want.dot(d)
        if a.Length < 1e-6 or b.Length < 1e-6:
            return place
        rot = App.Rotation(d, math.degrees(math.atan2(a.cross(b).dot(d), a.dot(b))))
    elif have.dot(want) < -1 + 1e-12:
        rot = App.Rotation(_across(want), 180)
    else:
        from . import leastturn
        rot = leastturn.onto(have, want)
    return App.Placement(about, rot).multiply(App.Placement(-about, App.Rotation())).multiply(place)


def _off(mate, m):
    """The way the moving bodies still have to go for this mate (its directions are right)."""
    kind, _mov, fix, value, _align = mate
    if kind in ("Parallel", "Perpendicular", "Angle"):
        return App.Vector()
    way = m[1] - fix[1]
    value = value if kind == "Distance" else 0.0
    if kind == "Tangent" and "plane" in (m[0], fix[0]):
        n, r = (fix[2], m[3]) if fix[0] == "plane" else (m[2], fix[3])
        gap = way.dot(n)
        return n * ((r if gap >= 0 else -r) - gap)
    if fix[0] == "plane":
        return fix[2] * (value - way.dot(fix[2]))
    if m[0] == "plane":
        return m[2] * (-value - way.dot(m[2]))
    line = fix[2] if fix[0] == "axis" else m[2] if m[0] == "axis" else None
    if line is not None:
        way = way - line * way.dot(line)
    value = m[3] + fix[3] if kind == "Tangent" else abs(value)
    if value and way.Length < 1e-9:
        return (_across(line) if line is not None else App.Vector(0, 0, 1)) * value
    return way * ((value - way.Length) / way.Length) if value else way * -1


def _left(mate, m, size):
    """What this mate is still off by, in mm (a direction as the swing of a part of this size)."""
    kind, _mov, fix, value, _align = mate
    out = []
    if m[0] != "point" and fix[0] != "point":
        if kind == "Angle":
            out.append(size * (math.atan2(m[2].cross(fix[2]).Length, m[2].dot(fix[2])) - math.radians(abs(value))))
        else:
            want, fixed = _want(mate, m)
            if fixed:
                out += [size * x for x in (m[2] - want)]
            else:
                out.append(size * m[2].dot(fix[2]))
    return out + list(_off(mate, m))


def _all(mates, place, size):
    from . import multibody
    out = []
    for mate in mates:
        out += _left(mate, multibody._moved(mate[1], place), size)
    return out


def _solve6(a, b):
    n = len(b)
    rows = [list(a[i]) + [b[i]] for i in range(n)]
    for i in range(n):
        p = max(range(i, n), key=lambda k: abs(rows[k][i]))
        if abs(rows[p][i]) < 1e-300:
            return None
        rows[i], rows[p] = rows[p], rows[i]
        for k in range(i + 1, n):
            f = rows[k][i] / rows[i][i]
            for j in range(i, n + 1):
                rows[k][j] -= f * rows[i][j]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (rows[i][n] - sum(rows[i][j] * x[j] for j in range(i + 1, n))) / rows[i][i]
    return x


def _step(place, about, x, size):
    turn = App.Vector(*x[3:]) * (1.0 / size)
    rot = App.Rotation(turn, math.degrees(turn.Length)) if turn.Length > 1e-15 else App.Rotation()
    c = place.multVec(about)
    return App.Placement(c + App.Vector(*x[:3]), rot).multiply(App.Placement(-c, App.Rotation())).multiply(place)


def _close(mates, place, about, size, good):
    """Closes what is left for all the mates together, by the smallest move (damped least squares)."""
    have = _all(mates, place, size)
    cost, damp, h = sum(r * r for r in have), 1e-3, 1e-6 * size
    for _ in range(60):
        if max(abs(r) for r in have) < good * 1e-3:
            break
        cols = []
        for k in range(6):
            x = [0.0] * 6
            x[k] = h
            up = _all(mates, _step(place, about, x, size), size)
            x[k] = -h
            cols.append([(p - q) / (2 * h) for p, q in zip(up, _all(mates, _step(place, about, x, size), size))])
        square = [[sum(p * q for p, q in zip(a, b)) for b in cols] for a in cols]
        side = [-sum(p * r for p, r in zip(a, have)) for a in cols]
        while damp < 1e8:
            x = _solve6([[square[i][j] + (damp if i == j else 0.0) for j in range(6)] for i in range(6)], side)
            trial = _step(place, about, x, size) if x else None
            left = _all(mates, trial, size) if trial else have
            total = sum(r * r for r in left)
            if total < cost:
                place, have, cost, damp = trial, left, total, max(damp * 0.1, 1e-9)
                break
            damp *= 10
        else:
            break
    return place


def solve(mates):
    """The placement of the moving bodies that meets every mate. Raises when there is none."""
    from . import multibody
    place, held = App.Placement(), []
    if not mates:
        return place
    about = mates[0][1][1]
    size = max([1.0] + [(e[1] - about).Length for m in mates for e in m[1:3]])
    good = 1e-6 * max(1.0, size)
    for n, mate in enumerate(mates):
        kind, mov, fix = mate[:3]
        if not fits(kind, mov, fix):
            raise RuntimeError("A %s mate cannot join those two picks" % kind)
        m = multibody._moved(mov, place)
        want, fixed = _want(mate, m)
        if want is not None:
            place = _turned(place, m[2], want, m[1], held)
            if fixed:
                held.append(fix[2])
        place = App.Placement(_off(mate, multibody._moved(mov, place)), App.Rotation()).multiply(place)
        if max(abs(r) for r in _all(mates[:n + 1], place, size)) > good * 1e-3:
            place = _close(mates[:n + 1], place, about, size, good)
        if max(abs(r) for r in _all(mates[:n + 1], place, size)) > good:
            raise RuntimeError(CONFLICT)
    return place


def read(lines, data):
    """The mates of the stored lines, with their alignments."""
    from . import multibody
    out = []
    for i, line in enumerate(lines):
        kind, a, b, value = line.split("|")[:4]
        out.append((kind, multibody._dec(a), multibody._dec(b), float(value), (data[i].split("|")[0] if i < len(data) else "")))
    return out
