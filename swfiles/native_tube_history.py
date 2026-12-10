# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the measured ResolvedFeatures fields belonging to one native tube configuration."""
from math import isclose, isfinite
from struct import pack, unpack_from

from .native_body_position import require
from .native_patterned_cut_depth_bounds import patch_box
from .native_tube_sketch_history import pad_profile_witnesses, sketch_fields
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.configured_tube import _drivers, _geometry


def _views(values):
    _,h,w,length=(x/1000 for x in values)
    def extent(n):
        middle=n/2
        radius=middle+middle*.1
        return middle,radius,middle-radius,middle+radius
    x,xr,xlo,_=extent(length)
    y,yr,_,yhi=extent(h)
    z,zr,zlo,zhi=extent(w)
    return (((xlo,yhi,0.),(xr,-xr,yr,-yr),(x,y,0.)),
            ((xlo,0.,-zhi),(xr,-xr,zr,-zr),(x,0.,-z)),
            ((0.,yhi,-zlo),(zr,-zr,yr,-yr),(0.,y,-z)))


def _plane_views(data,out,names,legacy,before,after):
    sources,targets=_views(before),_views(after)
    planes=[n for n in names if n.object_id in (2,3,4)]
    require([(n.object_id,n.value) for n in planes]==[(2,"Front Plane"),(3,"Top Plane"),(4,"Right Plane")],
            "Unexpected native tube datum owners")
    for n,anchor,rect,old,new in zip(planes,(287,283,287),(434,477,481),sources,targets,strict=True):
        corner=n.offset+anchor-(12 if legacy else 0)
        at=n.offset+rect-(16 if legacy else 0)
        require(data[at-16:at]==bytes.fromhex("00000000000000000000000000f03f00")
                and data[at+32:at+47]==bytes.fromhex("000000000000fcfffffffcffffff00"),
                "Unknown native tube datum-view footprint")
        for offset,prior,next_values in zip((corner,at,at+47),old,new,strict=True):
            patch_box(out,offset,prior,next_values)


def _pad_dimension(data,out,start,end,names,scalars,legacy,before,after):
    cols=[s for s in scalars if start < s.offset < end]
    require(len(cols)==1 and cols[0].object_id==33
            and [n.value for n in names if n.offset==cols[0].name_offset]==["D1"], "Unknown tube Pad length owner")
    dimension=cols[0]
    kinds=dict((name,at+start) for at,name in read_classes(data[start:end]))
    required=("moEndSpec_c","moFeatureDimHandle_c","ParallelPlaneDistanceDim_c","moFromEndSpec_c","moConfigBuilderFeature_c")
    require(all(k in kinds for k in required)
            and kinds["moEndSpec_c"]<kinds["moFeatureDimHandle_c"]<kinds["ParallelPlaneDistanceDim_c"]
            <dimension.name_offset<dimension.offset<kinds["moFromEndSpec_c"]<kinds["moConfigBuilderFeature_c"]
            and data[dimension.offset+8:dimension.offset+16]==bytes(3)+pack("<I",33)+b"\x01",
            "The saved D1 length does not belong to the original native extrusion")
    at=dimension.offset
    shift=53 if legacy else 55
    require(data[at+shift+496:at+shift+504]==pack("<ii",0,-1)
            and data[at+shift+512:at+shift+520]==pack("<II",8,16)
            and data[at+shift+520:at+shift+528]==pack("<II",1,1),
            "Unexpected native tube Pad dimension cache")
    for off in (0,shift,shift+334,shift+358,shift+504,shift+528):
        patch_box(out,at+off,(before[3]/1000,),(after[3]/1000,))
    if before[:3] != after[:3]:
        pad_profile_witnesses(out,at,legacy,before,after)


def rewrite_history(data, before_mm, after_mm, version):
    """Update selected history from (wall, height, width, Pad length) in millimetres."""
    require(version in (9000,17000),"Unknown native tube version")
    before,after=tuple(before_mm),tuple(after_mm)
    for dims in (before,after):
        require(len(dims)==4 and all(isfinite(x) and x>0 for x in dims) and 2*dims[0]<min(dims[1:3]),
                "The tube needs a positive wall thinner than each half-profile")
    names=read_names(data)
    owners=[n for n in names if n.object_id in (23,38)]
    require([(n.value,n.object_id) for n in owners]==[("Sketch1",23),("Boss-Extrude1",38)],
            "The selected configuration has another feature history")
    scalars=read_scalars(data,names,sw_version=version)
    sketch,pad=(n.offset for n in owners)
    end=min((n.offset for n in names if n.object_id is not None and n.offset>pad),default=len(data))
    owned=data[sketch:pad]
    dims=_drivers(owned,sketch,names,scalars,version)
    geometry=_geometry(owned)
    require(geometry and dims and all(isclose(dims[k],v,rel_tol=0,abs_tol=1e-8)
                                      for k,v in zip(("D1","D2","D3"),before[:3])),
            "The saved sketch geometry and driving dimensions must belong to the selected tube")
    legacy=version==9000
    out=bytearray(data)
    if before[:3]!=after[:3]:
        sketch_fields(data,out,sketch,pad,scalars,geometry[0],legacy,before,after)
    _plane_views(data,out,names,legacy,before,after)
    _pad_dimension(data,out,pad,end,names,scalars,legacy,before,after)
    return bytes(out)
