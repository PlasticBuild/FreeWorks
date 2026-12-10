"""Rewrite only the blind depth of the measured native Exercise 18 Hole Wizard."""

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from math import cos, isclose, isfinite, radians, sin, tan
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into
from xml.etree.ElementTree import fromstring
from zlib import compress


HERE = Path(__file__).resolve().parent
COMMON = run_path(str(HERE.parent / "tab-boss-depth-analysis/write_tab_depth.py"))
ARCHIVE, GRAPH, CONTAINER, INSPECT = (COMMON[name] for name in ("ARCHIVE", "GRAPH", "CONTAINER", "INSPECT"))
CONFIG, HEADER, HISTORY, PARTITION, KEYWORDS = (COMMON[name] for name in ("CONFIG", "HEADER", "HISTORY", "PARTITION", "KEYWORDS"))
PART_STREAMS, BOUNDS = COMMON["PART_STREAMS"], COMMON["BOUNDS"]
require, guard_value, inch_cents = (COMMON[name] for name in ("require", "guard_value", "inch_cents"))
SOURCE_DIGEST = "c167d2f1081c96923139b1b8a591947d16ee3cb520f70d0b2b12aa2548360e76"
OLD_DEPTH = .030
ROOF = .055
BASE_TOP = .015
RADIUS = .006
SINK_RADIUS = .006025
POINT_HALF_ANGLE = radians(59)
POINT_HEIGHT = RADIUS / tan(POINT_HALF_ANGLE)
RF_DEPTH = (108798, 110278, 123576, 128363, 129758, 129782, 129968, 129992, 134142, 134190, 136788, 136800)
RF_TAGS = {"Drilled-Hole1": (106108,), "3DSketch1": (106194,), "Sketch4": (108213,),
           "Hole Depth": (123534, 136558), "Ø12.0": (136646, 136712)}
APICES = (210, 212)
SHOULDER_CIRCLES = (238, 229)
SHOULDER_CONES = (738, 222)
NEAR_SIDE_CONES = (748, 757)


@dataclass(frozen=True)
class SourceLayout:
    depth: float
    history_size: int
    config_size: int
    header_size: int
    graph_nodes: int
    graph_size: int
    delta_size: int
    apices: tuple[int, int]
    shoulder_circles: tuple[int, int]
    shoulder_cones: tuple[int, int]
    near_side_cones: tuple[int, int]


SOURCES = {
    SOURCE_DIGEST: SourceLayout(OLD_DEPTH, 136959, 25834, 4565, 1267, 43518, 14945,
                                APICES, SHOULDER_CIRCLES, SHOULDER_CONES, NEAR_SIDE_CONES),
    "81585c9f4c493666ef721b760dc475284b310577603806569df1983459b5d479": SourceLayout(
        .029625, 137000, 25856, 4613, 1293, 44612, 15198, (215, 217), (245, 234), (771, 227), (781, 790)
    ),
}


def close(actual, expected):
    return isclose(actual, expected, rel_tol=0, abs_tol=1e-14)


def history_depth(data, layout, depth):
    shift = layout.history_size - 136959
    require(len(data) == layout.history_size and data.count(b"moHoleWzd_c") == 1
            and data.index(b"moHoleWzd_c") == 106091 + shift,
            "Expected the measured native Drill Size Hole Wizard history")
    for tag, positions in RF_TAGS.items():
        observed = tuple(INSPECT["scan"](data, tag.encode("utf-16-le")))
        require(observed == tuple(position + shift for position in positions), f"Unexpected native {tag} record positions")
    offsets = tuple(position + shift for position in RF_DEPTH)
    require(INSPECT["literals"](data, layout.depth) == dict.fromkeys(offsets, 1),
            "The twelve scoped depth operands do not match the measured native edit")
    changed = bytearray(data)
    for offset in offsets:
        pack_into("<d", changed, offset, depth)
    return bytes(changed)


def guard_bounds(config, header, layout):
    unit_class = b"moLengthUserUnits_c"
    shift = layout.config_size - 25834
    require(len(config) == layout.config_size and config.count(unit_class) == 1
            and config.index(unit_class) + len(unit_class) == 838 + shift and len(header) == layout.header_size,
            "Expected the measured drill Config and ModelHeader layouts")
    guard_value(config, 886 + shift, .47000000000000003)
    for index, value in enumerate(BOUNDS):
        guard_value(config, 2438 + shift + 8 * index, value)
        guard_value(header, len(header) - 160 + 8 * index, value)


def keyword_depth(data, old_depth, depth):
    old = f"{inch_cents(old_depth) / 100:.2f}".encode("ascii")
    new = f"{inch_cents(depth) / 100:.2f}".encode("ascii")
    profile = b'<Sketch id="117" Name="Sketch4" Dissectable="true">'
    anchor = b'<Dimension Name="Hole Depth">'
    ending = b"</Dimension>"
    require(data.count(profile) == 1, "Expected the uniquely indexed Hole Wizard profile")
    start = data.index(profile)
    end = data.index(b"</Sketch>", start)
    children = data[start:end]
    require(children.count(anchor + old + ending) == 1, "Expected the owned Hole Wizard depth index")
    updated = data[:start] + children.replace(anchor + old + ending, anchor + new + ending, 1) + data[end:]
    xml = fromstring(updated[updated.index(b"<?xml"):])
    wizard = xml.find("./HoleWizard[@Name='Drilled-Hole1']")
    sketch = xml.find("./Sketch[@Name='Sketch4']")
    require(wizard is not None and sketch is not None and wizard.get("id") == "119"
            and wizard.get("DissectableChildren") == sketch.get("id") == "117"
            and sketch.find("./Dimension[@Name='Hole Depth']").text.encode("ascii") == new,
            "The updated driving value must remain owned by the Hole Wizard profile")
    return updated


def partition_depth(xt, data, layout, depth):
    graph, length, delta = INSPECT["frame_data"](xt, data)
    require(len(graph.nodes) == layout.graph_nodes and length == layout.graph_size and delta == layout.delta_size
            and sum(node.kind == 14 for node in graph.nodes.values()) == 48,
            "Expected the original 48-face native two-hole body")
    old_shoulder = ROOF - layout.depth
    roles = ((layout.apices, 29, "pvec", old_shoulder - POINT_HEIGHT),
             (layout.shoulder_circles, 31, "centre", old_shoulder), (layout.shoulder_cones, 52, "pvec", old_shoulder))
    shift = layout.depth - depth
    for indices, kind, field, height in roles:
        for sign, key in zip((-1, 1), indices, strict=True):
            node = graph.nodes[key]
            require(node.kind == kind, f"The measured drilled node {key} changed type")
            x, y, z = graph.value(node, field)
            require(close(x, sign * .05) and y == 0 and close(z, height),
                    f"The measured drilled elevation at node {key} changed")
            if kind in (31, 52):
                require(close(graph.value(node, "radius"), RADIUS), f"Unexpected bore radius at node {key}")
            if kind == 52:
                require(close(graph.value(node, "sin_half_angle"), sin(POINT_HALF_ANGLE))
                        and close(graph.value(node, "cos_half_angle"), cos(POINT_HALF_ANGLE)),
                        "Unexpected native drill point angle")
            graph.set_value(node, field, [x, y, z + shift])
    for sign, key in zip((-1, 1), layout.near_side_cones, strict=True):
        node = graph.nodes[key]
        require(node.kind == 52 and graph.value(node, "pvec") == [.05 * sign, 0, ROOF]
                and close(graph.value(node, "radius"), SINK_RADIUS)
                and close(graph.value(node, "cos_half_angle"), cos(radians(45))),
                "The native near-side countersinks must remain unchanged")
    raw = graph.encode(xt)
    require(GRAPH["decode"](xt, raw).nodes == graph.nodes, "The typed Parasolid result did not round-trip")
    packed = compress(raw, 9)
    return pack("<I", len(packed) + 32) + GRAPH["ZLB_GUID"] + pack("<II", len(raw), len(packed)) + packed + bytes(8)


def write(source, output, schema, depth_mm):
    source, output = Path(source), Path(output)
    depth = depth_mm / 1000
    require(isfinite(depth) and SINK_RADIUS - RADIUS < depth < ROOF - BASE_TOP - POINT_HEIGHT,
            "Use a blind depth that places the shoulder below the countersink and the drill tip above the base")
    require(source.resolve() != output.resolve() and output.suffix.casefold() == ".sldprt" and not output.exists(),
            "Choose a new SLDPRT destination")
    archive = ARCHIVE["read_archive"](source)
    layout = SOURCES.get(sha256(archive.data).hexdigest())
    require(layout is not None, "Expected a measured native two-position Hole Wizard source")
    require(not INSPECT["near"](depth, layout.depth), "Choose a different drill depth")
    streams = {name: archive.streams[name].expanded for name in PART_STREAMS}
    guard_bounds(streams[CONFIG], streams[HEADER], layout)
    streams[HISTORY] = history_depth(streams[HISTORY], layout, depth)
    streams[KEYWORDS] = keyword_depth(streams[KEYWORDS], layout.depth, depth)
    streams[PARTITION] = partition_depth(GRAPH["load_xt"](schema), streams[PARTITION], layout, depth)
    native = CONTAINER["build"](streams)
    parsed = ARCHIVE["parse_archive"](native)
    require({name: entry.expanded for name, entry in parsed.streams.items()} == streams, "The compact archive failed exact readback")
    require(source.read_bytes() == archive.data, "The original native part changed during this operation")
    with output.open("xb") as stream:
        stream.write(native)
    print(f"{output.name}: blind drill depth {depth_mm:g} mm, twelve RF fields and six BRep vectors, "
          f"SHA-256 {sha256(native).hexdigest()}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("source", "output", "schema"):
        parser.add_argument(name, type=Path)
    parser.add_argument("depth_mm", type=float)
    write(**vars(parser.parse_args()))
