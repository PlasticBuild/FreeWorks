# SPDX-License-Identifier: LGPL-2.1-or-later
"""The walls of a part for Thickness Analysis: the biggest ball that touches a face and stays inside the part, at points
spread over the face, each with the area it stands for.

A ball that is held between two opposite sides measures a wall. One that is only stopped by a side next to the face says
how near the corner is, or on a rounded edge how big the round is: such a point has the wall beside it, on its own face
or, as on the edge of a sheet, on the next one."""
import math

import FreeCAD as App
import Part

from . import wallthick

FAR = App.Vector(1e9, 1e9, 1e9)
AROUND = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1))
OPPOSITE = -0.7         # the ball touches two sides that look away from each other by over 135 degrees


class Ball:
    """The balls inside one solid that touch one of its faces."""

    def __init__(self, solid, face, tick=None):
        self.solid, self.face, self.tick = solid, face, tick
        self.skin = wallthick._skin(solid)
        self.rows = self.skin.every(tick)
        box = self.skin.box
        self.widest = min(box.XLength, box.YLength, box.ZLength) / 2.0
        self.near = 1e-7 * max(1.0, self.skin.size)
        self.way, self.guess = None, self.widest
        self.edges = Part.Compound(face.Edges)
        self.margin = 1e-4 * max(1.0, face.BoundBox.DiagonalLength)

    def _inward(self, p, n):
        """-1.0 or 1.0 times the normal looks into the solid (a face has it on one side only)."""
        if self.way is None:
            for much in (1e-3, 1e-4, 1e-5):
                step = much * max(1.0, self.skin.size)
                sides = [w for w in (-1.0, 1.0) if self.solid.isInside(p + n * (w * step), self.near, False)]
                if len(sides) == 1:
                    self.way = sides[0]
                    break
            else:
                return -1.0
        return self.way

    def _home(self, u, v):
        """(u, v) in the face's own range, on a face that goes round."""
        surf = self.face.Surface
        u0, u1, v0, v1 = self.face.ParameterRange
        if surf.isUPeriodic():
            u = u0 + (u - u0) % surf.UPeriod()
        if surf.isVPeriodic():
            v = v0 + (v - v0) % surf.VPeriod()
        return u, v

    def _nearest(self, c, r):
        """(how far the solid's skin is from c, the places on it), or (r, []) where it is no nearer than r."""
        rows = self.skin.near(c, r, self.rows)
        if not rows:
            return r, []
        far, pairs = self.skin.shape(rows).distToShape(Part.Vertex(c))[:2]
        return far, [a for a, _b in pairs]

    def at(self, u, v):
        """(diameter, held between opposite sides, where it touches the other side or None) at (u, v), or None on an
        edge and off the face."""
        u, v = self._home(u, v)
        if not self.face.isPartOfDomain(u, v):
            return None
        p, n = self.face.valueAt(u, v), self.face.normalAt(u, v)
        if n.Length < 0.5 or self.edges.distToShape(Part.Vertex(p))[0] < self.margin:
            return None
        way = n * self._inward(p, n)
        got = self._grown(p, way, min(self.widest, self.guess))
        if got[1] is None and self.guess < self.widest:         # it fits: a wider one could too
            got = self._grown(p, way, self.widest)
        r, other = got
        self.guess = max(1.3 * r, 1e-3 * self.widest)           # the wall at the next point is about as thick: fewer faces to look at
        if other is None:
            return 2.0 * r, True, None
        c = p + way * r
        return 2.0 * r, (other - c).dot(p - c) <= OPPOSITE * r * r, other

    def _grown(self, p, way, r):
        """(radius, where it touches another side or None) of the biggest ball at p, r at most."""
        other = None
        for _k in range(40):
            if self.tick is not None:
                self.tick()
            c = p + way * r
            far, spots = self._nearest(c, r)
            if far >= r - self.near:
                break
            q = min(spots, key=lambda a: (a - c).dot(p - c))
            across = way.dot(q - p)
            if across <= 1e-12:
                break
            smaller = (q - p).Length ** 2 / (2.0 * across)
            if smaller >= r - self.near:
                break
            r, other = smaller, q
        return r, other


def points(face, much):
    """[(u, v, area)] spread evenly over the face, about much of them, however little of its own range it fills (a
    narrow rim). Not in rows: a groove that runs along a row would count for the whole width between two."""
    u0, u1, v0, v1 = face.ParameterRange
    out, a, b = [], 0.5, 0.5
    for _k in range(60 * much):
        a, b = (a + 0.7548776662466927) % 1.0, (b + 0.5698402909980532) % 1.0
        u, v = u0 + (u1 - u0) * a, v0 + (v1 - v0) * b
        if face.isPartOfDomain(u, v):
            out.append((u, v))
            if len(out) >= much:
                break
    if len(out) < 4:
        at, three = face.tessellate(0.1)
        out += [face.Surface.parameter((at[i] + at[j] + at[k]) / 3.0) for i, j, k in three[:much]]
    sizes = []
    for u, v in out:
        try:
            a, b = face.derivative1At(u, v)
            sizes.append(a.cross(b).Length)
        except Exception:
            sizes.append(1.0)
    whole = sum(sizes) or 1.0
    return [(u, v, face.Area * s / whole) for (u, v), s in zip(out, sizes)]


class Face:
    """What was measured on one face. spots: [(thickness, area)]; least, most: its thinnest and thickest wall; walls:
    [(point, thickness)] where a wall was measured."""

    def __init__(self, solid, face, much, tick=None):
        self.ball = ball = Ball(solid, face, tick)
        self.step = 1.0 / math.sqrt(much)
        found = []
        for u, v, area in points(face, much):
            got = ball.at(u, v)
            if got is not None:
                found.append((got[0], u, v, area, got[1]))
        whole = sum(row[3] for row in found)
        self.found = found
        self.areas = [row[3] * face.Area / whole for row in found]
        self.held = [row[:3] for row in found if row[4]]
        self.walls = [(face.valueAt(u, v), t) for t, u, v in self.held]
        self.spots, self.least, self.most = [], None, None

    def fill(self, walls=None):
        """The thickness at every point, one near a corner from the nearest of walls (the solid's, where this face has none
        of its own). None: as measured, down to nothing at the corners."""
        if walls is None:
            sizes = [row[0] for row in self.found]
        else:
            sizes, near = [], self.walls or list(walls)
            if not near:                # no two opposite sides anywhere, as in a cone: the biggest ball under the face
                u0, u1, v0, v1 = self.ball.face.ParameterRange
                middle = (u0 + u1) / 2.0, (v0 + v1) / 2.0
                got = self.ball.at(*middle)
                t, u, v = max([row[:3] for row in self.found] + ([(got[0],) + middle] if got is not None else []))
                near = [(self.ball.face.valueAt(u, v), self._climb(t, u, v, lambda new, old: new[0] > old + 1e-6, 1e-5)[0])]
            for t, u, v, _area, held in self.found:
                if not held:            # the wall there is no thinner than the ball that fits
                    p = self.ball.face.valueAt(u, v)
                    t = min(((q - p).Length, much) for q, much in near + [(FAR, t)] if much >= t * 0.999)[1]
                sizes.append(t)
        self.spots = list(zip(sizes, self.areas))
        self.least, self.most = min(sizes), max(sizes)

    def _climb(self, t, u, v, better, fine=1e-3):
        """From (u, v) in smaller and smaller steps to where no ball beside it is better."""
        u0, u1, v0, v1 = self.ball.face.ParameterRange
        du, dv = (u1 - u0) * self.step / 2.0, (v1 - v0) * self.step / 2.0
        most = 2.0 * self.ball.widest - 1e-6
        for _k in range(80):
            if t >= most and better((most + 1.0, True), t):     # as wide as the part: no ball is bigger
                break
            for a, b in [(u + du * i, v + dv * j) for i, j in AROUND]:
                got = self.ball.at(a, b)
                if got is not None and better(got, t):
                    t, u, v = got[0], a, b
                    break
            else:
                du, dv = du / 2.0, dv / 2.0
                if du < (u1 - u0) * fine:
                    break
        return t, u, v

    def look(self, thinner=True):
        """The thinnest (thickest) wall between the points."""
        if not self.held or max(self.held)[0] - min(self.held)[0] < 1e-3 * max(self.held)[0]:
            return
        if thinner:
            t = self._climb(*min(self.held), lambda new, old: new[1] and new[0] < old - 1e-6)[0]
            self.least = min(self.least, t)
        else:
            t = self._climb(*max(self.held), lambda new, old: new[1] and new[0] > old + 1e-6)[0]
            self.most = max(self.most, t)


class Tips:
    """The walls under the sharp edges and points that go into one solid: the bottom of a V groove, the tip of a drilled
    hole. The points spread over the faces beside them miss those: there a ball leans against the next side."""

    def __init__(self, faces, much):
        self.faces, self.much = faces, much
        self.ball = faces[0].ball

    def _in(self, face, u, v):
        """The face's normal at (u, v), into the solid, or None."""
        n = face.ball.face.normalAt(u, v)
        return n * face.ball._inward(face.ball.face.valueAt(u, v), n) if n.Length > 0.5 else None

    def _open(self, p, way):
        """Nothing is in the way of a small ball at p: the edge or point goes into the part."""
        r = 1e-3 * self.ball.widest
        return self.ball._nearest(p + way * r, r)[0] >= r * (1.0 - 1e-3)

    def _wall(self, p, ways, most):
        """(thickness, where it ends) at p, where faces meet whose normals are ways; None when it is not under most."""
        way = sum(ways, App.Vector())
        if way.Length < 0.05:
            return None
        way.normalize()
        if min(way.dot(a) for a in ways) > 0.99 or not self._open(p, way):
            return None
        r, other = self.ball._grown(p, way, min(self.ball.widest, most))        # (straight at the other side it is thinner)
        if other is None:
            return None
        for _k in range(12):
            to = self._toward(other - p, ways)
            if to is None or not self._open(p, to):
                break
            less, there = self.ball._grown(p, to, r)
            if there is None or less > r * (1.0 - 1e-5):
                break
            r, other, way = less, there, to
        if 2.0 * r >= most or (other - p - way * r).dot(way) < -OPPOSITE * r:
            return None
        return 2.0 * r, other

    def _toward(self, to, ways):
        """The way to the other side, where a ball at the edge may go: square to the edge, between its two faces."""
        if len(ways) == 2:
            a, b = ways
            along = a.cross(b)
            if along.Length < 1e-6:
                return None
            along.normalize()
            to = to - along * to.dot(along)
            if a.cross(to).dot(along) <= 0.0:
                to = a
            elif to.cross(b).dot(along) <= 0.0:
                to = b
        return to / to.Length if to.Length > 1e-9 else None

    def _keep(self, got, beside):
        """The faces beside it, and the one it ends on, are that thin there."""
        t, other = got
        spot, near = Part.Vertex(other), self.ball.margin
        ends = [f for f in self.faces if f.ball.face.BoundBox.isInside(other) and f.ball.face.distToShape(spot)[0] < near]
        for f in list(beside) + ends:
            f.least = min(f.least, t)

    def edges(self):
        """An edge between two faces: the thinnest place along it."""
        there = {}
        for f in self.faces:
            for e in f.ball.face.Edges:
                if not e.Degenerated:
                    there.setdefault(e.hashCode(), []).append((e, f))
        for rows in there.values():
            edge = rows[0][0]
            two = [f for e, f in rows if e.isSame(edge)]
            if len(two) != 2 or two[0] is two[1]:
                continue
            first, last = edge.ParameterRange
            most = max(f.least for f in two)

            def at(x):
                p = edge.valueAt(first + (last - first) * x)
                ways = [self._in(f, *f.ball.face.Surface.parameter(p)) for f in two]
                return None if None in ways else self._wall(p, ways, most)
            n = int(math.sqrt(self.much)) + 1
            if at(0.5) is None and at(0.25) is None and at(0.8) is None:
                continue
            found = [(got[0], x, got) for x, got in ((x, at(x)) for x in [(i + 0.5) / n for i in range(n)]) if got is not None]
            if not found:
                continue
            best = min(found, key=lambda row: row[0])
            if len(found) < n or max(found, key=lambda row: row[0])[0] - best[0] > 1e-4 * best[0]:
                step = 0.5 / n
                while step > 1e-4:
                    for x in (best[1] - step, best[1] + step):
                        got = at(x) if 0.0 < x < 1.0 else None
                        if got is not None and got[0] < best[0] - 1e-6:
                            best = got[0], x, got
                            break
                    else:
                        step /= 2.0
            self._keep(best[2], two)

    def points(self):
        """A point where faces meet: the tip of a cone or of a pyramid."""
        there = {}
        for f in self.faces:
            for v in f.ball.face.Vertexes:
                rows = there.setdefault(v.hashCode(), [])
                if not any(g is f and w.isSame(v) for w, g in rows):
                    rows.append((v, f))
        for rows in there.values():
            p, ways, beside = rows[0][0].Point, [], []
            for v, f in rows:
                if not v.isSame(rows[0][0]):
                    continue
                face = f.ball.face
                u0, u1, v0, v1 = face.ParameterRange
                if any(e.Degenerated and e.Vertexes and e.Vertexes[0].isSame(v) for e in face.Edges):
                    end = min((v0, v1), key=lambda q: (face.valueAt(u0, q) - p).Length)
                    around = [self._in(f, u0 + (u1 - u0) * (i + 0.5) / 8.0, end + (v0 + v1 - 2.0 * end) * 1e-3) for i in range(8)]
                else:
                    around = [self._in(f, *face.Surface.parameter(p))]
                ways += [n for n in around if n is not None]
                beside.append(f)
            if len(ways) > 2:
                got = self._wall(p, ways, max(f.least for f in beside))
                if got is not None:
                    self._keep(got, beside)


def measure(shape, much, corners_zero=False, progress=None):
    """[Face or None] for the faces of shape, in their order, each measured at about much points."""
    tick = progress.tick if progress else None
    out, solids = [], {}
    for face, solid in wallthick.pairs(shape):
        try:
            got = Face(solid, face, much, tick)
        except Exception as err:            # (a face FreeCAD can't measure stays gray, as one without a wall)
            App.Console.PrintLog("FreeCAD wallspread: %s\n" % err)
            got = None
        out.append(got if got is not None and got.found else None)
        if out[-1] is not None:
            solids.setdefault(id(solid), []).append(got)
        if progress:
            progress.done()
    for faces in solids.values():
        walls = None if corners_zero else [row for f in faces for row in f.walls]
        for f in faces:
            f.fill(walls)
        if not corners_zero:
            tips = Tips(faces, much)
            for look in (tips.edges, tips.points):
                try:
                    look()
                except Exception as err:
                    App.Console.PrintLog("FreeCAD wallspread: %s\n" % err)
    there = [f for f in out if f is not None]
    if there and not corners_zero:
        low = min(f.least for f in there)
        for f in there:
            if f.least <= 1.3 * low:
                f.look()
        max(there, key=lambda f: f.most).look(False)
    return out
