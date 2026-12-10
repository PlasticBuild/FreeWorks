# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the measured rounded 360° part after an outline edit."""

from hashlib import sha256
from math import isclose
from struct import unpack_from
from xml.etree.ElementTree import ParseError

from . import native_partial_revolve as partial
from .native_counterbore_write_records import tools
from .native_full_revolve_history import inspect_full_history
from .native_full_revolve_records import qualify_full_metadata
from .native_inner_revolve_geometry import write_full_inner_radius_partition
from .native_outer_revolve_geometry import write_full_outer_radius_partition
from .native_partial_revolve_bounds import GRAPHICS_STREAMS, graphics_omitted
from .native_revolve_archive import stock_graphics_match, without_stock_graphics
from .native_revolve_outer_bounds import retarget_outer_bounds
from .native_revolve_outer_sketch import inspect_outline_radii, normalize_outline_history, rewrite_outline_radii
from .native_revolve_inner_profile import _normalize_inner


PROFILE_MARKER = "FreeWorksNativeRevolveOuterProfile"


def _scope(streams):
    raw = streams[partial.HISTORY]
    inner, outer = inspect_outline_radii(raw)
    normalized = normalize_outline_history(raw)
    partial.require(graphics_omitted(streams) or stock_graphics_match(streams),
                    "The native full outline has unqualified graphics")
    checked = {name: value for name, value in streams.items() if name not in GRAPHICS_STREAMS}
    checked.update(retarget_outer_bounds(streams, outer, 9.))
    checked[partial.HISTORY] = normalized
    qualify_full_metadata(checked)
    opening = inspect_full_history(normalized)
    axis_revision, = unpack_from("<I", raw, opening.axis + 163)
    return (inner, outer), {"producer": opening.producer, "axis_revision": axis_revision}


def _geometry(body, before, after, binding):
    old_inner, old_outer = before
    new_inner, new_outer = after
    if new_inner != old_inner:
        body = write_full_outer_radius_partition(body, old_outer, 9., inner_mm=old_inner, **binding)
        body = write_full_inner_radius_partition(body, old_inner, new_inner, **binding)
        old_outer = 9.
    return write_full_outer_radius_partition(body, old_outer, new_outer, inner_mm=new_inner, **binding)


def rewrite(data, outer_mm, *, inner_mm=None):
    """Move the native outer wall and lip, retaining the original sketch and revolve."""
    codec, _ = tools()
    archive = codec["parse_archive"](data)
    streams = partial._part_streams(archive)
    before, binding = _scope(streams)
    history = rewrite_outline_radii(streams[partial.HISTORY], inner_mm=inner_mm, outer_mm=outer_mm)
    after = inspect_outline_radii(history)
    envelope = retarget_outer_bounds(streams, before[1], after[1])
    body = _geometry(streams[partial.PARTITION], before, after, binding)
    result, checked = partial._rewrite_streams(codec, archive, streams,
                                               {**envelope, partial.HISTORY: history, partial.PARTITION: body})
    if result == data:
        return result
    if not graphics_omitted(streams):
        result, checked = without_stock_graphics(codec, codec["parse_archive"](result))
    saved, saved_binding = _scope(checked)
    partial.require(saved == after and saved_binding == binding
                    and _geometry(checked[partial.PARTITION], saved, saved, saved_binding) == body,
                    "The edited native outline and solid failed readback")
    return result


def profile_state(body):
    """Normalize the two allowed wall positions and preserve the rest of the live sketch signature."""
    state = partial._design_state(body)
    geometry = state["sketch"]["geometry"]
    outer_lines = [curve for curve in geometry if curve["kind"] == "line" and not curve["construction"]
                   and {curve["start"][1], curve["end"][1]} == {0., 8.}
                   and curve["start"][0] == curve["end"][0]]
    partial.require(len(outer_lines) == 1, "Keep the original vertical outer wall")
    outer = outer_lines[0]["start"][0]
    partial.require(outer > 2., "Keep a positive radius at the end of the rounded lip")
    lips = [curve for curve in geometry if curve["kind"] == "arc" and not curve["construction"]]
    partial.require(len(lips) == 1 and isclose(lips[0]["radius"], 2., rel_tol=0., abs_tol=1e-9),
                    "Keep the original 2 mm lip radius")
    lips[0]["radius"] = 2.
    points = [curve[field] for curve in geometry if not curve["construction"]
              for field in ("start", "end", "center") if field in curve]
    for radius, stock, heights, count in ((outer, 9., {0., 8.}, 4), (outer - 2., 7., {8., 10.}, 3)):
        positions = [point for point in points if point[1] in heights and point[2] == 0.
                     and isclose(point[0], radius, rel_tol=0., abs_tol=1e-9)]
        partial.require(len(positions) == count, "Move the outer wall and both ends of the original lip together")
        for point in positions:
            point[0] = stock
    inner = _normalize_inner(geometry)
    partial.require(inner < outer - 2., "Keep the inner wall inside the rounded lip")
    return (inner, outer), partial._state_signature(state)


def remembered_signature(data, body):
    try:
        (inner, outer), signature = profile_state(body)
        if rewrite(data, outer, inner_mm=inner) == data:
            return signature
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, ParseError):
        return


def has_outer_profile_edit(doc, body, inner_marker):
    if not doc.Meta.get(PROFILE_MARKER):
        return False
    (_, outer), _ = profile_state(body)
    return outer != 9. or not doc.Meta.get(inner_marker)


def write(doc, body, target, source_pin):
    from .native_export import _same_solid

    (inner, outer), signature = profile_state(body)
    partial.require(signature == doc.Meta.get(PROFILE_MARKER),
                    "Keep the 10 mm profile height, R2 lip, sketch constraints and original axis intact")
    source = doc.Meta["FreeWorksSource"]
    data = partial._read_source(source)
    partial.require(sha256(data).hexdigest() == doc.Meta.get(source_pin), "The native outline source changed after Open")
    result = rewrite(data, outer, inner_mm=inner)
    with target.open("xb") as stream:
        stream.write(result)
    partial.require(_same_solid(body, target), "The written native revolve differs from the edited FreeCAD solid")
    partial.require(partial._read_source(source) == data, "The native outline source changed while saving")
