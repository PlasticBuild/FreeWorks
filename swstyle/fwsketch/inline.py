# SPDX-License-Identifier: LGPL-2.1-or-later
"""The pieces of a split line stay exactly in line.

FreeCAD joins the edges of two pieces again (Refine) only while their directions are the same to 1e-12. The solver stops
earlier: after some size changes the pieces were 1e-11 mm out of line, the model got two edges where it had one, and a
later sketch on that edge lost it. The point between them is set exactly on the line through the outer ends, which moves
it far less than the solver allows."""

NEAR = 1e-7         # mm: more is not the solver's rounding, and stays as it is
ANGLE = 1e-13       # below FreeCAD's 1e-12


def _joints(sketch, geometry):
    """(line, end, line, end) for each two lines that go on in each other, by Tangent at their ends."""
    found = []
    for c in sketch.Constraints:
        if c.Type == "Tangent" and c.FirstPos in (1, 2) and c.SecondPos in (1, 2) and min(c.First, c.Second) >= 0 \
                and all(type(geometry[g]).__name__ == "LineSegment" for g in (c.First, c.Second)):
            found.append((c.First, c.FirstPos, c.Second, c.SecondPos))
    return found


def _end(line, pos):
    return line.StartPoint if pos == 1 else line.EndPoint


def _place(geometry, joint):
    """Where the point between the two pieces belongs, how far it is from there, and the angle between them there."""
    a, a_end, b, b_end = joint
    first, last, here = _end(geometry[a], 3 - a_end), _end(geometry[b], 3 - b_end), _end(geometry[a], a_end)
    along = last - first
    if along.Length < NEAR:
        return None
    along.normalize()
    there = first + along * (here - first).dot(along)
    off = (here - there).Length
    short = min((here - first).Length, (last - here).Length)
    return (there, off, off / short) if short > NEAR else None


def straighten(sketch):
    """True when a point between two pieces was moved."""
    if not any(c.Type == "Tangent" and c.SecondPos in (1, 2) for c in sketch.Constraints):
        return False
    from .. import geomkeep
    geometry = geomkeep.read(sketch)
    joints = [j for j in _joints(sketch, geometry)
              if _place(geometry, j) and _place(geometry, j)[1] < NEAR and (_end(geometry[j[0]], j[1]) - _end(geometry[j[2]], j[3])).Length < NEAR]
    if not any(_place(geometry, j)[2] > ANGLE for j in joints):
        return False
    for _round in range(30):        # a line in more than two pieces: each joint moves the next one a little
        worst = 0.0
        for joint in joints:
            place = _place(geometry, joint)
            if place is None or place[1] > NEAR:
                return False
            worst = max(worst, place[2])
            for g, pos in (joint[:2], joint[2:]):
                setattr(geometry[g], "StartPoint" if pos == 1 else "EndPoint", place[0])
        if worst < ANGLE:
            break
    was = geomkeep.read(sketch)
    sketch.Geometry = geometry
    if sketch.solve() == 0:
        return True
    sketch.Geometry = was
    sketch.solve()
    return False
