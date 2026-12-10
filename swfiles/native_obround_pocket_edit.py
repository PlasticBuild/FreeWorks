# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the editable 2024 blind Pocket and its sketch/display parameters, in metres."""
from math import atan2, cos, dist, hypot, isclose, isfinite, radians, sin
from struct import pack, pack_into, unpack_from

from .native_body_position import HISTORY, KEYWORDS, CONFIG, require
from .native_counterbore_pmi import PMI
from .native_double_bore_records import _display_caches
from .native_obround_hole_position import inside_straight_sides
from .native_obround_pocket_annotations import keywords, update_pmi
from .sldtree.archive import read_names, read_scalars
from .sldtree.obround_pocket_support import _class, _face_owner, cut_timestamp
from .sldtree.raw_array_sketches import _record_heads, _tables


def _near(a,b):
    return isfinite(a) and isfinite(b) and abs(a-b) <= 2e-14


def _set(data, changed, at, before, after):
    fields = "<" + "d"*len(before)
    require(all(_near(actual, old) for actual,old in zip(unpack_from(fields,data,at),before)),
            "An owned native Pocket parameter no longer agrees with its saved geometry")
    if before != after:
        pack_into(fields,changed,at,*after)


def _initial_pad_height(cut):
    boundary = _class(cut, "moFromSktEnt3IntSurfIdRep_c")
    original = unpack_from("<4d", cut, boundary+235)
    require(original == unpack_from("<4d",cut,boundary+449) and original[:2] == (.01, 0.)
            and isfinite(original[2]) and original[2] > 0
            and _near(original[3], hypot(.030,.010,2*original[2])),
            "The nested cut selectors disagree on their original support")
    return 2*original[2]


def rewrite_history(history, old_center, old_d, old_depth, new_center, new_d, new_depth, *, pattern_followers=0):
    require(pattern_followers in (0,1,2), "Unknown number of downstream native pattern operations")
    shift = 4*pattern_followers
    names = read_names(history)
    features = [r for r in names if r.object_id is not None]
    require([r.object_id for r in features[-4:]] == [26,35,36,44],"Expected the four obround Pocket feature owners")
    original, pad, sketch, pocket = features[-4:]
    rows = read_scalars(history,names,sw_version=17000)
    by_id = {s.object_id:s for s in rows if not s.retired}
    require(len(by_id)==6 and set(by_id)=={27,28,29,30,37,39} and pad.offset<by_id[30].offset<sketch.offset
            and sketch.offset<by_id[37].offset<pocket.offset<by_id[39].offset,
            "Unrecognized native stock and Pocket dimension ownership")
    old_d,old_depth = (_canonical(proposed,by_id[key].value)
                       for proposed,key in ((old_d,37),(old_depth,39)))
    if _near(old_d,new_d): new_d = old_d
    if _near(old_depth,new_depth): new_depth = old_depth
    height = by_id[30].value
    require(all(isfinite(z) and 0<z<height for z in (old_depth,new_depth)),
            "The new Pocket must finish above the bottom of the stock")
    cut_timestamp(history[pocket.offset:],shift)
    inside_straight_sides(new_center,new_d)
    owned = history[sketch.offset:pocket.offset]
    _face_owner(owned,height,shift)
    tables = _tables(owned,_record_heads(owned))
    require(len(tables)==2 and [(len(rs),pt) for _,rs,pt in tables]==[(2,True),(1,False)],
            "Expected an independent circle on the Pad cap")
    cp, rp = [sketch.offset + at + 66 for at in tables[0][1]]
    arc, = tables[1][1]
    require(unpack_from("<HH",owned,arc+64) == (1,1) and unpack_from("<H",owned,arc+84)[0]==0,
            "The native saved slot no longer owns exactly one circle")
    center = unpack_from("<2d",history,cp)
    rim = unpack_from("<2d",history,rp)
    require(dist(center,old_center)<2e-14 and _near(dist(center,rim)*2,old_d),
            "The native circle center/radius disagrees with its feature")
    point_changed = dist(center,new_center) >= 2e-14
    if not point_changed: new_center = center
    d,e = by_id[37].offset,by_id[39].offset
    labels = {r.offset:r.value for r in names}
    require(labels[by_id[39].name_offset]=="D1" and history.startswith(
                pack("<BBIiiHHiiH",0,0,15,2,0,0x80c3+shift,0,-1,0,0x80d2+shift)+bytes.fromhex("7f77feffffffffffffff"), d+29),
            "The added diameter must be driving and refer to the sole arc slot")
    drives = _display_caches(history,d,pocket.offset,(pack("<H",0x80e4+shift),))
    require(len(drives)==1, "Unknown native circular Pocket diameter display")
    direct, stored = drives[0]
    require(unpack_from("<I",history,e-38)[0] in (1,2) and history[e-40:e-38]==pack("<H",0x8120+shift)
            and history[e+532:e+538]==bytes.fromhex("000200270400") and history[e+538] in (0x80,0x82)
            and history[e+567:e+583]==pack("<4I",8,16,1,1), "Unknown native Pocket length definition")
    changed=bytearray(history)
    if point_changed or old_d!=new_d:
        # After a real sketch parameter edit SOLIDWORKS stores its full circle's
        # construction endpoint at 17 degrees in these independent documents.
        angle=radians(17)
        if pattern_followers:
            angle=atan2(rim[1]-center[1],rim[0]-center[0])
            require(abs(angle-radians(17))<1e-10, "Unmeasured orientation of the patterned circle's stored rim")
        new_rim=(new_center[0]+new_d/2*cos(angle),new_center[1]+new_d/2*sin(angle))
        _set(history,changed,cp,center,new_center)
        _set(history,changed,rp,rim,new_rim)
    for at in (d,direct,stored):
        _set(history,changed,at,(old_d,),(new_d,))
    for at in (direct+16,direct+64):
        _set(history,changed,at,(*center,0.),(*new_center,0.))
    _set(history,changed,stored-24,(hypot(*center,height),),(hypot(*new_center,height),))
    leader=unpack_from("<3d",history,direct-329)
    # Changing the parent height retains the original world-positioned label.
    # Both independently stored initial selection boxes carry its original height.
    original_height=_initial_pad_height(history[pocket.offset:])
    dx,dy = leader[0]-center[0], leader[1]-center[1]
    # Native diameter edits can slide the same attached leader along its 2:1
    # ray. Preserve the actual local offset, including its author's clearance.
    require(isfinite(dx) and isfinite(dy) and dx>0 and dy>0 and _near(dx,2*dy)
            and any(_near(leader[2],v) for v in (height,height+.0001,original_height,original_height+.0001)),
            "The Pocket diameter has a custom label location")
    if point_changed:
        _set(history,changed,direct-329,leader,(new_center[0]+dx,new_center[1]+dy,height))
    x,y=center
    nx,ny=new_center
    edge=x+old_d/2
    new_edge=nx+new_d/2
    _set(history,changed,e+31,(edge,y,height),(new_edge,ny,height))
    _set(history,changed,e+55,(edge,y,height-old_depth),(new_edge,ny,height-new_depth))
    _set(history,changed,e+228,(-edge,height,-y),(-new_edge,height,-ny))
    for at in (e,e+583):
        _set(history,changed,at,(old_depth,),(new_depth,))
    derived=height-(height-old_depth)
    new_derived=height-(height-new_depth)
    for at in (e+397,e+421,e+559):
        _set(history,changed,at,(derived,),(new_derived,))
    if point_changed or old_d!=new_d or old_depth!=new_depth:
        pack_into("<I",changed,e-38,2 if old_depth!=new_depth else 1)
        changed[e+538]=0x82
    return bytes(changed),(sketch.value,labels[by_id[37].name_offset],pocket.value),(old_d,old_depth),(new_d,new_depth)


def _canonical(proposed, native):
    require(_near(proposed,native),"The imported circular Pocket dimension changed since opening")
    return native


def edit_records(streams, *, before_center_m, before_diameter_m, before_depth_m, center_m, diameter_m, depth_m):
    from .native_obround_pocket_records import _config
    history=streams[HISTORY]
    updated,labels,old,new=rewrite_history(history,tuple(before_center_m),before_diameter_m,before_depth_m,
                                            tuple(center_m),diameter_m,depth_m)
    if updated==history:
        return {}
    changes={HISTORY:updated}
    if old!=new:
        stem,_,_=_config(streams[CONFIG])
        changes[PMI]=update_pmi(streams[PMI],stem,labels,old,new)
        changes[KEYWORDS]=keywords(streams[KEYWORDS],streams[CONFIG],labels,old,new)
    return {k:v for k,v in changes.items() if v!=streams[k]}

