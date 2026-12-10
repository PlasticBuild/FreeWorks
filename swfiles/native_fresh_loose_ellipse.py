# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author one editable planar ellipse with its original center-to-apex or full-axis dimension."""
from hashlib import sha256
import json
from struct import pack, pack_into, unpack_from
import zlib

from .native_body_position import CONFIG, HISTORY, require
from .native_corner_pocket_append import _patch
from .native_fresh_loose_polyline import finalize, neutral_streams, require_xy_sketch
from .native_loft_author import TRIAL
from .native_loose_ellipse import _ATTACHMENTS, _ellipse, _geometry
from .native_loose_polyline import _DISPLAY, _LINE_STYLE, _drivers, _geometry_caches, _write


_RESOURCE = "loose-ellipse-owner-2024.bin"
_DIGEST = "175eb08ea26fba4f21c894d56b18f5275b181ca26b30b04e53777ea42d796a3b"
_PROFILE = b"\xff\xff\x01\x00\x12\x00moProfileFeature_c"
_AMBIENT = b"\xff\xff\x01\x00\x10\x00moAmbientLight_c"
_VISUAL = b"\xff\xff\x01\x00\x14\x00moVisualProperties_c"


def _full_axis(history, mode):
    """Bind the neutral dimension to the two native apices before solving its geometry."""
    relation, first, last = _ATTACHMENTS[mode]
    _, positions, points, scalar, old, a, b, _ = _ellipse(history, sketch_name="Sketch1")
    data = bytearray(history)
    # Each of the seven sketch points carries the incidence of this dimension.
    for i, position in enumerate(positions):
        require(unpack_from("<I", data, position-49)[0] == int(i in (0, 3)), "Unexpected native sketch point incidence")
        pack_into("<I", data, position-49, int(i in (first, last)))
    for offset, before, after in ((45, 0, first), (57, 3, last)):
        require(unpack_from("<H", data, scalar+offset)[0] == before, "Unexpected native dimension endpoint")
        pack_into("<H", data, scalar+offset, after)
    # Two attachment handles per end store the endpoint and extension line start.
    for offset, previous, current in ((926, 0, first), (950, 0, first), (974, 3, last), (998, 3, last)):
        _write(data, scalar+offset, (*points[previous], 0.), (*points[current], 0.))
    major = last == 3
    length = 2*(a if major else b)
    for offset in (0,1144,1168):
        _write(data, scalar+offset, (old,), (length,))
    direction = (1., 0., 0.) if major else (0., 1., 0.)
    normal = (direction[1], -direction[0], 0.)
    _write(data, scalar+1064, (1., 0., 0.), direction)
    _write(data, scalar+870, (0., -1., 0.), normal)
    # The caller positions the default dimension halfway between its two labeled apices.
    pack_into("<2d", data, scalar+894, .5, .015)
    require(unpack_from("<H", data, scalar+1120)[0] == 0x427, "Unrecognized native dimension presentation")
    pack_into("<H", data, scalar+1120, 0x467 if major else 0x427)
    prefix = b"\xff\xff\x01\0"
    original = b"sgPntPntHorDist"
    tag = prefix + pack("<H", len(original)) + original
    require(data.count(tag) == 1, "Ambiguous ellipse dimension relation")
    new_class = relation.encode("ascii")
    return bytes(data).replace(tag, prefix + pack("<H", len(new_class)) + new_class)


def _ellipse_streams(center, major, minor, driver, *, mode="center-x", axis=(1.,0.)):
    streams = neutral_streams()
    base = streams[HISTORY]
    original_bounds = _drivers(base, sketch_name="Sketch1")[-1]
    raw = (TRIAL / _RESOURCE).read_bytes()
    require(sha256(raw).hexdigest() == _DIGEST, "The ellipse sketch records changed")
    records = json.loads(zlib.decompress(raw))
    require(base.count(_PROFILE) == 1, "Ambiguous sketch owner")
    offset = base.index(_PROFILE)
    streams[HISTORY] = base[:offset] + _patch(base[offset:], records["history"])
    if mode != "center-x":
        require(mode in _ATTACHMENTS, "Unknown native full-axis constraint")
        streams[HISTORY] = _full_axis(streams[HISTORY],mode)

    display = bytearray(streams[_DISPLAY])
    require(display.count(_AMBIENT) == 1 and _LINE_STYLE in display, "Unrecognized sketch display list")
    start, end = display.index(_LINE_STYLE), display.index(_AMBIENT)
    require(unpack_from("<HH", display, start - 70) == (7, 60), "Unexpected display primitive inventory")
    pack_into("<H", display, start - 70, 4)
    display[start:end] = _patch(display[start:end], records["display"])
    streams[_DISPLAY] = bytes(display)
    # The same visual-properties record occurs in all three scene/configuration stores.
    for key in (CONFIG, "Contents/CMgr", _DISPLAY):
        data = bytearray(streams[key])
        require(data.count(_VISUAL) == 1, "Ambiguous sketch visual properties")
        at = data.index(_VISUAL) + 140
        require(unpack_from("<I", data, at) == (5,), "Unexpected source sketch visual inventory")
        pack_into("<I", data, at, 4)
        streams[key] = bytes(data)
    history, display, owners, _, _, new_bounds = _geometry(
        streams, center_mm=center, major_mm=major, minor_mm=minor, dimension_mm=driver,
        label="Sketch1", fresh=True, mode=mode, axis=axis)
    if mode != "center-x":
        driver_pos=_ellipse(history,sketch_name="Sketch1",mode=mode)[3]
        nx,ny,_=unpack_from("<3d",history,driver_pos+870)
        offset=unpack_from("<d",history,driver_pos+902)[0]
        pack_into("<2d",history,driver_pos+577,center[0]/1000+offset*nx,center[1]/1000+offset*ny)
    streams.update(_geometry_caches(streams, history, owners, display, original_bounds, new_bounds))
    return streams


def build(sketch, leaf):
    from .native_loose_principal_planes import fresh_role
    return build_on_plane(sketch,leaf,role=fresh_role(sketch))


def build_on_plane(sketch,leaf,*,role):
    from .native_loose_sketch_save import ellipse_edit
    if role == "XY_Plane":
        require_xy_sketch(sketch)
    else:
        from .native_loose_principal_planes import attached_plane
        require(attached_plane(sketch)==role,"Another fresh sketch support was requested")
    require(sketch.solve() == 0 and sketch.GeometryCount == 2,
            "Expected a solved ellipse with a single aligned construction diameter")
    ellipse, mode, value = ellipse_edit(sketch, fresh=True)
    require(role=="XY_Plane" or mode=="center-x",
            "This sketch plane requires the measured center-to-major-apex dimension")
    streams = _ellipse_streams((ellipse.Center.x, -ellipse.Center.y if role=="XZ_Plane" else ellipse.Center.y), ellipse.MajorRadius, ellipse.MinorRadius,
                               value, mode=mode, axis=(ellipse.XAxis.x, ellipse.XAxis.y))
    if role != "XY_Plane":
        from .native_fresh_loose_plane_graphics import orient_fresh
        streams=orient_fresh(streams,role,ellipse=True)
    return finalize(streams, leaf=leaf, sketch_label=sketch.Label, dimension_mm=value)
