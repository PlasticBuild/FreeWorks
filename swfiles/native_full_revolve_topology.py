# SPDX-License-Identifier: LGPL-2.1-or-later
"""Typed shell for the measured rounded full-turn to partial revolve."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import cos, radians, sin, sqrt

from .native_partial_revolve_geometry import require


START = (40, 0)
END = (40, 1)
GEOMETRY_FIELDS = {
    30: ("pvec", "direction"),
    31: ("centre", "normal", "x_axis", "radius"),
    50: ("pvec", "normal", "x_axis"),
    51: ("pvec", "axis", "radius", "x_axis"),
    54: ("centre", "axis", "major_radius", "minor_radius", "x_axis"),
}


@dataclass
class Sector:
    producers: dict
    surfaces: dict
    curves: dict
    senses: dict
    points: dict
    loops: dict


def value(graph, identity, field):
    return graph.value(graph.nodes[identity], field)


def reference(graph, identity, field):
    return value(graph, identity, field).target


def geometry(graph, identity):
    kind = graph.nodes[identity].kind
    return kind, {field: value(graph, identity, field) for field in GEOMETRY_FIELDS[kind]}


def attributes(graph, owner):
    result = {}
    for identity, node in graph.nodes.items():
        if node.kind != 81 or reference(graph, identity, "owner") != owner:
            continue
        definition = reference(graph, identity, "definition")
        name = value(graph, reference(graph, definition, "identifier"), "string")
        result[name] = [
            value(graph, item.target, "values")
            for item in value(graph, identity, "fields") if item.target
        ]
    return result


def face_roles(graph):
    roles = {}
    producers = {}
    for identity, node in graph.nodes.items():
        if node.kind != 14:
            continue
        producer, revision = attributes(graph, identity)["FACE_ID_2001"]
        require(len(producer) == 5 and producer[0] == 74 and producer[1] == 31
                and producer[3] == 0 and 2 <= producer[4] <= 6 and revision[1] == 0,
                "Unexpected swept-face producer identity")
        role = (74, producer[4])
        roles[identity] = role
        producers[role] = tuple(producer)
    require(len(roles) == len(producers) == 5, "Expected five distinct full-turn face producers")
    return roles, producers


def walk(graph, start, field):
    visited = set()
    identity = start
    while identity and identity not in visited:
        visited.add(identity)
        yield identity
        identity = reference(graph, identity, field)
    require(identity in (0, start), "Unexpected native boundary chain cycle")


def edge_role(left, right):
    return tuple(sorted((left, right)))


def revolve(vector, angle):
    x, y, z = vector
    c, s = cos(radians(angle)), sin(radians(angle))
    return c*x + s*z, y, -s*x + c*z


def distance(left, right):
    return sqrt(sum((a - b)**2 for a, b in zip(left, right, strict=True)))


def ring_pole(curve):
    kind, fields = curve
    require(kind == 31 and fields["centre"][0] == fields["centre"][2] == 0,
            "Expected a sweep circle centered on the measured axis")
    return fields["radius"], fields["centre"][1], 0.


def extract_full(graph):
    """Read the vertexless full-turn body using persistent producer roles."""
    roles, producers = face_roles(graph)
    body_attributes = attributes(graph, 2)
    require(body_attributes["LAST_BODY_MODIFYING_FEATURE_ID"] == [[31]]
            and body_attributes["ATOM_ID_2001"] == [[101]]
            and bytes(body_attributes["SWIMPLICITBODYNAME_ID_U"][0]) == b"Revolve1",
            "Unexpected full-turn body producer or atom")
    surfaces, curves, senses = {}, {}, {}
    raw_loops = defaultdict(list)
    all_fins = set()
    for owner, face in roles.items():
        senses[face] = value(graph, owner, "sense")
        surface = reference(graph, owner, "surface")
        require(reference(graph, surface, "owner") == owner, "Wrong native surface owner")
        surfaces[face] = geometry(graph, surface)
        for loop in walk(graph, reference(graph, owner, "loop"), "next"):
            fin = reference(graph, loop, "fin")
            peer = reference(graph, fin, "other")
            edge = reference(graph, fin, "edge")
            require(reference(graph, loop, "face") == owner and fin not in all_fins
                    and reference(graph, fin, "forward") == reference(graph, fin, "backward") == fin
                    and reference(graph, peer, "other") == fin and reference(graph, peer, "edge") == edge
                    and reference(graph, fin, "loop") == loop and reference(graph, fin, "vertex") == 0,
                    "Expected an original one-fin loop on a closed circular edge")
            neighbor = reference(graph, reference(graph, peer, "loop"), "face")
            role = edge_role(face, roles[neighbor])
            curve = reference(graph, edge, "curve")
            require(reference(graph, curve, "owner") == edge, "Wrong native curve owner")
            curves[role] = geometry(graph, curve)
            raw_loops[face].append(((role, None, value(graph, fin, "sense")),))
            all_fins.add(fin)
    require(len(all_fins) == 10 and all(len(loops) == 2 for loops in raw_loops.values()),
            "Expected ten full-turn circular boundaries")
    return Sector(producers, surfaces, curves, senses, {}, raw_loops)


def cyclic(items):
    return min(tuple(items[i:] + items[:i]) for i in range(len(items)))


def build_partial(full, angle):
    """Generate incidence and analytic supports from the measured full turn."""
    require(180 < angle < 270 and set(full.producers) == {(74, i) for i in range(2, 7)}
            and len(full.curves) == 5 and not full.points and set(full.senses.values()) == {"+"},
            "Unexpected full-turn source surface or requested angle")
    finish, arrival, successor = {}, {}, {}
    for face, loops in full.loops.items():
        ((previous_ring, _, _),), ((next_ring, _, _),) = sorted(loops, key=lambda loop: loop[0][2], reverse=True)
        require({loop[0][2] for loop in loops} == {"+", "-"},
                "Full-turn circular boundaries must have opposite senses")
        arrival[face], finish[face] = previous_ring, next_ring
        successor[face], = set(next_ring) - {face}
    first = (74, 6)
    order = [first]
    while successor[order[-1]] != first:
        require(successor[order[-1]] not in order, "The measured profile does not form one closed cycle")
        order.append(successor[order[-1]])
    require(len(order) == 5 and all(finish[left] == arrival[successor[left]] for left in order),
            "The measured radial profile is discontinuous")

    _, torus = full.surfaces[(74, 4)]
    center = torus["major_radius"], torus["centre"][1], 0.
    common_stamp, = {producer[2] for producer in full.producers.values()}
    producers = {**full.producers, START: (40, 31, common_stamp, 0, 0, 0), END: (40, 31, common_stamp, 0, 1, 0)}
    surfaces = {face: (kind, fields.copy()) for face, (kind, fields) in full.surfaces.items()}
    for face, (kind, fields) in surfaces.items():
        if kind == 50:
            fields["pvec"] = revolve(fields["pvec"], angle)
    for boundary, sweep in ((START, 0), (END, angle)):
        surfaces[boundary] = (50, {"pvec": revolve(center, sweep), "normal": revolve((0., 0., 1.), sweep),
                                    "x_axis": revolve((1., 0., 0.), sweep)})

    points, curves, loops = {}, dict(full.curves), {}
    for boundary, sweep in ((START, 0), (END, angle)):
        for edge, curve in full.curves.items():
            points[boundary, edge] = revolve(ring_pole(curve), sweep)
        for face in order:
            edge = edge_role(boundary, face)
            if face == (74, 4):
                curves[edge] = (31, {"centre": revolve(center, sweep), "normal": revolve((0., 0., 1.), sweep),
                                     "x_axis": revolve((1., 0., 0.), sweep), "radius": torus["minor_radius"]})
            else:
                start, end = ring_pole(full.curves[arrival[face]]), ring_pole(full.curves[finish[face]])
                length = distance(start, end)
                direction = tuple((b - a) / length for a, b in zip(start, end, strict=True))
                curves[edge] = (30, {"pvec": revolve(start, sweep), "direction": revolve(direction, sweep)})
    for face in order:
        start, stop = arrival[face], finish[face]
        loops[face] = (cyclic([(start, (END, start), "-"), (edge_role(END, face), (END, stop), "+"),
                               (stop, (START, stop), "+"), (edge_role(START, face), (START, start), "-")]),)
    loops[START] = (cyclic([(edge_role(START, face), (START, finish[face]), "+") for face in order]),)
    loops[END] = (cyclic([(edge_role(END, face), (END, arrival[face]), "-") for face in reversed(order)]),)
    return Sector(producers, surfaces, curves, {**full.senses, START: "+", END: "-"}, points, loops)


def check_incidence(sector):
    require(len(sector.points) == 10 and len(sector.curves) == 15 and len(sector.surfaces) == 7
            and Counter(len(loops[0]) for loops in sector.loops.values()) == {4: 5, 5: 2},
            "Wrong partial-turn cap or trimmed edge count")
    fins = defaultdict(list)
    for face, (loop,) in sector.loops.items():
        for previous, current in zip(loop[-1:] + loop[:-1], loop, strict=True):
            edge, end, sense = current
            require(face in edge and previous[1] != end, "Invalid partial-turn edge incidence")
            fins[edge].append((previous[1], end, sense))
    require(set(fins) == set(sector.curves), "Missing partial-turn boundary curve")
    for (left_start, left_end, left_sign), (right_start, right_end, right_sign) in fins.values():
        require((left_start, left_end) == (right_end, right_start) and left_sign != right_sign,
                "Partial-turn fin pair does not have opposite orientations")
