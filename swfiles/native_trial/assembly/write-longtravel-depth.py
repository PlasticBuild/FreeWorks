# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write a guarded depth-only edit of the measured linked part configuration."""

from hashlib import sha256
from math import hypot, isclose, isfinite, ulp
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from tempfile import TemporaryDirectory
from zlib import compress, decompressobj


HERE = Path(__file__).resolve().parent
ARCHIVE = run_path(str(HERE.parent / "standalone-feature-writer.py"))
GRAPH = run_path(str(HERE.parent / "parasolid-13006-graph.py"))
ASSEMBLY = "Assembly-Configuration-Control.SLDASM"
FIXED = "FreeWorks-Mate-Fixed-R10.SLDPRT"
MOVING = "FreeWorks-Mate-Moving-R12.SLDPRT"
INPUTS = {
    ASSEMBLY: "ce2b5ecb919d29f852e0a56ca057df2242ad94effba10a0bb2cd1a9eff6d33f2",
    FIXED: "e56547e6571f485b9170d2cd1312cb783f95f19c37f98748881d1580645e2e02",
}
CONFIG = "Contents/Config-1"
HISTORY = CONFIG + "-ResolvedFeatures"
PARTITION = CONFIG + "-Partition"
RADIUS = .012
DEPTH_WORDS = ((11664, 1), (11735, 1), (12061, -1), (12085, -1), (12223, 1), (12247, 1))
# Each native source binds its old depth, indexed record offsets, and analytic owners.
RECIPES = {
    "0317538ad4c82453be2787d93e3ebd6f7a85cab9daa08bdc7cf1735ea50e8edc":
        (.0225, 50, 24992, 2378, 12834, 0, 88, ((41,31,"centre"),(56,50,"pvec"),(7,51,"pvec"))),
    "cba635d4e150357c3901092a23b7f40c92fa07db998464c7c3b21420f033387b":
        (.024625, 52, 25062, 2444, 12882, 48, 96, ((45,31,"centre"),(62,50,"pvec"),(7,51,"pvec"))),
}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def near(value, expected):
    return isclose(value, expected, rel_tol=0, abs_tol=1e-13)


def frame_data(xt, data):
    if len(data) < 36:
        raise ValueError("No complete active partition frame")
    frame, = unpack_from("<I", data)
    length, packed = unpack_from("<II", data, 20)
    if (data[4:20] != GRAPH["ZLB_GUID"] or frame != 32 + packed or frame + 4 > len(data)
            or data[28 + packed:frame + 4] != bytes(8)):
        raise ValueError("Inconsistent active partition framing")
    delta = data[frame + 4:]
    if delta and delta[4:20] != GRAPH["ZLB_GUID"]:
        raise ValueError("The remaining partition is not a recognized delta frame")
    codec = decompressobj()
    expanded = codec.decompress(data[28:28 + packed], length + 1)
    if not codec.eof or codec.unused_data or len(expanded) != length:
        raise ValueError("Expanded body disagrees with declared frame length")
    graph = GRAPH["decode"](xt, expanded)
    if graph.encode(xt) != expanded or len(xt.parse(expanded, binary=True).nodes) != len(graph.nodes):
        raise ValueError("The typed partition does not read back with its original node inventory")
    return graph, len(expanded), len(delta)


def literals(data, depth):
    positions = {}
    for offset in range(len(data) - 7):
        value, = unpack_from("<d", data, offset)
        for sign in (-1, 1):
            if isfinite(value) and abs(value-sign*depth)<=ulp(depth):
                positions[offset] = sign
    return positions


def retarget_history(payload, before, after, size, shift):
    words = tuple((offset+shift, sign) for offset, sign in DEPTH_WORDS)
    require(len(payload) == size and literals(payload, before) == dict(words),
            "LongTravel depth no longer has its six original signed records")
    data = bytearray(payload)
    for offset, sign in words:
        pack_into("<d", data, offset, after * sign)
    return bytes(data)


def retarget_config(payload, before, after, size, start):
    observed = unpack_from("<10d", payload, start)
    expected = (0, 0, before / 2, RADIUS, RADIUS, before, -RADIUS, -RADIUS, 0,
                hypot(RADIUS, RADIUS, before / 2))
    require(len(payload) == size and all(near(old, wanted) for old, wanted in zip(observed, expected, strict=True)),
            "The original LongTravel configuration bounds changed")
    data = bytearray(payload)
    for field, value in ((2, after / 2), (5, after), (9, hypot(RADIUS, RADIUS, after / 2))):
        pack_into("<d", data, start + field * 8, value)
    return bytes(data)


def retarget_partition(schema, payload, before, after, node_count, top_geometry):
    graph, _, delta = frame_data(schema, payload)
    require(len(graph.nodes) == node_count and sum(node.kind == 14 for node in graph.nodes.values()) == 3 and delta,
            "The LongTravel source body is no longer the measured closed cylinder")
    for identity, kind, field in top_geometry:
        node = graph.nodes[identity]
        point = graph.value(node, field)
        require(node.kind == kind and all(near(value, wanted) for value, wanted in zip(point,(0,0,before),strict=True)),
                f"The LongTravel top no longer owns native geometry node {identity}")
        if kind in (31, 51):
            require(near(graph.value(node,"radius"),RADIUS), "The LongTravel cylinder radius changed")
        graph.set_value(node, field, [point[0], point[1], after])
    expanded = graph.encode(schema)
    decoded = GRAPH["decode"](schema, expanded)
    require(decoded.nodes == graph.nodes, "LongTravel geometry failed typed read-back")
    packed = compress(expanded, 9)
    return pack("<I", len(packed) + 32) + GRAPH["ZLB_GUID"] + pack("<II", len(expanded), len(packed)) + packed + bytes(8)


def write(source, target, xt, depth):
    source, target = source.resolve(strict=True), target.resolve()
    require(target.parent.is_dir() and not target.exists(), "Use a new sibling-bundle folder")
    inputs = {name: (source / name).read_bytes() for name in (ASSEMBLY, FIXED, MOVING)}
    require(all(sha256(inputs[name]).hexdigest()==digest for name,digest in INPUTS.items()),
            "Expected the measured native assembly and fixed part")
    recipe = RECIPES.get(sha256(inputs[MOVING]).hexdigest())
    require(recipe is not None,"Expected a qualified measured LongTravel source sidecar")
    before,count,config_size,bounds,history_size,shift,node_count,top_geometry = recipe
    require(isfinite(depth) and 15 < depth < 50 and not near(depth/1000,before),
            "Use a different LongTravel depth between 15 mm and 50 mm")
    native = ARCHIVE["parse_archive"](inputs[MOVING])
    blob = {name: entry.expanded for name, entry in native.streams.items()}
    require(len(blob) == count and blob["Header2"] == blob["Contents/Config-0-ModelHeader"],
            "Expected the original two-config part with Default saved active")
    after = depth / 1000
    replacements = {
        CONFIG: retarget_config(blob[CONFIG],before,after,config_size,bounds),
        HISTORY: retarget_history(blob[HISTORY],before,after,history_size,shift),
        PARTITION: retarget_partition(xt,blob[PARTITION],before,after,node_count,top_geometry),
    }
    output = ARCHIVE["rewrite_archive"](native, replacements, relocate=True)
    with TemporaryDirectory(prefix="configured-assembly-", dir=target.parent) as temporary:
        bundle = Path(temporary) / "bundle"
        bundle.mkdir()
        (bundle / ASSEMBLY).write_bytes(inputs[ASSEMBLY])
        (bundle / FIXED).write_bytes(inputs[FIXED])
        (bundle / MOVING).write_bytes(output)
        bundle.rename(target)
    return sha256(output).hexdigest()


