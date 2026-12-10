# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the original inner wall of the measured native full-turn revolve."""

from hashlib import sha256
from math import degrees, isclose, radians, tau
from struct import unpack_from
from xml.etree.ElementTree import ParseError

from . import native_partial_revolve as partial
from .native_counterbore_write_records import tools
from .native_full_revolve_history import inspect_full_history, inspect_turn
from .native_full_revolve_records import qualify_full_metadata
from .native_inner_revolve_geometry import write_full_inner_radius_partition
from .native_partial_inner_revolve_geometry import write_partial_inner_radius_partition
from .native_partial_revolve_bounds import DISPLAY, GRAPHICS_STREAMS, _rounded_bounds, graphics_omitted
from .native_return_inner_geometry import PRIMARY_BYTES as RETURNED_FULL_BYTES, write_native_145_inner_radius_partition
from .native_revolve_inner_sketch import inspect_inner_radius, rewrite_inner_radius
from .native_revolve_archive import stock_graphics_match, without_stock_graphics


PROFILE_MARKER = "FreeWorksNativeRevolveInnerProfile"


def _scope(streams):
    raw = streams[partial.HISTORY]
    radius = inspect_inner_radius(raw)
    turn = inspect_turn(raw)
    if turn.radians == tau:
        normalized = rewrite_inner_radius(raw, 4.)
        qualify_full_metadata({**streams, partial.HISTORY: normalized})
        opening = inspect_full_history(normalized)
        revision, = unpack_from("<I", raw, opening.axis + 163)
        producer = opening.producer
    else:
        producer, revision = partial._history_axis_binding(raw, turn)
        partial.require(not partial.parameter_replacements(streams, turn.radians),
                        "The source angular annotations disagree with its resolved history")
    return radius, degrees(turn.radians), producer, revision


def rewrite(source_bytes, target_radius_mm, target_degrees=None):
    """Return native bytes for the edited sketch and dependent revolve."""
    codec, _ = tools()
    archive = codec["parse_archive"](source_bytes)
    streams = partial._part_streams(archive)
    opening = _scope(streams)
    before_angle = opening[1]
    if target_degrees is None or isclose(target_degrees, before_angle, rel_tol=0., abs_tol=1e-10):
        target_degrees = before_angle
    if (before_angle == 360.) != (target_degrees == 360.):
        return _switch_topology(codec, archive, streams, opening, target_radius_mm, target_degrees)
    return _same_topology(codec, archive, streams, opening, target_radius_mm, target_degrees)


def _switch_topology(codec, archive, streams, opening, target_radius_mm, target_degrees):
    from .native_full_revolve import rewrite as edit_full_turn

    before_angle = opening[1]
    normalized = _same_topology(codec, archive, streams, opening, 4., before_angle)
    rotate = edit_full_turn if before_angle == 360. else partial.rewrite
    return rewrite(rotate(normalized, target_degrees), target_radius_mm)


def _same_topology(codec, archive, streams, opening, target_radius_mm, target_degrees):
    before_radius, before_angle, producer, revision = opening
    raw = streams[partial.HISTORY]
    edits = {}
    if before_angle != 360.:
        edits = partial.parameter_replacements(streams, radians(target_degrees))
        if not edits:
            target_degrees = before_angle
        edits.update(partial.retarget_bounds(streams, before_angle, target_degrees))
    history = rewrite_inner_radius(edits.get(partial.HISTORY, raw), target_radius_mm)
    after = inspect_inner_radius(history)
    geometry = _geometry(streams[partial.PARTITION], before_radius, after, before_angle, target_degrees, producer, revision)
    replacements = {**edits, partial.HISTORY: history, partial.PARTITION: geometry}
    result, checked = partial._rewrite_streams(codec, archive, streams, replacements)
    if result == archive.data:
        return result

    # A bore edit leaves the outer bounds intact, but invalidates the stored mesh.
    if not graphics_omitted(streams):
        partial.require(stock_graphics_match(streams) or _retained_full_display(streams),
                        "The edited native revolve has unqualified display data")
        result, checked = without_stock_graphics(codec, codec["parse_archive"](result))
    written, actual_angle, saved_producer, saved_revision = _scope(checked)
    partial.require(isclose(written, after, rel_tol=0., abs_tol=1e-10)
                    and isclose(actual_angle, target_degrees, rel_tol=0., abs_tol=1e-10)
                    and (saved_producer, saved_revision) == (producer, revision)
                    and _geometry(checked[partial.PARTITION], written, written, actual_angle, actual_angle,
                                  producer, revision) == geometry,
                    "The edited native sketch and solid failed readback")
    return result


def _geometry(payload, before_radius, after_radius, before_angle, after_angle, producer, revision):
    binding = {"producer": producer, "axis_revision": revision}
    if before_angle == 360.:
        if partial._primary_size(payload) == RETURNED_FULL_BYTES:
            return write_native_145_inner_radius_partition(payload, before_radius, after_radius, **binding)
        return write_full_inner_radius_partition(payload, before_radius, after_radius, **binding)
    return write_partial_inner_radius_partition(payload, before_radius, after_radius, before_angle, after_angle, **binding)


def _retained_full_display(streams):
    if not GRAPHICS_STREAMS <= streams.keys():
        return False
    display = streams[DISPLAY]
    fields = display[8:88]
    return (display.startswith(b"\x01\x00\x00\x00" * 2) and len(fields) == 80
            and fields == display[-903:-823]
            and all(isclose(left, right, rel_tol=0., abs_tol=2e-14)
                    for left, right in zip(unpack_from("<10d", fields), _rounded_bounds(360.)[0], strict=True)))


def profile_state(body):
    """Return the inner radius and a signature of everything else in the live tree."""
    state = partial._design_state(body)
    radius = _normalize_inner(state["sketch"]["geometry"])
    return radius, partial._state_signature(state)


def _normalize_inner(geometry):
    lines = [curve for curve in geometry if curve["kind"] == "line" and not curve["construction"]]
    inner = [curve for curve in lines if {curve["start"][1], curve["end"][1]} == {0., 10.}]
    partial.require(len(lines) == 4 and len(inner) == 1, "Keep the original four profile lines and rounded lip")
    bottom, top = sorted((inner[0]["start"], inner[0]["end"]), key=lambda point: point[1])
    radius = bottom[0]
    partial.require(0. < radius < 7. and bottom[2] == top[2] == 0. and top[0] == radius,
                    "Move both inner-wall points to the same radius below 7 mm")

    # Both incident horizontal lines must end on the new vertical wall.
    mutable = [bottom, top]
    edges = [(curve["start"], curve["end"]) for curve in lines if curve is not inner[0]]
    for point, outside in ((bottom, 9.), (top, 7.)):
        ends = [candidate for edge in edges for candidate, other in (edge, edge[::-1])
                if candidate == point and other[1:] == point[1:]
                and isclose(other[0], outside, rel_tol=0., abs_tol=1e-9)]
        partial.require(len(ends) == 1, "Keep the top and bottom lines connected to the edited inner wall")
        mutable.extend(ends)
    for point in mutable:
        point[0] = 4.
    return radius


def remembered_signature(data, body, angle):
    try:
        radius, signature = profile_state(body)
        if rewrite(data, radius, angle) == data:
            return signature
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, ParseError):
        return


def has_profile_edit(doc, body, original_marker):
    if not doc.Meta.get(PROFILE_MARKER):
        return False
    radius, _ = profile_state(body)
    return radius != 4. or partial._signature(body) != doc.Meta.get(original_marker)


def write(doc, body, target, source_pin):
    from .native_export import _same_solid

    radius, signature = profile_state(body)
    partial.require(signature == doc.Meta.get(PROFILE_MARKER), "Keep the outer profile, sketch constraints and original axis intact")
    source = doc.Meta["FreeWorksSource"]
    data = partial._read_source(source)
    partial.require(sha256(data).hexdigest() == doc.Meta.get(source_pin),
                    "The native revolve source changed after Open")
    angle = body.Tip.Angle.Value
    with target.open("xb") as stream:
        stream.write(rewrite(data, radius, angle))
    partial.require(_same_solid(body, target), "The written native revolve differs from the edited FreeCAD solid")
    partial.require(partial._read_source(source) == data, "The native revolve source changed while saving")
