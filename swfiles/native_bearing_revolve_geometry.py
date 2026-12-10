# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rotate the trimmed end of the measured, single-Revolution 2024 bearing partition."""
from collections import Counter
from math import cos, dist, hypot, radians, sin

from .native_bearing_cap_attributes import supports_sector_angle
from .native_body_position import codecs, require
from .native_bearing_full_rollback import _BearingJournal, _NEW, _OLD
from .native_cylinder_2022_parasolid import split_partition
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _rotated(vector, angle):
    x, y, z = vector
    return [x, cos(angle) * y - sin(angle) * z, sin(angle) * y + cos(angle) * z]


def _classify(point, angle):
    """The native profile starts in the X/-Z half-plane in model space."""
    _, y, z = point
    radius = hypot(y, z)
    require(radius > 1e-6, "A profile vertex lies on the bearing axis")
    for end, phase in ((False, 0.), (True, angle)):
        if hypot(y - radius*sin(phase), z + radius*cos(phase)) < 2e-12:
            return end
    raise ValueError("A bearing vertex disagrees with the stored revolution angle")


def _axis(vector):
    return dist((abs(vector[0]), *vector[1:]), (1., 0., 0.)) < 2e-12


def _fields(state, angle):
    """Qualify the entire shell by owner links; return the fields that follow the end cap."""
    counts = Counter(node.type for node in state.values())
    expected = {12:1, 13:2, 14:14, 15:14, 16:36, 17:72, 18:24, 19:2, 29:24, 30:24, 31:12, 50:8, 51:6}
    auxiliary = {70,74,79,80,81,82,83,98,101}
    require(counts.keys() - auxiliary == expected.keys() and all(counts[k] == v for k,v in expected.items()),
            "Unsupported revolved bearing topology")
    body, = (n for n in state.values() if n.type == 12)
    def link(node, field, kind):
        target = state.get(node[field])
        require(target is not None and target.type == kind, "Invalid bearing " + field + " link")
        return target
    positions, end_flags, fields = {}, {}, set()
    for vertex in (n for n in state.values() if n.type == 18):
        point = link(vertex, "point", 29)
        require(vertex["owner"] == body.index and point["owner"] == vertex.index, "Invalid bearing point owner")
        positions[vertex.index] = point["pvec"]
        end_flags[vertex.index] = end = _classify(point["pvec"], angle)
        if end:
            fields.add((point.index, "pvec"))
    require(sum(end_flags.values()) == 12, "Asymmetric bearing end profiles")
    # Face loops are circular. In contrast, a vertex's three incident fins
    # form a null-terminated list. A cycle hangs native body traversal.
    incident = {idx:set() for idx in positions}
    for fin in (n for n in state.values() if n.type == 17):
        require(fin["vertex"] in incident, "Bearing fin has no vertex owner")
        incident[fin["vertex"]].add(fin.index)
    for idx, owned in incident.items():
        require(len(owned) == 3, "Unrecognized bearing vertex valence")
        current = state[idx]["fin"]
        for _ in range(3):
            require(current in owned, "Repeated or foreign fin at bearing vertex")
            owned.remove(current)
            current = state[current]["next_at_vx"]
        require(current == 0, "Bearing vertex has a cyclic incident-fin list")
    fins, seen_edges, caps, arc_ends = set(), Counter(), Counter(), Counter()
    for face in (n for n in state.values() if n.type == 14):
        loop = link(face, "loop", 15)
        surface = state[face["surface"]]
        require(loop["face"] == face.index and not loop["next"] and surface["owner"] == face.index,
                "Unrecognized bearing face boundary")
        first = current = loop["fin"]
        vertices = []
        while current not in fins:
            fin = state[current]
            require(fin.type == 17 and fin["loop"] == loop.index and
                    link(fin, "forward", 17)["backward"] == current, "Broken bearing face loop")
            fins.add(current)
            edge, other = link(fin, "edge", 16), link(fin, "other", 17)
            require(other["other"] == current and other["edge"] == edge.index and
                    edge["owner"] == body.index and not fin["curve"], "Broken bearing edge pair")
            a, b = fin["vertex"], other["vertex"]
            require(a in positions and b in positions and a != b, "Invalid bearing edge endpoints")
            vertices.append(a)
            p, q = positions[a], positions[b]
            curve = state[edge["curve"]]
            require(curve["owner"] == edge.index, "Unrecognized bearing curve owner")
            if not seen_edges[edge.index]:
                if end_flags[a] != end_flags[b]:
                    require(curve.type == 31 and _axis(curve["normal"]) and
                            dist(curve["x_axis"], (0.,0.,1.)) < 2e-12 and
                            dist(curve["centre"], (p[0], 0., 0.)) < 2e-12 and
                            abs(p[0] - q[0]) < 2e-12 and
                            all(abs(hypot(*v[1:]) - curve["radius"]) < 2e-12 for v in (p,q)),
                            "Circular bearing edge disagrees with the profile")
                    arc_ends.update((a,b))
                else:
                    require(curve.type == 30 and _classify(curve["pvec"], angle) == end_flags[a],
                            "Invalid straight boundary on the bearing cap")
                    axis = curve["direction"]
                    require(abs(hypot(*axis) - 1.) < 2e-12, "Non-unit bearing edge support")
                    for v in (p,q):
                        offset = [s-t for s,t in zip(v,curve["pvec"])]
                        along = sum(s*t for s,t in zip(offset,axis))
                        require(dist(offset, [along*t for t in axis]) < 2e-12, "Bearing edge misses its vertex")
                    if end_flags[a]:
                        fields.update(((curve.index,"pvec"), (curve.index,"direction")))
            seen_edges[edge.index] += 1
            current = fin["forward"]
        require(current == first and len(set(vertices)) == len(vertices), "Incomplete bearing face loop")
        flags = {end_flags[v] for v in vertices}
        if len(flags) == 1:
            end, = flags
            wanted = _rotated((0.,1.,0.), angle if end else 0.)
            require(len(vertices)==12 and surface.type==50 and dist(surface["pvec"], (0.,0.,0.)) < 2e-12 and
                    dist(surface["normal"], wanted) < 2e-12 and
                    dist(surface["x_axis"], _rotated((0.,0.,1.), angle if end else 0.)) < 2e-12,
                    "Missing bearing cap or incorrect orientation")
            caps[end] += 1
            if end:
                fields.update(((surface.index,"normal"),(surface.index,"x_axis")))
        elif surface.type == 50:
            require(len(vertices)==4 and _axis(surface["normal"]) and _classify(surface["pvec"],angle) and
                    all(abs(positions[v][0]-surface["pvec"][0])<2e-12 for v in vertices),
                    "Unrecognized axial bearing plane")
            fields.add((surface.index,"pvec"))
        else:
            require(len(vertices)==4 and surface.type==51 and _axis(surface["axis"]) and
                    hypot(*surface["pvec"][1:])<2e-12 and
                    all(abs(hypot(*positions[v][1:])-surface["radius"])<2e-12 for v in vertices),
                    "Unrecognized cylindrical bearing wall")
    require(caps == {False:1, True:1} and len(fins)==72 and len(seen_edges)==36 and
            set(seen_edges.values()) == {2} and len(arc_ends)==24 and set(arc_ends.values())=={1},
            "Unpaired bearing cap or edge")
    return fields


def rewrite_partition(payload, before_degrees, after_degrees):
    require(all(supports_sector_angle(a) for a in (before_degrees, after_degrees)),
            "Unqualified bearing sweep interval")
    raw, tail = split_partition(payload)
    delta, suffix = split_partition(tail)
    require(not suffix, "Unexpected trailing bearing partition data")
    codec = codecs()[1]
    graph = codec["decode"](xt,raw)
    require(graph.encode(xt)==raw and graph.schema_name in (_OLD, _NEW),
            "Unrecognized bearing Parasolid schema")
    def states(graph):
        return tuple(_BearingJournal(delta,graph).replay())
    original = states(graph)
    require(all(set(n.type for n in history.values()) == {79,80,101} for history in original[1:]),
            "The bearing has additional rollback geometry")
    fields = _fields(original[0], radians(before_degrees))
    if before_degrees == after_degrees:
        return payload
    step = radians(after_degrees-before_degrees)
    for idx, field in fields:
        node = graph.nodes[idx]
        graph.set_value(node,field,_rotated(graph.value(node,field),step))
    result = graph.encode(xt)
    restored = states(codec["decode"](xt,result))
    require(_fields(restored[0],radians(after_degrees)) == fields, "Rewritten bearing caps changed ownership")
    require(all({i:(n.type,n.f) for i,n in a.items()} == {i:(n.type,n.f) for i,n in b.items()}
                for a,b in zip(original[1:],restored[1:])), "Rewritten bearing modified an older rollback state")
    return frame(result) + tail

