# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the measured driving Sketch2 center and its native pattern operands."""

from dataclasses import dataclass
from math import cos, hypot, isfinite, radians, sin
from struct import pack_into, unpack_from

from .native_patterned_cut_fillet_records import near, need
from .native_patterned_cut_pitch_records import inspect_pitch
from .sldtree.archive import read_names, read_scalars


RF = 'Contents/Config-0-ResolvedFeatures'
SKETCH_LANES = {(694, 2905): (946, 994, 1164), (679, 2875): (931, 979, 1149)}
OWNER_IDS = ((33, 'Sketch2'), (40, 'Cut-Extrude1'), (47, 'LPattern1'), (48, 'Mirror1'))
STORED_D4_M = .010
ARC_ANGLE = radians(17)


@dataclass(frozen=True)
class Center:
    x_m: float
    y_m: float
    sketch: int
    radial_offset: int
    pitch_offset: int
    copies: tuple[int, int, int]


def center_operands(source, radius_m, pitch_m, x_m, y_m):
    """Return the measured owned X/Y and derived coordinate words in metres."""
    sketch, radial, pattern = source.sketch, source.radial_offset, source.pitch_offset
    display_a, display_b, distance = source.copies
    pairs = ((sketch+259, x_m, y_m), (sketch+401, x_m+radius_m*cos(ARC_ANGLE), y_m+radius_m*sin(ARC_ANGLE)),
             (radial+display_a, x_m, y_m), (radial+display_b, x_m, y_m),
             (pattern-1822, x_m, y_m), (pattern+31, x_m, y_m), (pattern+55, x_m+pitch_m, y_m),
             (pattern+1455, x_m, y_m), (pattern+2951, x_m, y_m+2*STORED_D4_M))
    scalars = [(at+offset, value) for at, first, second in pairs for offset, value in ((0, first), (8, second))]
    return (*scalars, (radial+distance, hypot(x_m, y_m)), (pattern+228, -x_m), (pattern+244, y_m))


def decode(streams):
    need(RF in streams, 'Expected native history with the Sketch2 center')
    history = streams[RF]
    names = read_names(history)
    owners = []
    for ident, name in OWNER_IDS:
        items = [item for item in names if item.value == name]
        need(len(items) == 1 and items[0].object_id == ident, f'Unexpected native {name} owner')
        owners.append(items[0].offset)
    sketch, cut, pattern, mirror = owners
    need(sketch < cut < pattern < mirror and sketch+417 < cut, 'Unexpected native Sketch2 and pattern order')

    labels = {item.offset: item.value for item in names}
    scalars = read_scalars(history, names)
    driver = [item for item in scalars if sketch < item.name_offset < cut and labels[item.name_offset] == 'D1']
    need(len(driver) == 1 and driver[0].object_id == 51 and driver[0].radial_driving is True,
         'Expected the real driving Sketch2 radius D1')
    row, = driver
    relatives = SKETCH_LANES.get((row.offset-sketch, cut-sketch))
    need(relatives is not None and isfinite(row.value) and row.value > 0,
         'Unexpected native driving Sketch2 circle layout')
    for relative in (259, 401):
        need(history[sketch+relative-2:sketch+relative] == b'\x1e\0', 'Unexpected native Sketch2 point framing')
    x, y = unpack_from('<2d', history, sketch+259)
    need(isfinite(x) and isfinite(y) and x > 0, 'Expected a finite cut center offset on the positive X side')

    pitch = inspect_pitch(streams, x)
    dormant = [item for item in scalars if pattern < item.name_offset < mirror
               and item.object_id == 44 and labels[item.name_offset] == 'D4']
    need(len(dormant) == 1 and dormant[0].offset-pitch.offset == 3232 and near(dormant[0].value, STORED_D4_M),
         'Unexpected dormant pattern display placement')
    anchor = pitch.offset
    null = bytes(8)
    need(all(history[anchor+i-4:anchor+i] == b'\xff\xfe\xff\0' for i in (-1822, 1455, 2951))
         and history[anchor+236:anchor+244] == null
         and all(history[anchor+i+16:anchor+i+24] == null for i in (-1822, 31, 55, 1455, 2951)),
         'Unexpected native pattern point placement framing')

    state = Center(x, y, sketch, row.offset, anchor, relatives)
    need(all(near(unpack_from('<d', history, at)[0], value)
             for at, value in center_operands(state, row.value, pitch.value_m, x, y)),
         'Native Sketch2 center and pattern placement records disagree')
    return state, row.value, pitch.value_m


def inspect_center(streams):
    """Return the actual center and the measured owner offsets."""
    return decode(streams)[0]


def center_replacements(streams, old_center, new_x_m, new_y_m):
    """Rewrite only the expanded RF; current encoded radius and pitch remain authoritative."""
    state, radius, pitch = decode(streams)
    need(old_center == state, 'The original circle center changed before write')
    need(isfinite(new_x_m) and isfinite(new_y_m) and new_x_m > 0, 'Expected a finite positively offset cut center')
    if near(new_x_m, state.x_m) and near(new_y_m, state.y_m):
        return {}
    history = bytearray(streams[RF])
    for at, value in center_operands(state, radius, pitch, new_x_m, new_y_m):
        pack_into('<d', history, at, value)
    changes = {RF: bytes(history)}
    actual, after_radius, after_pitch = decode(streams | changes)
    need((actual.x_m, actual.y_m, after_radius, after_pitch) == (new_x_m, new_y_m, radius, pitch),
         'The edited Sketch2 center and pattern did not pass typed readback')
    return changes
