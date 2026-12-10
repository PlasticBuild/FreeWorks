# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the inner radius and sweep of the measured rounded partial revolve."""

from math import isfinite
from struct import error as StructError, unpack_from

from . import native_full_revolve_geometry as full
from . import native_full_revolve_topology as topology
from . import native_partial_revolve_geometry as partial
from . import native_rebuild_partial_geometry as rebuilt
from .native_partial_revolve_geometry import require


RINGS = ((140, 51), (8, 31), (117, 31))
ORIGINAL_OWNERS = {role: owner - 2 for role, owner in rebuilt.FACE_NODES.items()}


def _inner_fields(radius, degrees):
    # Point and line origins are joined by the same start and terminal fins.
    lower = (radius, 0., 0.)
    upper = (radius, .010, 0.)
    terminal_lower = partial._rotate_y(lower, degrees)
    terminal_upper = partial._rotate_y(upper, degrees)
    return {
        **{(identity, kind, "radius"): radius for identity, kind in RINGS},
        (71, 29, "pvec"): upper, (81, 29, "pvec"): lower,
        (9, 29, "pvec"): terminal_upper, (68, 29, "pvec"): terminal_lower,
        (100, 30, "pvec"): upper, (102, 30, "pvec"): lower,
        (107, 30, "pvec"): terminal_upper, (108, 30, "pvec"): terminal_lower,
        (7, 50, "pvec"): terminal_lower,
    }


def _motion_fields(radius, degrees):
    inner = _inner_fields(radius, degrees)
    return {(node, kind, field): inner.get((node, kind, field), value)
            for node, kind, field, value in partial._measured_motion(degrees)}


def _check_geometry(graph, slot, radius, degrees):
    expected = {
        **{(node, kind, field): value for node, kind, field, value in partial._static_geometry()},
        **_motion_fields(radius, degrees),
        **_inner_fields(radius, degrees),
    }
    for (identity, kind, field), target in expected.items():
        actual = partial._value(graph, slot(identity), kind, field)
        if isinstance(target, tuple):
            residuals = tuple(a - b for a, b in zip(actual, target, strict=True))
        else:
            residuals = (actual - target,)
        require(all(isfinite(value) and abs(value) < 3e-12 for value in residuals),
                f"The measured rounded body disagrees with the given radius or angle at {identity}.{field}")


def _history_bindings(graph, owners, producer, axis_revision):
    body = topology.attributes(graph, 2)
    body_match, = body["BODY_MATCH"][0]
    require(body_match > 0, "The native body lost its measured match number")
    producers, axes, clocks = set(), set(), set()
    for role, owner in owners.items():
        face = topology.attributes(graph, owner)
        face_producer, _ = face["FACE_ID_2001"]
        producers.add(tuple(face_producer[1:3]))
        clocks.add(tuple(face["DOWNSTREAM_FACE_ID"][0]))
        unchanged, = face["SWEntUnchanged"][0]
        high, low = divmod(unchanged, 1 << 16)
        require(high == body_match + full.FACE_EPOCH_OFFSETS[role] and low > 0,
                "A native face lost its body or axis revision")
        axes.add(low)
    require(len(producers) == len(axes) == len(clocks) == 1, "The native faces disagree about history provenance")
    saved_producer, = producers
    saved_axis, = axes
    require(saved_producer[0] == 31 and saved_producer[1] > 0
            and (producer is None or tuple(producer) == saved_producer)
            and (axis_revision is None or axis_revision == saved_axis),
            "The native body and sketch history disagree about the revolve producer or axis")
    return saved_producer, saved_axis


def _identity_slot(value):
    return value


def _qualified_source(codec, xt, payload, radius, degrees, producer, axis_revision):
    size, = unpack_from("<I", payload, 20)
    require(size in (partial.PRIMARY_BYTES, rebuilt.PRIMARY_BYTES),
            "Expected the measured stock or rebuilt partial rounded primary")
    raw, split = partial._unframe(payload, 0, "partition", size)
    if split < len(payload):
        delta_size = partial.DELTA_BYTES if size == partial.PRIMARY_BYTES else rebuilt.DELTA_BYTES
        _, end = partial._unframe(payload, split, "deltas", delta_size)
        require(end == len(payload), "Unexpected trailing partial revolve data")
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw, "The original partial primary failed typed readback")
    if size == partial.PRIMARY_BYTES:
        partial._check_graph_structure(graph)
        _history_bindings(graph, ORIGINAL_OWNERS, producer, axis_revision)
        slot = _identity_slot
    else:
        rebuilt._check_structure(graph)
        saved_producer, saved_axis = _history_bindings(graph, rebuilt.FACE_NODES, producer, axis_revision)
        rebuilt._check_epoch(graph, saved_producer, saved_axis)
        slot = rebuilt._slot
    _check_geometry(graph, slot, radius, degrees)
    return graph, slot, split, size


def write_partial_inner_radius_partition(payload, before_mm, after_mm, before_deg, after_deg=None, *,
                                         producer=None, axis_revision=None, primary_only=False):
    """Apply the inner radius and optional angle change in one measured partial primary."""
    try:
        require(all(isfinite(value) and 0 < value < 7 for value in (before_mm, after_mm)),
                "The inner radius must be positive and below the 7 mm outer radius at the top")
        after_deg = before_deg if after_deg is None else after_deg
        partial._check_sweep(before_deg)
        partial._check_sweep(after_deg)
        codec, xt = full._tools()
        before, after = before_mm / 1000., after_mm / 1000.
        graph, slot, split, size = _qualified_source(codec, xt, payload, before, before_deg, producer, axis_revision)
        if before == after and before_deg == after_deg:
            return payload[:split] if primary_only else payload
        updates = {}
        if before != after:
            updates.update(_inner_fields(after, after_deg))
        if before_deg != after_deg:
            updates.update(_motion_fields(after, after_deg))
        for (identity, kind, field), value in updates.items():
            node = partial._node(graph, slot(identity), kind)
            graph.set_value(node, field, list(value) if isinstance(value, tuple) else value)
        _check_geometry(graph, slot, after, after_deg)
        raw = graph.encode(xt)
        require(len(raw) == size and codec["decode"](xt, raw).nodes == graph.nodes,
                "The edited rounded partial primary failed typed readback")
        return partial._frame(raw)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported partial revolve inner-radius geometry") from error
