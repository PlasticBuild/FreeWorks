# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the inner wall of the measured full-turn rounded revolve primary."""

from math import isclose, isfinite
from struct import error as StructError, unpack_from

from . import native_full_revolve_geometry as full
from . import native_full_revolve_topology as topology
from . import native_partial_revolve_geometry as partial
from . import native_rebuild_forward_geometry as rebuilt
from .native_partial_revolve_geometry import require


ORIGINAL_RADIUS = .004
STOCK_PRIMARY_BYTES = 4875
REBUILT_PRIMARY_BYTES = 4977
STOCK_DELTA_BYTES = 916
INNER_FACE, BASE_FACE, TOP_FACE = 37, 64, 60
WALL, LOWER_CIRCLE, UPPER_CIRCLE, LOWER_PLANE = 7, 8, 54, 39
RADII = ((WALL, 51), (LOWER_CIRCLE, 31), (UPPER_CIRCLE, 31))


def _close(a, b):
    return isclose(a, b, rel_tol=0., abs_tol=1e-13)


def _check_carriers(graph, radius):
    ref, value = topology.reference, topology.value
    roles, _ = topology.face_roles(graph)
    require((roles[INNER_FACE], roles[BASE_FACE], roles[TOP_FACE]) == ((74, 6), (74, 2), (74, 5))
            and ref(graph, INNER_FACE, "surface") == WALL and ref(graph, WALL, "owner") == INNER_FACE
            and ref(graph, BASE_FACE, "surface") == LOWER_PLANE and ref(graph, LOWER_PLANE, "owner") == BASE_FACE,
            "The full revolve lost its measured inner wall or lower annular plane")
    for circle, edge, neighbor in ((LOWER_CIRCLE, 10, BASE_FACE), (UPPER_CIRCLE, 56, TOP_FACE)):
        fin = ref(graph, edge, "fin")
        peer = ref(graph, fin, "other")
        owners = {ref(graph, ref(graph, item, "loop"), "face") for item in (fin, peer)}
        require(ref(graph, circle, "owner") == edge and ref(graph, edge, "curve") == circle
                and ref(graph, peer, "other") == fin and owners == {INNER_FACE, neighbor}
                and ref(graph, fin, "vertex") == ref(graph, peer, "vertex") == 0,
                "An inner circular edge lost its full-turn incidence")
    require(all(_close(partial._value(graph, node, kind, "radius"), radius) for node, kind in RADII),
            "The full wall and its inner circles disagree with the source sketch radius")
    x, y, z = value(graph, LOWER_PLANE, "pvec")
    require(_close(x, radius) and y == z == 0., "The lower annular plane lost its inner circle anchor")


def _set_radius(graph, radius):
    for node, kind in RADII:
        graph.set_value(partial._node(graph, node, kind), "radius", radius)
    plane = partial._node(graph, LOWER_PLANE, 50)
    _, y, z = graph.value(plane, "pvec")
    graph.set_value(plane, "pvec", [radius, y, z])


def _bindings(graph, producer, axis_revision):
    owners, features = topology.face_roles(graph)
    producers = {values[1:3] for values in features.values()}
    revisions = {topology.attributes(graph, owner)["SWEntUnchanged"][0][0] & 0xffff for owner in owners}
    require(len(producers) == len(revisions) == 1, "The full-turn face attributes disagree about the native history")
    saved_producer, = producers
    saved_axis, = revisions
    require(saved_axis > 0 and (producer is None or tuple(producer) == saved_producer)
            and (axis_revision is None or axis_revision == saved_axis),
            "The body producer or axis revision disagrees with feature history")
    return saved_producer, saved_axis


def _qualified_source(codec, xt, payload, radius, producer, axis_revision):
    size, = unpack_from("<I", payload, 20)
    require(size in (STOCK_PRIMARY_BYTES, REBUILT_PRIMARY_BYTES),
            "Expected one measured stock or rebuilt full revolve primary")
    raw, split = partial._unframe(payload, 0, "partition", size)
    if split < len(payload):
        require(size == STOCK_PRIMARY_BYTES, "Unexpected journal on the rebuilt full geometry")
        _, end = partial._unframe(payload, split, "deltas", STOCK_DELTA_BYTES)
        require(end == len(payload), "Unexpected trailing full revolve data")
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The original full primary failed typed round-trip")
    saved_producer, saved_axis = _bindings(graph, producer, axis_revision)
    _check_carriers(graph, radius)

    # Restore just the editable values in an in-memory validation graph so
    # the existing shape/epoch gates can still qualify a previously edited bore.
    normalized = codec["decode"](xt, raw)
    _set_radius(normalized, ORIGINAL_RADIUS)
    candidate = partial._frame(normalized.encode(xt))
    if size == STOCK_PRIMARY_BYTES:
        require(full.qualify_full_partition(candidate), "The other stock full-turn fields differ from the measured profile")
    else:
        require(rebuilt.qualify_native_127_full_partition(candidate, producer=saved_producer, axis_revision=saved_axis),
                "The other rebuilt full-turn fields differ from the measured profile")
    return graph, size


def write_full_inner_radius_partition(payload, before_mm, after_mm, *, producer=None, axis_revision=None):
    """Write the rounded full-turn primary with a new inner radius in millimeters."""
    try:
        require(all(isfinite(value) and 0 < value < 7 for value in (before_mm, after_mm)),
                "The inner radius must be positive and below the 7 mm top outer radius")
        codec, xt = full._tools()
        graph, size = _qualified_source(codec, xt, payload, before_mm / 1000., producer, axis_revision)
        if before_mm == after_mm:
            return payload
        _set_radius(graph, after_mm / 1000.)
        _check_carriers(graph, after_mm / 1000.)
        raw = graph.encode(xt)
        require(len(raw) == size and codec["decode"](xt, raw).nodes == graph.nodes,
                "The changed inner-radius full primary failed typed readback")
        return partial._frame(raw)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported full revolve inner-radius source geometry") from error
