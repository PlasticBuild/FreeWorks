# SPDX-License-Identifier: LGPL-2.1-or-later
"""Full Round Fillet between two flat side faces that lean, over a center face that is part of a cylinder standing the same
way (the rounded end of a tapered slot). The round touches all three; the two corners between them are filled in a slot and
taken off a wall. filletkinds.full_round does the flat center face, fullroundrun the runs of an even width."""
import math

import FreeCAD as App
import Part

V = App.Vector
TOL = 1e-6


def rounds(line1, line2, circle, touch):
    """[(center, radius, contact), ...] of the rounds in the plane of the section, the one that touches nearest first. line: (point, direction) of a side; circle: (center, radius)
    of the center face; touch: a point of the center face between the sides, near which the round has to touch it."""
    (p1, d1), (p2, d2) = line1, line2
    c0, r0 = circle
    found = []

    def add(center, r, way):
        if r <= 1e-4 or way > 0 and r >= r0 or (center - c0).Length < 1e-9:
            return
        contact = c0 + (center - c0).normalize() * r0
        off = (contact - touch).Length
        if off < r:
            found.append((off, len(found), center, r, contact))
    if abs(d1.x * d2.y - d1.y * d2.x) < 1e-7:   # parallel sides: half the width is the radius, the center is on the middle line
        across = V(-d1.y, d1.x, 0)
        across = across * across.dot(p2 - p1)
        middle, r = p1 + across * 0.5, 0.5 * across.Length
        b = (middle - c0).dot(d1)
        for way in (1.0, -1.0):                 # inside the cylinder, or outside of it
            disc = b * b - (middle - c0).dot(middle - c0) + (r0 - way * r) ** 2
            for k in (1.0, -1.0) if disc >= 0 else ():
                add(middle + d1 * (k * math.sqrt(disc) - b), r, way)
        return [row[2:] for row in sorted(found, key=lambda row: (round(row[0], 6), row[1]))]
    for n1 in (V(-d1.y, d1.x, 0), V(d1.y, -d1.x, 0)):
        for n2 in (V(-d2.y, d2.x, 0), V(d2.y, -d2.x, 0)):
            # the center is q + r w for every radius r: r away from both lines
            det = n1.x * n2.y - n1.y * n2.x
            a1, a2 = n1.dot(p1), n2.dot(p2)

            def solve(b1, b2, det=det, n1=n1, n2=n2):
                return V((b1 * n2.y - b2 * n1.y) / det, (n1.x * b2 - n2.x * b1) / det, 0)
            q, w = solve(a1, a2), solve(1.0, 1.0)
            for way in (1.0, -1.0):             # inside the cylinder, or outside of it
                # |q + r w - c0| = r0 - way r
                a = w.dot(w) - 1.0
                b = 2.0 * ((q - c0).dot(w) + way * r0)
                c = (q - c0).dot(q - c0) - r0 * r0
                if abs(a) < 1e-12:
                    roots = [-c / b] if abs(b) > 1e-12 else []
                else:
                    disc = b * b - 4.0 * a * c
                    roots = [(-b + k * math.sqrt(disc)) / (2.0 * a) for k in (1.0, -1.0)] if disc >= 0 else []
                for r in roots:
                    add(q + w * r, r, way)
    return [row[2:] for row in sorted(found, key=lambda row: (round(row[0], 6), row[1]))]


def _foot(point, line):
    p, d = line
    return p + d * ((point - p).dot(d) / d.dot(d))


def full_round(base, sides1, centers, sides2):
    """The part with the corners beside the round filled (a slot) or cut off (a wall)."""
    fault = RuntimeError("Full round fillet: the round doesn't fit between these faces")
    if any(len(faces) != 1 for faces in (sides1, centers, sides2)):
        raise fault
    side1, face, side2 = sides1[0], centers[0], sides2[0]
    if not isinstance(face.Surface, Part.Cylinder) or not all(isinstance(s.Surface, Part.Plane) for s in (side1, side2)):
        raise fault
    up = face.Surface.Axis
    if any(abs(s.Surface.Axis.dot(up)) > TOL for s in (side1, side2)):
        raise fault
    turn = App.Rotation(up, V(0, 0, 1))
    back = turn.inverted()

    def flat(point):
        p = turn.multVec(point)
        return V(p.x, p.y, 0)
    heights = sorted({round(turn.multVec(v.Point).z, 6) for v in face.Vertexes})
    if len(heights) != 2 or len(face.Vertexes) != 4:
        raise fault                     # the ends are not square to the section
    corners = []
    for side in (side1, side2):
        shared = [e for e in face.Edges if any(e.isSame(x) for x in side.Edges)]
        if len(shared) != 1:
            raise fault
        corners.append(flat(shared[0].Vertexes[0].Point))
    lines = []
    for side in (side1, side2):
        n = flat(side.Surface.Axis)
        lines.append((flat(side.Surface.Position), V(-n.y, n.x, 0).normalize()))
    u0, u1, v0, v1 = face.ParameterRange
    middle = flat(face.valueAt(0.5 * (u0 + u1), v0))
    circle = flat(face.Surface.Center), face.Surface.Radius
    half_way = V(0, 0, 0.5 * sum(heights))
    for center, radius, contact in rounds(lines[0], lines[1], circle, middle):
        feet = [_foot(center, line) for line in lines]
        if all(side.distToShape(Part.Vertex(back.multVec(foot + half_way)))[0] < 1e-4 and (foot - corner).Length > 1e-6
               for side, foot, corner in zip((side1, side2), feet, corners)):
            break
    else:
        raise RuntimeError("Full round fillet: the side faces are too low for the round")
    lift = V(0, 0, heights[0])
    # material beside the center face on the side of the round: a slot has none there
    probe = back.multVec(contact + (center - contact).normalize() * min(1e-2, 0.1 * radius) + half_way)
    slot = not base.isInside(probe, 1e-6, False)

    def arc(a, b, about, size):
        return Part.Arc(a, about + ((a + b) * 0.5 - about).normalize() * size, b).toShape()

    def solid(edges):
        tool = Part.Face(Part.Wire(edges)).translated(lift).extrude(V(0, 0, heights[1] - heights[0]))
        return tool.transformed(App.Placement(V(), back).Matrix, True)

    pairs = list(zip(corners, feet))
    tools = [solid([Part.makeLine(corner, foot), arc(foot, contact, center, radius), arc(contact, corner, *circle)])
             for corner, foot in pairs]
    area = sum(tool.Volume for tool in tools)
    if not slot:
        # a wall: one tool that goes a little past the sides and the end, or thin flaps can stay along them
        past = min(0.01, 0.01 * radius)
        size = circle[1] + (past if (contact - circle[0]).dot(contact - center) > 0 else -past)
        (over1, side1), (over2, side2) = [(circle[0] + (corner - circle[0]).normalize() * size, (foot - center).normalize() * past)
                                          for corner, foot in pairs]
        ends = [over1, over1 + side1, feet[0] + side1, feet[0]], [feet[1], feet[1] + side2, over2 + side2, over2]
        top = circle[0] + (contact - circle[0]).normalize() * size
        lines = [Part.makeLine(a, b) for row in ends for a, b in zip(row, row[1:])]
        tool = solid([*lines[:3], Part.Arc(feet[0], contact, feet[1]).toShape(), *lines[3:], Part.Arc(over2, top, over1).toShape()])
    for loose in (0.0, 1e-5):           # without it OpenCascade can leave a wall as it was
        out = (base.fuse(tools, loose) if slot else base.cut(tool, loose)).removeSplitter()
        if not out.isNull() and out.isValid() and abs(abs(out.Volume - base.Volume) - area) <= 1e-4 * max(area, 1.0):
            return out.Solids[0] if len(out.Solids) == 1 else out
    raise RuntimeError("Full round fillet: the round could not be made")
