# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add the FIRST driving vertical or aligned dimension (D1) to a native SOLIDWORKS 2024 three-line loose sketch.

Same production path as the horizontal writer in native_loose_d1_create.py; only the measured records differ.
No donor .SLDPRT is read at run time: each kind's "undimensioned -> D1 added" records come from a bundled,
digest-guarded resource built once by tools/make_loose_dim_add.py from a SOLIDWORKS 2024 capture
(runs\\sw-dims-01: V-vertical, A-aligned; 12/12 ladders saved and cold-reopened in SOLIDWORKS).

Measured layout (identical for both kinds; the record class is sgPntPntVertDist or sgPntPntDist):
  the dimension selects sketch points 1 and 2 (the second segment, as measured; any other segment is refused);
  value at +0, +1198, +1222, +1286, +1302; endpoints +980/+1004 (start) and +1028/+1052 (end);
  callout +631 (x, y, z); unit normal toward the callout side at +924/+932; position along the measured direction
  +948 (fraction of the value); distance off the segment +956; unit measured direction +1118.
  vertical: direction (0, 1), normal (+-1, cos 90deg) by the callout side of the start point, drawn upwards only.
  aligned: direction (end - start) / length, normal = direction turned +90deg, flipped to the callout side.
Both A-aligned/A-aligned-b and V-vertical/V-vertical-b placements are reproduced bit for bit (tests).

GUARDED: Save As uses it only with the FreeWorks option NativeD1Create on (default on since d1default050).
"""
from hashlib import sha256
from io import BytesIO
import json
from math import hypot
import re
from struct import pack, pack_into, unpack_from
from zipfile import ZipFile

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, codecs, require
from .native_counterbore_pmi import PMI
from .native_fresh_loose_polyline import _semantic
from .native_loose_d1_create import (_TRIAL, _insert_pmi, _shown, _leaf, _log, _points, _texts, check_source,
                                     need, Refused)  # noqa: F401  (Refused is this module's refusal too)
from .native_loose_polyline import _DISPLAY, _LINE_STYLE, _geometry_caches, _write
from .native_loose_principal_planes import world
from .native_obround_thumbnails import omit_stale_thumbnails
from .sldtree.archive import read_names, read_scalars

KINDS = {   # kind -> (resource file, sha256, record class); tools/make_loose_dim_add.py on runs\sw-dims-01 <ladder> 00-source -> 01-added
    "vertical": ("loose-dim-vertical-add-2024-clean.bin",
                 "c5f9e594074d42d8bfaa917833c1d73e19b53500e2bf19b36b73502c6c0d44c2", b"sgPntPntVertDist"),
    "aligned": ("loose-dim-aligned-add-2024-clean.bin",
                "f005b7aea14e612643155f999a97f5867f2a5383faa01d1263cfca838d2e8a2c", b"sgPntPntDist"),
}
SEGMENT = 1                                 # measured: the second segment (sketch points 1 and 2)
_COPIES = (0, 1198, 1222, 1286, 1302)
_ENDS = (980, 1004, 1028, 1052)
_TRIPLE, _NORMAL, _FRAC, _OFFS = 631, 924, 948, 956
_DIRECTION = 1118                           # unit direction of the measured distance (x, y)
_OPERANDS = (43, 55)
_CFG_SHOWN = (878, 3990)                    # Config-0 shown value (inches) at both measured places after an add
_EPS = unpack_from("<d", bytes.fromhex("075c143326a6913c"))[0]   # cos(90deg) as SOLIDWORKS stores it


_CACHE = {}


def _resource(kind):
    if kind not in _CACHE:
        file, digest, _ = KINDS[kind]
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled %s dimension records changed" % kind)
        with ZipFile(BytesIO(data)) as z:
            delta = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                               for s, o, new, ctx, old in json.loads(z.read(n))]
                     for n in z.namelist() if n.startswith("delta/")}
            stage = {n[6:]: z.read(n) for n in z.namelist() if n.startswith("stage/")}
        _CACHE[kind] = delta, stage
    return _CACHE[kind]


def _transplant(src, hunks):
    """Apply the measured hunks by content anchors, as the horizontal writer does (same offset with a 16/12/8-byte
    left context, else a unique context).  One more case, needed once the sketch has moved or was saved in another
    session: a same-size edit of up to 8 bytes (flag byte after a moved coordinate, session stamp) or an insertion
    whose left context holds such a value is placed at its measured source offset when either the 4 bytes just before it or
    the 8 bytes before those agree (the other half being the moved coordinate or the neighbouring stamp)."""
    out, pos = bytearray(), 0
    for start, olen, new, ctx, old in hunks:
        at = None
        for n in (16, 12, 8):
            k = min(n, start, len(ctx))
            if src[start - k:start] == ctx[len(ctx) - k:]:
                at = start
                break
        if at is None and len(ctx) >= 12:
            found = [m.start() + len(ctx) for m in re.finditer(re.escape(ctx), src)]
            at = found[0] if len(found) == 1 else None
        if (at is None and start >= pos and (olen == len(new) <= 8 or olen == 0)
                and (src[start - 4:start] == ctx[-4:] or src[start - 16:start - 8] == ctx[-16:-8])):
            at = start
        need(at is not None and at >= pos, "a measured dimension record does not fit this source")
        out += src[pos:at]
        if olen == 1 and len(new) == 1 and src[at] != new[0] and src[at] != old[0]:
            new = bytes([(src[at] + new[0] - old[0]) & 255])      # counter in another session state: same increment
        out += new
        pos = at + olen
    return bytes(out + src[pos:])


def measure(kind, pts):
    """(value, start, end) the dimension measures on the measured segment, or Refused."""
    need(kind in KINDS, "unknown dimension kind %r" % (kind,))
    p, q = pts[SEGMENT], pts[SEGMENT + 1]
    if kind == "vertical":
        value = q[1] - p[1]
        need(value > 1e-9, "the vertical dimension was measured on a segment drawn upwards only")
    else:
        value = hypot(q[0] - p[0], q[1] - p[1])
        need(value > 1e-9, "zero-length segment")
    return value, p, q


def default_anchor_mm(kind, pts):
    value, p, q = measure(kind, pts)
    if kind == "vertical":     # as measured: right of the segment, half way up
        return (max(p[0], q[0]) * 1000 + 4.0, (p[1] + q[1]) / 2 * 1000, 0.1)
    dx, dy = (q[0] - p[0]) / value, (q[1] - p[1]) / value
    return (((p[0] + q[0]) / 2 - dy * 0.005) * 1000, ((p[1] + q[1]) / 2 + dx * 0.005) * 1000, 0.1)


def placement(kind, value, p, q, anchor):
    """(normal, fraction, offset) for a callout at anchor (m), as SOLIDWORKS stores them."""
    rx, ry = anchor[0] - p[0], anchor[1] - p[1]
    if kind == "vertical":
        return ((1.0 if rx >= 0 else -1.0), _EPS), ry / value, abs(rx)
    dx, dy = (q[0] - p[0]) / value, (q[1] - p[1]) / value
    nx, ny = -dy, dx
    if rx * nx + ry * ny < 0:
        nx, ny = -nx, -ny
    return (nx, ny), (rx * dx + ry * dy) / value, rx * nx + ry * ny


def _write_dim(rf, sc, kind, value, p, q, anchor_mm):
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80a7, SEGMENT), (0x80a7, SEGMENT + 1)],
         "the measured %s record does not select the second segment" % kind)
    for off in _COPIES:
        pack_into("<d", rf, sc + off, value)
    for off, pt in zip(_ENDS, (p, p, q, q)):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + _TRIPLE, *anchor)
    normal, frac, offs = placement(kind, value, p, q, anchor)
    pack_into("<2d", rf, sc + _NORMAL, *normal)
    pack_into("<d", rf, sc + _FRAC, frac)
    pack_into("<d", rf, sc + _OFFS, offs)
    # measured direction (unit, start -> end): SOLIDWORKS places the callout at start + fraction*value*direction +
    # offset*normal on open (sw-dims-fw-01 A-fw-moved-down showed this once the bundled direction was left stale)
    pack_into("<2d", rf, sc + _DIRECTION, *((0.0, 1.0) if kind == "vertical" else ((q[0] - p[0]) / value, (q[1] - p[1]) / value)))


def _fit_display(stage, pts):
    """The measured after-add display lists, re-fitted to the source sketch (lines and view bounds)."""
    history = stage[HISTORY]
    owners = {n.value: n for n in read_names(history) if n.object_id is not None}
    old = _points(history)
    need(len(old) == 4, "bundled display layout not recognised")
    display = bytearray(stage[_DISPLAY])
    at = [m for m in range(len(display)) if display.startswith(_LINE_STYLE, m)]
    need(len(at) == 3 and at[1] - at[0] == 107 and at[2] - at[1] == 107, "bundled display line roster changed")
    for i, pos in enumerate(a + len(_LINE_STYLE) for a in at):
        for j in (0, 1):
            _write(display, pos + 24 * j, world("XY_Plane", old[i + j]), world("XY_Plane", pts[i + j]))
    staged = {**stage, "Header2": stage[HEADER]}
    return _geometry_caches(staged, bytearray(history), owners, display, old, pts)[_DISPLAY]


def _validate(rf, kind, value, p, q):
    scalars = read_scalars(rf, read_names(rf), sw_version=17000)
    need(len(scalars) == 1 and scalars[0].object_id == 27 and unpack_from("<I", rf, scalars[0].offset + 35)[0] == 2,
         "new dimension records failed structural validation")
    sc = scalars[0].offset
    need(rf.find(KINDS[kind][2]) != -1 and rf.find(KINDS[kind][2]) < sc, "new dimension class missing")
    need(all(unpack_from("<d", rf, sc + o)[0] == value for o in _COPIES)
         and unpack_from("<2d", rf, sc + _ENDS[0]) == tuple(p) and unpack_from("<2d", rf, sc + _ENDS[2]) == tuple(q),
         "new dimension disagrees with the sketch")


def add_first_dim(source_bytes, kind, anchor_mm=None):
    """Return new archive bytes with one driving vertical or aligned D1 on the second segment."""
    delta, stage = _resource(kind)
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts = check_source(streams)
    value, p, q = measure(kind, pts)
    if anchor_mm is None:
        anchor_mm = default_anchor_mm(kind, pts)
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000)
    need(len(scalars) == 1, "the measured %s record did not fit this source" % kind)
    _write_dim(rf, scalars[0].offset, kind, value, p, q, anchor_mm)
    rf = bytes(rf)
    _validate(rf, kind, value, p, q)
    new = {HISTORY: rf, **_texts(streams, delta, value)}
    cfg = bytearray(new[CONFIG])
    hundredths = int(_shown(value) * 100)       # SOLIDWORKS stores n * 0.01 (0.35 -> 0.35000000000000003)
    for off in _CFG_SHOWN:
        pack_into("<d", cfg, off, hundredths * 0.01)
    new[CONFIG] = bytes(cfg)
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    new[_DISPLAY] = _fit_display(stage, pts)
    core = codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True))
    loaded = _insert_pmi(core, _semantic(_leaf(streams), label, value), codec)
    out = omit_stale_thumbnails(codec, loaded)
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(PMI in check and check[HISTORY] == rf, "output re-read failed")
    return out


def add_first_dim_file(source, target, kind, anchor_mm=None):
    """File wrapper: refuses to overwrite and writes nothing on refusal."""
    from pathlib import Path
    target = Path(target)
    need(not target.exists(), "refusing to overwrite " + str(target))
    data = add_first_dim(Path(source).read_bytes(), kind, anchor_mm)
    with target.open("xb") as f:
        f.write(data)
    return sha256(data).hexdigest()


# --------------------------------------------------------------------------- point-to-point first dimension (D1)
# Measured in runs\\sw-dims-05 on S1 (never dimensioned): P-hor-ends (horizontal, sketch points 0 and 2, callout
# 41,14) and P-vert-ends (vertical, points 0 and 3, callout 64,23); both 6/6 cold opens in SOLIDWORKS 2024.  The
# record is the first-dimension layout above (sgPntPntHorDist / sgPntPntVertDist, value +0 +1198 +1222 +1286 +1302,
# callout +631, normal +924, fraction +948, offset +956, ends +980/+1004 and +1028/+1052, direction +1118); its two
# operands select the points ((0x80a7, 0), (0x80a7, 2 or 3)) and its flag at +1174 differs from a line's (0x67 for
# the measured horizontal pair, 0x27 for the vertical).  Placement is measured from the first point:
#   horizontal: fraction (callout x - p x) / value, offset |callout y - p y|, normal (cos 90deg, +-1), direction (1, 0)
#   vertical:   fraction (callout y - p y) / value, offset |callout x - p x|, normal (+-1, cos 90deg), direction (0, 1)
# Only these point pairs are measured; any other pair is refused.
POINTS = {   # kind -> (resource file, sha256, record class, (first point, second point), sketch)
    "hor-points": ("loose-dim-hor-points-add-2024-clean.bin",
                   "8c16e4afc9036d734d28732b5a40caa0908c0418ca08f4229eb33906280c667f", b"sgPntPntHorDist", (0, 2), "lines"),
    "vert-points": ("loose-dim-vert-points-add-2024-clean.bin",
                    "0f9c15a728549da45a411660648bca32e056904ec9f420ad2a8de2b40aad8814", b"sgPntPntVertDist", (0, 3), "lines"),
    # the circle and arc sketch (sw-dims-05 P-hor-center / P-vert-center 00g -> 01): point 0 to the circle's center
    # (point 4).  As the diameter, these keep the source's own display list and take the dimension's entries as hunks.
    "hor-center": ("loose-dim-hor-center-add-2024-clean.bin",
                   "753f8384a82138729807096902bd3edfe2eebbe1421e1b2fa454fdf83ff2fab1", b"sgPntPntHorDist", (0, 4), "circle"),
    "vert-center": ("loose-dim-vert-center-add-2024-clean.bin",
                    "6d1dfada0269487d45721b744d5b29d09de2b1ccdbb65234a23aeae73f41cf62", b"sgPntPntVertDist", (0, 4), "circle"),
}


def _points_resource(kind):
    key = "points:" + kind
    if key not in _CACHE:
        file, digest = POINTS[kind][:2]
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled %s dimension records changed" % kind)
        with ZipFile(BytesIO(data)) as z:
            delta = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                               for s, o, new, ctx, old in json.loads(z.read(n))]
                     for n in z.namelist() if n.startswith("delta/")}
            stage = {n[6:]: z.read(n) for n in z.namelist() if n.startswith("stage/")}
        _CACHE[key] = delta, stage
    return _CACHE[key]


def point_pair(kind, i, j, sketch="lines"):
    """The measured kind for a horizontal or vertical distance between sketch points i and j (either order) on the
    three-line sketch ("lines") or the circle and arc sketch ("circle"), or Refused."""
    for name, (_, _, _, pair, where) in POINTS.items():
        if name.startswith(kind) and sorted((i, j)) == sorted(pair) and where == sketch:
            return name
    raise Refused("a %s distance between sketch points %d and %d is not measured yet" % (kind, i, j))


def measure_points(kind, pts):
    """(value, first point, second point) the point-to-point dimension measures, or Refused."""
    need(kind in POINTS, "unknown dimension kind %r" % (kind,))
    i, j = POINTS[kind][3]
    p, q = pts[i], pts[j]
    hor = kind.startswith("hor")
    value = (q[0] - p[0]) if hor else (q[1] - p[1])
    need(value > 1e-9, "the %s distance was measured with the second point %s of the first only"
         % ("horizontal" if hor else "vertical", "right" if hor else "above"))
    return value, p, q


def default_points_anchor_mm(kind, pts):
    """As measured: 6 mm below the first point, half way across (horizontal); 5 mm right of the right-most point,
    half way up (vertical)."""
    value, p, q = measure_points(kind, pts)
    if kind.startswith("hor"):
        return (p[0] * 1000 + value * 500, min(p[1], q[1]) * 1000 - 6.0, 0.1)
    return (max(p[0], q[0]) * 1000 + 5.0, p[1] * 1000 + value * 500, 0.1)


def points_placement(kind, value, p, anchor):
    rx, ry = anchor[0] - p[0], anchor[1] - p[1]
    if kind.startswith("hor"):
        return (_EPS, (1.0 if ry >= 0 else -1.0)), rx / value, abs(ry), (1.0, 0.0)
    return ((1.0 if rx >= 0 else -1.0), _EPS), ry / value, abs(rx), (0.0, 1.0)


def add_point_dim(source_bytes, kind, anchor_mm=None, value=None):
    """Return new archive bytes with one driving horizontal or vertical D1 between two sketch points of the
    measured never-dimensioned three-line sketch, or of the circle and arc sketch (point 0 to the circle's center).
    value, when given (FreeCAD's datum, m), must be the distance."""
    delta, stage = _points_resource(kind)
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    circle = POINTS[kind][4] == "circle"
    if circle:
        label, pts = check_circle_source(streams)
        need(len(pts) == 9, "a distance to the circle's center is measured on the circle and arc sketch only")
    else:
        label, pts = check_source(streams)
    dist, p, q = measure_points(kind, pts)
    need(value is None or abs(value - dist) < 1e-12, "the dimension must equal the sketch's distance")
    if anchor_mm is None:
        anchor_mm = default_points_anchor_mm(kind, pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000)
    need(len(scalars) == 1 and scalars[0].object_id == 27, "the measured %s record did not fit this source" % kind)
    sc = scalars[0].offset
    i, j = POINTS[kind][3]
    need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80a7, i), (0x80a7, j)],
         "the measured %s record does not select its points" % kind)
    for off in _COPIES:
        pack_into("<d", rf, sc + off, dist)
    for off, pt in zip(_ENDS, (p, p, q, q)):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + _TRIPLE, *anchor)
    normal, frac, offs, direction = points_placement(kind, dist, p, anchor)
    pack_into("<2d", rf, sc + _NORMAL, *normal)
    pack_into("<d", rf, sc + _FRAC, frac)
    pack_into("<d", rf, sc + _OFFS, offs)
    pack_into("<2d", rf, sc + _DIRECTION, *direction)
    if circle:
        from .native_body_position import LIGHTWEIGHT
        display = bytearray(_transplant(streams[_DISPLAY], delta[_DISPLAY]))
        r = circle_of(pts)[1]
        _circle_records_to_sketch(rf, display, sc, pts, _circle_ccw(streams[LIGHTWEIGHT], pts, r), copies=(), norm=None)
    rf = bytes(rf)
    need(rf.find(POINTS[kind][2]) != -1 and _same_points(_points(rf), pts), "new dimension disagrees with the sketch")
    new = {HISTORY: rf, **_texts(streams, delta, dist)}
    cfg = bytearray(new[CONFIG])
    for off in _CFG_SHOWN:
        pack_into("<d", cfg, off, int(_shown(dist) * 100) * 0.01)
    new[CONFIG] = bytes(cfg)
    if circle:      # as the diameter (C-circle-arc 01): model header view box and plane views to the whole extent
        hdr = bytearray(_log(streams[HEADER], label))
        need(len(hdr) >= 160, "model header too short")
        hdr[len(hdr) - 160:len(hdr) - 80] = streams[LIGHTWEIGHT][4:84]
        new[HEADER] = new["Header2"] = bytes(hdr)
        new[LIGHTWEIGHT] = _circle_plane_views(streams[LIGHTWEIGHT], pts)
        new[_DISPLAY] = bytes(display)
    else:
        new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
        new[_DISPLAY] = _fit_display(stage, pts)
    core = codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True))
    loaded = _insert_pmi(core, _semantic(_leaf(streams), label, dist), codec)
    out = omit_stale_thumbnails(codec, loaded)
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(PMI in check and check[HISTORY] == rf, "output re-read failed")
    return out


# --------------------------------------------------------------------------- second dimension (D2) next to a live D1
# Measured in runs\sw-dims-01: H2-second-horizontal (horizontal D2 on the third segment) and M-mixed-D2-D3 step 01
# (vertical D2 on the second segment), both on S2 (S1 + its driving horizontal D1, ID 27, PMI object 10).
# The D2 parameter record follows D1's (ID 28, PMI object 11); its display record follows D1's display, so the
# fields sit further from the scalar than in a first dimension: value +0, +2663, +2687, +2729, +2745; callout +2120;
# normal +2389/+2397; fraction +2413; offset +2421; endpoints +2445/+2469 (start), +2493/+2517 (end).
# horizontal: direction (1, 0), normal (cos 90deg, +-1) by the callout side of the start point (as the first D1).
SECOND = {   # kind -> (resource file, sha256, record class, segment)
    "second-horizontal": ("loose-dim-h2-add-2024-clean.bin", "9cd1796964a60a0a8959b1f9218742311afa1a7cc999749d276e6c30e45e890c", b"sgPntPntHorDist", 2),
    "second-vertical": ("loose-dim-v2-add-2024-clean.bin", "c9bb68f9eab2f152bf16daf064e2aff0f1bbf91fdd5f3008e211d2caeff4bf01", b"sgPntPntVertDist", 1),
}
_D2_COPIES = (0, 2663, 2687, 2729, 2745)
_D2_ENDS = (2445, 2469, 2493, 2517)
_D2_TRIPLE, _D2_NORMAL, _D2_FRAC, _D2_OFFS = 2120, 2389, 2413, 2421


def _second_resource(kind):
    key = "2:" + kind
    if key not in _CACHE:
        file, digest, _, _ = SECOND[kind]
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled %s dimension records changed" % kind)
        with ZipFile(BytesIO(data)) as z:
            delta = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                               for s, o, new, ctx, old in json.loads(z.read(n))]
                     for n in z.namelist() if n.startswith("delta/")}
            stage = {n[6:]: z.read(n) for n in z.namelist() if n.startswith("stage/")}
        _CACHE[key] = delta, stage
    return _CACHE[key]


def check_second_source(streams):
    """(label, points, D1 PMI row) when the source is the measured S2 state: one live driving horizontal D1 (ID 27,
    first segment, PMI object 10) on the three-line loose sketch, nothing retired."""
    rf = streams.get(HISTORY)
    need(rf is not None and PMI in streams, "the sketch has no driving D1")
    need(rf.count(b"sgLineHandle") == 1 and rf.count(b"moProfileFeature_c") == 1, "unsupported sketch record roster")
    scalars = read_scalars(rf, read_names(rf), sw_version=17000)
    need(len(scalars) == 1 and scalars[0].object_id == 27 and unpack_from("<I", rf, scalars[0].offset + 35)[0] == 2,
         "source is not the measured one-live-D1 state")
    need(rf.count(b"sgPntPntHorDist") == 1 and not any(c in rf for c in (b"sgPntPntVertDist", b"sgPntPntDist\x00", b"sgAnglDim")),
         "source D1 is not the measured horizontal dimension")
    sc = scalars[0].offset
    need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80a7, 0), (0x80a7, 1)],
         "source D1 does not measure the first segment")
    from .native_patterned_pmi import read_hash_rows
    rows = read_hash_rows(streams[PMI])
    need(len(rows) == 1 and b"<objID=10>" in rows[0][1] and b"D1@" in rows[0][1], "unexpected semantic rows for D1")
    pts = _points(rf)
    need(len(pts) == 4, "expected exactly four sketch points")
    from .native_cylinder_2024_records import _length_format
    from .sldtree.archive import read_classes
    unit, places = _length_format(streams[CONFIG], read_classes(streams[CONFIG]))
    need((unit, places) == (0.0254, 2), "document display units differ from the measured inch/2-place layout")
    from .native_loose_d1_create import _label
    return _label(rf), pts, rows[0]


def _second_measure(kind, pts):
    seg = SECOND[kind][3]
    p, q = pts[seg], pts[seg + 1]
    value = (q[0] - p[0]) if kind == "second-horizontal" else (q[1] - p[1])
    need(value > 1e-9, "the %s dimension was measured on a segment drawn %s only"
         % (kind, "left to right" if kind == "second-horizontal" else "upwards"))
    return value, p, q


def default_second_anchor_mm(kind, pts):
    value, p, q = _second_measure(kind, pts)
    if kind == "second-horizontal":   # as measured: above the segment, at three sevenths
        return ((p[0] + 3 / 7 * value) * 1000, (max(p[1], q[1]) + 0.004) * 1000, 0.1)
    return default_anchor_mm("vertical", [pts[0], p, q, pts[3]])


def _second_placement(kind, value, p, q, anchor):
    rx, ry = anchor[0] - p[0], anchor[1] - p[1]
    if kind == "second-horizontal":
        return (_EPS, (1.0 if ry >= 0 else -1.0)), rx / value, abs(ry)
    return placement("vertical", value, p, q, anchor)


def _d2_texts(streams, delta, value):
    shown = _shown(value)
    cfg = bytearray(_transplant(streams[CONFIG], delta[CONFIG]))
    for off in _CFG_SHOWN:
        pack_into("<d", cfg, off, int(shown * 100) * 0.01)
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D2">([.0-9]+)</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    return {CONFIG: bytes(cfg), KEYWORDS: key[:m[0].start(1)] + format(shown, "f").encode() + key[m[0].end(1):]}


def _d2_semantic(leaf, label, value, d1_row, kind=b"Linear"):
    from uuid import NAMESPACE_URL, uuid5
    from .native_counterbore_pmi import caption_string
    from .native_patterned_pmi import _database, _dimension
    name = ("D2@" + label).encode()
    row = _dimension(name, kind, value, b"<DIM>", 0, 11)
    local = caption_string(b"<objID=11>")
    qualified = ("<objID=11><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    key = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=11" % (leaf, name.decode()))).encode("ascii")
    return _database((d1_row, (key, row.replace(local, caption_string(qualified)))))


def add_second_dim(source_bytes, kind, anchor_mm=None):
    """Return new archive bytes with a driving D2 (second horizontal on the third segment, or vertical on the second
    segment) next to the source's live horizontal D1."""
    need(kind in SECOND, "unknown second dimension kind %r" % (kind,))
    delta, stage = _second_resource(kind)
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts, d1_row = check_second_source(streams)
    value, p, q = _second_measure(kind, pts)
    if anchor_mm is None:
        anchor_mm = default_second_anchor_mm(kind, pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = sorted(read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000), key=lambda s: s.offset)
    need([s.object_id for s in scalars] == [27, 28], "the measured %s record did not fit this source" % kind)
    d1, sc = scalars[0], scalars[1].offset
    need(d1.value == unpack_from("<d", streams[HISTORY], read_scalars(streams[HISTORY], read_names(streams[HISTORY]),
                                                                       sw_version=17000)[0].offset)[0],
         "D1 changed while adding D2")
    seg = SECOND[kind][3]
    need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80a7, seg), (0x80a7, seg + 1)],
         "the measured %s record does not select its segment" % kind)
    for off in _D2_COPIES:
        pack_into("<d", rf, sc + off, value)
    for off, pt in zip(_D2_ENDS, (p, p, q, q)):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + _D2_TRIPLE, *anchor)
    normal, frac, offs = _second_placement(kind, value, p, q, anchor)
    pack_into("<2d", rf, sc + _D2_NORMAL, *normal)
    pack_into("<d", rf, sc + _D2_FRAC, frac)
    pack_into("<d", rf, sc + _D2_OFFS, offs)
    rf = bytes(rf)
    need(rf.find(SECOND[kind][2]) != -1 and _same_points(_points(rf), pts), "new dimension disagrees with the sketch")
    new = {HISTORY: rf, **_d2_texts(streams, delta, value)}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    new[_DISPLAY] = _fit_display(stage, pts)
    new[PMI] = _d2_semantic(_leaf(streams), label, value, d1_row)
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


# --------------------------------------------------------------------------- a second horizontal D2 re-added after its delete
# Measured in runs\sw-dims-01 H2-second-horizontal: 04-hor2-deleted (live D1 ID 27, D2 retired ID 28) ->
# 05-hor2-readded (callout 55,33, as first added) -> 06 (D2 8 -> 7.5).  The re-added D2 is ID 29, named D2, 141 bytes
# after the retired one, in the D2 layout of add_second_dim; D1's fields follow the newest scalar (as with any D2);
# semantic rows D1 (object 10) and D2 (object 12); Config-0 shows D2 at its two measured places.  Only the second
# horizontal re-added is measured.
SECOND_READD = ("loose-dim-h2-readd-2024.bin", "e4058aa86deebc5c93c8e9dd5b4ee52226baf72d5cd3071c42ab2269a93026bd")


def deleted_second_kind(source_bytes):
    """'second-horizontal' when the sketch has its live horizontal D1 and the second horizontal D2 deleted in
    SOLIDWORKS (H2-second-horizontal 04), else None."""
    try:
        streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](source_bytes).streams.items()}
        rf = streams.get(HISTORY, b"")
        if not (PMI in streams and rf.count(b"sgLineHandle") == 1 and rf.count(b"moProfileFeature_c") == 1):
            return None
        scalars = sorted(read_scalars(rf, read_names(rf), sw_version=17000), key=lambda s: s.offset)
        if not ([s.object_id for s in scalars] == [27, 28]
                and [unpack_from("<I", rf, s.offset + 35)[0] for s in scalars] == [2, _RETIRED]
                and rf.count(b"sgPntPntHorDist") == 1
                and not any(c in rf for c in (b"sgPntPntVertDist", b"sgPntPntDist\x00", b"sgAnglDim"))
                and [unpack_from("<HH", rf, scalars[0].offset + o) for o in _OPERANDS] == [(0x80a7, 0), (0x80a7, 1)]
                and [unpack_from("<HH", rf, scalars[1].offset + o) for o in _OPERANDS] == [(0x80a7, 2), (0x80a7, 3)]
                and len(_points(rf)) == 4):
            return None
        return "second-horizontal"
    except (Refused, ValueError, KeyError):
        return None


def readd_second_dim(source_bytes, kind="second-horizontal", anchor_mm=None, value=None):
    """Return new archive bytes with the deleted second horizontal D2 added again next to the live D1 (ID 29, object
    12), the way SOLIDWORKS re-adds it.  value, when given (m), must be what it measures on the third line."""
    from uuid import NAMESPACE_URL, uuid5
    from .native_counterbore_pmi import caption_string
    from .native_loose_d1_create import _label
    from .native_patterned_pmi import _database, _dimension, read_hash_rows
    need(kind == "second-horizontal", "only the second horizontal dimension's re-add is measured")
    need(deleted_second_kind(source_bytes) == kind, "expected a live D1 and the second horizontal D2 deleted")
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    rows = read_hash_rows(streams[PMI])
    need(len(rows) == 1 and b"<objID=10>" in rows[0][1] and b"D1@" in rows[0][1], "unexpected semantic rows for D1")
    label, pts = _label(streams[HISTORY]), _points(streams[HISTORY])
    measured, p, q = _second_measure(kind, pts)
    need(value is None or abs(value - measured) < 1e-12, "the dimension does not measure the third line")
    if anchor_mm is None:
        anchor_mm = default_second_anchor_mm(kind, pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    before = sorted(read_scalars(streams[HISTORY], read_names(streams[HISTORY]), sw_version=17000), key=lambda s: s.offset)
    file, digest = SECOND_READD
    if "readd:h2" not in _CACHE:
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled re-added D2 records changed")
        with ZipFile(BytesIO(data)) as z:
            _CACHE["readd:h2"] = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                                            for s, o, new, ctx, old in json.loads(z.read(n))]
                                  for n in z.namelist() if n.startswith("delta/")}
    delta = _CACHE["readd:h2"]
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = sorted(read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000), key=lambda s: s.offset)
    need([s.object_id for s in scalars] == [27, 28, 29] and [s.offset for s in scalars[:2]] == [b.offset for b in before]
         and scalars[2].offset - scalars[1].offset == _READD_STEP
         and [unpack_from("<I", rf, s.offset + 35)[0] for s in scalars] == [2, _RETIRED, 2]
         and scalars[0].value == before[0].value, "the measured D2 record did not fit this source")
    names = {n.offset: n.value for n in read_names(bytes(rf))}
    need(names.get(scalars[2].name_offset) == "D2", "unexpected name of the re-added dimension")
    sc = scalars[2].offset
    seg = SECOND[kind][3]
    need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80a7, seg), (0x80a7, seg + 1)],
         "the measured D2 record does not select its segment")
    for off in _D2_COPIES:
        pack_into("<d", rf, sc + off, measured)
    for off, pt in zip(_D2_ENDS, (p, p, q, q)):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + _D2_TRIPLE, *anchor)
    normal, frac, offs = _second_placement(kind, measured, p, q, anchor)
    pack_into("<2d", rf, sc + _D2_NORMAL, *normal)
    pack_into("<d", rf, sc + _D2_FRAC, frac)
    pack_into("<d", rf, sc + _D2_OFFS, offs)
    rf = bytes(rf)
    need(_same_points(_points(rf), pts), "the re-added dimension disagrees with the sketch")
    name = ("D2@" + label).encode()
    row = _dimension(name, b"Linear", measured, b"<DIM>", 0, 12)
    local = caption_string(b"<objID=12>")
    qualified = ("<objID=12><config Name=Default,ID=0><component Name=" + _leaf(streams) + ">").encode()
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    pkey = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=12" % (_leaf(streams), name.decode()))).encode("ascii")
    new = {HISTORY: rf, **_d2_texts(streams, delta, measured), _DISPLAY: _transplant(streams[_DISPLAY], delta[_DISPLAY]),
           PMI: _database((rows[0], (pkey, row.replace(local, caption_string(qualified)))))}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


# --------------------------------------------------------------------------- third dimension (D3) next to D1 and D2
# Measured in runs\sw-dims-01 M-mixed-D2-D3 01 -> 02 (S2 + vertical D2 on the second segment, then an aligned D3 on
# the third segment, callout 57.47,32.1; 0 failed verdicts).  D3 is ID 29, class sgPntPntDist, PMI object 12, semantic
# kind Linear; its parameter record follows D2's (157 bytes on) and its display record follows D2's display, so D2's
# display fields sit 157 bytes further on (moved by the transplant).  Offsets from D3's scalar: value +0, +4106, +4130,
# +4172, +4188; callout +3563; normal +3832/+3840 (the line's direction turned +90deg, flipped to the callout side);
# fraction +3856; offset +3864; endpoints +3888/+3912 (start) and +3936/+3960 (end); unit direction +4026.
# Config-0 shows D3 at +878 and +3990 (the last added dimension, as for D2); D2's callout z becomes 0 (as SOLIDWORKS
# re-placed D1's callout when the radius was added).  Only this order is measured: D1
# horizontal (first segment), D2 vertical (second), D3 aligned (third); any other is refused.
THIRD = {   # kind -> (resource file, sha256, record class, segment)
    "third-aligned": ("loose-dim-a3-add-2024-clean.bin", "cb36f230f2a92dc957c30282a071d9bda7a68b281e93db054fe43bf3b3ccb06e",
                      b"sgPntPntDist\x00", 2),
}
_D3_COPIES = (0, 4106, 4130, 4172, 4188)
_D3_ENDS = (3888, 3912, 3936, 3960)
_D3_TRIPLE, _D3_NORMAL, _D3_FRAC, _D3_OFFS, _D3_DIRECTION = 3563, 3832, 3856, 3864, 4026
_D3_CAPTURED_D2 = 7156          # D2's scalar in the measured source (M-mixed-D2-D3 01)


def _third_resource(kind):
    key = "3:" + kind
    if key not in _CACHE:
        file, digest, _, _ = THIRD[kind]
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled %s dimension records changed" % kind)
        with ZipFile(BytesIO(data)) as z:
            delta = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                               for s, o, new, ctx, old in json.loads(z.read(n))]
                     for n in z.namelist() if n.startswith("delta/")}
            stage = {n[6:]: z.read(n) for n in z.namelist() if n.startswith("stage/")}
        _CACHE[key] = delta, stage
    return _CACHE[key]


def check_third_source(streams):
    """(label, points, [D1 row, D2 row]) when the source is the measured state: a live driving horizontal D1 (ID 27,
    first segment, PMI object 10) and a live driving vertical D2 (ID 28, second segment, PMI object 11) on the
    three-line loose sketch, nothing retired."""
    rf = streams.get(HISTORY)
    need(rf is not None and PMI in streams, "the sketch has no driving D1")
    need(rf.count(b"sgLineHandle") == 1 and rf.count(b"moProfileFeature_c") == 1, "unsupported sketch record roster")
    scalars = sorted(read_scalars(rf, read_names(rf), sw_version=17000), key=lambda s: s.offset)
    need([s.object_id for s in scalars] == [27, 28]
         and all(unpack_from("<I", rf, s.offset + 35)[0] == 2 for s in scalars),
         "source is not the measured live D1 + D2 state")
    need(rf.count(b"sgPntPntHorDist") == 1 and rf.count(b"sgPntPntVertDist") == 1
         and not any(c in rf for c in (b"sgPntPntDist\x00", b"sgAnglDim")),
         "source D1/D2 are not the measured horizontal and vertical dimensions")
    need([unpack_from("<HH", rf, scalars[0].offset + o) for o in _OPERANDS] == [(0x80a7, 0), (0x80a7, 1)]
         and [unpack_from("<HH", rf, scalars[1].offset + o) for o in _OPERANDS] == [(0x80a7, 1), (0x80a7, 2)],
         "source D1/D2 do not measure the first and second segments")
    label = {n.offset: n.value for n in read_names(rf)}
    need([label.get(s.name_offset) for s in scalars] == ["D1", "D2"], "unexpected dimension names")
    from .native_patterned_pmi import read_hash_rows
    rows = read_hash_rows(streams[PMI])
    by = {}
    for row in rows:
        for obj, name in ((10, b"D1@"), (11, b"D2@")):
            if b"<objID=%d>" % obj in row[1] and name in row[1]:
                by[obj] = row
    need(len(rows) == 2 and set(by) == {10, 11}, "unexpected semantic rows for D1/D2")
    pts = _points(rf)
    need(len(pts) == 4, "expected exactly four sketch points")
    from .native_cylinder_2024_records import _length_format
    from .sldtree.archive import read_classes
    unit, places = _length_format(streams[CONFIG], read_classes(streams[CONFIG]))
    need((unit, places) == (0.0254, 2), "document display units differ from the measured inch/2-place layout")
    from .native_loose_d1_create import _label
    return _label(rf), pts, [by[10], by[11]]


def default_third_anchor_mm(kind, pts):
    p, q = pts[2], pts[3]
    return default_anchor_mm("aligned", [pts[0], p, q, pts[3]])


def _d3_texts(streams, delta, value):
    shown = _shown(value)
    cfg = bytearray(_transplant(streams[CONFIG], delta[CONFIG]))
    for off in _CFG_SHOWN:
        pack_into("<d", cfg, off, int(shown * 100) * 0.01)
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D3">([.0-9]+)</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    text = format(shown, "f")
    if "." in text:     # SOLIDWORKS writes the shown value without trailing zeros (M-mixed-D2-D3 02: 0.3)
        text = text.rstrip("0").rstrip(".") or "0"
    return {CONFIG: bytes(cfg), KEYWORDS: key[:m[0].start(1)] + text.encode() + key[m[0].end(1):]}


def _d3_semantic(leaf, label, value, rows, kind=b"Linear"):
    from uuid import NAMESPACE_URL, uuid5
    from .native_counterbore_pmi import caption_string
    from .native_patterned_pmi import _database, _dimension
    name = ("D3@" + label).encode()
    row = _dimension(name, kind, value, b"<DIM>", 0, 12)
    local = caption_string(b"<objID=12>")
    qualified = ("<objID=12><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    key = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=12" % (leaf, name.decode()))).encode("ascii")
    return _database((rows[0], rows[1], (key, row.replace(local, caption_string(qualified)))))


def add_third_dim(source_bytes, kind="third-aligned", anchor_mm=None):
    """Return new archive bytes with a driving aligned D3 on the third segment next to the source's live horizontal
    D1 (first segment) and vertical D2 (second segment)."""
    need(kind in THIRD, "unknown third dimension kind %r" % (kind,))
    delta, stage = _third_resource(kind)
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts, rows = check_third_source(streams)
    seg = THIRD[kind][3]
    p, q = pts[seg], pts[seg + 1]
    value = hypot(q[0] - p[0], q[1] - p[1])
    need(value > 1e-9, "zero-length segment")
    if anchor_mm is None:
        anchor_mm = default_third_anchor_mm(kind, pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    before = sorted(read_scalars(streams[HISTORY], read_names(streams[HISTORY]), sw_version=17000), key=lambda s: s.offset)
    # On that save SOLIDWORKS also put D2's callout on the sketch plane (its z 0.1 mm -> 0, the 8-byte hunk at D2's
    # callout z).  Its context is D2's callout x, y, which differ on any other sketch: the z is set here instead.
    src = bytearray(streams[HISTORY])
    z_at = before[1].offset + _D2_TRIPLE + 16
    hunks = [h for h in delta[HISTORY] if not (h[1] == 8 and h[0] == _D3_CAPTURED_D2 + _D2_TRIPLE + 16)]
    need(len(hunks) == len(delta[HISTORY]) - 1, "the bundled %s records changed" % kind)
    pack_into("<d", src, z_at, 0.0)
    rf = bytearray(_transplant(bytes(src), hunks))
    scalars = sorted(read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000), key=lambda s: s.offset)
    need([s.object_id for s in scalars] == [27, 28, 29], "the measured %s record did not fit this source" % kind)
    need([s.value for s in scalars[:2]] == [s.value for s in before], "D1 or D2 changed while adding D3")
    sc = scalars[2].offset
    need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80a7, seg), (0x80a7, seg + 1)],
         "the measured %s record does not select its segment" % kind)
    for off in _D3_COPIES:
        pack_into("<d", rf, sc + off, value)
    for off, pt in zip(_D3_ENDS, (p, p, q, q)):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + _D3_TRIPLE, *anchor)
    normal, frac, offs = placement("aligned", value, p, q, anchor)
    pack_into("<2d", rf, sc + _D3_NORMAL, *normal)
    pack_into("<d", rf, sc + _D3_FRAC, frac)
    pack_into("<d", rf, sc + _D3_OFFS, offs)
    pack_into("<2d", rf, sc + _D3_DIRECTION, (q[0] - p[0]) / value, (q[1] - p[1]) / value)
    rf = bytes(rf)
    need(rf.count(THIRD[kind][2]) == 1 and _same_points(_points(rf), pts), "new dimension disagrees with the sketch")
    new = {HISTORY: rf, **_d3_texts(streams, delta, value)}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    new[_DISPLAY] = _fit_display(stage, pts)
    new[PMI] = _d3_semantic(_leaf(streams), label, value, rows)
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


def _same_points(a, b):
    return [tuple(p) for p in a] == [tuple(p) for p in b]


# --------------------------------------------------------------------------- first angle between the first two lines
# Measured in runs\sw-dims-01 G-angular (callout in the sector from the first line's direction to the second line,
# 56.31 deg) and G-angular-b (callout in the sector from the second line to the first line reversed, 123.69 deg),
# both on S1.  Record class sgAnglDim / moAngleParameter_c; offsets from the scalar:
#   value +0, +1221, +1285, +1301; callout +630; unit vector vertex -> callout +923; its length +955;
#   endpoints +979 (point 0), +1003 (vertex), +1027 (point 2), +1051 (vertex), +1075 (vertex: SOLIDWORKS re-saves it
#   with the moved vertex, sw-dims-fw-03 G-fw-moved-a/b; dimangle050 left the captured one there);
#   sector rays +1644 and +1668 (x, y, z), their extents along each ray +1692/+1700 and +1708/+1716.
#   "a": rays (first line direction, second line direction), extents (-first length, 0), (0, second length)
#   "b": rays (second line direction, -first line direction), extents (0, second length), (-0, first length)
ANGLE = {"a": ("loose-dim-angle-a-add-2024-clean.bin", "e1c5fb82ebddb3d65b8e472892ecaa0506d0dae0fe7d49f442b5c2488e228d2a"),
         "b": ("loose-dim-angle-b-add-2024-clean.bin", "eddf83666bfed369d9a6c306abba2693913d4b79bed9cadfec12bb2c1c4cf36d")}
_A_COPIES = (0, 1221, 1285, 1301)
_A_TRIPLE, _A_UNIT, _A_DIST = 630, 923, 955
_A_ENDS = (979, 1003, 1027, 1051, 1075)   # point 0, vertex, point 2, vertex, vertex
_A_RAYS, _A_EXTENTS = (1644, 1668), 1692


def _angle_resource(variant):
    key = "angle:" + variant
    if key not in _CACHE:
        file, digest = ANGLE[variant]
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled angle dimension records changed")
        with ZipFile(BytesIO(data)) as z:
            delta = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                               for s, o, new, ctx, old in json.loads(z.read(n))]
                     for n in z.namelist() if n.startswith("delta/")}
            stage = {n[6:]: z.read(n) for n in z.namelist() if n.startswith("stage/")}
        _CACHE[key] = delta, stage
    return _CACHE[key]


def angle_sectors(pts):
    """((value a, value b), first line direction, second line direction, lengths) for the corner at point 1."""
    from math import atan2, pi
    (x0, y0), (x1, y1), (x2, y2) = pts[0], pts[1], pts[2]
    la, lb = hypot(x1 - x0, y1 - y0), hypot(x2 - x1, y2 - y1)
    need(la > 1e-9 and lb > 1e-9, "zero-length segment")
    da, db = ((x1 - x0) / la, (y1 - y0) / la), ((x2 - x1) / lb, (y2 - y1) / lb)
    theta = atan2(da[0] * db[1] - da[1] * db[0], da[0] * db[0] + da[1] * db[1])
    need(1e-6 < theta < pi - 1e-6, "the angle was measured where the second line turns left from the first only")
    return (theta, pi - theta), da, db, (la, lb)


def _angle_variant(pts, anchor):
    from math import atan2, pi
    (a, b), da, db, _ = angle_sectors(pts)
    rx, ry = anchor[0] - pts[1][0], anchor[1] - pts[1][1]
    need(hypot(rx, ry) > 1e-9, "the angle callout is on the corner")
    phi = atan2(da[0] * ry - da[1] * rx, da[0] * rx + da[1] * ry)       # from the first line's direction, ccw
    if 0 < phi < a:
        return "a"
    if a < phi < pi:
        return "b"
    raise Refused("the angle callout is outside the two measured sectors (between the lines, on the inside of the turn)")


def default_angle_anchor_mm(pts, value=None):
    """6 mm from the corner on the bisector of the sector whose angle is value (the smaller sector when None)."""
    from math import cos, sin, atan2
    (a, b), da, db, _ = angle_sectors(pts)
    variant = "a" if value is None or abs(value - a) <= abs(value - b) else "b"
    start = atan2(da[1], da[0]) if variant == "a" else atan2(db[1], db[0])
    mid = start + (a if variant == "a" else b) / 2
    return ((pts[1][0] + 0.006 * cos(mid)) * 1000, (pts[1][1] + 0.006 * sin(mid)) * 1000, 0.1)


def _angle_text(value):
    from math import degrees
    from decimal import Decimal, ROUND_HALF_UP
    shown = Decimal(repr(degrees(value))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    text = format(shown, "f").rstrip("0").rstrip(".")
    return (text + "°").encode("utf-8")


def _angle_semantic(leaf, label, value):
    from uuid import NAMESPACE_URL, uuid5
    from .native_counterbore_pmi import caption_string
    from .native_patterned_pmi import _database, _dimension
    name = ("D1@" + label).encode()
    row = _dimension(name, b"Angle", value, b"<DIM>", 0, 10)
    local = caption_string(b"<objID=10>")
    qualified = ("<objID=10><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    key = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=10" % (leaf, name.decode()))).encode("ascii")
    return _database(((key, row.replace(local, caption_string(qualified))),))


def _write_angle(rf, sc, pts, anchor, variant, angle):
    """The first angle's fields (value copies, ends, callout, sector rays and extents) for the corner at point 1."""
    _, da, db, (la, lb) = angle_sectors(pts)
    for off in _A_COPIES:
        pack_into("<d", rf, sc + off, angle)
    for off, pt in zip(_A_ENDS, (pts[0], pts[1], pts[2], pts[1], pts[1]), strict=True):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + _A_TRIPLE, *anchor)
    rx, ry = anchor[0] - pts[1][0], anchor[1] - pts[1][1]
    dist = hypot(rx, ry)
    pack_into("<2d", rf, sc + _A_UNIT, rx / dist, ry / dist)
    pack_into("<d", rf, sc + _A_DIST, dist)
    if variant == "a":
        rays, extents = ((da[0], da[1], 0.0), (db[0], db[1], 0.0)), (-la, 0.0, 0.0, lb)
    else:
        rays, extents = ((db[0], db[1], 0.0), (-da[0], -da[1], -0.0)), (0.0, lb, -0.0, la)
    for off, ray in zip(_A_RAYS, rays):
        pack_into("<3d", rf, sc + off, *ray)
    pack_into("<4d", rf, sc + _A_EXTENTS, *extents)


def add_first_angle(source_bytes, anchor_mm=None, value=None):
    """Return new archive bytes with one driving angle D1 between the first two lines of a never-dimensioned
    measured loose sketch.  The sector (and so the value) follows the callout, as in SOLIDWORKS; value, when given,
    must equal that sector's angle (FreeCAD's datum) and picks the default callout."""
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts = check_source(streams)
    (va, vb), da, db, (la, lb) = angle_sectors(pts)
    if anchor_mm is None:
        anchor_mm = default_angle_anchor_mm(pts, value)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    variant = _angle_variant(pts, anchor)
    angle = va if variant == "a" else vb
    need(value is None or abs(value - angle) < 1e-9, "the angle does not match the callout's sector")
    delta, stage = _angle_resource(variant)
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000)
    need(len(scalars) == 1 and scalars[0].object_id == 27, "the measured angle record did not fit this source")
    sc = scalars[0].offset
    need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80b2, 0), (0x80b2, 1)],
         "the measured angle record does not select the first two lines")
    _write_angle(rf, sc, pts, anchor, variant, angle)
    rf = bytes(rf)
    need(_same_points(_points(rf), pts) and rf.count(b"sgAnglDim") == 1, "new angle disagrees with the sketch")
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D1">([.0-9]+)\xc2\xb0</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    new = {HISTORY: rf, CONFIG: _transplant(streams[CONFIG], delta[CONFIG]),
           KEYWORDS: key[:m[0].start(1)] + _angle_text(angle) + key[m[0].end(0) - len(b"</Dimension>"):]}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    new[_DISPLAY] = _fit_display(stage, pts)
    core = codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True))
    loaded = _insert_pmi(core, _angle_semantic(_leaf(streams), label, angle), codec)
    out = omit_stale_thumbnails(codec, loaded)
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(PMI in check and check[HISTORY] == rf, "output re-read failed")
    return out


# --------------------------------------------------------------------------- a first dimension re-added after its delete
# Measured in runs\sw-dims-01 V-vertical, A-aligned and G-angular: 03-*-deleted -> 04-*-readded (same callout as the
# first add) -> 05 (edited).  SOLIDWORKS keeps the deleted dimension as a retired record (ID 27, status 0x10002) and
# writes the re-added one as ID 28, named D1, 141 bytes after it, in the first dimension's own layout (the offsets of
# add_first_dim / add_first_angle); the semantic table keeps one row, now object 11.  Config-0 keeps the deleted
# dimension's shown value (only two counters change).  Only the same kind re-added (vertical, aligned, or the angle
# in its measured sector "a") is measured; anything else stays refused.
FIRST_READD = {
    "vertical": ("loose-dim-vertical-readd-2024.bin", "af09f29ae442de9d683bb42df85616074344d5953d49ac7a86b3ae36276de5ba"),
    "aligned": ("loose-dim-aligned-readd-2024.bin", "c5caae51f954a977f60bceec3d57cd0aa191160ab6e3e20c0fa66b8b9b7276b4"),
    "angle": ("loose-dim-angle-readd-2024.bin", "fdc34efb4439c24fc0c3b08a4daae5861dd59940124edd699821ffb4fd9195f7"),
}
_READD_STEP = 141                         # retired scalar -> re-added scalar
_RETIRED = 0x10002


def _first_readd_resource(kind):
    key = "readd:" + kind
    if key not in _CACHE:
        file, digest = FIRST_READD[kind]
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled re-added %s records changed" % kind)
        with ZipFile(BytesIO(data)) as z:
            _CACHE[key] = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                                     for s, o, new, ctx, old in json.loads(z.read(n))]
                           for n in z.namelist() if n.startswith("delta/")}
    return _CACHE[key]


def _first_kind(rf, sc):
    """'vertical', 'aligned' or 'angle' for a first-dimension record of the three-line sketch, else None."""
    ops = [unpack_from("<HH", rf, sc + o) for o in _OPERANDS]
    angle, hor, ver, alg = (rf.count(c) for c in (b"sgAnglDim", b"sgPntPntHorDist", b"sgPntPntVertDist", b"sgPntPntDist\x00"))
    if angle == 1 and hor + ver + alg == 0 and ops == [(0x80b2, 0), (0x80b2, 1)]:
        return "angle"
    if angle + hor == 0 and ver + alg == 1 and ops == [(0x80a7, 1), (0x80a7, 2)]:
        return "vertical" if ver else "aligned"
    return None


def deleted_first_kind(source_bytes):
    """The kind of the three-line sketch's one dimension when it was deleted in SOLIDWORKS (V-vertical, A-aligned,
    G-angular 03: retired ID 27, nothing live) and FreeWorks can re-add it, else None."""
    try:
        streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](source_bytes).streams.items()}
        rf = streams.get(HISTORY, b"")
        if not (PMI in streams and rf.count(b"sgLineHandle") == 1 and rf.count(b"moProfileFeature_c") == 1):
            return None
        scalars = read_scalars(rf, read_names(rf), sw_version=17000)
        if not ([s.object_id for s in scalars] == [27] and unpack_from("<I", rf, scalars[0].offset + 35)[0] == _RETIRED
                and len(_points(rf)) == 4):
            return None
        return _first_kind(rf, scalars[0].offset)
    except (Refused, ValueError, KeyError):
        return None


def _readd_row(leaf, label, value, kind):
    from uuid import NAMESPACE_URL, uuid5
    from .native_counterbore_pmi import caption_string
    from .native_patterned_pmi import _database, _dimension
    name = ("D1@" + label).encode()
    row = _dimension(name, b"Angle" if kind == "angle" else b"Linear", value, b"<DIM>", 0, 11)
    local = caption_string(b"<objID=11>")
    qualified = ("<objID=11><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    key = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=11" % (leaf, name.decode()))).encode("ascii")
    return _database(((key, row.replace(local, caption_string(qualified))),))


def readd_first_dim(source_bytes, kind, anchor_mm=None, value=None):
    """Return new archive bytes with the three-line sketch's deleted vertical, aligned or angle D1 added again as a
    driving D1 (ID 28, object 11), the way SOLIDWORKS re-adds it.  value, when given (m or radians), must be what the
    dimension measures on the sketch."""
    from .native_loose_d1_create import _label
    from .native_patterned_pmi import read_hash_rows
    need(kind in FIRST_READD, "unknown dimension kind %r" % (kind,))
    need(deleted_first_kind(source_bytes) == kind, "expected the sketch's one dimension (%s), deleted" % kind)
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    rows = read_hash_rows(streams[PMI])
    need(len(rows) == 1 and b"<objID=10>" in rows[0][1], "unexpected semantic rows for a deleted D1")
    label, pts = _label(streams[HISTORY]), _points(streams[HISTORY])
    retired = read_scalars(streams[HISTORY], read_names(streams[HISTORY]), sw_version=17000)[0].offset
    delta = _first_readd_resource(kind)
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = sorted(read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000), key=lambda s: s.offset)
    need([s.object_id for s in scalars] == [27, 28] and scalars[0].offset == retired
         and scalars[1].offset - retired == _READD_STEP and unpack_from("<I", rf, retired + 35)[0] == _RETIRED
         and unpack_from("<I", rf, scalars[1].offset + 35)[0] == 2, "the measured %s record did not fit this source" % kind)
    sc = scalars[1].offset
    names = {n.offset: n.value for n in read_names(bytes(rf))}
    need(names.get(scalars[1].name_offset) == "D1", "unexpected name of the re-added dimension")
    if kind == "angle":
        (va, _), _, _, _ = angle_sectors(pts)
        if anchor_mm is None:
            anchor_mm = default_angle_anchor_mm(pts)
        anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
        need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
        need(_angle_variant(pts, anchor) == "a", "the angle was re-added in its measured sector only")
        need(value is None or abs(value - va) < 1e-9, "the angle does not match the callout's sector")
        need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80b2, 0), (0x80b2, 1)],
             "the measured angle record does not select the first two lines")
        _write_angle(rf, sc, pts, anchor, "a", va)
        measured, text = va, _angle_text(va)
    else:
        measured, p, q = measure(kind, pts)
        need(value is None or abs(value - measured) < 1e-12, "the dimension does not measure the sketch line")
        _write_dim(rf, sc, kind, measured, p, q, default_anchor_mm(kind, pts) if anchor_mm is None else anchor_mm)
        text = format(_shown(measured), "f").encode()
    rf = bytes(rf)
    need(_same_points(_points(rf), pts) and _first_kind(rf, sc) == kind, "the re-added dimension disagrees with the sketch")
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    tail = b"\xc2\xb0" if kind == "angle" else b""
    m = list(re.finditer(rb'<Dimension Name="D1">([.0-9]+)' + tail + rb"</Dimension>", key))
    need(len(m) == 1, "keyword dimension entry not created")
    new = {HISTORY: rf, CONFIG: _transplant(streams[CONFIG], delta[CONFIG]),
           _DISPLAY: _transplant(streams[_DISPLAY], delta[_DISPLAY]),
           KEYWORDS: key[:m[0].start(1)] + (text[:-2] if kind == "angle" else text) + key[m[0].end(1):],
           PMI: _readd_row(_leaf(streams), label, measured, kind)}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


# --------------------------------------------------------------------------- first angle at the second corner
# Measured in runs\\sw-dims-05 G-corner2 (S1, never dimensioned): the angle between the second and the third line,
# callout 53,24 (below the corner at point 2), 100.49 deg; 6/6 cold opens.  The angle record above, with its
# operands reversed: (0x80b2, 2), (0x80b2, 1).  SOLIDWORKS reads the corner as the polyline taken backwards (point 3,
# vertex point 2, point 1), where the turn is to the left, and stores sector "b" of that reading: ends (point 3,
# vertex, point 1, vertex, vertex), rays (-second line direction, third line direction), extents (-0, second line
# length, 0, third line length).  Only that sector is measured; the other one is refused.
CORNER2 = ("loose-dim-angle-corner2-add-2024-clean.bin", "e126867fd611ffd8e16fe6e69e00d159c5fc2212d2731f714cda20b2ab9f48c6")


def corner2_sectors(pts):
    """angle_sectors of the second corner read backwards (point 3, point 2, point 1)."""
    return angle_sectors([pts[3], pts[2], pts[1]])


def default_corner2_anchor_mm(pts):
    """As measured: 5.1 mm from the corner on the bisector of the measured sector."""
    from math import atan2, cos, sin
    rp = [pts[3], pts[2], pts[1]]
    (_, b), _, db, _ = angle_sectors(rp)
    mid = atan2(db[1], db[0]) + b / 2
    return ((rp[1][0] + 0.0051 * cos(mid)) * 1000, (rp[1][1] + 0.0051 * sin(mid)) * 1000, 0.1)


def _corner2_fields(rf, sc, pts, anchor):
    """Write the measured corner-2 angle's geometry fields; returns the angle (sector "b" of the backwards reading)."""
    rp = [pts[3], pts[2], pts[1]]
    (_, angle), da, db, (la, lb) = angle_sectors(rp)
    need(_angle_variant(rp, anchor) == "b",
         "an angle at the second corner is measured with its callout in the sector below the corner only")
    for off in _A_COPIES:
        pack_into("<d", rf, sc + off, angle)
    for off, pt in zip(_A_ENDS, (rp[0], rp[1], rp[2], rp[1], rp[1]), strict=True):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + _A_TRIPLE, *anchor)
    rx, ry = anchor[0] - rp[1][0], anchor[1] - rp[1][1]
    dist = hypot(rx, ry)
    pack_into("<2d", rf, sc + _A_UNIT, rx / dist, ry / dist)
    pack_into("<d", rf, sc + _A_DIST, dist)
    # as SOLIDWORKS: the second line's own direction reversed, the third line's own direction (its z keeps the sign)
    pack_into("<3d", rf, sc + _A_RAYS[0], db[0], db[1], -0.0)
    pack_into("<3d", rf, sc + _A_RAYS[1], -da[0], -da[1], 0.0)
    pack_into("<4d", rf, sc + _A_EXTENTS, -0.0, lb, 0.0, la)
    return angle


def add_corner2_angle(source_bytes, anchor_mm=None, value=None):
    """Return new archive bytes with one driving angle D1 at the second corner (between the second and third lines)
    of a never-dimensioned measured loose sketch.  value, when given (FreeCAD's datum, radians), must be the
    measured sector's angle."""
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts = check_source(streams)
    if anchor_mm is None:
        anchor_mm = default_corner2_anchor_mm(pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    file, digest = CORNER2
    key = "angle:corner2"
    if key not in _CACHE:
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled angle dimension records changed")
        with ZipFile(BytesIO(data)) as z:
            delta = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                               for s, o, new, ctx, old in json.loads(z.read(n))]
                     for n in z.namelist() if n.startswith("delta/")}
            stage = {n[6:]: z.read(n) for n in z.namelist() if n.startswith("stage/")}
        _CACHE[key] = delta, stage
    delta, stage = _CACHE[key]
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000)
    need(len(scalars) == 1 and scalars[0].object_id == 27, "the measured angle record did not fit this source")
    sc = scalars[0].offset
    need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80b2, 2), (0x80b2, 1)],
         "the measured angle record does not select the second corner")
    angle = _corner2_fields(rf, sc, pts, anchor)
    need(value is None or abs(value - angle) < 1e-9, "the angle does not match the callout's sector")
    rf = bytes(rf)
    need(_same_points(_points(rf), pts) and rf.count(b"sgAnglDim") == 1, "new angle disagrees with the sketch")
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D1">([.0-9]+)\xc2\xb0</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    new = {HISTORY: rf, CONFIG: _transplant(streams[CONFIG], delta[CONFIG]),
           KEYWORDS: key[:m[0].start(1)] + _angle_text(angle) + key[m[0].end(0) - len(b"</Dimension>"):]}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    new[_DISPLAY] = _fit_display(stage, pts)
    core = codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True))
    loaded = _insert_pmi(core, _angle_semantic(_leaf(streams), label, angle), codec)
    out = omit_stale_thumbnails(codec, loaded)
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(PMI in check and check[HISTORY] == rf, "output re-read failed")
    return out


# --------------------------------------------------------------------------- angle as D2 next to a live horizontal D1
# Measured in runs\\sw-dims-05 G-as-D2 (S2: D1 horizontal 16 on the first line): the angle between the first two lines
# (callout 49,23, sector "a", 56.31 deg) added as D2 (ID 28, PMI object 11, semantic kind Angle), 9/9 cold opens.
# The first angle's record layout, its fields after D1's display record: value +0, +2712, +2754, +2770; callout
# +2145; unit vector vertex -> callout +2414; its length +2446; ends +2470 (point 0), +2494 (vertex), +2518 (point 2),
# +2542, +2566 (vertex); rays +3113 and +3137; extents +3161.  D1's fields follow D2's scalar 176 bytes on.
ANGLE_D2 = ("loose-dim-angle-d2-add-2024-clean.bin", "9085a8875b4c2929f0f2d5cb461accc198427398431cb9d2d4fa9f0918a320f1")
_G2_COPIES = (0, 2712, 2754, 2770)
_G2_TRIPLE, _G2_UNIT, _G2_DIST = 2145, 2414, 2446
_G2_ENDS = (2470, 2494, 2518, 2542, 2566)
_G2_RAYS, _G2_EXTENTS = (3113, 3137), 3161
_G2_D1_COPY = 2688                          # D1's value, kept in the angle D2's display record
_G2_LAYOUT = (_G2_COPIES, _G2_TRIPLE, _G2_UNIT, _G2_DIST, _G2_ENDS, _G2_RAYS, _G2_EXTENTS)


def _angle_fields(rf, sc, pts, anchor, layout):
    """Write a first-two-lines angle's geometry fields (sector "a" or "b" by the callout) at layout = (copies, triple,
    unit, dist, ends, rays, extents); returns (variant, angle)."""
    copies, triple, unit, dist_at, ends, rays_at, extents_at = layout
    (va, vb), da, db, (la, lb) = angle_sectors(pts)
    variant = _angle_variant(pts, anchor)
    angle = va if variant == "a" else vb
    for off in copies:
        pack_into("<d", rf, sc + off, angle)
    for off, pt in zip(ends, (pts[0], pts[1], pts[2], pts[1], pts[1]), strict=True):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + triple, *anchor)
    rx, ry = anchor[0] - pts[1][0], anchor[1] - pts[1][1]
    dist = hypot(rx, ry)
    pack_into("<2d", rf, sc + unit, rx / dist, ry / dist)
    pack_into("<d", rf, sc + dist_at, dist)
    r, ext = _rays(variant, da, db, la, lb)
    for off, ray in zip(rays_at, r):
        pack_into("<3d", rf, sc + off, *ray)
    pack_into("<4d", rf, sc + extents_at, *ext)
    return variant, angle


def add_second_angle(source_bytes, anchor_mm=None, value=None):
    """Return new archive bytes with a driving angle D2 between the first two lines next to the source's live
    horizontal D1 (the S2 state).  Only the measured sector "a" (callout between the two lines' directions)."""
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts, d1_row = check_second_source(streams)
    (va, vb), _, _, _ = angle_sectors(pts)
    if anchor_mm is None:
        anchor_mm = default_angle_anchor_mm(pts, value)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    need(_angle_variant(pts, anchor) == "a",
         "an angle next to D1 is measured with its callout between the two lines' directions only")
    key = "angle:d2"
    if key not in _CACHE:
        data = (_TRIAL / ANGLE_D2[0]).read_bytes()
        require(sha256(data).hexdigest() == ANGLE_D2[1], "The bundled angle dimension records changed")
        with ZipFile(BytesIO(data)) as z:
            delta = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                               for s, o, new, ctx, old in json.loads(z.read(n))]
                     for n in z.namelist() if n.startswith("delta/")}
            stage = {n[6:]: z.read(n) for n in z.namelist() if n.startswith("stage/")}
        _CACHE[key] = delta, stage
    delta, stage = _CACHE[key]
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = sorted(read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000), key=lambda s: s.offset)
    need([s.object_id for s in scalars] == [27, 28], "the measured angle record did not fit this source")
    d1, sc = scalars[0], scalars[1].offset
    need(d1.value == unpack_from("<d", streams[HISTORY], read_scalars(streams[HISTORY], read_names(streams[HISTORY]),
                                                                       sw_version=17000)[0].offset)[0],
         "D1 changed while adding D2")
    need([unpack_from("<HH", rf, sc + o) for o in _OPERANDS] == [(0x80b2, 0), (0x80b2, 1)],
         "the measured angle record does not select the first two lines")
    pack_into("<d", rf, sc + _G2_D1_COPY, d1.value)
    _, angle = _angle_fields(rf, sc, pts, anchor, (_G2_COPIES, _G2_TRIPLE, _G2_UNIT, _G2_DIST, _G2_ENDS, _G2_RAYS,
                                                  _G2_EXTENTS))
    need(value is None or abs(value - angle) < 1e-9, "the angle does not match the callout's sector")
    rf = bytes(rf)
    need(rf.count(b"sgAnglDim") == 1 and _same_points(_points(rf), pts), "new angle disagrees with the sketch")
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D2">([.0-9]+)\xc2\xb0</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    new = {HISTORY: rf, CONFIG: _transplant(streams[CONFIG], delta[CONFIG]),
           KEYWORDS: key[:m[0].start(1)] + _angle_text(angle) + key[m[0].end(0) - len(b"</Dimension>"):]}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    new[_DISPLAY] = _fit_display(stage, pts)
    new[PMI] = _d2_semantic(_leaf(streams), label, angle, d1_row, kind=b"Angle")
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


# --------------------------------------------------------------------------- re-save edit of the added kinds
# A file that already carries one of the dimensions above (first vertical/aligned, D1 + second horizontal/vertical,
# or the first angle) is re-saved after the user moved the sketch in FreeCAD.  As the measured D1 edit writer
# (native_loose_polyline) does: the four points, every value copy, the measured endpoints, the line display and the
# view bounds change; the callout keeps its stored place relative to the dimension (SOLIDWORKS stores it as a
# fraction along and an offset across), so only its absolute copy (and, for an aligned dimension, the direction) is
# re-derived.  The texts that show the value (Config-0, feature index, semantic table) follow.  Nothing is inserted:
# the result equals the add writer's output on the moved never-dimensioned (or D1-only) sketch (tests).
_FIRST_CLASS = {b"sgPntPntVertDist": "vertical", b"sgPntPntDist\x00": "aligned"}


def _point_fields(rf):
    start = rf.find(b"moProfileFeature_c")
    found = []
    for m in re.finditer(rb"\x00\x1e\x00(.{16})[\x00-\x05]\x00", rf, re.S):
        if m.start() > start:
            x, y = unpack_from("<dd", rf, m.start(1))
            if abs(x) < 5 and abs(y) < 5:
                found.append(m.start(1))
    need(len(found) == 4, "expected exactly four sketch points")
    return found


def edit_kinds(source_bytes):
    """[(name, kind)] of the live dimensions this edit writer understands, or Refused."""
    codec = codecs()[0]
    streams = {k: v.expanded for k, v in codec["parse_archive"](source_bytes).streams.items()}
    return [(name, kind) for name, kind, _ in _edit_roster(streams)]


def _edit_roster(streams):
    from .native_loose_d1_create import _EMPTY as _PART_EMPTY
    from .native_body_position import PARTITION
    from .native_cylinder_2024_records import _length_format
    from .sldtree.archive import read_classes
    rf = streams.get(HISTORY)
    need(rf is not None and PMI in streams, "the sketch has no dimension to edit")
    need(sha256(streams[PARTITION]).hexdigest() == _PART_EMPTY, "source is not a zero-body part")
    need(rf.count(b"sgLineHandle") == 1 and rf.count(b"moProfileFeature_c") == 1, "unsupported sketch record roster")
    need(sum(k.endswith("-ResolvedFeatures") for k in streams) == 1, "more than one configuration")
    unit, places = _length_format(streams[CONFIG], read_classes(streams[CONFIG]))
    need((unit, places) == (0.0254, 2), "document display units differ from the measured inch/2-place layout")
    names = read_names(rf)
    scalars = sorted(read_scalars(rf, names, sw_version=17000), key=lambda s: s.offset)
    readded = (len(scalars) == 2 and [s.object_id for s in scalars] == [27, 28]
               and unpack_from("<I", rf, scalars[0].offset + 35)[0] == _RETIRED
               and scalars[1].offset - scalars[0].offset == _READD_STEP
               and _first_kind(rf, scalars[1].offset) in FIRST_READD)
    if readded:       # a first dimension re-added after its delete (readd_first_dim): the live one is D1
        scalars = scalars[1:]
    elif (len(scalars) == 3 and [s.object_id for s in scalars] == [27, 28, 29]
          and [unpack_from("<I", rf, s.offset + 35)[0] for s in scalars] == [2, _RETIRED, 2]
          and scalars[2].offset - scalars[1].offset == _READD_STEP
          and [unpack_from("<HH", rf, scalars[1].offset + o) for o in _OPERANDS]
          == [unpack_from("<HH", rf, scalars[2].offset + o) for o in _OPERANDS] == [(0x80a7, 2), (0x80a7, 3)]):
        readded = True    # the second horizontal D2 re-added after its delete (readd_second_dim): D1 and the new D2
        scalars = [scalars[0], scalars[2]]
    need(all(unpack_from("<I", rf, s.offset + 35)[0] == 2 for s in scalars),
         "the sketch keeps a deleted dimension (not a measured edit state)")
    label = {n.offset: n.value for n in names}
    ops = [[unpack_from("<HH", rf, s.offset + o) for o in _OPERANDS] for s in scalars]
    ids = list(range(27, 27 + len(scalars))) if readded else [s.object_id for s in scalars]
    angle, hor, ver, alg = (rf.count(c) for c in (b"sgAnglDim", b"sgPntPntHorDist", b"sgPntPntVertDist", b"sgPntPntDist\x00"))
    if ids == [27] and angle == 1 and hor + ver + alg == 0 and ops[0] == [(0x80b2, 0), (0x80b2, 1)]:
        roster = [("D1", "angle", scalars[0].offset)]
    elif ids == [27] and angle == 1 and hor + ver + alg == 0 and ops[0] == [(0x80b2, 2), (0x80b2, 1)]:
        roster = [("D1", "angle2", scalars[0].offset)]
    elif ids == [27] and angle + hor == 0 and ver + alg == 1 and ops[0] == [(0x80a7, 1), (0x80a7, 2)]:
        roster = [("D1", "vertical" if ver else "aligned", scalars[0].offset)]
    elif ids == [27] and angle + alg == 0 and hor + ver == 1 and any(
            ops[0] == [(0x80a7, i), (0x80a7, j)] and POINTS[k][2] == (b"sgPntPntHorDist" if hor else b"sgPntPntVertDist")
            for k, (_, _, _, (i, j), where) in POINTS.items() if where == "lines"):
        kind = next(k for k, v in POINTS.items() if v[4] == "lines" and ops[0] == [(0x80a7, v[3][0]), (0x80a7, v[3][1])])
        roster = [("D1", kind, scalars[0].offset)]
    elif ids == [27, 28] and angle + alg == 0 and ops[0] == [(0x80a7, 0), (0x80a7, 1)] and (hor, ver) in ((1, 0), (1, 1)):
        kind = "second-vertical" if ver else "second-horizontal"     # (class names are listed once)
        seg = SECOND[kind][3]
        need(ops[1] == [(0x80a7, seg), (0x80a7, seg + 1)], "D2 does not measure its measured segment")
        roster = [("D1", "horizontal", scalars[0].offset), ("D2", kind, scalars[1].offset)]
    elif (ids == [27, 28] and angle == 1 and hor == 1 and ver + alg == 0 and ops[0] == [(0x80a7, 0), (0x80a7, 1)]
          and ops[1] == [(0x80b2, 0), (0x80b2, 1)]):
        roster = [("D1", "horizontal", scalars[0].offset), ("D2", "second-angle", scalars[1].offset)]
    elif (ids == [27, 28, 29] and angle == 0 and (hor, ver, alg) == (1, 1, 1)
          and ops == [[(0x80a7, 0), (0x80a7, 1)], [(0x80a7, 1), (0x80a7, 2)], [(0x80a7, 2), (0x80a7, 3)]]):
        # M-mixed-D2-D3 02: horizontal D1, vertical D2, aligned D3 (add_third_dim)
        roster = [("D1", "horizontal", scalars[0].offset), ("D2", "second-vertical", scalars[1].offset),
                  ("D3", "third-aligned", scalars[2].offset)]
    else:
        raise Refused("the sketch's dimensions are not one of the measured added kinds")
    for (name, _, _), s in zip(roster, scalars):
        need(label.get(s.name_offset) == name, "unexpected dimension name")
    return roster


def _rays(variant, da, db, la, lb):
    if variant == "a":
        return ((da[0], da[1], 0.0), (db[0], db[1], 0.0)), (-la, 0.0, 0.0, lb)
    return ((db[0], db[1], 0.0), (-da[0], -da[1], -0.0)), (0.0, lb, -0.0, la)


def _angle_edit(rf, sc, old, new, layout=None):
    """Rewrite the angle record for new points; the callout keeps its distance and its turn from the first ray.
    layout: (copies, triple, unit, dist, ends, rays, extents) of an angle D2 (default: the first angle's).  The angle
    D2 keeps its callout where it is relative to the corner while that place is still in its sector, as SOLIDWORKS'
    own edits do (sw-dims-05 G-as-D2 02 and 03)."""
    copies_at, triple_at, unit_at, dist_at, ends_at, rays_at, extents_at = layout or (
        _A_COPIES, _A_TRIPLE, _A_UNIT, _A_DIST, _A_ENDS, _A_RAYS, _A_EXTENTS)
    from math import atan2, cos, sin
    (oa, ob), oda, odb, (ola, olb) = angle_sectors(old)
    rays = [unpack_from("<3d", rf, sc + o) for o in rays_at]
    variant = next((v for v in "ab" if all(abs(a - b) < 1e-9 for r, e in zip(rays, _rays(v, oda, odb, ola, olb)[0])
                                           for a, b in zip(r, e))), None)
    need(variant is not None, "the angle record's rays disagree with the sketch")
    (va, vb), da, db, (la, lb) = angle_sectors(new)
    value = va if variant == "a" else vb
    ux, uy = unpack_from("<2d", rf, sc + unit_at)
    dist = unpack_from("<d", rf, sc + dist_at)[0]
    ray0, ray1 = rays
    turn = atan2(ray0[0] * uy - ray0[1] * ux, ray0[0] * ux + ray0[1] * uy) / (oa if variant == "a" else ob)
    need(0 < turn < 1, "the angle callout is outside its sector")
    start = atan2(*reversed(_rays(variant, da, db, la, lb)[0][0][:2]))
    phi = start + turn * value
    anchor = (new[1][0] + dist * cos(phi), new[1][1] + dist * sin(phi), unpack_from("<d", rf, sc + triple_at + 16)[0])
    if layout is not None:
        kept = (new[1][0] + dist * ux, new[1][1] + dist * uy, anchor[2])
        try:
            if _angle_variant(new, kept) == variant:
                anchor = kept
        except Refused:
            pass
    for off in copies_at:
        pack_into("<d", rf, sc + off, value)
    for off, pt in zip(ends_at, (new[0], new[1], new[2], new[1], new[1]), strict=True):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + triple_at, *anchor)
    rx, ry = anchor[0] - new[1][0], anchor[1] - new[1][1]
    d = hypot(rx, ry)
    pack_into("<2d", rf, sc + unit_at, rx / d, ry / d)
    pack_into("<d", rf, sc + dist_at, d)
    r, ext = _rays(variant, da, db, la, lb)
    for off, ray in zip(rays_at, r):
        pack_into("<3d", rf, sc + off, *ray)
    pack_into("<4d", rf, sc + extents_at, *ext)
    return value


def _corner2_edit(rf, sc, old, new):
    """Rewrite the second-corner angle for new points.  As SOLIDWORKS' own edit (sw-dims-05 G-corner2 02: the third
    line turned about the corner) the callout keeps its place relative to the corner while that place is still in
    the measured sector; else it keeps its distance and its turn from the first ray (as _angle_edit)."""
    from math import atan2, cos, sin
    (_, ob), _, odb, _ = corner2_sectors(old)
    (_, nb), _, ndb, _ = corner2_sectors(new)
    ray0 = unpack_from("<2d", rf, sc + _A_RAYS[0])
    need(all(abs(a - b) < 1e-9 for a, b in zip(ray0, odb)), "the angle record's rays disagree with the sketch")
    ux, uy = unpack_from("<2d", rf, sc + _A_UNIT)
    dist = unpack_from("<d", rf, sc + _A_DIST)[0]
    turn = atan2(ray0[0] * uy - ray0[1] * ux, ray0[0] * ux + ray0[1] * uy) / ob
    need(0 < turn < 1, "the angle callout is outside its sector")
    z = unpack_from("<d", rf, sc + _A_TRIPLE + 16)[0]
    kept = (new[2][0] + dist * ux, new[2][1] + dist * uy, z)
    try:
        if _angle_variant([new[3], new[2], new[1]], kept) == "b":
            return _corner2_fields(rf, sc, new, kept)
    except Refused:
        pass
    phi = atan2(ndb[1], ndb[0]) + turn * nb
    return _corner2_fields(rf, sc, new, (new[2][0] + dist * cos(phi), new[2][1] + dist * sin(phi), z))


def _linear_edit(rf, sc, kind, old, new, layout):
    """Rewrite a vertical/aligned/second-horizontal/second-vertical or point-to-point record; the callout keeps
    fraction and offset."""
    copies, ends, triple, nrm, frc, ofs = layout[:6]
    direction = layout[6] if len(layout) > 6 else _DIRECTION
    if kind in POINTS:
        i, j = POINTS[kind][3]
        p, q = new[i], new[j]
    else:
        seg = SEGMENT if kind in KINDS else THIRD[kind][3] if kind in THIRD else SECOND[kind][3]
        p, q = new[seg], new[seg + 1]
    measured = {"vertical": q[1] - p[1], "second-vertical": q[1] - p[1], "second-horizontal": q[0] - p[0],
                "vert-points": q[1] - p[1], "hor-points": q[0] - p[0],
                "aligned": hypot(q[0] - p[0], q[1] - p[1]), "third-aligned": hypot(q[0] - p[0], q[1] - p[1])}[kind]
    aligned = kind in ("aligned", "third-aligned")
    need(measured > 1e-9, "the %s dimension's segment was turned around" % kind)
    value = measured
    nx, ny = unpack_from("<2d", rf, sc + nrm)
    frac, offs = unpack_from("<d", rf, sc + frc)[0], unpack_from("<d", rf, sc + ofs)[0]
    if aligned:
        dx, dy = (q[0] - p[0]) / value, (q[1] - p[1]) / value
        ox, oy = unpack_from("<2d", rf, sc + direction)
        side = 1.0 if nx * -oy + ny * ox >= 0 else -1.0
        nx, ny = -dy * side, dx * side
    z = unpack_from("<d", rf, sc + triple + 16)[0]
    if aligned:
        anchor = (p[0] + frac * value * dx + offs * nx, p[1] + frac * value * dy + offs * ny, z)
    elif kind in ("second-horizontal", "hor-points"):     # normal (EPS, +-1)
        anchor = (p[0] + frac * value, p[1] + (offs if ny >= 0 else -offs), z)
    else:                                 # normal (+-1, EPS)
        anchor = (p[0] + (offs if nx >= 0 else -offs), p[1] + frac * value, z)
    for off in copies:
        pack_into("<d", rf, sc + off, value)
    for off, pt in zip(ends, (p, p, q, q)):
        pack_into("<3d", rf, sc + off, pt[0], pt[1], 0.0)
    pack_into("<3d", rf, sc + triple, *anchor)
    if aligned:
        pack_into("<2d", rf, sc + nrm, nx, ny)
        pack_into("<2d", rf, sc + direction, dx, dy)
    return value


def _linear_layout(roster, kind, sc):
    """The measured field offsets of a linear dimension's record (first, second or third dimension).  With a D3
    after it, a D2's fields past its own parameter record sit further on by the distance to D3's scalar
    (M-mixed-D2-D3 02: 157)."""
    if kind in KINDS or kind in POINTS:
        return (_COPIES, _ENDS, _TRIPLE, _NORMAL, _FRAC, _OFFS)
    if kind in THIRD:
        return (_D3_COPIES, _D3_ENDS, _D3_TRIPLE, _D3_NORMAL, _D3_FRAC, _D3_OFFS, _D3_DIRECTION)
    later = [s for _, k, s in roster if k in THIRD]
    shift = later[0] - sc if later else 0
    return ((0,) + tuple(o + shift for o in _D2_COPIES[1:]), tuple(o + shift for o in _D2_ENDS), _D2_TRIPLE + shift,
            _D2_NORMAL + shift, _D2_FRAC + shift, _D2_OFFS + shift)


def _replace_text(keywords, name, text, degrees=False):
    tail = rb"\xc2\xb0" if degrees else b""
    m = list(re.finditer(rb'<Dimension Name="' + name.encode() + rb'">([.0-9]+)' + tail + rb"</Dimension>", keywords))
    need(len(m) == 1, "feature index entry for %s not found" % name)
    return keywords[:m[0].start(1)] + text + keywords[m[0].end(1):]


def edit_dims(source_bytes, points_mm, d1_mm=None):
    """Return new archive bytes for a file carrying a measured added dimension (see edit_kinds), with the sketch
    points moved to points_mm (FreeCAD's solved sketch, mm).  Values follow the geometry, except that a horizontal
    D1 next to D2 takes d1_mm (FreeCAD's datum) when given, as the D1 edit writer does; the caller checks the
    others against FreeCAD's datums (edit_values)."""
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    roster = _edit_roster(streams)
    from .native_loose_d1_create import _COPIES as _H_COPIES, _ENDS as _H_ENDS, _label
    from .native_patterned_pmi import read_hash_rows
    from .native_counterbore_pmi import caption_offset
    rf = bytearray(streams[HISTORY])
    label = _label(bytes(rf))
    fields = _point_fields(rf)
    old = [unpack_from("<2d", rf, f) for f in fields]
    new = [(x / 1000.0, y / 1000.0) for x, y in points_mm]
    need(len(new) == 4 and all(abs(v) < 5 for pt in new for v in pt), "expected four sketch points in range")
    need(all(hypot(a[0] - b[0], a[1] - b[1]) > 1e-9 for a, b in zip(new, new[1:])), "zero-length segment")
    for f, a, b in zip(fields, old, new):
        _write(rf, f, a, b)
    values = {}
    for name, kind, sc in roster:
        if "angle" in kind and _same_points(old, new):     # unchanged: the record keeps SOLIDWORKS' own rounding
            values[name] = unpack_from("<d", rf, sc)[0]
        elif kind == "angle":
            values[name] = _angle_edit(rf, sc, old, new)
        elif kind == "angle2":
            values[name] = _corner2_edit(rf, sc, old, new)
        elif kind == "second-angle":
            values[name] = _angle_edit(rf, sc, old, new, _G2_LAYOUT)
        elif kind == "horizontal":            # as native_loose_polyline: value copies and endpoints only
            (x0, y0), (x1, y1) = new[0], new[1]
            length = x1 - x0 if d1_mm is None else d1_mm / 1000.0
            need(abs(y1 - y0) < 2e-13 and length > 1e-9 and abs(x1 - x0 - length) < 2e-13,
                 "D1's first line must stay horizontal, left to right, at D1's length")
            # With D2 added, D1's measured fields (+1198, +1222, +980..+1052) follow D2's scalar: they sit
            # further on by the distance between the two scalars (141 for a second horizontal, 161 for a vertical).
            # With D3 added too, they sit further on by the distance to D3's scalar (M-mixed-D2-D3 02: 318).
            shift = roster[-1][2] - sc
            was = unpack_from("<d", rf, sc)[0]
            for off in _H_COPIES:
                _write(rf, sc + (off + shift if off else 0), (was,), (length,))
            for i, off in enumerate(_H_ENDS):
                _write(rf, sc + off + shift, (*old[i // 2], 0.0), (*new[i // 2], 0.0))
            if roster[1][1] == "second-angle":     # the angle D2 keeps one more copy of D1's value (G-as-D2 03)
                _write(rf, roster[1][2] + _G2_D1_COPY, (was,), (length,))
            values[name] = length
        else:
            values[name] = _linear_edit(rf, sc, kind, old, new, _linear_layout(roster, kind, sc))
    rf = bytes(rf)
    need(_same_points(_points(rf), new), "edited points did not read back")
    # display lines and view bounds
    owners = {n.value: n for n in read_names(rf) if n.object_id is not None}
    display = bytearray(streams[_DISPLAY])
    at = [m.end() for m in re.finditer(re.escape(_LINE_STYLE), display)]
    need(len(at) == 3 and at[1] - at[0] == 107 and at[2] - at[1] == 107, "unknown display line roster")
    for i, pos in enumerate(at):
        for j in (0, 1):
            _write(display, pos + 24 * j, world("XY_Plane", old[i + j]), world("XY_Plane", new[i + j]))
    # A sketch first saved in another session keeps SOLIDWORKS' own view box in the lightweight header, while the
    # add writer's display box was computed (equal within rounding): start the display from the header's bytes.
    from .native_body_position import LIGHTWEIGHT
    light = streams[LIGHTWEIGHT][4:84]
    box = unpack_from("<10d", light)
    config_name = "Default".encode("utf-16le") + b"\x00\x00\x00\x00"
    for pos in [8] + [m.end() for m in re.finditer(re.escape(config_name), display)]:
        if pos + 80 <= len(display) and all(abs(a - b) < 2e-13 for a, b in zip(unpack_from("<10d", display, pos), box)):
            display[pos:pos + 80] = light
    changes = _geometry_caches(streams, bytearray(rf), owners, display, old, new)
    # texts
    key = streams[KEYWORDS]
    db = bytearray(streams[PMI])
    rows = read_hash_rows(streams[PMI])
    need(len(rows) == len(roster), "the semantic table does not list exactly the live dimensions")
    cfg = bytearray(streams[CONFIG])
    # semantic object = record ID - 17 (10, 11, 12; a re-added dimension keeps its own: 11 or 12)
    ids = {s.offset: s.object_id for s in read_scalars(streams[HISTORY], read_names(streams[HISTORY]), sw_version=17000)}
    for (name, kind, _), obj in zip(roster, [ids[sc] - 17 for _, _, sc in roster]):
        value = values[name]
        if "angle" in kind:
            key = _replace_text(key, name, _angle_text(value)[:-2], degrees=True)
        else:
            # SOLIDWORKS writes the shown value without trailing zeros (H2-second-horizontal 06: D2 7.5 mm "0.3")
            key = _replace_text(key, name, format(_shown(value), "f").rstrip("0").rstrip(".").encode())
        caption = (name + "@" + label).encode()
        row = next((r for _, r in rows if caption_string_in(r, caption)), None)
        need(row is not None and bytes(db).count(row) == 1, "semantic row for %s not found" % name)
        pos = caption_offset(row, caption, b"<DIM>", b"Angle" if "angle" in kind else b"Linear", object_id=obj)
        pack_into(">d", db, bytes(db).index(row) + pos, value)
    # A file FreeWorks wrote shows the newest added dimension's value in Config-0 at the two measured places (the add
    # writers put it there, as SOLIDWORKS does right after an add); SOLIDWORKS' own later saves no longer keep it there
    # (sw-dims-fw-02/03 saves), and then Config-0 is left as it is.
    name, kind, sc = roster[-1]
    if not "angle" in kind:
        was = int(_shown(unpack_from("<d", streams[HISTORY], sc)[0]) * 100) * 0.01
        if all(unpack_from("<d", cfg, off)[0] == was for off in _CFG_SHOWN):
            for off in _CFG_SHOWN:
                pack_into("<d", cfg, off, int(_shown(values[name]) * 100) * 0.01)
    changes.update({KEYWORDS: key, PMI: bytes(db), CONFIG: bytes(cfg)})
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, changes, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == changes[HISTORY] and check[PMI] == changes[PMI], "output re-read failed")
    return out


def caption_string_in(row, caption):
    from .native_counterbore_pmi import caption_string
    return (b"\xa7cadText" + caption_string(caption)) in row


def edit_values(source_bytes, points_mm, d1_mm=None):
    """{name: (kind, value)} the edit would write (value in m, or radians for the angle), without writing."""
    codec = codecs()[0]
    streams = {k: v.expanded for k, v in codec["parse_archive"](source_bytes).streams.items()}
    roster = _edit_roster(streams)
    rf = bytearray(streams[HISTORY])
    fields = _point_fields(rf)
    old = [unpack_from("<2d", rf, f) for f in fields]
    new = [(x / 1000.0, y / 1000.0) for x, y in points_mm]
    out = {}
    for name, kind, sc in roster:
        if kind == "angle":
            out[name] = (kind, _angle_edit(rf, sc, old, new))
        elif kind == "angle2":
            out[name] = (kind, _corner2_edit(rf, sc, old, new))
        elif kind == "second-angle":
            out[name] = (kind, _angle_edit(rf, sc, old, new, _G2_LAYOUT))
        elif kind == "horizontal":
            out[name] = (kind, new[1][0] - new[0][0] if d1_mm is None else d1_mm / 1000.0)
        else:
            out[name] = (kind, _linear_edit(rf, sc, kind, old, new, _linear_layout(roster, kind, sc)))
    return out


# --------------------------------------------------------------------------- first diameter on the circle
# Measured in runs\sw-dims-01 C-circle-arc (callout up-right of the circle, 52,57) and C-circle-arc-b (up-left, 28,57):
# the three-line loose sketch plus a circle (center, rim point) and a three-point arc (center, two ends), no dimension.
# Record class sgCircleDim / moLengthParameter_c; offsets from the scalar:
#   value +0, +1002, +1260, +1324, +1340; callout +648; unit vector center -> callout +962 and +1156;
#   center-to-callout distance over the radius +986; distance beyond the rim +994 (SOLIDWORKS opens the callout at
#   center + unit * (radius + that distance): C-circle-arc 02-diameter-edited).
# Config-0 shows the value (inches, n * 0.01) at +878 and +7494.  The dimension's display entries are taken as edit
# hunks onto the source's own display list (the circle's tessellation stays the source's).
CIRCLE = {"a": ("loose-dim-diameter-a-add-2024-clean.bin", "205fa21bde6b9130a6712b6b078957a20bc0d77292770b06329d0a1111799b7f"),
          "b": ("loose-dim-diameter-b-add-2024-clean.bin", "7d76dba5fc2c4ce9eac5047674c2ff0830f488265e2c003fc67d684bba5246d0"),
          # three lines and a circle, no arc (runs\\sw-dims-02 C-circle-only 00g -> 01): callout up-right only
          "only": ("loose-dim-diameter-circle-only-2024-clean.bin",
                   "a88fbbb2ace241a8dc3310dff2678b17acfc246be142e3d57f19418b988b137a")}
_C_COPIES = (0, 1002, 1260, 1324, 1340)
_C_TRIPLE, _C_UNITS, _C_RATIO, _C_BEYOND = 648, (962, 1156), 986, 994
_C_CFG_SHOWN = (878, 7494)
_C_CENTER, _C_RIM = 4, 5
# The record's kind byte (+31 from its scalar): 15 for a diameter, 3 for a radius (every sw-dims-01/02/03 save).
_KIND_AT, _DIAMETER_KIND, _RADIUS_KIND = 31, 15, 3          # sketch points: four polyline points, circle center and rim, arc center and ends


# The measured records were captured on the sketch drawn at these nine points (m).  On a sketch drawn elsewhere
# (runs\sw-dims-02 C-circle-moved: circle 35,50 R6, arc 58..70,42) SOLIDWORKS writes the same records with the
# geometry-derived values of that sketch: the circle's center at +1018 and +1066 and its distance from the origin at
# +1236 (from D1's scalar), the plane views and the display boxes of the sketch's extent.
_C_MEASURED = ((0.03, 0.02), (0.046, 0.02), (0.052, 0.029), (0.059, 0.026), (0.04, 0.045), (0.048, 0.045),
               (0.065, 0.039999999999999994), (0.06, 0.04), (0.07, 0.04))
_C_CENTER_COPIES, _C_CENTER_NORM = (1018, 1066), 1236
_PLANE_LAYOUTS = (("Front Plane", 287, 434, 481, 298), ("Top Plane", 283, 477, 524, 544),
                  ("Right Plane", 287, 481, 528, 794))        # as native_loose_polyline._geometry_caches


def _circle_records_to_sketch(rf, display, sc, pts, ccw, center_of=None, copies=_C_CENTER_COPIES,
                              norm=_C_CENTER_NORM, ends=(), measured=None):
    """Move the geometry-derived values of the transplanted diameter (or first radius: center_of=arc_of, its own
    offsets, and the arc's end and start at ends) records from the measured sketch (measured: its points, by default
    _C_MEASURED) to this one."""
    from .native_loose_polyline import _display_bounds
    _C_MEASURED = measured or globals()["_C_MEASURED"]
    if all(abs(a - b) < 1e-15 for p, q in zip(pts, _C_MEASURED) for a, b in zip(p, q)):
        return
    center_of = center_of or circle_of
    (cx, cy), _ = center_of(pts)
    (mx, my), _ = center_of(_C_MEASURED)
    for off in copies:
        _write(rf, sc + off, (mx, my), (cx, cy))
    if norm is not None:            # (a point-to-center distance has no center copies of its own)
        _write(rf, sc + norm, (hypot(mx, my),), (hypot(cx, cy),))
    for off, i in zip(ends, (8, 7)):
        _write(rf, sc + off, _C_MEASURED[i], pts[i])
    r, mr = circle_of(pts)[1], circle_of(_C_MEASURED)[1]
    initial, views = _display_bounds(_circle_extent(_C_MEASURED[:len(pts)], mr, ccw))
    final, new_views = _display_bounds(_circle_extent(pts, r, ccw))
    config_name = "Default".encode("utf-16le") + b"\x00\x00\x00\x00"
    near = lambda pos, box: all(abs(a - b) < 1e-12 for a, b in zip(unpack_from("<10d", display, pos), box))
    # the first box comes with the measured records; the configuration's box is the source's own (already this extent)
    second = [m.end() for m in re.finditer(re.escape(config_name), display) if near(m.end(), initial) or near(m.end(), final)]
    need(len(second) == 1 and (near(8, initial) or near(8, final)), "the measured display boxes were not found")
    for pos in (8, second[0]):
        if not near(pos, final):
            _write(display, pos, initial, final)
    owners = {n.value: n for n in read_names(bytes(rf)) if n.object_id is not None}
    for (name, corner, halves, center, draw), v, nv in zip(_PLANE_LAYOUTS, views, new_views, strict=True):
        at = owners[name].offset
        _write(rf, at + corner, v[2], nv[2])
        _write(rf, at + halves, v[1], nv[1])
        _write(rf, at + center, v[0][:3], nv[0][:3])
        if any(abs(a - b) > 1e-12 for a, b in zip(unpack_from("<4d", display, second[0] + draw), nv[1])):
            _write(display, second[0] + draw, v[1], nv[1])


def _circle_resource(variant):
    key = "circle:" + variant
    if key not in _CACHE:
        file, digest = CIRCLE[variant]
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled diameter records changed")
        with ZipFile(BytesIO(data)) as z:
            delta = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                               for s, o, new, ctx, old in json.loads(z.read(n))]
                     for n in z.namelist() if n.startswith("delta/")}
        _CACHE[key] = delta
    return _CACHE[key]


def check_circle_source(streams):
    """(label, points) when the source is the measured never-dimensioned sketch with three lines, a circle and an
    arc (sw-dims-01 C-circle-arc 00g), or the same without the arc (six points: sw-dims-02 C-circle-only 00g)."""
    from .native_body_position import PARTITION
    from .native_cylinder_2024_records import _length_format
    from .native_loose_d1_create import _EMPTY as _PART_EMPTY, _label
    from .sldtree.archive import read_classes
    rf = streams.get(HISTORY)
    need(rf is not None and PMI not in streams, "source already carries a semantic dimension table")
    need(sha256(streams[PARTITION]).hexdigest() == _PART_EMPTY, "source is not a zero-body part")
    need(not any(c in rf for c in (b"moLengthParameter_c", b"moAngleParameter_c", b"sgCircleDim")),
         "source already contains dimension records (active or deleted)")
    need(rf.count(b"sgLineHandle") == 1 and rf.count(b"sgArcHandle") == 1 and rf.count(b"moProfileFeature_c") == 1,
         "the sketch is not the measured three lines, circle and arc")
    pts = _points(rf)
    need(len(pts) in (6, 9), "expected the measured nine sketch points (three lines, circle, arc)")
    unit, places = _length_format(streams[CONFIG], read_classes(streams[CONFIG]))
    need((unit, places) == (0.0254, 2), "document display units differ from the measured inch/2-place layout")
    return _label(rf), pts


def circle_of(pts):
    (cx, cy), (rx, ry) = pts[_C_CENTER], pts[_C_RIM]
    r = hypot(rx - cx, ry - cy)
    need(r > 1e-9, "zero-radius circle")
    return (cx, cy), r


def default_diameter_anchor_mm(pts):
    """As measured (C-circle-arc): up and to the right of the circle, 45 degrees, 2.1213 radii from the center."""
    (cx, cy), r = circle_of(pts)
    d = 1.5 * r
    return ((cx + d) * 1000, (cy + d) * 1000, 0.1)


def _circle_text(value):
    return b"&lt;MOD-DIAM&gt;" + format(_shown(value), "f").encode()


def _circle_semantic(leaf, label, value):
    from uuid import NAMESPACE_URL, uuid5
    from .native_counterbore_pmi import caption_string
    from .native_patterned_pmi import _database, _dimension
    name = ("D1@" + label).encode()
    row = _dimension(name, b"Diameter", value, b"<MOD-DIAM><DIM>", 0, 10)
    local = caption_string(b"<objID=10>")
    qualified = ("<objID=10><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    key = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=10" % (leaf, name.decode()))).encode("ascii")
    return _database(((key, row.replace(local, caption_string(qualified))),))


def add_first_diameter(source_bytes, anchor_mm=None, value=None):
    """Return new archive bytes with one driving diameter D1 on the circle of the measured never-dimensioned sketch
    (three lines, a circle, an arc).  The circle keeps its size: value, when given (FreeCAD's datum, m), must be
    its diameter."""
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts = check_circle_source(streams)
    (cx, cy), r = circle_of(pts)
    diameter = 2 * r
    need(value is None or abs(value - diameter) < 1e-12, "the diameter must equal the circle's (resizing is not measured)")
    if anchor_mm is None:
        anchor_mm = default_diameter_anchor_mm(pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    ux, uy = anchor[0] - cx, anchor[1] - cy
    dist = hypot(ux, uy)
    need(dist > r + 1e-9, "the diameter callout must be outside the circle (as measured)")
    variant = "a" if ux >= 0 else "b"            # measured callouts: up-right (a) and up-left (b) of the circle
    if len(pts) == 6:
        # without the arc one record serves every side: runs\sw-dims-04 C-only-left (28,57), C-only-left-low (28,33)
        # and C-only-right-low (52,33) are the up-right capture's records with only the callout fields changed
        variant = "only"
    delta = _circle_resource(variant)
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000)
    need(len(scalars) == 1 and scalars[0].object_id == 27, "the measured diameter record did not fit this source")
    sc = scalars[0].offset
    for off in _C_COPIES:
        pack_into("<d", rf, sc + off, diameter)
    display = bytearray(_transplant(streams[_DISPLAY], delta[_DISPLAY]))
    from .native_body_position import LIGHTWEIGHT
    _circle_records_to_sketch(rf, display, sc, pts, _circle_ccw(streams[LIGHTWEIGHT], pts, r))
    pack_into("<3d", rf, sc + _C_TRIPLE, *anchor)
    for off in _C_UNITS:
        pack_into("<2d", rf, sc + off, ux / dist, uy / dist)
    pack_into("<d", rf, sc + _C_RATIO, dist / r)
    pack_into("<d", rf, sc + _C_BEYOND, dist - r)
    rf = bytes(rf)
    need(_same_points(_points(rf), pts) and rf.count(b"sgCircleDim") == 1, "new diameter disagrees with the sketch")
    cfg = bytearray(_transplant(streams[CONFIG], delta[CONFIG]))
    for off in _C_CFG_SHOWN:
        pack_into("<d", cfg, off, int(_shown(diameter) * 100) * 0.01)
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D1">&lt;MOD-DIAM&gt;([.0-9]+)</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    new = {HISTORY: rf, CONFIG: bytes(cfg), KEYWORDS: key[:m[0].start(0)] + b'<Dimension Name="D1">'
           + _circle_text(diameter) + b"</Dimension>" + key[m[0].end(0):],
           _DISPLAY: bytes(display)}
    # SOLIDWORKS' save of the circle and arc sketch left the model header's view box at the lines' extent; its save
    # with the diameter (C-circle-arc 01) brings it to the lightweight box, which already covers the circle and arc.
    from .native_body_position import LIGHTWEIGHT
    hdr = bytearray(_log(streams[HEADER], label))
    need(len(hdr) >= 160, "model header too short")
    hdr[len(hdr) - 160:len(hdr) - 80] = streams[LIGHTWEIGHT][4:84]
    new[HEADER] = new["Header2"] = bytes(hdr)
    # Likewise the lightweight plane views (Front, Top, Right): set to the views of the sketch's whole extent.
    new[LIGHTWEIGHT] = _circle_plane_views(streams[LIGHTWEIGHT], pts)
    core = codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True))
    loaded = _insert_pmi(core, _circle_semantic(_leaf(streams), label, diameter), codec)
    out = omit_stale_thumbnails(codec, loaded)
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(PMI in check and check[HISTORY] == rf, "output re-read failed")
    return out


# --------------------------------------------------------------------------- the arc's radius as the first dimension
# Measured in runs\sw-dims-02 R-arc-first 00g -> 01-radius-added (callout 68,50) and R-arc-first-b (callout 74,36:
# the same records, only SOLIDWORKS' display counters differ), R-arc-moved (arc 58..70,42 R6): the radius is D1
# (ID 27, kind byte 3, semantic kind Radial, text R<DIM>, object 10) in the diameter's record layout, 18 bytes
# shorter (its text "R" in place of "<MOD-DIAM>") and with the arc's ends at its end.  Offsets from the scalar:
# value +0, +984, +1242, +1306, +1322; callout +648; unit center -> callout +944 and +1138; distance over the
# radius +968; distance beyond it +976; the arc's center +1000 and +1048, its distance from the origin +1218; the
# arc's end +1712 and start +1736.  Config-0 shows the radius at +878 and +5434.
RADIUS_FIRST = ("loose-dim-radius-first-2024-clean.bin", "6fe1dba1cd5aee63268536497f4c4baefa2204a7eb01b97e722328464153073d")
_RF_COPIES = (0, 984, 1242, 1306, 1322)
_RF_TRIPLE, _RF_UNITS, _RF_RATIO, _RF_BEYOND = 648, (944, 1138), 968, 976
_RF_CENTERS, _RF_CENTER_NORM, _RF_ENDS = (1000, 1048), 1218, (1712, 1736)
_RF_CFG_SHOWN = (878, 5434)


def _radius_first_resource():
    if "radius-first" not in _CACHE:
        file, digest = RADIUS_FIRST
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled first-radius records changed")
        with ZipFile(BytesIO(data)) as z:
            _CACHE["radius-first"] = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                                                for s, o, new, ctx, old in json.loads(z.read(n))]
                                      for n in z.namelist() if n.startswith("delta/")}
    return _CACHE["radius-first"]


def _radius_text(value):
    """SOLIDWORKS writes a radius without trailing zeros (R0.2 for 0.20 in)."""
    text = format(_shown(value), "f")
    return "R" + (text.rstrip("0").rstrip(".") if "." in text else text)


def add_first_radius(source_bytes, anchor_mm=None, value=None):
    """Return new archive bytes with one driving radius D1 on the arc of the measured never-dimensioned sketch (three
    lines, a circle, an arc).  The arc keeps its size: value, when given (m), must be its radius."""
    from .native_body_position import LIGHTWEIGHT
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts = check_circle_source(streams)
    (ax, ay), _ = arc_of(pts)
    r = hypot(pts[8][0] - ax, pts[8][1] - ay)     # SOLIDWORKS' value is the end's distance (R-arc-moved: last bits)
    need(value is None or abs(value - r) < 1e-12, "the radius must equal the arc's (resizing is not measured)")
    if anchor_mm is None:
        anchor_mm = default_radius_anchor_mm(pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    ux, uy = anchor[0] - ax, anchor[1] - ay
    dist = hypot(ux, uy)
    need(dist > r + 1e-9, "the radius callout must be outside the arc's circle (as measured)")
    delta = _radius_first_resource()
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000)
    need(len(scalars) == 1 and scalars[0].object_id == 27, "the measured radius record did not fit this source")
    sc = scalars[0].offset
    need(rf[sc + _KIND_AT] == _RADIUS_KIND, "the measured radius record did not fit this source")
    for off in _RF_COPIES:
        pack_into("<d", rf, sc + off, r)
    display = bytearray(_transplant(streams[_DISPLAY], delta[_DISPLAY]))
    (_, cr) = circle_of(pts)
    _circle_records_to_sketch(rf, display, sc, pts, _circle_ccw(streams[LIGHTWEIGHT], pts, cr), center_of=arc_of,
                              copies=_RF_CENTERS, norm=_RF_CENTER_NORM, ends=_RF_ENDS)
    pack_into("<3d", rf, sc + _RF_TRIPLE, *anchor)
    for off in _RF_UNITS:
        pack_into("<2d", rf, sc + off, ux / dist, uy / dist)
    pack_into("<d", rf, sc + _RF_RATIO, dist / r)
    pack_into("<d", rf, sc + _RF_BEYOND, dist - r)
    rf = bytes(rf)
    need(_same_points(_points(rf), pts) and rf.count(b"sgCircleDim") == 1, "new radius disagrees with the sketch")
    cfg = bytearray(_transplant(streams[CONFIG], delta[CONFIG]))
    for off in _RF_CFG_SHOWN:
        pack_into("<d", cfg, off, int(_shown(r) * 100) * 0.01)
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D1">R[.0-9]+</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    new = {HISTORY: rf, CONFIG: bytes(cfg), _DISPLAY: bytes(display),
           KEYWORDS: key[:m[0].start(0)] + b'<Dimension Name="D1">' + _radius_text(r).encode() + b"</Dimension>"
           + key[m[0].end(0):]}
    # the model header's view box and the plane views, as for the first diameter (the same sketch extent)
    hdr = bytearray(_log(streams[HEADER], label))
    need(len(hdr) >= 160, "model header too short")
    hdr[len(hdr) - 160:len(hdr) - 80] = streams[LIGHTWEIGHT][4:84]
    new[HEADER] = new["Header2"] = bytes(hdr)
    new[LIGHTWEIGHT] = _circle_plane_views(streams[LIGHTWEIGHT], pts)
    core = codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True))
    loaded = _insert_pmi(core, _radius_semantic(_leaf(streams), label, r), codec)
    out = omit_stale_thumbnails(codec, loaded)
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(PMI in check and check[HISTORY] == rf, "output re-read failed")
    return out


# --------------------------------------------------------------------------- the arc's radius re-added after its delete
# Measured in runs\sw-dims-02 R-arc-first 03-radius-deleted -> 04-radius-readded (callout 68,50) -> 05 (R 6 -> 4):
# the deleted radius stays as a retired record (ID 27, status 0x10002; its display record grows by 143 bytes); the
# re-added radius is ID 28, named D1, semantic object 11 (the only semantic row), its record 158 bytes after the
# retired one, in the first radius's layout with the display fields 15 bytes nearer: value +0, +969, +1227, +1291,
# +1307; callout +633; unit center -> callout +929 and +1123; distance over the radius +953; beyond it +961; the arc's
# center +985 and +1033, its distance from the origin +1203; the arc's end +1697 and start +1721.  Config-0 keeps the
# deleted radius's shown value at +878 and +5434 (the same value).  Only a re-add of the radius alone is measured.
RADIUS_READD = ("loose-dim-radius-readd-2024.bin", "5c31f401533b24ee55bb43a3a778ccf30ed268c07dcea887c8808db00829fd4b")
_RA_SHIFT = -15
_RA_COPIES = tuple(o + _RA_SHIFT if o else 0 for o in _RF_COPIES)
_RA_TRIPLE, _RA_UNITS = _RF_TRIPLE + _RA_SHIFT, tuple(o + _RA_SHIFT for o in _RF_UNITS)
_RA_RATIO, _RA_BEYOND = _RF_RATIO + _RA_SHIFT, _RF_BEYOND + _RA_SHIFT
_RA_CENTERS, _RA_CENTER_NORM = tuple(o + _RA_SHIFT for o in _RF_CENTERS), _RF_CENTER_NORM + _RA_SHIFT
_RA_ENDS = tuple(o + _RA_SHIFT for o in _RF_ENDS)
# the measured sketch: _C_MEASURED with the arc at R 6 (02-radius-edited), its ends as SOLIDWORKS stored them
_RA_MEASURED = _C_MEASURED[:7] + ((0.059000000000000004, 0.04), (0.07100000000000001, 0.04))


def _radius_readd_resource():
    if "radius-readd" not in _CACHE:
        file, digest = RADIUS_READD
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled re-added radius records changed")
        with ZipFile(BytesIO(data)) as z:
            _CACHE["radius-readd"] = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                                                for s, o, new, ctx, old in json.loads(z.read(n))]
                                      for n in z.namelist() if n.startswith("delta/")}
    return _CACHE["radius-readd"]


def _radius_records(streams):
    """[(scalar, retired)] of the circle and arc sketch's radius records, oldest first, when every dimension record is
    the arc's radius (and the sketch the measured nine points), else None."""
    rf = streams.get(HISTORY, b"")
    if not (PMI in streams and rf.count(b"sgArcHandle") == 1 and rf.count(b"sgCircleDim") == 1
            and rf.count(b"moAngleParameter_c") == 0):
        return None
    scalars = sorted(read_scalars(rf, read_names(rf), sw_version=17000), key=lambda s: s.offset)
    if not scalars or any(rf[s.offset + _KIND_AT] != _RADIUS_KIND for s in scalars):
        return None
    try:
        if len(_points(rf)) != 9:
            return None
    except Refused:
        return None
    return [(s, unpack_from("<I", rf, s.offset + 35)[0] == 0x10002) for s in scalars]


def retired_radius(source_bytes):
    """True when the file's only dimension is the arc's radius, deleted (SOLIDWORKS keeps it retired: R-arc-first 03)."""
    try:
        streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](source_bytes).streams.items()}
        recs = _radius_records(streams)
    except (Refused, ValueError, KeyError):
        return False
    return recs is not None and len(recs) == 1 and recs[0][0].object_id == 27 and recs[0][1]


def _readded_radius(streams):
    """The live re-added radius's scalar offset (R-arc-first 04: retired ID 27, live ID 28 158 bytes on), else None."""
    recs = _radius_records(streams)
    if not (recs is not None and [(s.object_id, retired) for s, retired in recs] == [(27, True), (28, False)]
            and recs[1][0].offset - recs[0][0].offset == 158):
        return None
    rf = streams[HISTORY]
    names = {n.offset: n.value for n in read_names(rf)}
    need(names.get(recs[1][0].name_offset) == "D1", "unexpected name of the re-added radius")
    return recs[1][0].offset


def add_radius_readd(source_bytes, anchor_mm=None, value=None):
    """Return new archive bytes with the arc's radius re-added as the driving D1 (ID 28, object 11) after its delete
    (SOLIDWORKS' retired radius stays).  The arc keeps its size: value, when given (m), must be its radius."""
    from .native_body_position import LIGHTWEIGHT
    from .native_counterbore_pmi import caption_string
    from .native_loose_d1_create import _label
    from .native_patterned_pmi import _database, _dimension
    from uuid import NAMESPACE_URL, uuid5
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    recs = _radius_records(streams)
    need(recs is not None and len(recs) == 1 and recs[0][0].object_id == 27 and recs[0][1],
         "expected the arc's radius as the sketch's one dimension, deleted")
    label = _label(streams[HISTORY])
    pts = _points(streams[HISTORY])
    (ax, ay), _ = arc_of(pts)
    r = hypot(pts[8][0] - ax, pts[8][1] - ay)
    need(value is None or abs(value - r) < 1e-12, "the radius must equal the arc's (resizing is not measured)")
    if anchor_mm is None:
        anchor_mm = default_radius_anchor_mm(pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    ux, uy = anchor[0] - ax, anchor[1] - ay
    dist = hypot(ux, uy)
    need(dist > r + 1e-9, "the radius callout must be outside the arc's circle (as measured)")
    delta = _radius_readd_resource()
    retired = recs[0][0].offset
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    scalars = sorted(read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000), key=lambda s: s.offset)
    need([s.object_id for s in scalars] == [27, 28] and scalars[0].offset == retired
         and scalars[1].offset - retired == 158 and rf[scalars[1].offset + _KIND_AT] == _RADIUS_KIND
         and unpack_from("<I", rf, retired + 35)[0] == 0x10002, "the measured radius record did not fit this source")
    sc = scalars[1].offset
    for off in _RA_COPIES:
        pack_into("<d", rf, sc + off, r)
    display = bytearray(_transplant(streams[_DISPLAY], delta[_DISPLAY]))
    (_, cr) = circle_of(pts)
    _circle_records_to_sketch(rf, display, sc, pts, _circle_ccw(streams[LIGHTWEIGHT], pts, cr), center_of=arc_of,
                              copies=_RA_CENTERS, norm=_RA_CENTER_NORM, ends=_RA_ENDS, measured=_RA_MEASURED)
    pack_into("<3d", rf, sc + _RA_TRIPLE, *anchor)
    for off in _RA_UNITS:
        pack_into("<2d", rf, sc + off, ux / dist, uy / dist)
    pack_into("<d", rf, sc + _RA_RATIO, dist / r)
    pack_into("<d", rf, sc + _RA_BEYOND, dist - r)
    rf = bytes(rf)
    need(_same_points(_points(rf), pts) and rf.count(b"sgCircleDim") == 1, "new radius disagrees with the sketch")
    cfg = bytearray(_transplant(streams[CONFIG], delta[CONFIG]))
    for off in _RF_CFG_SHOWN:
        pack_into("<d", cfg, off, int(_shown(r) * 100) * 0.01)
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D1">R[.0-9]+</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    name = ("D1@" + label).encode()
    row = _dimension(name, b"Radial", r, b"R<DIM>", 0, 11)
    local = caption_string(b"<objID=11>")
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    qualified = ("<objID=11><config Name=Default,ID=0><component Name=" + _leaf(streams) + ">").encode()
    pkey = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=11" % (_leaf(streams), name.decode()))).encode("ascii")
    new = {HISTORY: rf, CONFIG: bytes(cfg), _DISPLAY: bytes(display),
           KEYWORDS: key[:m[0].start(0)] + b'<Dimension Name="D1">' + _radius_text(r).encode() + b"</Dimension>"
           + key[m[0].end(0):],
           PMI: _database(((pkey, row.replace(local, caption_string(qualified))),))}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


def _radius_semantic(leaf, label, value):
    from uuid import NAMESPACE_URL, uuid5
    from .native_counterbore_pmi import caption_string
    from .native_patterned_pmi import _database, _dimension
    name = ("D1@" + label).encode()
    row = _dimension(name, b"Radial", value, b"R<DIM>", 0, 10)
    local = caption_string(b"<objID=10>")
    qualified = ("<objID=10><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    key = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=10" % (leaf, name.decode()))).encode("ascii")
    return _database(((key, row.replace(local, caption_string(qualified))),))


# --------------------------------------------------------------------------- the circle's diameter after the first radius
# Measured in runs\sw-dims-02 CR-both 01-radius-added -> 02-diameter-added (callout 52,57): the diameter is D2
# (ID 28, kind byte 15, semantic kind Diameter, text <MOD-DIAM><DIM>, object 11), its record 158 bytes after D1's;
# D1's display record grows by 143 bytes (its fields 143 further on) and SOLIDWORKS re-places D1's callout at the
# arc's center + unit * (radius + distance beyond), z 0.  Offsets from D2's scalar: value +0, +2528, +2786, +2828,
# +2844; callout +2199; circle center +2544, +2592, its distance from the origin +2762; unit center -> callout +2488
# and +2682; distance over the radius +2512; beyond the rim +2520.  Config-0 shows the diameter at +878 and +7494.
DIAMETER_AFTER_RADIUS = ("loose-dim-diameter-after-radius-2024-clean.bin", "d303ba72f3b72ff3b584ad496bc4196e9a7d0904d9cb3dd810f1cd1520ff9768")
_CR_COPIES, _CR_TRIPLE, _CR_CENTERS, _CR_CENTER_NORM = (0, 2528, 2786, 2828, 2844), 2199, (2544, 2592), 2762
_CR_UNITS, _CR_RATIO, _CR_BEYOND, _CR_CFG_SHOWN = (2488, 2682), 2512, 2520, (878, 7494)


def _diameter_after_radius_resource():
    if "diameter-after-radius" not in _CACHE:
        file, digest = DIAMETER_AFTER_RADIUS
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled diameter-after-radius records changed")
        with ZipFile(BytesIO(data)) as z:
            _CACHE["diameter-after-radius"] = {
                n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                          for s, o, new, ctx, old in json.loads(z.read(n))]
                for n in z.namelist() if n.startswith("delta/")}
    return _CACHE["diameter-after-radius"]


def add_diameter_after_radius(source_bytes, anchor_mm=None, value=None):
    """Return new archive bytes with a driving diameter D2 on the circle, next to the arc's radius D1
    (add_first_radius / edit_radius, or SOLIDWORKS' saves of them).  The circle keeps its size."""
    from .native_counterbore_pmi import caption_string
    from .native_loose_d1_create import _label
    from .native_patterned_pmi import _database, _dimension, read_hash_rows
    from uuid import NAMESPACE_URL, uuid5
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    d1 = _first_radius(streams)
    need(d1 is not None, "expected the arc's radius as the sketch's one dimension")
    label = _label(streams[HISTORY])
    pts = _points(streams[HISTORY])
    (cx, cy), r = circle_of(pts)
    diameter = 2 * r
    need(value is None or abs(value - diameter) < 1e-12, "the diameter must equal the circle's (resizing is not measured)")
    if anchor_mm is None:
        anchor_mm = default_diameter_anchor_mm(pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    ux, uy = anchor[0] - cx, anchor[1] - cy
    dist = hypot(ux, uy)
    need(dist > r + 1e-9, "the diameter callout must be outside the circle (as measured)")
    old = streams[HISTORY]
    (ax, ay), _ = arc_of(pts)
    d1_r = unpack_from("<d", old, d1)[0]
    d1_unit = unpack_from("<2d", old, d1 + _RF_UNITS[0])
    d1_beyond = unpack_from("<d", old, d1 + _RF_BEYOND)[0]
    delta = _diameter_after_radius_resource()
    rf = bytearray(_transplant(old, delta[HISTORY]))
    scalars = sorted(read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000), key=lambda s: s.offset)
    need([s.object_id for s in scalars] == [27, 28] and scalars[0].offset == d1 and scalars[1].offset - d1 == 158
         and rf[scalars[1].offset + _KIND_AT] == _DIAMETER_KIND, "the measured diameter record did not fit this source")
    sc = scalars[1].offset
    for off in _CR_COPIES:
        pack_into("<d", rf, sc + off, diameter)
    pack_into("<3d", rf, sc + _CR_TRIPLE, *anchor)
    (mx, my), _ = circle_of(_C_MEASURED)
    for off in _CR_CENTERS:
        _write(rf, sc + off, (mx, my), (cx, cy))
    _write(rf, sc + _CR_CENTER_NORM, (hypot(mx, my),), (hypot(cx, cy),))
    for off in _CR_UNITS:
        pack_into("<2d", rf, sc + off, ux / dist, uy / dist)
    pack_into("<d", rf, sc + _CR_RATIO, dist / r)
    pack_into("<d", rf, sc + _CR_BEYOND, dist - r)
    # D1's display fields, now 143 bytes further on, are the source's; its callout re-placed as SOLIDWORKS does
    for off, n in [(o, 8) for o in _RF_COPIES[1:] + (_RF_RATIO, _RF_BEYOND, _RF_CENTER_NORM)] +                   [(o, 16) for o in _RF_UNITS + _RF_CENTERS + _RF_ENDS]:
        rf[d1 + off + _D1_DISPLAY_SHIFT:d1 + off + _D1_DISPLAY_SHIFT + n] = old[d1 + off:d1 + off + n]
    reach = d1_r + d1_beyond
    pack_into("<3d", rf, d1 + _RF_TRIPLE + _D1_DISPLAY_SHIFT, ax + d1_unit[0] * reach, ay + d1_unit[1] * reach, 0.0)
    rf = bytes(rf)
    need(_same_points(_points(rf), pts), "new diameter disagrees with the sketch")
    cfg = bytearray(_transplant(streams[CONFIG], delta[CONFIG]))
    for off in _CR_CFG_SHOWN:
        pack_into("<d", cfg, off, int(_shown(diameter) * 100) * 0.01)
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D2">&lt;MOD-DIAM&gt;([.0-9]+)</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    key = key[:m[0].start(1)] + format(_shown(diameter), "f").encode() + key[m[0].end(1):]
    rows = read_hash_rows(streams[PMI])
    need(len(rows) == 1, "unexpected semantic rows for D1")
    leaf = _leaf(streams)
    name = ("D2@" + label).encode()
    row = _dimension(name, b"Diameter", diameter, b"<MOD-DIAM><DIM>", 0, 11)
    local = caption_string(b"<objID=11>")
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    qualified = ("<objID=11><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    pkey = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=11" % (leaf, name.decode()))).encode("ascii")
    new = {HISTORY: rf, CONFIG: bytes(cfg), KEYWORDS: key,
           PMI: _database((rows[0], (pkey, row.replace(local, caption_string(qualified)))))}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


# --------------------------------------------------------------------------- the circle's diameter re-added next to the radius
# Measured in runs\sw-dims-01 C-circle-arc: 03 (diameter D1 ID 27, the arc's radius D2 ID 28) -> 04-diameter-deleted
# (ID 27 retired) -> 05-diameter-readded (callout 52,57, as first added) -> 06 (D1 18 -> 17 mm).  The re-added diameter
# is ID 29, named D1, 143 bytes after the radius, in the diameter-after-radius layout (_CR_*: value +0, +2528, +2786,
# +2828, +2844; callout +2199; centers +2544/+2592, center distance +2762; units +2488/+2682; ratio +2512; beyond
# +2520); semantic rows D1 (object 12) and D2 (object 11).  Its value edit changes +0, +2528, +2786 (06), as the
# first diameter's edit does.  Only the diameter re-added with the circle as it is is measured; the radius stays as
# it is (its edit in this state is not measured).
DIAMETER_READD = ("loose-dim-diameter-readd-2024.bin", "34d64d69bea9434f7b3a4cf85d646bafd9e49e4fa3ed733a9faf6a22b54cfdd6")


def _diameter_readd_records(streams):
    """(retired diameter, radius, re-added diameter or None) scalars of the circle and arc sketch whose diameter D1 was
    deleted next to the arc's radius D2 (C-circle-arc 04), or re-added (05); else None."""
    rf = streams.get(HISTORY, b"")
    if not (PMI in streams and rf.count(b"sgArcHandle") == 1 and rf.count(b"sgCircleDim") == 1
            and rf.count(b"moAngleParameter_c") == 0):
        return None
    scalars = sorted(read_scalars(rf, read_names(rf), sw_version=17000), key=lambda s: s.offset)
    ids, kinds = [s.object_id for s in scalars], [rf[s.offset + _KIND_AT] for s in scalars]
    status = [unpack_from("<I", rf, s.offset + 35)[0] for s in scalars]
    if not (ids[:2] == [27, 28] and kinds[:2] == [_DIAMETER_KIND, _RADIUS_KIND] and status[:2] == [0x10002, 2]
            and scalars[1].offset - scalars[0].offset == 158):
        return None
    try:
        if len(_points(rf)) != 9:
            return None
    except Refused:
        return None
    if len(scalars) == 2:
        return scalars[0], scalars[1], None
    if (ids == [27, 28, 29] and kinds[2] == _DIAMETER_KIND and status[2] == 2
            and scalars[2].offset - scalars[1].offset == 143):
        return scalars[0], scalars[1], scalars[2]
    return None


def deleted_diameter(source_bytes):
    """The arc's radius D2 (m) of a circle and arc sketch whose diameter D1 was deleted in SOLIDWORKS next to it
    (C-circle-arc 04), else None."""
    try:
        streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](source_bytes).streams.items()}
        recs = _diameter_readd_records(streams)
    except (Refused, ValueError, KeyError):
        return None
    return recs[1].value if recs is not None and recs[2] is None else None


def add_diameter_readd(source_bytes, anchor_mm=None, value=None):
    """Return new archive bytes with the circle's diameter re-added as D1 (ID 29, object 12) next to the arc's radius
    D2, the way SOLIDWORKS re-adds it (C-circle-arc 05).  The circle keeps its size: value, when given (m), must be
    its diameter."""
    from .native_counterbore_pmi import caption_string
    from .native_loose_d1_create import _label
    from .native_patterned_pmi import _database, _dimension, read_hash_rows
    from uuid import NAMESPACE_URL, uuid5
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    recs = _diameter_readd_records(streams)
    need(recs is not None and recs[2] is None, "expected the circle's diameter deleted next to the arc's radius")
    rows = read_hash_rows(streams[PMI])
    need(len(rows) == 1 and b"<objID=11>" in rows[0][1] and b"D2@" in rows[0][1], "unexpected semantic rows for D2")
    label, pts = _label(streams[HISTORY]), _points(streams[HISTORY])
    (cx, cy), r = circle_of(pts)
    diameter = 2 * r
    need(value is None or abs(value - diameter) < 1e-12, "the diameter must equal the circle's (resizing is not measured)")
    if anchor_mm is None:
        anchor_mm = default_diameter_anchor_mm(pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    ux, uy = anchor[0] - cx, anchor[1] - cy
    dist = hypot(ux, uy)
    need(dist > r + 1e-9, "the diameter callout must be outside the circle (as measured)")
    file, digest = DIAMETER_READD
    if "readd:diameter" not in _CACHE:
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled re-added diameter records changed")
        with ZipFile(BytesIO(data)) as z:
            _CACHE["readd:diameter"] = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                                                  for s, o, new, ctx, old in json.loads(z.read(n))]
                                        for n in z.namelist() if n.startswith("delta/")}
    delta = _CACHE["readd:diameter"]
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    after = _diameter_readd_records({HISTORY: bytes(rf), PMI: b""})
    need(after is not None and after[2] is not None and after[1].offset == recs[1].offset
         and after[1].value == recs[1].value, "the measured diameter record did not fit this source")
    names = {n.offset: n.value for n in read_names(bytes(rf))}
    need(names.get(after[2].name_offset) == "D1", "unexpected name of the re-added diameter")
    sc = after[2].offset
    for off in _CR_COPIES:
        pack_into("<d", rf, sc + off, diameter)
    pack_into("<3d", rf, sc + _CR_TRIPLE, *anchor)
    (mx, my), _ = circle_of(_C_MEASURED)
    for off in _CR_CENTERS:
        _write(rf, sc + off, (mx, my), (cx, cy))
    _write(rf, sc + _CR_CENTER_NORM, (hypot(mx, my),), (hypot(cx, cy),))
    for off in _CR_UNITS:
        pack_into("<2d", rf, sc + off, ux / dist, uy / dist)
    pack_into("<d", rf, sc + _CR_RATIO, dist / r)
    pack_into("<d", rf, sc + _CR_BEYOND, dist - r)
    rf = bytes(rf)
    need(_same_points(_points(rf), pts), "the re-added diameter disagrees with the sketch")
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D1">&lt;MOD-DIAM&gt;([.0-9]+)</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    key = key[:m[0].start(1)] + format(_shown(diameter), "f").encode() + key[m[0].end(1):]
    leaf = _leaf(streams)
    name = ("D1@" + label).encode()
    row = _dimension(name, b"Diameter", diameter, b"<MOD-DIAM><DIM>", 0, 12)
    local = caption_string(b"<objID=12>")
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    qualified = ("<objID=12><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    pkey = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=12" % (leaf, name.decode()))).encode("ascii")
    new = {HISTORY: rf, CONFIG: _transplant(streams[CONFIG], delta[CONFIG]), KEYWORDS: key,
           _DISPLAY: _transplant(streams[_DISPLAY], delta[_DISPLAY]),
           PMI: _database((rows[0], (pkey, row.replace(local, caption_string(qualified)))))}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


# --------------------------------------------------------------------------- diameter value changed (circle resized)
# Measured in runs\sw-dims-01 C-circle-arc 01-diameter-added -> 02-diameter-edited (D1 16 -> 18 mm in SOLIDWORKS):
# the circle's rim point (sketch point 5, and its two display copies) moves out from the center; the value copies at
# +0, +1002, +1260 change (+1324/+1340 and the callout, unit, ratio and distance fields stay as they were); the view
# and display boxes follow the sketch's new extent (lines, circle box, arc box), exactly as for the moved lines; the
# feature index, the semantic value and, where the file has it, the Config-0 shown value change.  SOLIDWORKS put its
# rim point where its solver left it; FreeWorks keeps the rim's direction from the center.
_C_EDIT_COPIES = (0, 1002, 1260)


def _arc_box(center, start, end, ccw_from_start):
    """Points spanning the box of the arc from start to end, counter-clockwise when ccw_from_start (else from end)."""
    from math import atan2, cos, pi, sin
    (cx, cy), r = center, hypot(start[0] - center[0], start[1] - center[1])
    a, b = (start, end) if ccw_from_start else (end, start)
    a0, sweep = atan2(a[1] - cy, a[0] - cx), (atan2(b[1] - cy, b[0] - cx) - atan2(a[1] - cy, a[0] - cx)) % (2 * pi)
    pts = [start, end]
    for k in range(4):
        t = k * pi / 2
        if (t - a0) % (2 * pi) <= sweep:
            pts.append((cx + r * cos(t), cy + r * sin(t)))
    return pts


def _circle_extent(pts, radius, ccw):
    (cx, cy) = pts[_C_CENTER]
    box = list(pts[:4]) + [(cx - radius, cy - radius), (cx + radius, cy + radius)]
    return box + _arc_box(pts[6], pts[7], pts[8], ccw) if len(pts) == 9 else box


def _circle_dim_roster(streams):
    """The scalar offset of the one diameter FreeWorks (or SOLIDWORKS after it) keeps on the measured circle sketch."""
    rf = streams.get(HISTORY, b"")
    need(PMI in streams and rf.count(b"sgArcHandle") == 1 and rf.count(b"sgCircleDim") == 1
         and rf.count(b"moAngleParameter_c") == 0, "not the measured circle sketch with one diameter")
    scalars = read_scalars(rf, read_names(rf), sw_version=17000)
    need(len(scalars) == 1 and scalars[0].object_id == 27 and unpack_from("<I", rf, scalars[0].offset + 35)[0] != 0x10002
         and rf[scalars[0].offset + _KIND_AT] == _DIAMETER_KIND, "expected the one live diameter D1")
    need(len(_points(rf)) == 9, "expected the measured nine sketch points (three lines, circle, arc)")
    return scalars[0].offset


def _circle_dims(streams):
    """(D1 scalar offset, D2 scalar offset or None) of the measured circle sketch carrying the circle's diameter D1
    and, after it, possibly the arc's radius D2 (add_radius, or SOLIDWORKS' save of it).  Also the sketch without
    the arc (runs\\sw-dims-02 C-circle-only), which has the diameter only."""
    rf = streams.get(HISTORY, b"")
    need(PMI in streams and rf.count(b"sgArcHandle") == 1 and rf.count(b"sgCircleDim") == 1
         and rf.count(b"moAngleParameter_c") == 0, "not the measured circle sketch with one diameter")
    scalars = sorted(read_scalars(rf, read_names(rf), sw_version=17000), key=lambda s: s.offset)
    need(not any(unpack_from("<I", rf, s.offset + 35)[0] == 0x10002 for s in scalars), "a driven dimension is present")
    n_points = len(_points(rf))
    need(n_points in (6, 9), "expected the measured sketch points (three lines, a circle, and an arc or none)")
    need(rf[scalars[0].offset + _KIND_AT] == _DIAMETER_KIND, "the first dimension is not the circle's diameter")
    if [s.object_id for s in scalars] == [27]:
        return scalars[0].offset, None
    need(n_points == 9 and [s.object_id for s in scalars] == [27, 28] and scalars[1].offset - scalars[0].offset == 158
         and rf[scalars[1].offset + _KIND_AT] == _RADIUS_KIND,
         "expected the circle's diameter D1, and the arc's radius D2 after it")
    return scalars[0].offset, scalars[1].offset


def _circle_ccw(light, pts, radius):
    from .native_loose_polyline import _display_bounds
    box = unpack_from("<10d", light, 4)
    ccw = [c for c in (True, False)
           if all(abs(a - b) < 2e-12 for a, b in zip(_display_bounds(_circle_extent(pts, radius, c))[0], box))]
    need(len(ccw) >= 1, "the stored view box does not match the circle sketch")
    return ccw[0]


def _circle_plane_views(light, pts):
    from .native_loose_polyline import _display_bounds
    _, r = circle_of(pts)
    need(len(light) == 1437, "unmeasured lightweight header")
    _, views = _display_bounds(_circle_extent(pts, r, _circle_ccw(light, pts, r)))
    out = bytearray(light)
    for lw, (view, halves, _) in zip((341, 735, 1133), views, strict=True):
        pack_into("<10d", out, lw, *view)
        pack_into("<4d", out, lw + 204, *halves)
    return bytes(out)


def edit_diameter(source_bytes, diameter_mm, *, rim_mm=None):
    """Return new archive bytes of a file carrying the circle's diameter D1 (add_first_diameter, or SOLIDWORKS' later
    save of it) with D1 set to diameter_mm and the circle resized about its center; the lines and the arc stay.
    rim_mm places the circle's rim point (tests reproducing SOLIDWORKS); by default it keeps its direction."""
    from .native_body_position import LIGHTWEIGHT
    from .native_counterbore_pmi import caption_offset
    from .native_loose_d1_create import _label
    from .native_patterned_pmi import read_hash_rows
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    readd = _diameter_readd_records(streams)
    if readd is not None and readd[2] is not None:
        # re-added after its delete next to the radius (C-circle-arc 05 -> 06): copies +0, +2528, +2786, object 12
        sc, radius_sc, copies, obj = readd[2].offset, readd[1].offset, _CR_COPIES[:3], 12
    else:
        sc, radius_sc = _circle_dims(streams)
        # with the radius D2 after it, D1's display fields sit _D1_DISPLAY_SHIFT further on (runs\sw-dims-03
        # R-then-D1-edit 03 -> 04 / 05: value copies +0, +1145, +1403)
        shift = 0 if radius_sc is None else _D1_DISPLAY_SHIFT
        copies, obj = tuple(o + (shift if o else 0) for o in _C_EDIT_COPIES), 10
    rf = bytearray(streams[HISTORY])
    label = _label(bytes(rf))
    pts = _points(bytes(rf))
    (cx, cy), r = circle_of(pts)
    new_d = diameter_mm / 1000.0
    need(1e-6 < new_d < 5, "diameter out of range")
    was = unpack_from("<d", rf, sc)[0]
    need(abs(was - 2 * r) < 1e-12, "the stored diameter does not match the circle")
    rim = pts[_C_RIM]
    if rim_mm is None:
        k = new_d / 2 / r
        new_rim = (cx + (rim[0] - cx) * k, cy + (rim[1] - cy) * k)
    else:
        new_rim = (rim_mm[0] / 1000.0, rim_mm[1] / 1000.0)
        need(abs(hypot(new_rim[0] - cx, new_rim[1] - cy) - new_d / 2) < 1e-9, "rim point off the circle")
    # the rim point record: the sixth sketch point after the profile feature
    start = bytes(rf).find(b"moProfileFeature_c")
    fields = [m.start(1) for m in re.finditer(rb"\x00\x1e\x00(.{16})[\x00-\x05]\x00", bytes(rf), re.S)
              if m.start() > start and all(abs(v) < 5 for v in unpack_from("<2d", rf, m.start(1)))]
    need(len(fields) == len(pts), "sketch point records not found")
    _write(rf, fields[_C_RIM], rim, new_rim)
    for off in copies:
        _write(rf, sc + off, (was,), (new_d,))
    rf = bytes(rf)
    new_pts = list(pts)
    new_pts[_C_RIM] = new_rim
    need(_same_points(_points(rf), new_pts), "edited rim point did not read back")
    # display: the rim point's two copies, then the boxes
    display = bytearray(streams[_DISPLAY])
    hits = [m.start() for m in re.finditer(re.escape(pack("<2d", *rim)), display)]
    need(len(hits) == 2 and hits[1] - hits[0] == 24, "circle rim display copies not found")
    for h in hits:
        _write(display, h, rim, new_rim)
    light = streams[LIGHTWEIGHT][4:84]
    box = unpack_from("<10d", light)
    ccw = _circle_ccw(streams[LIGHTWEIGHT], pts, r)
    old_ext, new_ext = _circle_extent(pts, r, ccw), _circle_extent(new_pts, new_d / 2, ccw)
    config_name = "Default".encode("utf-16le") + b"\x00\x00\x00\x00"
    for pos in [8] + [m.end() for m in re.finditer(re.escape(config_name), display)]:
        if pos + 80 <= len(display) and all(abs(a - b) < 2e-13 for a, b in zip(unpack_from("<10d", display, pos), box)):
            display[pos:pos + 80] = light
    owners = {n.value: n for n in read_names(rf) if n.object_id is not None}
    changes = _geometry_caches(streams, bytearray(rf), owners, display, old_ext, new_ext)
    # texts
    key = streams[KEYWORDS]
    m = list(re.finditer(rb'<Dimension Name="D1">&lt;MOD-DIAM&gt;([.0-9]+)</Dimension>', key))
    need(len(m) == 1, "feature index entry for the diameter not found")
    key = key[:m[0].start(1)] + format(_shown(new_d), "f").encode() + key[m[0].end(1):]
    db = bytearray(streams[PMI])
    rows = read_hash_rows(streams[PMI])
    caption = ("D1@" + label).encode()
    row = next((r for _, r in rows if caption_string_in(r, caption)), None)
    need(len(rows) == (1 if radius_sc is None else 2) and row is not None and bytes(db).count(row) == 1,
         "semantic row for D1 not found")
    pos = caption_offset(row, caption, b"<MOD-DIAM><DIM>", b"Diameter", object_id=obj)
    pack_into(">d", db, bytes(db).index(row) + pos, new_d)
    cfg = bytearray(streams[CONFIG])
    shown = int(_shown(was) * 100) * 0.01
    slots = _C_CFG_SHOWN if radius_sc is None else _C_CFG_SHOWN[1:]     # with D2, +878 shows the radius
    if all(unpack_from("<d", cfg, off)[0] == shown for off in slots):
        for off in slots:
            pack_into("<d", cfg, off, int(_shown(new_d) * 100) * 0.01)
    changes.update({KEYWORDS: key, PMI: bytes(db), CONFIG: bytes(cfg)})
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, changes, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == changes[HISTORY] and check[PMI] == changes[PMI], "output re-read failed")
    return out


def diameter_of(source_bytes):
    """D1's stored diameter (m) of a file carrying the circle's diameter, or None."""
    streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](source_bytes).streams.items()}
    try:
        sc = _circle_dim_roster(streams)
    except Refused:
        return None
    return unpack_from("<d", streams[HISTORY], sc)[0]


# --------------------------------------------------------------------------- radius on the arc, next to the diameter
# Callout side: runs\sw-dims-03 (R-left-up 62,50, R-left-low 61,33, R-right-low 69,33) give the same records as
# 68,50 apart from the callout fields this writer sets, so any side outside the arc's circle is written.
# Measured in runs\sw-dims-01 C-circle-arc 02-diameter-edited -> 03-radius-added (callout 68,50: up and to the right of
# the arc's center).  The radius is D2 (ID 28, class sgEntHandle, semantic kind Radial, text R<DIM>, object 11); its
# parameter record follows D1's (158 bytes on), and D1's display record grows by 143 bytes, so D1's display fields
# sit 143 bytes further on.  Offsets from D2's scalar: value +0, +2528, +2786, +2828, +2844; callout +2217; arc center
# +2544, +2592; unit vector center -> callout +2488 and +2682; distance over the radius +2512; distance beyond the
# radius +2520.  On that save SOLIDWORKS also re-placed D1's callout at center + unit * (radius + distance beyond),
# z 0; Config-0 shows the radius at +878 and +5434 and D1 at +7494.
RADIUS = ("loose-dim-radius-add-2024-clean.bin", "8ac69188544600df63fda5f7c011245fbfb77992363b9587d8e590426baa0ba2")
_R_COPIES = (0, 2528, 2786, 2828, 2844)
_R_TRIPLE, _R_CENTERS, _R_UNITS, _R_RATIO, _R_BEYOND = 2217, (2544, 2592), (2488, 2682), 2512, 2520
_R_CFG_SHOWN, _R_CFG_D1 = (878, 5434), 7494
_R_ENDS, _R_CENTER_NORM = (3234, 3258), 2762     # the arc's end and start, its center's distance from the origin
_D1_DISPLAY_SHIFT = 143
_ARC_CENTER = 6


def _radius_resource():
    if "radius" not in _CACHE:
        file, digest = RADIUS
        data = (_TRIAL / file).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled radius records changed")
        with ZipFile(BytesIO(data)) as z:
            _CACHE["radius"] = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                                          for s, o, new, ctx, old in json.loads(z.read(n))]
                                for n in z.namelist() if n.startswith("delta/")}
    return _CACHE["radius"]


def arc_of(pts):
    need(len(pts) == 9, "the sketch has no arc")
    (ax, ay), (sx, sy), (ex, ey) = pts[6:9]
    r = hypot(sx - ax, sy - ay)
    need(r > 1e-9 and abs(hypot(ex - ax, ey - ay) - r) < 1e-12, "the arc's ends are not on one circle")
    return (ax, ay), r


def default_radius_anchor_mm(pts):
    """As measured (C-circle-arc 03): up and to the right of the arc's center, 2.088 radii out."""
    (ax, ay), r = arc_of(pts)
    return ((ax + 0.6 * r) * 1000, (ay + 2.0 * r) * 1000, 0.1)


def add_radius(source_bytes, anchor_mm=None, value=None):
    """Return new archive bytes with a driving radius D2 on the arc of the circle and arc sketch, next to the
    circle's diameter D1 (add_first_diameter / edit_diameter, or SOLIDWORKS' save of them).  The arc keeps its
    size: value, when given (m), must be its radius."""
    from .native_body_position import LIGHTWEIGHT  # noqa: F401
    from .native_counterbore_pmi import caption_string
    from .native_loose_d1_create import _label
    from .native_patterned_pmi import _database, _dimension, read_hash_rows
    from uuid import NAMESPACE_URL, uuid5
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    d1 = _circle_dim_roster(streams)
    label = _label(streams[HISTORY])
    pts = _points(streams[HISTORY])
    (ax, ay), r = arc_of(pts)
    need(value is None or abs(value - r) < 1e-12, "the radius must equal the arc's (resizing is not measured)")
    if anchor_mm is None:
        anchor_mm = default_radius_anchor_mm(pts)
    anchor = tuple(v / 1000.0 for v in anchor_mm[:2]) + ((anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0,)
    need(all(abs(v) < 5 for v in anchor), "annotation position out of range")
    ux, uy = anchor[0] - ax, anchor[1] - ay
    dist = hypot(ux, uy)
    need(dist > r + 1e-9, "the radius callout must be outside the arc's circle (as measured)")
    d1_value = unpack_from("<d", streams[HISTORY], d1)[0]
    (cx, cy), cr = circle_of(pts)
    d1_unit = unpack_from("<2d", streams[HISTORY], d1 + _C_UNITS[0])
    d1_beyond = unpack_from("<d", streams[HISTORY], d1 + _C_BEYOND)[0]
    # The capture's hunks inside D1's callout triple (its D1 scalar at 7968, triple +648..+672) are SOLIDWORKS'
    # re-placement of that callout; they are left out and the callout is placed below, as SOLIDWORKS places it.
    hunks = [h for h in _radius_resource()[HISTORY] if not 7968 + _C_TRIPLE <= h[0] < 7968 + _C_TRIPLE + 24]
    need(len(hunks) == len(_radius_resource()[HISTORY]) - 2, "the bundled radius records changed")
    rf = bytearray(_transplant(streams[HISTORY], hunks))
    scalars = sorted(read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000), key=lambda s: s.offset)
    need([s.object_id for s in scalars] == [27, 28] and scalars[0].offset == d1 and scalars[0].value == d1_value
         and scalars[1].offset - d1 == 158, "the measured radius record did not fit this source")
    sc = scalars[1].offset
    for off in _R_COPIES:
        pack_into("<d", rf, sc + off, r)
    pack_into("<3d", rf, sc + _R_TRIPLE, *anchor)
    for off in _R_CENTERS:
        pack_into("<2d", rf, sc + off, ax, ay)
    # the arc's ends and its center's distance from the origin come with the measured records (captured on the arc at
    # _C_MEASURED): set them to this arc's (sw-dims-03 R-arc-resize 03: ends +3234 / +3258, distance +2762)
    (_, (msx, msy), (mex, mey)) = _C_MEASURED[6:9]
    _write(rf, sc + _R_ENDS[0], (mex, mey), pts[8])
    _write(rf, sc + _R_ENDS[1], (msx, msy), pts[7])
    _write(rf, sc + _R_CENTER_NORM, (hypot(*_C_MEASURED[6]),), (hypot(ax, ay),))
    for off in _R_UNITS:
        pack_into("<2d", rf, sc + off, ux / dist, uy / dist)
    pack_into("<d", rf, sc + _R_RATIO, dist / r)
    pack_into("<d", rf, sc + _R_BEYOND, dist - r)
    # D1's display fields, now 143 bytes further on: as in the source, and its callout re-placed as SOLIDWORKS does
    old = streams[HISTORY]
    for off in (1002, 1260, 1324, 1340) + _C_UNITS + (_C_RATIO, _C_BEYOND):
        n = 16 if off in _C_UNITS else 8
        rf[d1 + off + _D1_DISPLAY_SHIFT:d1 + off + _D1_DISPLAY_SHIFT + n] = old[d1 + off:d1 + off + n]
    reach = cr + d1_beyond
    pack_into("<3d", rf, d1 + _C_TRIPLE + _D1_DISPLAY_SHIFT, cx + d1_unit[0] * reach, cy + d1_unit[1] * reach, 0.0)
    rf = bytes(rf)
    need(_same_points(_points(rf), pts), "new radius disagrees with the sketch")
    delta = _radius_resource()
    cfg = bytearray(_transplant(streams[CONFIG], delta[CONFIG]))
    for off in _R_CFG_SHOWN:
        pack_into("<d", cfg, off, int(_shown(r) * 100) * 0.01)
    pack_into("<d", cfg, _R_CFG_D1, int(_shown(d1_value) * 100) * 0.01)
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D2">R([.0-9]+)</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    # SOLIDWORKS writes the radius without trailing zeros (R0.2 for 0.20 in)
    text = format(_shown(r), "f")
    text = text.rstrip("0").rstrip(".") if "." in text else text
    key = key[:m[0].start(1)] + text.encode() + key[m[0].end(1):]
    rows = read_hash_rows(streams[PMI])
    need(len(rows) == 1, "unexpected semantic rows for D1")
    leaf = _leaf(streams)
    name = ("D2@" + label).encode()
    row = _dimension(name, b"Radial", r, b"R<DIM>", 0, 11)
    local = caption_string(b"<objID=11>")
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    qualified = ("<objID=11><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    pkey = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=11" % (leaf, name.decode()))).encode("ascii")
    # The display list is the source's: the capture's display changes are SOLIDWORKS' own (its line-font table order,
    # the view orientation, a counter), with no entry for the radius.
    new = {HISTORY: rf, CONFIG: bytes(cfg), KEYWORDS: key,
           PMI: _database((rows[0], (pkey, row.replace(local, caption_string(qualified)))))}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


# --------------------------------------------------------------------------- the radius's value changed (arc resized)
# Measured in runs\sw-dims-03 R-arc-resize 03 -> 04 -> 05 (R 5 -> 6 -> 4 mm) and 06 (then D1 18 -> 14): the arc keeps
# its center and its ends move along their radii.  Offsets from D2's scalar: value +0, +2528, +2786 (the copies at
# +2828 and +2844 keep the radius it was added at); the arc's ends again at +3234 (end) and +3258 (start).  The callout
# fields stay (SOLIDWORKS places the text at the same distance beyond the new rim).  Display list: the ends' two copies
# (24 apart) and the boxes, as for the circle.
_R_EDIT_COPIES = (0, 2528, 2786)


def _first_radius(streams):
    """The scalar offset of the arc's radius when it is the sketch's one dimension (add_first_radius, or SOLIDWORKS'
    save of it), else None."""
    rf = streams.get(HISTORY, b"")
    if not (PMI in streams and rf.count(b"sgArcHandle") == 1 and rf.count(b"sgCircleDim") == 1
            and rf.count(b"moAngleParameter_c") == 0):
        return None
    scalars = read_scalars(rf, read_names(rf), sw_version=17000)
    if not (len(scalars) == 1 and scalars[0].object_id == 27 and rf[scalars[0].offset + _KIND_AT] == _RADIUS_KIND):
        return None
    need(unpack_from("<I", rf, scalars[0].offset + 35)[0] != 0x10002, "the radius is driven")
    need(len(_points(rf)) == 9, "expected the measured nine sketch points (three lines, circle, arc)")
    return scalars[0].offset


def _first_radius_then_diameter(streams):
    """D1's scalar offset when the file carries the arc's radius D1 and, after it, the circle's diameter D2
    (add_diameter_after_radius, or SOLIDWORKS' save of it: runs\\sw-dims-02 CR-both), else None."""
    rf = streams.get(HISTORY, b"")
    if not (PMI in streams and rf.count(b"sgArcHandle") == 1 and rf.count(b"sgCircleDim") == 1
            and rf.count(b"moAngleParameter_c") == 0):
        return None
    scalars = sorted(read_scalars(rf, read_names(rf), sw_version=17000), key=lambda s: s.offset)
    if not ([s.object_id for s in scalars] == [27, 28] and scalars[1].offset - scalars[0].offset == 158
            and [rf[s.offset + _KIND_AT] for s in scalars] == [_RADIUS_KIND, _DIAMETER_KIND]):
        return None
    need(not any(unpack_from("<I", rf, s.offset + 35)[0] == 0x10002 for s in scalars), "a driven dimension is present")
    need(len(_points(rf)) == 9, "expected the measured nine sketch points (three lines, circle, arc)")
    return scalars[0].offset


def radius_first_values(source_bytes):
    """{"D1": radius} or {"D1": radius, "D2": diameter} (m) of a file whose first dimension is the arc's radius
    (add_first_radius, add_diameter_after_radius, edit_radius or SOLIDWORKS' saves of them), else None."""
    try:
        streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](source_bytes).streams.items()}
        sc = _first_radius(streams)
        if sc is None:
            sc = _readded_radius(streams)
        if sc is not None:
            return {"D1": unpack_from("<d", streams[HISTORY], sc)[0]}
        sc = _first_radius_then_diameter(streams)
    except (Refused, ValueError, KeyError):
        return None
    if sc is None:
        return None
    return {"D1": unpack_from("<d", streams[HISTORY], sc)[0], "D2": unpack_from("<d", streams[HISTORY], sc + 158)[0]}


def radius_first_value(source_bytes):
    """The stored radius (m) of a file whose one dimension is the arc's radius D1 (add_first_radius / edit_radius or
    SOLIDWORKS' saves of them), else None."""
    try:
        streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](source_bytes).streams.items()}
        sc = _first_radius(streams)
    except (Refused, ValueError, KeyError):
        return None
    return None if sc is None else unpack_from("<d", streams[HISTORY], sc)[0]


# Measured in runs\sw-dims-02 R-arc-first 01 -> 02 (R 5 -> 6 mm, the radius as D1): as for D2 below, with the value
# copies at +0, +984, +1242 and the arc's ends at +1712 / +1736.
_RF_EDIT_COPIES = (0, 984, 1242)


def edit_radius(source_bytes, radius_mm):
    """Return new archive bytes of a file carrying the circle's diameter D1 and the arc's radius D2 (add_radius, or
    SOLIDWORKS' save of it), or the arc's radius alone as D1 (add_first_radius), with the radius set to radius_mm:
    the arc resized about its center, its ends moved along their radii; the lines and the circle stay."""
    from .native_body_position import LIGHTWEIGHT
    from .native_counterbore_pmi import caption_offset
    from .native_loose_d1_create import _label
    from .native_patterned_pmi import read_hash_rows
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    sc = _first_radius(streams)
    if sc is not None:
        name, copies, ends, object_id, n_rows = "D1", _RF_EDIT_COPIES, _RF_ENDS, 10, 1
    elif _readded_radius(streams) is not None:
        # re-added after its delete (runs\\sw-dims-02 R-arc-first 04 -> 05): the first radius's fields 15 bytes nearer
        sc = _readded_radius(streams)
        name, copies, ends, object_id, n_rows = "D1", _RA_COPIES[:3], _RA_ENDS, 11, 1
    elif _first_radius_then_diameter(streams) is not None:
        # the diameter D2 after it: D1's display fields 143 bytes further on (runs\\sw-dims-02 CR-both 02 -> 03)
        sc, shift = _first_radius_then_diameter(streams), _D1_DISPLAY_SHIFT
        name, object_id, n_rows = "D1", 10, 2
        copies = (0,) + tuple(o + shift for o in _RF_EDIT_COPIES[1:])
        ends = tuple(o + shift for o in _RF_ENDS)
    else:
        _, sc = _circle_dims(streams)
        need(sc is not None, "no radius on the arc to change")
        name, copies, ends, object_id, n_rows = "D2", _R_EDIT_COPIES, _R_ENDS, 11, 2
    rf = bytearray(streams[HISTORY])
    label = _label(bytes(rf))
    pts = _points(bytes(rf))
    (ax, ay), r = arc_of(pts)
    _, cr = circle_of(pts)
    new_r = radius_mm / 1000.0
    need(1e-6 < new_r < 5, "radius out of range")
    was = unpack_from("<d", rf, sc)[0]
    need(abs(was - r) < 1e-12, "the stored radius does not match the arc")
    k = new_r / r
    start, end = pts[7], pts[8]
    new_start = (ax + (start[0] - ax) * k, ay + (start[1] - ay) * k)
    new_end = (ax + (end[0] - ax) * k, ay + (end[1] - ay) * k)
    start_at = bytes(rf).find(b"moProfileFeature_c")
    fields = [m.start(1) for m in re.finditer(rb"\x00\x1e\x00(.{16})[\x00-\x05]\x00", bytes(rf), re.S)
              if m.start() > start_at and all(abs(v) < 5 for v in unpack_from("<2d", rf, m.start(1)))]
    need(len(fields) == 9, "sketch point records not found")
    _write(rf, fields[7], start, new_start)
    _write(rf, fields[8], end, new_end)
    _write(rf, sc + ends[0], end, new_end)
    _write(rf, sc + ends[1], start, new_start)
    for off in copies:
        _write(rf, sc + off, (was,), (new_r,))
    rf = bytes(rf)
    new_pts = list(pts)
    new_pts[7], new_pts[8] = new_start, new_end
    need(_same_points(_points(rf), new_pts), "edited arc did not read back")
    display = bytearray(streams[_DISPLAY])
    for old, new in ((start, new_start), (end, new_end)):
        hits = [m.start() for m in re.finditer(re.escape(pack("<2d", *old)), display)]
        need(len(hits) == 1, "arc end display copy not found")
        _write(display, hits[0], old, new)
    light = streams[LIGHTWEIGHT][4:84]
    box = unpack_from("<10d", light)
    ccw = _circle_ccw(streams[LIGHTWEIGHT], pts, cr)
    old_ext, new_ext = _circle_extent(pts, cr, ccw), _circle_extent(new_pts, cr, ccw)
    config_name = "Default".encode("utf-16le") + b"\x00\x00\x00\x00"
    for pos in [8] + [m.end() for m in re.finditer(re.escape(config_name), display)]:
        if pos + 80 <= len(display) and all(abs(a - b) < 2e-13 for a, b in zip(unpack_from("<10d", display, pos), box)):
            display[pos:pos + 80] = light
    owners = {n.value: n for n in read_names(rf) if n.object_id is not None}
    changes = _geometry_caches(streams, bytearray(rf), owners, display, old_ext, new_ext)
    key = streams[KEYWORDS]
    m = list(re.finditer(rb'<Dimension Name="' + name.encode() + rb'">R([.0-9]+)</Dimension>', key))
    need(len(m) == 1, "feature index entry for the radius not found")
    key = key[:m[0].start(1)] + _radius_text(new_r)[1:].encode() + key[m[0].end(1):]   # R0.24, R0.16: no trailing 0
    db = bytearray(streams[PMI])
    rows = read_hash_rows(streams[PMI])
    caption = (name + "@" + label).encode()
    row = next((r for _, r in rows if caption_string_in(r, caption)), None)
    need(len(rows) == n_rows and row is not None and bytes(db).count(row) == 1, "semantic row for the radius not found")
    pos = caption_offset(row, caption, b"R<DIM>", b"Radial", object_id=object_id)
    pack_into(">d", db, bytes(db).index(row) + pos, new_r)
    cfg = bytearray(streams[CONFIG])
    shown = int(_shown(was) * 100) * 0.01
    if all(unpack_from("<d", cfg, off)[0] == shown for off in _R_CFG_SHOWN):
        for off in _R_CFG_SHOWN:
            pack_into("<d", cfg, off, int(_shown(new_r) * 100) * 0.01)
    changes.update({KEYWORDS: key, PMI: bytes(db), CONFIG: bytes(cfg)})
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, changes, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == changes[HISTORY] and check[PMI] == changes[PMI], "output re-read failed")
    return out


def center_point_values(source_bytes):
    """{"D1": (kind, value m)} of a circle and arc sketch whose only dimension is the horizontal or vertical distance
    from its first point to the circle's center (add_point_dim hor-center / vert-center, or SOLIDWORKS' saves of it,
    runs\\sw-dims-05 P-hor-center / P-vert-center); None for any other file."""
    streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](source_bytes).streams.items()}
    rf = streams.get(HISTORY, b"")
    if PMI not in streams or rf.count(b"sgArcHandle") != 1 or b"sgCircleDim" in rf or b"moAngleParameter_c" in rf:
        return None
    try:
        if len(_points(rf)) != 9:
            return None
    except Refused:
        return None
    scalars = read_scalars(rf, read_names(rf), sw_version=17000)
    if len(scalars) != 1 or scalars[0].object_id != 27:
        return None
    sc = scalars[0].offset
    if [unpack_from("<HH", rf, sc + o) for o in _OPERANDS] != [(0x80a7, 0), (0x80a7, 4)]:
        return None
    hor, vert = b"sgPntPntHorDist" in rf, b"sgPntPntVertDist" in rf
    if hor == vert:
        return None
    return {"D1": ("hor-center" if hor else "vert-center", scalars[0].value)}


def circle_values(source_bytes):
    """{"D1": diameter, "D2": radius} (m) of a file carrying the circle's diameter and, after it, the arc's radius
    (add_first_diameter / edit_diameter / add_radius or SOLIDWORKS' saves of them); None for any other file."""
    streams = {k: v.expanded for k, v in codecs()[0]["parse_archive"](source_bytes).streams.items()}
    rf = streams.get(HISTORY, b"")
    if not (PMI in streams and b"sgCircleDim" in rf and rf.count(b"sgArcHandle") == 1 and b"moAngleParameter_c" not in rf):
        return None
    try:
        n_points = len(_points(rf))
        if n_points not in (6, 9):          # 6: three lines and a circle, no arc (runs\\sw-dims-02 C-circle-only)
            return None
    except Refused:
        return None
    scalars = sorted(read_scalars(rf, read_names(rf), sw_version=17000), key=lambda s: s.offset)
    readd = _diameter_readd_records(streams)
    if readd is not None and readd[2] is not None:     # the diameter re-added next to the radius (C-circle-arc 05)
        return {"D1": readd[2].value, "D2": readd[1].value}
    if any(unpack_from("<I", rf, s.offset + 35)[0] == 0x10002 for s in scalars):
        return None
    kinds = [rf[s.offset + _KIND_AT] for s in scalars]
    if [s.object_id for s in scalars] == [27] and kinds == [_DIAMETER_KIND]:
        return {"D1": scalars[0].value}
    if (n_points == 9 and [s.object_id for s in scalars] == [27, 28] and scalars[1].offset - scalars[0].offset == 158
            and kinds == [_DIAMETER_KIND, _RADIUS_KIND]):
        return {"D1": scalars[0].value, "D2": scalars[1].value}
    return None
