# SPDX-License-Identifier: LGPL-2.1-or-later
"""Typed 16000 source-preserving depth continuation for the measured native return."""
from hashlib import sha256
from math import hypot, isclose, isfinite
from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from zlib import compress, decompressobj

from . import native_cylinder_2023_records as r


DELTA_SHA = "e77600c9988422f605413b027d46e6fe9ee38c6ff364269980c3225b06d8e86a"
TOP_ANCHORS = {(7, 51, "pvec"), (50, 31, "centre"), (64, 50, "pvec")}
CAP_POINTS = (3104, 3116, 3152, 3176, *range(3188, 4341, 24), *range(7456, 8477, 12))
SIZES = {r.CONFIG: 24702, r.HEADER: 2701, "Header2": 2701, r.LIGHT: 1437, r.DISPLAY: 16128,
         r.PMI: 12288, "Contents/CMgr": 2401, "Contents/Definition": 1133}
NS = "{http://www.solidworks.com/sw2003/schema}"


def history_depth(payload):
    r.require(len(payload) == 12796 and unpack_from("<IH", payload) == (110, 19),
              "Unexpected returned two-feature history")
    for old, name in r.DECLARATIONS.items():
        at = old + (38 if old >= 10764 else 0)
        r.require(payload.startswith(pack("<3H", 0xFFFF, 1, len(name)) + name, at),
                  f"Unexpected returned declaration at {at}")
    r.require(payload[10819:10843] == pack("<HI18x", 0, 1),
              "Expected one forward blind Pad end")
    for offset, label, identity in ((5847, "Sketch1", 26), (9416, "Boss-Extrude1", 33)):
        name = b"\x04\x80\xff\xfe\xff" + bytes((len(label),)) + label.encode("utf-16le")
        r.require(payload.startswith(name, offset) and unpack_from("<I", payload, offset + len(name) + 8)[0] == identity,
                  f"Unexpected native feature owner for {label}")
    for offset, identity in ((7040, 27), (11626, 28)):
        r.require(payload.startswith(b"\x04\x80\xff\xfe\xff\x02D\x001\x00", offset - 32)
                  and unpack_from("<I", payload, offset + 11)[0] == identity,
                  f"Unexpected native D1 owner at {offset}")
    r.require(payload[6989:7008] == b"moLengthParameter_c"
              and payload[7070:7078] == bytes.fromhex("00 03 00 00 00 02 00 00")
              and tuple(payload[at] for at in (6849, 6851, 7069, 8218, 8888)) == (4, 2, 0, 4, 2)
              and unpack_from("<d", payload, 7040)[0] == r.RADIUS,
              "Expected the unchanged driving radius of Sketch1")
    depth = unpack_from("<d", payload, 11626)[0]
    r.require(.010 <= depth <= .025 and all(r.near(unpack_from("<d", payload, at)[0], .0085)
                                            for at in (10470, 10684)),
              "Unqualified blind Pad depth or carried annotation placement")
    return depth


def qualify_envelope(data, release, sizes):
    version_stream = f"_MO_VERSION_{release}/History"
    display_stamp = f"_DL_VERSION_{release}/DLUpdateStamp"
    r.require(len(data) == 37 and all(len(data.get(name, b"")) == size for name, size in sizes.items())
              and {r.HISTORY, r.BODY, r.KEYWORDS, version_stream, "Contents/CnfgObjs", display_stamp,
                   "ModelStamps", "swXmlContents/Features"} <= data.keys(), "Unrecognized return stream layout")
    r.require(data["Header2"] == data[r.HEADER]
              and data["Contents/CnfgObjs"] == b"\0" * 4 + b"\xff\xfe\xff\x00" * 2
              and data[r.LIGHT][:4] == data[display_stamp][:4] == data["ModelStamps"][4:8],
              "Disagreeing configuration headers or display revisions")
    history = data[version_stream]
    releases = (42, 93, 121, 149)
    r.require(len(history) == 185 and history.startswith(b"\xff\xff\x01\x00\x12\x00moVersionHistory_c" + pack("<I", 4))
              and tuple(unpack_from("<I", history, at)[0] for at in releases) == (17000, release, 17000, release)
              and all(history[at - 4:at] == b"\xff\xfe\xff\x00" for at in releases),
              "Expected the preserved four-row version history")
    xml = fromstring(data["swXmlContents/Features"].rstrip(b"\0"))
    file, = xml.findall(f"{NS}swHeader/{NS}swFile")
    model, = xml.findall(f"{NS}swModelList/{NS}swModel")
    config, = xml.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    path = PureWindowsPath(file.attrib["swPath"])
    origin = config.attrib["swReference"]
    r.require(xml.tag == NS + "swSolidWorks" and xml.get("swVersion") == str(release)
              and path.suffix.casefold() == ".sldprt" and path.stem and origin
              and file.get("swDocType") == "PART" and model.get("swFileRef") == file.get("id")
              and model.get("swName") == path.stem and model.get("swConfigurationName") == "Default"
              and model.get("swConfigurationId") == "0" and config.get("swModelRef") == model.get("id")
              and (config.get("swName"), config.get("swID")) == ("Default", "0")
              and config.get("swMostRecentConfiguration") == "YES" and config.get("swConfigurationNeedsUpdate") == "NO"
              and r.OWNER.findall(data[r.KEYWORDS]) == [(file.attrib["swCreationTime"].encode(), origin.encode())],
              "Unexpected current part or carried original configuration owner")


def qualify(data):
    qualify_envelope(data, 16000, SIZES)
    return history_depth(data[r.HISTORY])


def unpack_frame(payload, required_size):
    r.require(len(payload) >= 36 and payload[4:20] == r.GRAPH["ZLB_GUID"], "Unrecognized cylinder frame")
    end = unpack_from("<I", payload)[0] + 4
    size, packed = unpack_from("<II", payload, 20)
    r.require(size == required_size and end == packed + 36 <= len(payload)
              and payload[28 + packed:end] == bytes(8), "Unrecognized cylinder frame sizes")
    codec = decompressobj()
    raw = codec.decompress(payload[28:28 + packed], size + 1)
    r.require(codec.eof and not codec.unused_data and len(raw) == size, "Invalid returned cylinder frame")
    return raw, end


def partition(payload, before, after):
    raw, end = unpack_frame(payload, 4160)
    delta = payload[end:]
    journal, length = unpack_frame(delta, 808)
    r.require(length == len(delta) == 508 and sha256(journal).hexdigest() == DELTA_SHA,
              "Unmeasured native return journal")
    graph = r.GRAPH["decode"](r.XT, raw)
    roles = r.GRAPH["cylinder_roles"](graph)
    r.require(graph.schema_name == "SCH_3501256_35102_13006"
              and len(graph.nodes) == 105 and roles.radius == r.RADIUS and r.near(roles.depth, before)
              and {(node.identity.target, node.kind, field) for node, field in roles.upper_anchors()} == TOP_ANCHORS
              and graph.encode(r.XT) == raw, "Unmeasured native return cylinder structure")
    updated = r.GRAPH["resize_cylinder"](r.XT, raw, r.RADIUS, after, expected_before=(r.RADIUS, roles.depth))
    independent = r.XT.parse(updated, binary=True)
    r.require(len(independent.nodes) == 105 and all(independent.nodes[node].f[field] == [0.0, 0.0, after]
                                                    for node, _, field in TOP_ANCHORS),
              "Independent Parasolid reader did not recover the edited anchors")
    packed = compress(updated, 9)
    return pack("<I", len(packed) + 32) + r.GRAPH["ZLB_GUID"] + pack("<II", len(updated), len(packed)) + packed + bytes(8) + delta


def retarget_display(payload, before, after, bounds_slots, depth_slots, cap_slots):
    result = payload
    for start in bounds_slots:
        result = r.bounds(result, start, before, after)
    result = bytearray(r.scaled(result, before, after, depth_slots))
    old = pack("<f", before)
    found = tuple(at for at in range(len(payload) - 3) if payload.startswith(old, at))
    r.require(found == cap_slots and all(
        any(isclose(hypot(*unpack_from("<2f", payload, at - 8)), value, abs_tol=1e-8, rel_tol=0)
            for value in (0, r.RADIUS)) for at in found), "Unrecognized measured top-cap cache")
    for at in found:
        pack_into("<f", result, at, after)
    return bytes(result)


def replacements(data, before, after):
    rf = r.scaled(data[r.HISTORY], before, after, (
        (1, (11626, 11697, 12185, 12209)), (-1, (12023, 12047)),
        (.5, (4301, 4871)), (-.05, (4060,)), (1.05, (4630,)),
        (.55, (4254, 4808)), (-.55, (4262, 4816))))
    display = retarget_display(data[r.DISPLAY], before, after, (8, 6758, 15225), (
        (1, (6994, 10356, 10380, 10404)), (.55, (15785, 16019)), (-.55, (15793, 16027))), CAP_POINTS)
    return with_geometry(data, before, after, rf, display)


def with_geometry(data, before, after, history, display):
    """Update the identical geometry, bounds and dimension caches of both native returns."""
    header = r.bounds(data[r.HEADER], 2545, before, after)
    return {r.CONFIG: r.bounds(data[r.CONFIG], 2428, before, after), r.HEADER: header, "Header2": header,
            r.HISTORY: history, r.BODY: partition(data[r.BODY], before, after),
            r.DISPLAY: display, **r.common_replacements(data, before, after)}

