# SPDX-License-Identifier: LGPL-2.1-or-later
"""Measured stock 17000 direct sketch-axis layout for an editable revolve."""

from math import hypot, isclose, isfinite
from struct import pack, unpack_from


def _decl(name):
    encoded = name.encode('ascii')
    return b'\xff\xff\x01\x00' + pack('<H', len(encoded)) + encoded


LINE_REF = _decl('moLineRef_w')
INLINE_COMPONENT = _decl('moCompSketchEntHandle_c')
LINE_DECL = _decl('sgLineHandle')
REVOLUTION = _decl('moRevolution_c')
REV_CUT = _decl('moRevCut_c')
END_SPEC = _decl('moRevEndSpec_c') + pack('<I24x2d8x', 1, .01, .01)
VERSION = 17000
AXIS_FRAME_LEN = 352
POINT_PREFIX = bytes.fromhex('00 00 00 00 fe ff ff ff')


class StockAxisConflict(ValueError):
    """A measured native sketch-axis selection failed to resolve to its own geometry."""


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _bounded_frame(payload, owner, end, classes, axis_offset=None):
    from .operations import _name_trailer
    axes = [at for at, label in classes if owner.offset < at < end and label == 'moLineRef_w']
    if axis_offset is None:
        _check(len(axes) == 1, 'Expected one stock native line reference')
        axis_offset = axes[0]
    start = axis_offset
    declared = axes == [start]
    record_size = AXIS_FRAME_LEN if declared else 4 + 233 + 1 + 2 + len(END_SPEC) - len(_decl('moRevEndSpec_c'))
    _check(start >= owner.offset + 21 and start + record_size <= end, 'Truncated stock native line reference')
    prefix = payload[start-21:start]
    list_token, reserved, item_count, live_flag = unpack_from('<HHII', prefix, 9)
    _check(prefix[:9] == bytes(9) and list_token & 0x8000 and list_token != 0xffff
           and (reserved, item_count, live_flag) == (0, 3, 1),
           'Unexpected stock revolve turn or list frame')
    if declared:
        frame = payload[start:start + AXIS_FRAME_LEN]
        _check(frame[:46] == LINE_REF + INLINE_COMPONENT and frame[279:] == b'\x00' + END_SPEC,
               'Unexpected stock component-handle or end-spec declaration')
        owner_class = REVOLUTION
    else:
        # The later Cut reuses the three class declarations of the earlier boss.
        token, component = unpack_from('<HH',payload,start)
        _check(not axes and 0x8000 < token < 0xfff8 and component == token + 2
               and any(label == 'moLineRef_w' and at < owner.offset for at,label in classes),
               'Unbound native revolve line reference')
        body = payload[start+4:start+237]
        suffix = b'\x00' + pack('<H', token+6) + END_SPEC[len(_decl('moRevEndSpec_c')):]
        _check(payload.startswith(suffix,start+237), 'Unbound native revolve end specification')
        frame = LINE_REF + INLINE_COMPONENT + body + b'\x00' + END_SPEC
        owner_class = REV_CUT
    unit, = unpack_from('<H', frame, 46)
    cached, = unpack_from('<I', frame, 163)
    feature = owner.offset - len(owner_class)
    trailer = _name_trailer(payload, owner)
    _check(feature >= 0 and trailer is not None and trailer + 46 <= start
           and payload[feature:owner.offset] == owner_class, 'Unrecognized stock axis owner')
    _check(unit & 0x8000 and unit != 0xffff
           and frame[48:131] == pack('<H41x16s20xI', 2, b'\xff' * 16, VERSION)
           and frame[143:163] == pack('<i4I', -1, 0, 1, 1, 0)
           and frame[167:223] == pack('<12xiiiII12xi8x', -12345, -12345, -12345, 0, VERSION, -1),
           'Unmeasured stock handle body or version')
    if not 0 < cached <= 0xFFFF or unpack_from('<I', payload, trailer + 42) != (cached + 1,):
        raise StockAxisConflict('Stock axis revision disagrees with its owning revolve')
    return start, frame, cached


def _endpoint(payload, start, end, handle, selector):
    _check(end - start in (152, 156), 'Unexpected stock construction endpoint record size')
    coordinate_role, x, y, locus, count = unpack_from('<HddHH', payload, start + 64)
    _check((coordinate_role, locus, count) == (30, 0, 1)
           and unpack_from('<HHii', payload, start + 86) == (handle, selector, -1, 0)
           and payload[start + 98:start + 106] == POINT_PREFIX
           and payload[start + 106:start + 142] == bytes(36),
           'Stock construction endpoint lost the reciprocal line handle')
    return x, y, 0.


def read_stock_axis(payload, owner, end, names, classes, sw_version, sketch_markers, *, axis_offset=None):
    """Return the backed stock axis and exact line/point records for investigation."""
    _check(sw_version in (None, VERSION) and owner.object_id is not None, 'Unmeasured stock revolve archive or owner')
    start, frame, cached = _bounded_frame(payload, owner, end, classes, axis_offset)
    try:
        return _resolve_stock_axis(payload, owner, names, sketch_markers, start, frame, cached)
    except ValueError as exc:
        raise StockAxisConflict(str(exc)) from exc


def has_stock_axis_frame(payload, owner, end, classes, axis_offset):
    """Recognize a fully framed stock selector even when another turn site also exists."""
    try:
        _bounded_frame(payload, owner, end, classes, axis_offset)
    except StockAxisConflict:
        return True
    except ValueError:
        return False
    return True


def _resolve_stock_axis(payload, owner, names, sketch_markers, start, frame, cached):
    profile_id, stamp, handle, selector = unpack_from('<IIHH', frame, 131)
    _check(0 < profile_id < owner.object_id and stamp != 0 and 0x8000 < handle < 0xffff and selector != 0xffff,
           'Wrong stock sketch or construction-line handle')
    profiles = [name for name in names if name.offset < owner.offset and name.object_id == profile_id]
    _check(len(profiles) == 1, 'Cannot resolve the exact prior sketch owner')
    profile = profiles[0]
    heads = [at for at in sketch_markers._record_heads(payload) if profile.offset < at < owner.offset]
    candidates = [curve for at, curve in sketch_markers._framed_curves(payload, range(profile.offset + 1, owner.offset)).items()
                  if profile.offset < at < owner.offset and curve.layout == 'framed-line' and curve.construction]
    axis_links = pack('<HHii', handle, selector, -1, 0)
    candidates = [line for line in candidates if 0 <= min(line.start,line.end)
                  and max(line.start,line.end) < len(line.point_offsets)
                  and all(payload[line.point_offsets[i]+86:line.point_offsets[i]+98] == axis_links
                          for i in (line.start,line.end))]
    _check(len(candidates) == 1, 'Expected one referenced construction line in the selected native sketch')
    line = candidates[0]
    line_start = line.offset
    points = line.point_offsets
    _check(tuple(heads[:len(points)]) == points and line.start != line.end
           and unpack_from('<H', payload, line_start + 37)[0] == 12
           and (line_start + 104 not in heads or unpack_from('<ii', payload, line_start + 96) == (selector, 1))
           and (payload.startswith(LINE_DECL,points[0]+86) or payload.startswith(pack('<H',handle),points[0]+86)),
           'Wrong stock construction roster or extended line handle trailer')
    point_offsets = (points[line.start], points[line.end])
    _check(tuple(at for at in points if payload[at+86:at+98] == axis_links) == point_offsets,
           'Ambiguous or missing stock construction endpoint backlinks')
    endpoints = tuple(_endpoint(payload, at, heads[heads.index(at) + 1], handle, selector) for at in point_offsets)
    length, *values = unpack_from('<7d', frame, 223)
    origin, direction = values[:3], values[3:]
    _check(all(isfinite(value) for value in (length, *origin, *direction)) and length > 0
           and isclose(hypot(*direction), 1., abs_tol=1e-10, rel_tol=0), 'Invalid stock line length or direction')
    terminal = [point + length * unit for point, unit in zip(origin, direction, strict=True)]
    for actual, expected in zip(endpoints, (origin, terminal), strict=True):
        _check(all(isclose(a, b, abs_tol=1e-12, rel_tol=0) for a, b in zip(actual, expected, strict=True)),
               'Stock frame does not geometrically agree with its two referenced endpoints')
    return {'profile': profile.value, 'profile_id': profile_id, 'entity_index': selector,
            'origin_mm': [v*1000 for v in origin], 'direction': direction, 'length_mm': length*1000,
            'end_mm': [v*1000 for v in endpoints[1]], 'points': point_offsets, 'line': line_start,
            'axis_frame': start, 'axis_cache': cached, 'reverse': False}
