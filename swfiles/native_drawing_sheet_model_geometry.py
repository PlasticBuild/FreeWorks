# SPDX-License-Identifier: LGPL-2.1-or-later
"""Measure and rewrite the model-space fields of a shared two-sheet cylinder."""

from dataclasses import dataclass
from math import hypot, isclose, isfinite
from struct import pack, unpack_from


DEFINITION = 'Contents/Definition'
DISPLAY = 'Contents/DisplayLists'
FRONT = '*Front'.encode('utf-16-le')
DRAWING_CLASS = b'\xff\xff\x01\0\x0b\0moDrawing_c'
VIEW_CLASS = b'\xff\xff\x01\0\x0e\0moAbsoluteView'
DISPLAY_PREFIX = 'UOUS'.encode('utf-16-le') + pack('<2I', 80, 4)


@dataclass(frozen=True)
class Field:
    stream: str
    offset: int
    label: str
    previous: bytes
    updated: bytes


@dataclass(frozen=True)
class View:
    name: str
    identity: int
    orientation: int
    configuration_bounds: int
    local_bounds: int
    display_bounds: int
    rim_points: tuple[int, ...]
    rim_scalars: tuple[int, ...]


@dataclass(frozen=True)
class Geometry:
    radius_mm: float
    depth_mm: float
    views: tuple[View, ...]


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def near(left, right):
    return isclose(left, right, rel_tol=0., abs_tol=1e-12)


def offsets(data, word):
    result = []
    pos = data.find(word)
    while pos >= 0:
        result.append(pos)
        pos = data.find(word, pos + len(word))
    return result


def counted(text):
    raw = text.encode('utf-16-le')
    return b'\xff\xfe\xff' + bytes((len(raw) // 2,)) + raw


def vector(radius, depth):
    return 0., 0., depth/2, radius, radius, depth, -radius, -radius, 0., hypot(radius, radius, depth/2)


def doubles(data, offset, count):
    require(0 <= offset <= len(data) - 8 * count, 'A model-space field is outside its owning stream')
    return unpack_from(f'<{count}d', data, offset)


def _equal(actual, expected):
    return all(near(a, b) for a, b in zip(actual, expected, strict=True))


def _owner(data, name, identity, before):
    marker = counted(name)
    refs = [at for at in offsets(data, marker) if at + len(marker) < before and
            data[at + len(marker):at + len(marker) + 20] == pack('<dII', 2., identity, 0) + b'\xff\xfe\xff\0']
    require(len(refs) == 1, f'No unique model-space view owner {name}/{identity}')
    return refs[0]


def _locate(streams):
    from .native_drawing_sheets import note_length_changes, read_sheets

    require('_MO_VERSION_17000/History' in streams and {DEFINITION, DISPLAY} <= streams.keys(),
            'Expected measured native drawing geometry streams')
    definition, display = streams[DEFINITION], streams[DISPLAY]
    note_changes = note_length_changes(read_sheets(streams))
    display_shift = 6 * sum(note_changes)
    require(definition.startswith(DRAWING_CLASS, 36) and len(display) == 7095 + display_shift,
            'Unmeasured drawing geometry envelope')
    axes = offsets(definition, FRONT)
    buckets = [at + len(DISPLAY_PREFIX) for at in offsets(display, DISPLAY_PREFIX)]
    require(len(axes) == 2 and axes[1] - axes[0] == 10037 + 44 * note_changes[1]
            and buckets == [4807 + display_shift, 6034 + display_shift],
            'The expected two measured Front geometry scopes are absent')
    require(len(offsets(definition, VIEW_CLASS)) == 1, 'Expected the original typed Front declaration and alias')
    views = []
    for index, (axis, bucket) in enumerate(zip(axes, buckets, strict=True)):
        name, identity = ('Drawing View1', 11) if index == 0 else ('Drawing View2', 22)
        at = _owner(definition, name, identity, axis)
        configuration = axis - (6364 if index == 0 else 5813)
        local = axis - 410
        radius_slots = (-4746, -4722, -4052) if index == 0 else (-4697, -4673, -4027)
        # The repeated rim points each end before their independent paper transform.
        depth_slots = (-5667, -4634, -4485) if index == 0 else (-5210, -4585, -4436)
        family, configuration_cookie = unpack_from('<2I', definition, configuration + 82)
        require(at < configuration < local < axis and family == 3 and 0 < configuration_cookie < 1024
                and definition.startswith(counted('Default'), configuration + 90)
                and definition[local - 4:local] == pack('<I', 113)
                and display[bucket + 652:bucket + 660] == pack('<d', -1.),
                f'Unexpected source framing in {name}')
        views.append(View(name, identity, axis, configuration, local, bucket + 660,
                          tuple(axis + offset - 16 for offset in depth_slots),
                          tuple(axis + offset for offset in radius_slots)))
    return tuple(views)


def inspect(streams):
    """Derive editable model dimensions from all six independently owned bounds."""
    views = _locate(streams)
    first = doubles(streams[DEFINITION], views[0].configuration_bounds, 10)
    radius, depth = first[3], first[5]
    require(isfinite(radius) and isfinite(depth) and .009 - 1e-12 <= radius <= .0125 + 1e-12
            and .012 - 1e-12 <= depth <= .018 + 1e-12, 'Unsupported shared cylinder radius or Pad depth')
    for view in views:
        validate_view(streams, view, radius, depth)
    return Geometry(1000 * radius, 1000 * depth, views)


def validate_view(streams, view, radius, depth):
    expected = vector(radius, depth)
    for stream, offset in ((DEFINITION, view.configuration_bounds), (DEFINITION, view.local_bounds),
                           (DISPLAY, view.display_bounds)):
        require(_equal(doubles(streams[stream], offset, 10), expected), 'Conflicting linked cylinder bounds')
    points = tuple(doubles(streams[DEFINITION], at, 3) for at in view.rim_points)
    require(all(_equal(point, points[0]) for point in points) and near(hypot(*points[0][:2]), radius)
            and near(points[0][2], depth), 'Conflicting model-space rim points')
    require(all(near(doubles(streams[DEFINITION], at, 1)[0], radius) for at in view.rim_scalars),
            'The source view rim radius copies disagree')


def plan(streams, radius_mm, depth_mm):
    """Return sparse model edits. Paper placement fields and VBLists are separate."""
    require(isfinite(radius_mm) and isfinite(depth_mm) and 9. <= radius_mm <= 12.5 and 12. <= depth_mm <= 18.,
            'Choose a test cylinder with R9 to 12.5 mm and Pad 12 to 18 mm')
    source = inspect(streams)
    before = source.radius_mm / 1000, source.depth_mm / 1000
    target = radius_mm / 1000, depth_mm / 1000
    if _equal(before, target):
        return ()
    return tuple(field for view in source.views for field in plan_view(streams, view, before, target))


def plan_view(streams, view, before, target):
    if _equal(before, target):
        return ()
    updated = []

    def add(stream, offset, label, values):
        for index, value in enumerate(values):
            at = offset + index * 8
            previous = streams[stream][at:at + 8]
            proposed = pack('<d', value)
            if not near(unpack_from('<d', previous)[0], value):
                updated.append(Field(stream, at, label, previous, proposed))

    for stream, offset in ((DEFINITION, view.configuration_bounds), (DEFINITION, view.local_bounds),
                           (DISPLAY, view.display_bounds)):
        add(stream, offset, 'linked model bounds', vector(*target))
    x, y, _ = doubles(streams[DEFINITION], view.rim_points[0], 3)
    for offset in view.rim_points:
        add(DEFINITION, offset, 'model-space top rim anchor', (x / before[0] * target[0],
                                                               y / before[0] * target[0], target[1]))
    for offset in view.rim_scalars:
        add(DEFINITION, offset, 'model-space rim radius', (target[0],))
    return tuple(updated)


def apply(streams, fields):
    """Apply model and optional other disjoint byte spans to their original streams."""
    members, last = {}, {}
    for field in sorted(fields, key=lambda item: (item.stream, item.offset)):
        source = streams[field.stream]
        end = field.offset + len(field.previous)
        require(last.get(field.stream, 0) <= field.offset and end <= len(source)
                and len(field.previous) == len(field.updated) == 8 and source[field.offset:end] == field.previous,
                f'Conflicting model-space patch in {field.stream} at {field.offset}')
        if field.stream not in members:
            members[field.stream] = bytearray(source)
        members[field.stream][field.offset:end] = field.updated
        last[field.stream] = end
    return {name: bytes(data) for name, data in members.items()}
