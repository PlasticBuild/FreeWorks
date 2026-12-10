# SPDX-License-Identifier: LGPL-2.1-or-later
"""Re-encode the owned analytic bores and outer fillet of the patterned part."""

from dataclasses import replace
from functools import lru_cache
from math import isclose
from pathlib import Path
from runpy import run_path

from . import native_patterned_cut_radius_rollback as rollback
from .native_patterned_cut_layout import DEFAULT_LAYOUT
from .sw2fc import xt


@lru_cache(maxsize=1)
def reader():
    return run_path(str(Path(__file__).with_name("native_trial") / "parasolid-13006-graph.py"))


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def close(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-14)


def geometry(graph, radius, layout, instances=2):
    require(sum(node.kind == 14 for node in graph.nodes.values()) == instances + 5,
            'Unexpected measured final solid topology')
    torus, = (node for node in graph.nodes.values() if node.kind == 54)
    require(close(graph.value(torus, 'major_radius'), layout.outer - layout.fillet)
            and close(graph.value(torus, 'minor_radius'), layout.fillet)
            and all(close(got, wanted) for got, wanted in zip(graph.value(torus, 'centre'),
                                                             (0., 0., layout.depth - layout.fillet), strict=True)),
            'The outer top circular fillet changed')
    active_face_owners = set()
    active_edge_owners = set()
    result = []
    for x, y in layout.bore_centers(instances):
        wall, = (node for node in graph.nodes.values() if node.kind == 51
                 and all(close(a, b) for a, b in zip(graph.value(node, 'pvec'), (x, y, layout.depth), strict=True)))
        require(close(graph.value(wall, 'radius'), radius), 'The measured cylindrical bore radius disagrees')
        owner = graph.value(wall, 'owner').target
        require(owner not in active_face_owners and graph.nodes[owner].kind == 14
                and graph.value(graph.nodes[owner], 'surface').target == wall.identity.target,
                'The bore wall lost its own face identity')
        active_face_owners.add(owner)
        result.append(wall.identity.target)
        for z in (0., layout.depth):
            rim, = (node for node in graph.nodes.values() if node.kind == 31
                    and all(close(a, b) for a, b in zip(graph.value(node, 'centre'), (x, y, z), strict=True)))
            owner = graph.value(rim,'owner').target
            require(close(graph.value(rim,'radius'), radius) and owner not in active_edge_owners
                    and graph.nodes[owner].kind == 16 and graph.value(graph.nodes[owner],'curve').target == rim.identity.target,
                    'The measured circular rim lost its own edge or radius')
            active_edge_owners.add(owner)
            result.append(rim.identity.target)
    return tuple(result)


def graph_diff(before, after):
    require(tuple((identity,node.kind) for identity,node in before.nodes.items()) ==
            tuple((identity,node.kind) for identity,node in after.nodes.items()), 'The analytic graph changed identity or type')
    return {(identity, name): (old,new) for identity, a in before.nodes.items()
            for (name,*_), old,new in zip(before.schemas[a.kind].fields,a.values,after.nodes[identity].values,strict=True)
            if old != new}


def linked(graph, node, field, kind):
    target = graph.nodes.get(graph.value(node, field).target)
    require(target is not None and target.kind == kind, f'Invalid fillet {field} link')
    return target


def fillet_roles(graph, layout):
    """Find the wall and cap rims through the two loops of the fillet face."""
    torus, = (node for node in graph.nodes.values() if node.kind == 54)
    face = linked(graph, torus, 'owner', 14)
    wall_loop = linked(graph, face, 'loop', 15)
    cap_loop = linked(graph, wall_loop, 'next', 15)
    require(graph.value(face, 'surface').target == torus.identity.target and
            graph.value(cap_loop, 'next').target == 0 and graph.value(torus, 'axis') == [0., 0., 1.],
            'Unexpected outer fillet topology')
    rims = []
    for loop, radius, height in ((wall_loop, layout.outer, layout.depth - layout.fillet),
                                 (cap_loop, layout.outer - layout.fillet, layout.depth)):
        fin = linked(graph, loop, 'fin', 17)
        edge = linked(graph, fin, 'edge', 16)
        circle = linked(graph, edge, 'curve', 31)
        x, y, z = graph.value(circle, 'centre')
        require(graph.value(circle, 'owner').target == edge.identity.target and
                graph.value(loop, 'face').target == face.identity.target and
                graph.value(fin, 'loop').target == loop.identity.target and
                graph.value(fin, 'forward').target == fin.identity.target and
                graph.value(circle, 'normal') == [0., 0., 1.] and (x, y) == (0., 0.) and
                close(z, height) and close(graph.value(circle, 'radius'), radius),
                'A torus boundary is outside the measured full circular rims')
        rims.append(circle.identity.target)
    return (torus.identity.target, *rims)


def cap_roles(graph, layout):
    """Bind the original outer cylinder and upper plane to their actual faces."""
    wall, = (node for node in graph.nodes.values() if node.kind == 51 and
             graph.value(node, 'pvec')[:2] == [0., 0.])
    plane, = (node for node in graph.nodes.values() if node.kind == 50 and
              graph.value(node, 'pvec')[:2] == [0., 0.] and
              close(graph.value(node, 'pvec')[2], layout.depth))
    axis = graph.value(wall, 'axis')
    require(close(graph.value(wall, 'radius'), layout.outer) and
            close(graph.value(wall, 'pvec')[2], layout.depth) and axis[:2] == [0., 0.] and
            axis[2] in rollback.NEGATIVE_UNIT_Z and graph.value(plane, 'normal') == [0., 0., 1.],
            'Unexpected native cap geometry')
    for surface in (wall, plane):
        face = linked(graph, surface, 'owner', 14)
        require(graph.value(face, 'surface').target == surface.identity.target,
                'The cap or outer wall lost its own face identity')
    return wall.identity.target, plane.identity.target


def move_vector(graph, identity, field, component, value):
    node = graph.nodes[identity]
    vector = list(graph.value(node, field))
    vector[component] = value
    graph.set_value(node, field, vector)


def outer_roles(graph, layout):
    """Find the original outside wall and bottom rim through their face loops."""
    _, shoulder, _ = fillet_roles(graph, layout)
    wall, _ = cap_roles(graph, layout)
    face = linked(graph, graph.nodes[wall], 'owner', 14)
    upper = linked(graph, face, 'loop', 15)
    lower = linked(graph, upper, 'next', 15)
    curves = []
    for loop in (upper, lower):
        fin = linked(graph, loop, 'fin', 17)
        edge = linked(graph, fin, 'edge', 16)
        curve = linked(graph, edge, 'curve', 31)
        require(graph.value(loop, 'face').target == face.identity.target and
                graph.value(fin, 'loop').target == loop.identity.target and
                graph.value(fin, 'forward').target == fin.identity.target and
                graph.value(curve, 'owner').target == edge.identity.target and
                close(graph.value(curve, 'radius'), layout.outer), 'Unexpected outer-wall loop geometry')
        curves.append(curve.identity.target)
    bottom = graph.nodes[curves[1]]
    require(curves[0] == shoulder and graph.value(lower, 'next').target == 0 and
            graph.value(bottom, 'normal') == [0., 0., 1.] and graph.value(bottom, 'centre') == [0., 0., 0.],
            'Unexpected native bottom circle')
    return bottom.identity.target, wall


def rewrite(data, source_radius, radius, layout=DEFAULT_LAYOUT, *, pitch=None, fillet=None, depth=None, outer=None,
            center=None, source_instances=2, instances=2):
    """Update the verified final solid and any corresponding rollback operands."""
    from . import native_patterned_cut_topology as topology

    x, y = (layout.x, layout.y) if center is None else center
    target = replace(layout, x=x, y=y, pitch=layout.pitch if pitch is None else pitch,
                     fillet=layout.fillet if fillet is None else fillet,
                     depth=layout.depth if depth is None else depth,
                     outer=layout.outer if outer is None else outer)
    layout.check_radius(source_radius, instances=source_instances)
    target.check_radius(radius, instances=instances)
    frames = rollback.frames(data, variable=True)
    active, = frames[:1]
    graph = reader()
    original = graph["decode"](xt, active[2])
    require(original.encode(xt) == active[2], 'The primary graph did not decode losslessly')
    source_roles = geometry(original, source_radius, layout, source_instances)
    unchanged = radius == source_radius and target == layout and instances == source_instances
    fixed_layout = (source_instances == instances == 2 and len(original.nodes) == 187
                    and [len(item[2]) for item in frames] == [7060, rollback.RAW_SIZE])
    if unchanged:
        if fixed_layout:
            rollback.inspect_delta(frames[1][2], source_radius, layout)
        return data

    changed = graph["decode"](xt, active[2])
    common = min(source_instances, instances)
    roles = source_roles[:3*(common+1)]
    if instances < source_instances:
        topology.remove(changed, source_roles[len(roles):], layout.depth)

    fields = set()
    if radius != source_radius:
        for identity in roles:
            changed.set_value(changed.nodes[identity], 'radius', radius)
            fields.add((identity, 'radius'))
    old_centers = layout.bore_centers(common)
    new_centers = target.bore_centers(common)
    if new_centers != old_centers:
        for index, (old, new) in enumerate(zip(old_centers, new_centers, strict=True)):
            start = index * 3
            for axis, (before, after) in enumerate(zip(old, new, strict=True)):
                if before != after:
                    for identity, field in zip(roles[start:start+3], ('pvec', 'centre', 'centre'), strict=True):
                        move_vector(changed, identity, field, axis, after)
                        fields.add((identity, field))
    depth_changed = target.depth != layout.depth
    fillet_changed = target.fillet != layout.fillet
    outer_changed = target.outer != layout.outer
    if depth_changed or fillet_changed or outer_changed:
        torus, lower, upper = fillet_roles(original, layout)
        height = target.depth if depth_changed else original.value(original.nodes[upper], 'centre')[2]
        if depth_changed or fillet_changed:
            for identity in (torus, lower):
                move_vector(changed, identity, 'centre', 2, height - target.fillet)
                fields.add((identity, 'centre'))
        if fillet_changed:
            changed.set_value(changed.nodes[torus], 'minor_radius', target.fillet)
            fields.add((torus, 'minor_radius'))
        if fillet_changed or outer_changed:
            outside = target.outer if outer_changed else original.value(original.nodes[lower], 'radius')
            major = outside - target.fillet
            for identity, field, value in ((torus, 'major_radius', major), (upper, 'radius', major)):
                changed.set_value(changed.nodes[identity], field, value)
                fields.add((identity, field))
        if outer_changed:
            bottom, wall = outer_roles(original, layout)
            for identity in (lower, bottom, wall):
                changed.set_value(changed.nodes[identity], 'radius', target.outer)
                fields.add((identity, 'radius'))
        if depth_changed:
            cap = cap_roles(original, layout)
            for identity in (*cap, *roles[0::3]):
                move_vector(changed, identity, 'pvec', 2, height)
                fields.add((identity, 'pvec'))
            for identity in (upper, *roles[2::3]):
                move_vector(changed, identity, 'centre', 2, height)
                fields.add((identity, 'centre'))
    if instances > source_instances:
        topology.append(changed, target, radius, source_instances, instances)
    raw = changed.encode(xt)
    reread = graph["decode"](xt, raw)
    require(reread.encode(xt) == raw and geometry(reread, radius, target, instances)[:len(roles)] == roles,
            'The active solid changed a retained bore identity or disagrees with the edited pattern')
    if source_instances == instances:
        require(len(raw) == len(active[2]) and set(graph_diff(original, reread)) <= fields,
                'A source-owned analytic entity changed outside the supported roles')
    if depth_changed or fillet_changed or outer_changed:
        require(fillet_roles(reread, target) == (torus, lower, upper), 'The fillet lost an original rim')
    if depth_changed:
        require(cap_roles(reread, target) == cap, 'The edited boss lost an original cap or wall')
    if outer_changed:
        require(outer_roles(reread, target) == (bottom, wall), 'The resized boss lost an original outer rim')
    primary = rollback.frame(raw)
    if not fixed_layout:
        # The delta describes the superseded body. The original feature records
        # remain available to regenerate it in SOLIDWORKS after a rebuild.
        return primary

    delta = frames[1]
    old_tail = delta[2]
    updated_tail = rollback.rewrite_delta(old_tail, source_radius, radius, layout, target)
    tail = data[delta[0]:delta[1]] if updated_tail == old_tail else rollback.frame(updated_tail)
    result = primary + tail
    require(rollback.frames(result) == [(0, len(primary), raw), (len(primary), len(result), updated_tail)],
            "The edited partition did not reopen")
    return result
