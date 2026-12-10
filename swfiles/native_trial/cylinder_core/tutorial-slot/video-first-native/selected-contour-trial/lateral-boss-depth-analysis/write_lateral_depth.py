"""Edit the fourth boss depth of the measured native Exercise 18 part."""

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
ARCHIVE, GRAPH, CONTAINER, INSPECT = (SHARED[key] for key in ("ARCHIVE", "GRAPH", "CONTAINER", "INSPECT"))
CONFIG, HEADER, HISTORY, PARTITION, KEYWORDS = (SHARED[key] for key in ("CONFIG", "HEADER", "HISTORY", "PARTITION", "KEYWORDS"))
PART_STREAMS = SHARED["PART_STREAMS"]
require, guard_value, bbox, inch_cents = (SHARED[key] for key in ("require", "guard_value", "bbox", "inch_cents"))
CENTER_DEPTH = .065
STEP_DEPTH = .013
RF_FROM_END = ((1151, 1), (1080, 1), (754, -1), (730, -1), (592, 1), (568, 1))
GEOMETRY_DEPTH = {
    (29, "pvec"): (10, 61, 85, 124, 127, 130, 136, 139),
    (30, "pvec"): (165, 53, 175, 177, 157, 180, 374, 398, 390, 386, 382, 378),
    (31, "centre"): (170, 401, 394, 173),
    (50, "pvec"): (424, 623, 615, 599, 428, 444),
    (51, "pvec"): (607, 429),
    (133, "point_1"): (6, 816, 818, 819, 820, 52),
    (133, "point_2"): (6, 816, 818, 819, 820, 52),
}
DEPTH_VECTOR_COUNT = sum(map(len, GEOMETRY_DEPTH.values()))
BORE_SHOULDERS = (440, 452, 462, 472)
CENTER_PLANE = 439


@dataclass(frozen=True)
class SourceLayout:
    depth: float
    history_size: int
    boss_offset: int
    config_size: int
    header_size: int
    delta_size: int
    retained_unit_hint: float | None = None


SOURCES = {
    "d26f62b828042dc4795c8cc17314ca1a890e2054e8856602c58e6827d33c666f": SourceLayout(
        .055, 132142, 106253, 25322, 3989, 7999
    ),
    "a3dd4fc6a3b5ea0d2c9cf854f09516ccb26eca28f9e8d09e9d58ebcbbc6fee9c": SourceLayout(
        .0525, 78706, 67217, 25318, 3985, 7992, retained_unit_hint=1.97
    ),
    "34113045fe4ea0908a0d8f5288112fdf32561d78e361c2c1d57af3d402be11ff": SourceLayout(
        .054625, 78750, 67261, 25336, 4029, 7984, retained_unit_hint=1.97
    ),
}


def history_depth(data, layout, after):
    name = "Boss-Extrude4".encode("utf-16-le")
    position = layout.boss_offset
    require(len(data) == layout.history_size and data.count(name) == 1 and data.index(name) == position
            and data[position - 4:position] == b"\xff\xfe\xff\x0d",
            "Expected the measured, uniquely named fourth boss record")
    offsets = {len(data) - distance: sign for distance, sign in RF_FROM_END}
    require(INSPECT["literals"](data, layout.depth) == offsets and min(offsets) > position + len(name),
            "The fourth depth scalars no longer match the measured positions")
    updated = bytearray(data)
    for offset, sign in offsets.items():
        pack_into("<d", updated, offset, sign * after)
    return bytes(updated)


def guard_global_extent(data, start):
    for index, expected in enumerate(bbox(CENTER_DEPTH)):
        guard_value(data, start + 8 * index, expected)


def configuration_depth(data, layout, after):
    units = b"moLengthUserUnits_c"
    shift = layout.config_size - 25322
    require(len(data) == layout.config_size and data.count(units) == 1 and data.index(units) + len(units) == 850 + shift,
            "Expected the measured fourth-boss Config-0 layout")
    guard_global_extent(data, 2450 + shift)
    hint = 898 + shift
    if layout.retained_unit_hint is not None:
        guard_value(data, hint, layout.retained_unit_hint)
        return data
    guard_value(data, hint, inch_cents(layout.depth) * .01)
    changed = bytearray(data)
    pack_into("<d", changed, hint, inch_cents(after) * .01)
    return bytes(changed)


def keywords_depth(data, before, after):
    old = f"{inch_cents(before) / 100:.2f}".encode("ascii")
    new = f"{inch_cents(after) / 100:.2f}".encode("ascii")
    anchor = b'Name="Boss-Extrude4" Dissectable="true" DissectableRoot="true"><Dimension Name="D1">'
    ending = b"</Dimension></Extrusion>"
    require(data.count(anchor + old + ending) == 1, "Expected the fourth boss's native D1 index")
    changed = data.replace(anchor + old + ending, anchor + new + ending, 1)
    xml = fromstring(changed[changed.index(b"<?xml"):])
    boss = xml.find("./Extrusion[@Name='Boss-Extrude4']")
    require(boss is not None and boss.get("id") == "99"
            and boss.find("./Dimension[@Name='D1']").text.encode("ascii") == new,
            "The modified dimension must still belong to the fourth boss")
    return changed


def partition_depth(xt, data, layout, after):
    graph, expanded_size, delta = INSPECT["frame_data"](xt, data)
    require(len(graph.nodes) == 850 and expanded_size == 30368 and delta == layout.delta_size
            and sum(node.kind == 14 for node in graph.nodes.values()) == 28,
            "Expected the measured 28-face native four-boss body and delta")
    for index, height in (*((index, STEP_DEPTH) for index in BORE_SHOULDERS), (CENTER_PLANE, CENTER_DEPTH)):
        node = graph.nodes[index]
        require(node.kind == 50 and INSPECT["near"](graph.value(node, "pvec")[2], height),
                f"The preserved step or center elevation changed at plane {index}")

    for (kind, field), nodes in GEOMETRY_DEPTH.items():
        for key in nodes:
            node = graph.nodes[key]
            point = graph.value(node, field)
            require(node.kind == kind and INSPECT["near"](point[2], layout.depth),
                    f"Unexpected lateral top node {key}/{field}")
            graph.set_value(node, field, [*point[:2], after])
    expanded = graph.encode(xt)
    require(GRAPH["decode"](xt, expanded).nodes == graph.nodes,
            "The typed Parasolid result did not round-trip")
    packed = compress(expanded, 9)
    return (pack("<I", len(packed) + 32) + GRAPH["ZLB_GUID"]
            + pack("<II", len(expanded), len(packed)) + packed + bytes(8))


def write(source, output, schema, depth_mm):
    source, output = Path(source), Path(output)
    require(isfinite(depth_mm) and 15 < depth_mm < 65, "Use a lateral depth above the base and below the center boss")
    require(source.resolve() != output.resolve() and output.suffix.casefold() == ".sldprt" and not output.exists(),
            "Choose a new SLDPRT destination")
    archive = ARCHIVE["read_archive"](source)
    layout = SOURCES.get(sha256(archive.data).hexdigest())
    require(layout is not None, "Expected a measured native four-boss lateral source")
    after = depth_mm / 1000
    require(not INSPECT["near"](after, layout.depth), "Choose a lateral depth different from the source")
    streams = {name: archive.streams[name].expanded for name in PART_STREAMS}
    require(len(streams[HEADER]) == layout.header_size, "Expected the measured fourth-boss ModelHeader length")
    guard_global_extent(streams[HEADER], len(streams[HEADER]) - 160)
    streams[HISTORY] = history_depth(streams[HISTORY], layout, after)
    streams[CONFIG] = configuration_depth(streams[CONFIG], layout, after)
    streams[KEYWORDS] = keywords_depth(streams[KEYWORDS], layout.depth, after)
    streams[PARTITION] = partition_depth(GRAPH["load_xt"](schema), streams[PARTITION], layout, after)
    native = CONTAINER["build"](streams)
    parsed = ARCHIVE["parse_archive"](native)
    require({name: entry.expanded for name, entry in parsed.streams.items()} == streams,
            "The compact archive failed exact readback")
    require(source.read_bytes() == archive.data, "The original native part changed during the operation")
    with output.open("xb") as handle:
        handle.write(native)
    print(f"{output.name}: lateral depth {depth_mm:g} mm, {len(RF_FROM_END)} RF fields, {DEPTH_VECTOR_COUNT} primary "
          f"BRep elevations. Preserved core bounds, SHA-256 {sha256(native).hexdigest()}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("source", "output", "schema"):
        parser.add_argument(name, type=Path)
    parser.add_argument("depth_mm", type=float)
    write(**vars(parser.parse_args()))
