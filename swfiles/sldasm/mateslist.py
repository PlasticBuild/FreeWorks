# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mate definitions from Contents/Config-<n>-MatesList.

Per mate (in the order of the BC roster): a class token, the mate name
CString, then its entities. The parts we read:

* driving value: a "D1" name, a fixed header, then an f64 in SI units;
* limit mates: right after that value, 00, a moDimTolerance_c (declared or
  token), 03000000 00000000, then the upper and lower deviation f64;
* entity occurrence strings "Comp-1@Asm" / "Sub-1@Asm/Leaf-1@Sub", and datum
  strings "Front Plane@Comp-1@Asm";
* cached entity geometry in assembly coordinates (metres):
    plane    6 f64 (point, unit normal), 25 zero bytes, f64 1.0;
    cylinder 04 + 13 zero bytes, 7 f64 (point, unit axis, radius);
    line     moRefLineData_c, 6 f64 (two end points);
    point    FF FF FF FF, 3 f64, then 00 00 02 00 00 00 or 01 00 00 00 (a vertex or sketch point).
"""

import math
import struct
import zlib

from . import records as R

_TOL_TAIL = bytes.fromhex("0300000000000000")
_CYL_HEAD = b"\x04" + bytes(13)
_LINE = b"moRefLineData_c"
_SURF_KINDS = (
    ("moPlaneRef_w", "Plane"), ("moCylinderRef_w", "Cylinder"), ("moLineRef_w", "Line"),
    ("moTempAxisRef_w", "Line"), ("moPointRef_w", "Point"), ("moConeRef_w", "Cone"),
    ("moSphereRef_w", "Sphere"), ("moCircleRef_w", "Circle"),
)


def _unit(v):
    return abs(math.sqrt(sum(x * x for x in v)) - 1.0) < 1e-9


def _finite(v, lim=1e3):
    return all(math.isfinite(x) and abs(x) < lim for x in v)


def _planes(b, a, z):
    one = struct.pack("<d", 1.0)
    z25 = bytes(25)
    out = []
    for o in R.finds(b, z25 + one, a, z):
        p = o - 48
        if p < a:
            continue
        v = struct.unpack_from("<6d", b, p)
        if _finite(v) and _unit(v[3:]):
            out.append((p, "Plane", v[:3], v[3:], None))
    return out


def _cylinders(b, a, z):
    out = []
    for o in R.finds(b, _CYL_HEAD, a, z):
        p = o + 14
        if p + 56 > len(b):
            continue
        v = struct.unpack_from("<7d", b, p)
        if _finite(v) and _unit(v[3:6]) and 0 < v[6] < 100:
            out.append((p, "Cylinder", v[:3], v[3:6], v[6]))
    return out


def _lines(b, a, z):
    out = []
    for o in R.finds(b, _LINE, a, z):
        p = o + len(_LINE)
        if p + 48 > len(b):
            continue
        v = struct.unpack_from("<6d", b, p)
        if not _finite(v):
            continue
        d = [v[3 + i] - v[i] for i in range(3)]
        n = math.sqrt(sum(x * x for x in d))
        if n > 1e-12:
            out.append((p, "Line", v[:3], tuple(x / n for x in d), None))
    return out


_POINT_TAILS = (b"\x00\x00\x02\x00\x00\x00", b"\x01\x00\x00\x00")
_EDGE_HEAD = b"\xff\xff\xff\xff" + bytes(8)



def _edge_tail(t):
    """The 5 bytes after an edge cache: zeros and one 01 or 02 (00 01 00 00 00 or 00 00 00 02 00)."""
    return t[0] == 0 and sorted(set(t)) in ([0, 1], [0, 2]) and t.count(1) + t.count(2) == 1


def _edges(b, a, z):
    """Straight model edge caches (a side picked on an edge, moCompEdge_c): FF FF FF FF, 8 zero bytes, f64 length,
    3 f64 start point, 3 f64 unit direction (metres), then zeros with one 01 or 02. Seen where a side has no
    plane, cylinder or line cache (top linkage Coincident15/16). Returned as kind "Edge"; the reader takes one
    only when the side has nothing else, as a Line."""
    out = []
    for o in R.finds(b, _EDGE_HEAD, a, z):
        p = o + len(_EDGE_HEAD)
        if p + 56 + 5 > len(b) or not _edge_tail(b[p + 56:p + 61]):
            continue
        v = struct.unpack_from("<7d", b, p)
        if _finite(v, 100.0) and 0 < v[0] < 100 and _unit(v[4:7]):
            out.append((p + 8, "Edge", v[1:4], v[4:7], None))
    return out


def _points(b, a, z):
    """Point caches (a vertex, a sketch point): FF FF FF FF, 3 f64 (metres), then 00 00 02 00 00 00 or 01 00 00 00.

    The same run with an all-but-x zero point (-0.0078125, 0, 0) followed by zeros is a fixed header, not a point."""
    out = []
    for o in R.finds(b, b"\xff\xff\xff\xff", a, z):
        p = o + 4
        if p + 30 > len(b) or not any(b[p + 24:p + 24 + len(t)] == t for t in _POINT_TAILS):
            continue
        v = struct.unpack_from("<3d", b, p)
        if _finite(v, 10.0) and any(abs(x) > 1e-12 for x in v):
            out.append((p, "Point", v, (0.0, 0.0, 0.0), None))
    return out


_SKETCH_CHAIN = b"moSketchChain_c"


def path_blob(b, a, z):
    """(offset, packed length) of the Parasolid transmit a Path mate keeps of its path (a sketch chain: after
    moSketchChain_c, a zlib stream that unpacks to "PS..."), else None."""
    i = b.find(_SKETCH_CHAIN, a, z)
    if i < 0:
        return None
    j = i
    while True:
        j = b.find(b"\x78", j + 1, z)
        if j < 0 or j + 2 > z:
            return None
        if b[j + 1] not in (0x01, 0x5E, 0x9C, 0xDA):
            continue
        d = zlib.decompressobj()
        try:
            head = d.decompress(b[j:z], 2)
        except zlib.error:
            continue
        if head == b"PS":
            d = zlib.decompressobj()
            try:
                d.decompress(b[j:z])
            except zlib.error:
                return None
            return j, (z - j) - len(d.unused_data)


def path_transmit(b, blob):
    """The unpacked Parasolid transmit bytes for a path_blob() result."""
    off, n = blob
    return zlib.decompress(b[off:off + n])


def _dedupe(found, tol=1e-12):
    """Drop the repeated copy each cache stores right after the first."""
    out = []
    for g in sorted(found):
        if out and g[1] == out[-1][1] and all(abs(x - y) < tol for x, y in zip(g[2] + g[3], out[-1][2] + out[-1][3])) \
                and g[0] - out[-1][0] < 400:
            continue
        out.append(g)
    return out


class MateDef:
    __slots__ = ("name", "offset", "end", "value", "value_offset", "tolerance", "tolerance_offset",
                 "value2", "value2_offset", "occurrences", "geometry", "surface_kinds", "path_blob")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))


def _occurrence(text):
    # "RtPin-1@RT1", "RtBracket-1@RT1/RtBlock-1@RtBracket", "Front Plane@BASE-1@Assem1", "Top Plane"
    if "@" not in text:
        return None
    parts = text.split("/")
    comps, datum = [], None
    for i, part in enumerate(parts):
        bits = part.split("@")
        if len(bits) == 3 and i == len(parts) - 1:
            datum, comp = bits[0], bits[1]
        elif len(bits) == 2:
            comp = bits[0]
        else:
            return None
        comps.append(comp)
    return {"path": "/".join(comps), "datum": datum, "text": text}


def read(b, names):
    """MateDef per mate name, located in the order given (the BC roster)."""
    spans = []
    cursor = 0
    for name in names:
        hits = [o for o in R.name_record(b, name, cursor) if o >= cursor]
        if not hits:
            spans.append(None)
            continue
        spans.append(hits[0])
        cursor = hits[0] + 1
    out = []
    starts = sorted(o for o in spans if o is not None)
    for name, o in zip(names, spans):
        if o is None:
            out.append(MateDef(name=name))
            continue
        nxt = [s for s in starts if s > o]
        z = nxt[0] if nxt else len(b)
        # a folder record or the list tail may follow the last mate; stop at a Folder name
        for fo, text, _e in R.strings(b, o + 1, z):
            if text.endswith("___EndTag___") or (text.startswith("Folder") and R.u16(b, fo - 2) and R.u16(b, fo - 2) & 0x8000):
                z = fo
                break
        d = MateDef(name=name, offset=o, end=z, occurrences=[], geometry=[], surface_kinds=[])
        for so, text in R.classes(b, o, z):
            for cls, kind in _SURF_KINDS:
                if text == cls:
                    d.surface_kinds.append((so, kind))
        for so, text, _e in R.strings(b, o, z):
            occ = _occurrence(text)
            if occ:
                occ["offset"] = so
                d.occurrences.append(occ)
            elif text == "D2" and d.value2 is None:     # a Gear mate's second diameter
                got = R.scalar_after_name(b, so)
                if got:
                    d.value2_offset, d.value2 = got
            elif text == "D1" and d.value is None:
                got = R.scalar_after_name(b, so)
                if got:
                    d.value_offset, d.value = got
                    t = d.value_offset + 8
                    if b[t] == 0:
                        tok = R.u16(b, t + 1)
                        q = None
                        if tok == 0xFFFF and b[t + 7:t + 7 + 16] == b"moDimTolerance_c":
                            q = t + 7 + 16
                        elif tok is not None and tok & 0x8000:
                            q = t + 3
                        if q is not None and b[q:q + 8] == _TOL_TAIL:
                            hi, lo = R.f64(b, q + 8), R.f64(b, q + 16)
                            if hi is not None and lo is not None:
                                d.tolerance, d.tolerance_offset = (hi, lo), q + 8
        d.path_blob = path_blob(b, o, z)
        d.geometry = _dedupe(_planes(b, o, z) + _cylinders(b, o, z) + _lines(b, o, z) + _points(b, o, z)
                             + _edges(b, o, z))
        out.append(d)
    return out
