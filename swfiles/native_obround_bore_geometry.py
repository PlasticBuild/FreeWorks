# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the native cylinder and its two selected circular boundaries."""
from math import dist, isclose, tau
from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_corner_pocket_journal import Journal, _NEW
from .native_full_revolve_topology import reference, walk
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def stages(graph, delta):
    states = list(Journal(delta, _NEW, graph, expected_marks=3).replay())
    topology = [[sum(node.type == k for node in s.values()) for k in (12, 14, 16)] for s in states]
    require(topology == [[1, 7, 14], [0, 0, 0], [0, 0, 0]], 'Unexpected native obround rollback topology')
    require(all(n.type not in (29, 31, 51) for s in states[1:] for n in s.values()),
            'A previous native feature also owns hole geometry')
    return states


def select_cylinder(graph, before, depth):
    walls = [n for n in graph.nodes.values() if n.kind == 51
             and dist(graph.value(n, 'pvec'), [.01, 0, depth]) < 1e-12]
    require(len(walls) == 1, 'Expected one central cylindrical bore')
    wall = walls[0]
    wall_id = wall.identity.target
    face = reference(graph, wall_id, 'owner')
    require(graph.nodes[face].kind == 14 and reference(graph, face, 'surface') == wall_id,
            'The native bore surface belongs to a different face')
    rings = []
    for loop in walk(graph, reference(graph, face, 'loop'), 'next'):
        fins = list(walk(graph, reference(graph, loop, 'fin'), 'forward'))
        require(len(fins) == 1 and reference(graph, fins[0], 'vertex') == 0,
                'Expected one circular edge in each hole rim')
        edge = reference(graph, fins[0], 'edge')
        curve = reference(graph, edge, 'curve')
        require(graph.nodes[curve].kind == 31 and reference(graph, curve, 'owner') == edge,
                'The native hole rim circle refers to a different edge')
        rings.append(graph.nodes[curve])
    centers = sorted((graph.value(n, 'centre') for n in rings), key=lambda point: point[2])
    require(len(centers) == 2 and dist(centers[0], [.01, 0, 0]) < 1e-12
            and dist(centers[1], [.01, 0, depth]) < 1e-12,
            'The native rims disagree with the Pad depth')
    result = [wall, *rings]
    require(all(isclose(graph.value(n, 'radius'), before/2, abs_tol=1e-12, rel_tol=0) for n in result),
            'The stored diameter disagrees with the feature tree')
    return result


def _trimmed_rims(graph, rings, diameter):
    """Resolve optional cached endpoints of each full circle through its shared geometry owner."""
    result = []
    for ring in rings:
        circle_id = ring.identity.target
        owners = [n for n in graph.nodes.values()
                  if n.kind == 133 and reference(graph, n.identity.target, 'basis_curve') == circle_id]
        shared = reference(graph, circle_id, 'geometric_owner')
        if not shared and not owners:
            continue
        require(len(owners) == 1 and shared in graph.nodes and graph.nodes[shared].kind == 141,
                'Ambiguous cached trim on the central hole')
        trim = owners[0]
        require(reference(graph, shared, 'shared_geometry') == circle_id
                and reference(graph, shared, 'owner') == trim.identity.target,
                'The cached rim trim belongs to a different circle')
        require(graph.value(trim, 'parm_1') == 0 and isclose(graph.value(trim, 'parm_2'), tau,
                rel_tol=0, abs_tol=1e-12), 'The cached hole trim is not a full positive circle')
        center = graph.value(ring, 'centre')
        axis = graph.value(ring, 'x_axis')
        start = [c + x * diameter / 2 for c, x in zip(center, axis)]
        require(all(dist(graph.value(trim, field), start) < 1e-12 for field in ('point_1', 'point_2')),
                'The cached rim endpoints disagree with their supporting circle')
        result.append((trim, center, axis))
    require(len(result) in (0, 2), 'Expected matching native trim records on both hole rims')
    return result


def rewrite_partition(data, before, after, *, depth=.008):
    graph, tail, delta = _decoded(data)
    stages(graph, delta)
    cylinder = select_cylinder(graph, before, depth)
    for trim, center, axis in _trimmed_rims(graph, cylinder[1:], before):
        endpoint = [c + x * after / 2 for c, x in zip(center, axis)]
        for field in ('point_1', 'point_2'):
            graph.set_value(trim, field, endpoint)
    for node in cylinder:
        graph.set_value(node, 'radius', after/2)
    result = frame(graph.encode(xt))+tail
    updated, _, check_delta = _decoded(result)
    require(check_delta == delta, 'The original rollback journal was modified')
    stages(updated, check_delta)
    updated_cylinder = select_cylinder(updated, after, depth)
    _trimmed_rims(updated, updated_cylinder[1:], after)
    return result

