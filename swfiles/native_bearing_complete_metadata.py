# SPDX-License-Identifier: LGPL-2.1-or-later
"""Convert one owned, trimmed 2024 608 Revolution's measurement and end selections to a full turn."""
from hashlib import sha256
from math import degrees, hypot, isclose, tau
from struct import pack, pack_into, unpack_from

from .native_bearing_full_parameter import _finite_fields, _require_profile, _view_records, rewrite_finite_mode
from .native_bearing_full_selection import _START, _END, _RESTORED_WALLS, _word, _reference, _end, _partial_faces
from .native_bearing_revolve_metadata import rewrite_metadata
from .native_counterbore_pmi import PMI, caption_offset
from .native_full_revolve_history import BOX, CAP, CHOOSER, FACE, WALL, AXIS, _decl, _face_header
from .native_partial_revolve_parameters import HISTORY, KEYWORDS, Sweep, edit_keywords, require
from .native_patterned_cut_depth_bounds import patch_box
from .native_revolution_angle_record import read_angle
from .part_save_version import format_from_streams
from .sldtree.archive import read_classes


def _angle(data, owner):
    q = owner.dimension
    rewrite_finite_mode(data, owner, owner.radians)
    start = unpack_from("<3d", data, q+31)
    finite, _, _ = _finite_fields(owner.radians, start[0])
    zero, left = (0.,0.,0.), (-.001,0.,0.)
    full = {0:(tau,), 55:start, 263:(.5,), 295:left, 319:zero, 343:left, 367:zero,
            391:zero, 513:(tau,), 537:(tau,), 938:(-1.,0.,0.),
            962:(-1.,0.,0.), 986:(0.,.001,0.,.001)}
    result = bytearray(data)
    for key in full:
        patch_box(result, q+key, finite[key], full[key])
    result[q+937] = 0
    pack_into("<I", result, q+1018, 19)
    scale, = unpack_from("<d",data,q+271)
    require(1. <= scale < 1.1,"Unrecognized bearing angular leader scale")
    pack_into("<d", result, q+271, scale+.0005)
    require(read_angle(result,feature_id=75).radians==tau,"Full-turn parameter failed readback")
    return bytes(result)


def _retained_sector(box, mark):
    require(len(box) in (441,509) and unpack_from("<I",box,len(box)-87)[0]==mark,
            "Unrecognized previous bearing selection bounds or model revision")
    kind,cx,cy,cz,span = unpack_from("<I4d",box,24)
    require(kind==1 and cx==0 and 0<=cy<=.0055+1e-15 and -.0055<=cz<=0
            and (cz==0 or abs(cy-.0055)<1e-15)
            and isclose(span,2*hypot(.0035,.011-cy,.011+cz),abs_tol=2e-14,rel_tol=0),
            "Unexpected previous sector bounds")
    layout=bytearray(box)
    if len(box)==441:
        require(box[24:60]==box[282:318],"The previous sector bounds disagree with its retained cap set")
        layout[286:318]=bytes(32)
        expected="44a36ddea51e53088f06734afbd2ddb4e2e40f30f43d5e221b79b7dc1594962f"
    else:
        require(unpack_from("<I4d",box,len(box)-155)==(1,0.,0.,0.,2*hypot(.0035,.011,.011)),
                "The previous trimmed Revolution has a different full-turn ancestor")
        layout[-151:-119]=bytes(32)
        expected="82fa7efa877c0a296b9ec2b4a6c03c44c638fdb1ad60f27d1cd24b68145d2e45"
    layout[28:60]=bytes(32)
    layout[-87:-83]=bytes(4)
    require(sha256(layout).hexdigest()==expected,
            "Unrecognized source end selection layout")


def _periodic_faces(base, producer, handles):
    result=bytearray(_decl(CHOOSER)+_word(2))
    for end,row in enumerate(_RESTORED_WALLS):
        selector=handles[row[0]][0]
        result+=(_word(base+12) if end else _decl(FACE))+_face_header(5,selector)
        for j,segment in enumerate(row):
            if j==2:
                result+=bytes(2)
            result+=_decl(WALL) if not end and not j else _word(base+14)
            result+=_reference(base,producer,segment)
        result+=_end(17000,17000)
    return bytes(result)+pack("<2H",0,1)


def _retained_cap_faces(box, base, producer, mark):
    result=bytearray(_decl(BOX)+pack("<I4d",1,0.,0.,0.,2*hypot(.0035,.011,.011)))
    result+=box[60:68]+box[72:100]
    for end,row in enumerate((_START,_END)):
        result+=_word(base+12)+_face_header(14)
        result+=(_decl(CAP) if end==0 else _word(base+32))+_reference(base,producer,end,True)
        for segment in row:
            result+=_word(base+14)+_reference(base,producer,segment)
        result+=_end(17000,17000)
    tail=bytearray(box[-119:])
    pack_into("<I",tail,4,1)
    pack_into("<I",tail,32,mark+3)
    return bytes(result)+pack("<3H",0,1,base+28)+box[24:60]+bytes(4)+bytes(tail)


def complete_records(streams, mark, handles):
    data=streams[HISTORY]
    require(format_from_streams(streams)==17000 and PMI in streams,"Expected a 2024 native bearing sector")
    _require_profile(data,17000)
    record=read_angle(data,feature_id=75)
    rewrite_metadata(streams,degrees(record.radians))
    changes=_view_records(streams,_angle(data,record),tau,False,previous_angle=record.radians)
    changes[KEYWORDS]=edit_keywords(streams[KEYWORDS],Sweep(record.end_spec,75,record.name,record.radians),tau)
    pmi=bytearray(streams[PMI])
    pos=caption_offset(pmi,b"D1@Revolve2",b"<DIM>",b"Angle",dimension_type=1,
                       reference_owner=b"<objID=48>",object_id=48)
    pack_into(">d",pmi,pos,tau)
    changes[PMI]=bytes(pmi)

    classes=read_classes(data)
    turns=[i for i,k in classes if k=="moRevolution_c"]
    require(len(turns)==1,"Expected one bearing Revolution")
    selected=[(i,k) for i,k in classes if turns[0]<i<record.end_spec and k in (CHOOSER,BOX,AXIS)]
    require([k for _,k in selected]==[CHOOSER,BOX,AXIS],"Missing owned sector face selection")
    ch,bo,ax=(i for i,_ in selected)
    updated=changes[HISTORY]
    require(ch-turns[0]==235 and updated[ch:ax]==data[ch:ax],"Conflicting edit to bearing selections")
    box=data[bo:ax]
    _retained_sector(box,mark)
    base,=unpack_from("<H",data,ch+113)
    producer=unpack_from("<II",data,ch+117)
    links=[i for i,k in classes if k=="moCompFeature_c" and i<turns[0]]
    require(len(links)==1 and producer[0]==75 and producer[1]!=0 and
            data[links[0]+106:links[0]+114]==pack("<II",*producer) and
            data[ch:bo]==_partial_faces(base,producer,17000),"Foreign bearing end selection")
    result=updated[:ch]+_periodic_faces(base,producer,handles)+_retained_cap_faces(box,base,producer,mark)+updated[ax:]
    checked=read_angle(result,feature_id=75)
    require(checked.radians==tau and checked.dimension_id==record.dimension_id and
            checked.axis_origin==record.axis_origin and checked.axis_direction==record.axis_direction,
            "Full-turn selection displaced the original axis")
    changes[HISTORY]=result
    return {k:v for k,v in changes.items() if v!=streams[k]}

