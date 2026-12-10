# SPDX-License-Identifier: LGPL-2.1-or-later
"""Plan paper changes by separately qualified sheet-view/model ownership."""

from dataclasses import dataclass, replace
from math import hypot, isfinite
from struct import pack, unpack_from

from . import native_drawing_sheet_positions as position
from .native_drawing_sheet_model_geometry import Field, apply

DEFINITION, DISPLAY, HEADER = position.DEFINITION, position.DISPLAY, position.HEADER


@dataclass(frozen=True)
class Binding:
    view: object
    model: str
    radius_m: float
    depth_m: float
    rim_origin: int | None = None
    paper_rim_copies: tuple[int, ...] = ()
    model_z_origin: float | None = None
    arm_extents: tuple[tuple[int, int], ...] = ()
    symbol_depths: tuple[int, ...] = ()


@dataclass(frozen=True)
class ModelEdit:
    radius_m: float
    depth_m: float
    model_radius_m: float


def _bound(ordinal, center, pad):
    return center - ordinal - pad, center + ordinal + pad


def _geometry(binding, shape, center, source_definition):
    view = replace(binding.view, x_m=center[0], y_m=center[1], radius_m=shape.radius_m, label_slots=())
    relative = view.scale * shape.radius_m
    for axis, coordinate in enumerate(center):
        definition = position._definition_positions(view, coordinate, axis=axis)
        display = position._display_positions(view, coordinate, axis=axis)
        low, high = _bound(relative, coordinate, position.OUTLINE_MARGIN)
        for offset, value in zip((-656, -640), (low, high), strict=True):
            definition[view.orientation + offset + 8*axis] = value
        for offset, value in zip((562, 578), (low, high), strict=True):
            display[view.display_start + offset + 8*axis] = value
        for offset, value in definition.items():
            yield DEFINITION, offset, value, 'view projection'
        for offset, value in display.items():
            yield DISPLAY, offset, value, 'view display'

    if binding.rim_origin is not None:
        x, y, height = unpack_from('<3d', source_definition, binding.rim_origin)
        check = position.require
        check(abs(hypot(x, y) - binding.radius_m) < 1e-12 and abs(height - binding.depth_m) < 1e-12
              and binding.model_z_origin is not None and len(binding.paper_rim_copies) == 3,
              'The qualified view-local model attachment changed')
        projected = (center[0] + view.scale * (x / binding.radius_m * shape.model_radius_m),
                     center[1] + view.scale * (y / binding.radius_m * shape.model_radius_m),
                     view.scale * (shape.depth_m - binding.model_z_origin))
        for at in binding.paper_rim_copies:
            for index, value in enumerate(projected):
                yield DEFINITION, at + 8*index, value, 'view rim attachment'
        for at, sign in binding.arm_extents:
            yield DEFINITION, at, sign * (shape.radius_m + .0025), 'local outer symbol arm'
        for at in binding.symbol_depths:
            position.check(source_definition, at - 16, 0, 0)
            yield DEFINITION, at, shape.depth_m - binding.model_z_origin, 'local symbol depth position'


def _fit(view, radius, center):
    x, y = center
    rim = view.scale * radius
    padding = position.OUTLINE_MARGIN
    left, right = _bound(rim, x, padding)
    low, high = _bound(rim, y, padding)
    return x, y, 0., right, high, 0., left, low, 0., hypot(rim + padding, rim + padding)


def locate_fit(streams, active):
    """Confirm both fit copies using the selected view's own radius and center."""
    header, definition = streams[HEADER], streams[DEFINITION]
    head = len(header) - 160
    position.require(header[6:16] == b'moHeader_c' and head >= 16,
                        'Unsupported selected-sheet header layout')
    view = active.view
    fit = _fit(view, active.radius_m, (view.x_m, view.y_m))
    position.check(header, head, *fit)
    anchor = header[head:head + 80]
    copies = position.positions(definition, anchor, end=view.orientation)
    position.require(copies == [head + 53] and definition[head+53:head+133] == anchor,
                        'The selected fit does not have its measured embedded header counterpart')
    return {HEADER: head, DEFINITION: copies[0]}


def _rows(streams, bindings, active_id, fit, *, targets=None, placements=None):
    models = {} if targets is None else targets
    locations = {} if placements is None else placements
    active = None
    for binding in bindings:
        view = binding.view
        shape = models.get(binding.model, ModelEdit(binding.radius_m, binding.depth_m, binding.radius_m))
        center = locations.get(view.view_id, (view.x_m, view.y_m))
        yield from _geometry(binding, shape, center, streams[DEFINITION])
        if view.view_id == active_id:
            active = _fit(view, shape.radius_m, center)
    position.require(active is not None, 'The selected sheet view owner is missing')
    for stream, start in fit.items():
        for index, value in enumerate(active):
            yield stream, start + 8*index, value, 'selected sheet fit'


def plan(streams, bindings, active_id, active_fit, *, targets=None, placements=None):
    """Compute disjoint edits from a caller's independently verified view bindings.

    Radii, depths, and centers are in metres. Bindings are an explicit input so
    an unrelated role or model cannot be inferred from a similar cached radius.
    """
    targets = {} if targets is None else targets
    placements = {} if placements is None else placements
    check = position.require
    check(len(bindings) == 2 and len({b.view.view_id for b in bindings}) == len({b.view.page for b in bindings}) == 2,
          'Expected one qualified view owner on each of the two sheets')
    check(targets.keys() <= {binding.model for binding in bindings}
          and placements.keys() <= {binding.view.view_id for binding in bindings}, 'Unknown view edit or model binding')
    check(all(all(isfinite(value) and value > 0 for value in (shape.radius_m, shape.model_radius_m, shape.depth_m))
              and abs(shape.radius_m - shape.model_radius_m) < 1e-12 for shape in targets.values()),
          'Invalid edited model dimensions')
    check(all(len(center) == 2 and all(isfinite(value) for value in center) for center in placements.values()),
          'Invalid paper center')
    rows = _rows(streams, bindings, active_id, active_fit)
    updated = _rows(streams, bindings, active_id, active_fit, targets=targets, placements=placements)
    changes = []
    for (name, offset, old, role), (other, target, new, purpose) in zip(rows, updated, strict=True):
        check((name, offset, role) == (other, target, purpose), 'Paper role changed during planning')
        position.check(streams[name], offset, old)
        if old != new:
            changes.append(Field(name, offset, role, streams[name][offset:offset + 8], pack('<d', new)))
    result = tuple(changes)
    apply(streams, result)
    return result

