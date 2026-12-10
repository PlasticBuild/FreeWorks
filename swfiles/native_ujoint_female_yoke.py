# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the original Sketch8 depth or width on the measured female U-Joint yoke."""

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from json import dumps, loads
from math import copysign, isclose
from pathlib import Path
import re
from struct import error as StructError, pack_into, unpack_from

from .native_archive_cache import DISPLAY, omit_display
from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, PMI, VALUE, short_string
from .native_counterbore_write_records import tools
from .native_patterned_cut_radius_geometry import require
from .native_ujoint_arm import _keyword_value
from .native_ujoint_female_yoke_geometry import resize, resize_width
from .native_ujoint_female_yoke_restore import restore_crests
from .native_ujoint_female_yoke_topology import CREST, cross_crest, resize_above_crest
from .native_ujoint_yoke import FEATURES, KEYWORDS, NS, _expanded, verify_solid as _verify_yoke_solid
from .sldtree.archive import read_names, read_scalars
from .sldtree.keywords import _parse_xml


MARKER = "FreeWorksNativeUJointFemaleYokeDepth"
CONFIGURATION = 54
HISTORY = "Contents/Config-54-ResolvedFeatures"
PARTITION = "Contents/Config-54-Partition"
HEADER = "Contents/Config-54-ModelHeader"
ROSTER = (
    ("Sketch1", 5), ("Base-Extrude", 6), ("Sketch2", 7), ("Cut-Extrude1", 8), ("Sketch8", 17),
    ("Cut-Extrude5", 18), ("Sketch11", 21), ("Cut-Extrude6", 22), ("Sketch12", 23), ("Cut-Extrude7", 25),
)
DEPTH_RANGE = (29.145238826199083, 29.18)
UPPER_DEPTH_RANGE = (30.0, 30.4)
WIDTH_RANGE = (20.32, 20.55)
DEPTH_FIELDS = (27585, 27747, 31281, 32963, 33011, 34434, 34458, 34596, 34620, 34628)
WIDTH_FIELDS = (30999, 33149, 33173, 33181)
WIDTH_POINTS = (27425, 27577, 27739, 27901, 32931, 32955, 32979, 33003, 34426, 34450)
KEYWORD_SKETCH = re.compile(rb'<Sketch id="17" Name="Sketch8"[^>]*>(.*?)</Sketch>')


@dataclass(frozen=True)
class SlotDriver:
    metres: float
    pmi: int
    keyword: tuple[int, int]


def _close(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-13)


def _within_range(amount, dimension, tolerance=0.0):
    ranges = (DEPTH_RANGE, UPPER_DEPTH_RANGE) if dimension == "D1" else (WIDTH_RANGE,)
    return any(lower - tolerance <= amount <= upper + tolerance for lower, upper in ranges)


def _inspect(streams, dimension="D1"):
    require({HISTORY, PARTITION, HEADER, "Header2", PMI, KEYWORDS, FEATURES} <= streams.keys()
            and streams[HEADER] == streams["Header2"]
            and {name for name in streams if name.endswith("-ResolvedFeatures")} == {HISTORY},
            "Expected the measured single-configuration female yoke")
    manifest = _parse_xml(streams[FEATURES])
    owner, = manifest.findall(f"{NS}swHeader/{NS}swFile")
    config, = manifest.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    require(manifest.get("swVersion") == "17000" and owner.get("swDocType") == "PART"
            and owner.get("swCreationTime") == "835976634" and config.get("swID") == str(CONFIGURATION)
            and config.get("swName") == "Default" and config.get("swMostRecentConfiguration") == "YES"
            and config.get("swConfigurationNeedsUpdate") == config.get("swDefeatureConfiguration") == "NO",
            "The native female yoke document or active configuration differs")
    history = streams[HISTORY]
    names = read_names(history)
    roster = dict(ROSTER)
    require(tuple((item.value, item.object_id) for item in names if item.value in roster) == ROSTER,
            "The female yoke modeled feature identities changed")
    sketch, = (item for item in names if (item.value, item.object_id) == ("Sketch8", 17))
    by_offset = {row.offset: row.value for row in names}
    dimensions = {item.object_id: item for item in read_scalars(history, names)
                  if 27166 < item.name_offset < 35636 and item.object_id in (42, 61)}
    width, depth = (dimensions[identifier] for identifier in (42, 61))
    require(sketch.offset == 27166 and by_offset[width.name_offset] == "D2" and width.offset == 30999
            and by_offset[depth.name_offset] == "D1" and depth.offset == 31281,
            "The original female slot dimensions or coordinates differ")
    main = depth if dimension == "D1" else width
    fields = DEPTH_FIELDS if dimension == "D1" else WIDTH_FIELDS
    other_at_base = (_close(width.value, WIDTH_RANGE[0] / 1000) if dimension == "D1"
                     else _close(depth.value, DEPTH_RANGE[0] / 1000))
    require(other_at_base and _within_range(main.value * 1000, dimension, tolerance=1e-9)
            and all(_close(unpack_from("<d", history, offset)[0], main.value) for offset in fields),
            "The two named dimensions must retain the measured slot geometry")
    if dimension == "D2":
        require(all(_close(abs(unpack_from("<d", history, offset)[0]), width.value / 2)
                    for offset in WIDTH_POINTS), "The native slot wall coordinates disagree with D2")
    dim_name = dimension.encode("ascii")
    obj_id = b"16" if dimension == "D1" else b"15"
    pmi_head = (b"\xa7cadText" + short_string(dim_name + b"@Sketch8") + MAP_HEAD + short_string(b"Linear")
                + MAP_TAIL + b"\x02" + VALUE)
    pmi_tail = (b"\xa7dimText" + short_string(b"<DIM>") + b"\xa7dimType\0\xa8iDString"
                + short_string(b"<objID=" + obj_id + b">") + b"\xadinstanceCount\x01")
    pmi = streams[PMI]
    require(pmi.count(pmi_head) == 1, f"Missing the native Sketch8 {dimension} PMI record")
    scalar = pmi.index(pmi_head) + len(pmi_head)
    require(pmi.startswith(pmi_tail, scalar + 8) and unpack_from(">d", pmi, scalar)[0] == main.value,
            "The native Sketch8 PMI owner or dimension disagrees")
    keywords = streams[KEYWORDS]
    keyword_sketch, = KEYWORD_SKETCH.finditer(keywords)
    pattern = re.compile(rb'<Dimension Name="' + dim_name + rb'">([0-9.]+)</Dimension>')
    keyword, = pattern.finditer(keywords, *keyword_sketch.span(1))
    require(keyword[1] == _keyword_value(main.value), "The native Sketch8 dimension keyword disagrees")
    return SlotDriver(main.value, scalar, keyword.span(1))


def rewrite(source, millimetres, dimension="D1"):
    require(dimension in ("D1", "D2"), "Expected a driving female yoke slot dimension")
    require(_within_range(millimetres, dimension), f"The female yoke {dimension} is outside the verified ranges")
    codec, _ = tools()
    parse = codec["parse_archive"]
    archive = parse(source)
    streams = _expanded(archive)
    old = _inspect(streams, dimension)
    updated = float(Decimal(str(millimetres)) / 1000)
    if _close(old.metres, updated):
        return source
    history = bytearray(streams[HISTORY])
    fields = DEPTH_FIELDS if dimension == "D1" else WIDTH_FIELDS
    for offset in fields:
        pack_into("<d", history, offset, updated)
    if dimension == "D2":
        for offset in WIDTH_POINTS:
            coordinate, = unpack_from("<d", history, offset)
            pack_into("<d", history, offset, coordinate + copysign(1, coordinate) * (updated - old.metres) / 2)
    pmi = bytearray(streams[PMI])
    pack_into(">d", pmi, old.pmi, updated)
    start, end = old.keyword
    keywords = streams[KEYWORDS]
    if dimension == "D2":
        update_geometry = resize_width
    elif old.metres > CREST:
        update_geometry = resize_above_crest if updated > CREST else restore_crests
    elif updated > CREST:
        # Preserve the source history's association tables with their
        # configuration records. SOLIDWORKS reconciles the trims on rebuild.
        update_geometry = cross_crest
    else:
        update_geometry = resize
    edits = {HISTORY: bytes(history), PMI: bytes(pmi),
             KEYWORDS: keywords[:start] + _keyword_value(updated) + keywords[end:],
             PARTITION: update_geometry(streams[PARTITION], old.metres, updated)}
    result = omit_display(codec, parse(codec["rewrite_archive"](archive, edits, relocate=True)))
    checked = parse(result)
    expected = streams | edits
    expected.pop(DISPLAY, None)
    require(_expanded(checked) == expected and _close(_inspect(expected, dimension).metres, updated),
            "The written female yoke archive does not match the original slot driver")
    for name in archive.streams.keys() - edits.keys() - {DISPLAY}:
        left, right = archive.streams[name], checked.streams[name]
        require(source[left.local:left.end] == result[right.local:right.end],
                f"The female yoke save changed unrelated packed data in {name}")
    return result


def inspect(data, dimension="D1"):
    require(dimension in ("D1", "D2"), "Expected a driving female yoke slot dimension")
    codec, _ = tools()
    return _inspect(_expanded(codec["parse_archive"](data)), dimension).metres * 1000


def _live_slot(body, *, allow_width=False):
    from .open_cut_profile import OpenBoundaryCut
    from .yoke_slot_profile import matches_geometry

    tip = body.Tip
    cross = getattr(tip, "BaseFeature", None)
    cut = getattr(cross, "BaseFeature", None)
    require(tip is not None and tip.Label == "Cut-Extrude7" and tip.TypeId == "PartDesign::Pocket"
            and cross is not None and cross.Label == "Cut-Extrude6" and cross.TypeId == "PartDesign::Pocket"
            and cut is not None and cut.Label == "Cut-Extrude5" and isinstance(cut.Proxy, OpenBoundaryCut),
            "The original female-yoke cuts must remain editable")
    sketch = cut.Profile
    depth = sketch.getDatum("D1").Value
    width = sketch.getDatum("D2").Value
    require(sketch.Label == "Sketch8" and (allow_width or _close(width, WIDTH_RANGE[0]))
            and matches_geometry(sketch, depth, width),
            "The original female yoke profile or width has changed")
    dependents = (body, cut, cross, tip, cross.Profile[0], tip.Profile[0])
    return sketch, dependents, depth


def _constraint_state(sketch, dimension="D1"):
    return [
        [item.Type, item.Name, item.First, item.FirstPos, item.Second, item.SecondPos,
         item.Third, item.ThirdPos, None if item.Name == dimension else item.Value,
         sketch.getDriving(index) if item.Name in ("D1", "D2") else None]
        for index, item in enumerate(sketch.Constraints)
    ]


def remember(doc, body, source):
    from .native_ujoint_bundle import _model_state

    try:
        data = Path(source).read_bytes()
        codec, _ = tools()
        streams = _expanded(codec["parse_archive"](data))
        sketch, dependents, _ = _live_slot(body, allow_width=True)
        drivers = {}
        for dimension in ("D1", "D2"):
            try:
                native = _inspect(streams, dimension).metres * 1000
            except (KeyError, StructError, ValueError):
                continue
            if isclose(native, sketch.getDatum(dimension).Value, rel_tol=0, abs_tol=1e-8):
                drivers[dimension] = {"millimetres": native, "constraints": _constraint_state(sketch, dimension)}
        if not drivers:
            return
        stamp = {"sha256": sha256(data).hexdigest(), "drivers": drivers,
                 "centreline_mm": sketch.Geometry[3].EndPoint.y,
                 "model": _model_state(doc, slot=(sketch, dependents))}
    except (AttributeError, KeyError, OSError, StructError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: dumps(stamp, sort_keys=True)}


def require_new_destination(source, target):
    require(source.resolve() != target.resolve() and (not target.exists() or not target.samefile(source)),
            "Use a new file to preserve the original female yoke")


def verify_solid(body, path):
    return _verify_yoke_solid(body, path, CONFIGURATION)


def write(doc, body, source, target):
    from .native_ujoint_bundle import _model_state

    stamp = loads(doc.Meta[MARKER])
    original = source.read_bytes()
    require(sha256(original).hexdigest() == stamp["sha256"], "The original female yoke changed after Open")
    sketch, dependents, _ = _live_slot(body, allow_width=True)
    drivers = stamp.get("drivers")
    if drivers is None:
        drivers = {"D1": {"millimetres": inspect(original), "constraints": stamp["constraints"]}}
    changed = [name for name, info in drivers.items()
               if not isclose(sketch.getDatum(name).Value, info["millimetres"], rel_tol=0, abs_tol=1e-8)]
    require(len(changed) <= 1, "Native Save As supports one original Sketch8 dimension at a time")
    dimension = changed[0] if changed else next(iter(drivers))
    require(_model_state(doc, slot=(sketch, dependents)) == stamp["model"]
            and _constraint_state(sketch, dimension) == drivers[dimension]["constraints"]
            and isclose(sketch.Geometry[3].EndPoint.y, stamp["centreline_mm"], rel_tol=0, abs_tol=1e-8),
            "Native Save As supports one original Sketch8 dimension at a time")
    target.write_bytes(rewrite(original, sketch.getDatum(dimension).Value, dimension))
    require(verify_solid(body, target), "The staged female yoke differs from the editable solid")
    require(source.read_bytes() == original, "The original female yoke changed during Save As")
