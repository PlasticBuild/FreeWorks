# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the measured U-Joint crank-arm through-bore and its native identity."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import hypot, isclose
from struct import pack_into, unpack_from

from .native_archive_cache import DISPLAY, omit_display
from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, VALUE, short_string
from .native_counterbore_write_records import tools
from .sldtree.archive import read_names, read_scalars
from .sldtree.keywords import _parse_xml


CONFIG = "Contents/Config-28"
HISTORY = CONFIG + "-ResolvedFeatures"
PARTITION = CONFIG + "-Partition"
HEADER = CONFIG + "-ModelHeader"
KEYWORDS = "swXmlContents/KeyWords"
FEATURES = "swXmlContents/Features"
PMI = "Contents/PMISemanticDataDB"
NS = "{http://www.solidworks.com/sw2003/schema}"
ROSTER = (("Sketch1", 5), ("Base-Extrude", 6), ("Sketch2", 7), ("Cut-Extrude1", 8),
          ("Sketch3", 9), ("Cut-Extrude2", 10))
CENTER = (-0.009525, 0.009525)
DIAMETER_FIELDS = (0, 1233, 1491, 1499)


@dataclass(frozen=True)
class Bore:
    diameter: float
    driver: int
    point: tuple[float, float]
    pmi: int
    keyword: tuple[int, int]


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _keyword_value(diameter):
    measured = Decimal(str(diameter * 1000)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return format(measured.normalize(), "f").encode("ascii")


def _keyword_span(payload, diameter):
    owner = b'<Sketch id="9" Name="Sketch3" Dissectable="true">'
    label = b'<Dimension Name="D1">&lt;MOD-DIAM&gt;'
    value = _keyword_value(diameter)
    _require(payload.count(owner) == 1, "The native crank-arm sketch keyword owner does not agree")
    start = payload.index(owner) + len(owner)
    diameter_record = label + value + b'</Dimension>'
    offset_record = b'<Dimension Name="D2">9.525</Dimension>'
    # A SOLIDWORKS resave can change the order of the two search keywords.
    if payload.startswith(offset_record, start):
        start += len(offset_record)
        tail = b'</Sketch>'
    else:
        tail = offset_record + b'</Sketch>'
    _require(payload.startswith(diameter_record + tail, start),
             "The native crank-arm bore dimension keyword does not agree")
    start += len(label)
    return start, start + len(value)


def _pmi_offset(payload, diameter):
    owner = b"\xa7cadText" + short_string(b"D1@Sketch3")
    head = owner + MAP_HEAD + short_string(b"Diameter") + MAP_TAIL + b"\x02" + VALUE
    _require(len(payload) == 12288 and payload.startswith(b"unqlite\xdb|'\x12")
             and payload.count(owner) == 1 and payload.count(head) == 1,
             "The native crank-arm bore PMI owner does not agree")
    offset = payload.index(head) + len(head)
    suffix = (b"\xa7dimText" + short_string(b"<MOD-DIAM><DIM>")
              + b"\xa7dimType\0\xa8iDString" + short_string(b"<objID=19>") + b"\xadinstanceCount\x01")
    _require(payload.startswith(suffix, offset + 8) and unpack_from(">d", payload, offset)[0] == diameter,
             "The native crank-arm bore PMI value or display format does not agree")
    return offset


def _history(payload):
    names = read_names(payload)
    roster = tuple((row.value, row.object_id) for row in names
                   if row.object_id is not None and row.value in dict(ROSTER))
    _require(roster == ROSTER, "The native crank-arm modeled feature identities changed")
    sketch = next(row for row in names if (row.value, row.object_id) == ROSTER[-2])
    feature = next(row for row in names if (row.value, row.object_id) == ROSTER[-1])
    drivers = [row for row in read_scalars(payload, names) if row.object_id == 20
               and sketch.offset < row.offset < feature.offset and row.radial_driving is True
               and any(name.value == "D1" and name.offset == row.name_offset for name in names)]
    _require(len(drivers) == 1, "The crank-arm native Sketch3 D1 is not a qualified driving dimension")
    driver = drivers[0]
    value = driver.offset
    diameter = driver.value
    _require(0.0045 <= diameter <= 0.006
             and value - sketch.offset == 2506 and feature.offset > value + 7000
             and all(unpack_from("<d", payload, value + delta)[0] == diameter for delta in DIAMETER_FIELDS),
             "The crank-arm bore diameter witnesses disagree")
    center = unpack_from("<2d", payload, value - 2247)
    point = unpack_from("<2d", payload, value - 2105)
    _require(all(isclose(a, b, rel_tol=0, abs_tol=1e-14) for a, b in zip(center, CENTER, strict=True))
             and isclose(hypot(point[0] - center[0], point[1] - center[1]), diameter / 2,
                         rel_tol=0, abs_tol=1e-13),
             "The stored crank-arm circle coordinates disagree with the driving diameter")
    return diameter, value, point


def _inspect_streams(streams):
    _require({HISTORY, PARTITION, HEADER, "Header2", KEYWORDS, FEATURES, PMI} <= streams.keys()
             and streams[HEADER] == streams["Header2"]
             and {key for key in streams if key.endswith("-ResolvedFeatures")} == {HISTORY},
             "Expected the single measured crank-arm configuration")
    manifest = _parse_xml(streams[FEATURES])
    configs = manifest.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    owners = manifest.findall(f"{NS}swHeader/{NS}swFile")
    _require(manifest.get("swVersion") == "17000" and len(configs) == len(owners) == 1
             and owners[0].get("swDocType") == "PART" and owners[0].get("swCreationTime") == "839359010"
             and all(configs[0].get(key) == value for key, value in (
                 ("swID", "28"), ("swName", "Default"), ("swReference", "crank-arm"),
                 ("swMostRecentConfiguration", "YES"), ("swDefeatureConfiguration", "NO"))),
             "The native crank-arm document or active configuration changed")
    diameter, driver, point = _history(streams[HISTORY])
    return Bore(diameter, driver, point, _pmi_offset(streams[PMI], diameter),
                _keyword_span(streams[KEYWORDS], diameter))


def _rewrite_metadata(streams, old, new_diameter):
    history = bytearray(streams[HISTORY])
    for offset in DIAMETER_FIELDS:
        pack_into("<d", history, old.driver + offset, new_diameter)
    ratio = new_diameter / old.diameter
    point = tuple(center + (current - center) * ratio for center, current in zip(CENTER, old.point, strict=True))
    pack_into("<2d", history, old.driver - 2105, *point)
    pmi = bytearray(streams[PMI])
    pack_into(">d", pmi, old.pmi, new_diameter)
    start, end = old.keyword
    keywords = streams[KEYWORDS][:start] + _keyword_value(new_diameter) + streams[KEYWORDS][end:]
    edits = {HISTORY: bytes(history), PMI: bytes(pmi), KEYWORDS: keywords}
    _require(_inspect_streams(streams | edits).diameter == new_diameter,
             "The written crank-arm bore did not pass typed history readback")
    return edits


def _expanded(archive):
    return {name: member.expanded for name, member in archive.streams.items()}


def inspect(source_bytes):
    """Read the active driving bore diameter in millimetres."""
    codec, _ = tools()
    streams = _expanded(codec["parse_archive"](source_bytes))
    return _inspect_streams(streams).diameter * 1000


def live_driver(body):
    """Return the one editable native bore constraint and its current diameter."""
    import Part

    cut = body.Tip
    _require(cut is not None and cut.TypeId == "PartDesign::Pocket" and cut.Type == "ThroughAll" and cut.Profile,
             "The crank-arm bore has no through-all pocket")
    sketch = cut.Profile[0]
    _require(sketch.TypeId == "Sketcher::SketchObject" and sketch.GeometryCount == 1
             and not sketch.getConstruction(0) and len(sketch.Constraints) == 1,
             "The crank-arm bore profile no longer has its original single circle and driver")
    geom, = sketch.Geometry
    constraint, = sketch.Constraints
    _require(isinstance(geom, Part.Circle) and constraint.Type == "Diameter" and constraint.Name == "D1"
             and sketch.getDriving(0) and 2.25 <= geom.Radius <= 3.0
             and isclose(sketch.getDatum(0).Value, 2 * geom.Radius, rel_tol=0, abs_tol=1e-8)
             and all(isclose(getattr(geom.Center, axis), coordinate * 1000, rel_tol=0, abs_tol=1e-8)
                     for axis, coordinate in zip(("x", "y"), CENTER, strict=True)),
             "The live crank-arm bore diameter or physical center does not agree")
    return sketch, sketch.getDatum(0).Value


def rewrite(source_bytes, diameter_mm):
    """Write an in-family diameter change while retaining all six native features."""
    from . import native_ujoint_arm_geometry as geometry

    _require(4.5 <= diameter_mm <= 6.0, "Choose a crank-arm bore diameter between 4.5 and 6 mm")
    codec, _ = tools()
    parse = codec["parse_archive"]
    archive = parse(source_bytes)
    streams = _expanded(archive)
    old = _inspect_streams(streams)
    if isclose(diameter_mm, old.diameter * 1000, rel_tol=0, abs_tol=1e-10):
        return source_bytes
    edits = _rewrite_metadata(streams, old, diameter_mm / 1000)
    edits[PARTITION] = geometry.resize(streams[PARTITION], old.diameter * 1000, diameter_mm)
    rewritten = parse(codec["rewrite_archive"](archive, edits, relocate=True))
    result = omit_display(codec, rewritten)
    checked = parse(result)
    expected = streams | edits
    expected.pop(DISPLAY, None)
    _require(_expanded(checked) == expected and _inspect_streams(expected).diameter == diameter_mm / 1000,
             "The edited crank-arm archive failed readback")
    for name in archive.streams.keys() - edits.keys() - {DISPLAY}:
        before, after = archive.streams[name], checked.streams[name]
        _require(archive.data[before.local:before.end] == result[after.local:after.end],
                 f"The crank-arm edit touched unrelated packed data in {name}")
    return result
