# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which line is which after a solid without a history got several new sizes at once.

The lines of a Part workbench solid or an imported part have no name that says what made them (drawnames). When one size
changes, the place or the length of a line still tells which one it is; when several change in one rebuild neither does, and a
dimension went to a neighbour: a notch 10 wide that moved by 10 has its left side where the right one was.

What such a change leaves alone is how the lines hang together: the outline goes round the same corners in the same directions.
So the closed outlines of the view before and after are laid on each other, corner by corner. That tells every line and point,
whatever its size is now. It says nothing when a line came or went, when two outlines are alike, and in a view that shows only
a piece of the part (its lines have open ends): then place and size count, as before."""
import math

NEAR = 2e-3                     # mm: two ends are one corner
MOST = 600                      # lines of one view
ALIKE = 12                      # outlines that go round alike


def _sign(q):
    return 0 if abs(q) < NEAR else 1 if q > 0 else -1


class _Lines:
    """The closed outlines of a view's edges (prints of drawmaint)."""

    def __init__(self, edges):
        from .drawmaint import _ends, _kind, _size
        self.nodes, self.cells, self.at = [], {}, []        # at: per corner [(angle, class, edge, other corner)]
        arcs = []
        for pr in dict.fromkeys(p for p in edges if p):
            ends, kind = _ends(pr), _kind(pr)
            if kind == "Circle":
                if float(pr.split("|", 2)[1]) < 2 * math.pi * _size(pr) - 0.01:
                    arcs.append((pr, ends[0], _size(pr)))
            elif math.dist(*ends) > NEAR:
                self._join(pr, kind, self._node(ends[0]), self._node(ends[1]), 0)
        for pr, middle, radius in arcs:                     # their prints don't tell their ends: the two corners that lie on them
            on = [i for i, p in enumerate(self.nodes) if len(self.at[i]) % 2 and abs(math.dist(p, middle) - radius) < 2 * NEAR]
            if len(on) == 2:
                (ax, ay), (bx, by) = (self.nodes[i] for i in on)
                bulge = _sign(((bx - ax) * (middle[1] - ay) - (by - ay) * (middle[0] - ax)) / radius)
                self._join(pr, "Circle", *on, bulge)
        self.outer = self._box(range(len(self.nodes)))
        self.parts = self._parts()

    def _node(self, p):
        i, j = round(p[0] * 50), round(p[1] * 50)
        for a in (i - 1, i, i + 1):
            for b in (j - 1, j, j + 1):
                for n in self.cells.get((a, b), ()):
                    if math.dist(self.nodes[n], p) < NEAR:
                        return n
        self.nodes.append(tuple(p))
        self.at.append([])
        self.cells.setdefault((i, j), []).append(len(self.nodes) - 1)
        return len(self.nodes) - 1

    def _join(self, pr, kind, a, b, bulge):
        for here, there, side in ((a, b, bulge), (b, a, -bulge)):
            (x, y), (u, v) = self.nodes[here], self.nodes[there]
            dx, dy = (0.0 if abs(q) < NEAR else q for q in (u - x, v - y))
            self.at[here].append((math.atan2(dy, dx), (kind, _sign(dx), _sign(dy), side), pr, there))

    def _box(self, nodes):
        xs, ys = zip(*(self.nodes[n] for n in nodes)) if len(nodes) else ((0,), (0,))
        return min(xs), min(ys), max(xs), max(ys)

    def _parts(self):
        """[(corners, (width, height), whether it is around all that is shown)] of what hangs together and is closed."""
        out, seen = [], set()
        self.open = 0                   # what hangs together and has open ends: something in front hides a piece of it
        for hood in self.at:
            hood.sort(key=lambda q: q[:2])
        for n in range(len(self.nodes)):
            if n in seen:
                continue
            these, left = [], [n]
            seen.add(n)
            while left:
                m = left.pop()
                these.append(m)
                for _angle, _what, _pr, far in self.at[m]:
                    if far not in seen:
                        seen.add(far)
                        left.append(far)
            if all(len(self.at[m]) > 1 for m in these):
                box = self._box(these)
                out.append((these, (box[2] - box[0], box[3] - box[1]), all(abs(a - b) < NEAR for a, b in zip(box, self.outer))))
            else:
                self.open += 1
        return out

    def looks(self, n):
        return [q[1] for q in self.at[n]]


def _lay(was, now, start, there):
    """({corner: corner now}, {line: line now}) with the corner start laid on there, None when they don't go round alike."""
    corners, lines, left = {start: there}, {}, [start]
    while left:
        n = left.pop()
        m = corners[n]
        if was.looks(n) != now.looks(m):
            return None
        for (_a, _w, pr, far), (_b, _v, new, end) in zip(was.at[n], now.at[m]):
            if lines.setdefault(pr, new) != new or corners.get(far, end) != end:
                return None
            if far not in corners:
                corners[far] = end
                left.append(far)
    if len(set(corners.values())) < len(corners) or len(set(lines.values())) < len(lines):
        return None
    return corners, lines


def _turned(was, now):
    """The corners are those of the same outline, turned round by a quarter, a half or three quarters: a side is somewhere else then
    than where its direction says."""
    def about_middle(corners):
        (left, right), (low, high) = ((min(c), max(c)) for c in zip(*corners))
        return [(x - (left + right) / 2, y - (low + high) / 2) for x, y in corners]
    old, new = about_middle(was), about_middle(now)
    like = lambda turn: all(any(math.dist(turn(*p), q) < 4 * NEAR for q in new) for p in old)
    return not like(lambda x, y: (x, y)) and any(like(t) for t in (lambda x, y: (-y, x), lambda x, y: (-x, -y), lambda x, y: (y, -x)))


def _pairs(was, now):
    """[(corners now, what _lay gives)] of each outline whose own one now can be told. Of several that go round alike (a plate and a
    block, both rectangles) those that kept their size are told by it, when no other had it. Then the one that is around all."""
    kinds, out = {}, []
    for side, lines in enumerate((was, now)):
        for part in lines.parts:
            kinds.setdefault(str(sorted(lines.looks(n) for n in part[0])), ([], []))[side].append(part)
    for olds, news in kinds.values():
        if not olds or not news or max(len(olds), len(news)) > ALIKE:
            continue
        ways = {(i, j): [way for way in (_lay(was, now, old[0][0], m) for m in new[0]) if way]
                for i, old in enumerate(olds) for j, new in enumerate(news)}
        left, free, told = list(range(len(olds))), list(range(len(news))), []

        def pair(i, j):
            left.remove(i)
            free.remove(j)
            told.append((i, j))
        for i in list(left):
            fits = [j for j in range(len(news)) if ways[i, j] and _same_size(olds[i], news[j])]
            if len(fits) == 1 and fits[0] in free and sum(_same_size(olds[i], old) for old in olds) == 1 \
                    and not _elsewhere(was, now, olds, news, i, fits[0]):
                pair(i, fits[0])
        if len(news) < len(olds):       # one is gone, and what is left over can be another one: a block that hides the plate
            left = []
        around = [i for i in left if olds[i][2]], [j for j in free if news[j][2]]
        if len(around[0]) == len(around[1]) == 1:
            pair(around[0][0], around[1][0])
        if len(left) == len(free) == 1:
            pair(left[0], free[0])
        out += [(news[j][0], ways[i, j][0]) for i, j in told if len(ways[i, j]) == 1]
    return out


def _elsewhere(was, now, olds, news, i, j):
    """Outline j now has the size that i had, but it lies where another one was, and another one where i was: two pockets that
    got new sizes, one of them the size that the other had. Nothing tells that from two that changed places."""
    lies = lambda one, other: all(one[k] < other[k + 2] - NEAR and other[k] < one[k + 2] - NEAR for k in (0, 1))
    old, new = [was._box(part[0]) for part in olds], [now._box(part[0]) for part in news]
    here = [n for n in range(len(olds)) if n != i and not olds[n][2] and lies(old[n], new[j])]
    there = [n for n in range(len(news)) if n != j and not news[n][2] and lies(new[n], old[i])]
    return bool(here and there) and not lies(old[i], new[j])


def _same_size(one, other):
    return all(abs(a - b) < 2 * NEAR for a, b in zip(one[1], other[1]))


def _same_lines(before, after):
    """{print of a line or point before: its print now}"""
    if max(len(before.edges), len(after.edges)) > MOST:
        return {}
    was, now = _Lines(before.edges), _Lines(after.edges)
    out = {}
    if was.open != now.open:            # something came in front, or went: the outline that is whole now can be its own
        return out
    for others, (corners, lines) in _pairs(was, now):
        if _turned([was.nodes[n] for n in corners], [now.nodes[n] for n in others]):
            continue
        out.update(lines)
        points = {k: [p for p in those if p] for k, those in (("was", before.points), ("now", after.points))}
        for n, m in corners.items():
            a, b = (next((p for p in points[k] if math.dist(_at(p), node) < NEAR), None)
                    for k, node in (("was", was.nodes[n]), ("now", now.nodes[m])))
            if a and b:
                out[a] = b
    return out


def _at(point):
    return tuple(float(x) for x in point.split("|")[1:])


def now_at(rec, pr):
    """The print now of the line or point that had print pr before the view's last change (rec: drawmaint._looked), None when
    the outlines don't tell."""
    if rec["prev"] is None or rec["prev"] == rec["cur"]:
        return None
    if rec.get("laid", (None,))[0] is not rec["cur"]:
        rec["laid"] = rec["cur"], _same_lines(rec["prev"], rec["cur"])
    return rec["laid"][1].get(pr)
