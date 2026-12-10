# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write source-owned dress-up dimensions on the measured U-Joint crankshaft."""

from dataclasses import dataclass
from hashlib import sha256
from json import dumps, loads
from math import cos, isclose, pi, sqrt
from pathlib import Path
import re
from struct import error as StructError, pack_into, unpack_from

from .native_archive_cache import DISPLAY, omit_display
from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, PMI, VALUE, short_string
from .native_counterbore_write_records import tools
from .native_patterned_cut_radius_geometry import require
from .native_ujoint_arm import _keyword_value
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.keywords import _parse_xml
from .sldtree.shaft_dressup import HISTORY, PARTITION, ROSTER


HEADER = "Contents/Config-42-ModelHeader"
MARKER = "FreeWorksNativeUJointShaftChamfer"
KEYWORDS = "swXmlContents/KeyWords"
FEATURES = "swXmlContents/Features"
NS = "{http://www.solidworks.com/sw2003/schema}"
RANGE = (0.79375, 1.0)
EXACT_SIZE_FIELDS = (0, 583, 591)
RESULT_SIZE_FIELDS = (389, 413, 559)
PMI_HEAD = (b"\xa7cadText" + short_string(b"D1@Chamfer1") + MAP_HEAD + short_string(b"Linear")
            + MAP_TAIL + b"\x02" + VALUE)
PMI_TAIL = (b"\xa7dimText" + short_string(b"<DIM>") + b"\xa7dimType\x01\xa8iDString"
            + short_string(b"<objID=23>") + b"\xadinstanceCount\x01")
CHAMFER_KEYWORD = re.compile(
    rb'<Feature id="19" Name="Chamfer1" Type="Chamfer">([^<]*(?:<(?!/Feature>)[^<]*)*)</Feature>'
)
SIZE_KEYWORD = re.compile(rb'<Dimension Name="D1">([0-9.]+)</Dimension>')
ANGLE_KEYWORD = b'<Dimension Name="D2">45\xc2\xb0</Dimension>'


@dataclass(frozen=True)
class Chamfer:
    size: float
    driver: int
    pmi: int
    keyword: tuple[int, int]


def _already_near(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-12)


def _history(payload):
    names = read_names(payload)
    roster = tuple((row.value, row.object_id) for row in names
                   if row.object_id is not None and row.value in {item[0] for item in ROSTER})
    require(roster == tuple((name, identity) for name, identity, _ in ROSTER),
            "The native crankshaft modeled feature identities changed")
    owner = next(row for row in names if (row.value, row.object_id) == ("Chamfer1", 19))
    require((owner.offset - 15, "Chamfer_c") in read_classes(payload),
            "The native Chamfer1 class or owner changed")
    named = {row.offset: row.value for row in names}
    values = [(row, named.get(row.name_offset)) for row in read_scalars(payload, names)
              if row.offset > owner.offset]
    require([(row.object_id, kind) for row, kind in values] == [(34, "D1"), (35, "D2")],
            "Expected the measured pair of native Chamfer1 dimensions")
    (size, _), (angle, _) = values
    offset = size.offset
    require(offset - owner.offset == 1250 and angle.offset - offset == 1744
            and RANGE[0] <= size.value * 1000 <= RANGE[1] and _already_near(angle.value, pi / 4)
            and payload[offset + 575:offset + 583] == b"\x01\0\0\0\x02\0\0\0"
            and all(unpack_from("<d", payload, offset + field)[0] == size.value for field in EXACT_SIZE_FIELDS)
            and all(_already_near(unpack_from("<d", payload, offset + field)[0], size.value)
                    for field in RESULT_SIZE_FIELDS),
            "The measured Chamfer1 driver and result distances disagree")
    base = unpack_from("<d", payload, offset + 39)[0]
    require(_already_near(base, 0.04 - size.value) and
            all(_already_near(unpack_from("<d", payload, offset + field)[0], target)
                for field, target in ((228, -base), (1783, base - 0.01 / sqrt(2)),
                                      (1807, base - 0.01), (1831, base))),
            "The native Chamfer1 annotation coordinates disagree")
    return size.value, offset


def _pmi(payload, size):
    require(len(payload) in (24576, 32768) and payload.startswith(b"unqlite\xdb|'\x12")
            and payload.count(PMI_HEAD) == 1, "Missing the native Chamfer1 D1 PMI record")
    offset = payload.index(PMI_HEAD) + len(PMI_HEAD)
    require(payload.startswith(PMI_TAIL, offset + 8) and unpack_from(">d", payload, offset)[0] == size,
            "The native Chamfer1 PMI owner or value disagrees")
    return offset


def _keywords(payload, size):
    records = list(CHAMFER_KEYWORD.finditer(payload))
    require(len(records) == 1 and records[0][1].count(ANGLE_KEYWORD) == 1,
            "Missing the native Chamfer1 feature keyword")
    start, end = records[0].span(1)
    matches = list(SIZE_KEYWORD.finditer(payload, start, end))
    require(len(matches) == 1 and matches[0][1] == _keyword_value(size),
            "The native Chamfer1 D1 keyword disagrees")
    return matches[0].span(1)


def _inspect_streams(streams):
    require({HISTORY, PARTITION, HEADER, "Header2", PMI, KEYWORDS, FEATURES} <= streams.keys()
            and streams[HEADER] == streams["Header2"]
            and {key for key in streams if key.endswith("-ResolvedFeatures")} == {HISTORY},
            "Expected the single measured crankshaft configuration")
    manifest = _parse_xml(streams[FEATURES])
    configs = manifest.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    owners = manifest.findall(f"{NS}swHeader/{NS}swFile")
    require(manifest.get("swVersion") == "17000" and len(configs) == len(owners) == 1
            and owners[0].get("swDocType") == "PART" and owners[0].get("swCreationTime") == "839357377"
            and all(configs[0].get(key) == wanted for key, wanted in (
                ("swID", "42"), ("swName", "Default"), ("swMostRecentConfiguration", "YES"),
                ("swConfigurationNeedsUpdate", "NO"), ("swDefeatureConfiguration", "NO"))),
            "The crankshaft document identity or active configuration differs")
    size, driver = _history(streams[HISTORY])
    return Chamfer(size, driver, _pmi(streams[PMI], size), _keywords(streams[KEYWORDS], size))


def _edits(streams, old, size):
    history = bytearray(streams[HISTORY])
    for field in EXACT_SIZE_FIELDS:
        pack_into("<d", history, old.driver + field, size)
    observed = 0.04 - (0.04 - size)
    for field in RESULT_SIZE_FIELDS:
        pack_into("<d", history, old.driver + field, observed)
    step = size - old.size
    annotation = {
        39: -1, 47: 6 * cos(pi / 2), 228: 1, 1783: -1, 1791: 6 * cos(pi / 2),
        1807: -1, 1815: 6 * cos(pi / 2), 1831: -1, 1839: 6 * cos(pi / 2),
        1924: -1 / sqrt(2), 1932: -1 / sqrt(2),
    }
    for field, slope in annotation.items():
        offset = old.driver + field
        prior, = unpack_from("<d", history, offset)
        pack_into("<d", history, offset, prior + slope * step)
    pmi = bytearray(streams[PMI])
    pack_into(">d", pmi, old.pmi, size)
    start, end = old.keyword
    keywords = streams[KEYWORDS][:start] + _keyword_value(size) + streams[KEYWORDS][end:]
    return {HISTORY: bytes(history), PMI: bytes(pmi), KEYWORDS: keywords}


def _expanded(archive):
    return {name: stream.expanded for name, stream in archive.streams.items()}


def inspect(source_bytes):
    """Return the native chamfer driver in millimetres."""
    codec, _ = tools()
    return _inspect_streams(_expanded(codec["parse_archive"](source_bytes))).size * 1000


def inspect_radii(source_bytes):
    """Return the two owned native radius drivers in millimetres."""
    from . import native_ujoint_shaft_fillets as fillets

    codec, _ = tools()
    streams = _expanded(codec["parse_archive"](source_bytes))
    return tuple(entry.radius * 1000 for entry in fillets.inspect(streams))


def rewrite(source_bytes, millimetres, radii_mm=None):
    """Save measured chamfer and fillet edits and verify the resulting archive."""
    from . import native_ujoint_shaft_geometry as geometry

    require(RANGE[0] <= millimetres <= RANGE[1],
            f"Choose a native crankshaft chamfer between {RANGE[0]} and {RANGE[1]} mm")
    codec, _ = tools()
    parse = codec["parse_archive"]
    archive = parse(source_bytes)
    streams = _expanded(archive)
    old = _inspect_streams(streams)
    size = millimetres / 1000
    edits = {}
    partition = streams[PARTITION]
    if isclose(old.size, size, rel_tol=0, abs_tol=1e-13):
        size = old.size
    else:
        edits.update(_edits(streams, old, size))
        partition = geometry.resize(partition, old.size, size)
    if radii_mm is not None:
        from . import native_ujoint_shaft_fillets as fillets

        lower, upper = fillets.SUPPORTED_RADII
        require(len(radii_mm) == 2 and all(lower <= radius <= upper for radius in radii_mm),
                f"Choose both crankshaft fillet radii between {lower} and {upper} mm")
        current = streams | edits
        entries = fillets.inspect(current)
        before = tuple(entry.radius for entry in entries)
        after = tuple(radius / 1000 for radius in radii_mm)
        if any(not isclose(a, b, rel_tol=0, abs_tol=1e-13) for a, b in zip(before, after, strict=True)):
            edits.update(fillets.edits(current, entries, after))
            partition = geometry.resize_blends(partition, before, after)
    if not edits:
        return source_bytes
    edits[PARTITION] = partition
    result = omit_display(codec, parse(codec["rewrite_archive"](archive, edits, relocate=True)))
    checked = parse(result)
    expected = streams | edits
    expected.pop(DISPLAY, None)
    require(_expanded(checked) == expected and _inspect_streams(expected).size == size,
            "The written crankshaft archive did not pass native readback")
    for name in archive.streams.keys() - edits.keys() - {DISPLAY}:
        left, right = archive.streams[name], checked.streams[name]
        require(source_bytes[left.local:left.end] == result[right.local:right.end],
                f"The shaft dress-up edit changed unrelated packed data in {name}")
    return result


def live_size(body):
    """Read the original editable chamfer from the tip of its rebuilt body."""
    from .shaft_dressup import ShaftDressup

    chamfer = body.Tip
    require(chamfer is not None and chamfer.TypeId == "PartDesign::FeaturePython"
            and isinstance(chamfer.Proxy, ShaftDressup) and chamfer.NativeRole == "chamfer"
            and chamfer.NativeFeatureId == 19 and _already_near(chamfer.Angle.Value, 45.0),
            "The editable native crankshaft must retain its original 45° Chamfer1 tip")
    return chamfer.Size.Value


def _live_rounds(body):
    from .shaft_dressup import ShaftDressup

    rounds = [obj for obj in body.Group if getattr(obj, "NativeRole", None) in ("inner", "outer")]
    require(len(rounds) == 2 and all(isinstance(obj.Proxy, ShaftDressup) for obj in rounds)
            and [(obj.NativeRole, obj.NativeFeatureId) for obj in rounds] == [("inner", 12), ("outer", 13)],
            "The editable native crankshaft must retain its original two fillets")
    return rounds


def _fillet_properties(body, rounds):
    group = list(body.Group)
    props = {obj.Name: {"Shape", "AddSubShape"} for obj in group[group.index(rounds[0]):]}
    for obj in rounds:
        props[obj.Name].add("Radius")
    return props


def remember(doc, body, path):
    """Pin the original bytes and the model properties outside the qualified edits."""
    from .native_ujoint_bundle import _model_state

    try:
        data = Path(path).read_bytes()
        codec, _ = tools()
        streams = _expanded(codec["parse_archive"](data))
        size = _inspect_streams(streams).size * 1000
        require(isclose(size, live_size(body), rel_tol=0, abs_tol=1e-8),
                "Crankshaft imported setback disagrees with the native driver")
    except (AttributeError, KeyError, OSError, StructError, ValueError):
        return
    stamp = {"sha256": sha256(data).hexdigest(), "model": _model_state(doc, shaft=body)}
    try:
        from . import native_ujoint_shaft_fillets as fillets

        entries = fillets.inspect(streams)
        rounds = _live_rounds(body)
        require(all(isclose(entry.radius * 1000, obj.Radius.Value, rel_tol=0, abs_tol=1e-8)
                    for entry, obj in zip(entries, rounds, strict=True)),
                "Imported crankshaft fillet drivers disagree with the source")
        stamp["fillet_model"] = _model_state(doc, shaft=body, editable_properties=_fillet_properties(body, rounds))
    except (AttributeError, KeyError, StructError, ValueError):
        pass
    doc.Meta = {**doc.Meta, MARKER: dumps(stamp, sort_keys=True)}


def require_new_destination(source, target):
    require(source.resolve() != target.resolve() and (not target.exists() or not target.samefile(source)),
            "Choose a new path to preserve the original crankshaft during native Save As")


def verify_solid(body, path):
    from . import part, shaft_dressup

    result = part.reference_shape(part.configured_bodies(str(path), 42))
    return shaft_dressup.matches_boundary(body.Shape, result)


def write(doc, body, source, target):
    """Stage the native dress-up edit from an imported editable body."""
    from .native_ujoint_bundle import _model_state

    stamp = loads(doc.Meta[MARKER])
    data = source.read_bytes()
    require(sha256(data).hexdigest() == stamp["sha256"],
            "The native crankshaft source changed after Open. Reopen it before Save As")
    radii = None
    if "fillet_model" in stamp:
        rounds = _live_rounds(body)
        require(_model_state(doc, shaft=body, editable_properties=_fillet_properties(body, rounds)) == stamp["fillet_model"],
                "This native Save As supports only the original shaft chamfer and fillet dimensions")
        radii = tuple(obj.Radius.Value for obj in rounds)
    else:
        require(_model_state(doc, shaft=body) == stamp["model"],
                "This native Save As supports only the original Chamfer1 setback on this crankshaft")
    target.write_bytes(rewrite(data, live_size(body), radii))
    require(verify_solid(body, target), "The staged native crankshaft geometry differs from the edited FreeCAD body")
    require(source.read_bytes() == data, "The native crankshaft source changed while saving")
