# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind a blind Revolution's D1 and its model-space and drawing-space angular witnesses."""
from dataclasses import dataclass
from math import cos, hypot, isclose, isfinite, pi, sin, tau
from struct import pack, pack_into, unpack_from

from .sldtree.archive import read_classes, read_names, read_scalars


@dataclass(frozen=True)
class AngleRecord:
    feature_id: int
    name: str
    dimension_id: int
    radians: float
    end_spec: int
    dimension: int
    axis_origin: tuple
    axis_direction: tuple
    matrix: int
    moving_ray: int


def _require(test, message):
    if not test:
        raise ValueError(message)


def _close(a, b):
    return isclose(a, b, abs_tol=2e-14, rel_tol=0)


def _subtract(a, b):
    return tuple(x-y for x,y in zip(a,b))


def _cross(a, b):
    x,y,z = a
    u,v,w = b
    return (y*w-z*v, z*u-x*w, x*v-y*u)


def read_angle(data, *, feature_id=None):
    """Read one explicitly declared additive Revolution, sketch-axis reference and angular D1."""
    classes = read_classes(data)
    owners = [p for p,k in classes if k == "moRevolution_c"]
    ends = [p for p,k in classes if k == "moRevEndSpec_c"]
    _require(len(owners) == len(ends) == 1, "Expected one explicitly owned native Revolution end specification")
    begin, end = owners[0], ends[0]
    names = read_names(data)
    owner = [n for n in names if begin < n.offset < end and n.object_id]
    _require(len(owner)==1 and owner[0].offset == begin+20 and
             (feature_id is None or owner[0].object_id == feature_id),
             "The angle does not belong to the selected Revolution")
    axes = [p for p,k in classes if begin<p<end and k=="moLineRef_w"]
    _require(len(axes)==1 and end-axes[0] in (225,245,249,253,280) and data[end-1]==0
             and data[end+20:end+72]==pack("<I24x2d8x",1,.01,.01),
             "Unknown native Revolution axis or end mode")
    length,*frame = unpack_from("<7d",data,end-57)
    origin, direction = tuple(frame[:3]),tuple(frame[3:])
    _require(all(map(isfinite,(length,*frame))) and length>0 and _close(hypot(*direction),1.),
             "Invalid native Revolution axis frame")
    display_types = {"moDisplayAngularDim_c","moFeatureDimHandle_c","AngleDim_c","moAngleParameter_c"}
    frames = [(p-end,k) for p,k in classes if end<p<=end+820 and k in display_types]
    _require([k for p,k in frames] == ["moDisplayAngularDim_c","moFeatureDimHandle_c","AngleDim_c","moAngleParameter_c"]
             and tuple(p for p,k in frames) in ((72,503,620,640),(72,655,784,804),(72,655,788,808)),
             "Unrecognized native angular dimension ownership chain")
    param = end + frames[-1][0]
    label = [n for n in names if n.offset==param+24 and n.value=="D1"]
    _require(len(label)==1,"The native angular parameter is missing D1")
    values = [v for v in read_scalars(data,names) if v.name_offset==label[0].offset and v.offset==param+56]
    _require(len(values)==1 and 0 < values[0].object_id < 1 << 24 and values[0].object_id!=owner[0].object_id,
             "The Revolution D1 does not identify a driving parameter")
    return _bind_display(data, owner[0].object_id, owner[0].value, values[0].object_id,
                         end, values[0].offset, origin, direction)


def _bind_display(data, feature_id, feature_name, dimension_id, end, q, origin, direction):
    """Bind a resolved native angle to its independently stored annotation and transform."""
    _require(0 <= q and q+1010 <= len(data), "Truncated angular parameter or display")
    a, = unpack_from("<d",data,q)
    _require(isfinite(a) and 0 < a <= tau+2e-14
             and data[q+8:q+11] == bytes(3) and data[q+15:q+31] == bytes(16)
             and data[q+497:q+513] == bytes.fromhex("00000000fffeff0000000000ffffffff")
             and data[q+521:q+537] == pack("<4I",8,16,1,1)
             and _close(unpack_from("<d",data,q+537)[0],a), "Native angle or independent display value disagrees")
    markers = [q+i for i in (929,951) if data[q+i:q+i+8]==bytes.fromhex("fffeff0000000100")
               and data[q+i+8:q+i+9] in (b"\x00",b"\x01")]
    _require(len(markers)==1,"Missing or ambiguous angular display transform")
    marker, = markers
    base = marker+9
    _require(base+80 <= len(data), "Truncated angular display basis")
    return AngleRecord(feature_id,feature_name,dimension_id,a,end,q,origin,direction,base,base+24*data[marker+8])


def _vectors(data, record):
    """Recover turn sense from the two actual annotation rays about the selected native axis."""
    q=record.dimension
    start = unpack_from("<3d",data,q+31)
    endpoint = unpack_from("<3d",data,q+55)
    center = unpack_from("<3d",data,q+79)
    radial = _subtract(start,center)
    normal = tuple(x / hypot(*record.axis_direction) for x in record.axis_direction)
    _require(_close(hypot(*radial),.001) and
             _close(hypot(*_cross(_subtract(center,record.axis_origin),normal)),0.) and
             _close(sum(x*y for x,y in zip(radial,normal)),0.),
             "The angular display pivot or fixed ray is unrelated to the selected axis")
    tangent = _cross(normal,radial)
    def end(angle, sign):
        return tuple(p + u*cos(angle) + sign*v*sin(angle) for p,u,v in zip(center,radial,tangent))
    senses = [s for s in (-1,1) if all(_close(x,y) for x,y in zip(end(record.radians,s),endpoint))]
    _require(len(senses)==1,"Cannot disambiguate the angular display turn about its source axis")
    return lambda angle:end(angle,senses[0])


def rewrite_partial(data, record, angle):
    """Retarget one already-partial measured angle, preserving its axis, owner and annotations."""
    _require(read_angle(data,feature_id=record.feature_id)==record,"The Revolution changed before its angle was written")
    return _rewrite_bound_display(data, record, angle)


def _rewrite_bound_display(data, record, angle):
    old = record.radians
    _require(isfinite(angle) and 0<old<tau and 0<angle<tau and (old-pi)*(angle-pi)>0,
             "The two partial Revolution angles must remain in the same open half-turn")
    endpoint = _vectors(data,record)
    q=record.dimension
    fixed = record.matrix + (24 if record.moving_ray == record.matrix else 0)
    for at, expected in ((q+319,(-.001,0.,0.)),(q+367,(-.001,0.,0.)),(q+391,(-.001,0.,0.)),
                         (fixed,(-1.,0.,0.)),(record.matrix+48,(-.001,0.,-.001,0.))):
        _require(all(_close(x,y) for x,y in zip(unpack_from(f"<{len(expected)}d",data,at),expected)),
                 "The native angular dimension has a different fixed drawing ray")
    def spans(a):
        return ((q,(a,)),(q+55,endpoint(a)),(q+343,(.001*(cos(a)-1),.001*sin(a),0.)),
                (q+513,(.002*sin(a/2),)),(q+537,(a,)),(record.moving_ray,(-cos(a),-sin(a),0.)))
    output=bytearray(data)
    for (at,before),(_,after) in zip(spans(old),spans(angle)):
        for i,(was,desired) in enumerate(zip(before,after)):
            pos=at+8*i
            _require(_close(unpack_from("<d",data,pos)[0],was),"A native angle display witness is inconsistent")
            if was!=desired:
                pack_into("<d",output,pos,desired)
    return bytes(output)

