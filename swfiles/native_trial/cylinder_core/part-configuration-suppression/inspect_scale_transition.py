"""Compare single-factor native Scale captures, including the typed Parasolid graph."""

from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
from runpy import run_path
from struct import pack, unpack_from
import zlib


HERE = Path(__file__).resolve().parent
WORK = HERE.parent
ARCHIVE = run_path(str(WORK / "standalone-feature-writer.py"))
GRAPH = run_path(str(WORK / "parasolid-13006-graph.py"))
CONTAINER = run_path(str(WORK / "source-less-native-structure/native-container.py"))
XT = WORK / "tutorial-slot/native-slot-top-release/entry-fw/swfiles/sw2fc/xt.py"
PARTITION = "Contents/Config-0-Partition"


def unpack_partition(data):
    at = 0
    result = []
    while at+32 <= len(data):
        length, = unpack_from("<I",data,at)
        if data[at+4:at+20] != GRAPH["ZLB_GUID"]:
            break
        size, packed = unpack_from("<II",data,at+20)
        if length != 32+packed or at+length+4 > len(data) or data[at+28+packed:at+length+4] != bytes(8):
            raise ValueError("Unexpected compressed native partition frame")
        raw = zlib.decompress(data[at+28:at+28+packed])
        if len(raw) != size:
            raise ValueError("Unexpected expanded native partition frame")
        result.append(raw)
        at += length+4
    return result,data[at:]


def expanded(path):
    return {name: member.expanded for name,member in ARCHIVE["read_archive"](path).streams.items()}


def differences(first, second):
    return [field for field in sorted(first.keys() | second.keys()) if first.get(field) != second.get(field)]


def offsets(data, value):
    raw = pack("<d",value)
    return [offset for offset in range(len(data)-7) if data[offset:offset+8] == raw]


def main(source, xt_path):
    paths = sorted(source.glob("[0-9][0-9]-*.SLDPRT"))
    if len(paths) != 4:
        raise ValueError("Expected four same-path native scale captures")
    xt = GRAPH["load_xt"](xt_path)
    controls = [expanded(path) for path in paths]
    stages = [unpack_partition(data[PARTITION]) for data in controls]
    for path, data, (frames, tail) in zip(paths,controls,stages,strict=True):
        print(path.name,"partition frames",[len(frame) for frame in frames],"tail",tail.hex())
        print("  factor occurrences",{name: hits for name,value in data.items()
                                      if (hits := offsets(value,1.25 if path.name.startswith(("00","01")) else 1.375))},flush=True)
    print("00->01",differences(controls[0],controls[1]))
    print("01->02",differences(controls[1],controls[2]))
    print("02->03",differences(controls[2],controls[3]))
    for name in differences(controls[1],controls[2]):
        if not name.startswith(("Contents/Config-0", "Contents/CnfgObjs", "Header2", "swXmlContents/")):
            continue
        first, after = controls[1][name],controls[2][name]
        changes = [index for index,(a,b) in enumerate(zip(first,after)) if a!=b]
        print(name,len(first),len(after),"changed offsets",changes[:96],"total",len(changes))

    first,after = (GRAPH["decode"](xt,stages[index][0][0]) for index in (1,2))
    for index,graph in zip((1,2),(first,after),strict=True):
        print("primary",index,len(graph.nodes),Counter(node.kind for node in graph.nodes.values()),
              "byte-exact",graph.encode(xt)==stages[index][0][0])
    print("primary equal ID set",first.nodes.keys()==after.nodes.keys())
    for pid,node in first.nodes.items():
        next_node = after.nodes.get(pid)
        if next_node is None or next_node.kind != node.kind:
            print("different ID or type",pid,node.kind,next_node.kind if next_node else None)
        elif node.values != next_node.values:
            print(pid,node.kind,[(field[0],a,b) for field,a,b in zip(first.schemas[node.kind].fields,node.values,next_node.values)
                                 if a != b])


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--xt-path", type=Path, default=XT)
    main(**vars(parser.parse_args()))
