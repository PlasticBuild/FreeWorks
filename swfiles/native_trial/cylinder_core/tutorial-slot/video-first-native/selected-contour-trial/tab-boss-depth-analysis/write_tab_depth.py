"""Edit the measured native Exercise 18 fifth boss while preserving its eight selectors."""

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into
from xml.etree.ElementTree import fromstring
from zlib import compress


HERE = Path(__file__).resolve().parent
SHARED = run_path(str(HERE.parent / "center-boss-depth-analysis/write_center_depth.py"))
ARCHIVE, GRAPH, CONTAINER, INSPECT = (SHARED[name] for name in ("ARCHIVE", "GRAPH", "CONTAINER", "INSPECT"))
CONFIG, HEADER, HISTORY, PARTITION, KEYWORDS = (SHARED[name] for name in ("CONFIG", "HEADER", "HISTORY", "PARTITION", "KEYWORDS"))
PART_STREAMS = SHARED["PART_STREAMS"]
require, guard_value, inch_cents = (SHARED[name] for name in ("require", "guard_value", "inch_cents"))
BOUNDS = (0, 0, .0325, .088, .05499999999999999, .065, -.088, -.05499999999999999, 0, .10874396534980688)
RF_FROM_END = ((1151, 1), (1080, 1), (754, -1), (730, -1), (592, 1), (568, 1))
BORE_SHOULDERS = (714, 724, 734, 514)
LATERAL_ANCHORS = (662, 667, 677, 682, 687, 697)
CENTER_PLANE = 702
TAB_ELEVATIONS = {
    (29, "pvec"): (84, 89, 92, 110, 113, 119, 184, 195, 198, 200, 210, 212),
    (30, "pvec"): (53, 253, 265, 232, 309, 563, 579, 598, 271, 430, 1185, 316),
    (31, "centre"): (249, 256, 560, 569, 575, 254),
    (50, "pvec"): (624, 630, 638, 640, 647, 657),
    (51, "pvec"): (627, 633, 642, 652),
    (133, "point_1"): (6, 260, 261, 262, 264, 571, 572, 573, 576, 577, 578, 580, 263, 1154, 52, 574),
    (133, "point_2"): (6, 260, 261, 262, 264, 571, 572, 573, 576, 577, 578, 52),
}


@dataclass(frozen=True)
class SourceLayout:
    depth: float
    history_size: int
    boss_position: int
    config_size: int
    delta_size: int
    unrelated_depth_positions: tuple[int, ...] = ()
    header_size: int = 4145


SOURCES = {
    "9ccea1b028d0f9c8a18b754e2fe9c4dbfde0b7ed172345e89c54a2999eaabfa6": SourceLayout(
        .025, 114078, 78889, 25402, 13544, (18108, 26570, 26594)
    ),
    "09c19e01610b561176ea089660d173062605153203cf1eaff7f3733fdfdd2bc2": SourceLayout(
        .02425, 93646, 78857, 25400, 13542
    ),
    "0c95ced2b1d3669c8e367d5a803b3b53b11252c102b89cdca4e49f972cebe838": SourceLayout(
        .026125, 93638, 78849, 25416, 13553, header_size=4137
    ),
}


def history_depth(data, layout, after):
    name = "Boss-Extrude5".encode("utf-16-le")
    at = layout.boss_position
    require(len(data) == layout.history_size and data.count(name) == 1 and data.index(name) == at
            and data[at - 4:at] == b"\xff\xfe\xff\x0d",
            "Expected the measured, uniquely named fifth boss record")
    positions = {len(data) - distance: sign for distance, sign in RF_FROM_END}
    other_positions = dict.fromkeys(layout.unrelated_depth_positions, 1)
    require(INSPECT["literals"](data, layout.depth) == positions | other_positions
            and min(positions) > at + len(name) and all(index < at for index in other_positions),
            "Expected isolated fifth boss depth fields and protected upstream sketch values")
    new = bytearray(data)
    for offset, sign in positions.items():
        pack_into("<d", new, offset, after * sign)
    return bytes(new)


def preserve_bounds(config, header, layout):
    units = b"moLengthUserUnits_c"
    shift = layout.config_size - 25402
    require(len(config) == layout.config_size and config.count(units) == 1
            and config.index(units) + len(units) == 842 + shift and len(header) == layout.header_size,
            "Expected the measured fifth-boss Config and ModelHeader layouts")
    guard_value(config, 890 + shift, .98)
    for index, value in enumerate(BOUNDS):
        guard_value(config, 2442 + shift + 8 * index, value)
        guard_value(header, len(header) - 160 + 8 * index, value)


def keywords_depth(data, before, after):
    old = f"{inch_cents(before) / 100:.2f}".encode("ascii")
    new = f"{inch_cents(after) / 100:.2f}".encode("ascii")
    anchor = b'Name="Boss-Extrude5" Dissectable="true" DissectableRoot="true"><Dimension Name="D1">'
    ending = b"</Dimension></Extrusion>"
    require(data.count(anchor + old + ending) == 1, "Expected the fifth boss's native D1 index")
    modified = data.replace(anchor + old + ending, anchor + new + ending, 1)
    xml = fromstring(modified[modified.index(b"<?xml"):])
    boss = xml.find("./Extrusion[@Name='Boss-Extrude5']")
    require(boss is not None and boss.get("id") == "106"
            and boss.find("./Dimension[@Name='D1']").text.encode("ascii") == new,
            "The modified D1 must still belong to the fifth boss")
    return modified


def partition_depth(xt, data, layout, after):
    graph, size, delta = INSPECT["frame_data"](xt, data)
    require(len(graph.nodes) == 1341 and size == 47526 and delta == layout.delta_size
            and sum(node.kind == 14 for node in graph.nodes.values()) == 41,
            "Expected the measured 41-face native five-boss solid")
    for indices, height in ((BORE_SHOULDERS, .013), (LATERAL_ANCHORS, .055), ((CENTER_PLANE,), .065)):
        for key in indices:
            node = graph.nodes[key]
            require(node.kind == 50 and INSPECT["near"](graph.value(node, "pvec")[2], height),
                    f"The preserved upstream elevation changed at plane {key}")
    for (kind, field), indices in TAB_ELEVATIONS.items():
        for key in indices:
            node = graph.nodes[key]
            value = graph.value(node, field)
            require(node.kind == kind and INSPECT["near"](value[2], layout.depth),
                    f"Unexpected tab elevation at node {key}/{field}")
            graph.set_value(node, field, [*value[:2], after])
    raw = graph.encode(xt)
    require(GRAPH["decode"](xt, raw).nodes == graph.nodes, "The typed Parasolid result did not round-trip")
    packed = compress(raw, 9)
    return pack("<I", len(packed) + 32) + GRAPH["ZLB_GUID"] + pack("<II", len(raw), len(packed)) + packed + bytes(8)


def write(source, output, schema, depth_mm):
    source, output = Path(source), Path(output)
    require(isfinite(depth_mm) and 15 < depth_mm < 55, "Use a tab depth above the base and below the lateral boss")
    require(source.resolve() != output.resolve() and output.suffix.casefold() == ".sldprt" and not output.exists(),
            "Choose a new SLDPRT destination")
    archive = ARCHIVE["read_archive"](source)
    layout = SOURCES.get(sha256(archive.data).hexdigest())
    require(layout is not None, "Expected a measured native five-boss tab source")
    after = depth_mm / 1000
    require(not INSPECT["near"](after, layout.depth), "Choose a tab depth different from the source")
    streams = {name: archive.streams[name].expanded for name in PART_STREAMS}
    preserve_bounds(streams[CONFIG], streams[HEADER], layout)
    streams[HISTORY] = history_depth(streams[HISTORY], layout, after)
    streams[KEYWORDS] = keywords_depth(streams[KEYWORDS], layout.depth, after)
    streams[PARTITION] = partition_depth(GRAPH["load_xt"](schema), streams[PARTITION], layout, after)
    native = CONTAINER["build"](streams)
    parsed = ARCHIVE["parse_archive"](native)
    require({name: entry.expanded for name, entry in parsed.streams.items()} == streams,
            "The compact archive failed exact readback")
    require(source.read_bytes() == archive.data, "The original native part changed during the operation")
    with output.open("xb") as stream:
        stream.write(native)
    count = sum(map(len, TAB_ELEVATIONS.values()))
    print(f"{output.name}: tab depth {depth_mm:g} mm, {len(RF_FROM_END)} RF fields and {count} primary BRep elevations. "
          f"Preserved core bounds, SHA-256 {sha256(native).hexdigest()}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("source", "output", "schema"):
        parser.add_argument(name, type=Path)
    parser.add_argument("depth_mm", type=float)
    write(**vars(parser.parse_args()))
