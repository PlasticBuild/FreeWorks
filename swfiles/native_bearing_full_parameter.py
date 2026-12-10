# SPDX-License-Identifier: LGPL-2.1-or-later
"""Full-to-sector angular and view records for the measured 2018/2024 608 bearing.

The caller must also convert the native face selection lists and material topology.
This module produces expanded metadata only and cannot publish a part.
"""
from math import cos, degrees, hypot, isclose, pi, radians, sin, tau
from struct import pack_into, unpack_from

from .native_bearing_revolve_metadata import CONFIG, LIGHT, MODEL, _boxes
from .native_bearing_cap_attributes import supports_sector_angle
from .native_counterbore_pmi import PMI, caption_offset
from .native_formed_recipient_metadata import PLANE, VIEW_CLASS
from .native_partial_revolve_parameters import HISTORY, KEYWORDS, Sweep, edit_keywords, require
from .native_patterned_cut_depth_bounds import patch_box
from .native_patterned_pmi import read_hash_rows
from .native_revolution_angle_record import read_angle
from .native_tube_bounds import HEADER_BOX_PREFIX, HEADER_CLASS, _header_box
from .part_save_version import format_from_streams
from .sldtree.archive import read_names, read_scalars
from .sldtree.bearing_profile import _axis, _geometry


# Native sketch parameter and PMI object handles belong to different namespaces.
_PROFILE = (
    (41, 46, .004), (45, 30, .0035), (48, 33, .0005),
    (50, 35, .00135), (52, 37, .00188), (70, 47, .011),
)


def _same(a, b):
    return isclose(a, b, abs_tol=2e-14, rel_tol=0)


def _require_profile(data, version):
    names = read_names(data)
    features = [n for n in names if n.object_id]
    require([(n.object_id, n.value) for n in features[-3:]] ==
            [(5, "Origin"), (24, "Sketch2"), (75, "Revolve2")],
            "Unexpected bearing feature owners after the origin")
    sketch, turn = features[-2:]
    parsed = _geometry(data[sketch.offset:turn.offset])
    require(parsed is not None, "The source no longer contains the bearing section")
    _, points, segments = parsed
    labels = {n.offset: n.value for n in names}
    drivers = [d for d in read_scalars(data, names, sw_version=version)
               if sketch.offset < d.offset < turn.offset and unpack_from("<H", data, d.offset + 37)[0] == 0]
    require(len(drivers) == len(_PROFILE) and all(
        value.object_id == owner and labels[value.name_offset] == f"D{n}" and _same(value.value, nominal)
        for n, (value, (owner, _, nominal)) in enumerate(zip(drivers, _PROFILE), 1)),
        "The six original bearing section dimensions changed")
    token = unpack_from("<H", data, drivers[0].offset + 43)[0]
    require(_axis(data, turn.offset, version, sketch.value, points, token),
            "The Revolution no longer selects the original section construction line")
    return tuple((tuple(v*.001 for v in line["start"][:2]), tuple(v*.001 for v in line["end"][:2]))
                 for line in segments if not line["construction"])


def _finite_fields(angle, pivot_x):
    major = angle > pi
    if major:
        side, selector, render = 1.5, 0, 20
    elif angle == pi:
        side, selector, render = .5, 0, 16
    else:
        side, selector, render = -.5, 1, 16
    zero = (0.,0.,0.)
    left = (-.001,0.,0.)
    fixed_ray = (-1.,0.,0.)
    moving_ray = (-cos(angle),-sin(angle),0.)
    first, second = (moving_ray,fixed_ray) if major else (fixed_ray,moving_ray)
    return {
        0:(angle,), 55:(pivot_x,-.001*sin(angle),.001*cos(angle)), 263:(side,),
        295:zero, 319:left, 343:(.001*(cos(angle)-1),.001*sin(angle),0.), 367:left, 391:left,
        513:(.002*sin(angle/2),), 537:(angle,), 938:first, 962:second, 986:(-.001,0.,-.001,0.),
    }, selector, render


def _patch_mode(data, record, angle, old_fields, old_selector, old_render):
    q = record.dimension
    require(q + 1022 <= len(data), "Truncated bearing angular drawing mode")
    require(record.name == "Revolve2" and record.feature_id == 75 and record.dimension_id == 71
            and record.matrix == q+938 and record.moving_ray == record.matrix+24*old_selector
            and all(_same(a,b) for a,b in zip((*record.axis_origin,*record.axis_direction),
                                               (0,0,0,1,0,0),strict=True)), "Unknown bearing angular owner")
    pivot = unpack_from("<3d",data,q+79)
    start = unpack_from("<3d",data,q+31)
    require(all(_same(a,b) for a,b in zip((*pivot,*start),(.0035,0,0,.0035,0,.001),strict=True)),
            "The angular dimension lost its original positive axial end")
    new_fields, selector, render = _finite_fields(angle,pivot[0])
    out = bytearray(data)
    for offset, previous in old_fields.items():
        patch_box(out,q+offset,previous,new_fields[offset])
    require(data[q+937] == old_selector and unpack_from("<I",data,q+1018)[0] == old_render,
            "The bearing angle rendering flags disagree with its turning direction")
    out[q+937] = selector
    pack_into("<I",out,q+1018,render)
    result = bytes(out)
    partial = read_angle(result,feature_id=75)
    require(partial.dimension_id == record.dimension_id and partial.moving_ray == partial.matrix+24*selector
            and _same(partial.radians,angle), "Invalid resulting native bearing angular mode")
    return result


def _angle_mode(data, record, angle):
    require(_same(record.radians,tau), "Expected a full native bearing Revolution")
    start = unpack_from("<3d",data,record.dimension+31)
    zero,left = (0.,0.,0.),(-.001,0.,0.)
    original = {0:(record.radians,), 55:start, 263:(.5,), 295:left, 319:zero, 343:left, 367:zero,
                391:zero, 513:(record.radians,), 537:(record.radians,), 938:(-1.,0.,0.),
                962:(-1.,0.,0.), 986:(0.,.001,0.,.001)}
    return _patch_mode(data,record,angle,original,0,19)


def rewrite_finite_mode(data, record, angle):
    require(supports_sector_angle(degrees(record.radians)) and supports_sector_angle(degrees(angle)),
            "Unqualified partial bearing angle")
    original, selector, render = _finite_fields(record.radians,unpack_from("<d",data,record.dimension+79)[0])
    return _patch_mode(data,record,angle,original,selector,render)


def _full_views(half_width, radius):
    half = (half_width, radius, radius)
    center = (0., 0., 0.)
    tight = (*center, *half, *(-x for x in half), hypot(*half))
    margin = tuple(x + .1*x for x in half)
    views = []
    for normal in (2, 1, 0):
        high = tuple(0. if i == normal else x for i, x in enumerate(margin))
        views.append((*center, *high, *(-x for x in high), hypot(*high)))
    x, y, z = margin
    return tight, views, [(x, -x, y, -y), (x, -x, z, -z), (z, -z, y, -y)]


def _view_records(streams, history, angle, legacy, *, previous_angle=None):
    config, light, model = (streams[k] for k in (CONFIG, LIGHT, MODEL))
    require(config.count(PLANE) == 1 and len(light) == (1429 if legacy else 1437)
            and light.startswith(VIEW_CLASS, 92) and model == streams["Header2"],
            "Unrecognized full bearing view records")
    cfg = config.index(PLANE) + 52
    if legacy:
        head = len(model) - 92
        require(model.startswith(HEADER_CLASS) and model.count(HEADER_BOX_PREFIX) == 1
                and model[head-len(HEADER_BOX_PREFIX):head] == HEADER_BOX_PREFIX and model[-12:] == b"\xff"*12,
                "Unrecognized SOLIDWORKS 2018 model-header bounding box")
    else:
        head = _header_box(model, False)
    require(config[cfg-8:cfg] == bytes(7) + b"\x01" and config[cfg:cfg+80] == model[head:head+80] == light[4:84],
            "Full bearing config, native model and lightweight bounds disagree")
    width, radius = unpack_from("<2d", light, 28)
    require(_same(width, .0035) and _same(radius, .011), "Unrecognized original bearing envelope")
    old = _full_views(width, radius) if previous_angle is None else _boxes(previous_angle, width, radius)
    new = _boxes(angle, width, radius)
    config_out, light_out, model_out, features = (bytearray(x) for x in (config, light, model, history))
    for dst, offset in ((config_out, cfg), (light_out, 4), (model_out, head)):
        patch_box(dst, offset, old[0], new[0])
    planes = [n for n in read_names(history) if n.object_id in (2, 3, 4)]
    require([(n.object_id, n.value) for n in planes] == [(2, "Front Plane"), (3, "Top Plane"), (4, "Right Plane")],
            "Missing full bearing datum plane")
    for i, plane in enumerate(planes):
        patch_box(light_out, (341, 735, 1133)[i], old[1][i], new[1][i])
        patch_box(light_out, (545, 939, 1337)[i], old[2][i], new[2][i])
        rect = plane.offset + (434, 477, 481)[i] - (4 if legacy else 0)
        require(history[rect-16:rect] == bytes.fromhex("00000000000000000000000000f03f00")
                and history[rect+32:rect+47] == bytes.fromhex("000000000000fcfffffffcffffff00"),
                "Unrecognized native datum display rectangle")
        def corner(box):
            return ((box[6], box[4], 0.), (box[6], 0., box[8]), (0., box[4], box[5]))[i]
        patch_box(features, plane.offset + (287, 283, 287)[i], corner(old[1][i]), corner(new[1][i]))
        patch_box(features, rect, old[2][i], new[2][i])
        patch_box(features, rect+47, old[1][i][:3], new[1][i][:3])
    model_header = bytes(model_out)
    return {HISTORY: bytes(features), CONFIG: bytes(config_out), LIGHT: bytes(light_out),
            MODEL: model_header, "Header2": model_header}


def rewrite_parameter_views(streams, target_degrees):
    """Update a full-turn bearing's parameter, drafting, keyword and view caches in its source version."""
    changes, _ = parameter_views_and_profile(streams, target_degrees)
    return changes


def parameter_views_and_profile(streams, target_degrees):
    """Also return the twelve verified, directed sketch segments in metres."""
    fmt = format_from_streams(streams)
    require(fmt in (11000, 17000) and supports_sector_angle(target_degrees),
            "Expected the 2018 or 2024 full bearing and a sector above 90 and at or below 285 degrees")
    old = streams[HISTORY]
    profile = _require_profile(old, fmt)
    record = read_angle(old, feature_id=75)
    theta = radians(target_degrees)
    data = _angle_mode(old, record, theta)
    require((PMI in streams) == (fmt == 17000), "Unexpected PMI inventory for full bearing version")
    edits = _view_records(streams, data, theta, fmt == 11000)
    edits[KEYWORDS] = edit_keywords(streams[KEYWORDS], Sweep(record.end_spec, 75, "Revolve2", record.radians), theta)
    if fmt == 17000:
        pmi = streams[PMI]
        require(len(read_hash_rows(pmi)) == 7, "Unknown full bearing annotation roster")
        for number, (_, object_id, nominal) in enumerate(_PROFILE, 1):
            radial = number in (1, 6)
            offset = caption_offset(pmi, f"D{number}@Sketch2".encode(),
                                    b"R<DIM>" if radial else b"<DIM>", b"Radial" if radial else b"Linear",
                                    reference_owner=f"<objID={object_id}>".encode(), object_id=object_id)
            require(_same(unpack_from(">d", pmi, offset)[0], nominal),
                    "A native bearing sketch annotation has a different driving value")
        pos = caption_offset(pmi, b"D1@Revolve2", b"<DIM>", b"Angle", dimension_type=1,
                             reference_owner=b"<objID=48>", object_id=48)
        require(_same(unpack_from(">d", pmi, pos)[0], record.radians), "Cached bearing PMI does not match native D1")
        annotation = bytearray(pmi)
        pack_into(">d", annotation, pos, theta)
        edits[PMI] = bytes(annotation)
    return edits, profile
