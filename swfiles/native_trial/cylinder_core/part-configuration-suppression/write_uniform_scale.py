"""Write the measured editable single-body terminal uniform Scale using source streams."""

from argparse import ArgumentParser
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from zlib import compress


HERE = Path(__file__).resolve().parent
CORE = run_path(str(HERE / "inspect_scale_transition.py"))
ARCHIVE, GRAPH, CONTAINER = (CORE[name] for name in ("ARCHIVE","GRAPH","CONTAINER"))
PARTITION, XT = (CORE[name] for name in ("PARTITION","XT"))
CONFIG = "Contents/Config-0"
HEADER = CONFIG+"-ModelHeader"
HISTORY = CONFIG+"-ResolvedFeatures"
OVERRIDES = "Contents/CnfgObjs"
RETAIN = (
    "Contents/CMgr", OVERRIDES, CONFIG, HEADER, PARTITION, HISTORY,
    "Contents/Definition", "Contents/eModelLic", "_MO_VERSION_17000/Biography",
    "_MO_VERSION_17000/History", "swXmlContents/Features", "swXmlContents/KeyWords",
)
RF_VIEWS_AT_1P25 = {
    3660:.02625, 3799:.020625, 3807:-.020625, 3815:.01375, 3823:-.01375,
    3846:.01875, 3854:.0125, 4365:.020625, 4373:-.020625, 4381:.00825, 4389:-.00825,
    4412:.01875, 4428:.0075, 4749:.02625, 4757:.01575, 4935:.00825, 4943:-.00825,
    4951:.01375, 4959:-.01375, 4990:.0125, 4998:.0075,
}
BOUNDS = (.015,.010,.006,.030,.020,.012,0,0,0,.019)


@dataclass(frozen=True)
class Layout:
    previous_factor: float
    scale_class: int
    scale_triplet: int
    history_size: int
    primary_size: int
    primary_nodes: int
    delta_size: int


SOURCES = {
    "2280881ec383b4cb812d19677a10880f7f410030c24da102c6ceef6d82d07286": Layout(
        1.25,18218,19170,19487,7728,210,10551),
    "120ee6d67ff4efb80d4e3e10dc6f582800c5610afa7ebe07f5e1d1014bc8b7f9": Layout(
        1.25,18210,19162,19479,7999,219,10579),
    "0a2aff0278cb80fc00e175e0ddc99495d459d7b24a9cb2b861672c502d9bad1c": Layout(
        1.375,18210,19162,19479,7999,219,10579),
    "1c13188b821a8481692d2018b0432c6af18e1bf60c12010fe48e157dabd3efa3": Layout(
        1.390625,18214,19166,19483,7999,219,10579),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def replace_double(data, offset, previous, target):
    observed, = unpack_from("<d",data,offset)
    require(isclose(observed,previous,rel_tol=1e-13,abs_tol=1e-17) and isfinite(target),
            f"Unexpected value {observed} at native byte {offset}, expected {previous}")
    pack_into("<d",data,offset,target)


def scale_history(payload, layout, factor):
    old = layout.previous_factor
    declaration = b"\xff\xff\x01\x00\x09\x00moScale_c"
    name = "Control-scale".encode("utf-16-le")
    start = layout.scale_class
    require(len(payload)==layout.history_size and payload.count(declaration)==1
            and payload[start:start+len(declaration)]==declaration
            and payload[start+21:start+21+len(name)]==name,
            "Expected the measured named Scale feature class and owner")
    data = bytearray(payload)
    for offset in range(layout.scale_triplet,layout.scale_triplet+24,8):
        replace_double(data,offset,old,factor)
    for offset,value in RF_VIEWS_AT_1P25.items():
        replace_double(data,offset,value*(old/1.25),value*(factor/1.25))
    return bytes(data)


def scale_overrides(payload, old, factor):
    signature = b"\x01\x00\xff\xff\x01\x00\x14\x00moPartConfigObject_c"
    require(len(payload)==124 and payload.startswith(signature)
            and unpack_from("<IIIH",payload,28)==(0,43,0,0)
            and unpack_from("<H",payload,58)==(1,)
            and payload[84:94]==bytes.fromhex("01000000 0100 ffffffff"),
            "Expected the uniform Scale configuration override owned by feature 43")
    data = bytearray(payload)
    for offset in (60,68,76):
        replace_double(data,offset,old,factor)
    return bytes(data)


def scale_bounds(payload, bounds_at, old, factor):
    data = bytearray(payload)
    for index,value in enumerate(BOUNDS):
        offset = bounds_at+index*8
        if value:
            replace_double(data,offset,value*old,value*factor)
        else:
            require(abs(unpack_from("<d",data,offset)[0]) < 1e-17, "Unexpected native minimum bound")
    return bytes(data)


def pack_frame(raw):
    packed = compress(raw,9)
    return pack("<I",len(packed)+32)+GRAPH["ZLB_GUID"]+pack("<II",len(raw),len(packed))+packed+bytes(8)


def scale_partition(xt, payload, layout, factor):
    frames, tail = CORE["unpack_partition"](payload)
    require(len(frames)==2 and not tail and tuple(map(len,frames))==(layout.primary_size,layout.delta_size),
            "Expected the measured native primary/delta inventory")
    main = frames[0]
    graph = GRAPH["decode"](xt,main)
    kinds = Counter(node.kind for node in graph.nodes.values())
    require(len(graph.nodes)==layout.primary_nodes and graph.encode(xt)==main and kinds[14]==7 and
            all(kinds[kind]==amount for kind,amount in ((29,8),(30,12),(31,2),(50,6),(51,1))),
            "Expected the compact native single-body analytical seven-face topology")
    ratio = factor/layout.previous_factor
    for node in graph.nodes.values():
        if node.kind in (29,30,50,51):
            graph.set_value(node,"pvec",[point*ratio for point in graph.value(node,"pvec")])
        if node.kind==31:
            graph.set_value(node,"centre",[point*ratio for point in graph.value(node,"centre")])
        if node.kind in (31,51):
            graph.set_value(node,"radius",graph.value(node,"radius")*ratio)
    raw = graph.encode(xt)
    require(GRAPH["decode"](xt,raw).nodes==graph.nodes, "The updated primary shape failed exact typed readback")
    return pack_frame(raw)


def write(source, output, factor, xt_path=XT):
    source,output = Path(source),Path(output)
    require(isfinite(factor) and factor>0,"Choose a positive finite scale factor")
    require(source.resolve()!=output.resolve() and not output.exists() and output.suffix.lower()==".sldprt",
            "Choose a fresh SLDPRT output")
    archive = ARCHIVE["read_archive"](source)
    layout = SOURCES.get(sha256(archive.data).hexdigest())
    require(layout is not None and factor!=layout.previous_factor,"Expected a measured Scale source and a changed factor")
    streams = {name:archive.streams[name].expanded for name in RETAIN}
    streams[HISTORY] = scale_history(streams[HISTORY],layout,factor)
    streams[OVERRIDES] = scale_overrides(streams[OVERRIDES],layout.previous_factor,factor)
    streams[CONFIG] = scale_bounds(streams[CONFIG],2408,layout.previous_factor,factor)
    streams[HEADER] = scale_bounds(streams[HEADER],len(streams[HEADER])-160,layout.previous_factor,factor)
    streams[PARTITION] = scale_partition(GRAPH["load_xt"](xt_path),streams[PARTITION],layout,factor)
    encoded = CONTAINER["build"](streams)
    parsed = ARCHIVE["parse_archive"](encoded)
    require({name:member.expanded for name,member in parsed.streams.items()}==streams,
            "The native archive failed exact readback")
    require(source.read_bytes()==archive.data,"Source changed during Scale export")
    with output.open("xb") as handle:
        handle.write(encoded)
    print(f"{output.name}: uniform factor {layout.previous_factor:g} -> {factor:g}, 12 streams, "
          f"editable Scale history and generated primary topology SHA-256 {sha256(encoded).hexdigest()}")


if __name__=="__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("factor",type=float)
    parser.add_argument("--xt-path",type=Path,default=XT)
    write(**vars(parser.parse_args()))
