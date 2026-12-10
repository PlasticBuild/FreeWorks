# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the measured zero-body three-line XY sketch without a driving dimension."""

from hashlib import sha256
from io import BytesIO
from struct import pack
from zipfile import ZipFile

from .native_body_position import HEADER, require
from .native_fresh_loose_polyline import _CREATION, finalize, line_vertices, require_xy_sketch
from .native_loft_author import TRIAL, _encoders, _envelope
from .native_undimensioned_polyline import geometry_changes


_RESOURCE = "undimensioned-three-lines-2024.bin"
_DIGEST = "2c0b284a5275e5b96667bb3640f1600863b6cac5dc9ac48843683cc58f705a69"


def neutral_streams():
    records = (TRIAL / _RESOURCE).read_bytes()
    require(sha256(records).hexdigest() == _DIGEST, "The bundled undimensioned sketch records changed")
    with ZipFile(BytesIO(records)) as archive:
        streams = {**_envelope(_encoders()), **{key: archive.read(key) for key in archive.namelist()}}
    streams["Header2"] = streams[HEADER]
    streams["ModelStamps"] = pack("<III", _CREATION, 104, 101)
    streams["_DL_VERSION_17000/DLUpdateStamp"] = pack("<IH", 104, 0)
    return streams


def build(sketch, leaf):
    require_xy_sketch(sketch)
    expected = {("Coincident", 0, 2, 1, 1, ""), ("Coincident", 1, 2, 2, 1, ""),
                ("Horizontal", 0, 0, -2000, 0, "")}
    constraints = sketch.Constraints
    require(len(constraints) == len(expected)
            and {(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos, c.Name) for c in constraints} == expected
            and all(sketch.getActive(i) and not sketch.getVirtualSpace(i) for i in range(len(constraints))),
            "An undimensioned chain needs a horizontal first line and two coincident joins")
    points = [(p.x, p.y) for p in line_vertices(sketch)]
    streams = neutral_streams()
    streams.update(geometry_changes(streams, points_mm=points, sketch_name="Sketch1"))
    return finalize(streams, leaf=leaf, sketch_label=sketch.Label)
