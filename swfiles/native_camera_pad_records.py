# SPDX-License-Identifier: LGPL-2.1-or-later
"""Source-year extrusion and projected dimension records of the four-hole rectangular board."""
from math import dist
from struct import pack_into, unpack_from

from . import native_body_position as native
from .native_body_position import require
from .native_camera_pad_geometry import _source_profiles, rewrite_length
from .native_counterbore_pmi import PMI, caption_offset
from .native_rect_pad_2018 import read_hash_rows
from .native_standoff_records import _history, _keywords, _lightweight
from .sldtree.archive import read_classes, read_names, read_scalars


def changes(streams, plane, old, new, sketch, version):
    require(version in (11000,17000) and plane=="Top Plane" and
            sum(k.endswith("-ResolvedFeatures") for k in streams)==1 and
            streams["Header2"]==streams[native.HEADER] and (PMI in streams)==(version==17000),
            "Unsupported mounting-board orientation, configuration or version")
    history = streams[native.HISTORY]
    dim, = [v for v in read_scalars(history,read_names(history),sw_version=version) if v.object_id==64]
    require(native.near(old,dim.value), "The active camera thickness and its native driver disagree")
    if new == old:
        new = dim.value
    old = dim.value
    corners, _, _ = _source_profiles(sketch)
    xs,zs = zip(*corners)
    def box(depth):
        lo, hi = (min(xs),0.,min(zs)), (max(xs),depth,max(zs))
        mid = tuple((a+b)/2 for a,b in zip(lo,hi))
        return (*mid,*hi,*lo,dist(mid,hi))
    before, after = box(old), box(new)
    cfg, head = streams[native.CONFIG], streams[native.HEADER]
    classes = read_classes(cfg)
    position, = [at+52 for at,kind in classes if kind=="moTransRefPlaneData_c"]
    head = native.write_bounds(head,[len(head)-(160 if version==17000 else 92)],before,after)
    result = {
        native.HEADER:head, "Header2":head,
        native.HISTORY:_history(streams[native.HISTORY],old,new,version,
                                sketch_name="Sketch2",sketch_id=26,pad_id=69,driver_id=64),
        native.PARTITION:rewrite_length(streams[native.PARTITION],sketch,old,new),
        native.LIGHTWEIGHT:_lightweight(streams[native.LIGHTWEIGHT],before,after,old,new),
        native.CONFIG:native.write_bounds(cfg,[position],before,after),
        native.KEYWORDS:_keywords(streams[native.KEYWORDS],cfg,classes,old,new,pad_id=69),
    }
    if version == 17000:
        db = streams[PMI]
        row, = [v for _,v in read_hash_rows(db) if b"D1@Boss-Extrude1" in v]
        require(db.count(row)==1, "Ambiguous camera thickness annotation")
        offset = caption_offset(row,b"D1@Boss-Extrude1",b"<DIM>",dimension_type=1,
                                object_id=0,reference_owner=b"<objID=0>")
        require(native.near(unpack_from(">d",row,offset)[0],old), "Incorrect annotated camera Pad depth")
        buf = bytearray(db)
        pack_into(">d",buf,db.index(row)+offset,new)
        result[PMI] = bytes(buf)
    return result
