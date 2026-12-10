# SPDX-License-Identifier: LGPL-2.1-or-later
"""Source-preserving depth edit for the measured renamed moving cylinder."""

from dataclasses import dataclass
from functools import lru_cache
from math import hypot, isclose, isfinite
from pathlib import Path, PureWindowsPath
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from
from zlib import compress, decompressobj

from .native_counterbore_pmi import caption_offset
from .native_named_configuration_records import XML_PART, config_records, cylinder_parameters


HERE = Path(__file__).resolve().parent
LABEL = "FreeWorks-Mate-Moving-R12"
RADIUS = .012
CONFIG = "Contents/Config-0"
HEADER = CONFIG + "-ModelHeader"
HISTORY = CONFIG + "-ResolvedFeatures"
PARTITION = CONFIG + "-Partition"
LIGHTWEIGHT = CONFIG + "-LWDATA"
DISPLAY = "Contents/DisplayLists"
PMI = "Contents/PMISemanticDataDB"
KEYWORDS = "swXmlContents/KeyWords"
HISTORY_DEPTH = ((0, 1), (71, 1), (397, -1), (421, -1), (559, 1), (583, 1))
TOP_FIELDS = ((60, 50, "pvec"), (45, 31, "centre"), (7, 51, "pvec"))
KEYWORD_ROW = re.compile(rb'(<Extrusion id="33" Name="Boss-Extrude1" Type="Boss-Extrude"><Dimension Name="D1">)([0-9.]+)(</Dimension></Extrusion>)')
KEYWORD_OWNER = re.compile(rb'<Keywords id="([0-9]+)" Name="([^"]+)">')


@dataclass(frozen=True)
class Layout:
    config_size: int
    config_bounds: int
    header_size: int
    history_size: int
    history_depth: int
    display_size: int
    display_bounds: tuple[int, ...]
    display_depth: tuple[int, ...]
    display_positive: tuple[int, ...]
    display_negative: tuple[int, ...]
    display_float_z: tuple[int, ...]
    journal_sizes: tuple[int, ...]


LAYOUTS = {
    LABEL: Layout(
        25052, 2444, 2775, 12894, 11724, 15564,
        (8, 6526, 14661), (6762, 9956, 9980, 10004),
        (15221, 15455), (15229, 15463),
        (*range(3144, 4297, 24), *range(7248, 8197, 12)),
        (498,),
    ),
    "Actuated cylinder test": Layout(
        25046, 2438, 2789, 12876, 11706, 15630,
        (8, 6658, 14727), (6894, 10088, 10112, 10136),
        (15287, 15521), (15295, 15529),
        (3140, 3152, 3188, 3212, *range(3224, 4329, 24), *range(7380, 8329, 12)),
        (498, 499),
    ),
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def near(actual, expected):
    return isclose(actual, expected, abs_tol=2e-14, rel_tol=0)


@lru_cache(maxsize=1)
def codecs():
    library = HERE / "native_trial"
    partition = run_path(str(library / "assembly/write-longtravel-depth.py"))
    return partition["ARCHIVE"], partition["GRAPH"], partition["frame_data"], partition["retarget_config"]


def expanded(archive):
    return {name: member.expanded for name, member in archive.streams.items()}


def qualify(streams, depth):
    configs, active, models, files = config_records(streams, XML_PART, "PART", expected_slots=(0,))
    require(active == 0 and configs[0][0] == "Default" and len(models) == len(files) == 1,
            "Expected the single Default moving part")
    file, = files.values()
    model, = models.values()
    path = PureWindowsPath(file.attrib["swPath"])
    layout = LAYOUTS.get(path.stem)
    require(layout is not None and path.suffix.casefold() == ".sldprt"
            and model.get("swName") == file.get("swPath"),
            "The renamed moving part has an unmeasured document identity")
    owners = KEYWORD_OWNER.findall(streams[KEYWORDS])
    require(owners == [(file.attrib["swCreationTime"].encode("ascii"), path.stem.encode("ascii"))],
            "The moving part XML and keyword owners disagree")
    dimension = cylinder_parameters(streams[HISTORY])
    require(near(dimension["radius_mm"] / 1000, RADIUS) and near(dimension["pad_mm"] / 1000, depth)
            and dimension["pad_history_offset"] == layout.history_depth,
            "Expected the measured R12 sketch and owner-bound native depth")
    sizes = {CONFIG: layout.config_size, HEADER: layout.header_size, HISTORY: layout.history_size,
             LIGHTWEIGHT: 1437, DISPLAY: layout.display_size, PMI: 12288}
    require(all(len(streams[key]) == size for key, size in sizes.items())
            and streams["Contents/CnfgObjs"] == b"\x00\x00\x00\x00\xff\xfe\xff\x00\xff\xfe\xff\x00",
            "The moving part has an unmeasured layout or configuration parameters")
    start = layout.config_bounds
    require(streams[CONFIG][start:start + 80] == streams[HEADER][-160:-80] == streams[LIGHTWEIGHT][4:84]
            and streams[LIGHTWEIGHT][:4] == streams["_DL_VERSION_17000/DLUpdateStamp"][:4]
            == streams["ModelStamps"][4:8], "The source body bounds or display revisions disagree")
    return layout


def edit_words(payload, groups):
    updated = bytearray(payload)
    for offsets, before, after in groups:
        for offset in offsets:
            require(near(unpack_from("<d", payload, offset)[0], before),
                    f"Unmatched native depth carrier at offset {offset}")
            pack_into("<d", updated, offset, after)
    return bytes(updated)


def view_words(before, after, mid, lower, upper, plus, minus):
    return ((mid, before / 2, after / 2), (lower, -.05 * before, -.05 * after),
            (upper, 1.05 * before, 1.05 * after),
            (plus, .55 * before, .55 * after), (minus, -.55 * before, -.55 * after))


def geometry(payload, xt, before, after, graph, frame, layout):
    native, binary_size, delta_size = frame(xt, payload)
    roles = graph["cylinder_roles"](native)
    anchors = roles.upper_anchors()
    require(len(native.nodes) == 95 and binary_size == 3843
            and near(roles.radius, RADIUS) and near(roles.depth, before)
            and tuple((node.identity.target, node.kind, field) for node, field in anchors) == TOP_FIELDS
            and delta_size in layout.journal_sizes, "The stock moving part has an unmeasured cylinder or journal")
    journal = payload[-delta_size:]
    journal_length, journal_packed = unpack_from("<II", journal, 20)
    require(journal_length == 784 and unpack_from("<I", journal)[0] == delta_size - 4 == journal_packed + 32
            and journal[28 + journal_packed:] == bytes(8), "The native moving body journal is malformed")
    decoder = decompressobj()
    raw_journal = decoder.decompress(journal[28:28 + journal_packed], journal_length + 1)
    require(decoder.eof and not decoder.unused_data and len(raw_journal) == journal_length
            and all(pack(fmt, value) not in raw_journal for fmt in ("<d", ">d") for value in (before, -before)),
            "The native moving body journal is invalid or contains active depth")
    for node, field in anchors:
        native.set_value(node, field, [0.0, 0.0, after])
    binary = native.encode(xt)
    independently_parsed = xt.parse(binary, binary=True)
    require(len(independently_parsed.nodes) == 95 and all(
        independently_parsed.nodes[node.identity.target].f[field] == [0.0, 0.0, after]
        for node, field in anchors), "The output cylinder failed independent Parasolid parsing")
    packed = compress(binary, 9)
    result = (pack("<I", len(packed) + 32) + graph["ZLB_GUID"] + pack("<II", len(binary), len(packed))
              + packed + bytes(8) + payload[-delta_size:])
    recovered, _, journal = frame(xt, result)
    check = graph["cylinder_roles"](recovered)
    require(check.radius == roles.radius and check.depth == after and journal == delta_size
            and recovered.nodes == native.nodes, "The edited cylinder frame failed typed readback")
    return result


def retarget_display(payload, before, after, base_bounds, layout):
    result = payload
    for start in layout.display_bounds:
        result = base_bounds(result, before, after, layout.display_size, start)
    result = bytearray(edit_words(result, (
        (layout.display_depth, before, after),
        (layout.display_positive, .55 * before, .55 * after),
        (layout.display_negative, -.55 * before, -.55 * after),
    )))
    old, new = pack("<f", before), pack("<f", after)
    matches = tuple(index for index in range(len(payload) - 3) if payload.startswith(old, index))
    cap_start = layout.display_bounds[1] + 746
    cap_centers = set(range(cap_start, cap_start + 16 * 60, 60))
    require(matches == layout.display_float_z and all(
        isclose(hypot(*unpack_from("<2f", payload, offset - 8)),
                0.0 if offset in cap_centers else RADIUS, abs_tol=1e-8, rel_tol=0)
        for offset in matches), "The moving cylinder has an unmeasured drawing cache")
    for offset in matches:
        result[offset:offset + 4] = new
    return bytes(result)


def retarget_pmi(payload, before, after):
    require(payload.startswith(b"unqlite\xdb|'\x12"), "The native dimension database uses an unknown format")
    offset = caption_offset(payload, b"D1@Boss-Extrude1", b"<DIM>", dimension_type=1)
    require(offset == 8689 and near(unpack_from(">d", payload, offset)[0], before),
            "The native Pad dimension cache disagrees")
    adjusted = bytearray(payload)
    pack_into(">d", adjusted, offset, after)
    return bytes(adjusted)


def retarget_keywords(payload, before, after):
    records = list(KEYWORD_ROW.finditer(payload))
    previous = f"{before / .0254:.2f}"
    updated = f"{after / .0254:.2f}"
    require(len(records) == 1 and records[0][2] in (previous.encode(), previous.rstrip("0").rstrip(".").encode()),
            "The keyword index lost the original Pad dimension")
    if records[0][2] != previous.encode():
        updated = updated.rstrip("0").rstrip(".")
    return KEYWORD_ROW.sub(lambda match: match[1] + updated.encode() + match[3], payload)


def rewrite_moving_depth(source_bytes, before_depth_mm, depth_mm):
    """Return a native .SLDPRT with the same logical identity and updated Pad."""
    from .sw2fc import xt

    require(all(isfinite(x) and 10 <= x <= 35 for x in (before_depth_mm, depth_mm)),
            "Expected measured moving depths in the 10 to 35 mm interval")
    before, after = before_depth_mm / 1000, depth_mm / 1000
    archive, graph, frame, base_bounds = codecs()
    original = archive["parse_archive"](source_bytes)
    data = expanded(original)
    layout = qualify(data, before)
    body = geometry(data[PARTITION], xt, before, after, graph, frame, layout)

    header = base_bounds(data[HEADER], before, after, layout.header_size, layout.header_size - 160)
    lw = base_bounds(data[LIGHTWEIGHT], before, after, 1437, 4)
    padded_radius = (hypot(1.1 * RADIUS, .55 * before), hypot(1.1 * RADIUS, .55 * after))
    history = tuple(((layout.history_depth + at,), before * sign, after * sign) for at, sign in HISTORY_DEPTH)
    replacements = {
        CONFIG: base_bounds(data[CONFIG], before, after, layout.config_size, layout.config_bounds),
        HEADER: header,
        "Header2": header,
        HISTORY: edit_words(data[HISTORY], history + view_words(
            before, after, (4309, 4879), (4068,), (4638,), (4262, 4816), (4270, 4824))),
        LIGHTWEIGHT: edit_words(lw, view_words(
            before, after, (751, 1149), (799, 1197), (775, 1173), (955, 1337), (963, 1345))
            + (((807, 1205), *padded_radius),)),
        PARTITION: body,
        DISPLAY: retarget_display(data[DISPLAY], before, after, base_bounds, layout),
        PMI: retarget_pmi(data[PMI], before, after),
        KEYWORDS: retarget_keywords(data[KEYWORDS], before, after),
    }
    if before == after:
        return source_bytes
    updates = {key: value for key, value in replacements.items() if value != data[key]}
    output = archive["rewrite_archive"](original, updates, relocate=True)
    readback = expanded(archive["parse_archive"](output))
    require(readback == data | updates, "The rewritten file changed an unqualified native stream")
    qualify(readback, after)
    return output
