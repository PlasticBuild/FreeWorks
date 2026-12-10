# SPDX-License-Identifier: LGPL-2.1-or-later
"""Source-preserving fixed-slot writer for the measured 15000 R10 cylinder."""

from hashlib import sha256
import math
from pathlib import Path
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring

import swfiles

from . import native_cylinder_2022_parasolid as ps
from .sw2fc import xt as XT


TRIAL = next(Path(root) / "native_trial" for root in swfiles.__path__
             if (Path(root) / "native_trial/standalone-feature-writer.py").is_file())
ARCHIVE = run_path(str(TRIAL / "standalone-feature-writer.py"))
FEATURES = "swXmlContents/Features"
KEYWORDS = "swXmlContents/KeyWords"
HISTORY = "Contents/Config-0-ResolvedFeatures"
PARTITION = "Contents/Config-0-Partition"
CONFIG = "Contents/Config-0"
LIGHTWEIGHT = CONFIG + "-LWDATA"
MODEL_HEADER = CONFIG + "-ModelHeader"
DISPLAY = "Contents/DisplayLists"
VERSION_TAG = b"\xff\xff\x01\x00\x12\x00moVersionHistory_c"
VERSION = "_MO_VERSION_15000/History"
NAME_MARKER = b"\x04\x80\xff\xfe\xff"
VALUE_ONLY_HEADER = bytes.fromhex(
    "00 00 00 00 00 00 00 40 ff ff ff ff 00 00 00 00 ff fe ff 00 00 00"
)
DEPTH_OFFSETS = (11580, 11651, 12139, 12163)
BOUNDS_STREAMS = {
    CONFIG: 1,
    LIGHTWEIGHT: 1,
    MODEL_HEADER: 1,
    "Header2": 1,
    DISPLAY: 3,
}
EXPECTED_CHANGED_STREAMS = {
    HISTORY, PARTITION, KEYWORDS, CONFIG, LIGHTWEIGHT, MODEL_HEADER, "Header2", DISPLAY,
}
NS = "{http://www.solidworks.com/sw2003/schema}"
KEYWORD_ROW = re.compile(
    rb'(<Extrusion id="33" Name="Boss-Extrude1" Type="Boss-Extrude">'
    rb'<Dimension Name="D1">)([0-9.]+)(</Dimension>)'
)


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def near(actual, expected):
    return math.isclose(actual, expected, abs_tol=1e-12, rel_tol=0)


def stream_data(archive):
    return {name: stream.expanded for name, stream in archive.streams.items()}


def read_release_history(archive):
    streams = archive.streams
    require(FEATURES in streams, "Missing native Features XML")
    xml = fromstring(streams[FEATURES].expanded.rstrip(b"\x00"))
    require(xml.tag == NS + "swSolidWorks", "Unexpected Features XML root")
    release = int(xml.attrib["swVersion"])
    prefixes = sorted({int(match.group(1)) for name in streams
                       if (match := re.match(r"_MO_VERSION_(\d+)/", name))})
    history = {name: item.expanded for name, item in streams.items()
               if name.startswith("_MO_VERSION_") and name.endswith("/History")}
    records = {}
    for name, payload in history.items():
        require(payload.startswith(VERSION_TAG) and len(payload) >= 46
                and payload[38:42] == b"\xff\xfe\xff\x00",
                f"Unmeasured native version record in {name}")
        count = unpack_from("<I", payload, 24)[0]
        require(1 <= count <= 32 and len(payload) == 101 + 28 * (count - 1),
                f"Unmeasured native history count or length in {name}")
        offsets = [42, *(93 + 28 * index for index in range(count - 1))]
        require(all(payload[offset - 4:offset] == b"\xff\xfe\xff\x00" for offset in offsets),
                f"Unmeasured release-row framing in {name}")
        releases = [unpack_from("<I", payload, offset)[0] for offset in offsets]
        records[name] = {
            "record_count": count,
            "first_release_id": releases[0],
            "last_release_id": releases[-1],
            "release_ids": releases,
            "size": len(payload),
        }
    current = records.get(f"_MO_VERSION_{release}/History")
    require(current is not None and current["last_release_id"] == release,
            "Current Features XML release does not resolve to native History")
    require(release == 15000 and prefixes == [15000],
            f"Expected actual release 15000 with only 15000 stream generations, read {release}/{prefixes}")
    require(records.keys() == {VERSION}
            and records[VERSION]["release_ids"] in ([17000, 15000], [17000, 15000, 17000, 15000]),
            "Expected one of the measured ordered 2022-format version histories")
    envelope = unpack_from(">I", archive.data, 4)[0]
    require(envelope == 4, "Unexpected outer archive envelope generation")
    return {
        "release_id": release,
        "stream_generations": prefixes,
        "history": records,
        "outer_envelope": envelope,
    }


def _name_records(payload):
    records = []
    cursor = 0
    while True:
        offset = payload.find(NAME_MARKER, cursor)
        if offset < 0:
            return records
        cursor = offset + 1
        units = payload[offset + 5]
        if not 1 <= units <= 128:
            continue
        end = offset + 6 + units * 2
        if end > len(payload):
            continue
        try:
            value = payload[offset + 6:end].decode("utf-16-le", "strict")
        except UnicodeDecodeError:
            continue
        object_id = unpack_from("<I", payload, end + 8)[0]
        records.append({"offset": offset, "end": end, "value": value, "object_id": object_id})


def history_fields(payload):
    names = _name_records(payload)
    features = {}
    for identity, label in ((26, "Sketch1"), (33, "Boss-Extrude1")):
        matches = [row for row in names if row["object_id"] == identity and row["value"] == label]
        require(len(matches) == 1, f"Invalid native {label} name record")
        features[identity] = label
    sketch = next(row for row in names if row["object_id"] == 26 and row["value"] == "Sketch1")
    boss = next(row for row in names if row["object_id"] == 33 and row["value"] == "Boss-Extrude1")
    require(sketch["offset"] == 5847 and boss["offset"] == 9408 and sketch["offset"] < boss["offset"],
            "Unexpected ordered Sketch/Pad native name offsets")
    scalars = []
    for row in names:
        if row["value"] != "D1" or payload[row["end"]:row["end"] + len(VALUE_ONLY_HEADER)] != VALUE_ONLY_HEADER:
            continue
        value_offset = row["end"] + len(VALUE_ONLY_HEADER)
        if value_offset + 19 > len(payload):
            continue
        value = unpack_from("<d", payload, value_offset)[0]
        if not math.isfinite(value):
            continue
        scalars.append({
            "object_id": unpack_from("<I", payload, value_offset + 11)[0],
            "name_offset": row["offset"],
            "value_offset": value_offset,
            "value_m": value,
        })
    require([(row["object_id"], row["name_offset"], row["value_offset"]) for row in scalars]
            == [(27, 7004, 7036), (28, 11548, 11580)],
            "Unexpected scalar ownership or ordered D1 records")
    require(scalars[0]["value_m"] == 0.01, "Unexpected Sketch1 driving radius")
    depth = scalars[1]["value_m"]
    require(math.isfinite(depth) and 0.010 <= depth <= 0.025, "Unqualified native cylinder depth")
    require(len(payload) == 12746, "Unexpected 15000 ResolvedFeatures length")
    require(all(unpack_from("<d", payload, offset)[0] == depth for offset in DEPTH_OFFSETS),
            "Unexpected ResolvedFeatures depth carrier inventory")
    return {"features": features, "scalars": scalars, "depth_offsets": DEPTH_OFFSETS}


def retarget_history(payload, before, after):
    fields = history_fields(payload)
    require(fields["scalars"][1]["value_m"] == before, "Unexpected source driving depth")
    result = bytearray(payload)
    for offset in DEPTH_OFFSETS:
        require(unpack_from("<d", payload, offset)[0] == before,
                f"Unexpected depth carrier at native byte {offset}")
        pack_into("<d", result, offset, after)
    return bytes(result)


def bounds_vector(depth):
    return (0.0, 0.0, depth / 2, 0.01, 0.01, depth,
            -0.01, -0.01, 0.0, math.hypot(0.01, 0.01, depth / 2))


def bounds_offsets(payload, depth):
    signature = pack("<10d", *bounds_vector(depth))
    offsets = []
    cursor = 0
    while True:
        offset = payload.find(signature, cursor)
        if offset < 0:
            return offsets
        offsets.append(offset)
        cursor = offset + 1


def _write_bounds(result, offset, depth):
    values = bounds_vector(depth)
    for index in (2, 5, 9):
        pack_into("<d", result, offset + index * 8, values[index])


def retarget_bounds(payload, before, after, expected_count):
    offsets = bounds_offsets(payload, before)
    require(len(offsets) == expected_count, "Unexpected native bounds record inventory")
    result = bytearray(payload)
    for offset in offsets:
        _write_bounds(result, offset, after)
    require(bounds_offsets(bytes(result), after) == offsets, "Bounds rewrite changed record locations")
    return bytes(result)


def _exact_word_offsets(payload, value, format_code):
    signature = pack(format_code, value)
    offsets = []
    cursor = 0
    while True:
        offset = payload.find(signature, cursor)
        if offset < 0:
            return offsets
        offsets.append(offset)
        cursor = offset + 1


def retarget_display(payload, before, after):
    doubles = _exact_word_offsets(payload, before, "<d")
    floats = _exact_word_offsets(payload, before, "<f")
    require(len(doubles) == 7 and len(floats) == 137,
            "Unexpected DisplayLists depth carrier inventory")
    require(len(bounds_offsets(payload, before)) == 3, "Unexpected DisplayLists bounds inventory")
    if before == after:
        return payload
    result = bytearray(payload)
    for offset in bounds_offsets(payload, before):
        _write_bounds(result, offset, after)
    for offset in doubles:
        pack_into("<d", result, offset, after)
    for offset in floats:
        pack_into("<f", result, offset, after)
    require(len(_exact_word_offsets(bytes(result), before, "<d")) == 0
            and len(_exact_word_offsets(bytes(result), before, "<f")) == 0
            and len(_exact_word_offsets(bytes(result), after, "<d")) == 7
            and len(_exact_word_offsets(bytes(result), after, "<f")) == 137,
            "DisplayLists depth rewrite did not retain exact carrier counts")
    return bytes(result)


def retarget_keywords(payload, before, after):
    require(payload.startswith(b"\x86<?xml"), "Unexpected Keywords stream framing")
    matches = list(KEYWORD_ROW.finditer(payload))
    require(len(matches) == 1, "Expected one owned Boss-Extrude1 D1 Keywords row")
    match = matches[0]
    old_text = f"{before / 0.0254:.2f}".encode("ascii")
    new_text = f"{after / 0.0254:.2f}".encode("ascii")
    require(match[2] == old_text and len(old_text) == len(new_text),
            "Keywords driving depth disagrees with the measured inch convention")
    sketch = (b'<Sketch id="26" Name="Sketch1" Dissectable="true">'
              b'<Dimension Name="D1">R0.39</Dimension></Sketch>')
    require(payload.count(sketch) == 1, "Owned Sketch1 radius Keywords row changed")
    return payload[:match.start(2)] + new_text + payload[match.end(2):]


def _xml_scope(archive):
    streams = archive.streams
    require(len(streams) == 37, "Unexpected 15000 stream inventory count")
    required = {FEATURES, KEYWORDS, HISTORY, PARTITION, CONFIG, LIGHTWEIGHT,
                MODEL_HEADER, "Header2", DISPLAY}
    require(required <= streams.keys(), "Missing required native stream")
    xml = fromstring(streams[FEATURES].expanded.rstrip(b"\x00"))
    configurations = xml.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    models = xml.findall(f"{NS}swModelList/{NS}swModel")
    files = xml.findall(f"{NS}swHeader/{NS}swFile")
    require(xml.tag == NS + "swSolidWorks" and xml.get("swVersion") == "15000"
            and len(configurations) == len(models) == len(files) == 1
            and configurations[0].get("swID") == "0"
            and configurations[0].get("swName") == "Default"
            and models[0].get("swName") == "R10-H15"
            and models[0].get("swConfigurationId") == "0"
            and files[0].get("swDocType") == "PART",
            "Expected the measured single Default R10-H15 part configuration")
    require(streams["Header2"].expanded == streams[MODEL_HEADER].expanded,
            "Synchronized native model headers differ")


def qualify_archive(archive, expected_depth=None):
    release = read_release_history(archive)
    if release["history"][VERSION]["record_count"] == 4:
        from . import native_cylinder_2022_return_records

        depth = native_cylinder_2022_return_records.qualify(stream_data(archive))
        require(expected_depth is None or depth == expected_depth, "The returned Pad has an unexpected depth")
        return {"release": release, "features": {26: "Sketch1", 33: "Boss-Extrude1"}, "depth_m": depth}
    _xml_scope(archive)
    fields = history_fields(archive.streams[HISTORY].expanded)
    depth = fields["scalars"][1]["value_m"] if expected_depth is None else expected_depth
    require(math.isfinite(depth) and 0.010 <= depth <= 0.025, "Unqualified native cylinder depth")
    require(fields["scalars"][1]["value_m"] == depth
            and all(unpack_from("<d", archive.streams[HISTORY].expanded, offset)[0] == depth
                    for offset in DEPTH_OFFSETS),
            "ResolvedFeatures depth records are inconsistent")
    for name, count in BOUNDS_STREAMS.items():
        offsets = bounds_offsets(archive.streams[name].expanded, depth)
        require(len(offsets) == count, f"Unexpected {name} bounds inventory")
    display = archive.streams[DISPLAY].expanded
    require(len(_exact_word_offsets(display, depth, "<d")) == 7
            and len(_exact_word_offsets(display, depth, "<f")) == 137,
            "DisplayLists depth records are inconsistent")
    keywords = retarget_keywords(archive.streams[KEYWORDS].expanded, depth, depth)
    require(keywords == archive.streams[KEYWORDS].expanded, "Keywords depth records are inconsistent")
    return {"release": release, "features": fields["features"], "depth_m": depth}


def geometry_evidence(partition):
    primary = ps.primary_from_partition(partition)
    graph = ps.decode(XT, primary)
    roles = ps.cylinder_roles(graph)
    independent = XT.parse(primary, binary=True)
    require(list(independent.nodes) == list(graph.nodes),
            "Independent Parasolid reader changed node order")
    for node, field in roles.upper_anchors():
        require(independent.nodes[node.identity.target].f[field] == graph.value(node, field),
                "Independent Parasolid reader disagrees with an upper anchor")
    radius = roles.radius
    depth = roles.depth
    require(radius == 0.01 and 0.010 <= depth <= 0.025,
            "Unexpected analytic cylinder dimensions")
    faces = sum(node.type == 14 for node in independent.nodes.values())
    edges = sum(node.type == 16 for node in independent.nodes.values())
    require(faces == 3 and edges == 2, "Unexpected analytic cylinder topology")
    return {
        "radius_mm": radius * 1000,
        "height_mm": depth * 1000,
        "bounds_mm": [[-radius * 1000, -radius * 1000, 0.0],
                      [radius * 1000, radius * 1000, depth * 1000]],
        "faces": faces,
        "body_edges": edges,
        "volume_mm3": math.pi * radius * radius * depth * 1e9,
        "volume_m3": math.pi * radius * radius * depth,
        "schema": graph.schema_name,
        "primary_bytes": len(primary),
        "node_count": len(graph.nodes),
        "independent_xt_readback": True,
    }


def replacements(data, before, after):
    if is_returned(data):
        from . import native_cylinder_2022_return_records

        return native_cylinder_2022_return_records.replacements(data, before, after)
    header = retarget_bounds(data[MODEL_HEADER], before, after, 1)
    partition, _ = ps.edit_partition(XT, data[PARTITION], before, after)
    return {
        HISTORY: retarget_history(data[HISTORY], before, after),
        CONFIG: retarget_bounds(data[CONFIG], before, after, 1),
        LIGHTWEIGHT: retarget_bounds(data[LIGHTWEIGHT], before, after, 1),
        MODEL_HEADER: header,
        "Header2": header,
        DISPLAY: retarget_display(data[DISPLAY], before, after),
        PARTITION: partition,
        KEYWORDS: retarget_keywords(data[KEYWORDS], before, after),
    }


def _changed_streams(before, after):
    return {name for name in before.keys() | after.keys()
            if before.get(name) != after.get(name)}


def is_returned(data):
    return len(data.get(VERSION, b"")) == 185


def _verify_fixed_slots(source_data, output_data, source, output):
    require(len(source_data) == len(output_data) and source.central == output.central
            and source.footer == output.footer, "Fixed-slot rewrite moved archive boundaries")
    require(source.streams.keys() == output.streams.keys(), "Fixed-slot rewrite changed stream inventory")
    for name, old in source.streams.items():
        new = output.streams[name]
        require((old.local, old.payload, old.central) == (new.local, new.payload, new.central),
                f"Fixed-slot rewrite moved stream {name}")


def rewrite(source, depth_mm):
    """Return the same authentic 15000 layout with only the guarded Pad drive updated."""
    require(math.isfinite(depth_mm) and 10 <= depth_mm <= 25, "Use a finite depth between 10 mm and 25 mm")
    source_archive = ARCHIVE["parse_archive"](source)
    data = stream_data(source_archive)
    before = qualify_archive(source_archive)["depth_m"]
    after = depth_mm / 1000
    if is_returned(data):
        changed = replacements(data, before, after)
        if before == after:
            return source
        output_data = ARCHIVE["rewrite_archive"](source_archive, changed, relocate=True)
        output_archive = ARCHIVE["parse_archive"](output_data)
        readback = stream_data(output_archive)
        require(readback == data | changed and readback[VERSION] == data[VERSION],
                "Edited 2022 return failed exact stream readback")
        qualify_archive(output_archive, after)
        return output_data
    source_geometry = geometry_evidence(data[PARTITION])
    require(near(source_geometry["height_mm"], before * 1000), "Source partition depth disagrees with its Pad drive")
    if before == after:
        return source
    changed = replacements(data, before, after)
    output_data = ARCHIVE["rewrite_archive"](source_archive, changed, relocate=False)
    output_archive = ARCHIVE["parse_archive"](output_data)
    _verify_fixed_slots(source, output_data, source_archive, output_archive)
    readback = stream_data(output_archive)
    require(readback == data | changed, "Edited 15000 archive failed exact stream readback")
    require(_changed_streams(data, readback) == EXPECTED_CHANGED_STREAMS,
            "Edited 15000 archive changed an unexpected stream")
    qualified = qualify_archive(output_archive, after)
    geometry = geometry_evidence(readback[PARTITION])
    require(qualified["release"]["release_id"] == 15000 and near(geometry["height_mm"], depth_mm),
            "Edited 15000 archive failed release or geometry readback")
    return output_data
