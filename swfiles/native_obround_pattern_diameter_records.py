# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resize the original driving circular sketch inside a curved Pocket pattern."""
from math import isfinite, isclose
from struct import pack_into, unpack_from

from .native_body_position import HISTORY, KEYWORDS, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_obround_pattern_indices import _inspect
from .native_obround_pattern_pocket_depth import _index
from .native_obround_pmi_identity import _CONFIG
from .native_obround_pocket_edit import rewrite_history
from .sldtree.archive import read_names, read_scalars
from .sldtree.obround_pocket_support import sketch_radius_m


def rewrite_diameter_records(streams, *, before_mm, after_mm):
    """Resize native sketch driver 37 and its original rim selection on the Pocket depth dimension."""
    require(all(isfinite(v) and v>0 for v in (before_mm,after_mm)), "Use a positive finite Pocket diameter")
    history = streams[HISTORY]
    names = read_names(history)
    owners = [row for row in names if row.object_id is not None]
    count = 6 if owners[-1].object_id==52 else 5
    features = owners[-count:]
    require([r.object_id for r in features]==[26,35,36,44,51,52][:count], "Different native curved pattern ancestry")
    outline,cut,pattern = features[2:5]
    drivers = [r for r in read_scalars(history,names,sw_version=17000) if cut.offset<r.name_offset<pattern.offset
               and not r.retired]
    require(len(drivers)==1 and drivers[0].object_id==39, "Missing native blind depth reference")
    depth = drivers[0].value
    title,nodes,_,_,_ = _inspect(streams)
    prefix,labels,old,new = rewrite_history(history[:pattern.offset],(.003,.002125),before_mm/1000,depth,
                                            (.003,.002125),after_mm/1000,depth,pattern_followers=count-4)
    sk,dim,pocket = labels
    require(sk==outline.value==nodes["36"].get("Name") and pocket==cut.value==nodes["44"].get("Name"),
            "Different circular sketch or blind Pocket in the stored model index")
    pmi = bytearray(streams[PMI])
    bare = b"<objID=13>"
    local = bare + _CONFIG + (title+".SLDPRT>").encode()
    at = caption_offset(pmi,(dim+"@"+sk).encode(),b"<MOD-DIAM><DIM>",b"Diameter",
                        object_id=13,reference_owner=bare,qualified_owner=local)
    require(isclose(unpack_from(">d",pmi,at)[0],old[0],rel_tol=0,abs_tol=2e-15),
            "The circular sketch's semantic and native diameters disagree")
    if old==new:
        return {}
    pack_into(">d",pmi,at,new[0])
    updates={PMI:bytes(pmi),HISTORY:prefix+history[pattern.offset:],
             KEYWORDS:_index(streams[KEYWORDS],nodes["36"],old[0],new[0],diameter_name=dim)}
    return {k:v for k,v in updates.items() if v!=streams[k]}
