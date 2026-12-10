# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the outer radius of the measured full-turn rounded revolve."""

from math import isfinite
from struct import error as StructError, unpack_from

from . import native_inner_revolve_geometry as inner
from .native_partial_revolve_geometry import require


full, topology, partial, rebuilt = inner.full, inner.topology, inner.partial, inner.rebuilt
ORIGINAL_RADIUS = .009
LIP_RADIUS = .002
OUTER_FACE, BASE_FACE, LIP_FACE, TOP_FACE = 68, 64, 72, 60
OUTER_WALL, OUTER_BOTTOM, WALL_LIP, LIP_TOP, TORUS, TOP_PLANE = 74, 40, 52, 53, 76, 77
RADII = ((OUTER_WALL, 51), (OUTER_BOTTOM, 31), (WALL_LIP, 31))


def _check_carriers(graph, outer_radius):
    ref, value = topology.reference, topology.value
    roles, _ = topology.face_roles(graph)
    require((roles[OUTER_FACE], roles[BASE_FACE], roles[LIP_FACE], roles[TOP_FACE]) ==
            ((74, 3), (74, 2), (74, 4), (74, 5))
            and ref(graph, OUTER_FACE, "surface") == OUTER_WALL and ref(graph, OUTER_WALL, "owner") == OUTER_FACE
            and ref(graph, LIP_FACE, "surface") == TORUS and ref(graph, TORUS, "owner") == LIP_FACE
            and ref(graph, TOP_FACE, "surface") == TOP_PLANE and ref(graph, TOP_PLANE, "owner") == TOP_FACE,
            "The full revolve lost its original outer wall, lip or top plane")
    for circle, edge, owners in ((OUTER_BOTTOM, 43, {BASE_FACE, OUTER_FACE}),
                                 (WALL_LIP, 47, {OUTER_FACE, LIP_FACE}),
                                 (LIP_TOP, 51, {LIP_FACE, TOP_FACE})):
        fin = ref(graph, edge, "fin")
        peer = ref(graph, fin, "other")
        observed = {ref(graph, ref(graph, item, "loop"), "face") for item in (fin, peer)}
        require(ref(graph, circle, "owner") == edge and ref(graph, edge, "curve") == circle
                and ref(graph, peer, "other") == fin and observed == owners
                and ref(graph, fin, "vertex") == ref(graph, peer, "vertex") == 0,
                "An outer circular edge lost its full-turn incidence")
    require(all(inner._close(partial._value(graph, node, kind, "radius"), outer_radius) for node, kind in RADII),
            "The outer wall and its circles disagree with the source sketch radius")
    top_radius = outer_radius - LIP_RADIUS
    x, y, z = value(graph, TOP_PLANE, "pvec")
    require(inner._close(partial._value(graph, TORUS, 54, "major_radius"), top_radius)
            and inner._close(partial._value(graph, TORUS, 54, "minor_radius"), LIP_RADIUS)
            and inner._close(partial._value(graph, LIP_TOP, 31, "radius"), top_radius)
            and inner._close(x, top_radius) and inner._close(y, .010) and z == 0.,
            "The full lip and top plane disagree with the measured fillet radius and height")


def _set_radius(graph, radius):
    for node, kind in RADII:
        graph.set_value(partial._node(graph, node, kind), "radius", radius)
    top_radius = radius - LIP_RADIUS
    graph.set_value(partial._node(graph, TORUS, 54), "major_radius", top_radius)
    graph.set_value(partial._node(graph, LIP_TOP, 31), "radius", top_radius)
    plane = partial._node(graph, TOP_PLANE, 50)
    _, y, z = graph.value(plane, "pvec")
    graph.set_value(plane, "pvec", [top_radius, y, z])


def _qualified_source(codec, xt, payload, outer_radius, target_radius, inner_mm, producer, axis_revision):
    size, = unpack_from("<I", payload, 20)
    require(size in (inner.STOCK_PRIMARY_BYTES, inner.REBUILT_PRIMARY_BYTES),
            "Expected the measured stock or rebuilt full-rounded primary")
    raw, split = partial._unframe(payload, 0, "partition", size)
    if split < len(payload):
        require(size == inner.STOCK_PRIMARY_BYTES, "Unexpected journal in rebuilt full geometry")
        _, end = partial._unframe(payload, split, "deltas", inner.STOCK_DELTA_BYTES)
        require(end == len(payload), "Unexpected trailing full revolve data")
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The original full primary failed typed round-trip")
    saved_producer, saved_axis = inner._bindings(graph, producer, axis_revision)
    inner_radius = partial._value(graph, inner.WALL, 51, "radius")
    require(isfinite(inner_radius) and 0 < inner_radius < min(outer_radius, target_radius) - LIP_RADIUS
            and (inner_mm is None or inner._close(inner_radius, inner_mm / 1000.)),
            "The inner radius disagrees with the sketch or intersects the rounded lip")
    inner._check_carriers(graph, inner_radius)
    _check_carriers(graph, outer_radius)

    # Both editable radii are normalized in a validation copy. This keeps the
    # existing topology and provenance checks useful after either radius changes.
    normalized = codec["decode"](xt, raw)
    inner._set_radius(normalized, inner.ORIGINAL_RADIUS)
    _set_radius(normalized, ORIGINAL_RADIUS)
    candidate = partial._frame(normalized.encode(xt))
    if size == inner.STOCK_PRIMARY_BYTES:
        require(full.qualify_full_partition(candidate), "The remaining stock full geometry differs from the measured profile")
    else:
        require(rebuilt.qualify_native_127_full_partition(candidate, producer=saved_producer, axis_revision=saved_axis),
                "The remaining rebuilt full geometry differs from the measured profile")
    return graph, size


def write_full_outer_radius_partition(payload, before_mm, after_mm, *, inner_mm=None, producer=None, axis_revision=None):
    """Retarget the full rounded outer wall and lip, preserving the inner radius."""
    try:
        require(all(isfinite(radius) and radius > 2 for radius in (before_mm, after_mm)),
                "The measured rounded outer wall must have positive radial room for its 2 mm lip")
        codec, xt = full._tools()
        before, after = before_mm / 1000., after_mm / 1000.
        graph, size = _qualified_source(codec, xt, payload, before, after, inner_mm, producer, axis_revision)
        if before == after:
            return payload
        _set_radius(graph, after)
        _check_carriers(graph, after)
        raw = graph.encode(xt)
        require(len(raw) == size and codec["decode"](xt, raw).nodes == graph.nodes,
                "The edited outer radius failed typed readback")
        return partial._frame(raw)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported full revolve outer-radius source geometry") from error
