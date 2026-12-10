# SPDX-License-Identifier: LGPL-2.1-or-later
"""Source-preserving blind depth writer for the measured SOLIDWORKS 2023 cylinder."""

from hashlib import sha256
from math import hypot, isclose, isfinite
from pathlib import Path, PureWindowsPath
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from zlib import compress, decompressobj


from .native_counterbore_pmi import caption_offset as PMI_OFFSET
from .sw2fc import xt as XT


TRIAL = Path(__file__).resolve().with_name("native_trial")
ARCHIVE = run_path(str(TRIAL / "standalone-feature-writer.py"))
GRAPH = run_path(str(TRIAL / "parasolid-13006-graph.py"))
CONFIG = "Contents/Config-0"
HISTORY = CONFIG + "-ResolvedFeatures"
BODY = CONFIG + "-Partition"
HEADER = CONFIG + "-ModelHeader"
DISPLAY = "Contents/DisplayLists"
LIGHT = CONFIG + "-LWDATA"
PMI = "Contents/PMISemanticDataDB"
KEYWORDS = "swXmlContents/KeyWords"
VERSION = "_MO_VERSION_16000/History"
RADIUS = .01
DECLARATIONS = {5823: b"moProfileFeature_c", 7290: b"moDisplayRadialDim_c",
                9397: b"moExtrusion_c", 10764: b"moEndSpec_c", 10805: b"moDisplayDistanceDim_c",
                12697: b"moFromEndSpec_c"}
OWNER = re.compile(rb'<Keywords id="([0-9]+)" Name="([^"<>]+)">')
DEPTH_KEY = re.compile(rb'(<Extrusion id="33" Name="Boss-Extrude1" Type="Boss-Extrude"><Dimension Name="D1">)([0-9.]+)(</Dimension></Extrusion>)')
CAP_POINTS = (*range(5362, 6563, 24), *range(9578, 10599, 12))
TOP_ANCHORS = {(56, 50, "pvec"), (41, 31, "centre"), (7, 51, "pvec")}
DELTA_DIGEST = "fee6855d63cfecb9136ab2ef811cf7e52868f7f312cc9299acf53bce23d255df"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def near(actual, expected):
    return isclose(actual, expected, abs_tol=2e-14, rel_tol=0)


def words(payload, groups):
    result = bytearray(payload)
    for offsets, old, new in groups:
        for offset in offsets:
            require(near(unpack_from("<d", payload, offset)[0], old),
                    f"Unexpected native floating value at {offset}")
            pack_into("<d", result, offset, new)
    return bytes(result)


def scaled(payload, before, after, groups):
    return words(payload, ((offsets, scale * before, scale * after) for scale, offsets in groups))


def bounds(payload, start, before, after):
    expected = (0, 0, before / 2, RADIUS, RADIUS, before, -RADIUS, -RADIUS, 0,
                hypot(RADIUS, RADIUS, before / 2))
    require(all(near(actual, value) for actual, value in zip(
        unpack_from("<10d", payload, start), expected, strict=True)), "Unknown native cylinder bounds")
    return words(payload, (((start + 16,), before / 2, after / 2),
                           ((start + 40,), before, after),
                           ((start + 72,), expected[-1], hypot(RADIUS, RADIUS, after / 2))))


def unpack_frame(data):
    require(len(data) >= 36 and data[4:20] == GRAPH["ZLB_GUID"], "Unknown cylinder frame")
    end = unpack_from("<I", data)[0] + 4
    size, packed = unpack_from("<II", data, 20)
    require(0 < size <= 3629 and end == packed + 36 <= len(data)
            and data[28 + packed:end] == bytes(8), "Invalid cylinder frame header")
    codec = decompressobj()
    raw = codec.decompress(data[28:28 + packed], size + 1)
    require(codec.eof and not codec.unused_data and len(raw) == size, "Invalid cylinder frame data")
    return raw, end


def partition(payload, before, after):
    raw, end = unpack_frame(payload)
    delta = payload[end:]
    journal, journal_end = unpack_frame(delta)
    require(len(delta) == journal_end == 491 and len(journal) == 772
            and sha256(journal).hexdigest() == DELTA_DIGEST, "Unmeasured cylinder delta journal")
    graph = GRAPH["decode"](XT, raw)
    roles = GRAPH["cylinder_roles"](graph)
    require(len(raw) == 3629 and graph.schema_name == "SCH_3501256_35102_13006"
            and len(graph.nodes) == 88 and roles.radius == RADIUS and near(roles.depth, before)
            and {(node.identity.target, node.kind, field) for node, field in roles.upper_anchors()} == TOP_ANCHORS
            and graph.encode(XT) == raw, "The native cylinder structure is unmeasured")
    updated = GRAPH["resize_cylinder"](XT, raw, RADIUS, after, expected_before=(RADIUS, roles.depth))
    independent = XT.parse(updated, binary=True)
    require(len(independent.nodes) == 88 and all(independent.nodes[node].f[field] == [0.0, 0.0, after]
                                                   for node, _, field in TOP_ANCHORS),
            "Independent Parasolid reader did not recover the edited anchors")
    packed = compress(updated, 9)
    result = pack("<I", len(packed) + 32) + GRAPH["ZLB_GUID"] + pack("<II", len(updated), len(packed))
    return result + packed + bytes(8) + delta


def history_depth(payload):
    require(len(payload) == 12758 and unpack_from("<IH", payload) == (110, 19),
            "Expected the measured 16000 two-feature history")
    for offset, name in DECLARATIONS.items():
        require(payload.startswith(pack("<3H", 0xffff, 1, len(name)) + name, offset),
                f"Unexpected 2023 history declaration offset {offset}")
    require(payload[10781:10805] == pack("<HI18x", 0, 1),
            "The measured forward one-direction blind end specification changed")
    for offset, label, identity in ((5847, "Sketch1", 26), (9416, "Boss-Extrude1", 33)):
        name = b"\x04\x80\xff\xfe\xff" + bytes((len(label),)) + label.encode("utf-16le")
        require(payload.startswith(name, offset)
                and unpack_from("<I", payload, offset + len(name) + 8)[0] == identity,
                f"Unknown native feature owner for {label}")
    for offset, identity in ((7040, 27), (11588, 28)):
        require(payload.startswith(b"\x04\x80\xff\xfe\xff\x02D\x001\x00", offset - 32)
                and unpack_from("<I", payload, offset + 11)[0] == identity,
                f"Unknown native scalar owner at {offset}")
    require(payload[6989:7008] == b"moLengthParameter_c"
            and payload[7070:7078] == bytes.fromhex("00 03 00 00 00 02 00 00")
            and tuple(payload[at] for at in (6849, 6851, 7069, 8218, 8888)) == (4, 2, 0, 4, 2)
            and unpack_from("<d", payload, 7040)[0] == RADIUS,
            "The measured Sketch1 driving radius changed")
    depth = unpack_from("<d", payload, 11588)[0]
    require(isfinite(depth) and .010 <= depth <= .025, "Unqualified native cylinder depth")
    return depth


def stream_data(archive):
    return {name: stream.expanded for name, stream in archive.streams.items()}


def qualify(data):
    if len(data.get(VERSION, b"")) == 185:
        from . import native_cylinder_2023_return_records

        return native_cylinder_2023_return_records.qualify(data)
    sizes = {CONFIG: 24678, HEADER: 2609, "Header2": 2609, LIGHT: 1437,
             DISPLAY: 18184, PMI: 12288, "Contents/CMgr": 2263, "Contents/Definition": 3815}
    require(len(data) == 37 and all(len(data.get(name, b"")) == size for name, size in sizes.items()),
            "Unrecognized 2023 cylinder stream layout")
    required = {HISTORY, BODY, KEYWORDS, VERSION, "Contents/CnfgObjs", "_DL_VERSION_16000/DLUpdateStamp",
                "ModelStamps", "swXmlContents/Features"}
    require(required <= data.keys(), "A required 2023 cylinder carrier is missing")
    require(data["Header2"] == data[HEADER] and data["Contents/CnfgObjs"] == b"\x00" * 4 + b"\xff\xfe\xff\x00" * 2
            and data[LIGHT][:4] == data["_DL_VERSION_16000/DLUpdateStamp"][:4] == data["ModelStamps"][4:8],
            "The single configuration header or display revision disagrees")
    history = data[VERSION]
    require(len(history) == 129 and history.startswith(b"\xff\xff\x01\x00\x12\x00moVersionHistory_c")
            and [unpack_from("<I", history, item)[0] for item in (24, 42, 93)] == [2, 17000, 16000]
            and all(history[at - 4:at] == b"\xff\xfe\xff\x00" for at in (42, 93)),
            "Expected authentic 2023 native version history")
    xml = fromstring(data["swXmlContents/Features"].rstrip(b"\0"))
    ns = {"sw": "http://www.solidworks.com/sw2003/schema"}
    expected = (("swHeader/swFile", "swDocType", "PART"),
                ("swModelList/swModel", "swConfigurationId", "0"),
                ("swConfigurationList/swConfiguration", "swName", "Default"))
    rows = []
    for path, field, value in expected:
        found = xml.findall("/".join("sw:" + member for member in path.split("/")), ns)
        require(len(found) == 1 and found[0].get(field) == value, "Expected one active Default part")
        rows.append(found[0])
    file, model, config = rows
    title = PureWindowsPath(file.attrib["swPath"]).stem
    require(xml.get("swVersion") == "16000" and model.get("swFileRef") == file.get("id")
            and config.get("swModelRef") == model.get("id") and model.get("swName") == title
            and config.get("swReference") == title and config.get("swMostRecentConfiguration") == "YES"
            and config.get("swConfigurationNeedsUpdate") == "NO"
            and OWNER.findall(data[KEYWORDS]) == [(file.attrib["swCreationTime"].encode(), title.encode())],
            "The XML and keyword document bindings disagree")
    return history_depth(data[HISTORY])


def depth_display(payload, before, after):
    updated = payload
    for start in (8, 8880, 17281):
        updated = bounds(updated, start, before, after)
    result = bytearray(scaled(updated, before, after, (
        (1, (9116, 12478, 12502, 12526)), (.55, (17841, 18075)), (-.55, (17849, 18083)))))
    old, new = pack("<f", before), pack("<f", after)
    matches = tuple(at for at in range(len(payload) - 3) if payload.startswith(old, at))
    require(matches == CAP_POINTS and all(any(isclose(hypot(*unpack_from("<2f", payload, at - 8)),
                                                        radius, abs_tol=1e-8, rel_tol=0)
                                               for radius in (0, RADIUS)) for at in matches),
            "Unexpected top cap tessellation geometry")
    for offset in CAP_POINTS:
        result[offset:offset + 4] = new
    return bytes(result)


def common_replacements(data, before, after):
    """Update the lightweight, PMI and keyword fields shared by both layouts."""
    lw = scaled(bounds(data[LIGHT], 4, before, after), before, after, (
        (.5, (751, 1149)), (-.05, (799, 1197)), (1.05, (775, 1173)),
        (.55, (955, 1337)), (-.55, (963, 1345))))
    lw = words(lw, (((807, 1205), hypot(1.1 * RADIUS, .55 * before), hypot(1.1 * RADIUS, .55 * after)),))
    pmi = bytearray(data[PMI])
    pmi_at = PMI_OFFSET(pmi, b"D1@Boss-Extrude1", b"<DIM>", dimension_type=1)
    require(pmi_at == 8689 and near(unpack_from(">d", pmi, pmi_at)[0], before), "PMI depth binding disagrees")
    pack_into(">d", pmi, pmi_at, after)
    keywords = data[KEYWORDS]
    matches = list(DEPTH_KEY.finditer(keywords))
    require(len(matches) == 1 and matches[0][2] == f"{before / .0254:.2f}".encode(), "Owned keyword depth disagrees")
    new_keywords = DEPTH_KEY.sub(lambda m: m[1] + f"{after / .0254:.2f}".encode() + m[3], keywords)
    return {LIGHT: lw, PMI: bytes(pmi), KEYWORDS: new_keywords}


def replacements(data, before, after):
    if len(data[VERSION]) == 185:
        from . import native_cylinder_2023_return_records

        return native_cylinder_2023_return_records.replacements(data, before, after)
    rf = scaled(data[HISTORY], before, after, (
        (1, (11588, 11659, 12147, 12171)), (-1, (11985, 12009)),
        (.5, (4301, 4871, 10432, 10646)), (-.05, (4060,)), (1.05, (4630,)),
        (.55, (4254, 4808)), (-.55, (4262, 4816))))
    header = bounds(data[HEADER], 2453, before, after)
    return {CONFIG: bounds(data[CONFIG], 2404, before, after), HEADER: header, "Header2": header,
            HISTORY: rf, BODY: partition(data[BODY], before, after),
            DISPLAY: depth_display(data[DISPLAY], before, after), **common_replacements(data, before, after)}


def rewrite(source, depth_mm):
    """Return the same authentic 16000 layout with the one guarded Pad drive updated."""
    require(isfinite(depth_mm) and 10 <= depth_mm <= 25, "Use a finite depth between 10 mm and 25 mm")
    archive = ARCHIVE["parse_archive"](source)
    data = stream_data(archive)
    before, after = qualify(data), depth_mm / 1000
    changed = replacements(data, before, after)
    if before == after:
        return source
    output = ARCHIVE["rewrite_archive"](archive, changed, relocate=True)
    readback = stream_data(ARCHIVE["parse_archive"](output))
    require(readback == data | changed and qualify(readback) == after, "Edited 2023 archive failed readback")
    return output

