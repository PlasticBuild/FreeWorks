# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move a qualified Front view while keeping its native geometry links."""

from struct import pack, pack_into, unpack_from

from . import native_patterned_drawing as drawing
from .native_patterned_drawing_authoring.emit_definition_prefix import front_header_summary
from .native_patterned_drawing_authoring.patterned_projection_plane import (
    COMMON_SUFFIX_SIZE, front_rectangles, require_a4_position,
)
from .native_patterned_drawing_view_marks import _replace, move_center_marks
from .native_patterned_two_view_drawing import _wide_token


def _move_summary(payload, embedded, model_leaf, original, updated, *, aliases=(0x802C, 0x802E)):
    base, token = (53, aliases[1]) if embedded else (0, aliases[0])
    model, _, end = drawing.external_model_slot(payload, base, token.to_bytes(2, "little"))
    _, title_end = drawing._wide(payload, end + 2)
    anchors = title_end + 61
    drawing.require(model.name.casefold() == model_leaf.casefold()
                    and unpack_from("<2H", payload, anchors) == (token - 2, token),
                    "The Front summary has a different model owner")
    owner_start = anchors + 4
    if payload.startswith(b"\xff\xfe\xff\0", owner_start):
        owner_end = owner_start + 4
    else:
        _, owner_end = drawing._wide(payload, owner_start)
    drawing.require(unpack_from("<H", payload, owner_end)[0] == token,
                    "The Front summary has an unmeasured drawing owner")
    _, end = drawing._wide(payload, owner_end + 2)
    _replace(payload, end + 115, original, updated)



def _move_projection(definition, data, plane, terminal, view_xy_mm, new_scale, *, retain_model=False):
    old_scale = data.view_scale
    drawing.require(data.sheet_scale == .5, "Expected the measured A4 sheet scale")
    new_ratio = drawing.view_scale_ratio(new_scale)
    old_xy = tuple(value / 1000 for value in data.view_xy_mm)
    new_xy = tuple(value / 1000 for value in view_xy_mm)
    drawing.read_view_scale_ratio(definition, terminal + 797, old_scale)
    outer, = unpack_from("<d", definition, terminal + 979)
    old_extent, new_extent = outer * old_scale, outer * new_scale
    require_a4_position(new_xy, new_extent)
    for at in (plane + 27, terminal + 608, terminal + 773):
        _replace(definition, at, old_xy, new_xy)
    for at in (plane + 76, plane + 804):
        _replace(definition, at, tuple(-value / old_scale for value in old_xy),
                 tuple(-value / new_scale for value in new_xy))
    if old_scale != new_scale:
        old_zero, new_zero = (0. if scale == 1. else -0. for scale in (old_scale, new_scale))
        _replace(definition, plane + 43, (old_zero,), (new_zero,))
        for at in (plane + 92, plane + 820):
            _replace(definition, at, (-old_zero, 1. / old_scale), (-new_zero, 1. / new_scale))
        half_height = data.center_m[2] / 2
        _replace(definition, terminal + 624, (-half_height * old_scale, old_scale),
                 (-half_height * new_scale, new_scale))
        pack_into("<2d", definition, terminal + 797, *new_ratio)
    old_actual, old_padded = front_rectangles(old_xy, old_extent)
    new_actual, new_padded = front_rectangles(new_xy, new_extent)
    _replace(definition, terminal + 709, old_padded, new_padded)
    for at in (terminal + 741, terminal + 1291):
        _replace(definition, at, old_actual, new_actual)
    move_center_marks(definition, data, plane, outer, old_xy, new_xy, old_scale, new_scale,
                      retain_model=retain_model)
    return old_xy, new_xy, old_extent, new_extent


def move(header, definition, data, view_xy_mm, *, view_scale=None):
    """Apply a single Front view edit to the header and geometry."""
    old_scale = data.view_scale
    new_scale = old_scale if view_scale is None else view_scale
    header, definition = bytearray(header), bytearray(definition)
    plane, relations, sketch = (drawing.unique(definition, drawing.declaration(name)) for name in
                                 ("moDrawingRefPlnData_c", "moRelMgr_c", "uoSketch"))
    terminal = relations - COMMON_SUFFIX_SIZE
    old_xy, new_xy, old_extent, new_extent = _move_projection(definition, data, plane, terminal, view_xy_mm, new_scale)
    original = front_header_summary(old_xy, old_extent)
    updated = front_header_summary(new_xy, new_extent)
    _move_summary(header, False, data.model_leaf, original, updated)
    _move_summary(definition, True, data.model_leaf, original, updated)
    owner, = unpack_from("<I", definition, sketch + 14)
    if owner == 13:
        _replace(definition, sketch + 19, (*old_xy, 0., old_scale), (*new_xy, 0., new_scale))
    else:
        drawing.require(owner == 6 and unpack_from("<4d", definition, sketch + 19) == (0., 0., 0., .5),
                        "The final sketch does not belong to the Front view or sheet")
    return bytes(header), bytes(definition)


def move_two_view_front(definition, data, view_xy_mm, *, view_scale=None, projected=False):
    """Edit Front geometry before the separately owned Top record."""
    front = data.front
    new_scale = front.view_scale if view_scale is None else view_scale
    plane = drawing.unique(definition, drawing.declaration("moDrawingRefPlnData_c"))
    front_axis = drawing.unique(definition, _wide_token("*Front")) + 4
    _, front_end = drawing._wide(definition, front_axis - 4)
    top_object = front_end + 13
    # The shared sheet trailer follows Top. Front's plane terminal ends at
    # its own counted orientation, so the relation manager cannot locate it.
    terminal = front_axis - 1365
    sketch = drawing.unique(definition, drawing.declaration("uoSketch"))
    marker = drawing.declaration("moUnfoldedView") if projected else pack("<H", 0x8093)
    drawing.require(plane + 820 < terminal < front_axis < top_object < sketch
                    and definition[front_end:top_object] == bytes(9) + pack("<I", 1)
                    and definition.startswith(marker, top_object)
                    and unpack_from("<I", definition, sketch + 14)[0] == data.top.object_id + 2,
                    "Expected the native Top and its owned sketch")
    result = bytearray(definition)
    _move_projection(result, front, plane, terminal, view_xy_mm, new_scale, retain_model=True)
    return bytes(result)
