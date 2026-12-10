# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate the measured crank knob's clipped geometry from its original profile."""

from collections import Counter
from math import radians

from . import native_ujoint_knob_geometry as qualified
from .native_full_revolve_topology import (
    END, START, Sector, attributes, cyclic, distance, edge_role, geometry, reference, value, walk,
)


SIDE = qualified.SIDE
AXIS = qualified.AXIS
SIDES = tuple(SIDE.values())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def full_profile(graph):
    require(not graph.footer and graph.max_types == 231
            and Counter(node.kind for node in graph.nodes.values() if node.kind in range(12, 20))
            == {12: 1, 13: 2, 14: 6, 15: 10, 16: 5, 17: 10, 19: 2},
            "Unexpected full-turn crank knob topology")
    faces = {}
    source_attrs = {}
    for identity, node in graph.nodes.items():
        if node.kind != 14:
            continue
        current = attributes(graph, identity)
        producer, revision = current["FACE_ID_2001"]
        role = producer[0], producer[4]
        require(role in SIDES and role not in source_attrs and producer[1] == 6
                and len(producer) == 5 and producer[3] == 0 and revision[1] == 1,
                "The full crank knob swept-face producer changed")
        faces[identity] = role
        source_attrs[role] = tuple(producer)
    require(set(faces.values()) == set(SIDES), "Expected six original swept faces")
    surfaces, rings, senses = {}, {}, {}
    for identity, role in faces.items():
        support = reference(graph, identity, "surface")
        require(reference(graph, support, "owner") == identity, "Wrong original swept surface owner")
        surfaces[role] = geometry(graph, support)
        senses[role] = value(graph, identity, "sense")
        for loop in walk(graph, reference(graph, identity, "loop"), "next"):
            fin = reference(graph, loop, "fin")
            peer = reference(graph, fin, "other")
            edge = reference(graph, fin, "edge")
            neighbor = reference(graph, reference(graph, peer, "loop"), "face")
            curve = reference(graph, edge, "curve")
            require(reference(graph, loop, "face") == identity and reference(graph, fin, "vertex") == 0
                    and reference(graph, fin, "forward") == reference(graph, fin, "backward") == fin
                    and reference(graph, peer, "other") == fin and reference(graph, peer, "edge") == edge
                    and reference(graph, curve, "owner") == edge and graph.nodes[curve].kind == 31,
                    "Expected a full original circular boundary with one owner-sided fin per loop")
            role_pair = edge_role(role, faces[neighbor])
            rings[role_pair] = geometry(graph, curve)
    require(set(rings) == qualified.RINGS and set(senses.values()) == {"-"},
            "The original crank knob's six-face profile changed")
    for index, (height, radius) in enumerate(qualified.RING_PROFILE_MM, 2):
        _, ring = rings[edge_role(SIDE[index], SIDE[index + 1])]
        require(qualified._same(ring["centre"], (0., height / 1000., 0.))
                and qualified._same(ring["normal"], (0., -1., 0.))
                and abs(ring["radius"] - radius / 1000.) <= qualified.TOLERANCE,
                "The original crank knob's sweep circle changed")
    return Sector(source_attrs, surfaces, rings, senses, {}, {})


def partial_sector(full, angle_degrees):
    require(300. <= angle_degrees <= 345., "Expected a measured crank angle from 300 to 345 degrees")
    angle = radians(angle_degrees)
    spin = qualified._rotate
    rings = {role: edge_role(SIDE[role], SIDE[role + 1]) for role in range(2, 7)}
    poles = {}
    for role, ring in rings.items():
        _, profile = full.curves[ring]
        center = profile["centre"]
        require(center[0] == center[2] == 0., "The original sweep axis changed")
        poles[role] = [profile["radius"], center[1], 0.]
    bottom = ("axis", "bottom")
    top = ("axis", "top")
    axis_top = full.surfaces[SIDE[2]][1]["pvec"]
    axis_bottom = [0., 0., 0.]
    points = {bottom: axis_bottom, top: spin(axis_top, angle)}
    for cap, phase in ((START, 0.), (END, angle)):
        points.update({(cap, role): spin(point, phase) for role, point in poles.items()})

    common_epoch, = {producer[2] for producer in full.producers.values()}
    producers = {**full.producers, START: (40, 6, common_epoch, 0, 0, -1), END: (40, 6, common_epoch, 0, 1, -1)}
    curves = {**full.curves}
    direction = lambda a, b: [(y - x) / distance(a, b) for x, y in zip(a, b, strict=True)]
    curves[AXIS] = (30, {"pvec": axis_bottom, "direction": direction(axis_bottom, points[top])})
    surfaces = {role: (kind, fields.copy()) for role, (kind, fields) in full.surfaces.items()}
    for role, (kind, fields) in surfaces.items():
        if kind == 50:
            fields["pvec"] = spin(fields["pvec"], angle)
    for cap, phase in ((START, 0.), (END, angle)):
        for role in range(2, 8):
            _, fields = full.surfaces[SIDE[role]]
            edge = edge_role(cap, SIDE[role])
            if role in (3, 4):
                x_axis, normal = ((-1., 0., 0.), (0., 0., -1.)) if role == 3 else ((1., 0., 0.), (0., 0., 1.))
                center = [fields["major_radius"], fields["centre"][1], 0.]
                curves[edge] = (31, {"centre": spin(center, phase), "normal": spin(normal, phase),
                                     "x_axis": spin(x_axis, phase), "radius": fields["minor_radius"]})
                if role == 3:
                    surfaces[cap] = (50, {"pvec": spin(center, phase), "normal": spin(normal, phase),
                                          "x_axis": spin(x_axis, phase)})
            else:
                start = axis_top if role == 2 else poles[role - 1]
                stop = axis_bottom if role == 7 else poles[role]
                curves[edge] = (30, {"pvec": spin(start, phase), "direction": spin(direction(start, stop), phase)})

    loops = {
        SIDE[2]: ((rings[2], (END, 2), "-"), (edge_role(END, SIDE[2]), top, "-"),
                  (edge_role(START, SIDE[2]), (START, 2), "+")),
        SIDE[7]: ((edge_role(START, SIDE[7]), bottom, "+"), (edge_role(END, SIDE[7]), (END, 6), "-"),
                  (rings[6], (START, 6), "+")),
        START: (*((edge_role(START, SIDE[i]), (START, i - 1), "-") for i in range(7, 2, -1)),
                (edge_role(START, SIDE[2]), top, "-"), (AXIS, bottom, "-")),
        END: ((edge_role(END, SIDE[7]), bottom, "+"), (AXIS, top, "+"),
              *((edge_role(END, SIDE[i]), (END, i), "+") for i in range(2, 7))),
    }
    for i in range(3, 7):
        loops[SIDE[i]] = ((rings[i], (END, i), "-"), (edge_role(END, SIDE[i]), (END, i - 1), "-"),
                          (rings[i - 1], (START, i - 1), "+"), (edge_role(START, SIDE[i]), (START, i), "+"))
    senses = {**full.senses, START: "-", END: "+"}
    require(len(points) == 12 and len(curves) == 18 and len(surfaces) == 8
            and Counter(map(len, loops.values())) == {3: 2, 4: 4, 7: 2},
            "Incorrect generated crank knob topology")
    fins = Counter(edge for loop in loops.values() for edge, _, _ in loop)
    require(set(fins) == set(curves) and set(fins.values()) == {2}, "Incorrect generated crank knob edge incidence")
    return Sector(producers, surfaces, curves, senses, points, {role: (cyclic(loop),) for role, loop in loops.items()})
