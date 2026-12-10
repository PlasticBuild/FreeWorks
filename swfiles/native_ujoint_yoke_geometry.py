# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resize the male U-Joint yoke's bevel while retaining its native topology."""

from math import dist, isclose, sqrt
from struct import unpack_from

from .native_full_revolve_topology import attributes, reference, value, walk
from .native_partial_revolve_geometry import _frame, _unframe
from .native_patterned_cut_radius_geometry import graph_diff, reader, require, xt


WALL_RADIUS = 0.00635
CAP_HEIGHT = 0.066675
TRIM_X = 0.0047625


def _near(left, right):
    return isclose(left, right, rel_tol=0, abs_tol=1e-13)


def _role(graph, face):
    producer, _ = attributes(graph, face)["FACE_ID_2001"]
    category, feature, _epoch, scope, index, *_ = producer
    require(scope == 0 and index == 1, "Unexpected yoke face scope or index")
    return category, feature


def _supports(graph):
    cone, = (identity for identity, node in graph.nodes.items() if node.kind == 52)
    bevel = reference(graph, cone, "owner")
    require(_role(graph, bevel) == (72, 28) and reference(graph, bevel, "surface") == cone,
            "The native bevel no longer belongs to Chamfer3")
    supports = {}
    for loop in walk(graph, reference(graph, bevel, "loop"), "next"):
        for fin in walk(graph, reference(graph, loop, "fin"), "forward"):
            edge = reference(graph, fin, "edge")
            curve = reference(graph, edge, "curve")
            peer = reference(graph, fin, "other")
            face = reference(graph, reference(graph, peer, "loop"), "face")
            role = _role(graph, face)
            require(role not in supports and reference(graph, curve, "owner") == edge
                    and reference(graph, peer, "edge") == edge, "Unexpected yoke bevel rim topology")
            supports[role] = (curve, reference(graph, face, "surface"))
    require(set(supports) == {(40, 24), (74, 24), (74, 33)}, "The original bevel contact faces differ")
    (cap, plane), (wall, cylinder), (trim, cut) = (
        supports[code] for code in ((40, 24), (74, 24), (74, 33))
    )
    require([graph.nodes[item].kind for item in (cap, plane, wall, cylinder, trim, cut)] == [31, 50, 31, 51, 38, 50]
            and [link.target for link in value(graph, trim, "surface")] == [cut, cone],
            "Unexpected surface types or trimmed bevel supports")
    return cone, cap, wall, trim, cut


def resize(payload, before, after):
    """Rewrite the active partition in metres, retaining its paired rollback stream."""
    require(len(payload) >= 36, "Truncated native yoke partition")
    length, = unpack_from("<I", payload, 20)
    raw, split = _unframe(payload, 0, "partition", length)
    require(split + 36 <= len(payload), "Missing yoke rollback stream")
    delta_size, = unpack_from("<I", payload, split + 20)
    delta_payload, end = _unframe(payload, split, "deltas", delta_size)
    decode = reader()["decode"]
    graph, original = decode(xt, raw), decode(xt, raw)
    require(end == len(payload) and not graph.footer and graph.encode(xt) == raw
            and graph.schema_name in ("SCH_3501210_35102_13006", "SCH_3501256_35102_13006")
            and graph.schema_name.encode() in delta_payload[:104], "Unexpected native yoke partition framing")
    cone, cap, wall, trim, cut = _supports(graph)
    get = lambda identity, field: value(graph, identity, field)
    slope = get(cone, "sin_half_angle") / get(cone, "cos_half_angle")
    prior_radius = WALL_RADIUS - before * slope
    new_radius = WALL_RADIUS - after * slope
    require(_near(slope, sqrt(3)) and 0 < new_radius < TRIM_X < WALL_RADIUS
            and all(_near(get(item, "radius"), prior_radius) for item in (cone, cap))
            and _near(get(wall, "radius"), WALL_RADIUS)
            and dist(get(cone, "pvec"), (0, CAP_HEIGHT, 0)) < 1e-13
            and dist(get(cone, "axis"), (0, -1, 0)) < 1e-13
            and dist(get(wall, "centre"), (0, CAP_HEIGHT - before, 0)) < 1e-13
            and dist(get(cap, "centre"), (0, CAP_HEIGHT, 0)) < 1e-13
            and _near(get(cut, "pvec")[0], TRIM_X), "The native yoke bevel no longer matches the editable dimension")
    dy = before - after

    def shift(point):
        return [point[0], point[1] + dy, point[2]]

    edits = {(cone, "radius"): new_radius, (cap, "radius"): new_radius, (wall, "centre"): shift(get(wall, "centre"))}
    chart, start, stop, uv = (reference(graph, trim, field) for field in ("chart", "start", "end", "intersection_data"))
    points = get(chart, "hvec")
    coordinates = get(uv, "values")
    require([graph.nodes[item].kind for item in (chart, start, stop, uv)] == [40, 41, 41, 204]
            and len(points) == get(chart, "chart_count") == 5
            and get(start, "hvec") == points[:1] and get(stop, "hvec") == points[-1:]
            and get(uv, "uv_type") == 4 and len(coordinates) == len(points) * 4,
            "The native bevel trim chart or endpoint records differ")
    for item in (chart, start, stop):
        edits[item, "hvec"] = [shift(point) for point in get(item, "hvec")]
    offsets = (0, dy, 0, -dy)
    edits[uv, "values"] = [None if coordinate is None else coordinate + offsets[index % 4]
                           for index, coordinate in enumerate(coordinates)]
    z = sqrt(WALL_RADIUS**2 - TRIM_X**2)
    for sign in (-1, 1):
        expected = (TRIM_X, CAP_HEIGHT - before, sign * z)
        point, = (identity for identity, node in graph.nodes.items()
                  if node.kind == 29 and dist(get(identity, "pvec"), expected) < 1e-13)
        require(graph.nodes[reference(graph, point, "owner")].kind == 18, "Bevel endpoint lost its native vertex")
        edits[point, "pvec"] = shift(get(point, "pvec"))
    for (identity, field), replacement in edits.items():
        graph.set_value(graph.nodes[identity], field, replacement)
    encoded = graph.encode(xt)
    require(len(encoded) == len(raw) and graph_diff(original, decode(xt, encoded)).keys() == edits.keys(),
            "The yoke bevel update touched unrelated native geometry")
    return _frame(encoded) + payload[split:]
