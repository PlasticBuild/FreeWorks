# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the qualified composed bracket's rectangular and circular sketch records."""

from dataclasses import dataclass
from math import hypot, isclose, isfinite
import re
from struct import pack_into, unpack_from


DEFAULT_PROFILE = (.030, .020, .015, .010, .003)
POINT_XY = b'\x1e\x00'


def validate_profile(profile):
    values = tuple(profile)
    if len(values) != 5 or not all(map(isfinite, values)):
        raise ValueError('Expected finite width, height, bore centre X/Y and radius in metres')
    width, height, x, y, radius = values
    if not (radius > 0 and min(x, width - x, y, height - y) - radius > 1e-6):
        raise ValueError('The circular bore must clear all four rectangle edges by more than 1 µm')
    return values


def profiles_equal(first, second):
    return all(isclose(a, b, rel_tol=1e-12, abs_tol=1e-14) for a, b in zip(first, second, strict=True))


def _name_token(label):
    encoded = label.encode('utf-16-le')
    return b'\xff\xfe\xff' + bytes((len(encoded) // 2,)) + encoded


def _name_records(payload, label):
    token = _name_token(label)
    index = -1
    while (index := payload.find(token, index + 1)) >= 0:
        if index >= 2 and payload[index - 1] & 0x80:
            yield index - 2, index + len(token)


def _owner(payload, label, identity):
    hits = [start for start, end in _name_records(payload, label)
            if end + 12 <= len(payload) and unpack_from('<I', payload, end + 8)[0] == identity]
    if len(hits) != 1:
        raise ValueError(f'Expected one native {label} owner {identity}')
    return hits[0]


def copy_drive_offsets(history):
    owner = _owner(history, 'Control-copy', 47)
    offsets = (owner + 1969, owner + 3709, owner + 5449)
    for axis, value_offset in enumerate(offsets, 1):
        name_offsets = {start for start, _ in _name_records(history, f'D{axis}')}
        if (value_offset - 32 not in name_offsets or value_offset + 15 > len(history)
                or unpack_from('<I', history, value_offset + 11)[0] != 43 + axis):
            raise ValueError(f'Expected one native Copy D{axis} drive')
    return offsets


def _validate_scalar(payload, offset, label, identity):
    at = offset - 32
    tag, tag_distance = (b'sgPntPntVertDist', 83) if identity == 27 else (b'sgPntPntHorDist', 59)
    declaration = b'\xff\xff\x01\x00' + bytes((len(tag), 0)) + tag
    if (at < 0 or offset + 15 > len(payload) or not payload.startswith(_name_token(label), at + 2)
            or not payload[at + 1] & 0x80 or unpack_from('<I', payload, offset + 11)[0] != identity
            or not payload.startswith(declaration, offset - tag_distance)
            or payload[offset + 29:offset + 38] != bytes.fromhex('000001000000020000')):
        raise ValueError(f'Native driving {label} identity {identity} was not found')


@dataclass(frozen=True)
class ProfileLayout:
    rectangle: int
    pad: int
    bore: int
    cut: int

    @property
    def width(self):
        return self.rectangle + 2067

    @property
    def height(self):
        return self.rectangle + 1907

    @property
    def center(self):
        return self.bore + 259

    @property
    def radial_point(self):
        return self.bore + 401


def profile_layout(history):
    layout = ProfileLayout(_owner(history, 'Sketch1', 26), _owner(history, 'Boss-Extrude1', 34),
                           _owner(history, 'Sketch2', 35), _owner(history, 'Cut-Extrude1', 42))
    if not layout.rectangle < layout.pad < layout.bore < layout.cut:
        raise ValueError('Unexpected native bracket profile order')
    _validate_scalar(history, layout.height, 'D1', 27)
    _validate_scalar(history, layout.width, 'D2', 28)
    if any(history[at - 2:at] != POINT_XY or at + 16 > layout.cut
           for at in (layout.center, layout.radial_point)):
        raise ValueError('Circular sketch centre and radial records do not match the native layout')
    return layout


def _profile(history, layout):
    width = unpack_from('<d', history, layout.width)[0]
    height = unpack_from('<d', history, layout.height)[0]
    x, y = unpack_from('<2d', history, layout.center)
    rim_x, rim_y = unpack_from('<2d', history, layout.radial_point)
    return validate_profile((width, height, x, y, hypot(rim_x - x, rim_y - y)))


def read_profile_history(history):
    """Return the two upstream sketch dimensions and native bore in SI units."""
    return _profile(history, profile_layout(history))


RECTANGLE_CARRIERS = (
    ((437, 761, 2067, 4828, 4852, 4998, 5022), ((2139, 1), (2163, 1), (2336, -1))),
    ((445, 607, 1907, 3371, 3395, 3533, 3557), ((2147, 1), (2171, 1), (2352, -1))),
)


def _set_distance(payload, offset, old, new):
    current = unpack_from('<d', payload, offset)[0]
    if not isclose(current, old, rel_tol=1e-12, abs_tol=1e-14):
        raise ValueError(f'Native profile-linked distance at stream offset {offset} differs from its owner')
    if old != new:
        pack_into('<d', payload, offset, new)


def read_rectangle_history(history):
    rectangle = _owner(history, 'Sketch1', 26)
    pad = _owner(history, 'Boss-Extrude1', 34)
    if not rectangle < pad:
        raise ValueError('Unexpected native rectangle and Pad order')
    layout = ProfileLayout(rectangle, pad, 0, 0)
    _validate_scalar(history, layout.height, 'D1', 27)
    _validate_scalar(history, layout.width, 'D2', 28)
    width, height = (unpack_from('<d', history, offset)[0] for offset in (layout.width, layout.height))
    return layout, (width, height)


def transform_rectangle_history(history, layout, before, after, *, pad_shift=0):
    output = bytearray(history)
    for axis, (rectangle, pad) in enumerate(RECTANGLE_CARRIERS):
        for delta in rectangle:
            _set_distance(output, layout.rectangle + delta, before[axis], after[axis])
        for delta, sign in pad:
            _set_distance(output, layout.pad + delta + pad_shift, before[axis] * sign, after[axis] * sign)
    return output


def transform_profile_history(history, previous_profile, profile, *, layout=None):
    """Write upstream sketch drives and the associated native pad records."""
    before, after = validate_profile(previous_profile), validate_profile(profile)
    layout = profile_layout(history) if layout is None else layout
    if not profiles_equal(_profile(history, layout), before):
        raise ValueError('Upstream sketch does not match the expected previous profile')
    output = transform_rectangle_history(history, layout, before, after)

    old_center = unpack_from('<2d', history, layout.center)
    old_radial = unpack_from('<2d', history, layout.radial_point)
    old_radius = hypot(old_radial[0] - old_center[0], old_radial[1] - old_center[1])
    if before[2:] != after[2:]:
        new_center = after[2:4]
        new_radial = tuple(new_center[i] + (old_radial[i] - old_center[i]) * after[4] / old_radius for i in range(2))
        pack_into('<2d', output, layout.center, *new_center)
        pack_into('<2d', output, layout.radial_point, *new_radial)
    output = bytes(output)
    if not profiles_equal(_profile(output, layout), after):
        raise ValueError('Updated native profile failed typed readback')
    return output


# The Copy annotation uses a weighted section point, with separate views of the
# pre- and post-translation coordinates. Record offsets are relative to D1–D3.
COPY_ANCHOR_CARRIERS = (
    ((31, 0, False, -1), (55, 0, True, 1), (228, 0, False, 1),
     (39, 1, False, 1), (63, 1, False, 1), (244, 1, False, -1)),
    ((31, 0, True, 1), (55, 0, True, 1), (244, 0, True, 1),
     (39, 1, False, 1), (63, 1, True, 1), (228, 1, False, -1)),
    ((31, 0, True, 1), (55, 0, True, 1), (244, 0, True, -1),
     (39, 1, True, 1), (63, 1, True, 1), (236, 1, True, 1)),
)


def copy_profile_anchor(profile):
    width, height, x, y, _ = profile
    return tuple(size / 2 if center == size / 2 else (3 * size + center) / 7
                 for size, center in ((width, x), (height, y)))


def _copy_display(anchor, translation, axis, translated, sign):
    value = anchor[axis] * (-1 if axis == 0 and translated else 1)
    return sign * (value + (translation[axis] if translated else 0.))


def transform_copy_anchors(history, scalar_offsets, previous_profile, profile, previous_translation, translation):
    """Write the profile-dependent X/Y anchors of the three Copy dimensions."""
    before, after = map(copy_profile_anchor, (previous_profile, profile))
    output = bytearray(history)
    for origin, rows in zip(scalar_offsets, COPY_ANCHOR_CARRIERS, strict=True):
        for delta, *coordinates in rows:
            old = _copy_display(before, previous_translation, *coordinates)
            new = _copy_display(after, translation, *coordinates)
            _set_distance(output, origin + delta, old, new)
    return bytes(output)


def transform_motion_presentation(history, move_scalar_offsets, old_profile, profile, old_translation, translation,
                                  old_depth, depth):
    """Return the history with measured X/Y profile anchors and editable Z callout."""
    output = bytearray(transform_copy_anchors(history, move_scalar_offsets, old_profile, profile,
                                              old_translation, translation))
    _set_distance(output, move_scalar_offsets[2] + 71, old_translation[2] + old_depth / 2,
                  translation[2] + depth / 2)
    return bytes(output)


SKETCH_XML = re.compile(rb'(<Sketch\b(?=[^>]*\bid="26")(?=[^>]*\bName="Sketch1")[^>]*>)([^<]*(?:<(?!/Sketch\b)[^>]*>[^<]*)*)(</Sketch>)')


def rewrite_profile_index(payload, profile):
    width, height, *_ = validate_profile(profile)
    return rewrite_rectangle_index(payload, width, height)


def rewrite_rectangle_index(payload, width, height):
    def render(match):
        fields = match[2]
        for name, value in ((b'D1', height), (b'D2', width)):
            pattern = rb'(<Dimension Name="' + name + rb'">)[^<]*(</Dimension>)'
            display = f'{value / .0254:.2f}'.rstrip('0').rstrip('.').encode('ascii')
            fields, count = re.subn(pattern, lambda row: row[1] + display + row[2], fields)
            if count != 1:
                raise ValueError(f'Missing or duplicated Sketch1 display dimension {name!r}')
        return match[1] + fields + match[3]

    output, count = SKETCH_XML.subn(render, payload)
    if count != 1:
        raise ValueError('Expected one editable Sketch1 keyword record')
    return output
