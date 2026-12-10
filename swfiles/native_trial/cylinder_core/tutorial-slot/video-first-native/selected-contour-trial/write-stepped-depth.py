"""Edit the second boss depth in the verified native stepped-bore layout."""

from argparse import ArgumentParser
from hashlib import sha256
from math import isfinite, ulp
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from
import sys
from zlib import decompressobj


HERE = Path(__file__).resolve().parent
WORK = HERE.parents[2]
ARCHIVE = run_path(str(WORK / "standalone-feature-writer.py"))
STEPPED = run_path(str(HERE / "generate-stepped-partition.py"))
GRAPH = STEPPED["GRAPH"]
BASE = STEPPED["BASE"]
HISTORY = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"
BEFORE_DIGEST = "323bf6405fb342e83fde8f3a6eff7cfeada781351fdc94456ee06dcff9d44c98"
DEPTH_FIELDS = ((36616, 1), (36687, 1), (37013, -1), (37037, -1), (37175, 1), (37199, 1))
SOURCE_LAYOUTS = {
    BEFORE_DIGEST: (0.0075, 37767),
    "fa230fbb5f44bcbe7b90125f1c74ff1930df2583e0752a58f286ff32dce66cf0": (0.007125, 37681),
}
STEP_GEOMETRY = {
    31: ((9, 53, 59, 157, 187, 189, 450, 456), ("centre",)),
    50: ((258, 268, 278, 287), ("pvec",)),
    51: ((257, 263, 273, 282), ("pvec",)),
    133: ((6, 52, 173, 185, 186, 190, 454, 455), ("point_1", "point_2")),
}
PART_STREAMS = (
    "Contents/CMgr", "Contents/CnfgObjs", "Contents/Config-0", "Contents/Config-0-ModelHeader",
    PARTITION, HISTORY, "Contents/Definition", "Contents/eModelLic", "_MO_VERSION_17000/Biography",
    "_MO_VERSION_17000/History", "swXmlContents/Features", "swXmlContents/KeyWords",
)


def step_history(history, depth, original_depth=0.0075, history_size=37767):
    if len(history) != history_size:
        raise ValueError("Unexpected measured two-boss history layout")
    if history.count("Boss-Extrude2".encode("utf-16-le")) < 1:
        raise ValueError("The native history has no named second boss")
    data = bytearray(history)
    for normalized_offset, sign in DEPTH_FIELDS:
        offset = normalized_offset + history_size - 37767
        value, = unpack_from("<d", data, offset)
        if not abs(value - sign * original_depth) <= ulp(original_depth):
            raise ValueError(f"Unexpected second boss scalar at offset {offset}")
        pack_into("<d", data, offset, sign * depth)
    return bytes(data)


def partition_body(partition):
    wrapper, = unpack_from("<I", partition)
    size, compressed_size = unpack_from("<II", partition,20)
    end = wrapper + 4
    if (partition[4:20] != GRAPH["ZLB_GUID"] or wrapper != compressed_size + 32 or
            partition[28+compressed_size:end] != bytes(8) or partition[end+4:end+20] != GRAPH["ZLB_GUID"]):
        raise ValueError("Expected a native body record followed by its own delta record")
    decoder = decompressobj()
    raw = decoder.decompress(partition[28:28+compressed_size],size+1)
    if len(raw) != size or not decoder.eof or decoder.unused_data:
        raise ValueError("The native body record length disagrees with its frame")
    return raw, partition[end:]


def step_partition(xt, partition, depth, original_depth=0.0075):
    raw, delta = partition_body(partition)
    graph = GRAPH["decode"](xt,raw)
    if len(graph.nodes) != 516 or graph.encode(xt) != raw:
        raise ValueError("Unexpected exact native body layout for the stepped specimen")
    for kind, (identities, fields) in STEP_GEOMETRY.items():
        for identity in identities:
            node = graph.nodes[identity]
            if node.kind != kind:
                raise ValueError(f"Native geometry node {identity} changed identity")
            for field in fields:
                x, y, z = graph.value(node,field)
                if not abs(z - original_depth) <= ulp(original_depth):
                    raise ValueError(f"Native geometry node {identity} changed step elevation")
                graph.set_value(node,field,(x,y,depth))
    return STEPPED["frame"](graph.encode(xt)) + delta


def write(source, target, schema, depth_mm, *, compact=False):
    if (not isfinite(depth_mm) or not 0 < depth_mm < 15 or target.resolve() == source.resolve()
            or target.suffix.casefold() != ".sldprt" or target.exists()):
        raise ValueError("Use a new .SLDPRT and an interior step depth between zero and 15 mm")
    original = ARCHIVE["read_archive"](source)
    layout = SOURCE_LAYOUTS.get(sha256(original.data).hexdigest())
    if layout is None:
        raise ValueError("Use a normalized native source from the verified same-topology stepped-bore controls")
    original_depth, history_size = layout
    xt = GRAPH["load_xt"](schema)
    depth = depth_mm / 1000
    streams = {HISTORY: step_history(original.streams[HISTORY].expanded,depth,original_depth,history_size),
               PARTITION: step_partition(xt,original.streams[PARTITION].expanded,depth,original_depth)}
    if compact:
        frame_end = unpack_from("<I",streams[PARTITION])[0] + 4
        streams[PARTITION] = streams[PARTITION][:frame_end]
        streams = {name: streams.get(name,original.streams[name].expanded) for name in PART_STREAMS}
        container = run_path(str(WORK / "source-less-native-structure/native-container.py"))
        output = container["build"](streams)
        check = ARCHIVE["parse_archive"](output)
        if {name: stream.expanded for name, stream in check.streams.items()} != streams:
            raise ValueError("The compact stepped-part archive did not read back exactly")
    else:
        output = ARCHIVE["rewrite_archive"](original,streams,relocate=True)
    with target.open("xb") as stream:
        stream.write(output)
    print(f"{target.name}: six native depth fields, 32 typed geometry coordinates, "
          f"SHA-256 {sha256(output).hexdigest()}",flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("target",type=Path)
    parser.add_argument("--depth",type=float,required=True)
    parser.add_argument("--checkpoint",type=Path,required=True)
    parser.add_argument("--compact",action="store_true")
    args = parser.parse_args()
    sys.addaudithook(STEPPED["FIRST"]["CHECKPOINT"]["_blocked"])
    write(args.source,args.target,BASE / "swfiles/sw2fc/xt.py",args.depth,compact=args.compact)
    STEPPED["verify"](args.checkpoint,args.target,args.depth)
