# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sweep the measured square-tube groups and rebuild their corner cuts."""


CORNERS = ("None", "End Miter", "End Butt 1", "End Butt 2")
TOLERANCE = 1e-7


def sweep(face, start, end, up):
    import FreeCAD as App

    travel = end - start
    direction = App.Vector(travel).normalize()
    across = up.cross(direction).normalize()
    section = face.copy()
    section.Placement = App.Placement(start, App.Rotation(across, up, direction, "ZXY"))
    return section.extrude(travel)


def clip_halfspace(shape, point, outward, up):
    import FreeCAD as App
    import Part

    span = 2 * shape.BoundBox.DiagonalLength
    across = up.cross(outward).normalize()
    cutter = Part.makeBox(2 * span, 2 * span, span)
    cutter.Placement = App.Placement(point - (across + up) * span,
                                     App.Rotation(across, up, outward, "ZXY"))
    return shape.cut(cutter)


def closed_path(edges, right):
    """Walk the loop from the native group's first edge in positive sketch X."""
    start, end = edges[0]
    if (end - start).dot(right) < 0:
        start, end = end, start
    loop = [(start, end)]
    remaining = edges[1:]
    while remaining:
        attached = [(index, b) if end.isEqual(a, TOLERANCE) else (index, a)
                    for index, (a, b) in enumerate(remaining)
                    if end.isEqual(a, TOLERANCE) or end.isEqual(b, TOLERANCE)]
        if len(attached) != 1:
            raise ValueError("Expected an unbranched weldment loop")
        index, following = attached[0]
        remaining.pop(index)
        loop.append((end, following))
        end = following
    if not end.isEqual(start, TOLERANCE):
        raise ValueError("The structural group does not close")
    return loop


def miter_bodies(face, loop, up, half, gap):
    import FreeCAD as App

    bodies = []
    for index, (start, end) in enumerate(loop):
        direction = App.Vector(end - start).normalize()
        previous = App.Vector(loop[index - 1][0] - start).normalize()
        following = App.Vector(loop[(index + 1) % len(loop)][1] - end).normalize()
        if abs(direction.dot(previous)) > TOLERANCE or abs(direction.dot(following)) > TOLERANCE:
            raise ValueError("The measured miter group needs perpendicular paths")
        cut_start = (previous - direction).normalize()
        cut_end = (following + direction).normalize()
        blank = sweep(face, start - direction * (2 * half), end + direction * (2 * half), up)
        body = clip_halfspace(blank, start - cut_start * (gap / 2), cut_start, up)
        bodies.append(clip_halfspace(body, end - cut_end * (gap / 2), cut_end, up))
    return bodies


def butt_bodies(face, wires, loop, up, half, corner, gap, cope):
    import FreeCAD as App
    import Part

    if cope and (corner != "End Butt 2" or gap != 0):
        raise ValueError("The measured coped butt group has a zero gap")
    bodies = []
    outer = Part.Face(max(wires, key=lambda wire: wire.Length)) if cope else None
    for index, (start, end) in enumerate(loop):
        axis = App.Vector(end - start).normalize()
        if corner == "End Butt 1":
            body = sweep(face, start + axis * (half + gap), end + axis * half, up)
        elif cope:
            following = App.Vector(loop[(index + 1) % len(loop)][1] - end).normalize()
            body = sweep(face, start - axis * half, end, up)
            cutter = sweep(outer, end - following * (2 * half), end + following * (2 * half), up)
            body = body.cut(cutter)
        else:
            body = sweep(face, start - axis * half, end - axis * (half + gap), up)
        bodies.append(body)
    return bodies


def structural_bodies(path, links, profile, corner, gap, cope):
    import FreeCAD as App
    import Part

    wires = profile.Shape.Wires
    face = Part.makeFace(wires, "Part::FaceMakerBullseye")
    edges = [tuple(vertex.Point for vertex in path.Shape.getElement(link).Vertexes) for link in links]
    rotation = path.Placement.Rotation
    up = rotation.multVec(App.Vector(0, 0, 1))
    if corner == "None":
        return [sweep(face, a, b, up) for a, b in edges]
    frame = face.BoundBox
    half = max(frame.XLength, frame.YLength) / 2
    loop = closed_path(edges, rotation.multVec(App.Vector(1, 0, 0)))
    if corner == "End Miter":
        return miter_bodies(face, loop, up, half, gap)
    return butt_bodies(face, wires, loop, up, half, corner, gap, cope)
