# SPDX-License-Identifier: LGPL-2.1-or-later
"""Apply the native principal-plane support and model-space graphics to a new loose sketch."""
from struct import pack, unpack_from
from math import isfinite
import re

from .native_body_position import HISTORY, require
from .native_loose_principal_planes import FRAMES, set_support, world
from .native_loose_polyline import _DISPLAY, _LINE_STYLE, _drivers, _geometry_caches, _write

def orient_fresh(streams, role, *, ellipse):
    from .native_loose_ellipse import _STYLE, _bounds, _directions, _ellipse
    require(role in ("XZ_Plane","YZ_Plane"), "Unsupported native loose-sketch support")
    history=bytearray(streams[HISTORY])
    display=bytearray(streams[_DISPLAY])
    rotate=role=="YZ_Plane"
    def local(pt):
        return (-pt[1],pt[0]) if rotate else tuple(pt)
    def to_world(pt):
        return world(role,local(pt))
    if ellipse:
        owners,coords,points,pos,value,major,minor,_=_ellipse(history,sketch_name="Sketch1")
        _,_,u,v=_directions(points)
        bounds=_bounds(points[0],major,minor,u,v)
        p0,p1=points[0],points[3]
        scalar=pos-54
        tag,offsets,count=_STYLE,(0,24,48,72,96,144),1
    else:
        owners,pos,value,coords,points=_drivers(history,sketch_name="Sketch1")
        bounds=points
        p0,p1=points[:2]
        scalar=pos
        tag,offsets,count=_LINE_STYLE,(0,24),3
    require(abs(p1[0]-p0[0]-value)<2e-13 and abs(p1[1]-p0[1])<2e-13 and value>0,
            "Expected a positive center/apex or line-end horizontal distance")
    primitives=[m.end() for m in re.finditer(re.escape(tag),display)]
    require(len(primitives)==count,"Unexpected loose-sketch model graphics")
    for start in primitives:
        for delta in offsets:
            at=start+delta
            pt=unpack_from("<3d",display,at)
            require(pt[2]==0., "The neutral graphics primitive is outside the sketch plane")
            _write(display,at,pt,to_world(pt[:2]))
    # The datum witness points are local. The rendered callout anchor is world-space.
    # Retain the neutral along-line fraction and perpendicular label offset, measured
    # relative to the edited first line or ellipse radius.
    normal=unpack_from("<3d",history,scalar+924)
    along,perp=unpack_from("<2d",history,scalar+948)
    require(abs(normal[0])<1e-12 and normal[1:]==(-1.,0.) and isfinite(along) and isfinite(perp) and perp>0,
            "Unexpected neutral sketch dimension label")
    label=to_world((p0[0]+along*value+perp*normal[0],p0[1]+perp*normal[1]))
    axis=FRAMES[role][2][2::3]
    label=tuple(x+.0001*n for x,n in zip(label,axis,strict=True))
    old_label=unpack_from("<3d",history,scalar+631)
    _write(history,scalar+631,old_label,label)
    if rotate:
        for at,pt in zip(coords,points,strict=True):
            _write(history,at,pt,local(pt))
        for delta,pt in zip((980,1004,1028,1052),(p0,p0,p1,p1),strict=True):
            _write(history,scalar+delta,(*pt,0.),(*local(pt),0.))
        _write(history,scalar+924,normal,(1.,normal[0],0.))
        _write(history,scalar+1118,(1.,0.,0.),(-0.,1.,0.))
        if not ellipse:
            # The segment's own horizontal relation becomes vertical too.
            require(unpack_from("<I",history,scalar+135)[0]==4,"Expected the horizontal first-line relation")
            history[scalar+135:scalar+139]=pack("<I",5)
    changes=_geometry_caches(streams,history,owners,display,bounds,[local(pt) for pt in bounds],target_role=role)
    updated=changes[HISTORY]
    if rotate:
        before=b"sgPntPntHorDist"
        after=b"sgPntPntVertDist"
        tag=b"\xff\xff\x01\x00"+pack("<H",len(before))+before
        require(updated.count(tag)==1,"Ambiguous horizontal relation in the source sketch")
        updated=updated.replace(tag,b"\xff\xff\x01\x00"+pack("<H",len(after))+after)
    changes[HISTORY]=set_support(updated,"XY_Plane",role)
    return {**streams,**changes}

