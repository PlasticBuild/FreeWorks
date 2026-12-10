# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the actual solved stock sketch when a patterned obround's span changes."""
from decimal import Decimal, ROUND_HALF_UP
from math import dist, hypot, isclose
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import escape
import zlib

from .native_body_position import HISTORY, KEYWORDS, PARTITION, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_grid_labels import _wide
from .native_obround_pattern_outline_bounds import boxes, rewrite_boxes
from .native_obround_pattern_stock_face import rewrite_selected_face
from .native_obround_pattern_stock_outline import rewrite_outline
from .native_obround_pocket_edit import _set
from .native_obround_pocket_parent import _GEOMETRY_ID
from .native_obround_pmi_identity import _CONFIG
from .sldtree.archive import read_names, read_scalars
from .sldtree.named_rectangles import handles
from .sldtree.obround_outline import stock_outline
from .sldtree.obround_pattern import _direction, _mirror_settings
from .sldtree.obround_pocket_support import _class, _face_owner
from .sldtree.raw_array_sketches import _record_heads, _tables


def _axis(p,q):
    length=dist(p,q)
    require(length>1e-12,"A native stock rail collapsed")
    return tuple((b-a)/length for a,b in zip(p,q))


def _stock_fields(points, d, r, pad, height, span, pad_endpoint):
    a,b,c,up,_,_=points
    extension = points[pad_endpoint]
    dx,dy=_axis(a,b)
    return {
        d+745:(dy,-dx,0), d+801:(*a,0), d+825:(*a,0), d+849:(*b,0), d+873:(*b,0),
        d+939:(dx,dy,0), d+1019:(dist(a,b),), d+1043:(span,),
        r+802:(*c,0),r+850:(*c,0),r+1020:(hypot(*c),),r+1492:(*b,0),r+1516:(*up,0),
        pad+101:(*extension,0), pad+125:(*extension,height), pad+298:(-extension[0],0,-extension[1]),
    }


def _selected_face(history, model, begin, end, previous, target, name, height, before_partition, after_partition):
    require(history.count(_GEOMETRY_ID,begin,end)==1,"Missing the original saved top face")
    at=history.index(_GEOMETRY_ID,begin,end)
    size,packed=unpack_from("<II",history,at+16)
    require(0<packed<=size<10000 and at+24+packed<=end
            and unpack_from("<IBI",history,at-9)==(packed+37,0,packed+32),"Inconsistent archived face sizes")
    zipped=history[at+24:at+24+packed]
    obj=zlib.decompressobj()
    raw=obj.decompress(zipped,size+1)
    require(obj.eof and not obj.unused_data and len(raw)==size and zlib.compress(raw,1)==zipped,
            "Unknown native top-face compression")
    face=rewrite_selected_face(raw,before_points_m=previous,after_points_m=target,pad_name=name,height_m=height,
                               source_partition=before_partition,result_partition=after_partition)
    encoded=zlib.compress(face,1)
    n=len(encoded)
    return bytes(model[:at-9])+pack("<IBI",n+37,0,n+32)+_GEOMETRY_ID+pack("<II",len(face),n)+encoded+bytes(model[at+24+packed:])


def _history(source, previous, target, new_span, new_partition, pitch_mm):
    h=source[HISTORY]
    names=read_names(h)
    rows={n.object_id:n for n in names if n.object_id is not None}
    owners=[n.object_id for n in names if n.object_id is not None and n.object_id>=26]
    require(owners in ([26,35,36,44,51],[26,35,36,44,51,52]),"Unknown obround owners")
    mirrored=52 in rows
    head,start,outline,cut,pattern=(rows[n].offset for n in (26,35,36,44,51))
    first=h[head:start]
    require(stock_outline(first)==previous,"The saved native stock sketch differs from its source")
    tables=_tables(first,_record_heads(first))
    pt=next(t[1] for t in tables if t[2])
    params={s.object_id:s for s in read_scalars(h,names,sw_version=17000) if not s.retired}
    old_span, height, pitch=params[27].value,params[30].value,params[46].value
    point_class=0x80be if mirrored else 0x80ba
    selected=handles(h,params[27].offset+43,point_class)
    require(selected is not None and set(selected)=={0,1} and
            unpack_from("<HHii",h,params[28].offset+43)==(point_class+13,0,-1,0) and
            abs(pitch*1000-pitch_mm)<1e-8,
            "The stock length, end radius or pattern spacing has another native owner")
    require(len(pt)==8 and all(isclose(dist(v[1],v[2]),params[28].value,abs_tol=2e-14,rel_tol=0)
            for v in (previous,target)) and all(isclose(dist(v[0],v[1]),dim,abs_tol=2e-14,rel_tol=0)
            for v,dim in ((previous,old_span),(target,new_span))),"The stock span or driving right radius changed owners")
    length=head+_class(first,"moDisplayDistanceDim_c")
    radial=head+_class(first,"moDisplayRadialDim_c")
    parallel=start+_class(h[start:outline],"ParallelPlaneDistanceDim_c")
    require(unpack_from("<4I",h,length+1027)==(8,16,1,1) and unpack_from("<4I",h,radial+1028)==(8,16,1,1),
            "Unsupported sketch dimension display fields")
    changed=bytearray(h)
    for i,(p,q) in enumerate(zip(previous,target)):
        _set(h,changed,head+pt[i]+66,p,q)
    _set(h,changed,params[27].offset,(old_span,),(new_span,))
    extension = unpack_from("<2d",h,parallel+101)
    source_end = [i for i in (1,3) if dist(previous[i],extension)<2e-14]
    require(len(source_end)==1,"The Pad height annotation selects an unknown stock endpoint")
    # Both ends of the height annotation use one corner of the right arc.
    # SOLIDWORKS chooses the corner farther along +X; preserve ties at the
    # original corner so an unchanged edit retains its own display placement.
    before_end, = source_end
    after_end = before_end
    if previous != target and abs(target[1][0]-target[3][0])>2e-14:
        after_end = max((1,3),key=lambda i:target[i][0])
    old_fields=_stock_fields(previous,length,radial,parallel,height,old_span,before_end)
    new_fields=_stock_fields(target,length,radial,parallel,height,new_span,after_end)
    for at,old in old_fields.items():
        _set(h,changed,at,old,new_fields[at])
    piece=h[outline:cut]
    stamp=_face_owner(piece,height,8 if mirrored else 4,cap_origin=previous[5])
    _set(h,changed,outline+_class(piece,"moFaceRefPlnData_c")+533,previous[5],target[5])
    pat=pattern+2+len(_wide(rows[51].value))
    edge_end=rows[52].offset-23 if mirrored else len(h)
    segment=h[pat:edge_end]
    require(_direction(segment,height,stamp,mirrored,upper=previous[3:5]),"The original pattern direction changed")
    line=pat+_class(segment,"moCompEdge_c")+374
    def edge(points):
        a,b=points[3:5]
        return (dist(a,b),*a,height,*_axis(a,b),0)
    _set(h,changed,line,edge(previous),edge(target))
    # D3 is attached to the actual repeated center and aligned to the upper
    # rail. Its direction runs opposite the stored edge's native parameter.
    d3=params[46].offset
    center=unpack_from("<3d",h,d3+31)
    require(isclose(center[2],height,rel_tol=0,abs_tol=2e-14),"The pattern seed is not on the Pad cap")
    def dimension_frame(points):
        vx,vy=_axis(points[4],points[3])
        x,y,_=center
        return {
            55:(x+pitch*vx,y+pitch*vy,height),
            105:(vx,vy,0),
            156:(vx,0,vy,vy,0,-vx,0,1,0),
            228:(-x*vx-y*vy,-height,y*vx-x*vy),
        }
    before_frame,after_frame=dimension_frame(previous),dimension_frame(target)
    for offset,expected in before_frame.items():
        _set(h,changed,d3+offset,expected,after_frame[offset])
    if mirrored:
        mirror=rows[52].offset+2+len(_wide(rows[52].value))
        settings=_mirror_settings(h[mirror:])
        require(settings and settings[:3]==((51,),False,3),"A different Mirror datum or seed is selected")
        _set(h,changed,mirror+963,unpack_from("<4d",h,mirror+963),boxes(previous,height)[5])
    result=_selected_face(h,changed,outline,cut,previous,target,rows[35].value,height,source[PARTITION],new_partition)
    span_name=next(n.value for n in names if n.offset==params[27].name_offset)
    return result,height,old_span,(span_name,rows[26].value)


def resize_outline(streams,*,before_points_m,after_points_m,after_span_m,pitch_mm):
    old,new=tuple(map(tuple,before_points_m)),tuple(map(tuple,after_points_m))
    require(len(old)==len(new)==6 and all(len(p)==2 for p in (*old,*new)),"The full stock outline is required")
    partition=rewrite_outline(streams[PARTITION],before_points_m=old,after_points_m=new,pitch_mm=pitch_mm)
    history,height,before,(name,owner)=_history(streams,old,new,after_span_m,partition,pitch_mm)
    result=rewrite_boxes(streams,old,new,height)
    xml=streams[KEYWORDS]
    require(xml.startswith(b'\x86<?xml '),"Unknown stock sketch keyword framing")
    root=fromstring(xml[1:])
    matches=[n for n in root if n.tag=="Sketch" and n.get("id")=="26" and n.get("Name")==owner]
    require(len(matches)==1 and len(matches[0])==3,"Ambiguous stock sketch index")
    def display(v):
        return format((Decimal(str(v))/Decimal(".0254")).quantize(Decimal(".01"),rounding=ROUND_HALF_UP),"f").rstrip("0").rstrip(".")
    old_index,new_index=display(before),display(after_span_m)
    require([v.text for v in matches[0] if v.get("Name")==name]==[old_index],"The indexed span differs from its driving value")
    tag=('<Dimension Name="'+escape(name,{'"':'&quot;'})+'">').encode()
    lo=xml.index(b'<Sketch id="26" ');hi=xml.index(b'</Sketch>',lo)
    token=tag+old_index.encode()+b'</Dimension>'
    require(xml.count(token,lo,hi)==1,"The stock sketch span index is ambiguous")
    at=xml.index(token,lo,hi)+len(tag)
    result[KEYWORDS]=xml[:at]+new_index.encode()+xml[at+len(old_index):]
    pmi=bytearray(streams[PMI])
    bare=b"<objID=10>"
    qualified=bare+_CONFIG+(root.get("Name")+".SLDPRT>").encode()
    at=caption_offset(pmi,(name+"@"+owner).encode(),b"<DIM>",object_id=10,
                      reference_owner=bare,qualified_owner=qualified)
    require(isclose(unpack_from(">d",pmi,at)[0],before,abs_tol=2e-14,rel_tol=0),
            "The semantic span disagrees with its owner")
    pack_into(">d",pmi,at,after_span_m)
    return {**streams,**result,PMI:bytes(pmi),PARTITION:partition,HISTORY:history}
