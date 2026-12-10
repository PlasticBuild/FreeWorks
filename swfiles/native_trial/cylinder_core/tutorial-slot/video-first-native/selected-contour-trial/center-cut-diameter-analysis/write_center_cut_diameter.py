"""Edit the qualified face-attached center cut while retaining its native Up To Next definition."""

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isfinite, tau
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from zlib import compress


HERE = Path(__file__).resolve().parent
COMMON = run_path(str(HERE.parent / "tab-boss-depth-analysis/write_tab_depth.py"))
ARCHIVE, GRAPH, CONTAINER, INSPECT = (COMMON[name] for name in ("ARCHIVE", "GRAPH", "CONTAINER", "INSPECT"))
CONFIG, HEADER, HISTORY, PARTITION, KEYWORDS = (COMMON[name] for name in ("CONFIG", "HEADER", "HISTORY", "PARTITION", "KEYWORDS"))
PART_STREAMS, BOUNDS = COMMON["PART_STREAMS"], COMMON["BOUNDS"]
require, guard_value, inch_cents = (COMMON[name] for name in ("require", "guard_value", "inch_cents"))
SKETCH_DIAMETERS = (703, 1641, 1899)
CUT_RADII_FROM_END = ((1120, 1), (1096, 1), (923, -1))
CUT_END_SPEC_FROM_END = 1884
CUT_END_SPEC = (0x86b9, 0, 1, 0, 0, 0, 11, 0)
FROM_SKETCH = bytes.fromhex("c3860000000000000000000000009ebbe442c0915f00a01c172300000000000000000100000000000000")
SKETCH_SEAM = 395
PLANAR_RIMS = ((352, 545, 0.0), (555, 546, .065))
BORE_CYLINDER = 488


@dataclass(frozen=True)
class SourceLayout:
    diameter: float
    history_size: int
    sketch_position: int
    cut_position: int
    face_reference_offset: int
    seam: tuple[float, float]
    config_size: int
    header_size: int
    delta_size: int


SOURCES = {
    "b6c137fe7486ddc355916a32646c3927edde26eeaa99c02640bfc1a7a1eea387": SourceLayout(
        .040, 101959, 93982, 98865, 4170, (.020, 0.0), 25494, 4361, 17028
    ),
    "0158588b5ddd2d23b87ad8b70f849dc5c9432486938a49ba72524469233dcebe": SourceLayout(
        .0395, 101944, 93966, 98850, 4171, (.018887018930269946, .005774341168274062), 25500, 4377, 17030
    ),
    "fe0e50069c5b31c20ae5d231dc8357b2140b04491db4d20a10675b6e1908f307": SourceLayout(
        .039125, 101897, 93918, 98803, 4172, (.018707711788526878, .0057195214736385485), 25518, 4329, 17028
    ),
}


def guard_tag(data, position, name):
    encoded = name.encode("utf-16-le")
    require(data.count(encoded) == 1 and data.index(encoded) == position
            and data[position - 4:position] == b"\xff\xfe\xff" + bytes([len(name)]),
            f"Expected the uniquely named {name} record")


def history_diameter(data, layout, diameter):
    sketch = layout.sketch_position
    cut = layout.cut_position
    require(len(data) == layout.history_size, "Expected the measured center cut history size")
    for position, name in ((sketch, "Sketch2"), (sketch + 647, "CenterCutDiameter"), (cut, "Cut-Extrude1")):
        guard_tag(data, position, name)
    cut_ref = data.index(b"moFaceRefPlnData_c", sketch, cut)
    require(cut_ref - sketch == layout.face_reference_offset, "Expected the retained face-reference class for Sketch2")
    end_spec = len(data) - CUT_END_SPEC_FROM_END
    require(cut < end_spec and unpack_from("<HHIIIHII", data, end_spec) == CUT_END_SPEC
            and data.endswith(FROM_SKETCH), "Expected the measured native Up To Next and From Sketch specifications")

    seam = sketch + SKETCH_SEAM
    require(data[seam - 12:seam] == bytes.fromhex("f03f00000000000000001e00")
            and data[seam + 16:seam + 30] == bytes.fromhex("02000200df800000ffffffff0000"),
            "Expected the measured pair of sketch seam coordinates")
    for index, value in enumerate(layout.seam):
        guard_value(data, seam + 8 * index, value)
    x, y = unpack_from("<2d", data, seam)
    before_radius = layout.diameter / 2
    require(INSPECT["near"](hypot(x, y), before_radius), "The stored seam must lie on the original sketch circle")

    diameter_positions = dict.fromkeys((sketch + offset for offset in SKETCH_DIAMETERS), 1)
    cut_positions = {len(data) - offset: sign for offset, sign in CUT_RADII_FROM_END}
    seam_literals = {seam + 8 * index: 1 for index, value in enumerate(layout.seam)
                     if INSPECT["near"](value, before_radius)}
    require(INSPECT["literals"](data, layout.diameter) == diameter_positions
            and INSPECT["literals"](data, before_radius) == cut_positions | seam_literals
            and max(diameter_positions) < cut < end_spec < min(cut_positions),
            "Unexpected diameter or radius fields outside the measured cut and sketch records")

    after_radius = diameter / 2
    changed = bytearray(data)
    pack_into("<2d", changed, seam, (x / before_radius) * after_radius, (y / before_radius) * after_radius)
    for offset in diameter_positions:
        pack_into("<d", changed, offset, diameter)
    for offset, sign in cut_positions.items():
        pack_into("<d", changed, offset, sign * after_radius)
    return bytes(changed)


def preserve_bounds(config, header, layout):
    units = b"moLengthUserUnits_c"
    shift = layout.config_size - 25494
    require(len(config) == layout.config_size and config.count(units) == 1
            and config.index(units) + len(units) == 846 + shift and len(header) == layout.header_size,
            "Expected the measured center-cut Config and ModelHeader layouts")
    guard_value(config, 894 + shift, 2.56)
    for index, value in enumerate(BOUNDS):
        guard_value(config, 2446 + shift + 8 * index, value)
        guard_value(header, len(header) - 160 + 8 * index, value)


def keywords_diameter(data, before, after):
    old = f"{inch_cents(before) / 100:.2f}".encode("ascii")
    new = f"{inch_cents(after) / 100:.2f}".encode("ascii")
    anchor = (b'<Sketch id="108" Name="Sketch2" Dissectable="true">'
              b'<Dimension Name="CenterCutDiameter">&lt;MOD-DIAM&gt;')
    ending = b"</Dimension></Sketch>"
    require(data.count(anchor + old + ending) == 1, "Expected the face-sketch's driving diameter in the native index")
    modified = data.replace(anchor + old + ending, anchor + new + ending, 1)
    xml = fromstring(modified[modified.index(b"<?xml"):])
    cut = xml.find("./Extrusion[@Name='Cut-Extrude1']")
    sketch = xml.find("./Sketch[@Name='Sketch2']")
    require(cut is not None and sketch is not None and cut.get("id") == "115"
            and cut.get("DissectableChildren") == sketch.get("id") == "108"
            and sketch.find("./Dimension[@Name='CenterCutDiameter']").text.encode("ascii") == b"<MOD-DIAM>" + new,
            "The modified diameter must still belong to the face sketch consumed by the cut")
    return modified


def partition_diameter(xt, data, layout, radius):
    graph, size, delta = INSPECT["frame_data"](xt, data)
    require(len(graph.nodes) == 1358 and size == 48070 and delta == layout.delta_size
            and sum(node.kind == 14 for node in graph.nodes.values()) == 42,
            "Expected the measured 42-face native cut solid")
    before = layout.diameter / 2
    for trim_id, circle_id, z in PLANAR_RIMS:
        trim, circle = graph.nodes[trim_id], graph.nodes[circle_id]
        require(trim.kind == 133 and circle.kind == 31 and graph.value(trim, "basis_curve").target == circle_id
                and graph.value(trim, "parm_1") == 0 and graph.value(trim, "parm_2") == tau,
                f"Expected complete circular trim {trim_id} referencing center-cut circle {circle_id}")
        require(graph.value(circle, "centre") == [0.0, 0.0, z]
                and graph.value(circle, "normal") == [0.0, 0.0, 1.0]
                and graph.value(circle, "x_axis") == [1.0, 0.0, 0.0]
                and INSPECT["near"](graph.value(circle, "radius"), before),
                f"Unexpected center-cut circle at Z{z}")
        for field in ("point_1", "point_2"):
            x, y, trim_z = graph.value(trim, field)
            require(INSPECT["near"](x, before) and y == 0 and trim_z == z,
                    f"Unexpected center-cut seam at trim {trim_id}/{field}")
            graph.set_value(trim, field, [radius, 0.0, z])
        graph.set_value(circle, "radius", radius)

    wall = graph.nodes[BORE_CYLINDER]
    require(wall.kind == 51 and graph.value(wall, "pvec") == [0.0, 0.0, 0.0]
            and graph.value(wall, "axis") == [0.0, 0.0, 1.0] and graph.value(wall, "x_axis") == [1.0, 0.0, 0.0]
            and INSPECT["near"](graph.value(wall, "radius"), before), "Expected the original centered bore wall")
    graph.set_value(wall, "radius", radius)
    raw = graph.encode(xt)
    require(GRAPH["decode"](xt, raw).nodes == graph.nodes, "The typed Parasolid result did not round-trip")
    packed = compress(raw, 9)
    return pack("<I", len(packed) + 32) + GRAPH["ZLB_GUID"] + pack("<II", len(raw), len(packed)) + packed + bytes(8)


def write(source, output, schema, diameter_mm):
    source, output = Path(source), Path(output)
    diameter = diameter_mm / 1000
    require(isfinite(diameter) and 0 < diameter / 2 < .0275, "Use a bore diameter above 0 and below the 55 mm center boss")
    require(source.resolve() != output.resolve() and output.suffix.casefold() == ".sldprt" and not output.exists(),
            "Choose a new SLDPRT destination")
    archive = ARCHIVE["read_archive"](source)
    layout = SOURCES.get(sha256(archive.data).hexdigest())
    require(layout is not None, "Expected a measured native face-attached center-cut source")
    require(not INSPECT["near"](diameter, layout.diameter), "Choose a bore diameter different from the source")
    streams = {name: archive.streams[name].expanded for name in PART_STREAMS}
    preserve_bounds(streams[CONFIG], streams[HEADER], layout)
    streams[HISTORY] = history_diameter(streams[HISTORY], layout, diameter)
    streams[KEYWORDS] = keywords_diameter(streams[KEYWORDS], layout.diameter, diameter)
    streams[PARTITION] = partition_diameter(GRAPH["load_xt"](schema), streams[PARTITION], layout, diameter / 2)
    native = CONTAINER["build"](streams)
    parsed = ARCHIVE["parse_archive"](native)
    require({name: entry.expanded for name, entry in parsed.streams.items()} == streams,
            "The compact archive failed exact readback")
    require(source.read_bytes() == archive.data, "The original native part changed during the operation")
    with output.open("xb") as stream:
        stream.write(native)
    print(f"{output.name}: center bore Ø{diameter_mm:g} mm, 3 RF diameter fields, 3 trim radii and scaled sketch seam, "
          f"7 primary BRep fields, SHA-256 {sha256(native).hexdigest()}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("source", "output", "schema"):
        parser.add_argument(name, type=Path)
    parser.add_argument("diameter_mm", type=float)
    write(**vars(parser.parse_args()))
