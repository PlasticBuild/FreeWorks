"""Encode body membership with an in-place feature after the base operation."""

from argparse import ArgumentParser
from pathlib import Path
from runpy import run_path
from struct import pack


HERE = Path(__file__).resolve().parent
STRUCTURE = HERE.parents[1]
FILLET = run_path(str(STRUCTURE / "outer-fillet/write-fillet.py"))
CUT, ARCHIVE = FILLET["BASE"], FILLET["BASE"]["API"]
MANAGER = FILLET["MANAGER"]
SERIES = run_path(str(STRUCTURE / "cut-core/assemble-series-probes.py"))


def members(operations, config_order):
    """Serialize one ordered body graph, with existing and modifying producers."""
    bodies = tuple(body for body, _ in operations)
    groups = tuple(producers for _, producers in operations)
    ids = tuple(producer for group in groups for producer in group)
    if (not bodies or len(set(bodies)) != len(bodies) or set(config_order) != set(bodies)
            or len(config_order) != len(bodies) or any(len(group) != 1 for group in groups[:-1])
            or len(groups[-1]) not in (1, 2)
            or len(set(ids)) != len(ids)
            or any(not isinstance(value, int) or not 0 < value <= 0xffffffff for value in (*ids,*bodies))):
        raise ValueError("Expected a body chain, distinct operation IDs, and a separate body roster")
    output = bytearray(pack("<2I", len(bodies), bodies[0]))
    for index, (body, producers) in enumerate(operations):
        record = MANAGER["class_tag"]("moLinkedAtomIdNode_c") if index == 0 else pack("<H", 0x8009)
        output.extend(record + pack("<I", body))
        output.extend(b"".join(pack("<HI", 1, feature) for feature in producers))
        if len(producers) == 1:
            output.extend(pack("<H", 0))
        parent = bodies[index - 1:index] if index else ()
        child = bodies[index + 1:index + 2]
        for links in (parent, child, bodies[:index], bodies[index + 1:]):
            output.extend(pack("<I", len(links)))
            output.extend(b"".join(pack("<IH", linked, 0) for linked in links))
        output.extend(pack("<I", child[0] if child else 0))
    output.extend(bytes(8) + CUT["body_links"](bodies, newest_first=False))
    output.extend(MANAGER["layout"](104, (
        (0, "I", 2), (18, "2I", 1, 0xffffffff), (70, "d", -1.0), (96, "2I", 0xffffffff, len(bodies)),
    )))
    output.extend(b"".join(pack("<2I", body, 0) for body in config_order))
    tail = pack("<8x2I8xHIHHI", 0xffffffff, 0xffffffff, 4, 1, 1, 4, len(groups[-1]))
    return bytes(output) + tail


def slice_members(payload):
    start = payload.index(MANAGER["class_tag"]("moLinkedAtomIdNode_c")) - 8
    end = payload.index(MANAGER["class_tag"]("moExtObject_c"), start)
    return payload[start:end]


def check():
    title = "Manager-Control"
    cut = CUT["Cut"]()
    fillet = FILLET["FILLET_ID"]
    planes = ((101, (32,)), (102, (40,)))
    only_cut = members(planes, (102, 101))
    assert only_cut == slice_members(CUT["model_manager"](title, ((101, 32), (102, 40))))
    one_fillet = members(((101, (32,)), (102, (40, fillet))), (101, 102))
    assert one_fillet == slice_members(FILLET["model_manager"](title, cut))
    witness = ARCHIVE["read_archive"](HERE.parent / "native-17000/active/OracleWorking.SLDPRT")
    before = witness.streams["Contents/Config-0"].expanded
    config_order = tuple(int.from_bytes(atom[34:38], "little") for atom in SERIES["atom_entries"](before))
    series = (*planes, (103, (47,)), (104, (48,)))
    before_members = members(series, config_order)
    assert before_members == slice_members(CUT["model_manager"](title, ((101, 32), (102, 40), (103, 47), (104, 48))))
    trial = members((*series[:-1], (104, (48, 250))), config_order)
    slot = before_members.index(pack("<IHIH", 104, 1, 48, 0)) + 10
    assert trial == before_members[:slot] + pack("<HI", 1, 250) + before_members[slot+2:-4] + pack("<I", 2)
    print(f"Exact qualified manager membership: cut {len(only_cut)} bytes; fillet {len(one_fillet)} bytes")
    print(f"Mirror membership {len(before_members)} bytes; dry-run combined membership {len(trial)} bytes")
    print(f"Retained Config-0 body roster {config_order}; body 104 producer chain now 48 then trial 250")
    return trial


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--scratch-payload", type=Path)
    args = parser.parse_args()
    fragment = check()
    if args.scratch_payload is not None:
        with args.scratch_payload.open("xb") as target:
            target.write(fragment)
