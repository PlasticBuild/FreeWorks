# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the measured male U-Joint yoke's face-selected chamfer setback."""

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from json import dumps, loads
from math import isclose, pi
from pathlib import Path
import re
from struct import error as StructError, pack_into, unpack_from

from .native_archive_cache import DISPLAY, omit_display
from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, PMI, VALUE, short_string
from .native_counterbore_write_records import tools
from .native_patterned_cut_radius_geometry import require
from .native_ujoint_arm import _keyword_value
from .native_ujoint_yoke_geometry import CAP_HEIGHT, resize
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.keywords import _parse_xml


CONFIGURATION = 66
HISTORY = "Contents/Config-66-ResolvedFeatures"
PARTITION = "Contents/Config-66-Partition"
HEADER = "Contents/Config-66-ModelHeader"
KEYWORDS = "swXmlContents/KeyWords"
FEATURES = "swXmlContents/Features"
MARKER = "FreeWorksNativeUJointYokeChamfer"
ROSTER = (
    ("Sketch1", 5), ("Base-Extrude", 6), ("Sketch2", 7), ("Cut-Extrude1", 8),
    ("Sketch8", 17), ("Cut-Extrude5", 18), ("Sketch11", 21), ("Cut-Extrude6", 22),
    ("Sketch12", 23), ("Boss-Extrude1", 24), ("Chamfer3", 28), ("Sketch13", 32), ("Cut-Extrude7", 33),
)
SIZE_RANGE = (1.27, 1.35)
NS = "{http://www.solidworks.com/sw2003/schema}"
PMI_HEAD = (b"\xa7cadText" + short_string(b"D1@Chamfer3") + MAP_HEAD + short_string(b"Linear")
            + MAP_TAIL + b"\x02" + VALUE)
PMI_TAIL = (b"\xa7dimText" + short_string(b"<DIM>") + b"\xa7dimType\x01\xa8iDString"
            + short_string(b"<objID=22>") + b"\xadinstanceCount\x01")
KEYWORD_FEATURE = re.compile(rb'<Feature id="28" Name="Chamfer3" Type="Chamfer">([^<]*(?:<(?!/Feature>)[^<]*)*)</Feature>')
KEYWORD_SIZE = re.compile(rb'<Dimension Name="D1">([0-9.]+)</Dimension>')
EXACT_SIZE_FIELDS = (0, 583, 591)
RESULT_SIZE_FIELDS = (389, 413, 559)
ANNOTATION_HEIGHTS = ((39, 1), (228, -1))


@dataclass(frozen=True)
class ChamferDriver:
    size: float
    history: int
    pmi: int
    keyword: tuple[int, int]


def _close(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-13)


def _expanded(archive):
    return {name: stream.expanded for name, stream in archive.streams.items()}


def _inspect(streams):
    require({HISTORY, PARTITION, HEADER, "Header2", PMI, KEYWORDS, FEATURES} <= streams.keys()
            and streams[HEADER] == streams["Header2"]
            and {name for name in streams if name.endswith("-ResolvedFeatures")} == {HISTORY},
            "Expected the measured single-configuration male yoke")
    manifest = _parse_xml(streams[FEATURES])
    owner, = manifest.findall(f"{NS}swHeader/{NS}swFile")
    config, = manifest.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    require(manifest.get("swVersion") == "17000" and owner.get("swDocType") == "PART"
            and owner.get("swCreationTime") == "835976634" and config.get("swID") == str(CONFIGURATION)
            and config.get("swName") == "Default" and config.get("swMostRecentConfiguration") == "YES"
            and config.get("swConfigurationNeedsUpdate") == config.get("swDefeatureConfiguration") == "NO",
            "The native yoke document or active configuration differs")
    history = streams[HISTORY]
    names = read_names(history)
    roster = dict(ROSTER)
    require(tuple((item.value, item.object_id) for item in names if item.value in roster) == ROSTER,
            "The male yoke modeled feature identities changed")
    owner, = (item for item in names if (item.value, item.object_id) == ("Chamfer3", 28))
    require((owner.offset - 15, "Chamfer_c") in read_classes(history), "Unexpected Chamfer3 type")
    by_offset = {item.offset: item.value for item in names}
    size, = (item for item in read_scalars(history, names) if item.object_id == 56
             and by_offset[item.name_offset] == "D1" and item.offset == owner.offset + 1336)
    start, value = size.offset, size.value
    require(SIZE_RANGE[0] - 1e-9 <= value * 1000 <= SIZE_RANGE[1] + 1e-9
            and all(unpack_from("<d", history, start + offset)[0] == value for offset in EXACT_SIZE_FIELDS)
            and all(_close(unpack_from("<d", history, start + offset)[0], value) for offset in RESULT_SIZE_FIELDS)
            and all(_close(unpack_from("<d", history, start + offset)[0], sense * (CAP_HEIGHT - value))
                    for offset, sense in ANNOTATION_HEIGHTS), "The native Chamfer3 dimensions or annotations disagree")
    angle, = (item for item in read_scalars(history, names) if item.object_id == 57 and by_offset[item.name_offset] == "D2")
    require(_close(angle.value, pi / 3), "The original chamfer angle has changed")
    pmi = streams[PMI]
    require(pmi.count(PMI_HEAD) == 1, "Missing the native Chamfer3 PMI record")
    scalar = pmi.index(PMI_HEAD) + len(PMI_HEAD)
    require(pmi.startswith(PMI_TAIL, scalar + 8) and unpack_from(">d", pmi, scalar)[0] == value,
            "The native Chamfer3 PMI owner or size disagrees")
    keywords = streams[KEYWORDS]
    feature, = KEYWORD_FEATURE.finditer(keywords)
    keyword, = KEYWORD_SIZE.finditer(keywords, *feature.span(1))
    require(keyword[1] == _keyword_value(value), "The native Chamfer3 size keyword disagrees")
    return ChamferDriver(value, start, scalar, keyword.span(1))


def rewrite(source_bytes, millimetres):
    require(SIZE_RANGE[0] <= millimetres <= SIZE_RANGE[1], "Choose a male yoke chamfer between 1.27 and 1.35 mm")
    codec, _ = tools()
    parse = codec["parse_archive"]
    archive = parse(source_bytes)
    streams = _expanded(archive)
    old = _inspect(streams)
    size = float(Decimal(str(millimetres)) / 1000)
    if _close(size, old.size):
        return source_bytes
    history = bytearray(streams[HISTORY])
    for offset in EXACT_SIZE_FIELDS:
        pack_into("<d", history, old.history + offset, size)
    lower = CAP_HEIGHT - size
    for offset in RESULT_SIZE_FIELDS:
        pack_into("<d", history, old.history + offset, CAP_HEIGHT - lower)
    for offset, sense in ANNOTATION_HEIGHTS:
        pack_into("<d", history, old.history + offset, sense * lower)
    pmi = bytearray(streams[PMI])
    pack_into(">d", pmi, old.pmi, size)
    start, end = old.keyword
    keywords = streams[KEYWORDS]
    changes = {HISTORY: bytes(history), PMI: bytes(pmi),
               KEYWORDS: keywords[:start] + _keyword_value(size) + keywords[end:],
               PARTITION: resize(streams[PARTITION], old.size, size)}
    result = omit_display(codec, parse(codec["rewrite_archive"](archive, changes, relocate=True)))
    checked = parse(result)
    expected = streams | changes
    expected.pop(DISPLAY, None)
    require(_expanded(checked) == expected and _close(_inspect(expected).size, size),
            "The written yoke archive does not match the editable chamfer")
    for name in archive.streams.keys() - changes.keys() - {DISPLAY}:
        left, right = archive.streams[name], checked.streams[name]
        require(source_bytes[left.local:left.end] == result[right.local:right.end],
                f"The yoke save changed unrelated packed data in {name}")
    return result


def inspect(data):
    codec, _ = tools()
    return _inspect(_expanded(codec["parse_archive"](data))).size * 1000


def live_chamfer(body):
    pocket = body.Tip
    chamfer = getattr(pocket, "BaseFeature", None)
    require(pocket is not None and pocket.TypeId == "PartDesign::Pocket"
            and pocket.Label == "Cut-Extrude7" and chamfer is not None
            and chamfer.TypeId == "PartDesign::Chamfer" and chamfer.Label == "Chamfer3"
            and chamfer.Base[0].Label == "Boss-Extrude1" and len(chamfer.Base[1]) == 1
            and chamfer.Base[1][0].startswith("Face")
            and isclose(chamfer.Angle.Value, 60.0, rel_tol=0, abs_tol=1e-8),
            "The male yoke must retain its native cap chamfer and following Pocket")
    return chamfer


def remember(doc, body, source):
    from .native_ujoint_bundle import _model_state

    try:
        data = Path(source).read_bytes()
        original = inspect(data)
        chamfer = live_chamfer(body)
        require(isclose(original, chamfer.Size.Value, rel_tol=0, abs_tol=1e-8),
                "The imported chamfer differs from its native driver")
    except (AttributeError, KeyError, OSError, StructError, ValueError):
        return
    stamp = {"sha256": sha256(data).hexdigest(), "model": _model_state(doc, yoke=body)}
    doc.Meta = {**doc.Meta, MARKER: dumps(stamp, sort_keys=True)}


def require_new_destination(source, target):
    require(source.resolve() != target.resolve() and (not target.exists() or not target.samefile(source)),
            "Use a new file to preserve the original male yoke")


def verify_solid(body, path, configuration=CONFIGURATION):
    from . import part, shaft_dressup

    stored = part.reference_shape(part.configured_bodies(str(path), configuration))
    return shaft_dressup.matches_boundary(body.Shape, stored, volume_tolerance=1e-4,
                                          area_tolerance=0.25, centroid_tolerance=0.002)


def write(doc, body, source, target):
    from .native_ujoint_bundle import _model_state

    stamp = loads(doc.Meta[MARKER])
    data = source.read_bytes()
    require(sha256(data).hexdigest() == stamp["sha256"], "The original yoke changed after Open")
    require(_model_state(doc, yoke=body) == stamp["model"],
            "This native Save As supports the original Chamfer3 setback on the measured male yoke")
    target.write_bytes(rewrite(data, live_chamfer(body).Size.Value))
    require(verify_solid(body, target), "The staged male yoke differs from the editable solid")
    require(source.read_bytes() == data, "The original yoke changed during Save As")
