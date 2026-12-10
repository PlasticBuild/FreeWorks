# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the original bore face and both of its owned end-cap edges in a native capsule."""
from math import dist

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_full_revolve_topology import attributes, reference, walk
from .native_obround_bore_geometry import _trimmed_rims, stages
from .native_obround_hole_position import inside_straight_sides
from .native_obround_pad_geometry import _changes as inspect_centered_pad
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _owned_geometry(graph, journal, center, diameter, depth):
    state, *earlier = stages(graph, journal)
    walls = []
    for face in (node for node in state.values() if node.type == 14):
        ancestry = attributes(graph, face.index).get("FACE_ID_2001", ())
        if len(ancestry) == 2:
            route = ancestry[0]
            if len(route) == 5 and route[:2] == [74,35] and route[3:] == [0,5]:
                walls.append(face)
    require(len(walls) == 1, "The native diameter must have one original extruded sketch face")
    face = walls[0]
    wall = graph.nodes[face["surface"]]
    require(wall.kind == 51 and reference(graph, wall.identity.target,"owner") == face.index
            and dist(graph.value(wall,"pvec"), [*center, depth]) < 1e-12
            and abs(graph.value(wall,"radius") - diameter/2) < 1e-12,
            "The bore face differs from its native sketch or Pad")
    rings = []
    for loop in walk(graph, face["loop"], "next"):
        fins = list(walk(graph, state[loop]["fin"], "forward"))
        require(len(fins) == 1 and state[fins[0]]["vertex"] == 0, "The bore shares a finite non-circular trim")
        edge = state[state[fins[0]]["edge"]]
        curve = graph.nodes[edge["curve"]]
        require(curve.kind == 31 and reference(graph, curve.identity.target, "owner") == edge.index
                and graph.value(curve,"x_axis") == [1,0,0] and graph.value(curve,"normal") == [0,0,1]
                and abs(graph.value(curve,"radius") - graph.value(wall,"radius")) < 1e-12,
                "The original bore ring and radial surface disagree")
        rings.append(curve)
    z = sorted(graph.value(r,"centre")[2] for r in rings)
    require(len(rings) == 2 and dist(z, [0.,depth]) < 1e-12
            and all(dist(graph.value(r,"centre")[:2],center) < 1e-12 for r in rings),
            "The ring centers do not match the two Pad caps")
    trims = _trimmed_rims(graph, rings, 2*graph.value(wall,"radius"))
    touch = [(wall, "pvec"), *((r, "centre") for r in rings)]
    touch.extend((t, f) for t, _, _ in trims for f in ("point_1","point_2"))
    require(all(node.identity.target not in mark for node,_ in touch for mark in earlier),
            "One of the moved curves is also owned by an earlier feature")
    return touch


def _relocate(graph, fields, xy, diameter):
    for node, field in fields:
        z = graph.value(node,field)[2]
        x = xy[0] + diameter/2 if node.kind == 133 else xy[0]
        graph.set_value(node, field, [x, xy[1], z])


def rewrite_partition(partition, before, after, diameter, depth):
    """Move only the original through-hole, leaving the capsule and its rollback exactly as stored."""
    inside_straight_sides(before, diameter)
    inside_straight_sides(after, diameter)
    graph, tail, journal = _decoded(partition)
    fields = _owned_geometry(graph, journal, before, diameter, depth)
    radius = graph.value(fields[0][0], "radius")
    # Validate the rest of the body through the measured Pad and profile owners.
    # Normalization is private to this freshly decoded graph; the data returned below
    # retains every other stored value and the entire source rollback payload.
    _relocate(graph, fields, (.010,0.), 2*radius)
    inspect_centered_pad(graph, journal, depth)
    if before == after:
        return partition
    _relocate(graph, fields, after, 2*radius)
    result = frame(graph.encode(xt)) + tail
    saved, _, saved_journal = _decoded(result)
    require(saved_journal == journal and len(_owned_geometry(saved,saved_journal,after,diameter,depth)) == len(fields),
            "The moved native bore lost a rim, trim or prior state")
    return result
