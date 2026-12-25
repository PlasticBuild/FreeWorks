# SPDX-License-Identifier: LGPL-2.1-or-later
"""A side with a rounded corner does not turn round while something is dragged.

A line that ends tangent on an arc keeps its direction along the arc: where the line passes through zero length, the solver can only
go on with the arc on its other side, twice its radius away. Dragged past the other end of such a side, the shape stood still for a
moment and then jumped.

Here a side gets no shorter than a few pixels. The shape waits there, still follows the pointer in the other direction, and goes on when
the pointer comes back. How much a side shrinks with the pointer is learned from the moves themselves.

The same for the radius of such an arc while a whole line or arc is dragged: a slot's side dragged over its other side took the
radius to zero, where FreeCAD finds no shape. The slot flickered and was back where it had been when the button went up.

Off: Mod/Sketcher/General FwDragKeepsSide = false."""
import math
import time

import FreeCAD as App
from PySide import QtCore

SHORTEST = 2.5          # pixels: a side gets no shorter (invalid.py takes a drop with less than 1 for invalid)
MOST = 40               # solves for one move of the mouse,
LONGEST = 8.0           # pixels: the longest step (with longer ones FreeCAD finds another shape, or none)
TIME = 0.08             # and seconds: the rest follows when there is no newer move


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool("FwDragKeepsSide", True)


def sides(sketch, geo):
    """(the lines that end tangent on an arc, those arcs), among what relations tie to the dragged curve."""
    geometry, constraints = sketch.Geometry, sketch.Constraints
    ties, tangent, rounds = {}, set(), set()
    for c in constraints:
        ids = [g for g in (c.First, c.Second, c.Third) if 0 <= g < len(geometry)]
        for g in ids:
            ties.setdefault(g, set()).update(ids)
        if c.Type == "Tangent" and len(ids) == 2 and int(c.FirstPos) in (1, 2) and int(c.SecondPos) in (1, 2):
            kinds = [geometry[g].TypeId for g in ids]
            if sorted(kinds) == ["Part::GeomArcOfCircle", "Part::GeomLineSegment"]:
                tangent.add(ids[kinds.index("Part::GeomLineSegment")])
                rounds.add(ids[kinds.index("Part::GeomArcOfCircle")])
    if not tangent:
        return [], []
    seen, todo = set(), [geo]
    while todo:
        g = todo.pop()
        if g not in seen:
            seen.add(g)
            todo.extend(ties.get(g, ()))
    return sorted(tangent & seen), sorted(rounds & seen)


def _pixel(place):
    return QtCore.QPointF(place.toPoint())


class Limit:
    """The sides of one drag. active: there is something to watch."""

    def __init__(self, session):
        self.s = session
        self.active = False
        self.held = None            # where FreeCAD believes the pointer to be, while that is not where it is
        self.at = None              # the pointer's place at the last move that was handed on, in whole pixels
        self.late = False           # the shape is still on its way to the pointer
        self.to = None              # where that way goes,
        self.been = set()           # and the places it has been to on it
        self.before = None          # and at the one before it, while what it did is not looked at
        if not on():
            return
        lines, rounds = sides(session.sketch, session.geo)
        if session.pos is not None or session.geo in rounds:
            rounds = []             # (a point goes round an arc's center often enough: its radius may do what it likes;
            #                         a dragged arc goes through the pointer, on whichever side of its center that is)
        if not lines:
            return
        self.node = points(session.view)
        if self.node is None:
            return
        ends = vertices(session.sketch, lines + rounds + [session.geo])
        self.ends = [(ends[g][1], ends[g][2]) for g in lines if {1, 2} <= set(ends.get(g, ()))]
        self.ends += [(ends[g][3], ends[g][1]) for g in rounds if {1, 3} <= set(ends.get(g, ()))]
        self.own = ends.get(session.geo, {}).get(1)                 # a point of the dragged curve,
        self.goes = [(0.0, 0.0)] * 2                # and how it goes with the pointer
        self.way = [None] * len(self.ends)          # the direction each side has
        self.gain = [(0.0, 0.0)] * len(self.ends)   # how its length changes with the pointer, pixel for pixel
        x, y = session.event_pixel(session.start)
        self.px = session.pixel_size(x, y)
        self.active = bool(self.ends) and self.px > 0
        if self.active:
            self.long, self.stands = self.lengths(), self.spot()
            line = ends.get(session.geo, {})
            self.line = (line[1], line[2]) if session.pos is None and session.geo in lines and {1, 2} <= set(line) else None

    def lengths(self):
        """Each side's length in pixels, negative once it has turned round."""
        out = []
        for i, (a, b) in enumerate(self.ends):
            p, q = self.node.point[a].getValue(), self.node.point[b].getValue()
            d = (q[0] - p[0], q[1] - p[1])
            size = (d[0] ** 2 + d[1] ** 2) ** 0.5
            old = self.way[i]
            turned = old is not None and old[0] * d[0] + old[1] * d[1] < 0
            if size > self.px and not turned:
                self.way[i] = (d[0] / size, d[1] / size)
            out.append((-size if turned else size) / self.px)
        return out

    def begin(self, at):
        """After the first moves of a drag: from here on the sides are followed."""
        self.at = _pixel(at)
        self.long, self.stands = self.lengths(), self.spot()

    def spot(self):
        """Where the dragged curve's point stands, in pixels."""
        return tuple(c / self.px for c in self.node.point[self.own].getValue()[:2]) if self.own is not None else (0.0, 0.0)

    def learn(self, step):
        """What the step did, for the next ones. False: it should have moved something and did not (no solution was found)."""
        now, spot, d2 = self.lengths(), self.spot(), step.x() ** 2 + step.y() ** 2
        if d2 > 0.04:
            was = list(zip(self.gain + self.goes, self.long + list(self.stands), now + list(spot)))
            if all(abs(b - a) < 0.001 for _g, a, b in was) and any(abs(g[0] * step.x() + g[1] * step.y()) > 0.2 for g, _a, _b in was):
                return False
            new = []
            for (gx, gy), a, b in was:
                miss = (b - a - gx * step.x() - gy * step.y()) / d2
                new.append((gx + miss * step.x(), gy + miss * step.y()))
            self.gain, self.goes = new[:-2], new[-2:]
        self.long, self.stands = now, spot
        return True

    def near(self, to):
        way = to - self.at
        far = (way.x() ** 2 + way.y() ** 2) ** 0.5
        return any(0 < size < SHORTEST + 2 + 2 * far for size in self.long)

    def allowed(self, step):
        """step, without the part of it that makes a side too short."""
        x, y = step.x(), step.y()
        for _ in range(2):
            for size, (gx, gy) in zip(self.long, self.gain):
                g2 = gx * gx + gy * gy
                if size <= 0 or g2 < 0.01:
                    continue
                short = SHORTEST - (size + gx * x + gy * y)
                if short > 0 and gx * x + gy * y < 0:
                    short = min(short, -(gx * x + gy * y))
                    x, y = x + gx * short / g2, y + gy * short / g2
        return QtCore.QPointF(x, y)

    def reach(self, way):
        """How far one step may go: half of what the shortest side that shrinks this way has left."""
        room = [size / 2 for size, (gx, gy) in zip(self.long, self.gain) if size > 0 and gx * way.x() + gy * way.y() < 0.01]
        return max(1.0, min(room + [LONGEST]))

    def whole(self, step):
        """step in whole pixels, as FreeCAD takes a place, without a side too short by that. None: no way on."""
        best = None
        for x in (math.floor(step.x()), math.ceil(step.x())):
            for y in (math.floor(step.y()), math.ceil(step.y())):
                off = (x - step.x()) ** 2 + (y - step.y()) ** 2
                if (x or y) and x * step.x() + y * step.y() > 0 and (best is None or off < best[0]) and all(
                        size <= 0 or size + gx * x + gy * y > min(SHORTEST - 0.7, size - 0.05)
                        for size, (gx, gy) in zip(self.long, self.gain)):
                    best = (off, x, y)
        return QtCore.QPointF(best[1], best[2]) if best is not None else None

    def lost(self, old):
        """A side turned round with the last step, or a whole curve's drag made one too short for a drop."""
        least = SHORTEST - 1 if self.s.pos is None else 0
        return any(a > 0 >= b or a > b < least for a, b in zip(old, self.long))

    def go(self, to, send, time_left=TIME):
        """Hands the move to the place `to` on, in steps that no side passes zero with. True when it was handed on."""
        if self.at is None:
            return False
        to, until = _pixel(to), time.perf_counter() + time_left
        self.late = False
        if self.held is None and not self.near(to):
            return False
        if to != self.to:
            self.to, self.been = to, {(self.at.x(), self.at.y())}
        for _ in range(MOST):
            left = self.allowed(to - self.at)       # (all of the way that is free: sideways it goes as far as the pointer)
            far = (left.x() ** 2 + left.y() ** 2) ** 0.5
            if far < 0.05:
                break
            step = self.whole(self.allowed(left * min(1.0, self.reach(left) / far)))
            if step is None:
                break
            place = self.at + step
            if (place.x(), place.y()) in self.been:
                break       # beside a slanted side it would go to and fro between the same pixels, on and on: it stands here
            self.been.add((place.x(), place.y()))
            send(place)
            old = self.long
            if not self.learn(step):
                send(self.at)       # no shape was found for that place: it stands at the last one that has a shape
                break
            if self.lost(old):
                send(self.at)       # a side turned round all the same: back, and on in smaller steps
                self.long, self.stands = self.lengths(), self.spot()
                if self.lost(old):
                    self.at = place         # (it stays so)
                continue
            self.at = place
            if time.perf_counter() > until:
                self.late = self.at != to
                break
        else:
            self.late = self.at != to       # (a flick beside a short side: many small steps, the rest follows as well)
        if self.at != to and not self.late and self.line is not None and self.far(to) < self.far(self.at):
            self.leap(to, send)
        self.held = QtCore.QPointF(self.at) if self.at != to else None
        return True

    def back(self, to):
        """No shape was found for the last move: the drag stands at `to`, the one before it."""
        self.at, self.before = _pixel(to), None
        self.long, self.stands = self.lengths(), self.spot()

    def leap(self, to, send):
        """No way on in steps, with a whole line whose pointer comes back: the pointer's own place, when the shape there is a sound
        one. (Where the shape as a whole was pushed along, what was learned of its sides no longer holds, and it stayed there.)"""
        old = self.long
        send(to)
        now = self.lengths()
        if min(now) >= SHORTEST - 1 and not self.lost(old) and self.under(to):
            self.at, self.long, self.stands = to, now, self.spot()
            self.gain, self.goes = [(0.0, 0.0)] * len(self.ends), [(0.0, 0.0)] * 2
        else:
            send(self.at)
            self.long, self.stands = self.lengths(), self.spot()

    def far(self, place):
        """How far that place of the pointer is from where the drag began."""
        way = place - QtCore.QPointF(self.s.quarter.mapFromGlobal(self.s.start))
        return (way.x() ** 2 + way.y() ** 2) ** 0.5

    def under(self, place):
        """The dragged line lies under that place of the pointer. (Without a shape for it FreeCAD shows an older one.)"""
        s = self.s
        p = s.plane_point(*s.event_pixel(s.quarter.mapToGlobal(place.toPoint())))
        a, b = (self.node.point[i].getValue() for i in self.line)
        x, y = b[0] - a[0], b[1] - a[1]
        size = (x * x + y * y) ** 0.5
        return p is not None and size > 0 and abs((p[0] - a[0]) * y - (p[1] - a[1]) * x) / size < 3 * self.px

    def passed(self, to):
        """The move to `to` was handed on whole: what it did shows at the next one."""
        self.at, self.before = _pixel(to), self.at

    def catch_up(self):
        """The shape as the last whole move left it."""
        if self.at is not None and self.before is not None:
            self.learn(self.at - self.before)
            self.before = None


def points(view):
    """The node with the places of the open sketch's points, in the order of FreeCAD's vertex numbers."""
    from pivy import coin
    search = coin.SoSearchAction()
    search.setName(coin.SbName("PointsCoordinate0"))
    search.setInterest(coin.SoSearchAction.FIRST)
    search.setSearchingAll(True)
    search.apply(view.getSceneGraph())
    path = search.getPath()
    return path.getTail() if path is not None else None


def vertices(sketch, curves):
    """{curve: {1: its start's number in the node, 2: its end's, 3: its center's}}."""
    want, out = set(curves), {}
    for i in range(3 * sketch.GeometryCount + 1):
        try:
            geo, pos = sketch.getGeoVertexIndex(i)
        except Exception:
            break
        if geo in want:
            out.setdefault(geo, {})[int(pos)] = i
    return out
