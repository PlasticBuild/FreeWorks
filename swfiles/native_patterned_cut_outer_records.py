# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget the measured undimensioned Sketch1 cylinder profile and its support records."""

from dataclasses import dataclass
from math import atan2, isfinite, radians
import re
from struct import pack_into, unpack_from

from .native_patterned_cut_fillet_records import declare as class_record, near, need, owner
from .sldtree.archive import read_names, read_scalars
from .sldtree.sketch_markers import read_marker_sketches


RF = 'Contents/Config-0-ResolvedFeatures'
PMI = 'Contents/PMISemanticDataDB'
KEYWORDS = 'swXmlContents/KeyWords'
BOSS_RADII = ((31, 1), (55, 1), (228, -1))
FILLET_RADII = ((31, 1), (55, 1), (180, -1), (985, -1), (1009, -1))
PLANES = (((287, -1), (295, 1), (434, 1), (442, -1), (450, 1), (458, -1)),
          ((283, -1), (477, 1), (485, -1)), ((295, 1), (497, 1), (505, -1)))
MIRROR = ((965, 1), (973, -1))
INDEX = re.compile(rb'<Sketch id="26" Name="Sketch1" Dissectable="true"\s*/>')


@dataclass(frozen=True)
class Outer:
    value_m: float
    seam_at: int
    boss_at: int
    fillet_at: int
    fillet_m: float
    plane_owners: tuple[int, int, int]
    mirror_owner: int
    hidden_values_m: tuple[float, ...]


def hidden_outer_dimensions(history, names, scalars):
    """Bind stale solver records without treating them as driving dimensions."""
    first = owner(names, 26, 'Sketch1')
    limit = owner(names, 32, 'Boss-Extrude1')
    group = {item.offset: item.value for item in names if first < item.offset < limit}
    items = [item for item in scalars if item.name_offset in group]
    if not items:
        need('D1' not in group.values() and class_record('sgCircleDim') not in history[first:limit],
             'The original Sketch1 has an unmeasured dimension record')
        return ()
    need(len(items) in (1, 2) and tuple(group.values()).count('D1') == len(items),
         'Unexpected extra Sketch1 dimension records')
    need(history.startswith(class_record('sgCircleDim'), first+1119)
         and history.startswith(class_record('moLengthParameter_c'), first+1140)
         and history.startswith(class_record('sgEntHandle'), first+1252), 'Unexpected initial Sketch1 solver record')
    if len(items) == 2:
        need(history.startswith(bytes.fromhex('d88000000000da800480fffeff0244003100'), first+1315),
             'Unexpected repeated Sketch1 solver record')
    need(all(dimension.object_id == 52+index and group[dimension.name_offset] == 'D1'
             and (dimension.name_offset-first, dimension.offset-first) == (1165+158*index, 1197+158*index)
             and history[dimension.offset+30:dimension.offset+38] == b'\x00\x03\x00\x00\x00\x02\x00\x01'
             and isfinite(dimension.value) and dimension.value > 0 for index, dimension in enumerate(items)),
         'Unexpected hidden Sketch1 solver parameter')
    return tuple(dimension.value for dimension in items)


def owned_scalar(names, scalars, start, limit, object_id):
    slots = [item.offset for item in names if start < item.offset < limit and item.value == 'D1']
    matches = [item for item in scalars if item.name_offset in slots]
    need(len(slots) == len(matches) == 1 and matches[0].object_id == object_id
         and matches[0].offset-matches[0].name_offset == 32 and isfinite(matches[0].value),
         'Expected one native D1 on the measured feature')
    return matches[0]


def outer_fields(state, radius):
    extent = radius+radius*.1
    plane = [(owner_at+relative, sign*extent) for owner_at, row in zip(state.plane_owners, PLANES, strict=True)
             for relative, sign in row]
    return ([(state.boss_at+n, sign*radius) for n, sign in BOSS_RADII] + plane
            + [(state.mirror_owner+n, sign*extent) for n, sign in MIRROR]
            + [(state.fillet_at+n, sign*(radius-state.fillet_m)) for n, sign in FILLET_RADII])


def inspect_outer(streams):
    """Bind the true profile seam and dependent outer-radius records in metres."""
    need({RF, PMI, KEYWORDS} <= streams.keys(), 'Expected the measured stock part metadata')
    keywords = streams[KEYWORDS]
    need(len(INDEX.findall(keywords)) == keywords.count(b'Name="Sketch1"') == 1 and b'@Sketch1' not in streams[PMI],
         'Expected the original undimensioned Sketch1 index and PMI')
    history = streams[RF]
    names = read_names(history)
    scalars = read_scalars(history, names)
    sketch = owner(names, 26, 'Sketch1')
    boss, cut_sketch = owner(names, 32, 'Boss-Extrude1'), owner(names, 33, 'Sketch2')
    mirror, fillet = owner(names, 48, 'Mirror1'), owner(names, 50, 'Fillet1')
    need(sketch < boss < cut_sketch < mirror < fillet and history.startswith(class_record('moExtrusion_c'), boss-19)
         and history.startswith(class_record('Fillet_c'), fillet-14)
         and history.startswith(class_record('sgArcHandle'), sketch+421), 'Unexpected native circle and feature order')
    hidden = hidden_outer_dimensions(history, names, scalars)
    depth_record = owned_scalar(names, scalars, boss, cut_sketch, 27)
    fillet_record = owned_scalar(names, scalars, fillet, len(history), 49)
    pad_at, blend_at = depth_record.offset, fillet_record.offset
    alias = b'\xda\x80' if hidden else b'\x0b\x81'
    depth_class = (history.startswith(class_record('moLengthParameter_c'), pad_at-57) if not hidden
                   else history[pad_at-34:pad_at-32] == alias)
    need(depth_class and history[pad_at+11:pad_at+14] == b'\x1b\x00\x00' and pad_at+236 < cut_sketch,
         'Unexpected native blind boss support record')
    need(blend_at-fillet in (1468, 1491, 1515) and len(history)-blend_at == 2190
         and history.startswith(class_record('ThreeDRadiusDim_c'), blend_at-61)
         and history[blend_at-34:blend_at-32] == alias, 'Unexpected native top fillet placement carrier')
    radius, = unpack_from('<d', history, pad_at+31)
    need(isfinite(radius) and 0 < fillet_record.value < min(radius, depth_record.value),
         'Expected a positive boss and its fitting fillet')

    records = [record for record in read_marker_sketches(history, names, []) if record.owner_offset == sketch]
    need(len(records) == 1 and len(records[0].segments) == 1 and not any((records[0].warnings, records[0].dimensions,
                                                                         records[0].relations)),
         'Expected one measured editable undimensioned circle in Sketch1')
    segment, = records[0].segments
    seam = sketch+401
    x, y = unpack_from('<2d', history, seam)
    need(segment.get('kind') == 'arc' and segment.get('full_circle') and not segment.get('construction')
         and segment.get('center') == [0., 0., 0.] and segment.get('direction') == 1
         and segment.get('start') == segment.get('end') == [x*1000, y*1000, 0.]
         and near(segment.get('radius', 0.)/1000, radius) and near(atan2(y, x), radians(17)),
         'The exact Sketch1 point and blind boss circle disagree')
    planes = tuple(owner(names, ident, label) for ident, label in ((2, 'Front Plane'), (3, 'Top Plane'), (4, 'Right Plane')))
    need(planes[1]-planes[0] == 523 and planes[2]-planes[1] == 566
         and history.startswith(class_record('moDefaultRefPlnData_c'), planes[0]+325)
         and mirror+981 < fillet, 'Unexpected native datum or mirror display owners')
    state = Outer(radius, seam, pad_at, blend_at, fillet_record.value, planes, mirror, hidden)
    need(all(near(unpack_from('<d', history, offset)[0], value) for offset, value in outer_fields(state, radius)),
         'Dependent native radius, reference display or tangent values disagree')
    return state


def outer_replacements(streams, old_outer, new_outer_m):
    """Return an RF-only rewrite. Keep Sketch1 dimensionless in PMI and Keywords."""
    need(inspect_outer(streams) == old_outer, 'The original native outer geometry changed before write')
    need(isfinite(new_outer_m) and new_outer_m > old_outer.fillet_m, 'The outer radius must exceed its current fillet')
    if near(old_outer.value_m, new_outer_m):
        return {}
    history = bytearray(streams[RF])
    x, y = unpack_from('<2d', history, old_outer.seam_at)
    ratio = new_outer_m/old_outer.value_m
    pack_into('<2d', history, old_outer.seam_at, x*ratio, y*ratio)
    for offset, value in outer_fields(old_outer, new_outer_m):
        pack_into('<d', history, offset, value)
    changed = {RF: bytes(history)}
    actual = inspect_outer(streams | changed)
    need(actual.value_m == new_outer_m and actual.hidden_values_m == old_outer.hidden_values_m,
         'The edited outer circle failed its owner and hidden-state checks')
    return changed
