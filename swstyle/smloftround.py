# SPDX-License-Identifier: LGPL-2.1-or-later
"""The bends of a Lofted Bend: which points of the two profiles they join, their radius, and the flat length.

- pair(): the strip of facets between two rows of points that bends least. A square to round transition gets its
  flat triangles on the sides and a fan of bends at every corner, as a press brake makes it.
- spread(): Refer to endpoint off. A sharp profile corner where several bends meet becomes a small arc, so that every
  bend has its own end.
- Strip, thickened(): the outer corners, where several bends part, stay close to the sheet: each bend gets its own end.
- rounded(): the bend radius on the solid's bend edges.
- neutral(): the facets moved to where the bend allowance puts their length, for the flat pattern.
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

V = App.Vector
FLAT = 1e-4         # radians: facets nearer to one plane than this have no bend between them


def key(p):
    return (round(p.x, 6), round(p.y, 6), round(p.z, 6))


# ---------------------------------------------------------------- facets
def _normal(a, b, c):
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    wx, wy, wz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    x, y, z = uy * wz - uz * wy, uz * wx - ux * wz, ux * wy - uy * wx
    d = math.sqrt(x * x + y * y + z * z)
    return (x / d, y / d, z / d) if d > 1e-9 else None


def pair(p, q):
    """The triangles between the point rows p and q, and the rulings between them, with the least bending in all."""
    pt, qt = [tuple(x) for x in p], [tuple(x) for x in q]
    n, m = len(pt), len(qt)
    # state (i, j, s): the strip reaches the ruling p[i]-q[j], its last triangle has a side on row p (s = 0) or q (1)
    best = {}

    def facet(i, j, s):
        return _normal(pt[i - 1], pt[i], qt[j]) if s == 0 else _normal(pt[i], qt[j], qt[j - 1])

    normals = {}
    for i in range(n):
        for j in range(m):
            for s in (0, 1):
                if (i == 0 if s == 0 else j == 0):
                    continue
                here = normals[i, j, s] = facet(i, j, s)
                a, b = (i - 1, j) if s == 0 else (i, j - 1)
                if a == 0 and b == 0:
                    best[i, j, s] = (0.0, None)
                    continue
                long = math.dist(pt[a], qt[b])
                found = None
                for r in (0, 1):
                    old = best.get((a, b, r))
                    if old is None:
                        continue
                    last = normals[a, b, r]
                    if here is None or last is None:
                        turn = 0.0
                    else:
                        turn = math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(here, last)))))
                    cost = old[0] + turn * turn * long
                    if found is None or cost < found[0] - 1e-9:
                        found = (cost, (a, b, r))
                if found is not None:
                    best[i, j, s] = found
    ends = [k for k in ((n - 1, m - 1, 0), (n - 1, m - 1, 1)) if k in best]
    at = min(ends, key=lambda k: best[k][0])
    steps = []
    while at is not None:
        steps.append(at)
        at = best[at][1]
    tris, rulings = [], [(p[0], q[0])]
    for i, j, s in reversed(steps):
        tris.append((p[i - 1], p[i], q[j]) if s == 0 else (p[i], q[j], q[j - 1]))
        rulings.append((p[i], q[j]))
    return tris, rulings


def bends_of(tris, rulings):
    """[(a, b, angle, lean)] of the rulings with a bend: lean is +1 when the facets fold to their normals' side."""
    out = []
    for r, t1, t2 in zip(rulings[1:-1], tris, tris[1:]):
        n1, n2 = _normal(*map(tuple, t1)), _normal(*map(tuple, t2))
        if n1 is None or n2 is None:
            continue
        n1, n2 = V(*n1), V(*n2)
        angle = n1.getAngle(n2)
        if angle < FLAT:
            continue
        far = max(t2, key=lambda x: min((x - r[0]).Length, (x - r[1]).Length))
        out.append((r[0], r[1], angle, 1 if (far - r[0]).dot(n1) > 0 else -1))
    return out


FAR = 1.6           # a corner that moves this many times the distance of its facets is too far out


def ends_key(a, b):
    return frozenset((key(a), key(b)))


class Strip:
    """The strip of facets and what becomes of its corners when it is thickened.

    Where three or more facets meet in a point of a profile (the bends of a square corner), their offset planes meet
    far out of the sheet. On the outer side every bend gets an end of its own there instead, square to the bend: the
    facet between two bends then has a short end. offset(point, normals, distance) places the other corners."""

    def __init__(self, tris, offset):
        self.tris, self.offset = tris, offset
        self.normals = [V(*_normal(*map(tuple, t))) for t in tris]          # raises when a facet has no area
        n = self.normals
        self.creases = [k for k in range(1, len(tris)) if n[k - 1].getAngle(n[k]) >= FLAT]
        self.runs, creased = {}, set(self.creases)
        for i, t in enumerate(tris):
            for x in t:
                self.runs.setdefault(key(x), []).append(i)
        self.at = {ends_key(*self._shared(k)): k for k in range(1, len(tris))}      # {ends of a ruling: its number}
        self.meet = {x: [k for k in run[1:] if k in creased] for x, run in self.runs.items()}

    def _end(self, x, k, distance):
        """The end of bend k at the point x, at a distance along the facets' normals."""
        a, b = self.normals[k - 1], self.normals[k]
        return x + (a + b) * (distance / (1 + a.dot(b)))

    def _apart(self, x, distance):
        """Whether the bends that meet at x have ends of their own at a distance: only on the side where they part."""
        bends = self.meet[key(x)]
        if len(bends) < 2 or abs(distance) < 1e-9:
            return False
        if (self.offset(x, [self.normals[i] for i in self.runs[key(x)]], distance) - x).Length < FAR * abs(distance):
            return False
        for j, k in zip(bends, bends[1:]):
            first, last = self.tris[j], self.tris[k - 1]        # the facet between the two bends
            before, after = self._shared(j), self._shared(k)
            u = next(p for p in before if key(p) != key(x))
            w = next(p for p in after if key(p) != key(x))
            if first is None or last is None or (self._end(x, k, distance) - self._end(x, j, distance)).dot(w - u) <= 1e-6:
                return False
        return True

    def _shared(self, k):
        """The two ends of the ruling between the facets k - 1 and k."""
        other = {key(p) for p in self.tris[k]}
        return [p for p in self.tris[k - 1] if key(p) in other]

    def layer(self, distance, parted):
        """The facets moved: distance(bend, or None for a flat place) along their normals. parted: the points whose bends
        have their own ends. Returns (one polygon for each facet, {(ruling, point key): where it goes})."""
        polygons, ends, single = [], {}, {}

        def at(x, i, ruling):
            """Where the point x of facet i goes, beside the given ruling."""
            name = key(x)
            bends = self.meet[name]
            if name in parted:
                k = max([k for k in bends if k <= ruling], default=bends[0])
                return self._end(x, k, distance(k))
            if name not in single:
                if len(bends) == 1:
                    single[name] = self._end(x, bends[0], distance(bends[0]))
                elif not bends:
                    single[name] = x + self.normals[i] * distance(None)
                else:
                    single[name] = self.offset(x, [self.normals[j] for j in self.runs[name]],
                                               sum(distance(k) for k in bends) / len(bends))
            return single[name]
        for i, t in enumerate(self.tris):
            corners = []
            for c, x in enumerate(t):
                run = self.runs[key(x)]
                left, right = at(x, i, i if i > run[0] else 0), at(x, i, i + 1 if i < run[-1] else len(self.tris))
                if i > 0:
                    ends[(i, key(x))] = left
                if key(x) in parted:
                    # the facet runs from its first side to its second: which of its corners comes first
                    corners += [right, left] if c == 2 else [left, right]
                else:
                    corners += [left, left]
            polygons.append(corners)
        return polygons, ends


def thickened(strip, low, high, face_of, whole):
    """The faces of the sheet between the distances low and high of its facets, and the points whose bends have ends of
    their own. face_of(points) makes the face of a side; whole: one face for each side of the sheet, not two triangles
    (the bends beside it can be rounded then)."""
    parted = {name for x in {key(p): p for t in strip.tris for p in t}.values()
              for name in [key(x)] if any(strip._apart(x, d) for d in (low, high))
              and not any(abs(d) > 1e-9 and not strip._apart(x, d) for d in (low, high))}
    sides = [strip.layer(lambda _k, d=d: d, parted) for d in (low, high)]
    faces, last = [], len(strip.tris) - 1
    for i, t in enumerate(strip.tris):
        lo, hi = sides[0][0][i], sides[1][0][i]
        faces.append(face_of(lo))
        faces.append(face_of(hi[::-1]))
        # the sides of the sheet: along every side of the facet that no other facet has
        inner = [{key(p) for p in strip._shared(k)} for k in (i, i + 1) if 0 < k <= last]
        for j in range(6):
            a, b = j, (j + 1) % 6
            if j % 2 and {key(t[a // 2]), key(t[b // 2])} in inner:
                continue
            if whole:
                faces.append(face_of([lo[a], hi[a], hi[b], lo[b]]))
            else:
                faces += [face_of([lo[a], hi[a], hi[b]]), face_of([lo[a], hi[b], lo[b]])]
    return [f for f in faces if f is not None], parted, sides


# ---------------------------------------------------------------- Refer to endpoint off
def _corner(row, i):
    """The turn of a point row at point i (radians)."""
    if i <= 0 or i >= len(row) - 1:
        return 0.0
    u, w = row[i] - row[i - 1], row[i + 1] - row[i]
    return u.getAngle(w) if u.Length > 1e-9 and w.Length > 1e-9 else 0.0


def _arc(before, corner, after, radius, count):
    """count points on the arc of the given radius that rounds a corner (smaller when its sides are short)."""
    u, w = before - corner, after - corner
    lu, lw = u.Length, w.Length
    u.normalize()
    w.normalize()
    half = u.getAngle(w) / 2
    back = min(radius / math.tan(half), 0.45 * lu, 0.45 * lw)
    radius = back * math.tan(half)
    centre = corner + (u + w).normalize() * (radius / math.sin(half))
    a, b = corner + u * back - centre, corner + w * back - centre
    axis = a.cross(b).normalize()
    turn = math.pi - 2 * half
    return [centre + App.Rotation(axis, math.degrees(turn * k / (count - 1))).multVec(a) for k in range(count)]


def spread(p, q, radius):
    """The two rows with every sharp corner where two or more bends meet replaced by an arc's points."""
    tris, rulings = pair(p, q)
    ends = {}
    for a, b, _angle, _lean in bends_of(tris, rulings):
        for x in (a, b):
            ends[key(x)] = ends.get(key(x), 0) + 1

    def row(pts):
        out = []
        for i, x in enumerate(pts):
            n = ends.get(key(x), 0)
            if n > 1 and _corner(pts, i) > math.radians(20):
                out += _arc(pts[i - 1], x, pts[i + 1], radius, n)
            else:
                out.append(x)
        return out
    return row(p), row(q)


# ---------------------------------------------------------------- the bend radius on the solid
def rounded(solid, bends, points, radius, thickness):
    """The solid with its bend edges rounded: the bend radius inside, plus the thickness outside. A bend that has no
    room for its radius (several meet in one point) stays sharp. Returns (solid, how many stayed sharp)."""
    count = {}
    for a, b, _angle, _lean in bends:
        for x in (a, b):
            count[key(x)] = count.get(key(x), 0) + 1

    def edges(shape, wanted):
        """The edges of shape that run along the wanted bends: [(edge, radius)]."""
        out = []
        for e in shape.Edges:
            if e.Curve.TypeId != "Part::GeomLine" or len(e.Vertexes) != 2:
                continue
            u, w = e.Vertexes[0].Point, e.Vertexes[1].Point
            for a, b, r in wanted:
                if ((u - a).Length < 1e-5 and (w - b).Length < 1e-5) or ((u - b).Length < 1e-5 and (w - a).Length < 1e-5):
                    out.append((e, r))
                    break
        return out

    jobs = []
    for a, b, _angle, lean in bends:
        lo, hi = 0, 1                   # the two sides of the sheet: points holds them along the normal
        inside, outside = (hi, lo) if lean > 0 else (lo, hi)
        pa, pb = points(len(jobs), a), points(len(jobs), b)
        job = [(pa[outside], pb[outside], radius + thickness)]
        if radius > 1e-4:
            job.append((pa[inside], pb[inside], radius))
        jobs.append((max(count[key(a)], count[key(b)]), job))

    def attempt(shape, wanted):
        found = edges(shape, wanted)
        if len(found) != len(wanted):
            return None
        try:
            out = _fillet(shape, found)
        except Exception as _fw_err:
            _fw_log("smloftround.py:fillet", _fw_err)
            return None
        ok = len(out.Solids) == 1 and out.isValid() and 0.5 * shape.Volume < out.Volume < 1.5 * shape.Volume
        return out.Solids[0] if ok else None

    alone = [job for n, job in jobs if n == 1]
    sharp = len(jobs) - len(alone)
    if alone:
        done = attempt(solid, [x for job in alone for x in job])
        if done is not None:
            return done, sharp
        for job in alone:
            done = attempt(solid, job)
            if done is None:
                sharp += 1
            else:
                solid = done
    return solid, sharp


def _fillet(shape, found):
    out = shape
    radii = sorted({r for _e, r in found})
    if len(radii) == 1:
        return shape.makeFillet(radii[0], [e for e, _r in found])
    # one call for each radius: the edges of the second are looked up again by their ends
    for r in radii:
        todo = []
        for e, x in found:
            if x != r:
                continue
            u, w = e.Vertexes[0].Point, e.Vertexes[1].Point
            hit = next((f for f in out.Edges if len(f.Vertexes) == 2 and f.Curve.TypeId == "Part::GeomLine"
                        and min((f.Vertexes[0].Point - u).Length + (f.Vertexes[1].Point - w).Length,
                                (f.Vertexes[0].Point - w).Length + (f.Vertexes[1].Point - u).Length) < 1e-5), None)
            if hit is None:
                raise ValueError("a bend edge is gone")
            todo.append(hit)
        out = out.makeFillet(r, todo)
    return out


# ---------------------------------------------------------------- the flat length
def bend_layer(angle, lean, low, high, radius, allowance):
    """How far along the facets' normals the layer lies that gives a bend its flat length."""
    d = allowance(angle) / (2 * math.tan(angle / 2)) - radius
    return high - d if lean > 0 else low + d


def neutral(tris, bends, low, high, radius, kfactor, allowance, offset):
    """The facets moved to the layer whose length is the sheet's flat length: {point key: point}. low and high are the
    sheet's two sides along the facets' normals; allowance(angle) is the flat length a bend takes; offset(point,
    normals, distance) moves a point off its facets.

    A bend of angle A takes the allowance BA and loses 2 R tan(A / 2) of its inside faces; laying out those faces
    moved by BA / (2 tan(A / 2)) - R gives just that."""
    middle = low + kfactor * (high - low)
    wanted = {}
    for a, b, angle, lean in bends:
        at = bend_layer(angle, lean, low, high, radius, allowance)
        for x in (a, b):
            wanted.setdefault(key(x), []).append(at)
    normals = {}
    for tri in tris:
        n = _normal(*map(tuple, tri))
        if n is not None:
            for x in tri:
                normals.setdefault(key(x), []).append(V(*n))
    moved = {}
    for tri in tris:
        for x in tri:
            k = key(x)
            if k not in moved:
                ds = wanted.get(k)
                moved[k] = offset(x, normals[k], sum(ds) / len(ds) if ds else middle) if k in normals else x
    return moved


# ---------------------------------------------------------------- Formed: the bend lines of the flat pattern
def lines(rulings, mode, value):
    """The rulings shown as bend lines of a formed sheet: a number of them, or as many as keep the sheet within the
    maximum deviation of flat facets between them."""
    inner = rulings[1:-1]
    if not inner:
        return []
    if mode == "Number of bend lines":
        n = min(max(1, int(round(value))), len(inner))
        return [inner[int(round((k + 1) * (len(inner) + 1) / (n + 1))) - 1] for k in range(n)]
    out, start = [], 0
    for i in range(1, len(rulings)):
        if i - start < 2:
            continue
        for side in (0, 1):
            a, b = rulings[start][side], rulings[i][side]
            d = b - a
            for r in rulings[start + 1:i]:
                w = r[side] - a
                off = (w - d * (w.dot(d) / d.dot(d))).Length if d.Length > 1e-9 else w.Length
                if off > value:
                    break
            else:
                continue
            out.append(rulings[i - 1])
            start = i - 1
            break
    return out
