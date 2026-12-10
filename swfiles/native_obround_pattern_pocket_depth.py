# SPDX-License-Identifier: LGPL-2.1-or-later
"""Propagate the blind Pocket's existing D1 in the measured curved pattern records."""
from decimal import Decimal, ROUND_HALF_UP
from math import isclose, isfinite
from struct import pack, pack_into, unpack_from
from xml.sax.saxutils import escape

from .native_body_position import HISTORY, KEYWORDS, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_obround_pattern_indices import _inspect
from .native_obround_pmi_identity import _CONFIG
from .native_obround_pocket_edit import _set
from .sldtree.archive import read_names, read_scalars
from .sldtree.obround_pocket_support import _face_owner, cut_timestamp, sketch_radius_m


def _depth(history, before, after):
    names = read_names(history)
    owners = [row for row in names if row.object_id is not None]
    mirrored = owners[-1].object_id == 52
    ids = (26,35,36,44,51,52) if mirrored else (26,35,36,44,51)
    features = owners[-len(ids):]
    require(tuple(row.object_id for row in features)==ids, "Expected a two-instance curved Pocket pattern")
    _, pad, outline, pocket, pattern = features[:5]
    params = [p for p in read_scalars(history,names,sw_version=17000)
              if pad.offset < p.name_offset < pattern.offset and not p.retired]
    require([p.object_id for p in params]==[30,37,39]
            and params[0].offset<outline.offset<params[1].offset<pocket.offset<params[2].offset,
            "The original Pad, circular sketch and blind Pocket drivers have changed")
    stock, circle, depth = params
    height = stock.value
    old = depth.value
    require(isfinite(height) and 0<old<height and 0<after<height
            and isclose(old,before,rel_tol=0,abs_tol=2e-15),
            "Use a blind Pocket ending above the stock base and the saved source depth")
    shift = 8 if mirrored else 4
    _face_owner(history[outline.offset:pocket.offset],height,shift)
    cut_timestamp(history[pocket.offset:pattern.offset],shift)
    index = depth.offset
    require(next(n.value for n in names if n.offset==depth.name_offset)=="D1" and index==depth.name_offset+32
            and history[index-40:index-38]==pack("<H",0x8120+shift) and unpack_from("<I",history,index-38)[0] in (1,2)
            and history[index+532:index+538]==bytes.fromhex("000200270400") and history[index+538] in (0x80,0x82)
            and history[index+567:index+583]==pack("<4I",8,16,1,1),
            "Unrecognized driving Pocket D1 or attached presentation record")
    # D1 owns the actual radius-end selection. Changing only its depth must
    # retain the exact horizontal coordinates on both ends, including native rounding.
    radius=sketch_radius_m(history)
    x,y,z=unpack_from("<3d",history,index+31)
    require(isclose(x,.003+radius,rel_tol=0,abs_tol=2e-15) and y==.002125 and z==height
            and unpack_from("<2d",history,index+55)==(x,y)
            and unpack_from("<3d",history,index+228)==(-x,height,-y),
            "The native depth annotation no longer selects the original circle's right rim")
    changed = bytearray(history)
    _set(history,changed,index+31,(x,y,height),(x,y,height))
    _set(history,changed,index+55,(x,y,height-old),(x,y,height-after))
    _set(history,changed,index+228,(-x,height,-y),(-x,height,-y))
    for offset in (0,583):
        _set(history,changed,index+offset,(old,),(after,))
    for offset in (397,421,559):
        _set(history,changed,index+offset,(height-(height-old),),(height-(height-after),))
    if old != after:
        pack_into("<I",changed,index-38,2)
        changed[index+538]=0x82
    return bytes(changed),pocket.value,old


def _index(data,node,before,after,*,diameter_name=None,stock_sketch=False):
    def display(value):
        inches=Decimal(str(value))/Decimal("0.0254")
        return format(inches.quantize(Decimal(".01"),rounding=ROUND_HALF_UP),"f").rstrip("0").rstrip(".") or "0"
    if diameter_name is None:
        tag,owner,dimension,marker="Extrusion","44","D1",""
        require(node.get("DissectableChildren")=="36", "The indexed Pocket has a different sketch")
    else:
        tag,owner,dimension,marker="Sketch","26" if stock_sketch else "36",diameter_name,"<MOD-DIAM>"
    old,new=marker+display(before),marker+display(after)
    rows=[row for row in node if row.tag=="Dimension" and row.get("Name")==dimension]
    require(node.tag==tag and node.get("id")==owner and len(node)==(3 if stock_sketch else 1)
            and len(rows)==1 and rows[0].text==old, "The indexed parameter disagrees with its native owner")
    prefix=f'<{tag} id="{owner}" '.encode()
    require(data.count(prefix)==1,"The keyword index refers to multiple Pocket parameter owners")
    start=data.index(prefix)
    end=data.index(f"</{tag}>".encode(),start)
    dim_name=escape(dimension,{'"':"&quot;"})
    value_prefix=f'<Dimension Name="{dim_name}">'.encode()
    encoded_old=escape(old).encode()
    token=value_prefix+encoded_old+b"</Dimension>"
    require(data.count(token,start,end)==1,"Unrecognized indexed Pocket parameter")
    at=data.index(token,start,end)+len(value_prefix)
    return data[:at]+escape(new).encode()+data[at+len(encoded_old):]


def rewrite_depth_records(streams, *, before_mm, after_mm):
    """Update only the source feature parameters, PMI scalar, and indexed depth. Units are mm."""
    require(all(isfinite(v) and v>0 for v in (before_mm,after_mm)), "Use a finite positive Pocket depth")
    title,nodes,_,_,_ = _inspect(streams)
    after = after_mm/1000
    result,name,old = _depth(streams[HISTORY],before_mm/1000,after)
    require(nodes["44"].get("Name")==name and nodes["51"].get("Type")=="LPattern",
            "The search index points to another Pocket or Pattern")
    pmi = bytearray(streams[PMI])
    bare = b"<objID=0>"
    local = bare + _CONFIG + (title+".SLDPRT>").encode()
    at = caption_offset(pmi,("D1@"+name).encode(),b"<DIM>",dimension_type=1,
                        reference_owner=bare,qualified_owner=local)
    require(unpack_from(">d",pmi,at)[0]==old, "Stored semantic D1 differs from the blind Pocket depth")
    pack_into(">d",pmi,at,after)
    changes={HISTORY:result,PMI:bytes(pmi),KEYWORDS:_index(streams[KEYWORDS],nodes["44"],old,after)}
    return {k:value for k,value in changes.items() if value!=streams[k]}
