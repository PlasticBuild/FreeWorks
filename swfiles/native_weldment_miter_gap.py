# SPDX-License-Identifier: LGPL-2.1-or-later
"""Apply a gap change to the eight measured analytic miter end faces."""

from collections import Counter
from math import isclose, sqrt

from .native_supporting_formats.iso_pipe_profile import require


def fins(graph, reference, loop):
    first = reference(graph, loop, "fin", {17})
    current = first
    seen = set()
    for _ in range(8):
        ident = current.identity.target
        require(ident not in seen and graph.value(current, "loop").target == loop.identity.target,
                "Unexpected miter end boundary")
        seen.add(ident)
        yield current
        current = reference(graph, current, "forward", {17})
    require(current is first, "The miter end boundary does not close")


def miter_caps(graph, codec, body):
    reference = codec["referenced_node"]
    linked = codec["linked_nodes"]
    shell = reference(graph, body, "shell", {13})
    surfaces = [(face, reference(graph, face, "surface", {50, 51}))
                for face in linked(graph, shell, "face", "next", 14)]
    cylinders = [graph.value(surface, "axis") for _, surface in surfaces if surface.kind == 51]
    require(len(surfaces) == 18 and len(cylinders) == 8, "Expected an eight-fillet square tube")
    axis = max(range(2), key=lambda coordinate: abs(cylinders[0][coordinate]))
    require(all(isclose(abs(direction[axis]), 1., rel_tol=0, abs_tol=1e-9)
                and all(abs(value) <= 1e-9 for i, value in enumerate(direction) if i != axis)
                for direction in cylinders), "The miter group does not use the measured orthogonal sweep axes")
    ends = []
    for face, surface in surfaces:
        if surface.kind != 50:
            continue
        normal = graph.value(surface, "normal")
        if all(isclose(abs(value), sqrt(.5), rel_tol=0, abs_tol=1e-9) for value in normal[:2]):
            require(abs(normal[2]) <= 1e-9 and graph.value(face, "sense") == "+",
                    "Unexpected oriented miter cap")
            ends.append((face, surface, normal))
    require(len(ends) == 2 and ends[0][2][axis] * ends[1][2][axis] < 0,
            "Expected opposed miter ends for each tube")
    return axis, ends


def shift_gap(graph, codec, delta):
    """Retreat each outward cap by half the gap change in metres."""
    reference = codec["referenced_node"]
    linked = codec["linked_nodes"]
    bodies = [node for node in graph.nodes.values() if node.kind == 12]
    require(len(bodies) == 4, "Expected four native mitered tubes")
    edits = {}
    counts = Counter()

    def move(node, field, shift):
        ident = node.identity.target
        require(ident not in edits, "A miter boundary record is shared by multiple end faces")
        position = graph.value(node, field)
        edits[ident] = field, [a + b for a, b in zip(position, shift, strict=True)]
        counts[node.kind] += 1

    for body in bodies:
        axis, caps = miter_caps(graph, codec, body)
        for face, surface, normal in caps:
            normal_shift = [-delta * value / 2 for value in normal]
            axial_shift = [0., 0., 0.]
            axial_shift[axis] = -delta / (2 * normal[axis])
            move(surface, "pvec", normal_shift)
            loops = list(linked(graph, face, "loop", "next", 15))
            require(len(loops) == 2, "The tube end no longer has an inner and outer boundary")
            for loop in loops:
                for fin in fins(graph, reference, loop):
                    vertex = reference(graph, fin, "vertex", {18})
                    move(reference(graph, vertex, "point", {29}), "pvec", axial_shift)
                    edge = reference(graph, fin, "edge", {16})
                    curve = reference(graph, edge, "curve", {30, 32})
                    if curve.kind == 30:
                        move(curve, "pvec", normal_shift)
                    else:
                        move(curve, "centre", axial_shift)
    require(counts == {50: 8, 29: 128, 30: 64, 32: 64},
            "The miter partition has an unexpected end-face topology")
    for ident, (field, position) in edits.items():
        graph.set_value(graph.nodes[ident], field, position)
