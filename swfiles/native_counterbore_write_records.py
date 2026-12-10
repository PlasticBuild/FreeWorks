# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit only the counterbore diameter of the measured 40 x 28 x 12 native control."""

from hashlib import sha256
from math import isfinite
from pathlib import Path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from zlib import compress, decompressobj


from .native_configured_cut_records import tools


SOURCE_SHA256 = "f4b84da68cae296137c43710aa5ced8a552b6710583f4e891480a88b79b08f26"
SOURCE_LAYOUTS = {
    SOURCE_SHA256: (11.0, 0),
    "c122db5bc57229f0b96693185db56bca7385b847690f6fb109a7f752e12b6dd4": (12.125, 23),
}
HISTORY = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"
KEYWORDS = "swXmlContents/KeyWords"
REPLACEMENTS = (HISTORY, PARTITION, KEYWORDS)

THROUGH_MM = 6.6
COUNTERBORE_MM = 11.0
COUNTERBORE_DEPTH_MM = 5.5
PLATE = (40.0, 28.0, 12.0)
AXIS = (18.0, 11.0)
THROUGH = THROUGH_MM / 1000
COUNTERBORE = COUNTERBORE_MM / 1000
DEPTH = COUNTERBORE_DEPTH_MM / 1000
SHOULDER = PLATE[2] / 1000 - DEPTH
CENTRE = (AXIS[0] / 1000, AXIS[1] / 1000)
RF_DIAMETER = (38061, 45006, 45030)
RF_RADIUS = {21651: 1, 21813: 1, 43315: 1, 44788: -1, 44812: -1,
             44836: 1, 44860: 1, 46241: 1, 46289: 1}
RECESS_EDGE_POINT_FIELDS = ("point_1", "point_2")


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def near(actual, expected):
    return isfinite(actual) and abs(actual - expected) <= 2e-14


def stored_near(actual, expected):
    return isfinite(actual) and abs(actual - expected) <= 2e-14


def vector_near(actual, expected):
    return len(actual) == len(expected) and all(
        near(value, wanted) for value, wanted in zip(actual, expected, strict=True)
    )


def validate_diameter(diameter_mm):
    require(isfinite(diameter_mm), "Counterbore diameter must be finite")
    radius = diameter_mm / 2
    edge_distance = min(
        AXIS[0], PLATE[0] - AXIS[0], AXIS[1], PLATE[1] - AXIS[1]
    )
    require(
        diameter_mm > THROUGH_MM and radius < edge_distance,
        "Counterbore must be larger than the through hole and strictly clear every plate edge",
    )


def history_diameter(data, before_m, diameter_m, displacement):
    require(len(data) == 49076 + displacement, "Unexpected ResolvedFeatures size")
    require(data.count(b"moHoleWzd_c") == 1, "Expected one native Hole Wizard object")
    for name in ("Sketch1", "Boss-Extrude1", "Sketch2", "Counterbore1", "3DSketch1", "Sketch3"):
        require(name.encode("utf-16-le") in data, f"Missing native feature {name}")
    changed = bytearray(data)
    fields = [(offset + displacement, before_m, diameter_m) for offset in RF_DIAMETER]
    fields += [(offset + displacement, sign * before_m / 2, sign * diameter_m / 2)
               for offset, sign in RF_RADIUS.items()]
    for offset, old, new in fields:
        require(near(unpack_from("<d", data, offset)[0], old), f"Unmeasured counterbore value at {offset}")
        pack_into("<d", changed, offset, new)
    return bytes(changed)


def _display_quantum(text, scale):
    lower = text.strip().lower()
    if "e" in lower:
        mantissa, exponent = lower.split("e")
        places = len(mantissa.partition(".")[2])
        return 10.0 ** (int(exponent) - places) * scale
    if "." in lower:
        places = len(lower.partition(".")[2])
        return 10.0 ** -places * scale
    return scale


def keywords_diameter(data, before_m, diameter_m):
    offset = data.index(b"<?xml")
    tree = fromstring(data[offset:])
    wizard = tree.find("./HoleWizard[@Name='Counterbore1']")
    profile = tree.find("./Sketch[@Name='Sketch3']")
    require(wizard is not None and profile is not None and wizard.get("id") == "39"
            and profile.get("id") == "36" and wizard.get("DissectableChildren") == "36",
            "Unexpected native keywords feature ownership")
    row, = [item for item in profile.findall("./Dimension") if item.get("Name") == "C'Bore Dia."]
    old_text = keyword_previous_text(row.text,before_m,"<MOD-DIAM>")
    anchor = b'<Dimension Name="C\'Bore Dia.">&lt;MOD-DIAM&gt;'
    before = anchor + old_text.encode("ascii") + b"</Dimension>"
    require(data.count(before) == 1 and data.index(b'Name="Sketch3"') < data.index(before),
            "Expected the native Sketch3 measurement row")
    new_text = f"{diameter_m / .0254:.2f}"
    changed = data.replace(before, anchor + new_text.encode("ascii") + b"</Dimension>", 1)
    updated = fromstring(changed[changed.index(b"<?xml"):])
    row, = [item for item in updated.find("./Sketch[@Name='Sketch3']").findall("Dimension")
            if item.get("Name") == "C'Bore Dia."]
    require(row.text == "<MOD-DIAM>" + new_text, "Native displayed diameter failed readback")
    return changed


def keyword_previous_text(text,metres,prefix=""):
    decimal = f"{metres / .0254:.2f}"
    compact = decimal.rstrip("0").rstrip(".")
    require(text in (prefix+decimal,prefix+compact), "Unexpected native counterbore dimension display")
    return text[len(prefix):]


def partition_graph(xt, payload):
    _, graph_codec = tools()
    require(len(payload) >= 36, "No complete active partition frame")
    frame, = unpack_from("<I", payload)
    length, packed_size = unpack_from("<II", payload, 20)
    require(
        payload[4:20] == graph_codec["ZLB_GUID"]
        and frame == 32 + packed_size
        and frame + 4 <= len(payload)
        and payload[28 + packed_size:frame + 4] == bytes(8),
        "Inconsistent active partition framing",
    )
    tail = payload[frame + 4:]
    require(not tail or (len(tail) >= 20 and tail[4:20] == graph_codec["ZLB_GUID"]),
            "Unrecognized partition delta framing")
    codec = decompressobj()
    expanded = codec.decompress(payload[28:28 + packed_size], length + 1)
    require(
        codec.eof and not codec.unused_data and not codec.unconsumed_tail
        and len(expanded) == length,
        "Partition frame length or DEFLATE readback failed",
    )
    graph = graph_codec["decode"](xt, expanded)
    require(graph.encode(xt) == expanded, "Source Parasolid graph is not byte-stable")
    independent = xt.parse(expanded, binary=True)
    require(list(independent.nodes) == list(graph.nodes), "Independent Parasolid reader disagrees on node identities")
    return graph, expanded, tail


def guard_counterbore_graph(graph, expanded, counterbore_m=COUNTERBORE, *, through_m=THROUGH):
    require(len(expanded) == 10689 and len(graph.nodes) == 289, "Unexpected primary Parasolid size or node count")
    kinds = {}
    for kind in (12, 13, 14, 31, 50, 51):
        kinds[kind] = [node for node in graph.nodes.values() if node.kind == kind]
    require(
        tuple(len(kinds[kind]) for kind in (12, 13, 14, 31, 50, 51)) == (1, 2, 9, 4, 7, 2),
        "Expected the measured nine-face counterbore topology",
    )
    cylinders = {node.identity.target: node for node in kinds[51]}
    circles = {node.identity.target: node for node in kinds[31]}
    require(set(cylinders) == {167, 170}, "Counterbore cylinder identities changed")
    require(set(circles) == {51, 128, 141, 131}, "Counterbore circle identities changed")
    for key, radius in ((167, counterbore_m / 2), (170, through_m / 2)):
        node = cylinders[key]
        require(
            vector_near(graph.value(node, "pvec"), (*CENTRE, PLATE[2] / 1000))
            and vector_near(graph.value(node, "axis"), (0.0, 0.0, 1.0))
            and near(graph.value(node, "radius"), radius),
            f"Unexpected native cylinder role at node {key}",
        )
    expected_circles = {
        128: (through_m / 2, 0.0),
        131: (through_m / 2, SHOULDER),
        51: (counterbore_m / 2, SHOULDER),
        141: (counterbore_m / 2, PLATE[2] / 1000),
    }
    for key, (radius, height) in expected_circles.items():
        node = circles[key]
        require(
            vector_near(graph.value(node, "centre"), (*CENTRE, height))
            and vector_near(graph.value(node, "normal"), (0.0, 0.0, 1.0))
            and near(graph.value(node, "radius"), radius),
            f"Unexpected native circle role at node {key}",
        )
    expected_edge_points = ((6, counterbore_m / 2, SHOULDER), (140, counterbore_m / 2, PLATE[2] / 1000),
                            (50, through_m / 2, SHOULDER), (126, through_m / 2, 0.0))
    for key, radius, height in expected_edge_points:
        node = graph.nodes[key]
        point = (CENTRE[0] + radius, CENTRE[1], height)
        require(
            node.kind == 133 and all(
                vector_near(graph.value(node, field), point) for field in RECESS_EDGE_POINT_FIELDS
            ),
            f"Unexpected profile edge endpoint at node {key}",
        )
    horizontal = []
    vertical = []
    for node in kinds[50]:
        normal = graph.value(node, "normal")
        point = graph.value(node, "pvec")
        if abs(normal[2]) > 1 - 1e-12:
            horizontal.append(point)
        elif abs(normal[2]) < 1e-12:
            vertical.append((normal, point))
        else:
            raise ValueError("Unexpected non-axial plate plane")
    require(len(horizontal) == 3 and len(vertical) == 4, "Unexpected plate plane inventory")
    heights = sorted(point[2] for point in horizontal)
    require(
        all(near(value, expected) for value, expected in zip(heights, (0.0, SHOULDER, PLATE[2] / 1000), strict=True)),
        "Unexpected top, bottom, or shoulder elevation",
    )
    roles = set()
    for normal, point in vertical:
        axis = 0 if abs(normal[0]) > 1 - 1e-12 else 1
        coordinate = point[axis]
        if abs(coordinate) <= 1e-15:
            side = 0
        elif abs(coordinate - PLATE[axis] / 1000) <= 1e-15:
            side = 1
        else:
            raise ValueError("Unexpected outer plate plane coordinate")
        other = point[1 - axis]
        require(
            -1e-15 <= other <= PLATE[1 - axis] / 1000 + 1e-15
            and -1e-15 <= point[2] <= PLATE[2] / 1000 + 1e-15,
            "Outer plate plane lies outside the measured bounds",
        )
        roles.add((axis, side))
    require(roles == {(0, 0), (0, 1), (1, 0), (1, 1)}, "Outer plate bounds changed")


def edit_graph(graph, diameter_m):
    radius = diameter_m / 2
    for key in (51, 141, 167):
        graph.set_value(graph.nodes[key], "radius", radius)
    for key in (6, 140):
        endpoint = graph.nodes[key]
        for field in RECESS_EDGE_POINT_FIELDS:
            _, y, z = graph.value(endpoint, field)
            graph.set_value(endpoint, field, [CENTRE[0] + radius, y, z])


def graph_differences(before, after):
    changes = []
    require(list(before.nodes) == list(after.nodes), "Parasolid node roster changed")
    for key, node in before.nodes.items():
        other = after.nodes[key]
        require(node.kind == other.kind and node.length == other.length, f"Node {key} changed kind or length")
        fields = before.schemas[node.kind].fields
        require(fields == after.schemas[node.kind].fields, f"Node {key} changed schema")
        for (name, _, _, _), old, new in zip(fields, node.values, other.values, strict=True):
            if old != new:
                changes.append((key, name, old, new))
    return changes


def encode_partition(xt, graph, expanded, tail):
    _, graph_codec = tools()
    raw = graph.encode(xt)
    require(len(raw) == len(expanded), "Counterbore diameter edit changed the Parasolid byte length")
    decoded = graph_codec["decode"](xt, raw)
    require(decoded.nodes == graph.nodes, "Edited Parasolid graph did not round-trip")
    independent = xt.parse(raw, binary=True)
    require(list(independent.nodes) == list(graph.nodes), "Independent reader rejected the edited Parasolid graph")
    packed = compress(raw, 9)
    frame = (
        pack("<I", len(packed) + 32)
        + graph_codec["ZLB_GUID"]
        + pack("<II", len(raw), len(packed))
        + packed
        + bytes(8)
    )
    return frame + tail, raw


def build(archive, xt, diameter_mm):
    archive_codec, graph_codec = tools()
    layout = SOURCE_LAYOUTS.get(sha256(archive.data).hexdigest())
    require(layout is not None, "Expected a measured 40 x 28 x 12 counterbore resave")
    old_mm, displacement = layout
    before_m = old_mm / 1000
    validate_diameter(diameter_mm)
    if near(diameter_mm / 1000, before_m):
        return archive.data
    require(all(name in archive.streams for name in REPLACEMENTS), "The native source is missing a required stream")
    diameter_m = diameter_mm / 1000
    history = history_diameter(archive.streams[HISTORY].expanded, before_m, diameter_m, displacement)
    keywords = keywords_diameter(archive.streams[KEYWORDS].expanded, before_m, diameter_m)
    graph, expanded, tail = partition_graph(xt, archive.streams[PARTITION].expanded)
    guard_counterbore_graph(graph, expanded, before_m)
    edited = graph_codec["decode"](xt, expanded)
    edit_graph(edited, diameter_m)
    changes = graph_differences(graph, edited)
    require(
        sorted((key, name) for key, name, _, _ in changes) == [
            (6, "point_1"), (6, "point_2"), (51, "radius"),
            (140, "point_1"), (140, "point_2"), (141, "radius"), (167, "radius")
        ],
        "Unexpected difference in the counterbore circles, cylinder, or precise edge endpoints",
    )
    partition, raw = encode_partition(xt, edited, expanded, tail)
    output_graph, output_expanded, output_tail = partition_graph(xt, partition)
    guard_counterbore_graph(output_graph, output_expanded, diameter_m)
    require(output_tail == tail and output_expanded == raw, "Edited partition did not read back exactly")
    for key in (51, 141, 167):
        require(near(output_graph.value(output_graph.nodes[key], "radius"), diameter_m / 2),
                f"Edited counterbore radius failed at node {key}")
    replacements = {
        HISTORY: history,
        KEYWORDS: keywords,
        PARTITION: partition,
    }
    native = archive_codec["rewrite_archive"](archive, replacements, relocate=True)
    parsed = archive_codec["parse_archive"](native)
    require(parsed.streams.keys() == archive.streams.keys(), "Archive stream inventory changed")
    for name, stream in parsed.streams.items():
        expected = replacements.get(name, archive.streams[name].expanded)
        require(stream.expanded == expected, f"Archive readback failed for {name}")
    for name in archive.streams.keys() - set(REPLACEMENTS):
        require(parsed.streams[name].expanded == archive.streams[name].expanded,
                f"Unrelated native stream changed: {name}")
    return native


def write(archive, target, xt, diameter_mm):
    payload = build(archive, xt, diameter_mm)
    with Path(target).open("xb") as destination:
        destination.write(payload)
