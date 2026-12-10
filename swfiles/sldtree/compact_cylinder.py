# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recognize the radial driver in compact cylinders written for older releases."""

from functools import lru_cache
from math import isclose, isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import error as StructError, pack, unpack_from
from xml.etree.ElementTree import ParseError, fromstring
from zlib import error as ZlibError


NS = "{http://www.solidworks.com/sw2003/schema}"
CONFIG = "Contents/Config-0"
HISTORY = CONFIG + "-ResolvedFeatures"
HEADER = CONFIG + "-ModelHeader"
BODY = CONFIG + "-Partition"
MANIFEST = "swXmlContents/Features"
KEYWORDS = "swXmlContents/KeyWords"
MANAGER = "Contents/CMgr"
CNFG_OBJECTS = "Contents/CnfgObjs"
STREAMS = frozenset({
    MANAGER, CNFG_OBJECTS, CONFIG, HEADER, "Header2", BODY, HISTORY, "Contents/Definition", "Contents/eModelLic",
    MANIFEST, KEYWORDS,
})
ZERO_NAME = b"\xff\xfe\xff\x00"
FEATURES = ("Sketch1", "Boss-Extrude1")
RELEASE_LAYOUTS = {15000: (12480, 1844), 16000: (12492, 1848)}


def _require(valid):
    if not valid:
        raise ValueError("Unqualified generated compact cylinder")


def _near(a, b, *, tolerance=1e-10):
    return isclose(a, b, abs_tol=tolerance, rel_tol=0)


def _decl(role):
    name = role.encode("ascii")
    return pack("<3H", 0xffff, 1, len(name)) + name


def _wide(value):
    encoded = value.encode("utf-16-le")
    return b"\xff\xfe\xff" + bytes((len(encoded) // 2,)) + encoded


def _configuration_matches(payload, title, release):
    section = 18 + unpack_from("<I", payload, 14)[0]
    _require(44 + len(_wide(title)) < section < len(payload) - 4
             and payload.startswith(_wide(title), 44)
             and unpack_from("<I", payload, section)[0] == len(payload) - section - 4)
    relations = section + 162
    relation_size = 16846 if release == 15000 else 16992
    _require(payload.startswith(_decl("moRelMgr_c"), relations)
             and payload.startswith(_decl("moEnvFolder_c"), relations + relation_size))


def _owners(streams, release):
    prefix = f"_MO_VERSION_{release}"
    version_stream = f"{prefix}/History"
    _require(streams.keys() == STREAMS | {version_stream, f"{prefix}/Biography"}
             and streams[HEADER] == streams["Header2"]
             and streams[CNFG_OBJECTS] == bytes(4) + ZERO_NAME * 2)
    features = streams[MANIFEST]
    _require(b"<!" not in features)
    document = fromstring(features)
    _require(document.tag == NS + "swSolidWorks" and document.get("swVersion") == str(release))
    file, = document.findall(f"{NS}swHeader/{NS}swFile")
    model, = document.findall(f"{NS}swModelList/{NS}swModel")
    config, = document.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    leaf = file.attrib["swPath"]
    title = PureWindowsPath(leaf).stem
    _require(leaf == title + ".SLDPRT" and PureWindowsPath(leaf).name == leaf
             and 0 < len(title) <= 90 and title.isascii() and title.isprintable()
             and file.get("swDocType") == "PART" and file.get("id") == model.get("swFileRef")
             and model.get("swName") == leaf and model.get("id") == config.get("swModelRef")
             and tuple(model.get(key) for key in ("swConfigurationName", "swConfigurationId")) == ("Default", "0")
             and tuple(config.get(key) for key in ("swName", "swID", "swReference", "swMostRecentConfiguration",
                                                  "swConfigurationNeedsUpdate", "swDefeatureConfiguration"))
             == ("Default", "0", title, "YES", "NO", "NO"))
    _configuration_matches(streams[CONFIG], title, release)

    from .keywords import _parse_xml

    keyword = _parse_xml(streams[KEYWORDS])
    _require(keyword.tag == "Keywords" and keyword.get("Name") == title and keyword.get("id") == file.get("swCreationTime"))
    for signature in (_wide(leaf), _wide("Default")):
        _require(streams[HEADER].count(signature) == 1)
    version = streams[version_stream]
    _require(len(version) == 129 and version.startswith(_decl("moVersionHistory_c") + pack("<I", 2))
             and version[38:42] == version[89:93] == ZERO_NAME
             and unpack_from("<I", version, 42)[0] == 17000 and unpack_from("<I", version, 93)[0] == release)
    manager = streams[MANAGER]
    membership = _decl("moLinkedAtomIdNode_c")
    _require(manager.startswith(_decl("moConfigurationMgr_c")) and manager.count(_wide(leaf)) == 1
             and manager.count(membership) == 1)
    release_at = manager.index(membership) - 166
    _require(release_at == 1178 and unpack_from("<I", manager, release_at)[0] == release)
    return leaf, title


@lru_cache(maxsize=1)
def _graph_tools():
    trial = Path(__file__).resolve().parents[1] / "native_trial/cylinder_core"
    return run_path(str(trial / "parasolid-13006-graph.py"))


def _check_body(partition, radius, depth):
    from ..sw2fc import xt
    from ..sw2fc.partition import GUID, sections

    record_size, = unpack_from("<I", partition)
    expanded, packed = unpack_from("<II", partition, 20)
    _require(partition[4:20] == GUID and record_size == packed + 32 == len(partition) - 4
             and expanded == 1627 and partition[-8:] == bytes(8))
    neutral, = sections(partition)
    graph_tools = _graph_tools()
    sides = graph_tools["cylinder_roles"](graph_tools["decode"](xt, neutral))
    _require(_near(sides.radius, radius) and _near(sides.depth, depth))


def _driving_radius(payload, scalar_offset, final_flag):
    """Recognize the measured Sketch1 D1 radial state after structural qualification."""
    at = scalar_offset
    if at < 191 or at + final_flag >= len(payload):
        return False
    return (
        payload[at - 51:at - 32] == b"moLengthParameter_c"
        and payload[at - 32:at - 22] == b"\x04\x80\xff\xfe\xff\x02D\x001\x00"
        and unpack_from("<I", payload, at + 11)[0] == 27
        and payload[at + 30:at + 38] == bytes.fromhex("00 03 00 00 00 02 00 00")
        and payload.startswith(b"\xff\xff\x01\x00\x14\x00moDisplayRadialDim_c", at + 250)
        and tuple(payload[at + delta] for delta in (-191, -189, 29, 1178, final_flag)) == (4, 2, 0, 4, 2)
    )


def _check_15000_history(payload):
    origin = _decl("moCompSketchEntHandle_c")
    backup = _decl("moPointBackedUpData_c")
    favorite = _decl("moFavoriteHandle_c")
    region = _decl("moSketchRegion_c")
    end = _decl("moFromEndSpec_c")
    owners = (origin, backup, favorite, region, end)
    _require(all(payload.count(marker) == 1 for marker in owners))
    origin_at, backup_at, favorite_at, region_at, end_at = map(payload.index, owners)
    _require(origin_at < backup_at < favorite_at < region_at < end_at)
    projected_tail = pack("<3iII12xH", -12345, -12345, -12345, 0, 17000, 0)
    favorite_state = ZERO_NAME + bytes(26) + pack("<2H4I", 2, 1, 2, 4, 1, 2)
    pad_start = (end + pack("<5I", 0, 0xb660cff2, 0, 0x42f4d989, 0x060a9ee0)
                 + bytes(8) + pack("<i2H", -1, 0, 0))
    _require(payload[origin_at:backup_at].endswith(projected_tail)
             and payload[favorite_at:region_at].count(favorite_state) == 1 and payload[end_at:] == pad_start)


def _candidate_dimensions(tree, streams, resolved, names, scalars, version):
    if version not in RELEASE_LAYOUTS or resolved is None or resolved[0] != HISTORY:
        return ()
    base_size, final_flag = RELEASE_LAYOUTS[version]
    leaf, title = _owners(streams, version)
    payload = resolved[1]
    owner = _decl("moExtObject_c") + _decl("moCStringHandle_c") + _wide(leaf) + pack("<H", 0x80ed) + _wide(title)
    _require(payload is streams[HISTORY] or payload == streams[HISTORY])
    _require(len(payload) == base_size + 4 * (len(title) - 7) and payload[:6] == pack("<IH", 110, 19)
             and payload.count(owner) == 1)
    if version == 15000:
        _check_15000_history(payload)

    selected = [feature for feature in tree["features"] if feature.get("kind") != "plane"]
    _require(tuple((row.get("name"), row.get("type")) for row in selected)
             == ((FEATURES[0], "ProfileFeature"), (FEATURES[1], "Extrusion")))
    sketch, pad = selected
    _require(not any(row.get("suppressed") for row in selected)
             and sketch.get("parents") == ["Front Plane"] and pad.get("parents") == [FEATURES[0]]
             and (pad.get("end"), pad.get("operation")) == ("blind", "join")
             and not any(pad.get(key) for key in ("reverse", "both_directions", "draft")))
    geometry = sketch["sketch"]
    segment, = geometry["segments"]
    radius_scalar, depth_scalar = scalars
    _require(radius_scalar.object_id == 27 and depth_scalar.object_id == 28
             and all(isfinite(value.value) and value.value > 0 for value in (radius_scalar, depth_scalar))
             and radius_scalar.radial_driving is None and _driving_radius(payload, radius_scalar.offset, final_flag)
             and segment.get("kind") == "arc" and segment.get("full_circle") is True
             and segment.get("construction") is False and segment.get("center") == [0., 0., 0.]
             and _near(segment.get("radius"), radius_scalar.value * 1000)
             and _near(pad.get("depth"), depth_scalar.value * 1000))
    sketch_owner, pad_owner = [row for row in names if row.object_id in (26, 33)]
    labels = {row.offset: row.value for row in names}
    blind = _decl("moEndSpec_c") + pack("<HIIIHII", 0, 1, 0, 0, 0, 0, 0)
    _require((sketch_owner.value, sketch_owner.object_id, pad_owner.value, pad_owner.object_id)
             == ("Sketch1", 26, "Boss-Extrude1", 33)
             and sketch_owner.offset < radius_scalar.offset < pad_owner.offset < depth_scalar.offset
             and payload.count(blind) == 1 and pad_owner.offset < payload.index(blind) < depth_scalar.offset
             and labels[radius_scalar.name_offset] == labels[depth_scalar.name_offset] == "D1"
             and all(unpack_from("<d", payload, depth_scalar.offset + delta)[0] == sign * depth_scalar.value
                     for delta, sign in ((71, 1), (397, -1), (421, -1), (559, 1), (583, 1))))
    dimensions = []
    for group in (sketch["dimensions"], geometry["dimensions"]):
        dim, = group
        _require(dim.get("name") == "D1@Sketch1" and dim.get("system_value") == radius_scalar.value
                 and dim.get("driving") is None)
        dimensions.append(dim)
    pad_dimension, = pad["dimensions"]
    _require(pad_dimension.get("name") == "D1@Boss-Extrude1"
             and pad_dimension.get("system_value") == depth_scalar.value)
    _check_body(streams[BODY], radius_scalar.value, depth_scalar.value)
    return dimensions


def annotate(tree, streams, resolved, names, scalars, version):
    """Set the radial driver only when the generated layout and solid agree."""
    try:
        candidates = _candidate_dimensions(tree, streams, resolved, names, scalars, version)
    except (KeyError, ParseError, StructError, TypeError, ValueError, ZlibError):
        return False
    for dimension in candidates:
        dimension["driving"] = True
    return bool(candidates)
