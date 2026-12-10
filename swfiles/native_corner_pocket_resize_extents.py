# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the stock box and the three standard plane display extents from verified native data."""
from math import sqrt,isclose
from struct import unpack_from,pack_into
from .native_body_position import CONFIG,HISTORY,require
from .native_formed_recipient_metadata import MODEL_HEADER,HEADER,LIGHTWEIGHT,VIEW_CLASS
from .sldtree.archive import read_names

def replace_bounds(streams, history, old, new, *, before_stock_mm=(15., 15.), after_stock_mm=(15., 15.)):
    if old[:2] == new[:2] and before_stock_mm == after_stock_mm:
        return {HISTORY: history}
    actual=streams[LIGHTWEIGHT]
    require(len(actual)==1437 and actual.startswith(VIEW_CLASS,92),"Unknown rectangular viewport cache")
    left=unpack_from("<d",actual,4+6*8)[0]
    require(abs(left)<2e-15,"The stock must begin at the sketch origin")

    def boxes(size, stock_mm):
        w,h=size[0]/1000,size[1]/1000
        low=left/(old[1]/1000)*h
        cx=(w+low)/2; cy=h/2; dx=(w-low)/2;dy=h/2
        high_z, reverse = (v / 1000 for v in stock_mm)
        center_z = (high_z - reverse) / 2
        dz = (high_z + reverse) / 2
        def row(center,hd):
            return center+tuple(c+a for c,a in zip(center,hd))+tuple(c-a for c,a in zip(center,hd))+(sqrt(sum(a*a for a in hd)),)
        def radius(a):return a+.1*a
        px,py,pz=radius(dx),radius(dy),radius(dz)
        tight = (cx, cy, center_z, w, h, high_z, low, 0., -reverse, sqrt(dx*dx + dy*dy + dz*dz))
        return (tight,row((cx,cy,0.),(px,py,0.)),
                row((cx,0.,center_z),(px,0.,pz)),row((0.,cy,center_z),(0.,py,pz)),(px,py,pz))
    before,after=boxes(old, before_stock_mm),boxes(new, after_stock_mm)
    def replace(buf,at,b,a):
        stored=unpack_from("<"+"d"*len(b),buf,at)
        require(all(isclose(x,y,rel_tol=0,abs_tol=2e-14) for x,y in zip(stored,b)),"Unrecognized stock view extent")
        for i,(v,after_value) in enumerate(zip(b,a)):
            if v!=after_value:pack_into("<d",buf,at+8*i,after_value)
    light=bytearray(actual)
    for i,pos in enumerate((4,341,735,1133)):replace(light,pos,before[i],after[i])
    for key,positions in enumerate(((545,939),(561,1353),(955,1337))):
        for at in positions:replace(light,at,(before[4][key],-before[4][key]),(after[4][key],-after[4][key]))
    # Config and both document headers keep exactly the tight lightweight record.
    keys=(CONFIG,MODEL_HEADER,HEADER)
    result={LIGHTWEIGHT:bytes(light)}
    for key in keys:
        buf=streams[key];require(buf.count(actual[4:84])==1,"Stored model extents disagree across streams")
        at=buf.index(actual[4:84])
        if key in (MODEL_HEADER,HEADER):require(at==len(buf)-160,"Unknown model-header extent record")
        result[key]=buf[:at]+bytes(light[4:84])+buf[at+80:]
    names={n.object_id:n for n in read_names(history) if n.object_id in (2,3,4)}
    require(len(names)==3,"Missing reference-plane extents")
    buf=bytearray(history)
    for feat,axis,offsets in ((2,0,(287,434,442,481)),(2,1,(295,450,458,489)),
                              (3,0,(283,477,485,524)),(4,1,(295,497,505,536))):
        start=names[feat].offset
        def coords(b):
            c=b[0][axis]
            radius=b[4][axis]
            return (c-radius if axis==0 else c+radius,radius,-radius,c)
        for off,b,a in zip(offsets,coords(before),coords(after)):replace(buf,start+off,(b,),(a,))
    if before_stock_mm != after_stock_mm:
        # Native Top's first point sits at the negative Z edge of its display
        # rectangle. Right's corresponding point sits at its positive Z edge.
        for feat, sign, offsets in ((3, -1, (299, 493, 501, 540)), (4, 1, (303, 481, 489, 544))):
            def z_coords(bounds):
                center = bounds[0][2]
                extent = bounds[4][2]
                return center + sign * extent, extent, -extent, center
            for off, b, a in zip(offsets, z_coords(before), z_coords(after)):
                replace(buf, names[feat].offset + off, (b,), (a,))
    result[HISTORY]=bytes(buf)
    return result
