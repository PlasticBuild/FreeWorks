# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the two native driving sketch outlines of the qualified 2024 rectangle lineage."""
from math import isclose
from struct import unpack_from, pack_into
from .native_body_position import require
from .sldtree.archive import read_names,read_scalars


def rewrite_history(raw, before_mm, after_mm):
    names=read_names(raw)
    features={n.object_id:n for n in names if n.object_id in (26,34,35,44)}
    require(features.keys()=={26,34,35,44},"Unsupported sketch/feature identities")
    nms={n.offset:n for n in names}
    scalars=read_scalars(raw,names,sw_version=17000)
    fields={r.object_id:r for r in scalars}
    require(len(fields)==len(scalars)==8,"Expected two dimensions on each native operation")
    result=bytearray(raw)

    def scalar(offset,old,new):
        actual,=unpack_from("<d",raw,offset)
        require(isclose(actual,old,rel_tol=0,abs_tol=2e-15),f"Sketch record at {offset} disagrees")
        if old!=new:pack_into("<d",result,offset,new)

    for nr,(sk,pad,wi,hi,first,second) in enumerate(((26,34,27,28,29,30),(35,44,36,37,39,40))):
        a,b=(v/1000 for v in before_mm[nr*2:nr*2+2])
        x,y=(v/1000 for v in after_mm[nr*2:nr*2+2])
        width,height=fields[wi],fields[hi]
        require(features[sk].offset<width.name_offset<height.name_offset<features[pad].offset
                and nms[width.name_offset].value!=nms[height.name_offset].value,
                "Unknown sketch dimension ownership or names")
        for row,old,new in ((width,a,x),(height,b,y)):
            require(raw[row.offset+29:row.offset+38]==bytes.fromhex('00 00 01 00 00 00 02 00 00'),
                    "Sketch dimension must be driving")
            scalar(row.offset,old,new)
        # Width/height before either dimension name are the four shared sketch points.
        at=width.name_offset
        i0,i1,i2=(449,773,619) if nr==0 else (435,759,605)
        for i in (i0,i1):scalar(at+i-1886,a,x)
        for i in (i0+8,i2):scalar(at+i-1886,b,y)
        left=at+i2-8-1886
        old,=unpack_from("<d",raw,left)
        require(abs(old)<2e-15,"Unexpected tilt of the left sketch edge")
        scalar(left,old,old/b*y)
        # Solved line endpoints and the registered chain of the closed sketch
        # follow the final length parameter. They retain the owning sketch frame.
        h0=2093 if nr==0 else 2073
        x_offsets=(3389,3413,3559,3583,4806,4830,4854,4878) if nr==0 else (3425,3449,3595,3619,4820,4844,4868,4892)
        y_offsets=(4862,4886,5024,5048) if nr==0 else (4876,4900,5038,5062)
        for i in x_offsets:scalar(height.offset+i-h0,a,x)
        for i in y_offsets:scalar(height.offset+i-h0,b,y)
        for dimid in (first,second):
            row=fields[dimid]
            require(nms[row.name_offset].value==("D1" if dimid==first else "D2")
                    and row.name_offset>features[pad].offset,"Missing native two-sided extrusion depth row")
            for off in (31,55):scalar(row.offset+off,a,x)
            for off in (39,63):scalar(row.offset+off,b,y)
            scalar(row.offset+228,-a,-x)
            scalar(row.offset+244,-b,-y)
    return bytes(result)
