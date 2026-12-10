"""Edit only the third boss's depth in the qualified three-boss native layout."""

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isfinite, ulp
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from zlib import compress


HERE = Path(__file__).resolve().parent
WORK = HERE.parents[3]
INSPECT = run_path(str(HERE / "inspect_depth_transition.py"))
ARCHIVE, GRAPH = INSPECT["ARCHIVE"], INSPECT["GRAPH"]
CONFIG, HEADER, HISTORY, PARTITION = (INSPECT[key] for key in ("CONFIG", "HEADER", "HISTORY", "PARTITION"))
KEYWORDS = "swXmlContents/KeyWords"
CONTAINER = run_path(str(WORK / "source-less-native-structure/native-container.py"))


@dataclass(frozen=True)
class SourceLayout:
    depth: float
    history_size: int
    boss_name_offset: int
    header_size: int
    retained_unit_hint: float | None = None
    step_depth: float = .0075
    config_shift: int = 0


SOURCES = {
    "a0626deaf171a2c5437eaf0cbd565e89a610ef89c4e875959d976eee4cf0e6f9": SourceLayout(
        .035, 53077, 48772, 3405
    ),
    "affde3a6acdaa138e57abfdd5e76c2a96691e777ecd2f7921095685fe91437d0": SourceLayout(
        .0315, 53077, 48772, 3437
    ),
    "2614843bd393a71aec2df1fada85ff77c1e322bfbb98d194edfa1ee779adaada": SourceLayout(
        .034625, 44357, 40652, 3385, retained_unit_hint=1.97
    ),
    "24eb0e5de76a8e7d187ecfef83919c677604dd0b433bc9e24599a1c7c7c036c2": SourceLayout(
        .065, 53077, 48772, 3405, step_depth=.013
    ),
    "e84a0a9811d7142e8f0ce86f0ced5035c830f7fd3f59dcc8a76d471cb8c4d3f6": SourceLayout(
        .06275, 53077, 48772, 3437, step_depth=.013
    ),
    "b9956c153728f45ff3c655379ba08574c86baa386d8987d1fba8658180bbc159": SourceLayout(
        .06625, 44389, 40684, 3417, retained_unit_hint=1.97, step_depth=.013, config_shift=16
    ),
}
DEPTH_FIELDS = ((51926, 1), (51997, 1), (52323, -1), (52347, -1), (52485, 1), (52509, 1))
BORE_SHOULDERS = (258, 268, 278, 287)
CENTER_GEOMETRY = (
    (53, 31, "centre", (0, 0)),
    (297, 50, "pvec", (0, 0)),
    (292, 51, "pvec", (0, 0)),
    (6, 133, "point_1", (.0275, 0)),
    (6, 133, "point_2", (.0275, 0)),
)
PART_STREAMS = (
    "Contents/CMgr", "Contents/CnfgObjs", CONFIG, HEADER, PARTITION, HISTORY,
    "Contents/Definition", "Contents/eModelLic", "_MO_VERSION_17000/Biography",
    "_MO_VERSION_17000/History", "swXmlContents/Features", KEYWORDS,
)


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def guard_value(data, offset, expected):
    observed, = unpack_from("<d", data, offset)
    require(abs(observed - expected) <= ulp(expected), f"Unexpected native value at {offset}")


def history_depth(payload, layout, after):
    name = "Boss-Extrude3".encode("utf-16-le")
    at = layout.boss_name_offset
    require(len(payload) == layout.history_size and payload[at - 4:at] == b"\xff\xfe\xff\x0d"
            and payload.find(name) == at and payload.count(name) == 1,
            "Unexpected measured third boss history")
    written = bytearray(payload)
    for reference, sign in DEPTH_FIELDS:
        offset = reference + layout.history_size - 53077
        require(offset > at + len(name), "Third boss depth lies outside the measured record")
        guard_value(written, offset, layout.depth * sign)
        pack_into("<d", written, offset, after * sign)
    return bytes(written)


def bbox(depth):
    return (0, 0, depth / 2, .088, .038, depth, -.088, -.038, 0, hypot(.088, .038, depth / 2))


def retarget_bounds(data, start, before, after):
    require(start >= 0, "Expected a complete native bounding box")
    for field, value in enumerate(bbox(before)):
        guard_value(data, start + 8 * field, value)
    for field, value in ((2, after / 2), (5, after), (9, bbox(after)[9])):
        pack_into("<d", data, start + 8 * field, value)


def inch_cents(depth):
    return round(depth / .0254 * 100)


def configuration_depth(payload, layout, after):
    field = b"moLengthUserUnits_c"
    shift = layout.config_shift
    require(len(payload) == 25232 + shift and payload.count(field) == 1 and
            payload.index(field) + len(field) == 848 + shift,
            "Expected the qualified Config-0 unit table")
    data = bytearray(payload)
    retarget_bounds(data, 2448 + shift, layout.depth, after)
    hint = 896 + shift
    if layout.retained_unit_hint is None:
        guard_value(data, hint, inch_cents(layout.depth) * .01)
        pack_into("<d", data, hint, inch_cents(after) * .01)
    else:
        # The later SOLIDWORKS return retains an unrelated 1.97 display hint.
        guard_value(data, hint, layout.retained_unit_hint)
    return bytes(data)


def header_depth(payload, layout, after):
    require(len(payload) == layout.header_size, "Expected the measured ModelHeader history size")
    data = bytearray(payload)
    retarget_bounds(data, len(data) - 160, layout.depth, after)
    return bytes(data)


def keywords_depth(payload, before, after):
    old = f"{inch_cents(before) / 100:.2f}".encode("ascii")
    new = f"{inch_cents(after) / 100:.2f}".encode("ascii")
    anchor = b'Name="Boss-Extrude3" Dissectable="true" DissectableRoot="true"><Dimension Name="D1">'
    expected = anchor + old + b"</Dimension></Extrusion>"
    require(payload.count(expected) == 1, "Expected the qualified Boss-Extrude3 dimension index")
    changed = payload.replace(expected, anchor + new + b"</Dimension></Extrusion>", 1)
    xml = fromstring(changed[changed.index(b"<?xml"):])
    boss = xml.find("./Extrusion[@Name='Boss-Extrude3']")
    require(boss is not None and boss.get("id") == "72"
            and boss.find("./Dimension[@Name='D1']").text.encode("ascii") == new,
            "The updated dimension no longer belongs to Boss-Extrude3")
    return changed


def partition_depth(xt, payload, layout, after):
    graph, _, delta = INSPECT["frame_data"](xt, payload)
    require(len(graph.nodes) == 554 and sum(node.kind == 14 for node in graph.nodes.values()) == 20 and delta,
            "Expected the measured 20-face three-boss native source body")
    for key in BORE_SHOULDERS:
        node = graph.nodes[key]
        require(node.kind == 50 and abs(graph.value(node, "pvec")[2] - layout.step_depth) <= ulp(layout.step_depth),
                f"The measured stepped bore shoulder changed at node {key}")
    for key, kind, field, point in CENTER_GEOMETRY:
        node = graph.nodes[key]
        require(node.kind == kind, f"The center geometry node type changed at {key}")
        observed = graph.value(node, field)
        require(tuple(observed[:2]) == point and abs(observed[2] - layout.depth) <= ulp(layout.depth),
                f"The center elevation changed at node {key}/{field}")
        if kind in (31, 51):
            require(graph.value(node, "radius") == .0275, f"The center radius changed at node {key}")
        graph.set_value(node, field, [*point, after])
    raw = graph.encode(xt)
    decoded = GRAPH["decode"](xt, raw)
    require(decoded.nodes == graph.nodes, "The patch did not round-trip through the typed Parasolid reader")
    packed = compress(raw, 9)
    return (pack("<I", len(packed) + 32) + GRAPH["ZLB_GUID"]
            + pack("<II", len(raw), len(packed)) + packed + bytes(8))


def write(source, output, schema, depth_mm):
    source, output = Path(source), Path(output)
    require(isfinite(depth_mm) and depth_mm > 15, "Center Pad depth must extend above the 15 mm base")
    require(source.resolve() != output.resolve() and output.suffix.casefold() == ".sldprt" and not output.exists(),
            "Choose a new SLDPRT output")
    archive = ARCHIVE["read_archive"](source)
    layout = SOURCES.get(sha256(archive.data).hexdigest())
    require(layout is not None, "Expected a measured native three-boss source")
    after = depth_mm / 1000
    streams = {name: archive.streams[name].expanded for name in PART_STREAMS}
    streams[HISTORY] = history_depth(streams[HISTORY], layout, after)
    streams[CONFIG] = configuration_depth(streams[CONFIG], layout, after)
    streams[HEADER] = header_depth(streams[HEADER], layout, after)
    streams[KEYWORDS] = keywords_depth(streams[KEYWORDS], layout.depth, after)
    streams[PARTITION] = partition_depth(GRAPH["load_xt"](schema), streams[PARTITION], layout, after)
    native = CONTAINER["build"](streams)
    parsed = ARCHIVE["parse_archive"](native)
    require({name: entry.expanded for name, entry in parsed.streams.items()} == streams,
            "The compact archive failed exact readback")
    require(source.read_bytes() == archive.data, "The original native part changed during the operation")
    with output.open("xb") as file:
        file.write(native)
    print(f"{output.name}: center depth {depth_mm:g} mm, six RF fields, five primary BRep elevations, "
          f"updated bounds, SHA-256 {sha256(native).hexdigest()}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("source", "output", "schema"):
        parser.add_argument(name, type=Path)
    parser.add_argument("depth_mm", type=float)
    write(**vars(parser.parse_args()))
