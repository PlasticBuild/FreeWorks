# SPDX-License-Identifier: LGPL-2.1-or-later
"""Synchronize measured 608 bearing dimensions, annotations and datum displays."""
from math import cos, degrees, hypot, isclose, pi, radians, sin
from struct import pack_into, unpack_from

from .native_counterbore_pmi import PMI, caption_offset
from .native_bearing_cap_attributes import supports_sector_angle
from .native_formed_recipient_metadata import PLANE, VIEW_CLASS
from .native_partial_revolve_parameters import HISTORY, KEYWORDS, Sweep, edit_keywords, require
from .native_patterned_cut_depth_bounds import patch_box
from .native_patterned_pmi import read_hash_rows
from .native_revolution_angle_record import read_angle, rewrite_partial
from .native_tube_bounds import _header_box
from .sldtree.archive import read_names


CONFIG = "Contents/Config-0"
LIGHT = CONFIG + "-LWDATA"
MODEL = CONFIG + "-ModelHeader"


def _boxes(angle, half_width, radius):
    # From the fixed -Z ray the sweep reaches +Y at 90°, +Z at 180°,
    # then -Y at 270°. The native stored box uses the entire swept outline.
    high = (half_width, radius, radius if angle >= pi else -radius*cos(angle))
    min_y = 0.
    if angle > pi:
        min_y = -radius if angle >= 1.5*pi else radius*sin(angle)
    low = (-half_width,min_y,-radius)
    center = tuple((hi + lo) / 2 for hi, lo in zip(high, low))
    half = tuple((hi - lo) / 2 for hi, lo in zip(high, low))
    tight = (*center, *high, *low, hypot(*half))
    margin = tuple(n + .1*n for n in half)
    views = []
    for normal in (2, 1, 0):
        hi = tuple(0. if i == normal else center[i] + margin[i] for i in range(3))
        lo = tuple(0. if i == normal else center[i] - margin[i] for i in range(3))
        mid = tuple((a + b) / 2 for a, b in zip(hi, lo))
        views.append((*mid, *hi, *lo, hypot(*((a-b)/2 for a,b in zip(hi,lo)))))
    x, y, z = margin
    rects = ((x,-x,y,-y), (x,-x,z,-z), (z,-z,y,-y))
    return tight, views, rects


def _datum_history(data, names, before, after):
    planes = [n for n in names if n.object_id in (2, 3, 4)]
    require([(n.object_id, n.value) for n in planes] ==
            [(2, "Front Plane"), (3, "Top Plane"), (4, "Right Plane")],
            "Unrecognized bearing datum owners")
    out = bytearray(data)
    for i, plane in enumerate(planes):
        at = plane.offset + (434,477,481)[i]
        require(data[at-16:at] == bytes.fromhex("00000000000000000000000000f03f00") and
                data[at+32:at+47] == bytes.fromhex("000000000000fcfffffffcffffff00"),
                "Unrecognized bearing datum display frame")
        def fields(boxes):
            view, rect = boxes[1][i], boxes[2][i]
            corner = ((view[6],view[4],0.), (view[6],0.,view[8]), (0.,view[4],view[5]))[i]
            return corner, rect, view[:3]
        for location, old, new in zip((plane.offset + (287,283,287)[i], at, at+47),
                                      fields(before), fields(after)):
            patch_box(out, location, old, new)
    return bytes(out)


def rewrite_metadata(streams, target_degrees):
    """Return only changed expanded metadata for an already-partial 608 bearing."""
    data = streams[HISTORY]
    owner = read_angle(data, feature_id=75)
    names = read_names(data)
    origin = [n.offset for n in names if n.value == "Origin" and n.object_id == 5]
    require(len(origin) == 1 and [(n.object_id,n.value) for n in names if n.object_id and n.offset > origin[0]] ==
            [(24,"Sketch2"),(75,"Revolve2")] and owner.name == "Revolve2" and owner.dimension_id == 71 and
            owner.axis_origin == (0.,0.,0.) and all(abs(x-y)<2e-14 for x,y in zip(owner.axis_direction,(1.,0.,0.))),
            "Unrecognized bearing sketch, axis or angular dimension owner")
    original_degrees = degrees(owner.radians)
    require(supports_sector_angle(original_degrees) and supports_sector_angle(target_degrees),
            "The partial bearing requires a sweep above 90 and at or below 285 degrees")
    angle = radians(target_degrees)
    if isclose(angle, owner.radians, abs_tol=1e-14, rel_tol=0):
        angle = owner.radians
    if owner.radians >= pi or angle >= pi:
        from .native_bearing_full_parameter import rewrite_finite_mode
        history = rewrite_finite_mode(data,owner,angle)
    else:
        history = rewrite_partial(data, owner, angle)
    kw = edit_keywords(streams[KEYWORDS], Sweep(owner.end_spec,owner.feature_id,owner.name,owner.radians),angle)
    if PMI not in streams:
        from .native_bearing_full_parameter import _require_profile, _view_records
        from .part_save_version import format_from_streams
        require(format_from_streams(streams) == 11000, "Missing bearing PMI in a newer document")
        _require_profile(data, 11000)
        changes = _view_records(streams,history,angle,True,previous_angle=owner.radians)
        changes[KEYWORDS] = kw
        return {key:value for key,value in changes.items() if value != streams[key]}
    pmi = streams[PMI]
    rows = read_hash_rows(pmi)
    captions = [b"D1@Revolve2"] + [f"D{i}@Sketch2".encode() for i in range(1, 7)]
    require(len(rows)==len(captions) and
            all(sum(b"\xa7cadText"+bytes((0xa0+len(label),))+label in row for _,row in rows)==1 for label in captions),
            "Unrecognized bearing annotation roster")
    for number,(obj,nominal) in enumerate(((46,.004),(30,.0035),(33,.0005),(35,.00135),(37,.00188),(47,.011)),1):
        radial = number in (1,6)
        pos = caption_offset(pmi, f"D{number}@Sketch2".encode(), b"R<DIM>" if radial else b"<DIM>",
                             b"Radial" if radial else b"Linear", reference_owner=f"<objID={obj}>".encode(),
                             object_id=obj)
        require(abs(unpack_from(">d",pmi,pos)[0]-nominal)<2e-14, "The original bearing profile dimensions changed")
    pos = caption_offset(pmi,b"D1@Revolve2",b"<DIM>",b"Angle",dimension_type=1,
                         reference_owner=b"<objID=48>",object_id=48)
    require(unpack_from(">d",pmi,pos)[0] == owner.radians, "Bearing angular annotation disagrees with D1")
    annotation = bytearray(pmi)
    pack_into(">d",annotation,pos,angle)

    config, model, light = (streams[k] for k in (CONFIG,MODEL,LIGHT))
    require(config.count(PLANE)==1 and len(light)==1437 and light.startswith(VIEW_CLASS,92) and
            model==streams["Header2"], "Unrecognized or inconsistent bearing view caches")
    box = config.index(PLANE)+52
    head = _header_box(model,False)
    require(config[box-8:box] == bytes(7)+b"\x01" and config[box:box+80] == light[4:84] == model[head:head+80],
            "Bearing bounds disagree between configuration, model and view")
    stored = unpack_from("<10d",config,box)
    half_width, radius = stored[3:5]
    require(abs(half_width-.0035)<2e-14 and abs(radius-.011)<2e-14,
            "Unrecognized bearing axial width or outer radius")
    old, new = (_boxes(a,half_width,radius) for a in (owner.radians,angle))
    config_out, model_out, light_out = (bytearray(b) for b in (config,model,light))
    for out, pos in ((config_out,box),(model_out,head),(light_out,4)):
        patch_box(out,pos,old[0],new[0])
    for pos, prior, wanted in zip((341,735,1133,545,939,1337),(*old[1],*old[2]),(*new[1],*new[2])):
        patch_box(light_out,pos,prior,wanted)
    changes = {HISTORY:_datum_history(history,names,old,new), KEYWORDS:kw, PMI:bytes(annotation),
               CONFIG:bytes(config_out), LIGHT:bytes(light_out), MODEL:bytes(model_out), "Header2":bytes(model_out)}
    return {key:value for key,value in changes.items() if value != streams[key]}
