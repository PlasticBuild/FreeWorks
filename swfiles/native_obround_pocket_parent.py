# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the blind-pocket profile's native supporting face when its parent Pad height changes."""
from hashlib import sha256
from math import hypot, isclose, isfinite, sqrt
from struct import pack, pack_into, unpack_from
import zlib

from .native_body_position import CONFIG, HISTORY, require, codecs
from .native_counterbore_pmi import PMI
from .native_obround_pad_annotations import rewrite_annotations
from .native_obround_pad_history import rewrite_depth
from .native_obround_pocket_annotations import localize_pmi
from .native_obround_pocket_edit import _set
from .native_double_bore_records import _display_caches
from .native_mirror_body_names import set_active_name
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.obround_pocket_support import _face_owner, cut_timestamp
from .sw2fc import xt


_GEOMETRY_ID = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")
_FACE_WITNESS = "6e17ff0d574f2ac4d41ceeffa2de2de24e2aad0966370e6009618083784b7863"


_STOCK_NAME = "ObroundHolePad"


def _embedded_face(history, start, end, before, after, stock_center, stock_radius, old_pad, new_pad, *, new_bore=None):
    require(history.count(_GEOMETRY_ID, start, end)==1, "Missing unique source top-face geometry record")
    guid = history.index(_GEOMETRY_ID,start,end)
    active_size, packed_size = unpack_from("<II",history,guid+16)
    begin = guid+24
    outer_size, zero, frame_size=unpack_from("<IBI",history,guid-9)
    require(active_size==2447+len(old_pad.encode("utf-16-le"))-len(_STOCK_NAME.encode("utf-16-le"))
            and 16<packed_size<=active_size and zero==0
            and (outer_size,frame_size)==(packed_size+37,packed_size+32)
            and begin+packed_size<=end, "The attached sketch's embedded Parasolid sizes disagree")
    zipped=history[begin:begin+packed_size]
    inflater=zlib.decompressobj()
    raw=inflater.decompress(zipped,active_size+1)
    require(inflater.eof and not inflater.unused_data and len(raw)==active_size and zlib.compress(raw,1)==zipped,
            "The Top face was not stored in the measured native frame")
    graph=codecs()[1]["decode"](xt,raw)
    require(graph.encode(xt)==raw, "The face attachment's native geometric fields could not be decoded")
    names=[n.identity.target for n in graph.nodes.values() if n.kind==98]
    require(len(names)==1, "Expected only the original Pad name in the face support")
    set_active_name(graph,names[0],expected=old_pad,name=_STOCK_NAME)
    fields=[]
    hole=None
    for node in graph.nodes.values():
        if node.kind not in (29,30,31,50):
            continue
        name="centre" if node.kind==31 else "pvec"
        x,y,z=graph.value(node,name)
        require(z==before, "A supporting face vertex or edge belongs to a different level")
        fields.append((node,name,x,y))
        graph.set_value(node,name,[x,y,.008])
        if node.kind==31 and graph.value(node,"normal")[2]<0:
            require(hole is None and all(isclose(a,b,rel_tol=0,abs_tol=2e-14)
                    for a,b in zip((x,y,graph.value(node,"radius")),(*stock_center,stock_radius))),
                    "The attached face has a different through-hole boundary")
            hole=(node,graph.value(node,"radius"))
            graph.set_value(node,"centre",[.01,0.,.008])
            graph.set_value(node,"radius",.0025)
    require(len(fields)==10 and hole is not None and sha256(graph.encode(xt)).hexdigest()==_FACE_WITNESS,
            "The capsule topology, owning Pad or boundaries changed in the face support")
    next_center,next_radius = new_bore if new_bore is not None else (stock_center,hole[1])
    if next_radius is None:
        # The saved circle can differ from the driving diameter by a few ulps.
        # Translating the hole retains its original surface radius bit-for-bit.
        next_radius=hole[1]
    graph.set_value(hole[0],"radius",next_radius)
    set_active_name(graph,names[0],expected=_STOCK_NAME,name=new_pad)
    for node,name,x,y in fields:
        if node is hole[0] and new_bore is not None:
            x,y=next_center
        graph.set_value(node,name,[x,y,after])
    result=graph.encode(xt)
    compressed=zlib.compress(result,1)
    count=len(compressed)
    normalized=(pack("<IBI",count+37,0,count+32)+_GEOMETRY_ID+pack("<II",len(result),count)+compressed)
    return history[:guid-9]+normalized+history[begin+packed_size:]


def relabel_embedded_pad(history,old_pad,new_pad):
    """Rename just the measured type-98 body name in the original sketch support face."""
    names=read_names(history)
    owners=[n for n in names if n.object_id is not None]
    rows={s.object_id:s for s in read_scalars(history,names,sw_version=17000) if not s.retired}
    require([n.object_id for n in owners[-4:]]==[26,35,36,44] and owners[-3].value in (old_pad,new_pad)
            and set(rows)=={27,28,29,30,37,39}, "Expected the supported curved Pad and face-mounted Pocket")
    direct,_ = _display_caches(history,rows[27].offset,owners[-3].offset,(pack("<H",0x80e4),))[0]
    xy=unpack_from("<2d",history,direct+16)
    height=rows[30].value
    return _embedded_face(history,owners[-2].offset,owners[-1].offset,height,height,xy,rows[29].value/2,
                          old_pad,new_pad)


def rewrite_attached_height(history,before_m,after_m,*,pattern_followers=0):
    """Move the Pad and its dependent top-face sketch within the four-feature history prefix."""
    require(pattern_followers in (0,1,2),"Unexpected native Pattern or Mirror count")
    shift=4*pattern_followers
    require(all(isfinite(x) and x>0 for x in (before_m,after_m)), "The Pad height must be finite and positive")
    h=history
    names=read_names(h)
    objects=[n for n in names if n.object_id is not None]
    require([n.object_id for n in objects[-4:]]==[26,35,36,44],
            "Expected the original obround sketch, Pad, circular sketch and blind Pocket")
    source,pad,profile,cut=objects[-4:]
    rows={s.object_id:s for s in read_scalars(h,names,sw_version=17000) if not s.retired}
    require(set(rows)=={27,28,29,30,37,39} and isclose(rows[30].value,before_m,rel_tol=0,abs_tol=2e-14)
            and profile.offset<rows[37].offset<cut.offset<rows[39].offset, "Unrecognized Pad/Pocket parameters")
    before=rows[30].value
    depth=rows[39].value
    require(0<depth<min(before,after_m), "The blind Pocket must fit below its supporting Pad face")
    if isclose(before,after_m,abs_tol=2e-14,rel_tol=0):
        return h,pad.value,before
    stamp=_face_owner(h[profile.offset:cut.offset],before,shift)
    cut_timestamp(h[cut.offset:],shift)
    prefix=rewrite_depth(h[:profile.offset],source.value,pad.value,before,after_m,
                         attached_pocket=True,pattern_followers=pattern_followers)
    # These native records retain byte-length when patching the Pad depth.
    require(len(prefix)==profile.offset and stamp>0, "The upstream model roster changed")
    changed=bytearray(prefix+h[profile.offset:])
    section=h[profile.offset:cut.offset]
    face=profile.offset + next(i for i,name in read_classes(section) if name=="moFaceRefPlnData_c")
    require(h[face-14:face]==pack("<I",4)+bytes(10), "Unknown face/sketch placement record")
    for rel,sign in ((-22,1),(40,1),(89,-1),(549,1),(678,-1)):
        _set(h,changed,face+rel,(sign*before,),(sign*after_m,))
    direct,cache = _display_caches(h,rows[37].offset,cut.offset,(pack("<H",0x80e4+shift),))[0]
    x,y,z=unpack_from("<3d",h,direct+16)
    require(z==0 and unpack_from("<3d",h,direct+64)==(x,y,0), "The attached sketch lost its center")
    def projection_length(height):
        if pattern_followers:
            return sqrt(x*x + y*y + height*height)
        return hypot(x,y,height)
    _set(h,changed,cache-24,(projection_length(before),),(projection_length(after_m),))
    e=rows[39].offset
    for off,drop in ((47,0),(71,depth),(236,0)):
        _set(h,changed,e+off,(before-drop,),(after_m-drop,))
    for off in (397,421,559):
        _set(h,changed,e+off,(before-(before-depth),),(after_m-(after_m-depth),))
    require(h[e+532:e+538] == bytes.fromhex("000200270400") and h[e+538] in (0x80,0x82),
            "Unsupported blind Pocket display state")
    changed[e+538]=0x82
    # The native annotation's text is world-positioned and remains where its
    # author placed it. The separate sketch-center projection above follows the Pad.
    stock_direct, _ = _display_caches(h,rows[27].offset,pad.offset,(pack("<H",0x80e4+shift),))[0]
    stock_center=unpack_from("<2d",h,stock_direct+16)
    changed=_embedded_face(bytes(changed),profile.offset,cut.offset,before,after_m,stock_center,rows[29].value/2,
                           pad.value,pad.value)
    return changed,pad.value,before


def edit_parent_height(streams,before_m,after_m):
    """Return updated stored modeling records, excluding the separate material shape and rollback partition."""
    from .native_obround_pocket_records import _config
    changed,pad,before=rewrite_attached_height(streams[HISTORY],before_m,after_m)
    if changed==streams[HISTORY]:
        return {}
    stem,_,_=_config(streams[CONFIG])
    localized=localize_pmi(streams[PMI],stem)
    result=rewrite_annotations({**streams,PMI:localized},pad,before,after_m,local_pmi=True)
    result[HISTORY]=changed
    return result

