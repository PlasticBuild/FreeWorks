# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add the FIRST driving horizontal dimension (D1) to a native SOLIDWORKS 2024 three-line loose sketch.

Production port of Craft Anything's guarded prototype (outputs/craft-sketch-d1-annotation-01/tool/d1_create.py).
No donor .SLDPRT is read at run time: the measured "undimensioned -> D1 added" records come from the bundled,
digest-guarded resource native_trial/loose-d1-add-2024-clean.bin (built once by tools/make_loose_d1_add.py).

Every source-dependent field is written from the source's own sketch: D1 value (three copies), line start/end copies,
annotation placement (relative encoding: side sign +932, fraction +948, normal offset +956; absolute cache +631),
Config-0 and KeyWords display text, model-header log, display lists (re-fitted with the existing geometry writer)
and a new semantic (PMI) row.  Anything outside the measured layout is refused and nothing is written.

Save As uses it when the FreeWorks option NativeD1Create is on: DEFAULT ON from 0.5.0, after every first-add,
re-add and second re-add case passed SOLIDWORKS cold-open/edit/save/reopen (runs sw-craft-d1-01, sw-nodonor-01,
sw-nodonor-02).  Setting NativeD1Create to false restores the earlier behaviour (no D1 is added to a native file).
"""
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from struct import pack, pack_into, unpack, unpack_from
from zipfile import ZipFile
from zlib import crc32

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, codecs, require
from .native_counterbore_pmi import PMI
from .native_cylinder_2024_records import _length_format
from .native_fresh_loose_polyline import _semantic
from .native_loose_polyline import _DISPLAY, _EMPTY, _drivers, _geometry_records
from .native_obround_thumbnails import omit_stale_thumbnails
from .native_counterbore_pmi import caption_string
from .native_patterned_pmi import _database, _dimension, read_hash_rows
from .sldtree.archive import read_classes, read_names, read_scalars
from uuid import NAMESPACE_URL, uuid5

_TRIAL = Path(__file__).resolve().with_name("native_trial")
RESOURCES = {  # name -> (file, sha256); built by tools/make_loose_d1_add.py from measured native transitions
    "add": ("loose-d1-add-2024-clean.bin", "d7a57ae98ba6a368ddf1b31d37d42774f35da4562cd614c1d66a2771720574e7"),
    "readd": ("loose-d1-readd-2024.bin", "dc04ba6f9ecc4c4930f760136fe5cf7da0599d46fac20b8eab320988211f4bad"),
    "readd2": ("loose-d1-readd2-2024.bin", "cb7420a7d7ce5ee27891b05aadea44b9861b106412f03f6da2bc08823bfe08b5"),
}
READD = {1: "readd", 2: "readd2"}   # retired D1 records in the source -> measured re-add transition
OPTION = "NativeD1Create"

# scalar-relative offsets inside the measured horizontal D1 record (Config-0-ResolvedFeatures)
_COPIES = (0, 1198, 1222)                 # driving value and its two cached copies
_ENDS = (980, 1004, 1028, 1052)            # start, start, end, end (x, y, z)
_FLAG = 1174                               # 0x27 in every generated part that opened natively (0x67 in API adds)
_TRIPLE, _SIGN, _FRAC, _OFFS = 631, 932, 948, 956
_SECOND_COPIES = (1286, 1302)             # extra value caches SOLIDWORKS writes only on the second re-add (ID 29)
_CFG_INCHES = 3990                         # Config-0 displayed value (document units)


class Refused(ValueError):
    """The source is outside the measured layout; nothing was written."""


def need(condition, reason):
    if not condition:
        raise Refused(reason)


def enabled():
    try:
        from . import params
        return params().GetBool(OPTION, True)
    except Exception:
        return True


# --------------------------------------------------------------------------- bundled records
_CACHE = {}


def _resource(kind="add"):
    if kind not in _CACHE:
        name, digest = RESOURCES[kind]
        data = (_TRIAL / name).read_bytes()
        require(sha256(data).hexdigest() == digest, "The bundled D1 records changed")
        with ZipFile(BytesIO(data)) as z:
            delta = {n[6:-5]: [(s, o, bytes.fromhex(new), bytes.fromhex(ctx), bytes.fromhex(old))
                               for s, o, new, ctx, old in json.loads(z.read(n))]
                     for n in z.namelist() if n.startswith("delta/")}
            stage = {n[6:]: z.read(n) for n in z.namelist() if n.startswith("stage/")}
        _CACHE[kind] = delta, stage
    return _CACHE[kind]


def _transplant(src, hunks):
    """Apply the measured hunks by content anchors (same offset first, else a unique 16-byte left context)."""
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
        need(at is not None and at >= pos, "a measured D1 record does not fit this source")
        out += src[pos:at]
        if olen == 1 and len(new) == 1 and src[at] != new[0] and src[at] != old[0]:
            new = bytes([(src[at] + new[0] - old[0]) & 255])      # counter in another session state: same increment
        out += new
        pos = at + olen
    return bytes(out + src[pos:])


# --------------------------------------------------------------------------- source reading
def _label(rf):
    m = re.search(rb"moProfileFeature_c\x04\x80\xff\xfe\xff([\x01-\x40])", rf)
    need(m is not None, "profile feature record not found")
    return rf[m.end():m.end() + 2 * m.group(1)[0]].decode("utf-16-le")


def _points(rf):
    start = rf.find(b"moProfileFeature_c")
    pts = []
    for m in re.finditer(rb"\x00\x1e\x00(.{16})[\x00-\x05]\x00", rf, re.S):
        if m.start() > start:
            x, y = unpack("<dd", m.group(1))
            if abs(x) < 5 and abs(y) < 5:
                pts.append((x, y))
    return pts


def _leaf(streams):
    m = re.search(rb'swPath="([^"]*)"', streams["swXmlContents/Features"])
    need(m is not None, "document path not found in the feature index")
    return m.group(1).decode("utf-8").replace("/", "\\").split("\\")[-1]


def _scalar(rf):
    hits = [m.start() + 30 for m in re.finditer(rb"\xff\xfe\xff\x02D\x001\x00", rf)]
    need(len(hits) == 1, "expected exactly one D1 parameter")
    return hits[0]


def check_source(streams):
    """Return (label, points) when the source is a never-dimensioned measured three-line loose sketch."""
    rf = streams.get(HISTORY)
    need(rf is not None and PMI not in streams, "source already carries a semantic dimension table")
    need(sha256(streams[PARTITION]).hexdigest() == _EMPTY, "source is not a zero-body part")
    need(not any(c in rf for c in (b"sgPntPntHorDist", b"sgPntPntVertDist", b"moLengthParameter_c", b"moSkDimHandleValG2_c")),
         "source already contains dimension records (active or deleted)")
    need(rf.count(b"sgLineHandle") == 1 and rf.count(b"moProfileFeature_c") == 1, "unsupported sketch record roster")
    pts = _points(rf)
    need(len(pts) == 4, "expected exactly four sketch points")
    (x0, y0), (x1, y1) = pts[0], pts[1]
    need(abs(y1 - y0) < 1e-12 and x1 > x0, "first segment must be horizontal and drawn left to right")
    need(all(abs(a[0] - b[0]) + abs(a[1] - b[1]) > 1e-9 for a, b in zip(pts, pts[1:])), "zero-length segment")
    unit, places = _length_format(streams[CONFIG], read_classes(streams[CONFIG]))
    need((unit, places) == (0.0254, 2), "document display units differ from the measured inch/2-place layout")
    return _label(rf), pts


# --------------------------------------------------------------------------- model-header log
_ROW = re.compile(rb"\x0a\x80([\x00\x01])\x00\x00\x00\x00\x00(....)\xff\xfe\xff([\x07\x08])((?:[A-Za-z]\x00){7,8})", re.S)


def _row(kind, time):
    name = ("Created" if kind == 0 else "Modified").encode("utf-16-le")
    return b"\x0a\x80" + pack("<H", kind) + bytes(4) + pack("<I", time) + b"\xff\xfe\xff" + bytes([len(name) // 2]) + name


def _log(header, label):
    """Measured in three add and two re-add transitions: one later Modified row (newest two kept), document save
    stamp (new time = stamp + 1), next object id, and (only in the measured class-map state) the document path class slot."""
    wide = b"\xff\xfe\xff" + bytes([len(label)]) + label.encode("utf-16-le")
    at = header.find(b"\x1a\x00\x00\x00" + wide)
    need(at >= 0, "model header: sketch label record not found")
    start = header.rfind(b"\x08\x80", 0, at)
    count = unpack_from("<H", header, start + 2)[0]
    rows, pos = [], start + 4
    for _ in range(count):
        m = _ROW.match(header, pos)
        need(m is not None, "model header: unexpected log row")
        rows.append((m.group(1)[0], unpack("<I", m.group(2))[0]))
        pos = m.end()
    need(pos == at, "model header: log block does not end at the label record")
    last = max(t for _, t in rows)
    after = bytearray(header[at:])
    stamps = list(re.finditer(rb"\xff\xfe\xff\x00\x00\x08(....)\x01\x00\x00", bytes(after), re.S))
    need(len(stamps) == 1, "model header: document save stamp not found exactly once")
    stamp = unpack("<I", stamps[0].group(1))[0]
    need(last <= stamp < last + 86400 * 366, "model header: document save stamp older than the sketch log")
    new = stamp + 1
    kept = [r for r in rows if r[0] == 0] + [r for r in rows if r[0] == 1][-1:]
    block = b"\x08\x80" + pack("<H", len(kept) + 1) + b"".join(_row(*r) for r in kept) + _row(1, new)
    pack_into("<I", after, stamps[0].start(1), new)
    p = 4 + len(wide)
    nid = unpack_from("<I", after, p + 4)[0]
    need(1 <= nid < 1000, "model header: next object id out of range")
    pack_into("<I", after, p + 4, nid + 1)
    m = re.search(rb"S\x00L\x00D\x00P\x00R\x00T\x00([\x00-\xff])\x80\xff\xfe\xff", bytes(after))
    need(m is not None, "model header: document path class slot not found")
    if m.group(1)[0] == 0x44:
        after[m.start(1)] += 1
    return header[:start] + block + bytes(after)


# --------------------------------------------------------------------------- PMI member insertion
def _insert_pmi(archive, payload, codec):
    data = archive.data
    rotation = data[7] & 7
    name = bytes(((b << rotation) | (b >> (8 - rotation))) & 255 for b in PMI.encode("ascii"))
    template = archive.streams[CONFIG]
    need(archive.central_entries_end <= archive.footer and len(archive.streams) < codec["MAX_STREAMS"],
         "unsupported archive footer or directory size")
    need(unpack_from("<3H", data, template.local + 4) == (20, 6, 8), "unexpected native local entry fields")
    need(unpack_from("<4H", data, template.central + 4) == (0, 20, 6, 8), "unexpected native directory entry fields")
    stamp = unpack_from("<I", data, template.local + 10)[0]
    packed = codec["_deflate"](payload, 9, 8)
    fields = stamp, crc32(payload), len(packed), len(payload), len(name)
    local = data[template.local:template.local + 4] + pack("<3H4I2H", 20, 6, 8, *fields, 0) + name + packed
    insertion = next((e.central for k, e in archive.streams.items() if k > PMI), archive.central_entries_end)
    record = (data[template.central:template.central + 4]
              + pack("<4H4I5H2I", 0, 20, 6, 8, *fields, 0, 0, 0, 0, 0, archive.central - codec["OFFSET_BIAS"]) + name)
    central = archive.central + len(local)
    size = archive.footer - archive.central + len(record)
    footer = bytearray(data[archive.footer:])
    count = len(archive.streams) + 1
    pack_into("<HHII", footer, 8, count, count, size, central - codec["OFFSET_BIAS"])
    out = data[:archive.central] + local + data[archive.central:insertion] + record + data[insertion:archive.footer] + footer
    checked = codec["parse_archive"](out)
    need(checked.streams.keys() == archive.streams.keys() | {PMI} and checked.streams[PMI].expanded == payload,
         "semantic table insertion failed")
    for key, entry in archive.streams.items():
        added = checked.streams[key]
        need(entry.expanded == added.expanded and data[entry.local:entry.end] == checked.data[added.local:added.end],
             "semantic table insertion changed another member")
    return checked


# --------------------------------------------------------------------------- writer
def default_anchor_mm(points):
    """Callout centred above the line, 10 mm off it (z 0.1 mm as in every measured file)."""
    (x0, y0), (x1, _) = points[0], points[1]
    return ((x0 + x1) / 2 * 1000, y0 * 1000 + 10.0, 0.1)


def _write_driver(rf, sc, length, pts, anchor_mm, copies=_COPIES):
    (x0, y0) = pts[0]
    ax, ay = anchor_mm[0] / 1000.0, anchor_mm[1] / 1000.0
    az = (anchor_mm[2] if len(anchor_mm) > 2 else 0.1) / 1000.0
    need(all(abs(v) < 5 for v in (ax, ay, az)), "annotation position out of range")
    for off in copies:
        pack_into("<d", rf, sc + off, length)
    for off, p in zip(_ENDS, (pts[0], pts[0], pts[1], pts[1])):
        pack_into("<3d", rf, sc + off, p[0], p[1], 0.0)
    pack_into("<3d", rf, sc + _TRIPLE, ax, ay, az)
    pack_into("<d", rf, sc + _SIGN, 1.0 if ay >= y0 else -1.0)
    pack_into("<d", rf, sc + _FRAC, (ax - x0) / length)
    pack_into("<d", rf, sc + _OFFS, abs(ay - y0))


def _validate(rf, label, length, pts):
    try:
        _, _, value, _, read_pts = _drivers(rf, sketch_name=label)
    except ValueError as e:
        raise Refused("new dimension records failed structural validation: %s" % e)
    need(abs(value - length) < 1e-12 and abs(read_pts[1][0] - read_pts[0][0] - length) < 1e-12
         and [tuple(p) for p in read_pts] == [tuple(p) for p in pts], "new dimension disagrees with the sketch")


def _shown(length):
    return (Decimal(str(length)) / Decimal("0.0254")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _texts(streams, delta, length, keep_shown=False):
    shown = _shown(length)
    cfg = bytearray(_transplant(streams[CONFIG], delta[CONFIG]))
    old = unpack_from("<d", cfg, _CFG_INCHES)[0]
    # A re-add keeps the stored display double when it already rounds to the shown value (as SOLIDWORKS does).
    if not (keep_shown and Decimal(repr(old)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) == shown):
        pack_into("<d", cfg, _CFG_INCHES, float(shown))
    key = _transplant(streams[KEYWORDS], delta[KEYWORDS])
    m = list(re.finditer(rb'<Dimension Name="D1">([.0-9]+)</Dimension>', key))
    need(len(m) == 1, "keyword dimension entry not created")
    return {CONFIG: bytes(cfg), KEYWORDS: key[:m[0].start(1)] + format(shown, "f").encode() + key[m[0].end(1):]}


def add_first_d1(source_bytes, anchor_mm=None, *, creation_flag=0x27):
    """Return new archive bytes with one driving horizontal D1 on the first line (its current length)."""
    need(creation_flag in (0x27, 0x67), "unknown creation flag")
    delta, stage = _resource()
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts = check_source(streams)
    (x0, y0), (x1, _) = pts[0], pts[1]
    length = x1 - x0
    if anchor_mm is None:
        anchor_mm = default_anchor_mm(pts)
    new = {}
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    sc = _scalar(bytes(rf))
    _write_driver(rf, sc, length, pts, anchor_mm)
    rf[sc + _FLAG] = creation_flag
    rf = bytes(rf)
    _validate(rf, label, length, pts)
    new[HISTORY] = rf
    new.update(_texts(streams, delta, length))
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)

    donor_label = _label(stage[HISTORY])
    staged = {**stage, "Header2": stage[HEADER]}
    edits, _ = _geometry_records(staged, points_mm=tuple((p[0] * 1000, p[1] * 1000) for p in pts),
                                 dimension_mm=length * 1000, sketch_name=donor_label)
    new[_DISPLAY] = edits[_DISPLAY]

    core = codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True))
    loaded = _insert_pmi(core, _semantic(_leaf(streams), label, length), codec)
    out = omit_stale_thumbnails(codec, loaded)
    # never hand back something this module would not accept as its own output
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(PMI in check and check[HISTORY] == new[HISTORY], "output re-read failed")
    return out


def add_first_d1_file(source, target, anchor_mm=None):
    """File wrapper: refuses to overwrite and writes nothing on refusal."""
    target = Path(target)
    need(not target.exists(), "refusing to overwrite " + str(target))
    data = add_first_d1(Path(source).read_bytes(), anchor_mm)
    with target.open("xb") as f:
        f.write(data)
    return sha256(data).hexdigest()


# --------------------------------------------------------------------------- re-add after a native delete
RETIRED = 0x10002


def check_deleted(streams):
    """Return (label, points, retired) for a measured state 'D1 deleted once (ID 27) or twice (IDs 27 and 28),
    nothing driving the sketch'."""
    rf = streams.get(HISTORY)
    need(rf is not None and PMI in streams, "the sketch was never dimensioned")
    need(sha256(streams[PARTITION]).hexdigest() == _EMPTY, "source is not a zero-body part")
    need(rf.count(b"sgLineHandle") == 1 and rf.count(b"moProfileFeature_c") == 1, "unsupported sketch record roster")
    scalars = read_scalars(rf, read_names(rf), sw_version=17000)
    retired = len(scalars)
    need(retired in READD and [s.object_id for s in scalars] == list(range(27, 27 + retired))
         and all(unpack_from("<I", rf, s.offset + 35)[0] == RETIRED for s in scalars),
         "source is not a measured deleted-D1 state (ID 27, or IDs 27 and 28, all inactive)")
    rows = read_hash_rows(streams[PMI])
    need(len(rows) == 1 and b"<objID=%d>" % (9 + retired) in rows[0][1], "unexpected semantic rows for a deleted D1")
    pts = _points(rf)
    need(len(pts) == 4, "expected exactly four sketch points")
    (x0, y0), (x1, y1) = pts[0], pts[1]
    need(abs(y1 - y0) < 1e-12 and x1 > x0, "first segment must be horizontal and drawn left to right")
    unit, places = _length_format(streams[CONFIG], read_classes(streams[CONFIG]))
    need((unit, places) == (0.0254, 2), "document display units differ from the measured inch/2-place layout")
    return _label(rf), pts, retired


def _readd_semantic(leaf, label, length, obj=11):
    """One row replacing the historical D1 row: same caption, next object (11, 12), new key (as SOLIDWORKS does)."""
    name = ("D1@" + label).encode()
    row = _dimension(name, b"Linear", length, b"<DIM>", 0, obj)
    local = caption_string(b"<objID=%d>" % obj)
    qualified = ("<objID=%d><config Name=Default,ID=0><component Name=" % obj + leaf + ">").encode()
    need(row.count(local) == 1, "ambiguous native sketch dimension owner")
    key = str(uuid5(NAMESPACE_URL, "FreeWorks/%s/%s/objID=%d" % (leaf, name.decode(), obj))).encode("ascii")
    return _database(((key, row.replace(local, caption_string(qualified))),))


def readd_d1(source_bytes, anchor_mm=None):
    """D1 was deleted (ID 27 inactive, or IDs 27 and 28 after a delete -> re-add -> delete): add a new driving
    horizontal D1 with the next ID (28 or 29) and PMI object (11 or 12)."""
    codec = codecs()[0]
    arc = codec["parse_archive"](source_bytes)
    streams = {k: v.expanded for k, v in arc.streams.items()}
    label, pts, retired = check_deleted(streams)
    delta, _ = _resource(READD[retired])
    new_id = 27 + retired
    length = pts[1][0] - pts[0][0]
    if anchor_mm is None:
        anchor_mm = default_anchor_mm(pts)
    rf = bytearray(_transplant(streams[HISTORY], delta[HISTORY]))
    drivers = {s.object_id: s for s in read_scalars(bytes(rf), read_names(bytes(rf)), sw_version=17000)}
    need(sorted(drivers) == list(range(27, new_id + 1)), "re-added dimension records not recognised")
    _write_driver(rf, drivers[new_id].offset, length, pts, anchor_mm,
                  _COPIES + (_SECOND_COPIES if new_id == 29 else ()))
    rf = bytes(rf)
    cut = drivers[new_id].offset - 40
    need(rf[:cut] == bytes(_transplant(streams[HISTORY], delta[HISTORY]))[:cut],
         "re-add changed records before the new dimension")
    _validate(rf, label, length, pts)
    new = {HISTORY: rf, **_texts(streams, delta, length, keep_shown=True)}
    new[HEADER] = new["Header2"] = _log(streams[HEADER], label)
    new[PMI] = _readd_semantic(_leaf(streams), label, length, 10 + retired)
    out = omit_stale_thumbnails(codec, codec["parse_archive"](codec["rewrite_archive"](arc, new, relocate=True)))
    check = {k: v.expanded for k, v in codec["parse_archive"](out).streams.items()}
    need(check[HISTORY] == rf and check[PMI] == new[PMI], "output re-read failed")
    return out


# --------------------------------------------------------------------------- Save As entry (guarded)
def needs_new_d1(original_bytes):
    """True when the option is on and the original native file has no live driving dimension."""
    if not enabled():
        return False
    rf = {k: v.expanded for k, v in codecs()[0]["parse_archive"](original_bytes).streams.items()}.get(HISTORY, b"")
    return not [s for s in read_scalars(rf, read_names(rf), sw_version=17000)
                if unpack_from("<I", rf, s.offset + 35)[0] != RETIRED]


def source_for_new_d1(original_bytes, anchor_mm=None):
    """Save As helper.  When the FreeCAD sketch has a driving horizontal D1 but the original native file has none
    live, return the original with D1 added (never dimensioned) or re-added (deleted ID 27).  Return None when the
    option is off or the original already has a live driver, so the caller keeps its existing behaviour."""
    if not needs_new_d1(original_bytes):
        return None
    if PMI not in {k for k in codecs()[0]["parse_archive"](original_bytes).streams}:
        return add_first_d1(original_bytes, anchor_mm)
    return readd_d1(original_bytes, anchor_mm)
