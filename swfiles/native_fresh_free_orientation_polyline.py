# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the measured no-relation XY chain from the bundled clean sketch records."""
from struct import pack_into, unpack_from

from .native_body_position import HISTORY, require
from .native_free_orientation_polyline import _profile, geometry_changes, join_constraints
from .native_fresh_loose_polyline import finalize, line_vertices, require_xy_sketch
from .native_fresh_undimensioned_polyline import neutral_streams as horizontal_streams
from .sldtree.archive import read_names


# One native horizontal relation. Its type is 4 and its operand is the
# first sgLineHandle (reference 0x80b0, line index zero).
_HORIZONTAL_RECORD = bytes.fromhex(
    "01000000000000000000ffffffff00000000000000000000000000000000"
    "04000000020000000000feff0000b0800000ffffffff000000000000"
)


def neutral_streams():
    streams = horizontal_streams()
    history = bytearray(streams[HISTORY])
    name = next((item for item in read_names(history) if item.object_id == 26), None)
    require(name is not None and name.value == "Sketch1", "Missing neutral sketch owner")
    start = name.offset + 6 + len(name.value.encode("utf-16le"))
    require(len(history) == start+1617 and history[start+1139:start+1197] == _HORIZONTAL_RECORD
            and unpack_from("<I",history,start+838)[0] == 1,
            "The neutral first-line relation has changed")
    pack_into("<I",history,start+838,0)
    history[start+1139:start+1197] = bytes(4)
    # Populate the linked curve serials and loaded-state flags in the same
    # representation used by both native zero-relation saves.
    require(history[start+7] == 0x40 and unpack_from("<I",history,start+1175)[0] == 1
            and unpack_from("<I",history,start+1293)[0] == 7, "Unexpected neutral sketch save state")
    history[start+7] = 0xc0
    for index,offset in enumerate((813,905,997),1):
        require(unpack_from("<II",history,start+offset) == (0,index), "Neutral curve ownership changed")
        pack_into("<I",history,start+offset,index)
    pack_into("<I",history,start+1175,4)
    pack_into("<I",history,start+1293,4)
    _profile(history, "Sketch1", streams["ModelStamps"])
    return {**streams, HISTORY:bytes(history)}


def build(sketch, leaf):
    require_xy_sketch(sketch)
    join_constraints(sketch)
    points = [(p.x,p.y) for p in line_vertices(sketch)]
    streams = neutral_streams()
    streams.update(geometry_changes(streams, points_mm=points, sketch_name="Sketch1"))
    return finalize(streams, leaf=leaf, sketch_label=sketch.Label)

