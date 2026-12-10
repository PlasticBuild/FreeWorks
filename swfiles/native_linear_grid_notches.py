# SPDX-License-Identifier: LGPL-2.1-or-later
"""Split or merge the stock boundary where a native grid row clips its edge."""

from collections import defaultdict
from math import sqrt

from .native_full_revolve_topology import reference, value, walk
from .native_patterned_cut_topology import HEADS, LINKS, assign, chain, drilled_codec, fields, repair_attribute_directory
from .native_straight_weldment_save import near
from .native_supporting_formats.iso_pipe_profile import require


def loop_fins(graph, loop):
    fins = tuple(walk(graph, reference(graph, loop, "fin"), "forward"))
    require(fins and all(reference(graph, fin, "loop") == loop
                         and reference(graph, fin, "backward") == fins[i - 1]
                         and reference(graph, fin, "forward") == fins[(i + 1) % len(fins)]
                         for i, fin in enumerate(fins)), "The stock loop has inconsistent trims")
    return fins


def fin_point(graph, fin):
    return value(graph, reference(graph, reference(graph, fin, "vertex"), "point"), "pvec")


def join_loop(graph, loop, fins):
    assign(graph, graph.nodes[loop], "fin", fins[0])
    for i, fin in enumerate(fins):
        for field, target in (("loop", loop), ("backward", fins[i - 1]), ("forward", fins[(i + 1) % len(fins)])):
            assign(graph, graph.nodes[fin], field, target)


def prune(graph, removed):
    for index, node in graph.nodes.items():
        if node.kind == 81 and reference(graph, index, "owner") in removed:
            removed.add(index)
            for item in value(graph, index, "fields"):
                if item.target:
                    require(graph.nodes[item.target].kind in (82, 83), "A retired notch attribute has an unmeasured payload")
                    removed.add(item.target)

    # Move indexed attribute heads before their linked lists are rewritten.
    for index, node in graph.nodes.items():
        if node.kind == 74 and index not in removed:
            repair_attribute_directory(graph, node, removed)

    heads = {**HEADS, (12, "vertex"): "next", (12, "boundary_point"): "next"}
    links = {**LINKS, 18: ("next", "previous"), 29: ("next", "previous")}
    for index, node in graph.nodes.items():
        if index in removed:
            continue
        for (field, code, *_), item in zip(graph.schemas[node.kind].fields, node.values, strict=True):
            if code != "p" or item is None:
                continue
            if isinstance(item, list):
                require(not any(ref.target in removed for ref in item), f"A retired notch appears in the {field} table")
                continue
            target = item.target
            if target not in removed:
                continue
            step = heads.get((node.kind, field), field if field in links.get(node.kind, ()) else None)
            require(step is not None, f"Unmeasured link to the retired notch from node type {node.kind}.{field}")
            visited = set()
            while target in removed:
                require(target not in visited, f"Retired notch cycle in {field}")
                visited.add(target)
                target = reference(graph, target, step)
            assign(graph, node, field, target)
    for index in removed:
        del graph.nodes[index]


def remove_notches(graph, centers, width=.120, depth=.008):
    """Restore one planar side and rectangular caps from an existing clipped row."""
    count = len(centers)
    plane, = (i for i, node in graph.nodes.items() if node.kind == 50
              and near(value(graph, i, "pvec")[1], 0.) and near(abs(value(graph, i, "normal")[1]), 1.))
    side = reference(graph, plane, "owner")
    sides = tuple(walk(graph, side, "next_on_surface"))
    require(len(sides) == count + 1 and all(reference(graph, face, "surface") == plane for face in sides),
            "The clipped row does not split one stock side plane")
    side_loops = {face: reference(graph, face, "loop") for face in sides}
    require(all(len(loop_fins(graph, loop)) == 4 and not reference(graph, loop, "next")
                for loop in side_loops.values()), "A clipped side has an unexpected outline")
    side_fins = {fin for loop in side_loops.values() for fin in loop_fins(graph, loop)}

    cyls = [i for i, node in graph.nodes.items() if node.kind == 51 and near(value(graph, i, "radius"), .004)
            and any(all(near(a, b) for a, b in zip(value(graph, i, "pvec")[:2], center, strict=True)) for center in centers)]
    require(len(cyls) == count, "The clipped row has missing or overlapping cylindrical walls")
    walls = {reference(graph, cyl, "owner") for cyl in cyls}
    wall_loops = {reference(graph, wall, "loop") for wall in walls}
    require(len(wall_loops) == count and all(len(loop_fins(graph, loop)) == 4 and not reference(graph, loop, "next")
                                           for loop in wall_loops), "A notch wall has an unexpected outline")
    wall_fins = {fin for loop in wall_loops for fin in loop_fins(graph, loop)}

    corners = {}
    endpoints = set()
    positions = [x + sign * sqrt(.004**2 - y**2) for x, y in centers for sign in (-1, 1)]
    for i, node in graph.nodes.items():
        if node.kind != 18:
            continue
        x, y, z = value(graph, reference(graph, i, "point"), "pvec")
        if not near(y, 0.) or not any(near(z, height) for height in (0., depth)):
            continue
        if near(x, 0.) or near(x, width):
            corners[0. if near(x, 0.) else width, 0. if near(z, 0.) else depth] = i
        elif any(near(x, position) for position in positions):
            endpoints.add(i)
    require(corners.keys() == {(0., 0.), (width, 0.), (0., depth), (width, depth)} and len(endpoints) == 4 * count,
            "The clipped row does not have the measured stock corners and endpoints")

    edges = {reference(graph, fin, "edge") for fin in side_fins | wall_fins}
    kept_fins = {}
    caps = {}
    for edge in edges:
        curve = reference(graph, edge, "curve")
        if graph.nodes[curve].kind != 30 or reference(graph, curve, "owner") != edge:
            continue
        x, y, z = value(graph, curve, "pvec")
        dx, _, dz = value(graph, curve, "direction")
        if not near(y, 0.):
            continue
        fins = {reference(graph, edge, "fin")}
        fins.add(reference(graph, next(iter(fins)), "other"))
        if not (fins & side_fins):
            continue
        side_fin, = fins & side_fins
        other, = fins - {side_fin}
        if near(abs(dx), 1.):
            height = 0. if near(z, 0.) else depth
            require(near(z, height) and height not in caps, "The stock has ambiguous horizontal bounds")
            caps[height] = other
            kept_fins["bottom" if height == 0. else "top"] = side_fin
            for field in ("next_on_curve", "previous_on_curve"):
                assign(graph, graph.nodes[edge], field, 0)
        elif near(abs(dz), 1.) and (near(x, 0.) or near(x, width)):
            kept_fins["left" if near(x, 0.) else "right"] = side_fin
    require(kept_fins.keys() == {"left", "right", "bottom", "top"}, "The original stock side edges are missing")

    side_order = [kept_fins[role] for role in ("bottom", "right", "top", "left")]
    removed_fins = (side_fins | wall_fins) - set(side_order)
    assignments = {side_order[0]: corners[width, 0.], side_order[2]: corners[0., depth]}
    for height, cap_fin in caps.items():
        loop = reference(graph, cap_fin, "loop")
        outline = loop_fins(graph, loop)
        edge = reference(graph, cap_fin, "edge")
        curve = reference(graph, edge, "curve")
        retired = {fin for fin in outline if fin != cap_fin and (
            reference(graph, reference(graph, fin, "edge"), "curve") == curve
            or reference(graph, fin, "other") in wall_fins)}
        kept = [fin for fin in outline if fin not in retired and fin != cap_fin]
        expected = [width, 0., 0.] if height == 0. else [0., 0., depth]
        order = next((i for i, fin in enumerate(kept) if all(near(a, b) for a, b in zip(
            fin_point(graph, fin), expected, strict=True))), None)
        # A fin stores its end vertex. The preceding transverse fin ends at the new start.
        require(len(kept) == 3 and order is not None and len(retired) == 2 * count,
                "The caps do not have the measured notched perimeter")
        kept.insert(order + 1, cap_fin)
        join_loop(graph, loop, kept)
        removed_fins.update(retired)
        assignments[cap_fin] = corners[0. if height == 0. else width, height]

    join_loop(graph, side_loops[side], side_order)
    for field in ("next_on_surface", "previous_on_surface"):
        assign(graph, graph.nodes[side], field, 0)
    for fin, vertex in assignments.items():
        assign(graph, graph.nodes[fin], "vertex", vertex)
    for vertex in corners.values():
        original = list(walk(graph, reference(graph, vertex, "fin"), "next_at_vx"))
        incident = [i for i, node in graph.nodes.items() if node.kind == 17 and i not in removed_fins
                    and reference(graph, i, "vertex") == vertex]
        require(len(incident) == 3, "The merged stock corner does not have three incident trims")
        ordered = [fin for fin in original if fin in incident]
        ordered.extend(fin for fin in incident if fin not in ordered)
        assign(graph, graph.nodes[vertex], "fin", ordered[0])
        for fin, following in zip(ordered, (*ordered[1:], 0), strict=True):
            assign(graph, graph.nodes[fin], "next_at_vx", following)

    retired_edges = {reference(graph, fin, "edge") for fin in removed_fins}
    require(len(retired_edges) == 6 * count and all(
        not reference(graph, edge, "fin") or reference(graph, edge, "fin") in removed_fins
        for edge in retired_edges), "A retired edge still owns a stock trim")
    curves = {reference(graph, edge, "curve") for edge in retired_edges}
    curves.difference_update(reference(graph, reference(graph, fin, "edge"), "curve") for fin in side_order)
    require(len(curves) == 4 * count and all(not reference(graph, curve, "geometric_owner") for curve in curves),
            "A retired notch curve has a shared geometric owner")
    prune(graph, set(sides) - {side} | (set(side_loops.values()) - {side_loops[side]})
          | walls | wall_loops | set(cyls) | removed_fins | retired_edges | curves | endpoints
          | {reference(graph, vertex, "point") for vertex in endpoints})


def append_notches(graph, centers, width=.120, depth=.008):
    """Split the original wall and splice the new arcs into both plate outlines."""
    plane, = (i for i, node in graph.nodes.items() if node.kind == 50
              and near(value(graph, i, "pvec")[1], 0.) and near(abs(value(graph, i, "normal")[1]), 1.))
    side = reference(graph, plane, "owner")
    require(not reference(graph, side, "next_on_surface") and not reference(graph, side, "previous_on_surface"),
            "The original stock wall is already split")
    original_loop = reference(graph, side, "loop")
    original_fins = loop_fins(graph, original_loop)
    roles = {}
    corners = {}
    for fin in original_fins:
        x, y, z = fin_point(graph, fin)
        corner = 0. if near(x, 0.) else width, 0. if near(z, 0.) else depth
        require(near(y, 0.) and near(x, corner[0]) and near(z, corner[1]) and corner not in roles,
                "The stock wall has an unmeasured corner")
        roles[corner] = fin
        corners[corner] = reference(graph, fin, "vertex")
    require(roles.keys() == {(0., 0.), (width, 0.), (0., depth), (width, depth)}
            and not reference(graph, original_loop, "next"), "The stock wall is not the original rectangle")
    lower, right, upper, left = (roles[key] for key in ((width, 0.), (width, depth), (0., depth), (0., 0.)))
    require(all(reference(graph, fin, "forward") == following for fin, following in
                ((lower, right), (right, upper), (upper, left), (left, lower))), "The stock wall orientation changed")

    low_cap, top_cap = (reference(graph, fin, "other") for fin in (lower, upper))
    low_loop, top_loop = (reference(graph, fin, "loop") for fin in (low_cap, top_cap))
    low_outline, top_outline = (loop_fins(graph, loop) for loop in (low_loop, top_loop))
    require(len(low_outline) == len(top_outline) == 4 and not (set(low_outline) & set(top_outline))
            and value(graph, low_cap, "sense") == value(graph, upper, "sense") == "-"
            and value(graph, top_cap, "sense") == value(graph, lower, "sense") == "+",
            "The cap edges do not have their measured orientations")
    low_edge, top_edge = (reference(graph, fin, "edge") for fin in (lower, upper))
    low_line, top_line = (reference(graph, edge, "curve") for edge in (low_edge, top_edge))
    require(all(graph.nodes[line].kind == 30 and reference(graph, line, "owner") == edge
                and value(graph, line, "direction") == [1., 0., 0.] and value(graph, line, "sense") == "+"
                and not reference(graph, edge, "next_on_curve") and not reference(graph, edge, "previous_on_curve")
                for line, edge in ((low_line, low_edge), (top_line, top_edge))), "A cap edge moved off its stock line")

    shell, front = (reference(graph, side, field) for field in ("shell", "front_shell"))
    body = reference(graph, shell, "body")
    world = reference(graph, body, "owner")
    tail_specs = ((shell, "face", "next", "previous", (14,)), (front, "front_face", "next_front", "previous_front", (14,)),
                  (body, "edge", "next", "previous", (16,)), (body, "vertex", "next", "previous", (18,)),
                  (body, "boundary_point", "next", "previous", (29,)),
                  (body, "boundary_curve", "next", "previous", (30, 31)),
                  (body, "boundary_surface", "next", "previous", (50, 51)))
    tails = {head: chain(graph, graph.nodes[owner], head, forward, kinds, backward)[-1].identity.target
             for owner, head, forward, backward, kinds in tail_specs}
    directions = {head: (forward, backward) for _, head, forward, backward, _ in tail_specs}
    old_corners = {vertex: tuple(walk(graph, reference(graph, vertex, "fin"), "next_at_vx"))
                   for vertex in corners.values()}
    codec = drilled_codec()
    new_index = max(graph.nodes)
    new_id = max(value(graph, body, "highest_node_id"), value(graph, world, "highest_id"),
                 *(value(graph, i, "node_id") for i, node in graph.nodes.items() if "node_id" in fields(graph, node)))

    def bind(index, **links):
        for field, target in links.items():
            assign(graph, graph.nodes[index], field, target)

    def add(kind, **properties):
        nonlocal new_index, new_id
        new_index += 1
        codec["add_node"](graph, new_index, kind, **properties)
        if "node_id" in fields(graph, graph.nodes[new_index]):
            new_id += 1
            graph.set_value(graph.nodes[new_index], "node_id", new_id)
        return new_index

    def append(index, head):
        forward, backward = directions[head]
        bind(tails[head], **{forward: index})
        bind(index, **{backward: tails[head]})
        tails[head] = index

    def new_edge(first, second, sense, curve):
        edge = add(16, owner=body, curve=curve)
        first_fin = add(17, vertex=first, edge=edge, sense=sense)
        second_fin = add(17, vertex=second, edge=edge, sense="-" if sense == "+" else "+", other=first_fin)
        bind(first_fin, other=second_fin)
        bind(edge, fin=first_fin)
        append(edge, "edge")
        return edge, first_fin, second_fin

    def new_face(surface, sense):
        face = add(14, shell=shell, front_shell=front, surface=surface, sense=sense)
        append(face, "face")
        append(face, "front_face")
        loop = add(15, face=face)
        bind(face, loop=loop)
        return face, loop

    def endpoint(x, z):
        vertex = add(18, owner=body)
        point = add(29, owner=vertex, pvec=(x, 0., z))
        bind(vertex, point=point)
        append(vertex, "vertex")
        append(point, "boundary_point")
        return vertex

    def notch_edge(kind, geometry, first, second, sense):
        curve = add(kind, sense="+", **geometry)
        edge, first_fin, second_fin = new_edge(first, second, sense, curve)
        bind(curve, owner=edge)
        append(curve, "boundary_curve")
        return first_fin, second_fin

    bottom_edges, top_edges = [low_edge], [top_edge]
    bottom_outline, top_outline_new = [low_cap], [top_cap]
    side_faces = []
    lower_fin, upper_fin, left_fin = lower, upper, left
    affected = set(corners.values())
    for x, y in sorted(centers):
        chord = sqrt(.004**2 - y**2)
        xl, xr = x - chord, x + chord
        low_l, top_l, low_r, top_r = (endpoint(x_edge, z) for x_edge in (xl, xr) for z in (0., depth))
        affected.update((low_l, top_l, low_r, top_r))
        ll_wall, ll_side = notch_edge(30, {"pvec": (xl, 0., 0.), "direction": (0., 0., 1.)}, low_l, top_l, "-")
        rr_wall, rr_side = notch_edge(30, {"pvec": (xr, 0., 0.), "direction": (0., 0., 1.)}, top_r, low_r, "+")
        circle = {"normal": (0., 0., 1.), "x_axis": (1., 0., 0.), "radius": .004}
        low_wall, low_arc = notch_edge(31, {**circle, "centre": (x, y, 0.)}, low_r, low_l, "-")
        upper_wall, upper_arc = notch_edge(31, {**circle, "centre": (x, y, depth)}, top_l, top_r, "+")
        cylinder = add(51, sense="+", pvec=(x, y, 0.), axis=(0., 0., 1.), x_axis=(1., 0., 0.), radius=.004)
        wall, wall_loop = new_face(cylinder, "-")
        bind(cylinder, owner=wall)
        append(cylinder, "boundary_surface")
        join_loop(graph, wall_loop, (low_wall, rr_wall, upper_wall, ll_wall))

        bind(lower_fin, vertex=low_l)
        segment, segment_loop = new_face(plane, value(graph, side, "sense"))
        side_faces.append(segment)
        join_loop(graph, segment_loop, (lower_fin, ll_side, upper_fin, left_fin))
        bottom, lower_fin, cap_fin = new_edge(corners[width, 0.], low_r, "+", low_line)
        bottom_edges.append(bottom)
        bottom_outline[:0] = [cap_fin, low_arc]
        top, upper_fin, cap_fin = new_edge(top_r, corners[width, depth], "-", top_line)
        top_edges.append(top)
        bind(top_outline_new[-1], vertex=top_l)
        top_outline_new.extend((upper_arc, cap_fin))
        left_fin = rr_side

    join_loop(graph, original_loop, (lower_fin, right, upper_fin, left_fin))
    side_faces.insert(0, side)
    for items, forward, backward in ((side_faces, "next_on_surface", "previous_on_surface"),
                                     (bottom_edges, "next_on_curve", "previous_on_curve"),
                                     (top_edges, "next_on_curve", "previous_on_curve")):
        for i, item in enumerate(items):
            bind(item, **{forward: items[(i + 1) % len(items)], backward: items[i - 1]})

    for loop, original, fin, replacement in ((low_loop, low_outline, low_cap, bottom_outline),
                                               (top_loop, top_outline, top_cap, top_outline_new)):
        i = original.index(fin)
        join_loop(graph, loop, (*original[:i], *replacement, *original[i + 1:]))

    incident = defaultdict(list)
    for i, node in graph.nodes.items():
        if node.kind == 17:
            vertex = reference(graph, i, "vertex")
            if vertex in affected:
                incident[vertex].append(i)
    require(incident.keys() == affected and all(len(fins) == 3 for fins in incident.values()),
            "A clipped stock corner does not have three incident trims")
    for vertex, fins in incident.items():
        ordered = [fin for fin in old_corners.get(vertex, ()) if fin in fins]
        ordered.extend(fin for fin in fins if fin not in ordered)
        bind(vertex, fin=ordered[0])
        for fin, following in zip(ordered, (*ordered[1:], 0), strict=True):
            bind(fin, next_at_vx=following)
    for index, field in ((body, "highest_node_id"), (world, "highest_id"), (world, "current_id")):
        graph.set_value(graph.nodes[index], field, max(value(graph, index, field), new_id))
