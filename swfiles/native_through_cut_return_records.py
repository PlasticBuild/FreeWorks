# SPDX-License-Identifier: LGPL-2.1-or-later
"""Source-preserving hole edits in measured SOLIDWORKS 2022/2023 through-cuts."""

from dataclasses import dataclass
from math import atan2, cos, hypot, isfinite, radians, sin
from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from zlib import compress

from . import native_cylinder_2023_records as carrier
from .native_archive_cache import DISPLAY, omit_display
from .native_cylinder_2023_return_records import unpack_frame
from .sldtree.archive import read_names, read_scalars
from .sldtree.keywords import read_history
from .sw2fc import xt


FEATURE_IDS = {"Sketch1": 26, "Boss-Extrude1": 32, "Sketch2": 33, "Cut-Extrude1": 40}
ANGLE = radians(17)
RELEASE_BY_LEDGER = {f"_MO_VERSION_{release}/History": release for release in (15000, 16000)}
NS = "{http://www.solidworks.com/sw2003/schema}"
SCHEMA = "SCH_3501256_35102_13006"
DELTA_DESCRIPTION = b": TRANSMIT FILE (deltas) created by modeller version 3501256"
SEAM_LEAD = bytes.fromhex(
    "0080bf0000000000000500010001000000000080bf00000400000000000000000000000000000000f03f00000000000000001e00"
)
SEAM_TAIL = bytes.fromhex(
    "02000200b7800000ffffffff0000000000000000feffffff0000000000000000000000000000000000000000"
)
RING_FIELDS = (
    (7, 51, 45, 14, "surface", False, True),
    (8, 31, 49, 16, "curve", False, False),
    (50, 31, 10, 16, "curve", False, True),
    (57, 31, 58, 16, "curve", True, False),
    (59, 31, 56, 16, "curve", True, True),
    (77, 51, 64, 14, "surface", True, True),
)
HISTORY_TAIL = pack("<3I10x", 0, 0xffffffff, 20)

require = carrier.require


@dataclass(frozen=True)
class PartLayout:
    outer: float
    depth: float
    center: tuple[float, float]
    first_radius: float

    @property
    def basis_mm(self):
        return tuple(value * 1000 for value in (self.outer, self.depth, *self.center))


PRIMARY = PartLayout(.024, .016, (.005, 0.), .0045)
TRANSLATED = PartLayout(.0237, .01925, (.0063, -.0022), .00515)
SUPPORTED_LAYOUTS = (PRIMARY, TRANSLATED)


def _counted(text):
    encoded = text.encode("utf-16le")
    units = len(encoded) // 2
    require(0 < units < 255, "Expected a short native owner name")
    return b"\xff\xfe\xff" + bytes((units,)) + encoded


def _read_counted(payload, start):
    require(start+4 <= len(payload) and payload.startswith(b"\xff\xfe\xff", start)
            and 0 < payload[start+3] < 255, "Unknown counted through-cut model reference")
    stop = start + 4 + payload[start+3] * 2
    require(stop <= len(payload), "Truncated through-cut model reference")
    return payload[start+4:stop].decode("utf-16le"), stop


def _decl(name):
    return pack("<3H", 0xffff, 1, len(name)) + name


def _envelope(data):
    ledgers = [name for name in data if name.startswith("_MO_VERSION_") and name.endswith("/History")]
    require(data["Header2"] == data[carrier.HEADER]
            and data["Contents/CnfgObjs"] == b"\0" * 4 + b"\xff\xfe\xff\0" * 2
            and [name for name in data if name.endswith("-ResolvedFeatures")] == [carrier.HISTORY]
            and len(ledgers) == 1 and ledgers[0] in RELEASE_BY_LEDGER,
            "Unexpected native configuration, version or paired model headers")
    ledger_name, = ledgers
    ledger, release = data[ledger_name], RELEASE_BY_LEDGER[ledger_name]
    require(len(ledger) in ((185, 241) if release == 15000 else (129, 185, 241)),
            "Unknown native through-cut version history size")
    rows = 2 + (len(ledger) - 129) // 28
    operands = (42, *range(93, 93 + 28 * (rows - 1), 28))
    entries = zip(operands, (17000, release) * (rows // 2), strict=True)
    require(ledger.startswith(_decl(b"moVersionHistory_c") + pack("<I", rows)) and ledger.endswith(HISTORY_TAIL)
            and all(ledger[at-4:at+4] == b"\xff\xfe\xff\0" + pack("<I", generation)
                    for at, generation in entries), "Unknown native through-cut version history")
    xml = fromstring(data["swXmlContents/Features"].rstrip(b"\0"))
    file, = xml.findall(f"{NS}swHeader/{NS}swFile")
    model, = xml.findall(f"{NS}swModelList/{NS}swModel")
    config, = xml.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    owner_path = PureWindowsPath(file.attrib["swPath"])
    origin = config.attrib["swReference"]
    require(xml.tag == NS + "swSolidWorks" and xml.get("swVersion") == str(release)
            and owner_path.suffix.casefold() == ".sldprt" and model.get("swName") == owner_path.stem and origin
            and (file.get("swDocType"), model.get("swConfigurationId"), config.get("swName"), config.get("swID"))
            == ("PART", "0", "Default", "0") and model.get("swFileRef") == file.get("id")
            and config.get("swModelRef") == model.get("id") and config.get("swMostRecentConfiguration") == "YES"
            and config.get("swConfigurationNeedsUpdate") == "NO"
            and carrier.OWNER.findall(data[carrier.KEYWORDS]) == [(file.attrib["swCreationTime"].encode(), origin.encode())],
            "Expected one editable Default part with its original configuration owner")
    errors = []
    keyword_rows = read_history(data, errors)
    modeled = [row for row in keyword_rows if row["name"] in FEATURE_IDS]
    cuts = [row for row in modeled if row["name"] == "Cut-Extrude1"]
    require(not errors and len(modeled) == len(FEATURE_IDS)
            and {row["name"]: row["source_id"] for row in modeled} == FEATURE_IDS
            and not any(row.get("suppressed") for row in modeled)
            and len(cuts) == 1 and cuts[0]["properties"].get("DissectableChildren") == "33",
            "Native feature ownership changed or the Pocket no longer selects Sketch2")
    return origin, rows, release


def _history(data, origin, rows, release):
    rf = data[carrier.HISTORY]
    require(len(rf) >= 6 and unpack_from("<IH", rf) == (110, 21), "Unknown native through-cut history")
    names = read_names(rf)
    features = [row for row in names if row.value in FEATURE_IDS]
    require([(row.value, row.object_id) for row in features] == list(FEATURE_IDS.items()), "Unexpected native feature owners")
    _, boss, sketch, cut = features
    origin_leaf = origin + ".SLDPRT"
    relative_owner = _decl(b"moExtObject_c") + _decl(b"moCStringHandle_c")
    require(rf.count(relative_owner, boss.offset, sketch.offset) == 1, "The Pad lost its original self path")
    owner_start = rf.index(relative_owner, boss.offset, sketch.offset) + len(relative_owner)
    pad_leaf, owner_end = _read_counted(rf, owner_start)
    pad_model = PureWindowsPath(pad_leaf)
    # The original Pad keeps its first owner after a second native Save As.
    # The Cut and configuration record the most recent source copy.
    require(pad_model.name == pad_leaf and pad_model.suffix == ".SLDPRT" and pad_model.stem
            and (rows == 6 or pad_leaf == origin_leaf)
            and rf.startswith(pack("<H", 0x80dc) + _counted(pad_model.stem) + pack("<BH", 2, 0), owner_end),
            "The Pad lost its historical local model binding")
    cut_owner = _decl(b"moFromSktEnt3IntSurfIdRep_c") + pack("<4H", 0, 0x80d8, 0x80da, 0x80dc)
    start = cut.offset + 570
    require(rf[start-len(cut_owner):start] == cut_owner, "Unknown counted Cut model reference")
    cut_path, end = _read_counted(rf, start)
    path = PureWindowsPath(cut_path)
    owner_tail = pack("<H", 0x80dc) + _counted(origin) if rows == 6 else pack("<H", 0xde)
    owner_tail += pack("<BH", 2, 0)
    stop = end + len(owner_tail)
    require(stop+16 <= len(rf) and path.is_absolute() and path.name == origin_leaf
            and rf.startswith(owner_tail, end) and rf[stop+4:stop+16] == b"\xff\xfe\xff\0" * 3,
            "The Cut lost its original model binding")
    scalars = read_scalars(rf, names)
    d1 = {row.offset for row in names if row.value == "D1"}
    require(len(scalars) == (3 if rows == 6 else 2), "Unexpected carried Sketch2 dimension count")
    depth, previous, *extra = scalars
    # The native Sketch2 edit materializes a separate old radius record. Its
    # value is not the live hole radius and is kept verbatim.
    require((depth.object_id, previous.object_id) == (27, 41)
            and depth.name_offset in d1 and previous.name_offset in d1
            and boss.offset < depth.offset < sketch.offset
            and previous.offset == sketch.offset + 694 and previous.offset < cut.offset
            and rf.startswith(_decl(b"sgCircleDim"), previous.offset - 55),
            "The driving Pad depth or original Sketch2 dimension changed")
    for dimension in extra:
        require(dimension.object_id == 42 and dimension.name_offset in d1 and .003 < dimension.value < .008
                and dimension.offset == previous.offset + 158 and dimension.offset < cut.offset
                and rf.startswith(pack("<HI2H", 0x8101, 0, 0x80f6, 0x8004), dimension.offset - 40),
                "The second carried Sketch2 dimension is outside the measured layout")
    at = sketch.offset + 401
    require(rf[at-len(SEAM_LEAD):at] == SEAM_LEAD
            and rf[at+16:at+16+len(SEAM_TAIL)] == SEAM_TAIL,
            "Unrecognized editable Sketch2 center and rim point")
    center = unpack_from("<2d", rf, sketch.offset + 259)
    allowed = SUPPORTED_LAYOUTS if release == 15000 and rows == 4 else (PRIMARY,)
    layout = next((model for model in allowed if (depth.value, center, previous.value) ==
                   (model.depth, model.center, model.first_radius)), None)
    require(layout is not None, "The through-cut source is outside the measured geometry")
    x, y = unpack_from("<2d", rf, at)
    dx, dy = x-center[0], y-center[1]
    radius = hypot(dx, dy)
    require(.003 < radius < .008 and carrier.near(atan2(dy, dx), ANGLE), "Unknown native Sketch2 circle")
    if DISPLAY in data:
        display = data[DISPLAY]
        stamp = data[f"_DL_VERSION_{release}/DLUpdateStamp"]
        # The first value is the projected maximum Y. The second is the bore radius.
        latest_offsets = (2222, 1986) if rows == 6 else (2288, 2052)
        shift = 16 if release == 15000 else 0
        offsets = tuple(len(display) - end + shift for end in latest_offsets)
        require(offsets[0] >= 0 and len(stamp) == 6 and stamp[-2:] == bytes(2)
                and stamp[:4] == data[carrier.LIGHT][:4] == data["ModelStamps"][4:8]
                and all(carrier.near(unpack_from("<d", display, at)[0], value)
                        for at, value in zip(offsets, (center[1]+radius, radius), strict=True)),
                "Unknown native display cache")
    return layout, radius, at


def _rollback(body, layout=PRIMARY):
    raw, end = unpack_frame(body, 4954)
    tail = body[end:]
    rollback, stop = unpack_frame(tail, 3211)
    schema = SCHEMA.encode("ascii")
    signature = (b"PS" + pack(">I", len(DELTA_DESCRIPTION)) + DELTA_DESCRIPTION + pack(">I", len(schema)) + schema)
    require(len(tail) == stop and rollback.startswith(signature)
            and rollback[1470:1550] == pack(">10d", 0., 0., layout.depth, -0., -0., -1., layout.outer, -1., 0., 0.)
            and all(rollback[at-73:at+12] == pack(">B10d", 43, 0., 0., height, 0., 0., 1., 1., 0., -0., layout.outer) + owner
                    for at, height, owner in ((1784, layout.depth, b"\0Q\0\0"), (2153, 0., b"\0F\x0bC")))
            and pack(">2d", *layout.center) not in rollback,
            "The retained pre-cut rollback is not the measured original boss")
    return raw, tail


def _graph(raw, radius, layout=PRIMARY):
    graph = carrier.GRAPH["decode"](xt, raw)
    require(graph.schema_name == SCHEMA and len(graph.nodes) == 128 and graph.encode(xt) == raw,
            "Unknown active neutral through-cut body")
    value = graph.value
    require(sum(node.kind == 12 for node in graph.nodes.values()) == 1
            and sum(node.kind == 14 for node in graph.nodes.values()) == 4
            and {tuple(value(node, "pvec")) for node in graph.nodes.values() if node.kind == 50}
            == {(0., 0., 0.), (0., 0., layout.depth)}, "The primary through-cut topology differs")
    bores = []
    for identity, kind, owner, owner_kind, reciprocal, is_bore, upper in RING_FIELDS:
        node, parent = graph.nodes[identity], graph.nodes[owner]
        point, direction = ("pvec", "axis") if kind == 51 else ("centre", "normal")
        xy = layout.center if is_bore else (0., 0.)
        coordinates = [*xy, layout.depth if upper else 0.]
        require(node.kind == kind and parent.kind == owner_kind and value(node, "owner").target == owner
                and value(parent, reciprocal).target == identity and value(node, point) == coordinates
                and abs(value(node, direction)[2]) == 1. and value(node, direction)[:2] == [0., 0.]
                and carrier.near(value(node, "radius"), radius if is_bore else layout.outer),
                "A measured native rim or cylinder lost its physical owner or dimensions")
        if is_bore:
            bores.append(node)
    return graph, bores


def _archive(raw):
    archive = carrier.ARCHIVE["parse_archive"](raw)
    require(len(raw) >= 8 and unpack_from(">I", raw, 4)[0] == 4, "Unknown native container generation")
    return archive


def source_parameters(raw):
    """Return the measured source geometry in millimetres."""
    data = carrier.stream_data(_archive(raw))
    origin, rows, release = _envelope(data)
    layout, radius, _ = _history(data, origin, rows, release)
    primary, _ = _rollback(data[carrier.BODY], layout)
    _graph(primary, radius, layout)
    return (*layout.basis_mm, radius * 1000)


def qualify(raw):
    """Return the hole radius in millimetres for the complete qualified source."""
    return source_parameters(raw)[-1]


def rewrite(raw, radius_mm, *, basis_mm=None):
    """Update the owned sketch and kernel radius while preserving the original release."""
    require(isfinite(radius_mm) and 3 < radius_mm < 8, "Use a finite hole radius strictly between 3 and 8 mm")
    codec = carrier.ARCHIVE
    archive = _archive(raw)
    data = carrier.stream_data(archive)
    origin, rows, release = _envelope(data)
    layout, before, seam = _history(data, origin, rows, release)
    if basis_mm is not None:
        require(all(abs(actual-expected) < 1e-7 for actual, expected in zip(basis_mm, layout.basis_mm, strict=True)),
                "Keep source version supports editing only the through-cut hole radius.")
    primary, tail = _rollback(data[carrier.BODY], layout)
    graph, bores = _graph(primary, before, layout)
    radius = radius_mm / 1000
    require(hypot(*layout.center) + radius < layout.outer, "The edited hole crosses the Pad circumference")
    if carrier.near(before, radius):
        return raw
    history = bytearray(data[carrier.HISTORY])
    x, y = layout.center
    pack_into("<2d", history, seam, x + radius * cos(ANGLE), y + radius * sin(ANGLE))
    for node in bores:
        graph.set_value(node, "radius", radius)
    neutral = graph.encode(xt)
    independent = xt.parse(neutral, binary=True)
    require(len(independent.nodes) == 128
            and all(independent.nodes[node.identity.target].f["radius"] == radius for node in bores),
            "Independent kernel readback did not recover the edited hole")
    compressed = compress(neutral, 9)
    packed = (pack("<I", len(compressed)+32) + carrier.GRAPH["ZLB_GUID"]
              + pack("<II", len(neutral), len(compressed)) + compressed + bytes(8) + tail)
    edits = {carrier.HISTORY: bytes(history), carrier.BODY: packed}
    written = _archive(codec["rewrite_archive"](archive, edits, relocate=True))
    result = omit_display(codec, written)
    readback = carrier.stream_data(_archive(result))
    expected = {name: payload for name, payload in (data | edits).items() if name != DISPLAY}
    require(readback == expected and carrier.near(_history(readback, origin, rows, release)[1], radius),
            "Written through-cut source changed or the new sketch radius did not reopen")
    return result
