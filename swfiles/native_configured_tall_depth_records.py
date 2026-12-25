# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget the measured suppressed Tall model snapshot's active Pad depth."""

from collections import Counter
from functools import lru_cache
from hashlib import sha256
from math import hypot, isclose, isfinite
from runpy import run_path
from struct import pack, unpack_from
from zlib import compress, decompress

from .native_configured_cut_records import HERE, geometry, require, tools
from .sldtree.archive import read_names, read_scalars
from .sldtree.configuration_objects import part_configuration_objects


CONFIG = "Contents/Config-1"
HISTORY = CONFIG+"-ResolvedFeatures"
HEADER = CONFIG+"-ModelHeader"
PARTITION = CONFIG+"-Partition"
LIGHTWEIGHT = CONFIG+"-LWDATA"
DISPLAY = "Contents/DisplayLists"
OBJECTS = "Contents/CnfgObjs"
KEYWORDS = "swXmlContents/KeyWords"
REFERENCE_DEPTH = .018
CORNERS = {(0.,0.),(.030,0.),(0.,.020),(.030,.020)}
TOP_FIELDS = {29:"pvec",30:"pvec",50:"pvec"}
TOP_COUNTS = Counter({(29,"pvec"):4,(30,"pvec"):8,(50,"pvec"):5})
HISTORY_FINGERPRINTS = frozenset({
    "f54f232a3722b1dbd8b61c3a5dfaee4d911fdfdf29b3aef2f4e71c00233011a0",
    "0c9ea321c7f825bd20026f4b2353ace09d91e8531705bc50a75404ca2d50fa8a",
    "96f679f10486e1f332c4e2f69b191c2846dd538cc391c52bde6ea5e419eaf2bf",
    "c26d80b7b54fffef2a4305cb9a40ce4ea5264aa050a0b53b476b93f4332047f6",
})
HISTORY_HEADER_LAYOUTS = {(18187, 2871), (18215, 2931)}
DISPLAY_OFFSETS = {
    "depth": (48,3226,4158,5090,6022,6930,6954,6978,9265),
    "mid": (24,3202,4134,5066,5998,9241),
    "rxy": (80,9297),
    "rx": (4190,6054),
    "ry": (3258,5122),
}
DISPLAY_FLOAT_Z = (2988,3000,3920,3932,4852,4864,5784,5796,6716,6728,6740,6752)


@lru_cache(maxsize=1)
def depth_tools():
    return run_path(str(HERE/"write-tall-depth.py"))


def close(actual, expected):
    return isclose(actual,expected,rel_tol=0,abs_tol=2e-14)


def _words(payload, value, endian):
    return tuple(at for at in range(len(payload)-7) if close(unpack_from(endian+"d",payload,at)[0],value))


def _history(data):
    names = read_names(data)
    return names,read_scalars(data,names)


def _view_values(name, depth):
    return {
        HISTORY:{4068:-.05*depth,4262:.55*depth,4270:-.55*depth,4638:1.05*depth,
                 4816:.55*depth,4824:-.55*depth},
        LIGHTWEIGHT:{775:1.05*depth,799:-.05*depth,807:hypot(.0165,.55*depth),
                     1173:1.05*depth,1197:-.05*depth,1205:hypot(.011,.55*depth)},
        DISPLAY:{9785:.55*depth,9793:-.55*depth,10019:.55*depth,10027:-.55*depth},
    }[name]


def _view_words(name, old, new):
    updated = _view_values(name,new)
    return [(offset,value,updated[offset]) for offset,value in _view_values(name,old).items()]


def suppressed_tall_history_fingerprint(payload, depth_m):
    """Hash all active history except measured Pad-depth and padded-view words."""
    require(any(len(payload) == history_size for history_size, _ in HISTORY_HEADER_LAYOUTS),
            "Unexpected suppressed Tall history length")
    depth = depth_tools()
    normalized = depth["retarget_history"](payload,depth_m,REFERENCE_DEPTH,_history)
    cached_view_depth = unpack_from("<d",payload,4262)[0]/.55
    require(isfinite(cached_view_depth) and .012 < cached_view_depth < .05,"Unexpected Tall side-view depth")
    normalized = depth["edit_words"](normalized,_view_words(HISTORY,cached_view_depth,REFERENCE_DEPTH))
    return sha256(normalized).hexdigest()


def _display(payload, before, after):
    def values(depth):
        return {"depth":depth,"mid":depth/2,"rxy":hypot(.015,.010,depth/2),
                "rx":hypot(.015,depth/2),"ry":hypot(.010,depth/2)}

    old,new = values(before),values(after)
    old_float,new_float = pack("<f",before),pack("<f",after)
    occurrences = tuple(offset for offset in range(len(payload)-3) if payload[offset:offset+4] == old_float)
    require(len(payload)==10128 and occurrences==DISPLAY_FLOAT_Z
            and all(_words(payload,old[key],"<")==offsets for key,offsets in DISPLAY_OFFSETS.items()),
            "Expected the measured suppressed Tall display carrier")
    result = bytearray(depth_tools()["edit_words"](payload,[(at,old[key],new[key])
                       for key,offsets in DISPLAY_OFFSETS.items() for at in offsets]))
    for offset in DISPLAY_FLOAT_Z:
        result[offset:offset+4] = new_float
    return bytes(result)


def _top_roles(graph, depth):
    roles = {}
    for identity,node in graph.nodes.items():
        for (name,kind,count,_),point in zip(graph.schemas[node.kind].fields,node.values,strict=True):
            if (kind in ("v","h","i","b") and count==1 and isinstance(point,list) and len(point)==3
                    and isinstance(point[2],float) and close(point[2],depth)):
                roles[identity] = (node.kind,name,tuple(point))
    return roles


def _partition(payload, xt, before, after):
    _,codec = tools()
    geometry(payload,xt,codec,before,True)
    graph,_,delta_size = depth_tools()["FRAME"](xt,payload)
    roles = _top_roles(graph,before)
    require(len(graph.nodes)==196 and Counter((kind,field) for kind,field,_ in roles.values())==TOP_COUNTS,
            "Unmeasured suppressed topological layout")
    expected = {}
    for identity,(kind,field,(x,y,_)) in roles.items():
        require(field==TOP_FIELDS[kind] and any(close(x,px) and close(y,py) for px,py in CORNERS),
                "The suppressed top no longer owns the measured upper plane")
        graph.set_value(graph.nodes[identity],field,[x,y,after])
        expected[identity] = kind,field,(x,y,after)
    edited = graph.encode(xt)
    parsed = codec["decode"](xt,edited)
    require(parsed.nodes.keys()==graph.nodes.keys() and parsed.encode(xt)==edited and _top_roles(parsed,after)==expected,
            "Edited suppressed partition failed typed read-back")
    require(delta_size > 0,"Measured suppressed partition lost its native historical frame")
    delta = payload[-delta_size:]
    size,packed_size = unpack_from("<II",delta,20)
    history = decompress(delta[28:28+packed_size])
    require(len(history)==size and not any(_words(history,before,endian) for endian in ("<",">")),
            "Unexpected active depth in the suppressed historical frame")
    packed = compress(edited,9)
    return pack("<I",len(packed)+32)+codec["ZLB_GUID"]+pack("<II",len(edited),len(packed))+packed+bytes(8)+delta


def retarget_suppressed_tall(streams, xt, before_m, after_m, *, refresh_viewports=False):
    """Return replacements for an already-activated suppressed Tall snapshot."""
    require(isfinite(before_m) and isfinite(after_m) and .012 < min(before_m,after_m)
            and max(before_m,after_m) < .05,"Tall depth must be greater than 12 mm and less than 50 mm")
    configurations = part_configuration_objects(streams)
    require(tuple((slot,scope.name,scope.active) for slot,scope in configurations.items()) ==
            ((0,"Default",False),(1,"Tall",True),(2,"Blank",False)),"Expected active Tall with both measured siblings")
    configured = configurations[1].features
    require(configured.keys()=={34,42} and not configured[34].suppressed and configured[42].suppressed
            and configured[34].parameters.keys()=={"D1"} and not configured[42].parameters,
            "Tall overlay does not contain the expected Pad and suppressed Pocket overrides")
    drive = configured[34].parameters["D1"]
    require(close(drive.value,before_m),"Tall overlay does not contain the expected suppressed source depth")
    config,header,light,history = (streams[name] for name in (CONFIG,HEADER,LIGHTWEIGHT,HISTORY))
    require(len(config)==25056 and len(light)==1437 and (len(history),len(header)) in HISTORY_HEADER_LAYOUTS
            and header==streams["Header2"]
            and suppressed_tall_history_fingerprint(history,before_m) in HISTORY_FINGERPRINTS,
            "Unmeasured suppressed Tall configuration or feature history")
    if close(before_m,after_m):
        return {}

    depth = depth_tools()
    edit,bounds = depth["edit_words"],depth["bounds_fields"]
    changed_header = edit(header,bounds(header,len(header)-160,before_m,after_m))
    light_words = bounds(light,4,before_m,after_m)+[(751,before_m/2,after_m/2),(1149,before_m/2,after_m/2)]
    edited = {
        OBJECTS:edit(streams[OBJECTS],[(drive.offset,before_m,after_m)]),
        CONFIG:edit(config,bounds(config,2442,before_m,after_m)),
        HEADER:changed_header,
        "Header2":changed_header,
        HISTORY:depth["retarget_history"](history,before_m,after_m,_history),
        LIGHTWEIGHT:edit(light,light_words),
        DISPLAY:_display(streams[DISPLAY],before_m,after_m),
        PARTITION:_partition(streams[PARTITION],xt,before_m,after_m),
        KEYWORDS:depth["retarget_keywords"](streams[KEYWORDS],before_m,after_m),
    }
    if refresh_viewports:
        for name,anchor in ((HISTORY,4262),(DISPLAY,9785),(LIGHTWEIGHT,775)):
            factor = 1.05 if name==LIGHTWEIGHT else .55
            cached = unpack_from("<d",streams[name],anchor)[0]/factor
            require(isfinite(cached) and .012 < cached < .05,"Unmeasured cached Tall viewport depth")
            edited[name] = edit(edited[name],_view_words(name,cached,after_m))
    require(suppressed_tall_history_fingerprint(edited[HISTORY],after_m) in HISTORY_FINGERPRINTS,
            "Retargeted Tall feature history failed normalized identity")
    return edited
