# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write endpoint edits into the measured 2024 undimensioned three-line sketch."""

from hashlib import sha256
from math import dist, isfinite
import re
from struct import pack_into, unpack_from
from xml.etree.ElementTree import ParseError, fromstring
from xml.sax.saxutils import escape

from .native_body_position import HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_loose_polyline import _DISPLAY, _EMPTY, _LINE_STYLE, _captions, _drivers, _geometry_caches, _write
from .native_loose_principal_planes import source_plane, world
from .native_obround_thumbnails import omit_stale_thumbnails
from .native_patterned_pmi import read_hash_rows
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists


# A first native save, idle resave and two independently edited native saves
# have the same profile after normalizing its name, coordinates and the
# measured save bookkeeping. This also checks the ordered relation records.
# Some later native saves set an additional eight-byte field. Its effect
# has not been measured, so accept the exact profiles and preserve the field.
_PROFILES = frozenset((
    "1de3c3c096569db71f55255240e6ef9e5d65d51d373d375dd3d7c8b36d054f2d",
    "8061d4d905d2c4f70c3ea66b5e168bafee059456a5c1e83e5cf59a7538d2d339",
))
_RETIRED_PROFILES = frozenset((
    "4aa06b4cd1f17a31f45d2da1847f95b1693b671b5987631647d966a3a47577a1",
    "cf08149a17b4fb003e2ffff66c0f007b9f832b3ec7202a5b147873ada7850d16",
))
_PROFILE_BYTES = 1619
_RETIRED_BYTES = 183
_ROLE = "XY_Plane"


def _profile(history, sketch_name, *, retired_value=None):
    names = read_names(history)
    owners = {record.value: record for record in names if record.object_id is not None}
    sketch = owners.get(sketch_name)
    require(sketch is not None and sketch.object_id == 26
            and max(owner.offset for owner in owners.values()) == sketch.offset
            and {name for name in ("Front Plane", "Top Plane", "Right Plane")} <= owners.keys()
            and (sketch.offset - 24, "moProfileFeature_c") in read_classes(history)
            and source_plane(history) == _ROLE,
            "Expected the native undimensioned XY sketch as the terminal feature")
    payload = history[sketch.offset:]
    name_bytes = sketch_name.encode("utf-16le")
    name_end = 6 + len(name_bytes)
    retired_bytes = _RETIRED_BYTES if retired_value is not None else 0
    require(payload[2:5] == b"\xff\xfe\xff" and payload[5] == len(name_bytes) // 2
            and payload[6:name_end] == name_bytes
            and len(payload) - name_end + 2 == _PROFILE_BYTES + retired_bytes,
            "Unexpected native undimensioned sketch label or record extent")
    lists = _record_lists(payload)
    require(len(lists) == 1 and len(lists[0].points) == 4 and len(lists[0].curves) == 3,
            "Expected four native points and three native line segments")
    records = lists[0]
    normalized = bytearray(payload)
    offsets = []
    for point in records.points:
        field = _record_fields(payload, point)
        require(field is not None and unpack_from("<H", payload, field)[0] == 0x1e,
                "Unexpected native polyline point record")
        offsets.append(field + 2)
        normalized[field + 2:field + 18] = bytes(16)
    for i, line in enumerate(records.curves):
        field = _curve_fields(payload, line)
        require(field is not None and unpack_from("<HH", payload, field) == (i, i + 1),
                "The undimensioned sketch line order or topology changed")
        # SOLIDWORKS fills the line serials on a subsequent native save.
        require(unpack_from("<I", payload, line - 8)[0] in (0, i + 1),
                "Unexpected line serialization index")
        normalized[line - 8:line - 4] = bytes(4)
    for offset, size in ((7, 1), (40, 4), (125, 8), (1229 + retired_bytes, 4), (1347 + retired_bytes, 4)):
        normalized[name_end + offset:name_end + offset + size] = bytes(size)
    normalized[-20:-16] = bytes(4)
    drivers = read_scalars(history, names, sw_version=17000)
    if retired_value is None:
        require(not drivers, "Unexpected dimensional records in the original sketch")
    else:
        # SOLIDWORKS keeps the deleted D1 and its PMI row. The retirement
        # status marks that its old length no longer drives the endpoints.
        field = name_end + 1217
        require(len(drivers) == 1 and drivers[0].object_id == 27
                and drivers[0].offset == sketch.offset + field
                and abs(drivers[0].value - retired_value) < 2e-13
                and unpack_from("<I", payload, field + 35)[0] == 0x10002,
                "Expected the original retired D1 record and unchanged PMI")
        normalized[field:field + 8] = bytes(8)
    del normalized[2:name_end]
    expected = _PROFILES if retired_value is None else _RETIRED_PROFILES
    require(sha256(normalized).hexdigest() in expected,
            "The original undimensioned sketch relation records are unsupported")
    points = tuple(unpack_from("<2d", payload, point) for point in offsets)
    return owners, tuple(sketch.offset + field for field in offsets), points


def _valid(points):
    return (len(points) == 4 and all(len(point) == 2 and all(map(isfinite, point)) for point in points)
            and all(dist(a, b) > 1e-9 for i, a in enumerate(points) for b in points[i + 1:])
            and abs(points[1][1] - points[0][1]) < 2e-13
            and all(abs(a[0] - b[0]) > 1e-8 and abs(a[1] - b[1]) > 1e-8
                    for a, b in zip(points[1:], points[2:])))


def _indexed_sketch(streams, sketch_name):
    try:
        keywords = fromstring(streams[KEYWORDS][1:])
    except ParseError as exc:
        raise ValueError("Invalid native sketch feature index") from exc
    matched = keywords.findall("Sketch[@id='26']")
    require(len(matched) == 1 and matched[0].get("Name") == sketch_name,
            "The sketch is missing from its original native feature index")
    return matched[0]


def _retired_pmi(streams, sketch_name):
    if PMI not in streams:
        return None
    require(len(_indexed_sketch(streams, sketch_name)) == 0,
            "Expected the native sketch without dimensions in its active feature index")
    rows = read_hash_rows(streams[PMI])
    require(len(rows) == 1, "Unexpected semantic data in the undimensioned sketch")
    _, row = rows[0]
    pos = caption_offset(row, ("D1@" + sketch_name).encode("utf-8"), b"<DIM>", object_id=10)
    return unpack_from(">d", row, pos)[0]


def _retire_d1(streams, sketch_name):
    history = bytearray(streams[HISTORY])
    _, scalar, value, point_offsets, _ = _drivers(history, sketch_name=sketch_name)
    require(unpack_from("<I", history, scalar + 35)[0] == 2
            and all(history[offset - 49] == 1 for offset in point_offsets[:2])
            and history[scalar + 177:scalar + 181] == b"\x01\x00\xff\xff"
            and history[scalar + 1692:scalar + 1696] == bytes(4),
            "Unexpected active D1 relation or display record")
    _captions(streams, value, value, sketch_name=sketch_name)
    for offset in point_offsets[:2]:
        history[offset - 49] = 0
    pack_into("<I", history, scalar + 35, 0x10002)
    del history[scalar + 177:scalar + 1692]

    label = escape(sketch_name, {'"': '&quot;'}).encode("utf-8")
    pattern = (rb'(<Sketch id="26" Name="' + re.escape(label)
               + rb'" Dissectable="true" DissectableRoot="true")><Dimension Name="D1">[^<]+</Dimension></Sketch>')
    keywords, count = re.subn(pattern, rb'\1/>', streams[KEYWORDS])
    require(count == 1, "The active D1 was missing from its original sketch")
    return {HISTORY: bytes(history), KEYWORDS: keywords}


def geometry_changes(streams, *, points_mm, sketch_name):
    """Apply solved endpoints to the sketch, line displays and projection bounds."""
    require(sum(key.endswith("-ResolvedFeatures") for key in streams) == 1
            and sha256(streams[PARTITION]).hexdigest() == _EMPTY,
            "Expected the native single-configuration, zero-body sketch without dimensions")
    history = bytearray(streams[HISTORY])
    owners, fields, points = _profile(history, sketch_name, retired_value=_retired_pmi(streams, sketch_name))
    target = tuple(tuple(coordinate / 1000 for coordinate in point) for point in points_mm)
    require(_valid(points) and _valid(target),
            "Keep the four distinct points, the horizontal first line and the two angled lines")
    for field, old, new in zip(fields, points, target, strict=True):
        _write(history, field, old, new)

    display = bytearray(streams[_DISPLAY])
    lines = [match.end() for match in re.finditer(re.escape(_LINE_STYLE), display)]
    require(len(lines) == 3 and lines[0] + 107 == lines[1] and lines[1] + 107 == lines[2],
            "Unexpected display list for the three native sketch lines")
    for i, field in enumerate(lines):
        for j in (0, 1):
            _write(display, field + 24 * j, world(_ROLE, points[i + j]), world(_ROLE, target[i + j]))
    return _geometry_caches(streams, history, owners, display, points, target)


def rewrite_archive(source_bytes, *, points_mm, sketch_name, permit_driver_removal=False):
    """Preserve the sketch's native constraints while rewriting its solved endpoints."""
    codec, _ = codecs()
    archive = codec["parse_archive"](source_bytes)
    streams = {key: entry.expanded for key, entry in archive.streams.items()}
    retired = {}
    if permit_driver_removal and PMI in streams and len(_indexed_sketch(streams, sketch_name)):
        retired = _retire_d1(streams, sketch_name)
    changes = {**retired, **geometry_changes({**streams, **retired}, points_mm=points_mm, sketch_name=sketch_name)}
    if all(streams[name] == data for name, data in changes.items()):
        return source_bytes
    output = codec["rewrite_archive"](archive, changes, relocate=True)
    return omit_stale_thumbnails(codec, codec["parse_archive"](output))
