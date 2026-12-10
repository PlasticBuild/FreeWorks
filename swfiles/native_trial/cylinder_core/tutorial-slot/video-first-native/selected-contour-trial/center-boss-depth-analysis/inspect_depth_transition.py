"""Read native controls and identify depth-related histories, bounds and BRep changes."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from hashlib import sha256
from math import isfinite, ulp
from pathlib import Path
import re
from runpy import run_path
from struct import pack, unpack_from
from zlib import decompressobj


HERE = Path(__file__).resolve().parent
WORK = HERE.parents[3]
ARCHIVE = run_path(str(WORK / "standalone-feature-writer.py"))
GRAPH = run_path(str(WORK / "parasolid-13006-graph.py"))
CONFIG = "Contents/Config-0"
HEADER = CONFIG + "-ModelHeader"
HISTORY = CONFIG + "-ResolvedFeatures"
PARTITION = CONFIG + "-Partition"
GEOMETRIC_KINDS = {16, 17, 18, 29, 30, 31, 50, 51, 133}


def near(value, expected):
    return isfinite(value) and abs(value - expected) <= ulp(expected)


def scan(data, marker):
    start = 0
    while (found := data.find(marker, start)) != -1:
        yield found
        start = found + 1


def stream_data(path):
    native = ARCHIVE["read_archive"](path)
    print(f"{path.name}: sha256={sha256(native.data).hexdigest()}")
    return {name: member.expanded for name, member in native.streams.items()}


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
            if near(value, sign * depth):
                positions[offset] = sign
    return positions


def transition_words(before, after, first, last):
    start = literals(before, first)
    end = literals(after, last)
    matches = {offset: sign for offset, sign in start.items() if end.get(offset) == sign}
    if len(before) != len(after):
        print(f"  Layout size shifted {len(after) - len(before):+d} bytes. Check aligned anchors.")
    print(f"  Exact old->new literal offsets as stored: {sorted(matches.items())}")
    print(f"  Old-depth literals not in this matched set: {sorted(start.keys() - matches.keys())}")
    print(f"  New-depth literals not in this matched set: {sorted(end.keys() - matches.keys())}")


def inspect_history(before, after, feature, first, last):
    print(f"ResolvedFeatures {len(before)}/{len(after)} bytes")
    for label, data in (("source", before), ("edited", after)):
        roles = {}
        for class_name in set(re.findall(rb"mo\w{0,40}Chooser\w{0,40}_c", data)) | {
            b"moExtrusion_c", b"moBBoxCenterData_c", b"moSketchRegion_c"
        }:
            roles[class_name.decode("ascii")] = tuple(scan(data, class_name))
        for name in ("Sketch1", "Boss-Extrude1", "Boss-Extrude2", feature):
            roles[name] = tuple(scan(data, name.encode("utf-16-le")))
        print(f"  {label} declaration and name offsets: {dict(sorted(roles.items()))}")
    transition_words(before, after, first, last)


def inspect_graph(xt, before, after, first, last):
    old, old_size, old_delta = frame_data(xt, before)
    new, new_size, new_delta = frame_data(xt, after)
    print(f"Primary BRep raw bytes {old_size}/{new_size}, delta packed bytes {old_delta}/{new_delta}")
    for role, graph in (("source", old), ("edited", new)):
        print(f"  {role} node kinds: {dict(sorted(Counter(item.kind for item in graph.nodes.values()).items()))}")
    if list(old.nodes) != list(new.nodes) or any(
        old.nodes[key].kind != new.nodes[key].kind
        for key in old.nodes if {old.nodes[key].kind, new.nodes[key].kind} & GEOMETRIC_KINDS
    ):
        print("  Geometry node roster changed. Decode semantic owners before treating node IDs as a stable patch.")
        return
    changed = defaultdict(list)
    incidental = Counter()
    for key, node in old.nodes.items():
        other = new.nodes[key]
        if (node.kind, node.length) != (other.kind, other.length):
            incidental[(node.kind, "kind or length")] += 1
            continue
        fields = old.schemas[node.kind].fields
        if fields != new.schemas[node.kind].fields:
            raise ValueError(f"Node {key} changed schema")
        for (field, data_type, count, _), x, y in zip(fields, node.values, other.values, strict=True):
            if x == y:
                continue
            if (data_type == "v" and count == 1 and isinstance(x, list) and isinstance(y, list)
                    and x[:2] == y[:2] and near(x[2], first) and near(y[2], last)):
                changed[(node.kind, field)].append(key)
                continue
            incidental[(node.kind, field)] += 1
            if node.kind in GEOMETRIC_KINDS:
                print(f"  Other analytic change #{key} kind={node.kind} {field}: {x!r} -> {y!r}")
    print(f"  Same geometry node roster, matching Z updates: {sum(map(len, changed.values()))}")
    for (kind, name), ids in sorted(changed.items()):
        print(f"    type {kind} {name}: {ids}")
    print(f"  Other changed fields: {dict(sorted(incidental.items()))}")


def inspect(before, after, feature, before_depth, after_depth, xt):
    first, last = before_depth / 1000, after_depth / 1000
    if not all(isfinite(value) and value > 0 for value in (first, last)) or first == last:
        raise ValueError("Supply two positive, distinct pad depths in millimeters")
    if not re.fullmatch(r"Boss-Extrude[1-9][0-9]*", feature):
        raise ValueError("Supply the exact native boss name")
    original, edited = stream_data(before), stream_data(after)
    print("Changed shared expanded streams:")
    for name in sorted(original.keys() & edited.keys()):
        if original[name] != edited[name]:
            print(f"  {name}: {len(original[name])}/{len(edited[name])}")
    print(f"Added streams: {sorted(edited.keys() - original.keys())}")
    print(f"Removed streams: {sorted(original.keys() - edited.keys())}")
    inspect_history(original[HISTORY], edited[HISTORY], feature, first, last)
    for name in (CONFIG, HEADER, "Header2"):
        if name not in original or name not in edited:
            continue
        a, b = original[name], edited[name]
        print(f"{name} {len(a)}/{len(b)} bytes")
        if name != CONFIG and len(a) >= 160 and len(b) >= 160:
            print(f"  Last known header envelope: {unpack_from('<10d', a, len(a)-160)}")
            print(f"  Edited same-position envelope: {unpack_from('<10d', b, len(b)-160)}")
        transition_words(a, b, first, last)
    inspect_graph(GRAPH["load_xt"](xt), original[PARTITION], edited[PARTITION], first, last)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("before", "after"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--xt", type=Path, required=True)
    parser.add_argument("--before-depth", type=float, required=True)
    parser.add_argument("--after-depth", type=float, required=True)
    parser.add_argument("--feature", default="Boss-Extrude3")
    inspect(**vars(parser.parse_args()))
