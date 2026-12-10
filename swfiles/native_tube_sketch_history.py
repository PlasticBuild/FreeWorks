# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write qualified coordinates and owned witness lines on the configured tube sketch."""
from math import isfinite, sqrt
from struct import pack

from .native_body_position import require
from .native_patterned_cut_depth_bounds import patch_box
from .sldtree.archive import read_classes
from .sldtree.legacy_markers import _record_fields


def _points(dims):
    t,h,w=(x/1000 for x in dims[:3])
    return ((0.,0.),(w,h),(0.,h),(w,0.),(t,t),(w-t,t),None,(w-t,h-t),(t,h-t))


def _projected_wall(wall,width):
    length=(width-wall)-wall
    squared=length*length
    require(isfinite(squared) and squared>0,"The inner tube edge cannot form a unit direction")
    return wall*(length*(1/sqrt(squared)))


def sketch_fields(data,out,start,end,scalars,group,legacy,before,after):
    owned=data[start:end]
    old_points,new_points=_points(before),_points(after)
    for off,prior,next_value in zip(group.points,old_points,new_points,strict=True):
        if prior is None:
            continue
        field=_record_fields(owned,off)
        require(field is not None,"Unknown native tube endpoint")
        patch_box(out,start+field+2,prior,next_value)
    slots={s.object_id:s.offset for s in scalars if start<s.offset<end}
    for code,old,new in zip((28,30,32),before,after):
        patch_box(out,slots[code],(old/1000,),(new/1000,))
    classes=dict((label,at+start) for at,label in read_classes(owned))
    display=classes["moDisplayDistanceDim_c"]
    measure=("moSkDimHandleOffset_c","moFavoriteHandle_c","moSkDimHandleValG2_c","sgPGMProfileData_c")
    expected=(428,860,1710,3896) if legacy else (584,1056,2074,4520)
    require(all(classes.get(k)==display+offset for k,offset in zip(measure,expected)),
            "Unknown tube annotation framing, labels or witness handles")
    edge=classes["sgPGMLoopOffsetEdgeData_c"]+6+len("sgPGMLoopOffsetEdgeData_c")
    t,h,w=(x/1000 for x in before[:3])
    nt,nh,nw=(x/1000 for x in after[:3])
    patch_box(out,edge+24,(-t,),(-nt,))

    # The offset witness lives on the inner bottom edge and projects to the
    # outer bottom edge. SOLIDWORKS can retain a sub-ULP residual in that projection.
    anchor=606 if legacy else 802
    tail=3846 if legacy else 4470
    observed=_projected_wall(t,w)
    updated=_projected_wall(nt,nw)
    for at in (anchor,anchor+24,tail):
        patch_box(out,display+at,(w/2,t,0.),(nw/2,nt,0.))
    for at in (anchor+48,anchor+72,tail+24):
        patch_box(out,display+at,(w/2,t-observed,0.),(nw/2,nt-updated,0.))
    patch_box(out,display+tail-8,(-t,),(-nt,))

    # D2 spans two points on the outer left edge. D3 spans the top edge.
    # The paired arrays contain the same attachment at each end of its leader.
    oy=1943 if legacy else 2347
    ox=3170 if legacy else 3782
    for at in (oy,oy+24,ox-40,ox-16,ox+8,ox+32):
        patch_box(out,display+at,(h,),(nh,))
    for at in (ox,ox+24):
        patch_box(out,display+at,(w,),(nw,))
    for number,(at,old,new) in enumerate(zip((824,2105,3340) if legacy else (1020,2509,3952),(t,h,w),(nt,nh,nw))):
        at+=display
        require(data[at-4:at]==pack("<i",-1) and data[at+8:at+16]==pack("<II",8,16)
                and data[at+16:at+24]==pack("<II",1,1) and data[at+32:at+36]==b"\xff\xfe\xff\x00",
                "The graphical dimension lost its native value handle")
        patch_box(out,at,(observed if number==0 else old,),(updated if number==0 else new,))
        patch_box(out,at+24,(old,),(new,))


def pad_profile_witnesses(out,at,legacy,before,after):
    h,w=before[1]/1000,before[2]/1000
    nh,nw=after[1]/1000,after[2]/1000
    bias=2 if legacy else 0
    for off in (39,63):
        patch_box(out,at+off-bias,(h,-w),(nh,-nw))
    patch_box(out,at+236-bias,(-w,-h),(-nw,-nh))
