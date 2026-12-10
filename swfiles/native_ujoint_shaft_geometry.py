# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget the measured crankshaft dress-ups in native Parasolid frames."""

from math import asin, atan2, dist, hypot, isclose, pi, sin, sqrt
from struct import pack_into, unpack_from

from .native_full_revolve_topology import attributes, reference, value, walk
from .native_partial_revolve_geometry import _frame, _unframe
from .native_patterned_cut_radius_geometry import graph_diff, reader, require, xt
from .sldtree.shaft_dressup import blend_centres


# Active byte length: (native modeller version, node count, paired rollback byte length).
LAYOUTS = {13617: (3501210, 351, 20359), 13253: (3501256, 338, 19984), 13915: (3501256, 361, 20687)}
ROLLBACK_BLENDS = {
    20359: ((3728, 14075, 14809), (14849,), (14857,), (3119, 4257, 16864, 19808), (3159,), (3167,)),
    19984: ((3377, 13700, 14434), (14474,), (14482,), (2768, 3906, 16489, 19433), (2808,), (2816,)),
    20687: ((4060, 14403, 15137), (15177,), (15185,), (3547, 4585, 17192, 20136), (3587,), (3595,)),
}


def _frames(payload):
    require(len(payload) >= 36, "Truncated native shaft partition")
    size, = unpack_from("<I", payload, 20)
    require(size in LAYOUTS, "Unrecognized native shaft partition layout")
    version, count, delta_size = LAYOUTS[size]
    raw, split = _unframe(payload, 0, "partition", size)
    delta, end = _unframe(payload, split, "deltas", delta_size)
    schema = f"SCH_{version}_35102_13006"
    graph = reader()["decode"](xt, raw)
    require(end == len(payload) and schema.encode() in delta[:104] and graph.schema_name == schema
            and len(graph.nodes) == count and not graph.footer and graph.encode(xt) == raw,
            "The paired native shaft frames do not match their schema")
    return raw, graph, split


def _near(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-11)


def _matching_point(actual, target):
    return len(actual) == len(target) == 3 and dist(actual, target) < 1e-11


def _face_role(graph, face):
    ids, _ = attributes(graph, face)["FACE_ID_2001"]
    category, feature, _epoch, scope, index, *_ = ids
    require(scope == 0, "Unexpected crankshaft face scope")
    return category, feature, index


def _blend_bindings(graph):
    shaft, collar = (74, 6, 1), (74, 9, 1)
    inner, outer = (72, 12, 1), (72, 13, 1)
    roles = {shaft, collar, inner, outer}
    faces = {}
    for face, node in graph.nodes.items():
        if node.kind != 14:
            continue
        role = _face_role(graph, face)
        if role in roles:
            require(role not in faces, "A native shaft blend face has ambiguous ownership")
            faces[role] = face
    require(faces.keys() == roles, "Missing a native shaft blend support")

    surfaces = {role: reference(graph, face, "surface") for role, face in faces.items()}
    for role, kind in ((shaft, 51), (collar, 51), (inner, 54), (outer, 54)):
        surface = surfaces[role]
        require(graph.nodes[surface].kind == kind and reference(graph, surface, "owner") == faces[role]
                and _matching_point(value(graph, surface, "axis"), (0, -1, 0)),
                "Unexpected native shaft blend surface or axis")

    def neighbors(role):
        face = faces[role]
        loop = reference(graph, face, "loop")
        rings = {}
        for current in walk(graph, loop, "next"):
            require(graph.nodes[current].kind == 15, "Unexpected native shaft blend loop")
            for fin in walk(graph, reference(graph, current, "fin"), "forward"):
                peer = reference(graph, fin, "other")
                edge = reference(graph, fin, "edge")
                curve = reference(graph, edge, "curve")
                peer_face = reference(graph, reference(graph, peer, "loop"), "face")
                owner = _face_role(graph, peer_face)
                require(owner not in rings and graph.nodes[curve].kind == 31
                        and reference(graph, curve, "owner") == edge
                        and reference(graph, peer, "edge") == edge,
                        "A native shaft blend rim has lost its original circle or owner")
                rings[owner] = curve
        return rings

    inner_rims, outer_rims = neighbors(inner), neighbors(outer)
    require(inner_rims.keys() == {shaft, outer} and outer_rims.keys() == {inner, collar}
            and inner_rims[outer] == outer_rims[inner],
            "The native shaft blend contact faces have changed")
    return (surfaces[shaft], surfaces[collar], surfaces[inner], surfaces[outer],
            inner_rims[shaft], inner_rims[outer], outer_rims[collar])


def blend_geometry_edits(graph, before, after):
    """Return typed edits to the two torus surfaces and their three owned rims."""
    wall, collar, inner, outer, small_rim, shared_rim, large_rim = _blend_bindings(graph)
    small = value(graph, wall, "radius")
    large = value(graph, collar, "radius")
    shoulder = value(graph, collar, "pvec")[1]
    require(_near(small, .0062865) and _near(large, .0094615) and _near(shoulder, .015875),
            "The crankshaft blend supports have changed")

    def dimensions(radii):
        (radial1, axial1), (radial2, axial2) = blend_centres(small, large, shoulder, *radii)
        fraction = radii[0] / sum(radii)
        tangent_radius = radial1 + fraction * (radial2 - radial1)
        tangent_height = axial1 + fraction * (axial2 - axial1)
        return {
            (inner, "centre"): [0., axial1, 0.], (inner, "major_radius"): radial1, (inner, "minor_radius"): radii[0],
            (outer, "centre"): [0., axial2, 0.], (outer, "major_radius"): radial2, (outer, "minor_radius"): radii[1],
            (small_rim, "centre"): [0., axial1, 0.], (small_rim, "radius"): small,
            (shared_rim, "centre"): [0., tangent_height, 0.], (shared_rim, "radius"): tangent_radius,
            (large_rim, "centre"): [0., axial2, 0.], (large_rim, "radius"): large,
        }

    for (node, field), expected in dimensions(before).items():
        observed = value(graph, node, field)
        require(_matching_point(observed, expected) if isinstance(expected, list) else _near(observed, expected),
                "The native shaft blend geometry disagrees with its radii")
    return dimensions(after)


def _rim_bindings(graph):
    cones = [i for i, node in graph.nodes.items() if node.kind == 52]
    require(len(cones) == 1, "Expected one native crankshaft bevel cone")
    cone, = cones
    face = reference(graph, cone, "owner")
    require(_face_role(graph, face) == (72, 19, 1) and reference(graph, face, "surface") == cone,
            "The bevel cone is no longer owned by Chamfer1")
    boundaries = {}
    for loop in walk(graph, reference(graph, face, "loop"), "next"):
        for fin in walk(graph, reference(graph, loop, "fin"), "forward"):
            peer = reference(graph, fin, "other")
            edge = reference(graph, fin, "edge")
            curve = reference(graph, edge, "curve")
            neighbor = reference(graph, reference(graph, peer, "loop"), "face")
            require(reference(graph, curve, "owner") == edge and reference(graph, peer, "edge") == edge,
                    "The native bevel boundary lost its owning edge")
            boundaries.setdefault(_face_role(graph, neighbor), []).append((curve, neighbor))
    require(set(boundaries) == {(74, 6, 1), (40, 6, 1), (74, 18, 1)}
            and [len(boundaries[role]) for role in ((74, 6, 1), (40, 6, 1), (74, 18, 1))] == [1, 1, 2],
            "The native bevel contact faces have changed")
    (lower, wall), = boundaries[74, 6, 1]
    (upper, cap), = boundaries[40, 6, 1]
    cuts = boundaries[74, 18, 1]
    require(cuts[0][1] == cuts[1][1] and [graph.nodes[i].kind for i in (lower, upper, cuts[0][0], cuts[1][0])]
            == [31, 31, 38, 38], "The four bevel trim curves changed")
    surfaces = [reference(graph, face, "surface") for face in (wall, cap, cuts[0][1])]
    require([graph.nodes[i].kind for i in surfaces] == [51, 50, 50], "Unexpected bevel support surfaces")
    return cone, lower, upper, cuts, surfaces


def _points(small, plane_x, top, size):
    radius = small - size
    z0 = sqrt(small**2 - plane_x**2)
    z1 = sqrt(radius**2 - plane_x**2)
    return ([plane_x, top - size, -z0], [plane_x, top, -z1],
            [plane_x, top, z1], [plane_x, top - size, z0])


def _chart(plane, points, size, top, small):
    lower, upper = points if points[0][2] < 0 else tuple(reversed(points))
    plane_x = plane[0]
    lower_angle = asin(plane_x / small)
    upper_angle = asin(plane_x / (small - size))
    angles = (lower_angle, upper_angle) if lower[2] < 0 else (pi - upper_angle, pi - lower_angle)
    uv = []
    for point, angle in zip(points, angles, strict=True):
        uv.extend((plane[2] - point[2], point[1] - plane[1], angle, top - point[1]))
    dy = upper[1] - lower[1]
    dz = abs(lower[2]) - abs(upper[2])
    tangent0 = atan2(small, abs(lower[2]))
    tangent1 = atan2(small - size, abs(upper[2]))
    chord = atan2(dz, dy)
    # The native errors bound the two endpoint tangents relative to the chord.
    angular = tangent1 - tangent0
    chordal = hypot(dy, dz) * sin(max(chord - tangent0, tangent1 - chord))
    return angular, chordal, uv


def _owned_edits(graph, before, after):
    cone, low, high, cuts, (wall, cap, flat) = _rim_bindings(graph)
    get = lambda i, field: value(graph, i, field)
    small = get(wall, "radius")
    top = get(cap, "pvec")[1]
    plane = get(flat, "pvec")
    require(_near(small, 0.0062865) and _near(top, 0.04)
            and _matching_point(plane, (0.0048895, 0.03365, sqrt(small**2 - 0.0048895**2)))
            and _matching_point(get(flat, "normal"), (1, 0, 0))
            and _matching_point(get(flat, "x_axis"), (0, 0, -1))
            and _matching_point(get(cone, "pvec"), (0, top, 0))
            and _matching_point(get(cone, "axis"), (0, -1, 0))
            and _near(get(cone, "sin_half_angle"), sqrt(0.5))
            and _near(get(cone, "cos_half_angle"), sqrt(0.5))
            and _near(get(cone, "radius"), small - before)
            and _near(get(high, "radius"), small - before)
            and _near(get(low, "radius"), small)
            and _matching_point(get(high, "centre"), (0, top, 0))
            and _matching_point(get(low, "centre"), (0, top - before, 0)),
            "The original crankshaft bevel dimensions and geometry disagree")
    old = _points(small, plane[0], top, before)
    new = _points(small, plane[0], top, after)
    edits = {(cone, "radius"): small - after, (high, "radius"): small - after,
             (low, "centre"): [0., top - after, 0.]}

    def point_update(actual):
        matches = [i for i, witness in enumerate(old) if _matching_point(actual, witness)]
        require(len(matches) == 1, "The bevel intersection endpoint could not be identified")
        return matches[0], new[matches[0]]

    for p in old:
        ids = [i for i, node in graph.nodes.items() if node.kind == 29
               and _matching_point(get(i, "pvec"), p)]
        require(len(ids) == 1 and graph.nodes[reference(graph, ids[0], "owner")].kind == 18,
                "Expected one owned native bevel vertex per intersection endpoint")
        edits[ids[0], "pvec"] = point_update(p)[1]

    seen = set()
    for curve, _ in cuts:
        require([ref.target for ref in get(curve, "surface")] == [flat, cone],
                "The bevel intersection curve has different support surfaces")
        chart, start, end, uv_node = (reference(graph, curve, field) for field in
                                      ("chart", "start", "end", "intersection_data"))
        require([graph.nodes[i].kind for i in (chart, start, end, uv_node)] == [40, 41, 41, 204]
                and get(chart, "chart_count") == 2 and get(uv_node, "uv_type") == 4,
                "Unexpected native bevel intersection chart")
        points = get(chart, "hvec")
        require(len(points) == 2 and get(start, "type") == get(end, "type") == "L"
                and _matching_point(get(start, "hvec")[0], points[0])
                and _matching_point(get(end, "hvec")[0], points[1]),
                "The native bevel chart endpoints disagree")
        ordered = tuple(point_update(p) for p in points)
        pair = tuple(i for i, _ in ordered)
        require(pair in ((0, 1), (2, 3)) and pair not in seen, "Unexpected native bevel trim direction")
        seen.add(pair)
        updated = [point for _, point in ordered]
        old_angular, old_chordal, old_uv = _chart(plane, points, before, top, small)
        angular, chordal, uv = _chart(plane, updated, after, top, small)
        actual = get(uv_node, "values")
        require(len(actual) == 8 and all(v is None or _near(v, wanted) for v, wanted in zip(actual, old_uv))
                and _near(get(chart, "angular_error"), old_angular)
                and _near(get(chart, "chordal_error"), old_chordal),
                "The native bevel chart caches disagree with their support geometry")
        edits.update({(chart, "hvec"): updated, (start, "hvec"): updated[:1], (end, "hvec"): updated[1:],
                      (chart, "angular_error"): angular, (chart, "chordal_error"): chordal,
                      (uv_node, "values"): [update if old_value is not None else None
                                            for old_value, update in zip(actual, uv, strict=True)]})
    return edits


def resize(payload, before, after):
    """Change the bevel setback in metres while preserving topology and rollback bytes."""
    raw, graph, split = _frames(payload)
    edits = _owned_edits(graph, before, after)
    original = reader()["decode"](xt, raw)
    for (identity, field), new in edits.items():
        graph.set_value(graph.nodes[identity], field, new)
    encoded = graph.encode(xt)
    checked = reader()["decode"](xt, encoded)
    require(len(encoded) == len(raw) and graph_diff(original, checked).keys() <= edits.keys(),
            "The shaft bevel edit changed unrelated native records")
    _owned_edits(checked, after, after)
    return _frame(encoded) + payload[split:]


def resize_blends(payload, before, after):
    """Update the active torus rims and the measured rollback geometry copies."""
    raw, graph, split = _frames(payload)
    delta_size = LAYOUTS[len(raw)][2]
    delta, _ = _unframe(payload, split, "deltas", delta_size)

    def rollback_values(radii):
        (major1, height1), (major2, height2) = blend_centres(.0062865, .0094615, .015875, *radii)
        return height1, major1, radii[0], height2, major2, radii[1]

    updated = bytearray(delta)
    for offsets, old, new in zip(ROLLBACK_BLENDS[delta_size], rollback_values(before),
                                 rollback_values(after), strict=True):
        for at in offsets:
            require(_near(unpack_from(">d", delta, at)[0], old), "The shaft rollback blend cache disagrees")
            if old != new:
                pack_into(">d", updated, at, new)
    original = reader()["decode"](xt, raw)
    edits = blend_geometry_edits(graph, before, after)
    theoretical = blend_geometry_edits(graph, before, before)
    for (node, field), new in edits.items():
        if theoretical[node, field] != new:
            graph.set_value(graph.nodes[node], field, new)
    encoded = graph.encode(xt)
    checked = reader()["decode"](xt, encoded)
    require(len(encoded) == len(raw) and graph_diff(original, checked).keys() <= edits.keys(),
            "A shaft blend edit changed unrelated active partition records")
    blend_geometry_edits(checked, after, after)
    return _frame(encoded) + _frame(updated)
