# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change patterned bore topology while retaining native entity attribution."""

from functools import lru_cache
from math import isfinite, tau
from pathlib import Path
from runpy import run_path


HEADS = {(12, 'edge'): 'next', (12, 'boundary_curve'): 'next', (12, 'boundary_surface'): 'next', (12, 'curve'): 'next',
         (13, 'face'): 'next', (13, 'front_face'): 'next_front', (14, 'loop'): 'next'}
LINKS = {14: ('next', 'previous', 'next_front', 'previous_front'), 15: ('next',),
         16: ('next', 'previous'), 30: ('next', 'previous'), 31: ('next', 'previous'), 50: ('next', 'previous'),
         51: ('next', 'previous'), 54: ('next', 'previous'), 81: ('next_of_type', 'previous_of_type'),
         133: ('next', 'previous')}


@lru_cache(maxsize=1)
def drilled_codec():
    return run_path(str(Path(__file__).with_name('native_trial') / 'cylinder_core'
                        / 'generate-parasolid-13006-drilled-cylinder.py'))


def fields(graph, node):
    return {item[0] for item in graph.schemas[node.kind].fields}


def assign(graph, node, field, identity):
    graph.set_value(node, field, type(graph.value(node, field))(identity))


def chain(graph, owner, head, step, kinds, reverse=None):
    from .native_patterned_cut_radius_geometry import require

    identity = graph.value(owner, head).target
    result = []
    visited = set()
    previous = 0
    while identity:
        node = graph.nodes.get(identity)
        require(node is not None and node.kind in kinds and identity not in visited,
                'The native topology list is incomplete or cyclic')
        if reverse:
            require(graph.value(node, reverse).target == previous, 'The native reverse topology link disagrees')
        result.append(node)
        visited.add(identity)
        previous, identity = identity, graph.value(node, step).target
    require(result, 'The native topology list is empty')
    return result


def cap_faces(graph, depth):
    from .native_patterned_cut_radius_geometry import close, linked

    for height in (0., depth):
        plane, = (node for node in graph.nodes.values() if node.kind == 50
                  and graph.value(node, 'pvec')[:2] == [0., 0.]
                  and close(abs(graph.value(node, 'normal')[2]), 1.)
                  and close(graph.value(node, 'pvec')[2], height))
        yield linked(graph, plane, 'owner', 14)


def append(graph, layout, radius, before, after):
    append_bores(graph, layout.bore_centers(after)[before+1:], layout.depth, radius)


def append_bores(graph, centers, depth, radius, *, blind_depth=None):
    from .native_patterned_cut_radius_geometry import linked, require

    codec = drilled_codec()
    world, = (node for node in graph.nodes.values() if node.kind == 101)
    body = linked(graph, world, 'body', 12)
    shell = linked(graph, body, 'shell', 13)
    exterior = linked(graph, body, 'region', 19)
    front = linked(graph, exterior, 'shell', 13)
    require(graph.value(exterior, 'type') == 'V' and graph.value(body, 'owner').target == world.identity.target,
            'Unexpected native solid and exterior shell ownership')

    faces = chain(graph, shell, 'face', 'next', (14,), 'previous')
    front_faces = chain(graph, front, 'front_face', 'next_front', (14,), 'previous_front')
    surfaces = chain(graph, body, 'boundary_surface', 'next', (50, 51, 54), 'previous')
    edges = chain(graph, body, 'edge', 'next', (16,), 'previous')
    curves = chain(graph, body, 'boundary_curve', 'next', (30, 31), 'previous')
    # Edge notches split a wall into several faces on one plane and
    # subdivide the cap edges along shared lines.
    require({item.identity for item in faces} == {item.identity for item in front_faces}
            and {graph.value(face, 'surface').target for face in faces} == {node.identity.target for node in surfaces}
            and {graph.value(edge, 'curve').target for edge in edges} == {node.identity.target for node in curves},
            'The native shell does not cover the solid boundary geometry')
    base, end = cap_faces(graph, depth)
    caps = [None if blind_depth is not None else (end, chain(graph, end, 'loop', 'next', (15,))[-1]),
            (base, chain(graph, base, 'loop', 'next', (15,))[-1])]
    hole_depth = depth if blind_depth is None else blind_depth

    body_fields = ((body, 'highest_node_id'), (world, 'highest_id'), (world, 'current_id'))
    next_id = max(*(graph.value(node, field) for node, field in body_fields),
                  *(graph.value(node, 'node_id') for node in graph.nodes.values() if 'node_id' in fields(graph, node)))

    def add(identity, kind, **values):
        nonlocal next_id
        codec['add_node'](graph, identity, kind, **values)
        node = graph.nodes[identity]
        if 'node_id' in fields(graph, node):
            next_id += 1
            graph.set_value(node, 'node_id', next_id)
        return node

    def append_to(tail, direction, identity):
        require(graph.value(tail, direction).target == 0, 'A native list tail already has a successor')
        assign(graph, tail, direction, identity)

    face_tail, front_tail, surface_tail, edge_tail, circle_tail = (rows[-1] for rows in
                                                                 (faces, front_faces, surfaces, edges, curves))
    for x, y in centers:
        ids = codec['HoleNodes'].at(max(graph.nodes) + 1)
        append_to(face_tail, 'next', ids.wall_face)
        append_to(front_tail, 'next_front', ids.wall_face)
        append_to(surface_tail, 'next', ids.wall_surface)
        face_tail = front_tail = add(ids.wall_face, 14, shell=shell.identity.target, front_shell=front.identity.target,
                                    loop=ids.top_wall_loop, surface=ids.wall_surface, sense='+',
                                    previous=face_tail.identity.target, previous_front=front_tail.identity.target)
        surface_tail = add(ids.wall_surface, 51, owner=ids.wall_face, previous=surface_tail.identity.target, sense='-',
                           pvec=(x, y, hole_depth), axis=(0., 0., -1.), radius=radius, x_axis=(-1., 0., 0.))

        if blind_depth is not None:
            floor_face, floor_surface = ids.bottom_circle + 1, ids.bottom_circle + 2
            append_to(face_tail, 'next', floor_face)
            append_to(front_tail, 'next_front', floor_face)
            append_to(surface_tail, 'next', floor_surface)
            face_tail = front_tail = add(floor_face, 14, shell=shell.identity.target, front_shell=front.identity.target,
                                        loop=ids.top_cap_loop, surface=floor_surface, sense='-',
                                        previous=face_tail.identity.target, previous_front=front_tail.identity.target)
            surface_tail = add(floor_surface, 50, owner=floor_face, previous=surface_tail.identity.target,
                               pvec=(x, y, blind_depth), normal=(0., 0., 1.), x_axis=(1., 0., 0.), sense='+')
            caps[0] = (face_tail, None)

        rims = ((ids.top_cap_loop, ids.top_cap_fin, ids.top_wall_loop, ids.top_wall_fin, ids.top_edge, ids.top_circle),
                (ids.bottom_cap_loop, ids.bottom_cap_fin, ids.bottom_wall_loop, ids.bottom_wall_fin,
                 ids.bottom_edge, ids.bottom_circle))
        for index, ((face, cap_tail), (cap_loop, cap_fin, wall_loop, wall_fin, edge, circle)) in enumerate(zip(caps, rims, strict=True)):
            top = index == 0
            if cap_tail is not None:
                append_to(cap_tail, 'next', cap_loop)
            append_to(edge_tail, 'next', edge)
            append_to(circle_tail, 'next', circle)
            caps[index] = (face, add(cap_loop, 15, face=face.identity.target, fin=cap_fin))
            add(wall_loop, 15, face=ids.wall_face, fin=wall_fin, next=ids.bottom_wall_loop if top else 0)
            add(cap_fin, 17, loop=cap_loop, forward=cap_fin, backward=cap_fin, other=wall_fin, edge=edge,
                sense='-' if top else '+')
            add(wall_fin, 17, loop=wall_loop, forward=wall_fin, backward=wall_fin, other=cap_fin, edge=edge,
                sense='+' if top else '-')
            edge_tail = add(edge, 16, owner=body.identity.target, curve=circle, fin=wall_fin if top else cap_fin,
                            previous=edge_tail.identity.target)
            circle_tail = add(circle, 31, owner=edge, centre=(x, y, hole_depth if top else 0.), normal=(0., 0., 1.),
                              x_axis=(1., 0., 0.), radius=radius, sense='+', previous=circle_tail.identity.target)
    for node, field in body_fields:
        graph.set_value(node, field, next_id)


def bore_members(graph, roles, depth, *, floor=None):
    from .native_patterned_cut_radius_geometry import linked, require

    wall, lower, upper = (graph.nodes[identity] for identity in roles)
    face = linked(graph, wall, 'owner', 14)
    result = {wall.identity.target, face.identity.target}
    base, end = cap_faces(graph, depth)
    if floor is not None:
        end = linked(graph, floor, 'owner', 14)
        result.update((floor.identity.target, end.identity.target))
    for rim, cap in zip((lower, upper), (base, end), strict=True):
        edge = linked(graph, rim, 'owner', 16)
        first = linked(graph, edge, 'fin', 17)
        other = linked(graph, first, 'other', 17)
        loops = [linked(graph, fin, 'loop', 15) for fin in (first, other)]
        require(linked(graph, other, 'other', 17) == first
                and all(linked(graph, fin, 'edge', 16) == edge and linked(graph, fin, 'forward', 17) == fin
                        for fin in (first, other))
                and {linked(graph, loop, 'face', 14).identity for loop in loops} == {face.identity, cap.identity},
                'A native bore rim does not join its wall and the appropriate cap')
        result.update(node.identity.target for node in (rim, edge, first, other, *loops))
    require(len(result) == (16 if floor is not None else 14),
            'Unexpected topology members for the removed bore')
    return result


def trim_aliases(graph, rim_ids, *, match_endpoint=True, match_center=True):
    """Bind every measured full-circle rim alias to its body-owned trim."""
    from .native_patterned_cut_radius_geometry import close, linked, require

    rims = tuple(graph.nodes[identity] for identity in rim_ids)
    require(all(rim.kind == 31 for rim in rims), 'Expected measured circular bore rims')
    rims = tuple(rim for rim in rims if graph.value(rim, 'geometric_owner').target)
    if not rims:
        return {}
    world, = (node for node in graph.nodes.values() if node.kind == 101)
    body = linked(graph, world, 'body', 12)
    trims = {node.identity.target for node in chain(graph, body, 'curve', 'next', (133,), 'previous')}
    retained = {}
    seen = set()
    for rim in rims:
        identity = rim.identity.target
        owner = linked(graph, rim, 'geometric_owner', 141)
        first = owner.identity.target
        edge = linked(graph, rim, 'owner', 16)
        require(graph.value(edge, 'curve').target == identity and graph.value(edge, 'owner').target == body.identity.target,
                'A circular rim is outside the measured body edge network')
        axis = graph.value(rim, 'x_axis')
        normal = graph.value(rim, 'normal')
        center, radius = graph.value(rim, 'centre'), graph.value(rim, 'radius')
        require(axis[0] in (-1., 1.) and axis[1:] == normal[:2] == [0., 0.]
                and close(normal[2], axis[0]) and radius > 0 and all(map(isfinite, (*center, radius)))
                and graph.value(rim, 'sense') == '+', 'Unexpected circular rim working frame')
        pairs = []
        known_point = None
        for _ in range(2):
            trim = linked(graph, owner, 'owner', 133)
            owner_id, trim_id = owner.identity.target, trim.identity.target
            following = linked(graph, owner, 'next', 141)
            require(graph.value(following, 'previous').target == owner_id
                    and graph.value(owner, 'shared_geometry').target == identity and trim_id in trims
                    and graph.value(trim, 'basis_curve').target == identity
                    and graph.value(trim, 'owner').target == body.identity.target
                    and graph.value(trim, 'attributes_groups').target == graph.value(trim, 'geometric_owner').target == 0
                    and owner_id not in seen and trim_id not in seen,
                    'Unexpected circular rim geometric-owner and trimmed-curve relationship')
            point = graph.value(trim, 'point_1')
            require(all(map(isfinite, point)) and graph.value(trim, 'sense') == '+'
                    and [graph.value(trim, field) for field in ('parm_1', 'parm_2')] == [0., tau]
                    and point == graph.value(trim, 'point_2')
                    and (not match_center or all(close(a,b) for a,b in zip(point[1:],center[1:],strict=True)))
                    and (known_point is None or all(close(a,b) for a,b in zip(point,known_point,strict=True)))
                    and (not match_endpoint or close(point[0],center[0]+axis[0]*radius)),
                    'Unexpected circular rim trim endpoints or period')
            known_point = point
            seen.update((owner_id, trim_id))
            pairs.append((trim_id, owner_id))
            owner = following
            if owner.identity.target == first:
                break
        require(owner.identity.target == first, 'Unmeasured circular rim geometric-owner ring size')
        retained[identity] = tuple(pairs)
    return retained


def repair_attribute_directory(graph, node, removed):
    from .native_full_revolve_topology import reference, value
    from .native_patterned_cut_radius_geometry import require

    block = node.identity.target
    entries = value(graph, block, "entries")
    if not any(entry.target in removed for entry in entries):
        return
    lists = [i for i, item in graph.nodes.items()
             if item.kind == 70 and reference(graph, i, "list_block") == block]
    require(len(lists) == 1, "The native attribute index has no unique list")
    parent, = lists
    body = reference(graph, parent, "owner")
    length = value(graph, block, "n_entries")
    require(graph.nodes[body].kind == 12 and reference(graph, body, "attribute_chains") == parent
            and not reference(graph, block, "next_block") and value(graph, block, "index_map_offset") == 0
            and value(graph, parent, "list_type") == 4 and value(graph, parent, "finger_index") == 1
            and reference(graph, parent, "finger_block") == block
            and value(graph, parent, "list_length") == length
            and value(graph, parent, "block_length") == len(entries) == 20
            and 0 < length <= len(entries) and all(entry.target for entry in entries[:length])
            and not any(entry.target for entry in entries[length:]),
            "The native attribute directory is outside its measured single-block layout")
    kept = []
    ref = type(entries[0])
    definitions = set()
    for entry in entries[:length]:
        target = entry.target
        require(graph.nodes[target].kind == 81 and not reference(graph, target, "previous_of_type"),
                "An attribute directory entry is not the head of its type")
        definition = reference(graph, target, "definition")
        require(definition not in definitions, "A native attribute type has two index entries")
        definitions.add(definition)
        retired = set()
        while target in removed:
            require(target not in retired, "The native attribute directory has a cycle")
            retired.add(target)
            successor = reference(graph, target, "next_of_type")
            require(not successor or (graph.nodes[successor].kind == 81
                    and reference(graph, successor, "definition") == definition
                    and reference(graph, successor, "previous_of_type") == target),
                    "The native attribute directory has a broken link")
            target = successor
        if target:
            kept.append(entry if target == entry.target else ref(target))
    graph.set_value(graph.nodes[parent], "list_length", len(kept))
    graph.set_value(node, "n_entries", len(kept))
    graph.set_value(node, "entries", kept + [ref(0)] * (len(entries) - len(kept)))


def remove(graph, excluded, depth, *, match_center=True, floors=()):
    from .native_patterned_cut_radius_geometry import require

    topology = set()
    require(not floors or len(floors) * 3 == len(excluded), 'Expected one floor for each removed blind bore')
    for start in range(0, len(excluded), 3):
        floor = floors[start//3] if floors else None
        members = bore_members(graph, excluded[start:start+3], depth, floor=floor)
        require(not topology & members, 'Removed bores share native topology')
        topology.update(members)
    rim_ids = [identity for index,identity in enumerate(excluded) if index % 3 in (1, 2)]
    rings = trim_aliases(graph, rim_ids, match_endpoint=False, match_center=match_center)
    trim_members = {identity for ring in rings.values() for pair in ring for identity in pair}
    require(not topology & trim_members, 'Removed bore aliases share physical topology')

    attributes = set()
    for identity in topology:
        node = graph.nodes[identity]
        if 'attributes_groups' not in fields(graph, node):
            continue
        pointer = graph.value(node, 'attributes_groups').target
        while pointer:
            attr = graph.nodes[pointer]
            require(pointer not in attributes and attr.kind == 81 and graph.value(attr, 'owner').target == identity,
                    'A removed bore attribute is shared or has an unexpected owner')
            attributes.add(pointer)
            for value in graph.value(attr, 'fields'):
                if value.target:
                    require(value.target not in attributes and graph.nodes[value.target].kind == 82,
                            'A removed bore attribute does not own its integer payload')
                    attributes.add(value.target)
            pointer = graph.value(attr, 'next').target

    removed = topology | attributes | trim_members
    for node in graph.nodes.values():
        if node.kind == 74 and node.identity.target not in removed:
            repair_attribute_directory(graph, node, removed)
    for identity, node in graph.nodes.items():
        if identity in removed:
            continue
        for (field, kind, *_), value in zip(graph.schemas[node.kind].fields, node.values, strict=True):
            if kind != 'p':
                continue
            if isinstance(value, list):
                require(not any(item.target in removed for item in value), 'An index still refers to a removed bore')
                continue
            if value.target not in removed:
                continue
            step = HEADS.get((node.kind, field))
            if step is None and field in LINKS.get(node.kind, ()):
                step = field
            require(step is not None, f'Unexpected native link to a removed bore in {field}')
            target, visited = value.target, set()
            while target in removed:
                require(target not in visited, 'The removed bore links are cyclic')
                visited.add(target)
                target = graph.value(graph.nodes[target], step).target
            assign(graph, node, field, target)
    for identity in removed:
        del graph.nodes[identity]
