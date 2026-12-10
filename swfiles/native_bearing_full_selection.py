# SPDX-License-Identifier: LGPL-2.1-or-later
"""Source-relative full-bearing end-face selection records for a single Revolution."""
from hashlib import sha256
from math import radians, tau
from struct import pack,pack_into,unpack_from

from .native_bearing_revolve_metadata import _boxes
from .native_bearing_cap_attributes import supports_sector_angle
from .native_full_revolve_history import BOX, CAP, CHOOSER, FACE, WALL, _decl, _face_header
from .native_partial_revolve_parameters import require
from .native_revolution_angle_record import read_angle
from .sldtree.archive import read_classes

# Only the bounded historic selection object uses an exact structural fingerprint.
# Its open-ended old BBox history changes after each native edit. The live face
# lists and all references that we write are read and emitted as typed records.
_PRIOR = {
    "b795df3fc530c855e15aca88f3b75797e3ce4f564422e49c9ff28cea935d460b": (11000,4,8),
    "10f14bae0794f7e02e090c50bd1a4bdc2dea0b963b41a7d8f00bd2d62a7d2b94": (17000,4,8),
    "de7058d9ea55c5a92d26f2613e4189a83fdb4f0ce48b27332eececc90d166bcf": (17000,14,17),
}
# Native side-surface numbers in loop order, with both cap-specific traversals.
_START = (11,1,8,2,9,5,18,19,20,21,22,7)
_END = (_START[0],*reversed(_START[1:]))
_ORIGINAL_WALLS = ((5,9,17),(9,2,5))
_RESTORED_WALLS = ((1,11,8),(8,1,2))


def _word(value):
    return pack("<H",value)


def _reference(base,producer,segment,cap=False):
    return pack("<3H3I",0,base,base-0x8000+3,*producer,segment) + (bytes(4) if cap else b"")


def _end(version, saved_version):
    return bytes(14) if version==11000 else bytes(10)+pack("<3I",saved_version,0,0)


def _source_rows(data, version, *, restored=None):
    require(len(data)==(308 if version==11000 else 324), "Truncated full-bearing face chooser")
    second=188 if version==11000 else 196
    base,pointer,feature,stamp=unpack_from("<HHII",data,116)
    require(0x8000<base<0xffa0 and pointer==base-0x8000+3 and feature==75 and stamp!=0,
            "Unrecognized original native face producer")
    producer=(feature,stamp)
    epoch=0 if version==11000 else unpack_from("<I",data,184)[0]
    rows=[]
    selectors=[]
    result = bytearray(_decl(CHOOSER)+_word(2))
    for number,at in enumerate((47,second+2)):
        selector=unpack_from("<I",data,at+16)[0]
        selectors.append(selector)
        result+=(_word(base+12) if number else _decl(FACE))+_face_header(5,selector)
        row=[]
        for pos in range(3):
            if pos==2: result+=bytes(2)
            result+=_decl(WALL) if not number and not pos else _word(base+14)
            segment=unpack_from("<I",data,len(result)+14)[0]
            row.append(segment)
            result+=_reference(base,producer,segment)
        rows.append(tuple(row))
        result+=_end(version,epoch)
    result+=pack("<2H",0,1)
    require(bytes(result)==data and tuple(rows) in (_ORIGINAL_WALLS,_RESTORED_WALLS),
            "Unknown full bearing wall identities or CArchive owner joins")
    old_wall_roles = tuple(rows)==_RESTORED_WALLS
    original_handles = (6672,6681) if old_wall_roles else (1438334,1438325)
    if restored is not None:
        require(old_wall_roles and version == 17000, "Restored selector belongs to a different native wall family")
        original_handles = restored.selectors
    require(tuple(selectors)==original_handles and
            epoch==(17000 if old_wall_roles else 0 if version==11000 else 11000),
            "Unrecognized full-bearing selection handles or retained source version")
    return base,producer,epoch,rows


def _partial_faces(base,producer,version):
    result=bytearray(_decl(CHOOSER)+_word(2))
    for cap,wall_ids in enumerate((_START,_END)):
        result+=(_word(base+12) if cap else _decl(FACE))+_face_header(14)
        result+=(_word(base+14) if cap else _decl(CAP))+_reference(base,producer,cap,True)
        for i,number in enumerate(wall_ids):
            result+=(_decl(WALL) if not cap and not i else _word(base+17))
            result+=_reference(base,producer,number)
        result+=_end(version,version)
    return bytes(result)+pack("<2H",0,1)


def _retained_box(box, base, producer, version, epoch, prior_rows, target, next_mark):
    tight=_boxes(radians(target),.0035,.011)[0]
    new=bytearray(_decl(BOX)+pack("<I4d",1,*tight[:3],2*tight[-1]))
    new+=box[60:68]+pack("<I",1)+box[68:96]
    for row in prior_rows:
        new+=_word(base+12)+_face_header(5)
        for i,number in enumerate(row):
            if i==2: new+=bytes(2)
            new+=_word(base+17)+_reference(base,producer,number)
        new+=_end(version,epoch)
    new+=pack("<3H",0,1,base+69)
    previous=bytearray(box[-119:])
    pack_into("<I",previous,4,0)
    pack_into("<I",previous,32,next_mark)
    new+=box[24:60]+previous
    return bytes(new)


def rewrite_face_selection(source_history, updated_parameters, version, target_degrees, *, restored=None):
    """Populate both new cap/side lists and retain the previous full-face selection in its history."""
    require(version in (11000,17000) and supports_sector_angle(target_degrees), "Unmeasured full-to-partial bearing format")
    owner=read_angle(source_history,feature_id=75)
    changed=read_angle(updated_parameters,feature_id=75)
    require(owner.dimension_id==changed.dimension_id==71 and owner.name==changed.name=="Revolve2"
            and owner.axis_direction==changed.axis_direction and owner.axis_origin==changed.axis_origin
            and len(source_history)==len(updated_parameters) and abs(owner.radians-tau)<2e-14
            and abs(changed.radians-radians(target_degrees))<2e-14,
            "Changed full or partial bearing parameter owner")
    classes=read_classes(source_history)
    turns=[at for at,k in classes if k=="moRevolution_c"]
    require(len(turns)==1,"Expected one originating Revolution")
    names=(CHOOSER,BOX,"moLineRef_w")
    sites=[(at,k) for at,k in classes if turns[0]<at<owner.end_spec and k in names]
    require([k for _,k in sites]==list(names),"Missing full bearing feature-owned selection records")
    ch,bo,axis=(i for i,_ in sites)
    require(ch-turns[0]==235 and source_history[ch:axis]==updated_parameters[ch:axis],
            "Native bearing chooser overlaps another edit")
    box=source_history[bo:axis]
    if restored is not None:
        require(restored.source_sha256 == sha256(source_history[ch:axis]).digest(),
                "Restored wall evidence belongs to a different native history")
    profile = ((17000, restored.mark, restored.mark+3) if restored is not None
               else _PRIOR.get(sha256(box).hexdigest()))
    require(profile and profile[0]==version and unpack_from("<I",box,len(box)-87)[0]==profile[1],
            "Unmeasured preceding full-bearing selection history")
    base,producer,epoch,rows=_source_rows(source_history[ch:bo],version,restored=restored)
    require(unpack_from("<H",box,92)[0]==base+10 and unpack_from("<H",box,96)[0]==base+12
            and (tuple(rows)==_RESTORED_WALLS)==(profile[1]>=14),
            "Live and retained bearing face lists disagree on their source lineage or class handles")
    # The History folder contains a separate component-feature link to the creator
    # of the modeled faces. Its legacy version is 16 bytes shorter.
    links=[i for i,k in classes if k=="moCompFeature_c" and i<turns[0]]
    producer_at=(90 if version==11000 else 106)
    require(len(links)==1 and source_history[links[0]+producer_at:links[0]+producer_at+8]==pack("<II",*producer),
            "The selected bearing faces do not belong to the original Revolution producer")
    faces=_partial_faces(base,producer,version)
    bounds=_retained_box(box,base,producer,version,epoch,rows,target_degrees,profile[2])
    result=updated_parameters[:ch]+faces+bounds+updated_parameters[axis:]
    checked=read_angle(result,feature_id=75)
    require(checked.radians==changed.radians and checked.axis_direction==owner.axis_direction,
            "New bearing face lists displaced the owning angular parameter")
    return result
