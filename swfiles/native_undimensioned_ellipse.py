# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the measured unconstrained 2024 Front Plane ellipse with no dimension records."""
from hashlib import sha256
from math import dist, hypot, isfinite
import re
from struct import unpack_from

from .native_body_position import HISTORY, PARTITION, codecs, require
from .native_counterbore_pmi import PMI
from .native_loose_display_defaults import prepare_empty_sketch_views
from .native_loose_ellipse import _STYLE, _bounds
from .native_loose_polyline import _DISPLAY, _EMPTY, _geometry_caches, _write
from .native_loose_principal_planes import source_plane
from .native_obround_thumbnails import omit_stale_thumbnails
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists


# Native first save, idle Save3 and rebuilt ellipse. The feature-local
# coordinates, checked model/feature serials and FILETIME are normalized.
_FIRST = "3f77483d92271869b5414614f40502c18e54672cab143b123a9ea931847bbb30"
_IDLE = "965a4166f89bd1f645c1cde1cce5d5ba8c8afe60cb6209c01a80cc3e6bdba88a"
_EDITED = "ae13898c7e095cd7a9a67c7e500ba8680edca97ced1b548610497933e761f3e1"
_TOL = 2e-13


def _profile(history, label, model_stamps=None):
    names = read_names(history)
    owners = {n.value: n for n in names if n.object_id is not None}
    name = owners.get(label)
    require(
        name is not None and name.object_id == 26
        and name.offset == max(n.offset for n in owners.values())
        and (name.offset - 24, "moProfileFeature_c") in read_classes(history)
        and not read_scalars(history, names, sw_version=17000)
        and source_plane(history) == "XY_Plane",
        "Expected the original terminal Front Plane ellipse without driving dimensions",
    )
    source = history[name.offset:]
    encoded = label.encode("utf-16le")
    name_end = 6 + len(encoded)
    require(
        len(source) == name_end + 1628 and source[2:5] == bytes.fromhex("fffeff")
        and source[5] == len(encoded) // 2 and source[6:name_end] == encoded,
        "Unexpected undimensioned ellipse feature extent",
    )
    tables = _record_lists(source)
    require(len(tables) == 1 and len(tables[0].points) == 6 and len(tables[0].curves) == 1,
            "Expected one ellipse and its six original points")
    curve = _curve_fields(source, tables[0].curves[0])
    require(curve is not None and unpack_from("<2H", source, curve) == (1, 1)
            and unpack_from("<5H", source, curve + 20) == (0, 2, 3, 4, 5),
            "Ellipse seam or axis reference changed")
    invariant = bytearray(source[name_end:])
    fields = []
    for point in tables[0].points:
        start = _record_fields(source, point)
        require(start is not None and unpack_from("<H", source, start)[0] == 0x1e,
                "Unrecognized ellipse point")
        offset = start + 2
        fields.append(name.offset + offset)
        local = offset - name_end
        invariant[local:local + 16] = bytes(16)
    update = unpack_from("<I", invariant, 40)[0]
    feature_generation = unpack_from("<I", invariant, 1608)[0]
    entity_serial = unpack_from("<I", invariant, 1358)[0]
    # The source sketch is the first and only authored feature. Direct
    # SOLIDWORKS edits advance its update stamp by two and its local generation
    # by one. The original stamp is also present in the global ModelStamps row.
    generation = feature_generation - 101
    require(generation >= 0 and update == 101 + 2*generation
            and entity_serial in (2 + 2*generation, 2 + 8*generation),
            "The ellipse feature and entity generations disagree")
    if model_stamps is not None:
        require(len(model_stamps) == 12
                and unpack_from("<II", model_stamps, 4) == (update+1, 101),
                "The ellipse and global model update stamps disagree")
    for start, size in ((40,4), (125,8), (1358,4), (1608,4)):
        invariant[start:start+size] = bytes(size)
    allowed = (_FIRST, _IDLE) if generation == 0 else (_EDITED,)
    require(sha256(invariant).hexdigest() in allowed,
            "The ellipse has unrecognized feature, relation or save records")
    points = tuple(unpack_from("<2d", history, offset) for offset in fields)
    return owners, fields, points


def rewrite_archive(original, *, center_mm, major_mm, minor_mm, axis, label):
    codec, _ = codecs()
    archive = codec["parse_archive"](original)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    require(sum(key.endswith("-ResolvedFeatures") for key in streams) == 1
            and sha256(streams[PARTITION]).hexdigest() == _EMPTY and PMI not in streams,
            "Expected a single configuration with zero bodies and no native dimensions")
    history = bytearray(streams[HISTORY])
    owners, fields, points = _profile(history, label, streams.get("ModelStamps", b""))
    center, seam, plus_major, plus_minor, minus_major, minus_minor = points
    a, b = dist(center, plus_major), dist(center, plus_minor)
    require(a > b > 0, "Original ellipse radii are invalid")
    u = tuple((p - c)/a for p, c in zip(plus_major, center))
    v = (-u[1], u[0])

    def point(x, y):
        return tuple(c + x*i + y*j for c, i, j in zip(center, u, v))

    require(all(dist(actual, wanted) < _TOL for actual, wanted in (
        (plus_minor, point(0, b)), (minus_minor, point(0, -b)), (minus_major, point(-a, 0)),
    )), "Original opposite ellipse apices disagree")
    delta = tuple(p-c for p, c in zip(seam, center))
    phase = (sum(x*y for x,y in zip(delta,u))/a, sum(x*y for x,y in zip(delta,v))/b)
    require(abs(hypot(*phase)-1) < 1e-10, "The stored seam is outside the ellipse")
    target = minor_mm / 1000
    require(isfinite(target) and 0 < target < a and abs(major_mm/1000-a) < _TOL
            and dist(tuple(x/1000 for x in center_mm), center) < _TOL and dist(axis, u) < _TOL,
            "Keep the ellipse center, major radius and major-axis direction")
    new_points = (center, point(a*phase[0], target*phase[1]), plus_major,
                  point(0, target), minus_major, point(0, -target))
    for field, before, after in zip(fields, points, new_points, strict=True):
        _write(history, field, before, after)
    display = bytearray(streams[_DISPLAY])
    entries = [match.end() for match in re.finditer(re.escape(_STYLE), display)]
    require(len(entries) == 1, "Expected one displayed native ellipse")
    base = entries[0]
    for offset, index in ((0,1), (24,1), (48,0), (144,0)):
        _write(display, base + offset, (*points[index], 0.), (*new_points[index], 0.))
    _write(display, base + 72, (*u, 0., *v, 0.), (*u, 0., *v, 0.))
    _write(display, base + 120, (a,b), (a,target))
    prepared, source_views = prepare_empty_sketch_views(streams, owners, display)
    changes = _geometry_caches(prepared, history, owners, display,
                               _bounds(center,a,b,u,v), _bounds(center,a,target,u,v), source_views=source_views)
    if abs(b-target) < _TOL:
        return original
    updated = codec["rewrite_archive"](archive, changes, relocate=True)
    return omit_stale_thumbnails(codec, codec["parse_archive"](updated))

